"""エピソード記憶・対話履歴・癖学習・Mod 監査ログの SQLite WAL + FTS5 永続層。"""

from __future__ import annotations

import getpass
import json
import re
import sqlite3
import threading
import time
from pathlib import Path
from typing import Any

from reverie.senses.privacy_filter import scrub_sensitive_text

_DEBOUNCE_SEC = 120.0
_COMMITMENT_VALID_STATUSES = frozenset({"open", "done", "snoozed", "cancelled"})
_COMMITMENT_VALID_PRIORITIES = frozenset({"high", "normal", "low"})
_COMMITMENT_VALID_TRIGGERS = frozenset({"time_due", "micro_pause", "morning_digest", "manual_only", "any_pause"})


def _scrub_commitment_text(text: str, max_len: int = 500) -> str:
    raw = str(text or "")
    if not raw:
        return ""
    out = scrub_sensitive_text(raw)
    try:
        user = (getpass.getuser() or "").strip()
    except Exception:
        user = ""
    if len(user) >= 3:
        out = re.sub(re.escape(user), "<USER>", out, flags=re.IGNORECASE)
    out = re.sub(r"\s+", " ", out).strip()
    if max_len > 0 and len(out) > max_len:
        out = out[: max_len - 1].rstrip() + "…"
    return out
_FTS_TOKEN_RE = re.compile(r"[^\w]+", re.UNICODE)
_CAMEL_BOUNDARY_RE = re.compile(r"([a-z0-9])([A-Z])")
_ASCII_WORD_RE = re.compile(r"[a-z0-9]+")
_CJK_SPAN_RE = re.compile(r"[\u3040-\u30ff\u3400-\u9fff\uff66-\uff9f]+")


def _safe_fts_query(query: str) -> str:
    tokens = [tok for tok in _FTS_TOKEN_RE.split(query.strip()) if tok]
    if not tokens:
        return ""
    return " OR ".join(f'"{tok}"' for tok in tokens)


def _extract_corpus_tokens(text: str, max_tokens: int = 240) -> list[str]:
    """Extract ASCII identifier tokens + CJK character bigrams for stdlib FTS5 recall."""
    raw = str(text or "")
    if not raw:
        return []
    tokens: list[str] = []
    seen: set[str] = set()

    def _add(tok: str) -> None:
        if tok and tok not in seen and len(tokens) < max_tokens:
            seen.add(tok)
            tokens.append(tok)

    # Split CamelCase & extract lowercase alphanumeric tokens
    split_camel = _CAMEL_BOUNDARY_RE.sub(r"\1 \2", raw)
    for m in _ASCII_WORD_RE.finditer(split_camel.lower()):
        w = m.group(0)
        if len(w) >= 2:
            _add(w)
    # Also keep underscore-joined identifiers split into parts
    for m in _ASCII_WORD_RE.finditer(raw.lower().replace("_", " ").replace("-", " ")):
        w = m.group(0)
        if len(w) >= 2:
            _add(w)

    # CJK bigrams (plus full short spans and single-char spans) for unspaced Japanese queries
    for m in _CJK_SPAN_RE.finditer(raw):
        span = m.group(0)
        n = len(span)
        if n == 1:
            _add(span)
        else:
            if n <= 8:
                _add(span)
            for i in range(n - 1):
                _add(span[i : i + 2])
                if len(tokens) >= max_tokens:
                    break
        if len(tokens) >= max_tokens:
            break
    return tokens


def _build_corpus_search_tokens(rel_path: str, excerpt_summary: str) -> str:
    tokens = _extract_corpus_tokens(f"{rel_path}\n{excerpt_summary}", max_tokens=260)
    return " ".join(tokens)


def _safe_corpus_fts_query(query_text: str) -> str:
    """Sanitize arbitrary user chat into safe quoted FTS5 literal OR terms."""
    tokens = _extract_corpus_tokens(query_text, max_tokens=32)
    if not tokens:
        return ""
    safe = [tok.replace('"', "") for tok in tokens if tok.replace('"', "")]
    if not safe:
        return ""
    return " OR ".join(f'"{tok}"' for tok in safe)


