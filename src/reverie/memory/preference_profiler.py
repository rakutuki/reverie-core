"""ユーザー嗜好プロファイラ（非侵襲・既存の学習記録のみから合成）。

キー入力・クリップボードは一切取得せず、`episodes` / `presence_affinity` /
`proposal_feedback` / `chat_turns` / `corpus_file_index` の集計結果だけから
嗜好を合成する。ユーザーが Pin した行は上書きせず、忘却操作は永続的に尊重する。
結晶化先 `.aimod` は `runtime/managed_mods/` 配下の純粋データ（private_local）に限定する。
"""

from __future__ import annotations

import getpass
import json
import re
import threading
import time
from pathlib import Path
from typing import Any

from reverie.memory.mod_governor import ModGovernanceViolationError
from reverie.memory.rom_corpus_learner import (
    _SLUG_VALID_RE,
    _atomic_write_text,
    _compile_failed,
    _dir_size_bytes,
    _is_foreign_mod_dir,
    _is_preempted,
    scrub_text_and_home,
)
from reverie.memory.self_study_config import (
    SelfStudyConfigError,
    make_root_slug,
    make_ssh_root_slug,
)

PREFERENCE_MOD_ID = "reverie.persona.user_preferences"
_FORGET_STATE_FILENAME = "preference_forget_state.json"
_SLUG_NON_ALNUM_RE = re.compile(r"[^a-z0-9]+")
_ROOT_HASH_SUFFIX_RE = re.compile(r"_[0-9a-f]{8}$")
_EPISODE_WINDOW = 500
_CHAT_WINDOW = 200
_TOP_APPS = 5
_TOP_HOURS = 3
_TOP_DOMAINS = 8
_TOP_PRESENCE_APPS = 10
_WELCOME_THRESHOLD = 0.65
_QUIET_THRESHOLD = 0.35
_GENERIC_CONTAINER_NAMES: frozenset[str] = frozenset(
    {
        "user_home",
        "users_root",
        "drive_root",
        "root",
        "user_dir",
        "users",
        "desktop",
        "documents",
        "downloads",
        "workspace",
        "workspaces",
        "projects",
        "repos",
        "repositories",
        "src",
        "docs",
        "notes",
        "archive",
        "archives",
    }
    | {f"drive_{c}" for c in "abcdefghijklmnopqrstuvwxyz"}
)


def _os_user_tokens() -> frozenset[str]:
    tokens: set[str] = set()
    raw_list: list[str] = []
    try:
        u = getpass.getuser().strip().lower()
        if u:
            raw_list.append(u)
    except Exception:
        pass
    try:
        hn = Path.home().resolve(strict=False).name.strip().lower()
        if hn:
            raw_list.append(hn)
    except (OSError, RuntimeError):
        pass
    for raw in raw_list:
        tokens.add(raw)
        sanitized = _SLUG_NON_ALNUM_RE.sub("_", raw).strip("_")
        if sanitized:
            tokens.add(sanitized)
    return frozenset(tokens)


def _extract_corpus_domain(rel_path: str, root_stem: str, user_tokens: frozenset[str]) -> str:
    """広域ルートの rel_path から汎用コンテナ名や OS ユーザー名を除いた意味のあるドメイン名を抽出する。"""
    norm_rel = str(rel_path or "").replace("\\", "/").strip("/")
    parts = [p for p in norm_rel.split("/") if p]
    dir_parts = parts[:-1] if len(parts) > 1 else []
    for seg in dir_parts:
        low = seg.strip().lower()
        if not low:
            continue
        if low.startswith("<") and low.endswith(">"):
            continue
        norm_seg = _SLUG_NON_ALNUM_RE.sub("_", low).strip("_")
        if low in _GENERIC_CONTAINER_NAMES or low in user_tokens or norm_seg in user_tokens:
            continue
        return seg.strip()
    stem_low = root_stem.strip().lower()
    stem_norm = _SLUG_NON_ALNUM_RE.sub("_", stem_low).strip("_")
    if (
        stem_low
        and stem_low not in _GENERIC_CONTAINER_NAMES
        and stem_low not in user_tokens
        and stem_norm not in user_tokens
    ):
        return root_stem.strip()
    return ""


