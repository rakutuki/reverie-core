"""アイドル・睡眠時のエピソード記憶結晶化パイプライン（SleepConsolidator）。"""

from __future__ import annotations

import json
import os
import re
import time
from pathlib import Path
from typing import Any

from reverie.memory.engram_client import EngramKernelClient
from reverie.memory.episodes_db import EpisodesDB
from reverie.memory.mod_governor import ModGovernor
from reverie.senses.privacy_filter import scrub_sensitive_text

_SLUG_RE = re.compile(r"[^a-z0-9]+")


def _slugify(name: str) -> str:
    slug = _SLUG_RE.sub("_", (name or "").strip().lower()).strip("_")
    return slug or "general"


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


def _build_staging_markdown(project_name: str, episodes: list[dict[str, Any]]) -> str:
    safe_project = scrub_sensitive_text(project_name)
    lines: list[str] = [
        f"# Reverie Memory Digest: {safe_project}",
        "",
        f"- Episode count: {len(episodes)}",
        f"- Generated at: {time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime())}",
        "",
        "## Episodes",
        "",
    ]
    for ep in episodes:
        app_exe = scrub_sensitive_text(str(ep.get("app_exe", "")))
        title = scrub_sensitive_text(str(ep.get("window_title", "")))
        focus = scrub_sensitive_text(str(ep.get("focus_state", "")))
        source_kind = scrub_sensitive_text(str(ep.get("source_kind", "")))
        duration = round(float(ep.get("duration_sec", 0.0)), 1)
        summary = scrub_sensitive_text(str(ep.get("summary", "")))
        lines.append(
            f"- **[{ep.get('id')}] {app_exe}** (`{focus}`, `{source_kind}`, {duration}s) — {title}"
        )
        if summary:
            lines.append(f"  - {summary}")
    lines.append("")
    return "\n".join(lines)


