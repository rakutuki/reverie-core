"""エピソード記憶・対話履歴・癖学習・Mod 監査ログの SQLite WAL + FTS5 永続層。"""

from __future__ import annotations

import json
import re
import sqlite3
import threading
import time
from pathlib import Path
from typing import Any

_DEBOUNCE_SEC = 120.0
_FTS_TOKEN_RE = re.compile(r"[^\w]+", re.UNICODE)


def _safe_fts_query(query: str) -> str:
    tokens = [tok for tok in _FTS_TOKEN_RE.split(query.strip()) if tok]
    if not tokens:
        return ""
    return " OR ".join(f'"{tok}"' for tok in tokens)


class EpisodesDB:
    """Reverie Core のローカル記憶・学習データストア（SQLite WAL + FTS5）。"""

    def __init__(self, db_path: Path) -> None:
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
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

    def count_episodes(self) -> int:
        """記録済みエピソード総数を返す。"""
        with self._lock:
            row = self._conn.execute("SELECT COUNT(*) AS cnt FROM episodes").fetchone()
            return int(row["cnt"]) if row is not None else 0

    def close(self) -> None:
        """SQLite 接続を閉じる。"""
        with self._lock:
            self._conn.close()


__all__ = ["EpisodesDB"]