def _slugify(text: str) -> str:
    return _SLUG_NON_ALNUM_RE.sub("_", (text or "").strip().lower()).strip("_")[:48] or "unknown"


def _confidence_from_evidence(n: int, base: float = 0.3, scale: float = 40.0) -> float:
    return round(min(0.95, base + max(0, n) / scale), 4)


class PreferenceProfiler:
    """既存の学習記録から嗜好を合成し、任意で .aimod へ結晶化・忘却を管理する。"""

    def __init__(
        self,
        db: Any,
        engram: Any,
        governor: Any,
        telemetry: Any,
        runtime_dir: Path,
        managed_mods_dir: Path,
        rom_learner: Any = None,
        ssh_learner: Any = None,
        multi_pc_mesh: Any = None,
    ) -> None:
        self.db = db
        self.engram = engram
        self.governor = governor
        self.telemetry = telemetry
        self.runtime_dir = Path(runtime_dir)
        self.managed_mods_dir = Path(managed_mods_dir)
        self.rom_learner = rom_learner
        self.ssh_learner = ssh_learner
        self.multi_pc_mesh = multi_pc_mesh
        self._lock = threading.RLock()

    # --- 内部ヘルパー ---

    @property
    def mod_dir(self) -> Path:
        return self.managed_mods_dir / f"{PREFERENCE_MOD_ID}.aimod"

    def _freeze_snapshot(self) -> Any | None:
        if self.telemetry is None:
            return None
        snap = self.telemetry.sample()
        return snap if getattr(snap, "storage_freeze_active", False) else None

    @staticmethod
    def _frozen_result(snap: Any) -> dict[str, Any]:
        return {
            "status": "frozen_disk_floor",
            "storage_freeze_active": True,
            "storage_freeze_reason": str(
                getattr(snap, "storage_freeze_reason", "disk_below_hard_floor")
            ),
            "bytes_written": 0,
        }

    def _forget_state_path(self) -> Path:
        return self.runtime_dir / _FORGET_STATE_FILENAME

    def _load_forget_state(self) -> dict[str, Any]:
        path = self._forget_state_path()
        try:
            with path.open("r", encoding="utf-8") as fh:
                raw = json.load(fh)
        except (OSError, ValueError):
            return {"tombstones": [], "cutoff_ts": 0.0}
        if not isinstance(raw, dict):
            return {"tombstones": [], "cutoff_ts": 0.0}
        tombs = raw.get("tombstones")
        try:
            cutoff = float(raw.get("cutoff_ts", 0.0))
        except (TypeError, ValueError):
            cutoff = 0.0
        return {
            "tombstones": [str(t) for t in tombs] if isinstance(tombs, list) else [],
            "cutoff_ts": cutoff,
        }

    def _save_forget_state(self, state: dict[str, Any]) -> None:
        payload = {
            "tombstones": sorted(set(state.get("tombstones", []))),
            "cutoff_ts": float(state.get("cutoff_ts", 0.0)),
        }
        _atomic_write_text(
            self._forget_state_path(), json.dumps(payload, ensure_ascii=False, indent=2) + "\n"
        )

    # --- 嗜好の合成 ---

    def _synthesize(self, cutoff_ts: float) -> list[dict[str, Any]]:
        """DB の集計から (pref_key, category, label, value, confidence, evidence) 候補を生成する。"""
        out: list[dict[str, Any]] = []

        episodes = [
            ep
            for ep in self.db.list_recent_episodes(_EPISODE_WINDOW)
            if float(ep.get("started_at", 0.0)) > cutoff_ts
        ]

        # workflow.top_apps
        app_dwell: dict[str, float] = {}
        for ep in episodes:
            exe = str(ep.get("app_exe") or "").strip().lower()
            if not exe:
                continue
            app_dwell[exe] = app_dwell.get(exe, 0.0) + max(float(ep.get("duration_sec", 0.0)), 1.0)
        if app_dwell:
            top = sorted(app_dwell.items(), key=lambda kv: (-kv[1], kv[0]))[:_TOP_APPS]
            value = ", ".join(scrub_text_and_home(exe) for exe, _ in top)
            out.append(
                {
                    "pref_key": "workflow.top_apps",
                    "category": "workflow",
                    "display_label": "Frequently used apps",
                    "pref_value": value,
                    "confidence": _confidence_from_evidence(len(episodes)),
                    "evidence_count": len(episodes),
                }
            )

        # schedule.focus_peak_hours
        hour_weight: dict[int, float] = {}
        for ep in episodes:
            ts = float(ep.get("started_at", 0.0))
            if ts <= 0.0:
                continue
            hour = time.localtime(ts).tm_hour
            hour_weight[hour] = hour_weight.get(hour, 0.0) + max(float(ep.get("duration_sec", 0.0)), 1.0)
        if hour_weight:
            top_hours = sorted(hour_weight.items(), key=lambda kv: (-kv[1], kv[0]))[:_TOP_HOURS]
            top_hours.sort(key=lambda kv: kv[0])
            value = ", ".join(f"{h:02d}:00-{(h + 1) % 24:02d}:00" for h, _ in top_hours)
            out.append(
                {
                    "pref_key": "schedule.focus_peak_hours",
                    "category": "schedule",
                    "display_label": "Focus peak hours (local time)",
                    "pref_value": value,
                    "confidence": _confidence_from_evidence(len(episodes)),
                    "evidence_count": len(episodes),
                }
            )

        # interaction.app_presence_<slug>
        pooled: dict[str, list[int]] = {}
        for row in self.db.list_presence_affinities():
            if float(row.get("updated_at", 0.0)) <= cutoff_ts:
                continue
            exe = str(row.get("app_exe") or "").strip().lower()
            if not exe:
                continue
            slot = pooled.setdefault(exe, [0, 0])
            slot[0] += int(row.get("engaged_count", 0))
            slot[1] += int(row.get("ignored_or_dismissed_count", 0))
        ranked = sorted(
            ((exe, e, i) for exe, (e, i) in pooled.items() if e + i > 0),
            key=lambda t: (-(t[1] + t[2]), t[0]),
        )[:_TOP_PRESENCE_APPS]
        for exe, engaged, ignored in ranked:
            evidence = engaged + ignored
            score = (engaged + 1.5) / (evidence + 3.0)
            if score >= _WELCOME_THRESHOLD:
                value = "welcomes chat"
            elif score <= _QUIET_THRESHOLD:
                value = "prefers quiet focus"
            else:
                value = "balanced adaptive"
            out.append(
                {
                    "pref_key": f"interaction.app_presence_{_slugify(Path(scrub_text_and_home(exe)).name)}",
                    "category": "interaction",
                    "display_label": f"Presence style: {scrub_text_and_home(exe)}",
                    "pref_value": value,
                    "confidence": _confidence_from_evidence(evidence, base=0.4, scale=20.0),
                    "evidence_count": evidence,
                }
            )

        # interaction.proposal_receptivity（提案への反応履歴）
        accepted = dismissed = 0
        for fb in self.db.list_proposal_feedback():
            if float(fb.get("updated_at", 0.0)) <= cutoff_ts:
                continue
            accepted += int(fb.get("accepted_count", 0))
            dismissed += int(fb.get("dismissed_count", 0))
        if accepted + dismissed >= 3:
            ratio = accepted / float(accepted + dismissed)
            if ratio >= 0.6:
                value = "receptive to proactive suggestions"
            elif ratio <= 0.3:
                value = "prefers fewer suggestions"
            else:
                value = "selective about suggestions"
            out.append(
                {
                    "pref_key": "interaction.proposal_receptivity",
                    "category": "interaction",
                    "display_label": "Suggestion receptivity",
                    "pref_value": value,
                    "confidence": _confidence_from_evidence(accepted + dismissed, base=0.4, scale=20.0),
                    "evidence_count": accepted + dismissed,
                }
            )

        # topic.active_domains（プロジェクト名・学習ルートのサブフォルダ／スラッグのみ。対話本文は使わない）
        domain_counts: dict[str, int] = {}
        user_tokens = _os_user_tokens()
        for ep in episodes:
            proj = str(ep.get("active_project") or "").strip()
            if proj and proj.lower() not in user_tokens:
                domain_counts[proj] = domain_counts.get(proj, 0) + 1
        for turn in self.db.get_recent_chat_turns(_CHAT_WINDOW):
            if float(turn.get("created_at", 0.0)) <= cutoff_ts:
                continue
            proj = str(turn.get("active_project") or "").strip()
            if proj and proj.lower() not in user_tokens:
                domain_counts[proj] = domain_counts.get(proj, 0) + 1
        for slug in self.db.count_corpus_files_by_root():
            rows = self.db.list_corpus_files(slug, limit=500)
            recent_rows = [r for r in rows if float(r.get("ingested_at", 0.0)) > cutoff_ts]
            if not recent_rows:
                continue
            root_stem = _ROOT_HASH_SUFFIX_RE.sub("", str(slug))
            for r in recent_rows:
                domain = _extract_corpus_domain(str(r.get("rel_path") or ""), root_stem, user_tokens)
                if domain:
                    domain_counts[domain] = domain_counts.get(domain, 0) + 1
        if domain_counts:
            top_domains = sorted(domain_counts.items(), key=lambda kv: (-kv[1], kv[0]))[:_TOP_DOMAINS]
            evidence = sum(c for _, c in top_domains)
            out.append(
                {
                    "pref_key": "topic.active_domains",
                    "category": "topic",
                    "display_label": "Active topics and projects",
                    "pref_value": ", ".join(scrub_text_and_home(n) for n, _ in top_domains),
                    "confidence": _confidence_from_evidence(evidence),
                    "evidence_count": evidence,
                }
            )

        # workflow.multi_pc_nodes（複数 PC が稼働中の場合のみサニタイズ済みエイリアスを記録）
        if self.multi_pc_mesh is not None and hasattr(self.multi_pc_mesh, "online_node_ids"):
            try:
                online_nodes = sorted(set(self.multi_pc_mesh.online_node_ids()))
            except Exception:
                online_nodes = []
            if len(online_nodes) >= 2:
                out.append(
                    {
                        "pref_key": "workflow.multi_pc_nodes",
                        "category": "workflow",
                        "display_label": "Active multi-PC mesh nodes",
                        "pref_value": ", ".join(f"[mesh:{nid}]" for nid in online_nodes),
                        "confidence": _confidence_from_evidence(len(online_nodes), base=0.5, scale=10.0),
                        "evidence_count": len(online_nodes),
                    }
                )

        # workflow.confirmed_activities（実況つぶやきの確認・訂正から学習した行動ラベル）
        if hasattr(self.db, "list_confirmed_activity_murmurs"):
            try:
                confirmed_rows = self.db.list_confirmed_activity_murmurs(cutoff_ts=cutoff_ts, limit=100)
            except Exception:
                confirmed_rows = []
            if confirmed_rows:
                summaries: list[str] = []
                seen_keys: set[str] = set()
                for row in confirmed_rows:
                    act = str(row.get("corrected_activity") or row.get("inferred_activity") or "").strip()
                    if not act:
                        continue
                    pc_t = str(row.get("pc_target") or "notebook").strip()
                    ts_val = float(row.get("feedback_at") or row.get("created_at") or 0.0)
                    hour = time.localtime(ts_val).tm_hour if ts_val > 0.0 else 0
                    slot_start = (hour // 4) * 4
                    slot_end = (slot_start + 4) % 24
                    entry = scrub_text_and_home(f"{slot_start:02d}:00-{slot_end:02d}:00 [{pc_t}]: {act}")
                    if entry not in seen_keys:
                        seen_keys.add(entry)
                        summaries.append(entry)
                    if len(summaries) >= 5:
                        break
                if summaries:
                    out.append(
                        {
                            "pref_key": "workflow.confirmed_activities",
                            "category": "workflow",
                            "display_label": "Confirmed multi-PC activities",
                            "pref_value": "; ".join(summaries),
                            "confidence": _confidence_from_evidence(len(confirmed_rows), base=0.55, scale=15.0),
                            "evidence_count": len(confirmed_rows),
                        }
                    )
        return out

    def refresh_profile(self, crystallize_mod: bool = False) -> dict[str, Any]:
        """嗜好を再合成して DB へ反映し、必要なら .aimod へ結晶化する（Pin 行は保持）。"""
        with self._lock:
            if crystallize_mod:
                snap = self._freeze_snapshot()
                if snap is not None:
                    return self._frozen_result(snap)

            state = self._load_forget_state()
            tombstones = set(state["tombstones"])
            upserted = 0
            kept_pinned = 0
            for cand in self._synthesize(float(state["cutoff_ts"])):
                if cand["pref_key"] in tombstones:
                    continue
                existing = self.db.get_preference(cand["pref_key"])
                if existing is not None and int(existing["pinned"]) == 1:
                    kept_pinned += 1
                    continue
                self.db.upsert_preference(
                    pref_key=cand["pref_key"],
                    category=cand["category"],
                    display_label=scrub_text_and_home(cand["display_label"]),
                    pref_value=scrub_text_and_home(cand["pref_value"]),
                    confidence=cand["confidence"],
                    evidence_count=cand["evidence_count"],
                )
                upserted += 1

            prefs = self.db.list_preferences()
            result: dict[str, Any] = {
                "status": "ok",
                "storage_freeze_active": False,
                "upserted": upserted,
                "kept_pinned": kept_pinned,
                "preference_count": len(prefs),
                "preferences": prefs,
                "crystallized": False,
                "mod": None,
                "bytes_written": 0,
            }
            if crystallize_mod:
                mod_res = self._crystallize(prefs)
                result["mod"] = mod_res
                result["bytes_written"] = int(mod_res.get("bytes_written", 0))
                result["crystallized"] = mod_res.get("status") == "ok"
                if mod_res.get("status") == "frozen_disk_floor":
                    result["status"] = "frozen_disk_floor"
                    result["storage_freeze_active"] = True
                elif mod_res.get("status") == "preempted_deferred":
                    result["status"] = "preempted_deferred"
                    result["preempted"] = True
            return result

    # --- .aimod 結晶化 ---

    @staticmethod
    def _build_markdown(prefs: list[dict[str, Any]]) -> str:
        lines = [
            "# Reverie User Preference Profile",
            "",
            "- Source: non-invasive aggregates only (no keystrokes, no clipboard)",
            f"- Generated at: {time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime())}",
            f"- Preference count: {len(prefs)}",
            "",
        ]
        by_cat: dict[str, list[dict[str, Any]]] = {}
        for p in prefs:
            by_cat.setdefault(str(p["category"]), []).append(p)
        for cat in sorted(by_cat):
            lines.append(f"## {cat}")
            lines.append("")
            for p in by_cat[cat]:
                pin = ", pinned" if int(p.get("pinned", 0)) == 1 else ""
                lines.append(
                    f"- **{p['display_label']}** (`{p['pref_key']}`): {p['pref_value']} "
                    f"(confidence {float(p['confidence']):.2f}, evidence {int(p['evidence_count'])}{pin})"
                )
            lines.append("")
        return scrub_text_and_home("\n".join(lines))

    def _crystallize(self, prefs: list[dict[str, Any]]) -> dict[str, Any]:
        """現在の DB 嗜好から .aimod を（再）生成する。凍結中は 1 バイトも書かない。"""
        snap = self._freeze_snapshot()
        if snap is not None:
            return self._frozen_result(snap)
        if not prefs:
            return {"status": "no_preferences", "bytes_written": 0}

        mod_dir = self.governor.assert_path_in_vault(self.mod_dir)
        if _is_foreign_mod_dir(mod_dir):
            return {"status": "foreign_mod_protected", "mod_id": PREFERENCE_MOD_ID, "bytes_written": 0}

        markdown = self._build_markdown(prefs)
        staging_path = self.runtime_dir / "preference_staging" / "user_preferences.md"
        written = _atomic_write_text(staging_path, markdown)

        res: Any = self.engram.compile_mod(
            source_path=str(staging_path),
            mod_id=PREFERENCE_MOD_ID,
            display_name="Reverie User Preferences",
            out_dir=str(mod_dir),
            mount=False,
            register_to_shelf=True,
            priority="p2",
        )
        if _is_preempted(res):
            return {
                "status": "preempted_deferred",
                "preempted": True,
                "mod_id": PREFERENCE_MOD_ID,
                "bytes_written": written,
            }

        used_fallback = False
        final_dir: Path | None = None
        if not _compile_failed(res) and isinstance(res, dict):
            expected_dir = mod_dir.resolve(strict=False)
            for key in ("out_path", "output_path", "mod_dir", "path"):
                raw = res.get(key)
                if isinstance(raw, str) and raw:
                    cand = Path(raw).resolve(strict=False)
                    if cand == expected_dir and cand.is_dir() and not _is_foreign_mod_dir(cand):
                        final_dir = cand
                        break
            if final_dir is None and expected_dir.is_dir() and not _is_foreign_mod_dir(expected_dir):
                final_dir = expected_dir
        if final_dir is None:
            mod_dir.mkdir(parents=True, exist_ok=True)
            written += _atomic_write_text(mod_dir / "preferences.md", markdown)
            manifest = {
                "mod_id": PREFERENCE_MOD_ID,
                "display_name": "Reverie User Preferences",
                "source": "preference_profiler",
                "offline_fallback": True,
                "preference_count": len(prefs),
                "created_at": time.time(),
            }
            written += _atomic_write_text(
                mod_dir / "manifest.json", json.dumps(manifest, ensure_ascii=False, indent=2) + "\n"
            )
            final_dir = mod_dir
            used_fallback = True

        self.governor.write_reverie_meta(
            mod_dir=final_dir,
            mod_id=PREFERENCE_MOD_ID,
            lifecycle_tier="preference_profile",
            source_episode_ids=[],
            importance_score=0.7,
            distribution_tier="private_local",
        )
        self.governor.verify_pure_data_directory(final_dir)
        size_bytes = _dir_size_bytes(final_dir)
        self.db.record_mod_audit(
            action="preference_profile",
            mod_id=PREFERENCE_MOD_ID,
            reason="preference_offline_fallback" if used_fallback else "preference_crystallize",
            bytes_delta=size_bytes,
            details={"preference_count": len(prefs), "offline_fallback": used_fallback},
        )
        shelf_sync = self.engram.configure_mods_shelf(
            add_shelf_dir=str(self.managed_mods_dir.resolve()),
            rescan=True,
        )
        return {
            "status": "ok",
            "mod_id": PREFERENCE_MOD_ID,
            "mod_dir": str(final_dir),
            "offline_fallback": used_fallback,
            "size_bytes": size_bytes,
            "bytes_written": written,
            "shelf_sync": shelf_sync,
        }

    # --- 忘却 ---

    def _apply_mod_after_forget(self, reason: str) -> dict[str, Any]:
        """嗜好削除後にステージングを掃除し、.aimod を退避（残件 0・凍結中）または再結晶化する。"""
        staging_path = self.runtime_dir / "preference_staging" / "user_preferences.md"
        if staging_path.is_file():
            try:
                staging_path.unlink()
            except OSError:
                pass

        remaining = self.db.list_preferences()
        mod_exists = self.mod_dir.exists()
        info: dict[str, Any] = {"remaining": len(remaining), "mod_action": "none"}
        if not mod_exists:
            return info
        snap = self._freeze_snapshot()
        if not remaining or snap is not None:
            try:
                res = self.governor.safe_trash_mod(PREFERENCE_MOD_ID, reason=reason)
                info["mod_action"] = "trashed"
                info["trash_name"] = res.get("trash_name")
                if snap is not None:
                    info["storage_freeze_active"] = True
            except ModGovernanceViolationError as exc:
                info["mod_action"] = "trash_refused"
                info["error"] = scrub_text_and_home(str(exc))
            return info
        mod_res = self._crystallize(remaining)
        info["mod_action"] = "refreshed" if mod_res.get("status") == "ok" else str(mod_res.get("status"))
        if mod_res.get("status") == "preempted_deferred":
            info["mod_stale"] = True
        return info

    def forget_preference(self, pref_key: str) -> dict[str, Any]:
        """嗜好を 1 件忘却する（再合成でも復活しない）。残件 0 なら .aimod をゴミ箱へ退避する。"""
        with self._lock:
            deleted = self.db.delete_preference(pref_key)
            state = self._load_forget_state()
            if str(pref_key) not in state["tombstones"]:
                state["tombstones"].append(str(pref_key))
                self._save_forget_state(state)
            info = self._apply_mod_after_forget("user_forget_preference")
            return {"status": "ok", "pref_key": str(pref_key), "deleted": bool(deleted), **info}

    def forget_all_preferences(self, keep_pinned: bool = False) -> dict[str, Any]:
        """嗜好を一括忘却する。過去の学習記録は以後の再合成で参照しない（カットオフ設定）。"""
        with self._lock:
            if keep_pinned:
                deleted = self.db.clear_unpinned_preferences()
            else:
                deleted = self.db.clear_all_preferences()
            self._save_forget_state({"tombstones": [], "cutoff_ts": time.time()})
            info = self._apply_mod_after_forget("user_forget_preference")
            return {"status": "ok", "deleted_count": int(deleted), "keep_pinned": bool(keep_pinned), **info}

    def forget_study_root(
        self,
        root_path_or_slug: str,
        self_study_config: Any,
        remove_config: bool = True,
    ) -> dict[str, Any]:
        """学習ルートの索引・ステージング・結晶化 .aimod を忘却し、必要なら設定からも除去する。"""
        raw = str(root_path_or_slug or "").strip()
        if not raw or "\x00" in raw:
            return {"status": "error", "error": "empty_or_invalid_root"}

        slug = ""
        matched_root: str | None = None
        is_ssh_root = False
        matched_ssh_alias: str | None = None

        ssh_roots = list(getattr(self_study_config, "remote_ssh_roots", []) or [])
        raw_low = raw.lower()
        for entry in ssh_roots:
            try:
                s_slug = make_ssh_root_slug(entry["alias"], entry["ssh_target"], entry["remote_path"])
            except Exception:
                continue
            combo = f"{entry['ssh_target']}:{entry['remote_path']}".lower()
            if raw == s_slug or raw_low == s_slug or raw_low == entry["alias"] or raw_low == combo:
                slug = s_slug
                matched_ssh_alias = entry["alias"]
                is_ssh_root = True
                break

        if not slug:
            roots = list(getattr(self_study_config, "study_roots", []) or [])
            raw_norm = raw.replace("/", "\\").rstrip("\\").lower()
            for root in roots:
                try:
                    root_slug = make_root_slug(root)
                except (OSError, ValueError):
                    continue
                if raw == root_slug or str(root).replace("/", "\\").rstrip("\\").lower() == raw_norm:
                    slug, matched_root = root_slug, str(root)
                    break

        if not slug:
            if _SLUG_VALID_RE.match(raw):
                slug = raw
                if slug.startswith("ssh_"):
                    is_ssh_root = True
            else:
                try:
                    slug = make_root_slug(raw)
                except (OSError, ValueError):
                    return {"status": "error", "error": "unresolvable_root"}
        if not _SLUG_VALID_RE.match(slug):
            return {"status": "error", "error": "invalid_slug"}

        corpus_lock = getattr(self.rom_learner, "corpus_lock", None) or getattr(
            self.ssh_learner, "corpus_lock", None
        )
        with self._lock:
            if corpus_lock is not None:
                corpus_lock.acquire()
            try:
                if is_ssh_root and self.ssh_learner is not None:
                    if hasattr(self.ssh_learner, "forget_root_state"):
                        try:
                            self.ssh_learner.forget_root_state(slug, alias=matched_ssh_alias)
                        except Exception:
                            pass
                elif self.rom_learner is not None:
                    if hasattr(self.rom_learner, "forget_root_state"):
                        try:
                            self.rom_learner.forget_root_state(slug)
                        except Exception:
                            pass
                    else:
                        if hasattr(self.rom_learner, "_rejected_cache"):
                            try:
                                self.rom_learner._rejected_cache.clear()
                            except Exception:
                                pass
                        if hasattr(self.rom_learner, "_bucket_cursor"):
                            try:
                                self.rom_learner._bucket_cursor.pop(slug, None)
                            except Exception:
                                pass
                config_removed = False
                config_error: str | None = None
                if remove_config:
                    try:
                        if is_ssh_root:
                            self_study_config.update({"remove_ssh_root": matched_ssh_alias or raw})
                        else:
                            self_study_config.update({"remove_root": matched_root or raw})
                        config_removed = True
                    except SelfStudyConfigError as exc:
                        config_error = scrub_text_and_home(str(exc))

                deleted_rows = self.db.delete_corpus_root(slug)

                staging_removed = False
                staging_dir = (self.runtime_dir / "rom_staging").resolve(strict=False)
                if staging_dir.is_dir():
                    for cand in sorted(staging_dir.glob(f"{slug}*.md")):
                        res_cand = cand.resolve(strict=False)
                        if not res_cand.is_relative_to(staging_dir) or not res_cand.is_file():
                            continue
                        if res_cand.name == f"{slug}.md" or res_cand.name.startswith(f"{slug}."):
                            try:
                                res_cand.unlink()
                                staging_removed = True
                            except OSError:
                                pass

                mod_id = f"reverie.rom.{slug}"
                mod_action = "none"
                mod_error: str | None = None
                trashed_mods: list[str] = []
                matching_mod_ids: list[str] = []
                legacy_dir = self.managed_mods_dir / f"{mod_id}.aimod"
                if legacy_dir.exists():
                    matching_mod_ids.append(mod_id)
                if self.managed_mods_dir.is_dir():
                    shard_prefix = f"{mod_id}."
                    for entry in sorted(self.managed_mods_dir.iterdir(), key=lambda p: p.name):
                        if entry.name.startswith(shard_prefix) and entry.name.endswith(".aimod"):
                            matching_mod_ids.append(entry.name[: -len(".aimod")])

                for mid in matching_mod_ids:
                    try:
                        self.governor.safe_trash_mod(mid, reason="user_forget_study_root")
                        trashed_mods.append(mid)
                        mod_action = "trashed"
                    except ModGovernanceViolationError as exc:
                        if mod_action != "trashed":
                            mod_action = "trash_refused"
                        mod_error = scrub_text_and_home(str(exc))
            finally:
                if corpus_lock is not None:
                    corpus_lock.release()

            result: dict[str, Any] = {
                "status": "ok",
                "root_slug": slug,
                "config_removed": config_removed,
                "deleted_index_rows": int(deleted_rows),
                "staging_removed": staging_removed,
                "mod_id": trashed_mods[0] if trashed_mods else mod_id,
                "trashed_mods": trashed_mods,
                "mod_action": mod_action,
            }
            if config_error:
                result["config_error"] = config_error
            if mod_error:
                result["mod_error"] = mod_error
            return result


__all__ = ["PreferenceProfiler"]