class SleepConsolidator:
    """未結晶化エピソードを秘密情報スクラブしたうえで隔離 Vault の .aimod へ結晶化する。"""

    def __init__(
        self,
        db: EpisodesDB,
        engram: EngramKernelClient,
        governor: ModGovernor,
        runtime_dir: Path,
        managed_mods_dir: Path,
        p2_retry_backoff_sec: float = 0.3,
        max_p2_retries: int = 2,
        telemetry: Any = None,
        embodied_state: Any = None,
    ) -> None:
        self.telemetry = telemetry
        self.embodied_state = embodied_state
        self.db = db
        self.engram = engram
        self.governor = governor
        self.runtime_dir = Path(runtime_dir)
        self.managed_mods_dir = Path(managed_mods_dir)
        self.p2_retry_backoff_sec = max(0.0, float(p2_retry_backoff_sec))
        self.max_p2_retries = max(0, int(max_p2_retries))

    @staticmethod
    def _is_preempted(res: Any) -> bool:
        if not isinstance(res, dict):
            return False
        return res.get("preempted") is True or str(res.get("status", "")).lower() == "preempted"

    def _wait_scheduler_if_busy(self) -> None:
        if self.p2_retry_backoff_sec > 0.0:
            time.sleep(self.p2_retry_backoff_sec)
        fn = getattr(self.engram, "scheduler_status", None)
        if not callable(fn):
            return
        try:
            sched = fn()
        except Exception:
            return
        if not isinstance(sched, dict):
            return
        if sched.get("busy") or sched.get("p0_active") or sched.get("in_flight_p0"):
            if self.p2_retry_backoff_sec > 0.0:
                time.sleep(self.p2_retry_backoff_sec)

    def _resolve_compiled_mod_dir(
        self,
        compile_res: dict[str, Any],
        default_mod_dir: Path,
    ) -> Path | None:
        safe_expected = default_mod_dir.resolve(strict=False)
        for key in ("out_path", "output_path", "mod_dir", "path"):
            raw = compile_res.get(key)
            if not raw or not isinstance(raw, str):
                continue
            cand = Path(raw).resolve(strict=False)
            if cand == safe_expected and cand.is_dir():
                return cand
        if safe_expected.is_dir():
            return safe_expected
        return None

    def _write_offline_fallback_mod(
        self,
        mod_dir: Path,
        mod_id: str,
        display_name: str,
        markdown_text: str,
        episode_count: int,
    ) -> Path:
        safe_dir = self.governor.assert_path_in_vault(mod_dir)
        safe_dir.mkdir(parents=True, exist_ok=True)
        _atomic_write_text(safe_dir / "memory.md", markdown_text)
        manifest = {
            "mod_id": mod_id,
            "display_name": display_name,
            "source": "sleep_consolidator",
            "offline_fallback": True,
            "episode_count": int(episode_count),
            "created_at": time.time(),
        }
        _atomic_write_text(
            safe_dir / "manifest.json",
            json.dumps(manifest, ensure_ascii=False, indent=2) + "\n",
        )
        return safe_dir

    def run_sleep_cycle(
        self,
        project_filter: str | None = None,
        glossary_curator: Any = None,
    ) -> dict[str, Any]:
        """未結晶化エピソードを集約・スクラブ・.aimod 結晶化し、必要に応じて用語集も結晶化する。"""
        # ハードフロア凍結中は mkdir を含む一切の書き込みより前に即時中断する。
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
                    "consolidated_projects": [],
                    "episode_count": 0,
                    "mods_created": [],
                    "bytes_written": 0,
                }

        episodes = self.db.get_unconsolidated_episodes(project=project_filter)
        if self.embodied_state is not None:
            try:
                self.embodied_state.set_state("consolidating", detail="sleep_cycle")
            except Exception:
                pass
        try:
            return self._run_sleep_cycle_body(episodes, glossary_curator=glossary_curator)
        finally:
            if self.embodied_state is not None:
                try:
                    self.embodied_state.clear_state(expected_state="consolidating")
                except Exception:
                    pass

    def _run_sleep_cycle_body(
        self,
        episodes: list[dict[str, Any]],
        glossary_curator: Any = None,
    ) -> dict[str, Any]:
        staging_dir = self.runtime_dir / "sleep_staging"
        staging_dir.mkdir(parents=True, exist_ok=True)
        self.managed_mods_dir.mkdir(parents=True, exist_ok=True)

        grouped: dict[str, list[dict[str, Any]]] = {}
        for ep in episodes:
            proj = str(ep.get("active_project") or "").strip() or "general"
            grouped.setdefault(proj, []).append(ep)

        mods_created: list[dict[str, Any]] = []
        consolidated_projects: list[str] = []
        preempted_projects: list[str] = []
        offline_fallback_used = False
        total_episodes = 0

        for project_name, group in sorted(grouped.items()):
            if self.telemetry is not None:
                mid_snap = self.telemetry.sample()
                if getattr(mid_snap, "storage_freeze_active", False):
                    return {
                        "status": "frozen_disk_floor",
                        "storage_freeze_active": True,
                        "storage_freeze_reason": str(
                            getattr(mid_snap, "storage_freeze_reason", "disk_below_hard_floor")
                        ),
                        "effective_free_gb": float(getattr(mid_snap, "effective_free_gb", 0.0)),
                        "disk_hard_floor_gb": float(getattr(mid_snap, "disk_hard_floor_gb", 0.0)),
                        "consolidated_projects": consolidated_projects,
                        "episode_count": total_episodes,
                        "mods_created": mods_created,
                        "bytes_written": 0,
                    }
            slug = _slugify(project_name)
            mod_id = f"reverie.topic.{slug}"
            display_name = f"Reverie Topic: {scrub_sensitive_text(project_name)}"
            episode_ids = [int(ep["id"]) for ep in group]

            markdown_text = _build_staging_markdown(project_name, group)
            staging_path = staging_dir / f"{slug}.md"
            _atomic_write_text(staging_path, markdown_text)

            default_mod_dir = self.managed_mods_dir / f"{mod_id}.aimod"
            compile_res: Any = None
            preempted = False
            for attempt in range(self.max_p2_retries + 1):
                compile_res = self.engram.compile_mod(
                    source_path=str(staging_path),
                    mod_id=mod_id,
                    display_name=display_name,
                    out_dir=str(default_mod_dir),
                    mount=False,
                    register_to_shelf=True,
                    priority="p2",
                )
                if not self._is_preempted(compile_res):
                    preempted = False
                    break
                preempted = True
                if attempt < self.max_p2_retries:
                    self._wait_scheduler_if_busy()

            if preempted:
                preempted_projects.append(project_name)
                continue

            total_episodes += len(episode_ids)
            consolidated_projects.append(project_name)

            used_fallback = False
            mod_dir: Path | None = None
            if isinstance(compile_res, dict) and not compile_res.get("offline_degraded"):
                failed = (
                    compile_res.get("status") in ("error", "failed")
                    or compile_res.get("ok") is False
                )
                if not failed:
                    mod_dir = self._resolve_compiled_mod_dir(compile_res, default_mod_dir)

            if mod_dir is None:
                mod_dir = self._write_offline_fallback_mod(
                    mod_dir=default_mod_dir,
                    mod_id=mod_id,
                    display_name=display_name,
                    markdown_text=markdown_text,
                    episode_count=len(episode_ids),
                )
                used_fallback = True
                offline_fallback_used = True

            # 重要度スコアをエピソード数と滞在時間から簡易算出
            total_dwell = sum(float(ep.get("duration_sec", 0.0)) for ep in group)
            importance = round(min(0.95, 0.5 + 0.05 * len(group) + min(0.25, total_dwell / 3600.0)), 4)

            self.governor.write_reverie_meta(
                mod_dir=mod_dir,
                mod_id=mod_id,
                lifecycle_tier="topic_memory",
                source_episode_ids=episode_ids,
                importance_score=importance,
            )
            self.governor.verify_pure_data_directory(mod_dir)
            self.db.mark_episodes_consolidated(episode_ids, mod_id)

            size_bytes = _dir_size_bytes(mod_dir)
            self.db.record_mod_audit(
                action="consolidate",
                mod_id=mod_id,
                reason="sleep_cycle_offline_fallback" if used_fallback else "sleep_cycle",
                bytes_delta=size_bytes,
                details={
                    "project": project_name,
                    "episode_count": len(episode_ids),
                    "staging_path": str(staging_path),
                    "mod_dir": str(mod_dir),
                    "offline_fallback": used_fallback,
                },
            )
            mods_created.append(
                {
                    "project": project_name,
                    "slug": slug,
                    "mod_id": mod_id,
                    "mod_dir": str(mod_dir),
                    "staging_path": str(staging_path),
                    "episode_count": len(episode_ids),
                    "offline_fallback": used_fallback,
                    "size_bytes": size_bytes,
                }
            )

        shelf_sync = self.engram.configure_mods_shelf(
            add_shelf_dir=str(self.managed_mods_dir.resolve()),
            rescan=True,
        )

        glossary_result: Any = None
        if glossary_curator is not None:
            frozen_now = bool(
                self.telemetry is not None
                and getattr(self.telemetry.sample(), "storage_freeze_active", False)
            )
            if not frozen_now:
                glossary_result = glossary_curator.crystallize_scopes_to_aimod()

        if preempted_projects:
            return {
                "status": "preempted_deferred",
                "preempted": True,
                "preempted_projects": preempted_projects,
                "consolidated_projects": consolidated_projects,
                "episode_count": total_episodes,
                "mods_created": mods_created,
                "offline_fallback_used": offline_fallback_used,
                "shelf_sync": shelf_sync,
                "glossary_result": glossary_result,
            }

        return {
            "status": "ok",
            "storage_freeze_active": False,
            "consolidated_projects": consolidated_projects,
            "episode_count": total_episodes,
            "mods_created": mods_created,
            "offline_fallback_used": offline_fallback_used,
            "shelf_sync": shelf_sync,
            "glossary_result": glossary_result,
        }


__all__ = ["SleepConsolidator"]