class EpisodesDB:
    """Reverie Core のローカル記憶・学習データストア（SQLite WAL + FTS5）。"""

    def __init__(self, db_path: Path) -> None:
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._corpus_write_gen: int = 0
        self._corpus_overall_cache: tuple[int, dict[str, Any]] | None = None
        self._corpus_growth_cache: dict[tuple[int, float], tuple[float, dict[str, Any]]] = {}
        self._conn = sqlite3.connect(str(self.db_path), check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._init_schema()

    def _init_schema(self) -> None:
        with self._lock:
            self._conn.execute("PRAGMA journal_mode=WAL;")
            self._conn.execute("PRAGMA synchronous=NORMAL;")
            self._conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS episodes (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    started_at REAL NOT NULL,
                    updated_at REAL NOT NULL,
                    app_exe TEXT NOT NULL,
                    window_title TEXT NOT NULL,
                    active_project TEXT,
                    focus_state TEXT NOT NULL,
                    duration_sec REAL NOT NULL DEFAULT 0.0,
                    summary TEXT NOT NULL DEFAULT '',
                    source_kind TEXT NOT NULL DEFAULT 'window_dwell',
                    consolidated_mod_id TEXT
                );

                CREATE VIRTUAL TABLE IF NOT EXISTS episodes_fts USING fts5(
                    app_exe,
                    window_title,
                    active_project,
                    summary,
                    content='episodes',
                    content_rowid='id'
                );

                CREATE TRIGGER IF NOT EXISTS episodes_ai AFTER INSERT ON episodes BEGIN
                    INSERT INTO episodes_fts(rowid, app_exe, window_title, active_project, summary)
                    VALUES (new.id, new.app_exe, new.window_title, COALESCE(new.active_project, ''), new.summary);
                END;

                CREATE TRIGGER IF NOT EXISTS episodes_ad AFTER DELETE ON episodes BEGIN
                    INSERT INTO episodes_fts(episodes_fts, rowid, app_exe, window_title, active_project, summary)
                    VALUES ('delete', old.id, old.app_exe, old.window_title, COALESCE(old.active_project, ''), old.summary);
                END;

                CREATE TRIGGER IF NOT EXISTS episodes_au AFTER UPDATE ON episodes BEGIN
                    INSERT INTO episodes_fts(episodes_fts, rowid, app_exe, window_title, active_project, summary)
                    VALUES ('delete', old.id, old.app_exe, old.window_title, COALESCE(old.active_project, ''), old.summary);
                    INSERT INTO episodes_fts(rowid, app_exe, window_title, active_project, summary)
                    VALUES (new.id, new.app_exe, new.window_title, COALESCE(new.active_project, ''), new.summary);
                END;

                CREATE TABLE IF NOT EXISTS chat_turns (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    created_at REAL NOT NULL,
                    role TEXT NOT NULL,
                    content TEXT NOT NULL,
                    emotion TEXT NOT NULL DEFAULT 'gentle',
                    active_project TEXT,
                    referenced_mods TEXT NOT NULL DEFAULT '[]'
                );

                CREATE TABLE IF NOT EXISTS proposal_feedback (
                    category TEXT PRIMARY KEY,
                    accepted_count INTEGER NOT NULL DEFAULT 0,
                    dismissed_count INTEGER NOT NULL DEFAULT 0,
                    snoozed_until REAL NOT NULL DEFAULT 0.0,
                    decay_weight REAL NOT NULL DEFAULT 1.0,
                    last_outcome TEXT,
                    updated_at REAL NOT NULL
                );

                CREATE TABLE IF NOT EXISTS presence_affinity (
                    app_exe TEXT NOT NULL,
                    focus_state TEXT NOT NULL,
                    engaged_count INTEGER NOT NULL DEFAULT 0,
                    ignored_or_dismissed_count INTEGER NOT NULL DEFAULT 0,
                    stuck_assist_accepted INTEGER NOT NULL DEFAULT 0,
                    affinity_score REAL NOT NULL DEFAULT 0.5,
                    updated_at REAL NOT NULL,
                    PRIMARY KEY (app_exe, focus_state)
                );

                CREATE TABLE IF NOT EXISTS mod_lifecycle_audit (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    created_at REAL NOT NULL,
                    action TEXT NOT NULL,
                    mod_id TEXT NOT NULL,
                    reason TEXT NOT NULL DEFAULT '',
                    target_mod_id TEXT,
                    bytes_delta INTEGER NOT NULL DEFAULT 0,
                    details TEXT NOT NULL DEFAULT '{}'
                );

                CREATE TABLE IF NOT EXISTS action_audit_log (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    action_id TEXT UNIQUE NOT NULL,
                    action_kind TEXT NOT NULL,
                    status TEXT NOT NULL,
                    target_summary TEXT NOT NULL DEFAULT '',
                    params_json TEXT NOT NULL DEFAULT '{}',
                    rollback_json TEXT NOT NULL DEFAULT '{}',
                    created_at REAL NOT NULL,
                    executed_at REAL,
                    rolled_back_at REAL
                );

                CREATE TABLE IF NOT EXISTS corpus_file_index (
                    path_key TEXT PRIMARY KEY,
                    root_slug TEXT NOT NULL,
                    rel_path TEXT NOT NULL,
                    size_bytes INTEGER NOT NULL,
                    mtime_ns INTEGER NOT NULL,
                    content_sha256 TEXT NOT NULL,
                    mod_id TEXT NOT NULL,
                    excerpt_summary TEXT NOT NULL DEFAULT '',
                    ingested_at REAL NOT NULL,
                    genre TEXT NOT NULL DEFAULT 'general',
                    project_tag TEXT NOT NULL DEFAULT 'general',
                    shard_index INTEGER NOT NULL DEFAULT 1
                );

                CREATE INDEX IF NOT EXISTS idx_corpus_root_slug ON corpus_file_index(root_slug);

                CREATE VIRTUAL TABLE IF NOT EXISTS corpus_fts USING fts5(
                    path_key UNINDEXED,
                    root_slug,
                    genre,
                    project_tag,
                    rel_path,
                    search_tokens
                );

                CREATE TABLE IF NOT EXISTS activity_murmur_log (
                    murmur_id TEXT PRIMARY KEY,
                    created_at REAL NOT NULL,
                    kind TEXT NOT NULL,
                    pc_target TEXT NOT NULL DEFAULT 'notebook',
                    inferred_genre TEXT NOT NULL DEFAULT 'general',
                    inferred_activity TEXT NOT NULL DEFAULT '',
                    murmur_text TEXT NOT NULL,
                    feedback_verdict TEXT NOT NULL DEFAULT '',
                    corrected_activity TEXT NOT NULL DEFAULT '',
                    feedback_at REAL
                );

                CREATE INDEX IF NOT EXISTS idx_murmur_created_at ON activity_murmur_log(created_at DESC);

                CREATE TABLE IF NOT EXISTS user_preference_profile (
                    pref_key TEXT PRIMARY KEY,
                    category TEXT NOT NULL,
                    display_label TEXT NOT NULL,
                    pref_value TEXT NOT NULL,
                    confidence REAL NOT NULL DEFAULT 0.5,
                    evidence_count INTEGER NOT NULL DEFAULT 1,
                    pinned INTEGER NOT NULL DEFAULT 0,
                    updated_at REAL NOT NULL
                );

                CREATE TABLE IF NOT EXISTS secretary_commitments (
                    commitment_id    TEXT PRIMARY KEY,
                    title            TEXT NOT NULL,
                    detail           TEXT NOT NULL DEFAULT '',
                    status           TEXT NOT NULL DEFAULT 'open',
                    priority         TEXT NOT NULL DEFAULT 'normal',
                    due_at           REAL,
                    remind_at        REAL,
                    trigger_mode     TEXT NOT NULL DEFAULT 'any_pause',
                    project_tag      TEXT NOT NULL DEFAULT '',
                    source           TEXT NOT NULL DEFAULT 'chat',
                    remind_count     INTEGER NOT NULL DEFAULT 0,
                    last_reminded_at REAL NOT NULL DEFAULT 0.0,
                    created_at       REAL NOT NULL,
                    updated_at       REAL NOT NULL,
                    completed_at     REAL
                );

                CREATE INDEX IF NOT EXISTS idx_commitments_status_remind
                    ON secretary_commitments(status, remind_at, created_at DESC);

                CREATE TABLE IF NOT EXISTS error_resolutions (
                    fingerprint     TEXT PRIMARY KEY,
                    error_kind      TEXT NOT NULL,
                    error_summary   TEXT NOT NULL,
                    file_hint       TEXT NOT NULL DEFAULT '',
                    resolution_note TEXT NOT NULL,
                    project_tag     TEXT NOT NULL DEFAULT '',
                    hit_count       INTEGER NOT NULL DEFAULT 1,
                    created_at      REAL NOT NULL,
                    updated_at      REAL NOT NULL
                );

                CREATE INDEX IF NOT EXISTS idx_error_resolutions_kind_updated
                    ON error_resolutions(error_kind, updated_at DESC);

                CREATE TABLE IF NOT EXISTS working_memory_state (
                    slot_key     TEXT PRIMARY KEY,
                    payload_json TEXT NOT NULL,
                    expires_at   REAL NOT NULL,
                    updated_at   REAL NOT NULL
                );

                CREATE TABLE IF NOT EXISTS daily_focus_plans (
                    plan_date    TEXT PRIMARY KEY,
                    focus_goal   TEXT NOT NULL DEFAULT '',
                    project_tag  TEXT NOT NULL DEFAULT '',
                    status       TEXT NOT NULL DEFAULT 'active',
                    briefed_at   REAL NOT NULL DEFAULT 0.0,
                    last_kind    TEXT NOT NULL DEFAULT 'morning',
                    updated_at   REAL NOT NULL
                );
                """
            )
            cols = {
                row["name"]
                for row in self._conn.execute("PRAGMA table_info(proposal_feedback)").fetchall()
            }
            if "decay_weight" not in cols:
                self._conn.execute(
                    "ALTER TABLE proposal_feedback ADD COLUMN decay_weight REAL NOT NULL DEFAULT 1.0"
                )
            corpus_cols = {
                row["name"]
                for row in self._conn.execute("PRAGMA table_info(corpus_file_index)").fetchall()
            }
            if "genre" not in corpus_cols:
                self._conn.execute(
                    "ALTER TABLE corpus_file_index ADD COLUMN genre TEXT NOT NULL DEFAULT 'general'"
                )
            if "project_tag" not in corpus_cols:
                self._conn.execute(
                    "ALTER TABLE corpus_file_index ADD COLUMN project_tag TEXT NOT NULL DEFAULT 'general'"
                )
            if "shard_index" not in corpus_cols:
                self._conn.execute(
                    "ALTER TABLE corpus_file_index ADD COLUMN shard_index INTEGER NOT NULL DEFAULT 1"
                )
            self._conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_corpus_shard_group "
                "ON corpus_file_index(root_slug, genre, project_tag, shard_index)"
            )
            self._conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_corpus_ingested_at "
                "ON corpus_file_index(ingested_at DESC)"
            )
            self._conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_corpus_growth_cover "
                "ON corpus_file_index(ingested_at DESC, genre, project_tag, mod_id)"
            )
            self._conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_corpus_mod_genre "
                "ON corpus_file_index(mod_id, genre)"
            )
            self._conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_episodes_updated_at "
                "ON episodes(updated_at DESC)"
            )
            self._conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_episodes_digest_cover "
                "ON episodes(updated_at DESC, app_exe, active_project, focus_state, duration_sec)"
            )
            self._conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_chat_turns_created_at "
                "ON chat_turns(created_at DESC)"
            )
            # Backfill genre / project_tag on legacy unsharded pre-v0.6.0 rows & sync corpus_fts
            legacy_rows = self._conn.execute(
                """
                SELECT path_key, root_slug, rel_path, excerpt_summary
                FROM corpus_file_index
                WHERE genre = 'general'
                  AND project_tag = 'general'
                  AND mod_id NOT GLOB 'reverie.rom.*.*.*.s[0-9]*'
                """
            ).fetchall()
            reclassified_any = False
            if legacy_rows:
                from reverie.memory.corpus_taxonomy import classify_corpus_item

                updates: list[tuple[str, str, str]] = []
                for lr in legacy_rows:
                    g, ptag = classify_corpus_item(str(lr["rel_path"]), str(lr["excerpt_summary"]))
                    if g != "general" or ptag != "general":
                        updates.append((g, ptag, str(lr["path_key"])))
                if updates:
                    self._conn.executemany(
                        "UPDATE corpus_file_index SET genre = ?, project_tag = ? WHERE path_key = ?",
                        updates,
                    )
                    reclassified_any = True

            idx_cnt = int(
                self._conn.execute("SELECT COUNT(*) AS cnt FROM corpus_file_index").fetchone()["cnt"]
            )
            fts_cnt = int(
                self._conn.execute("SELECT COUNT(*) AS cnt FROM corpus_fts").fetchone()["cnt"]
            )
            if idx_cnt > 0 and (fts_cnt == 0 or reclassified_any):
                if reclassified_any and fts_cnt > 0:
                    self._conn.execute("DELETE FROM corpus_fts")
                rows = self._conn.execute(
                    "SELECT path_key, root_slug, genre, project_tag, rel_path, excerpt_summary FROM corpus_file_index"
                ).fetchall()
                for r in rows:
                    toks = _build_corpus_search_tokens(str(r["rel_path"]), str(r["excerpt_summary"]))
                    self._conn.execute(
                        """
                        INSERT INTO corpus_fts (path_key, root_slug, genre, project_tag, rel_path, search_tokens)
                        VALUES (?, ?, ?, ?, ?, ?)
                        """,
                        (
                            str(r["path_key"]),
                            str(r["root_slug"]),
                            str(r["genre"] or "general"),
                            str(r["project_tag"] or "general"),
                            str(r["rel_path"]),
                            toks,
                        ),
                    )
            self._conn.commit()

    def record_or_extend_episode(
        self,
        app_exe: str,
        window_title: str,
        active_project: str | None,
        focus_state: str,
        delta_sec: float,
        summary: str = "",
        source_kind: str = "window_dwell",
    ) -> int:
        """直近 120 秒以内の同一エピソードを延長し、なければ新規追加する。"""
        now = time.time()
        delta = max(0.0, float(delta_sec))
        with self._lock:
            row = self._conn.execute(
                """
                SELECT id, app_exe, window_title, active_project, focus_state,
                       source_kind, updated_at, duration_sec, summary
                FROM episodes
                ORDER BY id DESC
                LIMIT 1
                """
            ).fetchone()

            if (
                row is not None
                and row["app_exe"] == app_exe
                and row["window_title"] == window_title
                and row["active_project"] == active_project
                and row["focus_state"] == focus_state
                and row["source_kind"] == source_kind
                and (now - float(row["updated_at"])) <= _DEBOUNCE_SEC
            ):
                ep_id = int(row["id"])
                new_duration = float(row["duration_sec"]) + delta
                new_summary = summary if summary else str(row["summary"])
                self._conn.execute(
                    """
                    UPDATE episodes
                    SET updated_at = ?, duration_sec = ?, summary = ?
                    WHERE id = ?
                    """,
                    (now, new_duration, new_summary, ep_id),
                )
                self._conn.commit()
                return ep_id

            cur = self._conn.execute(
                """
                INSERT INTO episodes (
                    started_at, updated_at, app_exe, window_title,
                    active_project, focus_state, duration_sec, summary, source_kind
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    now,
                    now,
                    app_exe,
                    window_title,
                    active_project,
                    focus_state,
                    delta,
                    summary,
                    source_kind,
                ),
            )
            self._conn.commit()
            return int(cur.lastrowid)

    def record_screen_digest(
        self,
        app_exe: str,
        active_project: str | None,
        summary: str,
        focus_state: str = "MICRO_PAUSE",
    ) -> int:
        """自律画面学習で得たサマリをエピソードとして記録する。"""
        return self.record_or_extend_episode(
            app_exe=app_exe,
            window_title=active_project or app_exe,
            active_project=active_project,
            focus_state=focus_state,
            delta_sec=0.0,
            summary=summary,
            source_kind="screen_digest",
        )

    def get_unconsolidated_episodes(
        self, project: str | None = None, limit: int = 200
    ) -> list[dict[str, Any]]:
        """まだ .aimod に結晶化されていないエピソードを取得する。"""
        with self._lock:
            if project is not None:
                rows = self._conn.execute(
                    """
                    SELECT * FROM episodes
                    WHERE consolidated_mod_id IS NULL AND active_project = ?
                    ORDER BY id ASC
                    LIMIT ?
                    """,
                    (project, int(limit)),
                ).fetchall()
            else:
                rows = self._conn.execute(
                    """
                    SELECT * FROM episodes
                    WHERE consolidated_mod_id IS NULL
                    ORDER BY id ASC
                    LIMIT ?
                    """,
                    (int(limit),),
                ).fetchall()
            return [dict(r) for r in rows]

    def mark_episodes_consolidated(self, episode_ids: list[int], mod_id: str) -> int:
        """指定エピソードを結晶化済みとしてマークし、更新件数を返す。"""
        if not episode_ids:
            return 0
        placeholders = ",".join("?" for _ in episode_ids)
        params: list[Any] = [mod_id, *[int(eid) for eid in episode_ids]]
        with self._lock:
            cur = self._conn.execute(
                f"UPDATE episodes SET consolidated_mod_id = ? WHERE id IN ({placeholders})",
                params,
            )
            self._conn.commit()
            return int(cur.rowcount)

    def search_episodes(self, query: str, limit: int = 10) -> list[dict[str, Any]]:
        """FTS5 を使ってエピソードを全文検索する。"""
        fts_q = _safe_fts_query(query)
        if not fts_q:
            return []
        with self._lock:
            rows = self._conn.execute(
                """
                SELECT e.*, bm25(episodes_fts) AS rank
                FROM episodes_fts
                JOIN episodes e ON e.id = episodes_fts.rowid
                WHERE episodes_fts MATCH ?
                ORDER BY rank
                LIMIT ?
                """,
                (fts_q, int(limit)),
            ).fetchall()
            return [dict(r) for r in rows]

    def record_chat_turn(
        self,
        role: str,
        content: str,
        emotion: str = "gentle",
        active_project: str | None = None,
        referenced_mods: list[str] | None = None,
    ) -> int:
        """対話ターンを記録する。"""
        now = time.time()
        mods_json = json.dumps(referenced_mods or [], ensure_ascii=False)
        with self._lock:
            cur = self._conn.execute(
                """
                INSERT INTO chat_turns (created_at, role, content, emotion, active_project, referenced_mods)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (now, role, content, emotion, active_project, mods_json),
            )
            self._conn.commit()
            return int(cur.lastrowid)

    def get_recent_chat_turns(self, limit: int = 20) -> list[dict[str, Any]]:
        """直近の対話ターンを時系列順で返す。"""
        with self._lock:
            rows = self._conn.execute(
                """
                SELECT * FROM chat_turns
                ORDER BY id DESC
                LIMIT ?
                """,
                (int(limit),),
            ).fetchall()
        results: list[dict[str, Any]] = []
        for row in reversed(rows):
            item = dict(row)
            try:
                item["referenced_mods"] = json.loads(item["referenced_mods"])
            except Exception:
                item["referenced_mods"] = []
            results.append(item)
        return results

    def record_proposal_feedback(
        self, category: str, outcome: str, snooze_sec: float = 1800.0
    ) -> dict[str, Any]:
        """提案カテゴリへのユーザー反応を記録する。"""
        now = time.time()
        norm = (outcome or "").lower()
        with self._lock:
            existing = self.get_proposal_feedback(category)
            accepted = int(existing["accepted_count"])
            dismissed = int(existing["dismissed_count"])
            snoozed_until = float(existing["snoozed_until"])

            if norm in ("accept", "accepted", "ok"):
                accepted += 1
            elif norm in ("dismiss", "dismissed", "ignore", "ignored", "reject"):
                dismissed += 1
                snoozed_until = max(snoozed_until, now + max(0.0, float(snooze_sec)))
            elif norm in ("snooze", "snoozed"):
                snoozed_until = max(snoozed_until, now + max(0.0, float(snooze_sec)))

            decay_weight = round(
                max(0.15, min(1.0, (accepted + 2.0) / (accepted + dismissed + 2.0))),
                4,
            )

            self._conn.execute(
                """
                INSERT INTO proposal_feedback (
                    category, accepted_count, dismissed_count, snoozed_until, decay_weight, last_outcome, updated_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(category) DO UPDATE SET
                    accepted_count = excluded.accepted_count,
                    dismissed_count = excluded.dismissed_count,
                    snoozed_until = excluded.snoozed_until,
                    decay_weight = excluded.decay_weight,
                    last_outcome = excluded.last_outcome,
                    updated_at = excluded.updated_at
                """,
                (category, accepted, dismissed, snoozed_until, decay_weight, norm, now),
            )
            self._conn.commit()
            return self.get_proposal_feedback(category)

    def get_proposal_feedback(self, category: str) -> dict[str, Any]:
        """提案カテゴリの反応履歴を返す。"""
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM proposal_feedback WHERE category = ?",
                (category,),
            ).fetchone()
            if row is None:
                return {
                    "category": category,
                    "accepted_count": 0,
                    "dismissed_count": 0,
                    "snoozed_until": 0.0,
                    "decay_weight": 1.0,
                    "last_outcome": None,
                    "updated_at": 0.0,
                }
            return dict(row)

    def record_presence_engagement(
        self,
        app_exe: str,
        focus_state: str,
        engaged: bool,
        is_stuck_assist: bool = False,
    ) -> dict[str, Any]:
        """アプリ・集中状態ごとの声かけ反応を記録し、affinity_score を更新する。"""
        now = time.time()
        exe_key = (app_exe or "").lower()
        with self._lock:
            existing = self.get_presence_affinity(exe_key, focus_state)
            engaged_cnt = int(existing["engaged_count"])
            ignored_cnt = int(existing["ignored_or_dismissed_count"])
            stuck_accepted = int(existing["stuck_assist_accepted"])

            if engaged:
                engaged_cnt += 1
                if is_stuck_assist:
                    stuck_accepted += 1
            else:
                ignored_cnt += 1

            raw_score = (engaged_cnt + 1.5) / (engaged_cnt + ignored_cnt + 3.0)
            score = round(max(0.05, min(0.98, raw_score)), 4)

            self._conn.execute(
                """
                INSERT INTO presence_affinity (
                    app_exe, focus_state, engaged_count, ignored_or_dismissed_count,
                    stuck_assist_accepted, affinity_score, updated_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(app_exe, focus_state) DO UPDATE SET
                    engaged_count = excluded.engaged_count,
                    ignored_or_dismissed_count = excluded.ignored_or_dismissed_count,
                    stuck_assist_accepted = excluded.stuck_assist_accepted,
                    affinity_score = excluded.affinity_score,
                    updated_at = excluded.updated_at
                """,
                (exe_key, focus_state, engaged_cnt, ignored_cnt, stuck_accepted, score, now),
            )
            self._conn.commit()
            return self.get_presence_affinity(exe_key, focus_state)

    def get_presence_affinity(self, app_exe: str, focus_state: str) -> dict[str, Any]:
        """アプリ・集中状態に対する声かけ親和度レコードを返す。"""
        exe_key = (app_exe or "").lower()
        with self._lock:
            row = self._conn.execute(
                """
                SELECT * FROM presence_affinity
                WHERE app_exe = ? AND focus_state = ?
                """,
                (exe_key, focus_state),
            ).fetchone()
            if row is None:
                return {
                    "app_exe": exe_key,
                    "focus_state": focus_state,
                    "engaged_count": 0,
                    "ignored_or_dismissed_count": 0,
                    "stuck_assist_accepted": 0,
                    "affinity_score": 0.5,
                    "updated_at": 0.0,
                }
            return dict(row)

    def list_presence_affinities(self) -> list[dict[str, Any]]:
        """学習済みの全プレゼンス親和度一覧を返す。"""
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM presence_affinity ORDER BY updated_at DESC"
            ).fetchall()
            return [dict(r) for r in rows]

    def record_mod_audit(
        self,
        action: str,
        mod_id: str,
        reason: str = "",
        target_mod_id: str | None = None,
        bytes_delta: int = 0,
        details: dict[str, Any] | None = None,
    ) -> int:
        """管理対象 .aimod のライフサイクル監査ログを記録する。"""
        now = time.time()
        details_json = json.dumps(details or {}, ensure_ascii=False)
        with self._lock:
            cur = self._conn.execute(
                """
                INSERT INTO mod_lifecycle_audit (
                    created_at, action, mod_id, reason, target_mod_id, bytes_delta, details
                )
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (now, action, mod_id, reason, target_mod_id, int(bytes_delta), details_json),
            )
            self._conn.commit()
            return int(cur.lastrowid)

    def get_mod_audit_logs(self, limit: int = 50) -> list[dict[str, Any]]:
        """最近の Mod ライフサイクル監査ログを返す。"""
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM mod_lifecycle_audit ORDER BY id DESC LIMIT ?",
                (int(limit),),
            ).fetchall()
        results: list[dict[str, Any]] = []
        for row in rows:
            item = dict(row)
            try:
                item["details"] = json.loads(item["details"])
            except Exception:
                item["details"] = {}
            results.append(item)
        return results

    @staticmethod
    def _parse_json_dict(raw: Any) -> dict[str, Any]:
        try:
            val = json.loads(raw) if isinstance(raw, str) else {}
        except Exception:
            return {}
        return val if isinstance(val, dict) else {}

    def _action_audit_row_to_dict(self, row: sqlite3.Row) -> dict[str, Any]:
        item = dict(row)
        item["params"] = self._parse_json_dict(item.get("params_json"))
        item["rollback"] = self._parse_json_dict(item.get("rollback_json"))
        return item

    def upsert_action_audit(
        self,
        action_id: str,
        action_kind: str,
        status: str,
        target_summary: str = "",
        params: dict[str, Any] | None = None,
        rollback: dict[str, Any] | None = None,
        created_at: float | None = None,
        executed_at: float | None = None,
        rolled_back_at: float | None = None,
    ) -> None:
        """承認アクション監査ログを挿入または更新する（未指定フィールドは既存値を維持）。"""
        now = time.time()
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM action_audit_log WHERE action_id = ?",
                (action_id,),
            ).fetchone()
            if row is None:
                self._conn.execute(
                    """
                    INSERT INTO action_audit_log (
                        action_id, action_kind, status, target_summary,
                        params_json, rollback_json, created_at, executed_at, rolled_back_at
                    )
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        action_id,
                        action_kind,
                        status,
                        target_summary or "",
                        json.dumps(params or {}, ensure_ascii=False, default=str),
                        json.dumps(rollback or {}, ensure_ascii=False, default=str),
                        float(created_at) if created_at is not None else now,
                        float(executed_at) if executed_at is not None else None,
                        float(rolled_back_at) if rolled_back_at is not None else None,
                    ),
                )
            else:
                params_json = (
                    json.dumps(params, ensure_ascii=False, default=str)
                    if params is not None
                    else row["params_json"]
                )
                rollback_json = (
                    json.dumps(rollback, ensure_ascii=False, default=str)
                    if rollback is not None
                    else row["rollback_json"]
                )
                self._conn.execute(
                    """
                    UPDATE action_audit_log
                    SET action_kind = ?, status = ?, target_summary = ?,
                        params_json = ?, rollback_json = ?,
                        created_at = ?, executed_at = ?, rolled_back_at = ?
                    WHERE action_id = ?
                    """,
                    (
                        action_kind,
                        status,
                        target_summary if target_summary else row["target_summary"],
                        params_json,
                        rollback_json,
                        float(created_at) if created_at is not None else row["created_at"],
                        float(executed_at) if executed_at is not None else row["executed_at"],
                        float(rolled_back_at)
                        if rolled_back_at is not None
                        else row["rolled_back_at"],
                        action_id,
                    ),
                )
            self._conn.commit()

    def get_action_audit(self, action_id: str) -> dict[str, Any] | None:
        """指定アクションの監査レコードを返す（params / rollback はパース済み dict を併載）。"""
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM action_audit_log WHERE action_id = ?",
                (action_id,),
            ).fetchone()
            if row is None:
                return None
            return self._action_audit_row_to_dict(row)

    def list_action_audits(self, limit: int = 50) -> list[dict[str, Any]]:
        """最近の承認アクション監査ログを新しい順で返す。"""
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM action_audit_log ORDER BY id DESC LIMIT ?",
                (int(limit),),
            ).fetchall()
            return [self._action_audit_row_to_dict(r) for r in rows]

    # --- 読み取り専用コーパス学習インデックス ---

    def upsert_corpus_file(
        self,
        path_key: str,
        root_slug: str,
        rel_path: str,
        size_bytes: int,
        mtime_ns: int,
        content_sha256: str,
        mod_id: str,
        excerpt_summary: str = "",
        ingested_at: float | None = None,
        *,
        genre: str = "general",
        project_tag: str = "general",
        shard_index: int = 1,
        search_tokens: str | None = None,
    ) -> None:
        """学習済みコーパスファイルのインデックス行と FTS5 行を挿入または更新する。"""
        ts = float(ingested_at) if ingested_at is not None else time.time()
        g = str(genre or "general").strip() or "general"
        pt = str(project_tag or "general").strip() or "general"
        si = max(1, int(shard_index))
        summary = str(excerpt_summary or "")
        toks = (
            str(search_tokens)
            if search_tokens is not None
            else _build_corpus_search_tokens(str(rel_path), summary)
        )
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO corpus_file_index (
                    path_key, root_slug, rel_path, size_bytes, mtime_ns,
                    content_sha256, mod_id, excerpt_summary, ingested_at,
                    genre, project_tag, shard_index
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(path_key) DO UPDATE SET
                    root_slug = excluded.root_slug,
                    rel_path = excluded.rel_path,
                    size_bytes = excluded.size_bytes,
                    mtime_ns = excluded.mtime_ns,
                    content_sha256 = excluded.content_sha256,
                    mod_id = excluded.mod_id,
                    excerpt_summary = excluded.excerpt_summary,
                    ingested_at = excluded.ingested_at,
                    genre = excluded.genre,
                    project_tag = excluded.project_tag,
                    shard_index = excluded.shard_index
                """,
                (
                    str(path_key),
                    str(root_slug),
                    str(rel_path),
                    int(size_bytes),
                    int(mtime_ns),
                    str(content_sha256),
                    str(mod_id),
                    summary,
                    ts,
                    g,
                    pt,
                    si,
                ),
            )
            self._conn.execute("DELETE FROM corpus_fts WHERE path_key = ?", (str(path_key),))
            self._conn.execute(
                """
                INSERT INTO corpus_fts (path_key, root_slug, genre, project_tag, rel_path, search_tokens)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (str(path_key), str(root_slug), g, pt, str(rel_path), toks),
            )
            self._conn.commit()
            self._corpus_write_gen += 1
            self._corpus_overall_cache = None
            self._corpus_growth_cache.clear()

    def get_corpus_file(self, path_key: str) -> dict[str, Any] | None:
        """path_key に対応するコーパスインデックス行を返す（無ければ None）。"""
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM corpus_file_index WHERE path_key = ?",
                (str(path_key),),
            ).fetchone()
            return dict(row) if row is not None else None

    def list_corpus_files(
        self, root_slug: str | None = None, limit: int = 200
    ) -> list[dict[str, Any]]:
        """コーパスインデックス行を rel_path 昇順で返す（root_slug で絞り込み可能）。"""
        lim = max(0, int(limit))
        with self._lock:
            if root_slug is not None:
                rows = self._conn.execute(
                    """
                    SELECT * FROM corpus_file_index
                    WHERE root_slug = ?
                    ORDER BY rel_path ASC, path_key ASC
                    LIMIT ?
                    """,
                    (str(root_slug), lim),
                ).fetchall()
            else:
                rows = self._conn.execute(
                    """
                    SELECT * FROM corpus_file_index
                    ORDER BY root_slug ASC, rel_path ASC, path_key ASC
                    LIMIT ?
                    """,
                    (lim,),
                ).fetchall()
            return [dict(r) for r in rows]

    def count_corpus_files_by_root(self) -> dict[str, int]:
        """学習ルートスラッグ別のインデックス済みファイル数を返す。"""
        with self._lock:
            rows = self._conn.execute(
                """
                SELECT root_slug, COUNT(*) AS cnt
                FROM corpus_file_index
                GROUP BY root_slug
                ORDER BY root_slug ASC
                """
            ).fetchall()
            return {str(r["root_slug"]): int(r["cnt"]) for r in rows}

    def delete_corpus_root(self, root_slug: str) -> int:
        """指定ルートスラッグのインデックス行および FTS5 行をすべて削除し、削除件数を返す。"""
        with self._lock:
            self._conn.execute(
                "DELETE FROM corpus_fts WHERE root_slug = ?",
                (str(root_slug),),
            )
            cur = self._conn.execute(
                "DELETE FROM corpus_file_index WHERE root_slug = ?",
                (str(root_slug),),
            )
            self._conn.commit()
            self._corpus_write_gen += 1
            self._corpus_overall_cache = None
            self._corpus_growth_cache.clear()
            return int(cur.rowcount)

    def delete_corpus_by_root(self, root_slug: str) -> int:
        """delete_corpus_root の互換エイリアス。"""
        return self.delete_corpus_root(root_slug)

    def list_corpus_shard_files(
        self,
        root_slug: str,
        genre: str,
        project_tag: str,
        shard_index: int,
        limit: int = 500,
    ) -> list[dict[str, Any]]:
        """指定マイクロシャードに属するコーパス行を rel_path 昇順で返す。"""
        with self._lock:
            rows = self._conn.execute(
                """
                SELECT * FROM corpus_file_index
                WHERE root_slug = ? AND genre = ? AND project_tag = ? AND shard_index = ?
                ORDER BY rel_path ASC, path_key ASC
                LIMIT ?
                """,
                (
                    str(root_slug),
                    str(genre or "general"),
                    str(project_tag or "general"),
                    max(1, int(shard_index)),
                    max(0, int(limit)),
                ),
            ).fetchall()
            return [dict(r) for r in rows]

    def resolve_target_shard_index(
        self,
        root_slug: str,
        genre: str,
        project_tag: str,
        path_key: str,
        *,
        max_files_per_shard: int = 40,
        max_chars_per_shard: int = 96000,
    ) -> int:
        """再索引時は既存 shard_index を維持し、新規ファイルは空きのある最新シャードまたは次番号へ割り当てる。"""
        rs = str(root_slug)
        g = str(genre or "general")
        pt = str(project_tag or "general")
        pk = str(path_key)
        max_f = max(1, int(max_files_per_shard))
        max_c = max(1024, int(max_chars_per_shard))
        with self._lock:
            existing = self._conn.execute(
                """
                SELECT root_slug, genre, project_tag, shard_index
                FROM corpus_file_index
                WHERE path_key = ?
                """,
                (pk,),
            ).fetchone()
            if (
                existing is not None
                and str(existing["root_slug"]) == rs
                and str(existing["genre"]) == g
                and str(existing["project_tag"]) == pt
            ):
                return max(1, int(existing["shard_index"]))

            row = self._conn.execute(
                """
                SELECT shard_index,
                       COUNT(*) AS cnt,
                       COALESCE(SUM(LENGTH(excerpt_summary) + LENGTH(rel_path) + 32), 0) AS total_chars
                FROM corpus_file_index
                WHERE root_slug = ? AND genre = ? AND project_tag = ?
                GROUP BY shard_index
                ORDER BY shard_index DESC
                LIMIT 1
                """,
                (rs, g, pt),
            ).fetchone()
            if row is None:
                return 1
            cur_idx = max(1, int(row["shard_index"]))
            if int(row["cnt"]) < max_f and int(row["total_chars"]) < max_c:
                return cur_idx
            return cur_idx + 1

    def get_corpus_shard_usage(
        self,
        root_slug: str,
        genre: str,
        project_tag: str,
        shard_index: int,
    ) -> tuple[int, int]:
        """指定シャードの現在 (file_count, estimated_chars) を返す。"""
        with self._lock:
            row = self._conn.execute(
                """
                SELECT COUNT(*) AS cnt,
                       COALESCE(SUM(LENGTH(excerpt_summary) + LENGTH(rel_path) + 32), 0) AS total_chars
                FROM corpus_file_index
                WHERE root_slug = ? AND genre = ? AND project_tag = ? AND shard_index = ?
                """,
                (str(root_slug), str(genre or "general"), str(project_tag or "general"), max(1, int(shard_index))),
            ).fetchone()
            if row is None:
                return 0, 0
            return int(row["cnt"]), int(row["total_chars"])

    def get_corpus_taxonomy_summary(self) -> dict[str, Any]:
        """ジャンル別件数・上位プロジェクト・マイクロシャード数・ルート別件数を集計して返す。"""
        with self._lock:
            by_genre_rows = self._conn.execute(
                """
                SELECT genre, COUNT(*) AS cnt
                FROM corpus_file_index
                GROUP BY genre
                ORDER BY cnt DESC, genre ASC
                """
            ).fetchall()
            by_root_rows = self._conn.execute(
                """
                SELECT root_slug, COUNT(*) AS cnt
                FROM corpus_file_index
                GROUP BY root_slug
                ORDER BY root_slug ASC
                """
            ).fetchall()
            proj_rows = self._conn.execute(
                """
                SELECT project_tag, genre, COUNT(*) AS cnt
                FROM corpus_file_index
                GROUP BY project_tag, genre
                ORDER BY cnt DESC, project_tag ASC
                LIMIT 20
                """
            ).fetchall()
            shard_rows = self._conn.execute(
                """
                SELECT mod_id, root_slug, genre, project_tag, shard_index, COUNT(*) AS file_count
                FROM corpus_file_index
                GROUP BY mod_id
                ORDER BY file_count DESC, mod_id ASC
                LIMIT 100
                """
            ).fetchall()
            distinct_mods_row = self._conn.execute(
                "SELECT COUNT(DISTINCT mod_id) AS cnt FROM corpus_file_index"
            ).fetchone()
            total_files_row = self._conn.execute(
                "SELECT COUNT(*) AS cnt FROM corpus_file_index"
            ).fetchone()

        return {
            "total_files": int(total_files_row["cnt"]) if total_files_row is not None else 0,
            "total_shards": int(distinct_mods_row["cnt"]) if distinct_mods_row is not None else 0,
            "by_genre": {str(r["genre"]): int(r["cnt"]) for r in by_genre_rows},
            "by_root": {str(r["root_slug"]): int(r["cnt"]) for r in by_root_rows},
            "top_projects": [
                {"project_tag": str(r["project_tag"]), "genre": str(r["genre"]), "count": int(r["cnt"])}
                for r in proj_rows
            ],
            "shards": [
                {
                    "mod_id": str(r["mod_id"]),
                    "root_slug": str(r["root_slug"]),
                    "genre": str(r["genre"]),
                    "project_tag": str(r["project_tag"]),
                    "shard_index": int(r["shard_index"]),
                    "file_count": int(r["file_count"]),
                }
                for r in shard_rows
            ],
        }

    def search_corpus_fts(
        self,
        query_text: str,
        *,
        genre: str | None = None,
        project_tag: str | None = None,
        root_slug: str | None = None,
        limit: int = 6,
    ) -> list[dict[str, Any]]:
        """FTS5 + CJK バイグラムハイブリッド検索（特殊演算子入力でも決して例外を送出しない）。"""
        fts_q = _safe_corpus_fts_query(query_text)
        if not fts_q:
            return []
        lim = max(1, min(80, int(limit)))
        # Push filter predicates into the FTS5 inner query when possible so
        # 20,000+ row tables join only top-K matched rows (< 5 ms).
        fts_clauses = ["corpus_fts MATCH ?"]
        fts_params: list[Any] = [fts_q]
        post_clauses: list[str] = []
        post_params: list[Any] = []
        if genre is not None and str(genre).strip():
            post_clauses.append("c.genre = ?")
            post_params.append(str(genre).strip())
        if project_tag is not None and str(project_tag).strip():
            post_clauses.append("c.project_tag = ?")
            post_params.append(str(project_tag).strip())
        if root_slug is not None and str(root_slug).strip():
            post_clauses.append("c.root_slug = ?")
            post_params.append(str(root_slug).strip())

        inner_lim = min(400, max(lim * 4, 48)) if post_clauses else lim
        where_post = f"WHERE {' AND '.join(post_clauses)}" if post_clauses else ""
        sql = f"""
            SELECT c.path_key, c.root_slug, c.rel_path, c.genre, c.project_tag,
                   c.shard_index, c.mod_id, c.excerpt_summary, c.ingested_at, c.mtime_ns,
                   f.bm25_rank
            FROM (
                SELECT path_key, bm25(corpus_fts) AS bm25_rank
                FROM corpus_fts
                WHERE {' AND '.join(fts_clauses)}
                ORDER BY bm25_rank ASC
                LIMIT ?
            ) f
            JOIN corpus_file_index c ON c.path_key = f.path_key
            {where_post}
            ORDER BY f.bm25_rank ASC, c.ingested_at DESC
            LIMIT ?
        """
        params: list[Any] = [*fts_params, inner_lim, *post_params, lim]
        with self._lock:
            try:
                rows = self._conn.execute(sql, params).fetchall()
            except sqlite3.OperationalError:
                return []
            return [dict(r) for r in rows]

    # --- 実況つぶやき（Ambient Murmur）ログ & 訂正フィードバック ---

    def insert_activity_murmur(
        self,
        *,
        murmur_id: str,
        kind: str,
        pc_target: str = "notebook",
        inferred_genre: str = "general",
        inferred_activity: str = "",
        murmur_text: str = "",
        created_at: float | None = None,
    ) -> dict[str, Any]:
        """実況つぶやきログを 1 件記録して辞書で返す。"""
        ts = float(created_at) if created_at is not None else time.time()
        with self._lock:
            self._conn.execute(
                """
                INSERT OR REPLACE INTO activity_murmur_log (
                    murmur_id, created_at, kind, pc_target,
                    inferred_genre, inferred_activity, murmur_text,
                    feedback_verdict, corrected_activity, feedback_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, '', '', NULL)
                """,
                (
                    str(murmur_id),
                    ts,
                    str(kind),
                    str(pc_target or "notebook"),
                    str(inferred_genre or "general"),
                    str(inferred_activity or ""),
                    str(murmur_text or ""),
                ),
            )
            self._conn.commit()
            rec = self.get_activity_murmur(murmur_id)
            return rec if rec is not None else {}

    def get_activity_murmur(self, murmur_id: str) -> dict[str, Any] | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM activity_murmur_log WHERE murmur_id = ?",
                (str(murmur_id),),
            ).fetchone()
            return dict(row) if row is not None else None

    def get_latest_activity_murmur(self, kind: str | None = None) -> dict[str, Any] | None:
        with self._lock:
            if kind is not None and str(kind).strip():
                row = self._conn.execute(
                    """
                    SELECT * FROM activity_murmur_log
                    WHERE kind = ?
                    ORDER BY created_at DESC
                    LIMIT 1
                    """,
                    (str(kind).strip(),),
                ).fetchone()
            else:
                row = self._conn.execute(
                    "SELECT * FROM activity_murmur_log ORDER BY created_at DESC LIMIT 1"
                ).fetchone()
            return dict(row) if row is not None else None

    def list_recent_activity_murmurs(
        self,
        limit: int = 20,
        kind: str | None = None,
    ) -> list[dict[str, Any]]:
        lim = max(1, min(100, int(limit)))
        with self._lock:
            if kind is not None and str(kind).strip():
                rows = self._conn.execute(
                    """
                    SELECT * FROM activity_murmur_log
                    WHERE kind = ?
                    ORDER BY created_at DESC
                    LIMIT ?
                    """,
                    (str(kind).strip(), lim),
                ).fetchall()
            else:
                rows = self._conn.execute(
                    "SELECT * FROM activity_murmur_log ORDER BY created_at DESC LIMIT ?",
                    (lim,),
                ).fetchall()
            return [dict(r) for r in rows]

    def update_activity_murmur_feedback(
        self,
        *,
        murmur_id: str,
        feedback_verdict: str,
        corrected_activity: str = "",
        corrected_genre: str = "",
        feedback_at: float | None = None,
    ) -> dict[str, Any] | None:
        """実況つぶやきへの確認・訂正フィードバックを更新する。"""
        ts = float(feedback_at) if feedback_at is not None else time.time()
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM activity_murmur_log WHERE murmur_id = ?",
                (str(murmur_id),),
            ).fetchone()
            if row is None:
                return None
            new_genre = str(corrected_genre).strip() if str(corrected_genre or "").strip() else str(row["inferred_genre"])
            self._conn.execute(
                """
                UPDATE activity_murmur_log
                SET feedback_verdict = ?,
                    corrected_activity = ?,
                    inferred_genre = ?,
                    feedback_at = ?
                WHERE murmur_id = ?
                """,
                (
                    str(feedback_verdict),
                    str(corrected_activity or ""),
                    new_genre,
                    ts,
                    str(murmur_id),
                ),
            )
            self._conn.commit()
            return self.get_activity_murmur(murmur_id)

    def list_confirmed_activity_murmurs(
        self,
        cutoff_ts: float = 0.0,
        limit: int = 100,
    ) -> list[dict[str, Any]]:
        """確認または訂正された行動ラベル履歴を新しい順で返す。"""
        with self._lock:
            rows = self._conn.execute(
                """
                SELECT * FROM activity_murmur_log
                WHERE feedback_verdict IN ('confirm', 'correct')
                  AND COALESCE(feedback_at, created_at) > ?
                ORDER BY COALESCE(feedback_at, created_at) DESC
                LIMIT ?
                """,
                (float(cutoff_ts), max(1, min(500, int(limit)))),
            ).fetchall()
            return [dict(r) for r in rows]

    # --- ユーザー嗜好プロファイル ---

    def get_preference(self, pref_key: str) -> dict[str, Any] | None:
        """嗜好キーに対応するレコードを返す（無ければ None）。"""
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM user_preference_profile WHERE pref_key = ?",
                (str(pref_key),),
            ).fetchone()
            return dict(row) if row is not None else None

    def upsert_preference(
        self,
        pref_key: str,
        category: str,
        display_label: str,
        pref_value: str,
        confidence: float = 0.5,
        evidence_count: int = 1,
        pinned: bool | int | None = None,
        force_override_pinned: bool = False,
    ) -> dict[str, Any]:
        """嗜好を挿入または更新する（Pin 済み行は pinned 未指定かつ強制なしなら無変更で返す）。"""
        now = time.time()
        conf = round(max(0.0, min(1.0, float(confidence))), 4)
        with self._lock:
            existing = self.get_preference(pref_key)
            if (
                existing is not None
                and int(existing["pinned"]) == 1
                and pinned is None
                and not force_override_pinned
            ):
                return existing

            if pinned is None:
                pinned_val = int(existing["pinned"]) if existing is not None else 0
            else:
                pinned_val = 1 if pinned else 0

            self._conn.execute(
                """
                INSERT INTO user_preference_profile (
                    pref_key, category, display_label, pref_value,
                    confidence, evidence_count, pinned, updated_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(pref_key) DO UPDATE SET
                    category = excluded.category,
                    display_label = excluded.display_label,
                    pref_value = excluded.pref_value,
                    confidence = excluded.confidence,
                    evidence_count = excluded.evidence_count,
                    pinned = excluded.pinned,
                    updated_at = excluded.updated_at
                """,
                (
                    str(pref_key),
                    str(category),
                    str(display_label),
                    str(pref_value),
                    conf,
                    max(0, int(evidence_count)),
                    pinned_val,
                    now,
                ),
            )
            self._conn.commit()
            result = self.get_preference(pref_key)
            return result if result is not None else {}

    def list_preferences(self, category: str | None = None) -> list[dict[str, Any]]:
        """嗜好一覧を返す（category で絞り込み可能、pref_key 昇順）。"""
        with self._lock:
            if category is not None:
                rows = self._conn.execute(
                    """
                    SELECT * FROM user_preference_profile
                    WHERE category = ?
                    ORDER BY pref_key ASC
                    """,
                    (str(category),),
                ).fetchall()
            else:
                rows = self._conn.execute(
                    "SELECT * FROM user_preference_profile ORDER BY category ASC, pref_key ASC"
                ).fetchall()
            return [dict(r) for r in rows]

    def delete_preference(self, pref_key: str) -> bool:
        """嗜好を 1 件削除し、削除できたかを返す。"""
        with self._lock:
            cur = self._conn.execute(
                "DELETE FROM user_preference_profile WHERE pref_key = ?",
                (str(pref_key),),
            )
            self._conn.commit()
            return int(cur.rowcount) > 0

    def clear_unpinned_preferences(self) -> int:
        """Pin されていない嗜好をすべて削除し、削除件数を返す。"""
        with self._lock:
            cur = self._conn.execute(
                "DELETE FROM user_preference_profile WHERE pinned = 0"
            )
            self._conn.commit()
            return int(cur.rowcount)

    def clear_all_preferences(self) -> int:
        """Pin を含む嗜好をすべて削除し、削除件数を返す。"""
        with self._lock:
            cur = self._conn.execute("DELETE FROM user_preference_profile")
            self._conn.commit()
            return int(cur.rowcount)

    # --- 嗜好合成用の読み取りヘルパー ---

    def list_recent_episodes(self, limit: int = 500) -> list[dict[str, Any]]:
        """直近のエピソードを新しい順で返す。"""
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM episodes ORDER BY id DESC LIMIT ?",
                (max(0, int(limit)),),
            ).fetchall()
            return [dict(r) for r in rows]

    def list_proposal_feedback(self) -> list[dict[str, Any]]:
        """全提案カテゴリの反応履歴を返す。"""
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM proposal_feedback ORDER BY category ASC"
            ).fetchall()
            return [dict(r) for r in rows]

    def count_episodes(self) -> int:
        """記録済みエピソード総数を返す。"""
        with self._lock:
            row = self._conn.execute("SELECT COUNT(*) AS cnt FROM episodes").fetchone()
            return int(row["cnt"]) if row is not None else 0

    # --- Phase 9: 時間窓集計・直近対話・行動ログ忘却ヘルパー ---

    def get_recent_chat_turns_within(
        self,
        *,
        within_sec: float = 1800.0,
        limit: int = 12,
        now_ts: float | None = None,
    ) -> list[dict[str, Any]]:
        """指定秒数以内の直近対話ターンを時系列順で返す。"""
        now = float(now_ts) if now_ts is not None else time.time()
        cutoff = now - max(1.0, float(within_sec))
        lim = max(1, min(50, int(limit)))
        with self._lock:
            rows = self._conn.execute(
                """
                SELECT * FROM chat_turns
                WHERE created_at >= ?
                ORDER BY id DESC
                LIMIT ?
                """,
                (cutoff, lim),
            ).fetchall()
        results: list[dict[str, Any]] = []
        for row in reversed(rows):
            item = dict(row)
            try:
                item["referenced_mods"] = json.loads(item["referenced_mods"])
            except Exception:
                item["referenced_mods"] = []
            results.append(item)
        return results

    def count_chat_turns_since(self, cutoff_ts: float) -> int:
        """指定時刻以降の対話ターン件数を返す。"""
        with self._lock:
            row = self._conn.execute(
                "SELECT COUNT(*) AS cnt FROM chat_turns WHERE created_at >= ?",
                (float(cutoff_ts),),
            ).fetchone()
            return int(row["cnt"]) if row is not None else 0

    def list_episodes_since(
        self,
        cutoff_ts: float,
        limit: int = 500,
    ) -> list[dict[str, Any]]:
        """指定時刻以降に更新されたエピソードの軽量列を新しい順で返す。"""
        lim = max(1, min(2000, int(limit)))
        with self._lock:
            rows = self._conn.execute(
                """
                SELECT id, updated_at, app_exe, window_title, active_project, focus_state, duration_sec
                FROM episodes
                WHERE updated_at >= ?
                ORDER BY updated_at DESC, id DESC
                LIMIT ?
                """,
                (float(cutoff_ts), lim),
            ).fetchall()
            return [dict(r) for r in rows]

    def list_activity_murmurs_since(
        self,
        cutoff_ts: float,
        *,
        pc_target: str | None = None,
        exclude_kind: str | None = None,
        limit: int = 300,
    ) -> list[dict[str, Any]]:
        """指定時刻以降のアクティビティつぶやきを新しい順で返す。"""
        lim = max(1, min(1000, int(limit)))
        clauses = ["created_at >= ?"]
        params: list[Any] = [float(cutoff_ts)]
        if pc_target is not None and str(pc_target).strip():
            clauses.append("LOWER(pc_target) = ?")
            params.append(str(pc_target).strip().lower())
        if exclude_kind is not None and str(exclude_kind).strip():
            clauses.append("kind != ?")
            params.append(str(exclude_kind).strip())
        params.append(lim)
        sql = f"""
            SELECT * FROM activity_murmur_log
            WHERE {' AND '.join(clauses)}
            ORDER BY created_at DESC
            LIMIT ?
        """
        with self._lock:
            rows = self._conn.execute(sql, params).fetchall()
            return [dict(r) for r in rows]

    def list_recent_active_project_tags(
        self,
        *,
        hours: float = 24.0,
        limit: int = 8,
        now_ts: float | None = None,
    ) -> list[str]:
        """直近時間窓の episodes / activity_murmur_log からアクティブなプロジェクトタグ候補を返す。"""
        now = float(now_ts) if now_ts is not None else time.time()
        cutoff = now - max(0.1, float(hours)) * 3600.0
        lim = max(1, min(20, int(limit)))
        tags: list[str] = []
        seen: set[str] = set()

        def _push(raw: str) -> None:
            norm = re.sub(r"[^a-z0-9_-]+", "_", str(raw or "").strip().lower()).strip("_-")
            if len(norm) >= 2 and norm not in ("general", "none", "unknown") and norm not in seen:
                seen.add(norm)
                tags.append(norm)

        with self._lock:
            ep_rows = self._conn.execute(
                """
                SELECT active_project, SUM(duration_sec) AS total_sec
                FROM episodes
                WHERE updated_at >= ? AND active_project IS NOT NULL AND TRIM(active_project) != ''
                GROUP BY active_project
                ORDER BY total_sec DESC, MAX(updated_at) DESC
                LIMIT ?
                """,
                (cutoff, lim),
            ).fetchall()
            for r in ep_rows:
                _push(str(r["active_project"]))
                if len(tags) >= lim:
                    return tags

            m_rows = self._conn.execute(
                """
                SELECT corrected_activity, inferred_activity
                FROM activity_murmur_log
                WHERE created_at >= ? AND kind != 'study_progress'
                ORDER BY created_at DESC
                LIMIT 24
                """,
                (cutoff,),
            ).fetchall()
            for r in m_rows:
                src = str(r["corrected_activity"] or r["inferred_activity"] or "")
                for tok in re.findall(r"[A-Za-z0-9][A-Za-z0-9_-]{2,23}", src):
                    _push(tok)
                    if len(tags) >= lim:
                        return tags
        return tags[:lim]

    def get_corpus_growth_summary(
        self,
        *,
        hours: float = 24.0,
        now_ts: float | None = None,
    ) -> dict[str, Any]:
        """指定時間窓の新規・更新学習件数、累計総数、成長ジャンル、代表シャードを Index-Only Scan で高速集計する。"""
        now = float(now_ts) if now_ts is not None else time.time()
        h_key = round(float(hours), 2)
        use_cache = now_ts is None
        cutoff = now - max(0.1, float(hours)) * 3600.0
        with self._lock:
            if use_cache:
                cached = self._corpus_growth_cache.get((self._corpus_write_gen, h_key))
                if cached is not None and (now - cached[0]) <= 15.0:
                    return dict(cached[1])

            # 1) Overall totals & genre breakdown (Index-Only Scan on idx_corpus_mod_genre, cached per write gen)
            if self._corpus_overall_cache is not None and self._corpus_overall_cache[0] == self._corpus_write_gen:
                overall = self._corpus_overall_cache[1]
            else:
                ov_rows = self._conn.execute(
                    """
                    SELECT mod_id, genre, COUNT(*) AS cnt
                    FROM corpus_file_index
                    GROUP BY mod_id, genre
                    """
                ).fetchall()
                total_files = 0
                distinct_mods: set[str] = set()
                overall_genre_map: dict[str, int] = {}
                for r in ov_rows:
                    c = int(r["cnt"])
                    total_files += c
                    mid = str(r["mod_id"] or "")
                    if mid:
                        distinct_mods.add(mid)
                    g = str(r["genre"] or "general")
                    overall_genre_map[g] = overall_genre_map.get(g, 0) + c
                overall = {
                    "total_indexed_files": total_files,
                    "total_shards": len(distinct_mods),
                    "overall_by_genre": [
                        {"genre": g, "count": cnt}
                        for g, cnt in sorted(overall_genre_map.items(), key=lambda kv: (-kv[1], kv[0]))[:7]
                    ],
                }
                self._corpus_overall_cache = (self._corpus_write_gen, overall)

            # 2) Window growth (Index-Only Scan on idx_corpus_growth_cover)
            win_rows = self._conn.execute(
                """
                SELECT genre, project_tag, mod_id, COUNT(*) AS cnt
                FROM corpus_file_index
                WHERE ingested_at >= ?
                GROUP BY genre, project_tag, mod_id
                """,
                (cutoff,),
            ).fetchall()

        new_files = 0
        win_genre_map: dict[str, int] = {}
        win_proj_map: dict[tuple[str, str], list[Any]] = {}
        win_shard_map: dict[str, dict[str, Any]] = {}
        for r in win_rows:
            c = int(r["cnt"])
            g = str(r["genre"] or "general")
            pt = str(r["project_tag"] or "general")
            mid = str(r["mod_id"] or "")
            new_files += c
            win_genre_map[g] = win_genre_map.get(g, 0) + c
            pkey = (pt, g)
            if pkey not in win_proj_map:
                win_proj_map[pkey] = [c, mid]
            else:
                win_proj_map[pkey][0] += c
                if mid > win_proj_map[pkey][1]:
                    win_proj_map[pkey][1] = mid
            if mid:
                win_shard_map[mid] = {"mod_id": mid, "genre": g, "project_tag": pt, "count": c}

        summary = {
            "window_hours": h_key,
            "new_or_updated_files": new_files,
            "total_indexed_files": overall["total_indexed_files"],
            "total_shards": overall["total_shards"],
            "window_by_genre": [
                {"genre": g, "count": cnt}
                for g, cnt in sorted(win_genre_map.items(), key=lambda kv: (-kv[1], kv[0]))[:7]
            ],
            "overall_by_genre": list(overall["overall_by_genre"]),
            "top_projects": [
                {
                    "project_tag": pt,
                    "genre": g,
                    "count": int(val[0]),
                    "sample_mod_id": str(val[1]),
                }
                for (pt, g), val in sorted(win_proj_map.items(), key=lambda kv: (-int(kv[1][0]), kv[0][0]))[:6]
            ],
            "representative_shards": sorted(
                win_shard_map.values(),
                key=lambda s: (-int(s["count"]), str(s["mod_id"])),
            )[:5],
        }
        if use_cache:
            with self._lock:
                if len(self._corpus_growth_cache) > 16:
                    self._corpus_growth_cache.clear()
                self._corpus_growth_cache[(self._corpus_write_gen, h_key)] = (now, summary)
        return summary

    def delete_activity_window(
        self,
        *,
        hours: float | None = 24.0,
        pc_target: str | None = None,
        include_chat_turns: bool = False,
        now_ts: float | None = None,
    ) -> dict[str, int]:
        """指定時間窓・PCノードの行動ログ（activity_murmur_log / episodes / 任意で chat_turns）を安全削除する。"""
        now = float(now_ts) if now_ts is not None else time.time()
        cutoff: float | None = None
        if hours is not None:
            h_val = float(hours)
            if h_val <= 0.0:
                raise ValueError("'hours' must be a positive number or null for all history.")
            cutoff = now - h_val * 3600.0

        norm_pc = str(pc_target).strip().lower() if pc_target is not None and str(pc_target).strip() else None
        delete_local_episodes = norm_pc is None or norm_pc in ("notebook", "local")

        with self._lock:
            # 1) activity_murmur_log
            m_clauses: list[str] = []
            m_params: list[Any] = []
            if cutoff is not None:
                m_clauses.append("created_at >= ?")
                m_params.append(cutoff)
            if norm_pc is not None:
                m_clauses.append("LOWER(pc_target) = ?")
                m_params.append(norm_pc)
            m_where = f"WHERE {' AND '.join(m_clauses)}" if m_clauses else ""
            cur_m = self._conn.execute(f"DELETE FROM activity_murmur_log {m_where}", m_params)
            deleted_murmurs = int(cur_m.rowcount)

            # 2) episodes (triggers automatically keep episodes_fts in sync)
            deleted_episodes = 0
            if delete_local_episodes:
                if cutoff is not None:
                    cur_e = self._conn.execute(
                        "DELETE FROM episodes WHERE updated_at >= ? OR started_at >= ?",
                        (cutoff, cutoff),
                    )
                else:
                    cur_e = self._conn.execute("DELETE FROM episodes")
                deleted_episodes = int(cur_e.rowcount)

            # 3) optional chat_turns
            deleted_chat_turns = 0
            if include_chat_turns:
                if cutoff is not None:
                    cur_c = self._conn.execute(
                        "DELETE FROM chat_turns WHERE created_at >= ?",
                        (cutoff,),
                    )
                else:
                    cur_c = self._conn.execute("DELETE FROM chat_turns")
                deleted_chat_turns = int(cur_c.rowcount)

            self._conn.commit()

        return {
            "deleted_murmurs": deleted_murmurs,
            "deleted_episodes": deleted_episodes,
            "deleted_chat_turns": deleted_chat_turns,
            "total_deleted": deleted_murmurs + deleted_episodes + deleted_chat_turns,
        }

    # --- Secretary Commitments (v0.10.0) ---

    def create_commitment(
        self,
        commitment_id: str,
        title: str,
        detail: str = "",
        status: str = "open",
        priority: str = "normal",
        due_at: float | None = None,
        remind_at: float | None = None,
        trigger_mode: str = "any_pause",
        project_tag: str = "",
        source: str = "chat",
        created_at: float | None = None,
    ) -> dict[str, Any]:
        """秘書の約束・タスクを新規作成（全文字列スクラブ済）して辞書を返す。"""
        cid = str(commitment_id or "").strip()
        if not cid:
            raise ValueError("commitment_id must be non-empty")
        clean_title = _scrub_commitment_text(title, max_len=240)
        if not clean_title:
            raise ValueError("title must be non-empty")
        clean_detail = _scrub_commitment_text(detail, max_len=800)
        clean_tag = _scrub_commitment_text(project_tag, max_len=64)
        st = status if status in _COMMITMENT_VALID_STATUSES else "open"
        prio = priority if priority in _COMMITMENT_VALID_PRIORITIES else "normal"
        trig = trigger_mode if trigger_mode in _COMMITMENT_VALID_TRIGGERS else "any_pause"
        src = str(source or "chat").strip().lower()[:32] or "chat"
        now = float(created_at) if created_at is not None else time.time()
        due_val = float(due_at) if due_at is not None else None
        rem_val = float(remind_at) if remind_at is not None else None
        completed_val = now if st == "done" else None

        with self._lock:
            self._conn.execute(
                """
                INSERT INTO secretary_commitments (
                    commitment_id, title, detail, status, priority,
                    due_at, remind_at, trigger_mode, project_tag, source,
                    remind_count, last_reminded_at, created_at, updated_at, completed_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0, 0.0, ?, ?, ?)
                """,
                (
                    cid,
                    clean_title,
                    clean_detail,
                    st,
                    prio,
                    due_val,
                    rem_val,
                    trig,
                    clean_tag,
                    src,
                    now,
                    now,
                    completed_val,
                ),
            )
            self._conn.commit()
            row = self._conn.execute(
                "SELECT * FROM secretary_commitments WHERE commitment_id = ?",
                (cid,),
            ).fetchone()
            return dict(row) if row is not None else {}

    def get_commitment(self, commitment_id: str) -> dict[str, Any] | None:
        """commitment_id で単一のタスクを取得する。"""
        cid = str(commitment_id or "").strip()
        if not cid:
            return None
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM secretary_commitments WHERE commitment_id = ?",
                (cid,),
            ).fetchone()
            return dict(row) if row is not None else None

    def list_commitments(
        self,
        status: str = "open",
        limit: int = 30,
    ) -> list[dict[str, Any]]:
        """タスク一覧を取得する（status='open' は open+snoozed を返す）。"""
        st = str(status or "open").strip().lower()
        lim = max(1, min(200, int(limit)))
        order_sql = (
            "ORDER BY "
            "CASE priority WHEN 'high' THEN 0 WHEN 'normal' THEN 1 ELSE 2 END ASC, "
            "CASE WHEN remind_at IS NULL THEN 1 ELSE 0 END ASC, "
            "remind_at ASC, created_at DESC LIMIT ?"
        )
        with self._lock:
            if st == "all":
                rows = self._conn.execute(
                    f"SELECT * FROM secretary_commitments {order_sql}",
                    (lim,),
                ).fetchall()
            elif st == "open":
                rows = self._conn.execute(
                    f"SELECT * FROM secretary_commitments WHERE status IN ('open', 'snoozed') {order_sql}",
                    (lim,),
                ).fetchall()
            else:
                rows = self._conn.execute(
                    f"SELECT * FROM secretary_commitments WHERE status = ? {order_sql}",
                    (st, lim),
                ).fetchall()
            return [dict(r) for r in rows]

    def update_commitment_status(
        self,
        commitment_id: str,
        *,
        status: str | None = None,
        remind_at: float | None = None,
        due_at: float | None = None,
        priority: str | None = None,
        title: str | None = None,
        detail: str | None = None,
        trigger_mode: str | None = None,
        project_tag: str | None = None,
        remind_count_delta: int = 0,
        last_reminded_at: float | None = None,
        completed_at: float | None = None,
        clear_completed_at: bool = False,
        clear_remind_at: bool = False,
        updated_at: float | None = None,
    ) -> dict[str, Any] | None:
        """タスクの状態・時刻・メタデータを更新して更新後の辞書を返す。"""
        cid = str(commitment_id or "").strip()
        if not cid:
            return None
        now = float(updated_at) if updated_at is not None else time.time()
        sets: list[str] = ["updated_at = ?"]
        params: list[Any] = [now]

        if status is not None:
            if status not in _COMMITMENT_VALID_STATUSES:
                raise ValueError(f"Invalid commitment status: {status!r}")
            sets.append("status = ?")
            params.append(status)
        if clear_remind_at:
            sets.append("remind_at = NULL")
        elif remind_at is not None:
            sets.append("remind_at = ?")
            params.append(float(remind_at))
        if due_at is not None:
            sets.append("due_at = ?")
            params.append(float(due_at))
        if priority is not None:
            if priority not in _COMMITMENT_VALID_PRIORITIES:
                raise ValueError(f"Invalid commitment priority: {priority!r}")
            sets.append("priority = ?")
            params.append(priority)
        if title is not None:
            clean_t = _scrub_commitment_text(title, max_len=240)
            if clean_t:
                sets.append("title = ?")
                params.append(clean_t)
        if detail is not None:
            sets.append("detail = ?")
            params.append(_scrub_commitment_text(detail, max_len=800))
        if trigger_mode is not None and trigger_mode in _COMMITMENT_VALID_TRIGGERS:
            sets.append("trigger_mode = ?")
            params.append(trigger_mode)
        if project_tag is not None:
            sets.append("project_tag = ?")
            params.append(_scrub_commitment_text(project_tag, max_len=64))
        if int(remind_count_delta) != 0:
            sets.append("remind_count = MAX(0, remind_count + ?)")
            params.append(int(remind_count_delta))
        if last_reminded_at is not None:
            sets.append("last_reminded_at = ?")
            params.append(float(last_reminded_at))
        if clear_completed_at:
            sets.append("completed_at = NULL")
        elif completed_at is not None:
            sets.append("completed_at = ?")
            params.append(float(completed_at))

        params.append(cid)
        with self._lock:
            cur = self._conn.execute(
                f"UPDATE secretary_commitments SET {', '.join(sets)} WHERE commitment_id = ?",
                params,
            )
            if int(cur.rowcount) <= 0:
                return None
            self._conn.commit()
            row = self._conn.execute(
                "SELECT * FROM secretary_commitments WHERE commitment_id = ?",
                (cid,),
            ).fetchone()
            return dict(row) if row is not None else None

    def due_commitments_for_reminder(
        self,
        now_ts: float,
        *,
        include_micro_pause: bool = True,
        cooldown_sec: float = 1800.0,
        limit: int = 10,
    ) -> list[dict[str, Any]]:
        """現在リマインド候補となるタスクを優先度・期限順に返す。"""
        now = float(now_ts)
        cd = max(0.0, float(cooldown_sec))
        lim = max(1, min(50, int(limit)))
        with self._lock:
            if include_micro_pause:
                rows = self._conn.execute(
                    """
                    SELECT * FROM secretary_commitments
                    WHERE status IN ('open', 'snoozed')
                      AND (last_reminded_at <= 0.0 OR (? - last_reminded_at) >= ?)
                      AND (
                            (remind_at IS NOT NULL AND remind_at <= ?)
                         OR (status = 'open' AND remind_at IS NULL AND trigger_mode IN ('micro_pause', 'any_pause'))
                      )
                    ORDER BY
                        CASE WHEN remind_at IS NOT NULL THEN 0 ELSE 1 END ASC,
                        CASE priority WHEN 'high' THEN 0 WHEN 'normal' THEN 1 ELSE 2 END ASC,
                        remind_at ASC,
                        created_at ASC
                    LIMIT ?
                    """,
                    (now, cd, now, lim),
                ).fetchall()
            else:
                rows = self._conn.execute(
                    """
                    SELECT * FROM secretary_commitments
                    WHERE status IN ('open', 'snoozed')
                      AND (last_reminded_at <= 0.0 OR (? - last_reminded_at) >= ?)
                      AND remind_at IS NOT NULL AND remind_at <= ?
                    ORDER BY
                        CASE priority WHEN 'high' THEN 0 WHEN 'normal' THEN 1 ELSE 2 END ASC,
                        remind_at ASC,
                        created_at ASC
                    LIMIT ?
                    """,
                    (now, cd, now, lim),
                ).fetchall()
            return [dict(r) for r in rows]

    def count_commitments_window(
        self,
        cutoff_ts: float,
    ) -> dict[str, int]:
        """ダイジェスト用の未完了件数・直近完了件数を高速集計する。"""
        with self._lock:
            open_row = self._conn.execute(
                "SELECT COUNT(*) AS cnt FROM secretary_commitments WHERE status IN ('open', 'snoozed')"
            ).fetchone()
            done_row = self._conn.execute(
                "SELECT COUNT(*) AS cnt FROM secretary_commitments WHERE status = 'done' AND completed_at IS NOT NULL AND completed_at >= ?",
                (float(cutoff_ts),),
            ).fetchone()
            return {
                "open_count": int(open_row["cnt"]) if open_row else 0,
                "completed_window_count": int(done_row["cnt"]) if done_row else 0,
            }

    def delete_commitment(self, commitment_id: str) -> bool:
        """タスクを物理削除する。削除できれば True を返す。"""
        cid = str(commitment_id or "").strip()
        if not cid:
            return False
        with self._lock:
            cur = self._conn.execute(
                "DELETE FROM secretary_commitments WHERE commitment_id = ?",
                (cid,),
            )
            self._conn.commit()
            return int(cur.rowcount) > 0

    # --- Error Resolutions Memory (v0.11.0) ---

    def upsert_error_resolution(
        self,
        fingerprint: str,
        error_kind: str,
        error_summary: str,
        resolution_note: str,
        *,
        file_hint: str = "",
        project_tag: str = "",
        now_ts: float | None = None,
    ) -> dict[str, Any]:
        """エラー指紋に対する解決策メモをスクラブ済みで登録・更新する。"""
        fp = _scrub_commitment_text(fingerprint, max_len=64)
        if not fp:
            raise ValueError("fingerprint must be non-empty")
        clean_note = _scrub_commitment_text(resolution_note, max_len=600)
        if not clean_note:
            raise ValueError("resolution_note must be non-empty")
        clean_kind = _scrub_commitment_text(error_kind or "generic_error", max_len=64) or "generic_error"
        clean_summary = _scrub_commitment_text(error_summary or clean_kind, max_len=320)
        clean_file = _scrub_commitment_text(file_hint, max_len=160)
        clean_proj = _scrub_commitment_text(project_tag, max_len=64)
        now = float(now_ts) if now_ts is not None else time.time()

        with self._lock:
            self._conn.execute(
                """
                INSERT INTO error_resolutions (
                    fingerprint, error_kind, error_summary, file_hint,
                    resolution_note, project_tag, hit_count, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, 1, ?, ?)
                ON CONFLICT(fingerprint) DO UPDATE SET
                    error_kind = excluded.error_kind,
                    error_summary = excluded.error_summary,
                    file_hint = CASE WHEN excluded.file_hint != '' THEN excluded.file_hint ELSE error_resolutions.file_hint END,
                    resolution_note = excluded.resolution_note,
                    project_tag = CASE WHEN excluded.project_tag != '' THEN excluded.project_tag ELSE error_resolutions.project_tag END,
                    hit_count = error_resolutions.hit_count + 1,
                    updated_at = excluded.updated_at
                """,
                (fp, clean_kind, clean_summary, clean_file, clean_note, clean_proj, now, now),
            )
            self._conn.commit()
            row = self._conn.execute(
                "SELECT * FROM error_resolutions WHERE fingerprint = ?",
                (fp,),
            ).fetchone()
            return dict(row) if row is not None else {}

    def find_error_resolution(
        self,
        *,
        fingerprint: str = "",
        error_kind: str = "",
        error_summary: str = "",
    ) -> dict[str, Any] | None:
        """指紋完全一致 → 同一 error_kind + exception トークン類似一致の順で過去解決メモを < 2 ms 照会する。"""
        fp = str(fingerprint or "").strip()
        kind = str(error_kind or "").strip()
        summary = str(error_summary or "").strip().lower()
        with self._lock:
            if fp:
                row = self._conn.execute(
                    "SELECT * FROM error_resolutions WHERE fingerprint = ?",
                    (fp,),
                ).fetchone()
                if row is not None:
                    out = dict(row)
                    out["match_type"] = "exact_fingerprint"
                    return out

            if kind or summary:
                if kind:
                    rows = self._conn.execute(
                        "SELECT * FROM error_resolutions WHERE error_kind = ? ORDER BY updated_at DESC LIMIT 20",
                        (kind,),
                    ).fetchall()
                else:
                    rows = self._conn.execute(
                        "SELECT * FROM error_resolutions ORDER BY updated_at DESC LIMIT 20"
                    ).fetchall()
                if not rows:
                    return None
                q_tokens = {
                    tok
                    for tok in re.findall(r"[a-z0-9_]{3,}", summary)
                    if tok not in ("error", "exception", "line", "file", "traceback")
                }
                best: tuple[float, dict[str, Any]] | None = None
                for r in rows:
                    rd = dict(r)
                    cand_sum = str(rd.get("error_summary") or "").lower()
                    if summary and cand_sum and (summary in cand_sum or cand_sum in summary):
                        rd["match_type"] = "similar_summary"
                        return rd
                    c_tokens = {
                        tok
                        for tok in re.findall(r"[a-z0-9_]{3,}", cand_sum)
                        if tok not in ("error", "exception", "line", "file", "traceback")
                    }
                    if q_tokens and c_tokens:
                        overlap = len(q_tokens & c_tokens) / max(1, min(len(q_tokens), len(c_tokens)))
                        if overlap >= 0.5 and (best is None or overlap > best[0]):
                            rd["match_type"] = "similar_tokens"
                            best = (overlap, rd)
                if best is not None:
                    return best[1]
        return None

    def list_error_resolutions(self, limit: int = 30) -> list[dict[str, Any]]:
        """登録済みエラー解決メモ一覧を更新降順で返す。"""
        lim = max(1, min(200, int(limit)))
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM error_resolutions ORDER BY updated_at DESC LIMIT ?",
                (lim,),
            ).fetchall()
            return [dict(r) for r in rows]

    def delete_error_resolution(self, fingerprint: str) -> bool:
        """指定指紋の解決メモを削除する。"""
        fp = str(fingerprint or "").strip()
        if not fp:
            return False
        with self._lock:
            cur = self._conn.execute(
                "DELETE FROM error_resolutions WHERE fingerprint = ?",
                (fp,),
            )
            self._conn.commit()
            return int(cur.rowcount) > 0

    # --- Working Memory Snapshot KV (v0.11.0) ---

    def upsert_working_memory_slot(
        self,
        slot_key: str,
        payload: dict[str, Any],
        expires_at: float,
        *,
        updated_at: float | None = None,
    ) -> None:
        """構造化ワーキングメモリの 1 スロットを軽量 KV 永続化する。"""
        key = str(slot_key or "").strip()
        if not key:
            return
        now = float(updated_at) if updated_at is not None else time.time()
        payload_json = json.dumps(payload, ensure_ascii=False)
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO working_memory_state (slot_key, payload_json, expires_at, updated_at)
                VALUES (?, ?, ?, ?)
                ON CONFLICT(slot_key) DO UPDATE SET
                    payload_json = excluded.payload_json,
                    expires_at = excluded.expires_at,
                    updated_at = excluded.updated_at
                """,
                (key, payload_json, float(expires_at), now),
            )
            self._conn.commit()

    def load_working_memory_slots(self, *, now_ts: float | None = None) -> dict[str, dict[str, Any]]:
        """有効期限内のワーキングメモリスロットのみを読み込む。"""
        now = float(now_ts) if now_ts is not None else time.time()
        out: dict[str, dict[str, Any]] = {}
        with self._lock:
            rows = self._conn.execute(
                "SELECT slot_key, payload_json, expires_at, updated_at FROM working_memory_state WHERE expires_at > ?",
                (now,),
            ).fetchall()
            for r in rows:
                try:
                    data = json.loads(str(r["payload_json"]))
                    if isinstance(data, dict):
                        out[str(r["slot_key"])] = {
                            "payload": data,
                            "expires_at": float(r["expires_at"]),
                            "updated_at": float(r["updated_at"]),
                        }
                except Exception:
                    continue
        return out

    def delete_working_memory_slot(self, slot_key: str) -> bool:
        """指定スロットを DB から削除する。"""
        key = str(slot_key or "").strip()
        if not key:
            return False
        with self._lock:
            cur = self._conn.execute(
                "DELETE FROM working_memory_state WHERE slot_key = ?",
                (key,),
            )
            self._conn.commit()
            return int(cur.rowcount) > 0

    def clear_working_memory_slots(self) -> int:
        """全ワーキングメモリスロットを DB から削除する。"""
        with self._lock:
            cur = self._conn.execute("DELETE FROM working_memory_state")
            self._conn.commit()
            return int(cur.rowcount)

    # --- Daily Focus Plans & Morning Briefing Ledger (v0.12.0) ---

    def get_daily_focus_plan(self, plan_date: str | None = None) -> dict[str, Any] | None:
        """指定日（既定はローカル当日 YYYY-MM-DD）のフォーカス目標・作戦会議記録を取得する。"""
        pdate = str(plan_date or time.strftime("%Y-%m-%d", time.localtime())).strip()[:10]
        if not pdate:
            return None
        with self._lock:
            row = self._conn.execute(
                """
                SELECT plan_date, focus_goal, project_tag, status, briefed_at, last_kind, updated_at
                FROM daily_focus_plans
                WHERE plan_date = ?
                """,
                (pdate,),
            ).fetchone()
            if row is None:
                return None
            return {
                "plan_date": str(row["plan_date"]),
                "focus_goal": str(row["focus_goal"] or ""),
                "project_tag": str(row["project_tag"] or ""),
                "status": str(row["status"] or "active"),
                "briefed_at": float(row["briefed_at"] or 0.0),
                "last_kind": str(row["last_kind"] or "morning"),
                "updated_at": float(row["updated_at"] or 0.0),
            }

    def upsert_daily_focus_plan(
        self,
        *,
        plan_date: str | None = None,
        focus_goal: str | None = None,
        project_tag: str | None = None,
        status: str | None = None,
        briefed_at: float | None = None,
        last_kind: str | None = None,
        now_ts: float | None = None,
    ) -> dict[str, Any]:
        """日次フォーカス目標を非破壊・スクラブ済で保存／更新する。"""
        now = float(now_ts) if now_ts is not None else time.time()
        pdate = str(plan_date or time.strftime("%Y-%m-%d", time.localtime(now))).strip()[:10]
        existing = self.get_daily_focus_plan(pdate) or {
            "plan_date": pdate,
            "focus_goal": "",
            "project_tag": "",
            "status": "active",
            "briefed_at": 0.0,
            "last_kind": "morning",
            "updated_at": now,
        }
        new_goal = (
            _scrub_commitment_text(focus_goal, max_len=160)
            if focus_goal is not None
            else str(existing["focus_goal"])
        )
        new_proj = (
            _scrub_commitment_text(project_tag, max_len=64)
            if project_tag is not None
            else str(existing["project_tag"])
        )
        norm_status = str(status if status is not None else existing["status"]).strip().lower()
        if norm_status not in ("active", "achieved", "carried_over"):
            norm_status = "active"
        new_briefed = float(briefed_at) if briefed_at is not None else float(existing["briefed_at"])
        norm_kind = str(last_kind if last_kind is not None else existing["last_kind"]).strip().lower()
        if norm_kind not in ("morning", "resume", "manual"):
            norm_kind = "morning"

        with self._lock:
            self._conn.execute(
                """
                INSERT INTO daily_focus_plans (
                    plan_date, focus_goal, project_tag, status, briefed_at, last_kind, updated_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(plan_date) DO UPDATE SET
                    focus_goal = excluded.focus_goal,
                    project_tag = excluded.project_tag,
                    status = excluded.status,
                    briefed_at = excluded.briefed_at,
                    last_kind = excluded.last_kind,
                    updated_at = excluded.updated_at
                """,
                (pdate, new_goal, new_proj, norm_status, new_briefed, norm_kind, now),
            )
            self._conn.commit()
        return {
            "plan_date": pdate,
            "focus_goal": new_goal,
            "project_tag": new_proj,
            "status": norm_status,
            "briefed_at": new_briefed,
            "last_kind": norm_kind,
            "updated_at": now,
        }

    def mark_daily_briefed(
        self,
        *,
        plan_date: str | None = None,
        kind: str = "morning",
        now_ts: float | None = None,
    ) -> dict[str, Any]:
        """当日の作戦会議実施時刻・種別を記録する（既存 focus_goal / status は保持）。"""
        now = float(now_ts) if now_ts is not None else time.time()
        return self.upsert_daily_focus_plan(
            plan_date=plan_date,
            briefed_at=now,
            last_kind=kind,
            now_ts=now,
        )

    def close(self) -> None:
        """SQLite 接続を閉じる。"""
        with self._lock:
            self._conn.close()


__all__ = ["EpisodesDB"]
