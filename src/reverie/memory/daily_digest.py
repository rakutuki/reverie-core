"""Multi-PC daily activity digest, self-study growth aggregator & safe .aimod crystallization.

- Pure Python stdlib only (zero extra dependencies, zero GPU).
- Aggregates `episodes`, `activity_murmur_log`, `corpus_file_index`, `user_preference_profile`,
  `chat_turns`, and `MultiPcMesh` in < 15 ms with strict zero-PII / zero-raw-OS-path scrubbing.
- Prioritizes user-confirmed / user-corrected activity labels (`feedback_verdict` in `confirm`/`correct`).
- Strictly enforces the C: 100.0 GB `STORAGE_FLOOR_FREEZE` hard floor (0 bytes written when frozen)
  and `ModGovernor` vault boundaries (`distribution_tier="private_local"`, `authored_by="reverie-core"`).
"""

from __future__ import annotations

import functools
import json
import os
import re
import time
from pathlib import Path
from typing import Any

from reverie.memory.corpus_taxonomy import _strip_os_usernames_from_text, get_genre_label
from reverie.memory.episodes_db import EpisodesDB
from reverie.senses.privacy_filter import scrub_sensitive_text

_WIN_DRIVE_PATH_RE = re.compile(r"[A-Za-z]:[\\/][^\s\"'<>|]+")
_POSIX_ABS_PATH_RE = re.compile(r"(?:^|(?<=[\s(\['\"]))/(?:home|Users|mnt|var|opt|srv|etc|root)/[^\s\"'<>|]+")
_MULTI_SPACE_RE = re.compile(r"\s+")

_NODE_DISPLAY_LABELS: dict[str, dict[str, str]] = {
    "ja": {
        "notebook": "ノートPC",
        "local": "ノートPC",
        "desktop": "デスクトップPC",
        "ubuntu": "Ubuntu機",
    },
    "en": {
        "notebook": "Notebook",
        "local": "Notebook",
        "desktop": "Desktop PC",
        "ubuntu": "Ubuntu",
    },
}

_APP_CATEGORY_MAP: tuple[tuple[tuple[str, ...], str, str], ...] = (
    (("code", "cursor", "devenv", "pycharm", "rider", "idea", "zed", "nvim", "vim", "antigravity"), "開発・エディタ", "Coding & IDE"),
    (("chrome", "msedge", "firefox", "brave", "vivaldi", "arc", "opera"), "ブラウザ調査・AI相談", "Browser & AI Chat"),
    (("powershell", "pwsh", "wt", "windowsterminal", "cmd", "bash"), "ターミナル・運用", "Terminal & Ops"),
    (("blender", "unity", "unreal", "ue5", "godot", "vseeface", "live2d"), "3D・ゲーム制作", "3D & Game Dev"),
    (("obsidian", "notion", "winword", "typora", "notepad"), "執筆・ドキュメント", "Writing & Docs"),
    (("steam", "epicgames", "riot", "ffxiv", "eldenring", "monsterhunter", "valorant", "apex"), "ゲーム", "Gaming"),
)


def _node_label(node_id: str, lang: str) -> str:
    norm_lang = "ja" if str(lang or "ja").strip().lower().startswith("ja") else "en"
    key = str(node_id or "notebook").strip().lower()
    return _NODE_DISPLAY_LABELS[norm_lang].get(key, key)


@functools.lru_cache(maxsize=512)
def _clean_digest_text_cached(raw: str, max_len: int) -> str:
    if not raw:
        return ""
    out = _strip_os_usernames_from_text(scrub_sensitive_text(raw))
    out = _WIN_DRIVE_PATH_RE.sub("<PATH>", out)
    out = _POSIX_ABS_PATH_RE.sub("<PATH>", out)
    out = _MULTI_SPACE_RE.sub(" ", out).strip()
    if max_len > 0 and len(out) > max_len:
        out = out[: max_len - 1].rstrip() + "…"
    return out


def _clean_digest_text(text: str, *, max_len: int = 240) -> str:
    """Apply strict PII, OS-username, private-IP, and raw OS path scrubbing."""
    raw = str(text or "")
    if not raw:
        return ""
    return _clean_digest_text_cached(raw, int(max_len))


def _categorize_app(app_exe: str, lang: str) -> str:
    norm_lang = "ja" if str(lang or "ja").strip().lower().startswith("ja") else "en"
    base = str(app_exe or "").strip().replace("\\", "/").rsplit("/", 1)[-1].lower()
    stem = base[:-4] if base.endswith(".exe") else base
    for tokens, ja_lbl, en_lbl in _APP_CATEGORY_MAP:
        if any(tok in stem for tok in tokens):
            return ja_lbl if norm_lang == "ja" else en_lbl
    clean_base = _clean_digest_text(base or "app", max_len=40)
    return clean_base or ("その他アプリ" if norm_lang == "ja" else "Other App")


def _atomic_write_text(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = path.with_name(f".{path.name}.tmp")
    with tmp_path.open("w", encoding="utf-8", newline="\n") as fh:
        fh.write(text)
        fh.flush()
        os.fsync(fh.fileno())
    os.replace(tmp_path, path)


def _dir_size_bytes(path: Path) -> int:
    if not path.exists():
        return 0
    total = 0
    for item in path.rglob("*"):
        try:
            if item.is_file():
                total += item.stat().st_size
        except OSError:
            continue
    return total


def _format_window_label(hours: float, lang: str) -> str:
    is_ja = lang == "ja"
    h = float(hours)
    if h <= 1.5:
        return "直近1時間" if is_ja else "the past hour"
    if h <= 24.5:
        if abs(h - 24.0) < 0.6:
            return "ここ24時間" if is_ja else "the last 24 hours"
        return f"ここ{h:g}時間" if is_ja else f"the last {h:g} hours"
    days = round(h / 24.0, 1)
    if abs(days - round(days)) < 0.05:
        d_int = int(round(days))
        return f"ここ{d_int}日間" if is_ja else f"the last {d_int} days"
    return f"ここ{days:g}日間" if is_ja else f"the last {days:g} days"


class DailyDigestEngine:
    """Builds zero-PII daily/window digests across multi-PC logs, self-study shards & user habits."""

    def __init__(
        self,
        *,
        db: EpisodesDB,
        multi_pc_mesh: Any = None,
        governor: Any = None,
        telemetry: Any = None,
        engram: Any = None,
        privacy: Any = None,
        runtime_dir: Path | None = None,
        managed_mods_dir: Path | None = None,
    ) -> None:
        self.db = db
        self.multi_pc_mesh = multi_pc_mesh
        self.governor = governor
        self.telemetry = telemetry
        self.engram = engram
        self.privacy = privacy
        self.runtime_dir = Path(runtime_dir) if runtime_dir is not None else None
        self.managed_mods_dir = Path(managed_mods_dir) if managed_mods_dir is not None else None

    def _is_episode_private(self, ep: dict[str, Any]) -> bool:
        if self.privacy is None:
            return False
        app_exe = str(ep.get("app_exe") or "")
        title = str(ep.get("window_title") or "")
        try:
            decision = self.privacy.check_window(app_exe, title, precheck_mode="cached_fast")
            return bool(getattr(decision, "blocked", False))
        except Exception:
            return False

    def build_daily_digest(
        self,
        hours: float = 24.0,
        *,
        pc_target: str | None = None,
        lang: str = "ja",
        now_ts: float | None = None,
    ) -> dict[str, Any]:
        """Aggregate multi-PC activities, self-study growth, habits, narrative & prompt block in < 15 ms."""
        t0 = time.perf_counter()
        now = float(now_ts) if now_ts is not None else time.time()
        h_val = max(0.25, min(720.0, float(hours)))
        cutoff = now - h_val * 3600.0
        norm_lang = "ja" if str(lang or "ja").strip().lower().startswith("ja") else "en"
        pc_filter = str(pc_target).strip().lower() if pc_target is not None and str(pc_target).strip() else None

        nodes_out: dict[str, dict[str, Any]] = {}

        def _ensure_node(nid: str) -> dict[str, Any]:
            key = str(nid or "notebook").strip().lower() or "notebook"
            if key == "local":
                key = "notebook"
            if key not in nodes_out:
                nodes_out[key] = {
                    "node_id": key,
                    "node_label": _node_label(key, norm_lang),
                    "total_dwell_min": 0.0,
                    "deep_focus_ratio": 0.0,
                    "focus_breakdown_min": {},
                    "top_projects": [],
                    "top_app_categories": [],
                    "activities": [],
                    "mesh_online": None,
                    "mesh_state": "",
                }
            return nodes_out[key]

        # 1) Local episodes (notebook)
        if pc_filter is None or pc_filter in ("notebook", "local"):
            ep_rows = self.db.list_episodes_since(cutoff, limit=500)
            proj_sec: dict[str, float] = {}
            cat_sec: dict[str, float] = {}
            focus_sec: dict[str, float] = {}
            total_sec = 0.0
            deep_sec = 0.0

            for ep in ep_rows:
                if self._is_episode_private(ep):
                    continue
                dur = max(0.0, float(ep.get("duration_sec") or 0.0))
                # Give short-lived screen/window records a minimal floor if duration is 0
                eff_dur = dur if dur > 0.0 else 15.0
                total_sec += eff_dur
                f_state = str(ep.get("focus_state") or "MICRO_PAUSE")
                focus_sec[f_state] = focus_sec.get(f_state, 0.0) + eff_dur
                if f_state in ("DEEP_FLOW", "IMMERSIVE_LOCK"):
                    deep_sec += eff_dur

                raw_proj = str(ep.get("active_project") or "").strip()
                if raw_proj:
                    clean_proj = _clean_digest_text(raw_proj, max_len=48)
                    if clean_proj and clean_proj != "<PATH>":
                        proj_sec[clean_proj] = proj_sec.get(clean_proj, 0.0) + eff_dur

                app_cat = _categorize_app(str(ep.get("app_exe") or ""), norm_lang)
                cat_sec[app_cat] = cat_sec.get(app_cat, 0.0) + eff_dur

            if total_sec > 0.0:
                nb = _ensure_node("notebook")
                nb["total_dwell_min"] = round(total_sec / 60.0, 1)
                nb["deep_focus_ratio"] = round(deep_sec / total_sec, 3) if total_sec > 0.0 else 0.0
                nb["focus_breakdown_min"] = {
                    k: round(v / 60.0, 1) for k, v in sorted(focus_sec.items(), key=lambda kv: -kv[1])
                }
                nb["top_projects"] = [
                    {"project": k, "minutes": round(v / 60.0, 1)}
                    for k, v in sorted(proj_sec.items(), key=lambda kv: (-kv[1], kv[0]))[:5]
                ]
                nb["top_app_categories"] = [
                    {"category": k, "minutes": round(v / 60.0, 1)}
                    for k, v in sorted(cat_sec.items(), key=lambda kv: (-kv[1], kv[0]))[:5]
                ]

        # 2) Multi-PC activity_murmur_log (excluding study_progress; prioritizing confirm/correct)
        murmur_rows = self.db.list_activity_murmurs_since(
            cutoff,
            pc_target=pc_filter,
            exclude_kind="study_progress",
            limit=300,
        )
        per_node_act: dict[str, dict[str, dict[str, Any]]] = {}
        for m in murmur_rows:
            nid = str(m.get("pc_target") or "notebook").strip().lower() or "notebook"
            if nid == "local":
                nid = "notebook"
            verdict = str(m.get("feedback_verdict") or "").strip().lower()
            if verdict == "dismiss":
                continue
            corrected = _clean_digest_text(str(m.get("corrected_activity") or ""), max_len=120)
            inferred = _clean_digest_text(str(m.get("inferred_activity") or ""), max_len=120)
            act_label = corrected if (verdict == "correct" and corrected) else (corrected or inferred)
            if not act_label:
                continue
            genre = str(m.get("inferred_genre") or "general").strip().lower()
            confirmed = verdict in ("confirm", "correct")
            ts = float(m.get("feedback_at") or m.get("created_at") or 0.0)

            bucket = per_node_act.setdefault(nid, {})
            key_norm = act_label.lower()
            if key_norm not in bucket:
                bucket[key_norm] = {
                    "activity": act_label,
                    "genre": genre,
                    "genre_label": get_genre_label(genre, lang=norm_lang),
                    "confirmed": confirmed,
                    "verdict": verdict,
                    "count": 1,
                    "latest_at": ts,
                }
            else:
                entry = bucket[key_norm]
                entry["count"] = int(entry["count"]) + 1
                entry["latest_at"] = max(float(entry["latest_at"]), ts)
                if confirmed and not entry["confirmed"]:
                    entry["confirmed"] = True
                    entry["verdict"] = verdict
                    entry["activity"] = act_label
                    entry["genre"] = genre
                    entry["genre_label"] = get_genre_label(genre, lang=norm_lang)

        for nid, act_map in per_node_act.items():
            node = _ensure_node(nid)
            # Prioritize corrected > confirmed > unconfirmed, then count, then latest_at
            ranked = sorted(
                act_map.values(),
                key=lambda x: (
                    2 if x["verdict"] == "correct" else (1 if x["confirmed"] else 0),
                    int(x["count"]),
                    float(x["latest_at"]),
                ),
                reverse=True,
            )
            node["activities"] = ranked[:6]

        # Enrich with live Multi-PC mesh state (zero raw hostnames)
        if self.multi_pc_mesh is not None:
            try:
                mesh_st = self.multi_pc_mesh.get_status(refresh=False)
                mesh_nodes = mesh_st.get("nodes") if isinstance(mesh_st, dict) else {}
                if isinstance(mesh_nodes, dict):
                    for nid, mnode in mesh_nodes.items():
                        if pc_filter and nid != pc_filter:
                            continue
                        if nid in nodes_out and isinstance(mnode, dict):
                            nodes_out[nid]["mesh_online"] = bool(mnode.get("online", False))
                            nodes_out[nid]["mesh_state"] = str(mnode.get("activity_state") or "")
            except Exception:
                pass

        # Deterministic node order: notebook -> desktop -> ubuntu -> alphabetical
        order_rank = {"notebook": 0, "desktop": 1, "ubuntu": 2}
        ordered_nodes = {
            k: nodes_out[k]
            for k in sorted(nodes_out.keys(), key=lambda x: (order_rank.get(x, 99), x))
        }

        # 3) Self-study growth from corpus_file_index
        growth_raw = self.db.get_corpus_growth_summary(hours=h_val, now_ts=now_ts)
        top_genres = [
            {
                "genre": g["genre"],
                "genre_label": get_genre_label(g["genre"], lang=norm_lang),
                "count": int(g["count"]),
            }
            for g in (growth_raw.get("window_by_genre") or [])[:5]
        ]
        overall_genres = [
            {
                "genre": g["genre"],
                "genre_label": get_genre_label(g["genre"], lang=norm_lang),
                "count": int(g["count"]),
            }
            for g in (growth_raw.get("overall_by_genre") or [])[:5]
        ]
        top_projects = [
            {
                "project_tag": _clean_digest_text(str(p["project_tag"]), max_len=32),
                "genre": str(p["genre"]),
                "genre_label": get_genre_label(str(p["genre"]), lang=norm_lang),
                "count": int(p["count"]),
            }
            for p in (growth_raw.get("top_projects") or [])[:5]
        ]
        rep_shards = [
            str(s["mod_id"]) for s in (growth_raw.get("representative_shards") or [])[:5] if s.get("mod_id")
        ]
        self_study_growth = {
            "new_or_updated_files": int(growth_raw.get("new_or_updated_files") or 0),
            "total_indexed_files": int(growth_raw.get("total_indexed_files") or 0),
            "total_shards": int(growth_raw.get("total_shards") or 0),
            "top_genres": top_genres,
            "overall_top_genres": overall_genres,
            "top_projects": top_projects,
            "representative_shards": rep_shards,
        }

        # 4) Confirmed habits & chat turns
        raw_prefs = self.db.list_preferences()
        ranked_prefs = sorted(
            raw_prefs,
            key=lambda p: (
                int(p.get("pinned") or 0),
                float(p.get("confidence") or 0.0),
                int(p.get("evidence_count") or 0),
            ),
            reverse=True,
        )[:4]
        top_habits = [
            {
                "pref_key": str(p.get("pref_key") or ""),
                "category": str(p.get("category") or ""),
                "display_label": _clean_digest_text(str(p.get("display_label") or ""), max_len=64),
                "pref_value": _clean_digest_text(str(p.get("pref_value") or ""), max_len=140),
                "confidence": round(float(p.get("confidence") or 0.0), 3),
                "pinned": bool(p.get("pinned")),
            }
            for p in ranked_prefs
        ]
        chat_turns_count = self.db.count_chat_turns_since(cutoff)
        confirmed_habits_and_topics = {
            "habits": top_habits,
            "chat_turns_count": int(chat_turns_count),
        }

        # 4.5) Secretary commitments summary (v0.10.0)
        cmt_counts = self.db.count_commitments_window(cutoff)
        open_commitments = self.db.list_commitments(status="open", limit=5)
        secretary_commitments = {
            "open_count": int(cmt_counts.get("open_count") or 0),
            "completed_window_count": int(cmt_counts.get("completed_window_count") or 0),
            "items": [
                {
                    "commitment_id": str(c.get("commitment_id") or ""),
                    "title": _clean_digest_text(str(c.get("title") or ""), max_len=100),
                    "priority": str(c.get("priority") or "normal"),
                    "status": str(c.get("status") or "open"),
                    "trigger_mode": str(c.get("trigger_mode") or "micro_pause"),
                    "remind_at": c.get("remind_at"),
                    "due_at": c.get("due_at"),
                }
                for c in open_commitments[:5]
            ],
        }

        # 4.6) Daily focus plan (v0.12.0 Morning Briefing continuity)
        daily_focus_plan: dict[str, Any] | None = None
        if callable(getattr(self.db, "get_daily_focus_plan", None)):
            try:
                pdate = time.strftime("%Y-%m-%d", time.localtime(now))
                raw_plan = self.db.get_daily_focus_plan(pdate)
                if isinstance(raw_plan, dict) and raw_plan.get("focus_goal"):
                    daily_focus_plan = {
                        "plan_date": str(raw_plan.get("plan_date") or pdate),
                        "focus_goal": _clean_digest_text(str(raw_plan.get("focus_goal") or ""), max_len=120),
                        "project_tag": _clean_digest_text(str(raw_plan.get("project_tag") or ""), max_len=48),
                        "status": str(raw_plan.get("status") or "active"),
                        "briefed_at": float(raw_plan.get("briefed_at") or 0.0),
                    }
            except Exception:
                daily_focus_plan = None

        # 5) Deterministic warm narrative summary (3-5 concise sentences, JA/EN)
        narrative_summary = self._build_narrative(
            hours=h_val,
            nodes=ordered_nodes,
            growth=self_study_growth,
            habits_info=confirmed_habits_and_topics,
            commitments_info=secretary_commitments,
            daily_focus_plan=daily_focus_plan,
            lang=norm_lang,
        )

        # 6) Compact < 700-char prompt digest block for :18080 NPU
        prompt_digest_block = self._build_prompt_digest_block(
            hours=h_val,
            nodes=ordered_nodes,
            growth=self_study_growth,
            habits_info=confirmed_habits_and_topics,
            commitments_info=secretary_commitments,
            daily_focus_plan=daily_focus_plan,
            lang=norm_lang,
            max_chars=680,
        )

        elapsed_ms = (time.perf_counter() - t0) * 1000.0
        return {
            "status": "ok",
            "hours": round(h_val, 2),
            "pc_target": pc_filter,
            "lang": norm_lang,
            "generated_at": round(now, 3),
            "latency_ms": round(elapsed_ms, 3),
            "multi_pc_activities": {
                "nodes": ordered_nodes,
                "active_pc_count": len(ordered_nodes),
            },
            "self_study_growth": self_study_growth,
            "confirmed_habits_and_topics": confirmed_habits_and_topics,
            "secretary_commitments": secretary_commitments,
            "daily_focus_plan": daily_focus_plan,
            "narrative_summary": narrative_summary,
            "prompt_digest_block": prompt_digest_block,
        }

    def _build_narrative(
        self,
        *,
        hours: float,
        nodes: dict[str, dict[str, Any]],
        growth: dict[str, Any],
        habits_info: dict[str, Any],
        commitments_info: dict[str, Any] | None = None,
        daily_focus_plan: dict[str, Any] | None = None,
        lang: str,
    ) -> str:
        is_ja = lang == "ja"
        win_lbl = _format_window_label(hours, lang)
        sentences: list[str] = []

        # Sentence 1-2: Multi-PC activities
        pc_clauses: list[str] = []
        for nid, nd in nodes.items():
            lbl = str(nd.get("node_label") or nid)
            acts = nd.get("activities") or []
            projs = nd.get("top_projects") or []
            cats = nd.get("top_app_categories") or []
            dwell_min = float(nd.get("total_dwell_min") or 0.0)
            if acts:
                act_names = [f"『{a['activity']}』" if is_ja else f'"{a["activity"]}"' for a in acts[:2]]
                joined_a = "・".join(act_names) if is_ja else " and ".join(act_names)
                if dwell_min >= 1.0:
                    if is_ja:
                        pc_clauses.append(f"{lbl}では{joined_a}（約{dwell_min:.0f}分）")
                    else:
                        pc_clauses.append(f"on {lbl} you spent ~{dwell_min:.0f}m on {joined_a}")
                else:
                    if is_ja:
                        pc_clauses.append(f"{lbl}では{joined_a}")
                    else:
                        pc_clauses.append(f"on {lbl} you worked on {joined_a}")
            elif projs:
                p_str = "・".join(p["project"] for p in projs[:2]) if is_ja else ", ".join(p["project"] for p in projs[:2])
                if is_ja:
                    pc_clauses.append(f"{lbl}で {p_str}（約{dwell_min:.0f}分）")
                else:
                    pc_clauses.append(f"on {lbl} in {p_str} (~{dwell_min:.0f}m)")
            elif cats and dwell_min >= 1.0:
                c_str = cats[0]["category"]
                if is_ja:
                    pc_clauses.append(f"{lbl}で{c_str}（約{dwell_min:.0f}分）")
                else:
                    pc_clauses.append(f"on {lbl} doing {c_str} (~{dwell_min:.0f}m)")

        if pc_clauses:
            if is_ja:
                sentences.append(f"{win_lbl}は、" + "、".join(pc_clauses) + "を中心に進めていたね！")
            else:
                sentences.append(f"Over {win_lbl}, " + "; ".join(pc_clauses) + ".")
        else:
            if is_ja:
                sentences.append(f"{win_lbl}は大きな行動ログの記録は少なめだったよ。")
            else:
                sentences.append(f"Activity logs were quiet over {win_lbl}.")

        # Sentence 3: Self-study progress
        new_cnt = int(growth.get("new_or_updated_files") or 0)
        tot_cnt = int(growth.get("total_indexed_files") or 0)
        top_g = growth.get("top_genres") or growth.get("overall_top_genres") or []
        if new_cnt > 0:
            g_part = ""
            if top_g:
                g0 = top_g[0]
                g_part = (
                    f"特に「{g0['genre_label']}」（{g0['count']}件）のシャードが育っているよ。"
                    if is_ja
                    else f"especially in {g0['genre_label']} ({g0['count']} files)."
                )
            if is_ja:
                sentences.append(
                    f"裏での自己学習も新しく {new_cnt:,} 件（累計 {tot_cnt:,} 件）進んで、{g_part}"
                    if g_part
                    else f"裏での自己学習も新しく {new_cnt:,} 件（累計 {tot_cnt:,} 件）進んだよ。"
                )
            else:
                sentences.append(
                    f"Background self-study indexed {new_cnt:,} new/updated files ({tot_cnt:,} total), {g_part}"
                    if g_part
                    else f"Background self-study indexed {new_cnt:,} new/updated files ({tot_cnt:,} total)."
                )
        elif tot_cnt > 0:
            g_note = f"（最多ジャンル: {top_g[0]['genre_label']}）" if (is_ja and top_g) else (
                f" (top genre: {top_g[0]['genre_label']})" if top_g else ""
            )
            if is_ja:
                sentences.append(f"自己学習コーパスは現在累計 {tot_cnt:,} 件が索引済みだよ{g_note}。")
            else:
                sentences.append(f"Your self-study corpus currently holds {tot_cnt:,} indexed files{g_note}.")

        # Sentence 4: Confirmed habits & conversation count
        habits = habits_info.get("habits") or []
        chat_cnt = int(habits_info.get("chat_turns_count") or 0)
        if habits:
            h0 = habits[0]
            if is_ja:
                sentences.append(f"覚えておく作業習慣としては「{h0['pref_value']}」が定着してきているよ。")
            else:
                sentences.append(f"Your top learned habit is: {h0['pref_value']}.")
        elif chat_cnt > 0:
            if is_ja:
                sentences.append(f"この期間に {chat_cnt} 件の対話も重ねてきたね。")
            else:
                sentences.append(f"We also exchanged {chat_cnt} chat messages in this window.")

        # Sentence 5: Secretary commitments progress & remaining reminders
        cmt = commitments_info or {}
        open_c = int(cmt.get("open_count") or 0)
        done_c = int(cmt.get("completed_window_count") or 0)
        cmt_items = cmt.get("items") or []
        if done_c > 0 and open_c > 0:
            top_title = str(cmt_items[0]["title"]) if cmt_items else ""
            if is_ja:
                extra = f"（次は『{top_title}』）" if top_title else ""
                sentences.append(f"約束タスクは {done_c} 件完了できたね、おつかれさま！残りは {open_c} 件だよ{extra}。")
            else:
                extra = f' (next: "{top_title}")' if top_title else ""
                sentences.append(f"You completed {done_c} task(s)—nice work! {open_c} open reminder(s) remain{extra}.")
        elif done_c > 0:
            if is_ja:
                sentences.append(f"約束タスクも {done_c} 件きちんと完了できたね、おつかれさま！")
            else:
                sentences.append(f"You also completed {done_c} task(s) in this period—great job!")
        elif open_c > 0:
            top_title = str(cmt_items[0]["title"]) if cmt_items else ""
            if is_ja:
                extra = f"（まずは『{top_title}』）" if top_title else ""
                sentences.append(f"今預かっている約束・タスクは {open_c} 件あるよ{extra}。")
            else:
                extra = f' (top: "{top_title}")' if top_title else ""
                sentences.append(f"You have {open_c} open task(s) on your list{extra}.")

        # Sentence 6: Morning focus goal continuity (v0.12.0)
        if isinstance(daily_focus_plan, dict) and daily_focus_plan.get("focus_goal"):
            fg = str(daily_focus_plan["focus_goal"])
            st = str(daily_focus_plan.get("status") or "active")
            if st == "achieved":
                if is_ja:
                    sentences.append(f"朝決めた今日の目標『{fg}』も達成できたね、おつかれさま！")
                else:
                    sentences.append(f'You also achieved today\'s focus goal "{fg}"—awesome work!')
            else:
                if is_ja:
                    sentences.append(f"朝決めた今日の目標『{fg}』も引き続き見守っているよ。")
                else:
                    sentences.append(f'Your focus goal for today ("{fg}") is still pinned on our board.')

        return _clean_digest_text(" ".join(sentences), max_len=640)

    def _build_prompt_digest_block(
        self,
        *,
        hours: float,
        nodes: dict[str, dict[str, Any]],
        growth: dict[str, Any],
        habits_info: dict[str, Any],
        commitments_info: dict[str, Any] | None = None,
        daily_focus_plan: dict[str, Any] | None = None,
        lang: str,
        max_chars: int = 680,
    ) -> str:
        win_lbl = _format_window_label(hours, lang)
        lines: list[str] = [f"[DailyDigest {win_lbl}]"]
        for nid, nd in nodes.items():
            lbl = str(nd.get("node_label") or nid)
            parts: list[str] = []
            dwell = float(nd.get("total_dwell_min") or 0.0)
            if dwell >= 1.0:
                df = int(round(float(nd.get("deep_focus_ratio") or 0.0) * 100))
                parts.append(f"{dwell:.0f}m(focus {df}%)")
            projs = nd.get("top_projects") or []
            if projs:
                parts.append("proj=" + ",".join(f"{p['project']}({p['minutes']:.0f}m)" for p in projs[:2]))
            acts = nd.get("activities") or []
            if acts:
                a_items = [
                    (f"*{a['activity']}" if a.get("confirmed") else str(a["activity"]))
                    for a in acts[:3]
                ]
                parts.append("act=" + " / ".join(a_items))
            if parts:
                lines.append(f"- {lbl}: " + "; ".join(parts))

        new_cnt = int(growth.get("new_or_updated_files") or 0)
        tot_cnt = int(growth.get("total_indexed_files") or 0)
        shards_cnt = int(growth.get("total_shards") or 0)
        top_g = growth.get("top_genres") or growth.get("overall_top_genres") or []
        g_str = ", ".join(f"{g['genre_label']}:{g['count']}" for g in top_g[:3])
        lines.append(f"- SelfStudy: +{new_cnt} new (total {tot_cnt}, shards {shards_cnt})" + (f" [{g_str}]" if g_str else ""))

        habits = habits_info.get("habits") or []
        if habits:
            h_str = " / ".join(h["pref_value"][:55] for h in habits[:2])
            lines.append(f"- Habits: {h_str}")

        chat_cnt = int(habits_info.get("chat_turns_count") or 0)
        if chat_cnt > 0:
            lines.append(f"- ChatTurns: {chat_cnt}")

        cmt = commitments_info or {}
        open_c = int(cmt.get("open_count") or 0)
        done_c = int(cmt.get("completed_window_count") or 0)
        if open_c > 0 or done_c > 0:
            titles = [str(it.get("title") or "")[:36] for it in (cmt.get("items") or [])[:3] if it.get("title")]
            t_part = " [" + " / ".join(titles) + "]" if titles else ""
            lines.append(f"- Commitments: open={open_c}, done={done_c}{t_part}")

        if isinstance(daily_focus_plan, dict) and daily_focus_plan.get("focus_goal"):
            lines.append(
                f"- DailyFocus({daily_focus_plan.get('status', 'active')}): {str(daily_focus_plan['focus_goal'])[:64]}"
            )

        # Preserve newlines while applying strict per-line scrub & hard < 700 cap
        clean_lines = [_clean_digest_text(ln, max_len=200) for ln in lines if ln.strip()]
        out = "\n".join(clean_lines)
        budget = min(695, max(160, int(max_chars)))
        if len(out) > budget:
            out = out[: budget - 1].rstrip() + "…"
        return out

    def build_compact_activity_snapshot(
        self,
        *,
        hours: float = 6.0,
        max_chars: int = 350,
        lang: str = "ja",
        now_ts: float | None = None,
    ) -> str:
        """Build a <= 350-char Layer-B multi-PC activity & habit snapshot for normal /v1/chat turns."""
        now = float(now_ts) if now_ts is not None else time.time()
        cutoff = now - max(0.25, float(hours)) * 3600.0
        norm_lang = "ja" if str(lang or "ja").strip().lower().startswith("ja") else "en"
        budget = max(80, min(350, int(max_chars)))

        lines: list[str] = []

        # Recent multi-PC murmurs (confirmed/corrected prioritized)
        murmurs = self.db.list_activity_murmurs_since(cutoff, exclude_kind="study_progress", limit=40)
        by_pc: dict[str, str] = {}
        for m in murmurs:
            verdict = str(m.get("feedback_verdict") or "").lower()
            if verdict == "dismiss":
                continue
            nid = str(m.get("pc_target") or "notebook").strip().lower() or "notebook"
            if nid == "local":
                nid = "notebook"
            act = _clean_digest_text(
                str(m.get("corrected_activity") or "") if verdict == "correct" else str(m.get("corrected_activity") or m.get("inferred_activity") or ""),
                max_len=64,
            )
            if not act:
                continue
            if nid not in by_pc or verdict in ("confirm", "correct"):
                by_pc[nid] = act
        if by_pc:
            pc_str = " / ".join(f"{_node_label(k, norm_lang)}: {v}" for k, v in list(by_pc.items())[:3])
            lines.append(("直近マルチPC活動: " if norm_lang == "ja" else "Recent multi-PC: ") + pc_str)

        # Recent local episode top project
        eps = self.db.list_episodes_since(cutoff, limit=80)
        proj_sec: dict[str, float] = {}
        for ep in eps:
            if self._is_episode_private(ep):
                continue
            pr = _clean_digest_text(str(ep.get("active_project") or ""), max_len=36)
            if pr and pr != "<PATH>":
                proj_sec[pr] = proj_sec.get(pr, 0.0) + max(10.0, float(ep.get("duration_sec") or 0.0))
        if proj_sec:
            top_p = sorted(proj_sec.items(), key=lambda kv: -kv[1])[:2]
            p_str = ", ".join(f"{k}({v/60.0:.0f}m)" for k, v in top_p)
            lines.append(("直近作業: " if norm_lang == "ja" else "Recent work: ") + p_str)

        # Top 1-2 confirmed habits
        prefs = sorted(
            self.db.list_preferences(),
            key=lambda p: (int(p.get("pinned") or 0), float(p.get("confidence") or 0.0)),
            reverse=True,
        )[:2]
        if prefs:
            h_str = " / ".join(_clean_digest_text(str(p.get("pref_value") or ""), max_len=55) for p in prefs if p.get("pref_value"))
            if h_str:
                lines.append(("習慣: " if norm_lang == "ja" else "Habits: ") + h_str)

        if not lines:
            return ""
        out = "\n".join(lines)
        if len(out) > budget:
            out = out[: budget - 1].rstrip() + "…"
        return out

    def crystallize_daily_digest(
        self,
        *,
        hours: float = 24.0,
        pc_target: str | None = None,
        lang: str = "ja",
        digest: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Persist a scrubbed daily digest cartridge under runtime/managed_mods/ honoring the C: 100GB floor."""
        # Hard-floor guard BEFORE any directory creation or write (0 bytes written when frozen)
        if self.telemetry is not None:
            snap = self.telemetry.sample()
            if getattr(snap, "storage_freeze_active", False):
                return {
                    "status": "frozen_disk_floor",
                    "storage_freeze_active": True,
                    "storage_freeze_reason": str(
                        getattr(snap, "storage_freeze_reason", "disk_below_hard_floor")
                    ),
                    "effective_free_gb": float(getattr(snap, "effective_free_gb", 0.0)),
                    "disk_hard_floor_gb": float(getattr(snap, "disk_hard_floor_gb", 0.0)),
                    "bytes_written": 0,
                    "mod_id": None,
                }

        if self.governor is None or self.managed_mods_dir is None:
            return {
                "status": "skipped",
                "reason": "governor_not_configured",
                "bytes_written": 0,
                "mod_id": None,
            }

        data = digest if isinstance(digest, dict) else self.build_daily_digest(
            hours=hours,
            pc_target=pc_target,
            lang=lang,
        )
        ymd = time.strftime("%Y%m%d", time.localtime())
        mod_id = f"reverie.journal.daily_{ymd}"
        mod_dir = self.governor.assert_path_in_vault(self.managed_mods_dir / f"{mod_id}.aimod")
        mod_dir.mkdir(parents=True, exist_ok=True)

        md_lines = [
            f"# Reverie Daily Digest ({ymd})",
            "",
            f"- Window hours: {data.get('hours', hours)}",
            f"- Generated at: {time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime())}",
            "",
            "## Summary",
            "",
            _clean_digest_text(str(data.get("narrative_summary") or ""), max_len=1000),
            "",
            "## Compact Digest",
            "",
            str(data.get("prompt_digest_block") or ""),
            "",
        ]
        _atomic_write_text(mod_dir / "digest.md", "\n".join(md_lines))
        manifest = {
            "mod_id": mod_id,
            "display_name": f"Reverie Daily Digest {ymd}",
            "lifecycle_tier": "daily_journal",
            "distribution_tier": "private_local",
            "hours": data.get("hours", hours),
            "updated_at": time.time(),
        }
        _atomic_write_text(
            mod_dir / "manifest.json",
            json.dumps(manifest, ensure_ascii=False, indent=2) + "\n",
        )
        self.governor.write_reverie_meta(
            mod_dir=mod_dir,
            mod_id=mod_id,
            lifecycle_tier="daily_journal",
            distribution_tier="private_local",
            importance_score=0.75,
            extra_meta={
                "digest_date": ymd,
                "window_hours": data.get("hours", hours),
                "topic_key": "reverie.journal.daily",
            },
        )
        self.governor.verify_pure_data_directory(mod_dir)
        size_bytes = _dir_size_bytes(mod_dir)
        self.db.record_mod_audit(
            action="consolidate",
            mod_id=mod_id,
            reason="daily_digest_crystallize",
            bytes_delta=size_bytes,
            details={"digest_date": ymd, "window_hours": data.get("hours", hours)},
        )
        if self.engram is not None and not getattr(self.engram, "is_circuit_open", False):
            try:
                self.engram.configure_mods_shelf(
                    add_shelf_dir=str(self.managed_mods_dir.resolve()),
                    rescan=True,
                )
            except Exception:
                pass
        return {
            "status": "ok",
            "storage_freeze_active": False,
            "mod_id": mod_id,
            "lifecycle_tier": "daily_journal",
            "distribution_tier": "private_local",
            "bytes_written": size_bytes,
        }


__all__ = ["DailyDigestEngine"]
