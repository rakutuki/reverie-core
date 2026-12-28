"""プロジェクト切替時の .aimod 先回りマウントと 2-Slot LoRA 予算正規化。"""

from __future__ import annotations

import re
import threading
from pathlib import Path
from typing import Any

from reverie.memory.engram_client import EngramKernelClient

_SLUG_NON_ALNUM_RE = re.compile(r"[^a-z0-9]+")


def _slugify(name: str) -> str:
    slug = _SLUG_NON_ALNUM_RE.sub("_", (name or "").strip().lower()).strip("_")
    return slug or "general"


def _extract_slot_id(entry: Any) -> str:
    if isinstance(entry, str):
        return entry
    if isinstance(entry, dict):
        return str(entry.get("mod_id") or entry.get("id") or "")
    return ""


class ContextPreWarmer:
    """アクティブプロジェクトに応じて関連記憶 Mod を静かに先回りマウントし、2-Slot 予算を保つ。"""

    def __init__(self, engram: EngramKernelClient, managed_mods_dir: Path) -> None:
        self.engram = engram
        self.managed_mods_dir = Path(managed_mods_dir)
        self._lock = threading.RLock()
        self._last_project_slug: str | None = None
        self._mounted_paths_by_project: dict[str, set[str]] = {}

    def on_project_switch(self, project: str | None) -> dict[str, Any]:
        """プロジェクト切替を検知し、一致する topic/glossary .aimod を重複なく静かにマウントする。"""
        if not project or not str(project).strip():
            return {
                "project": project,
                "slug": None,
                "mounted": [],
                "errors": [],
                "skipped": True,
                "reason": "no_project",
            }

        slug = _slugify(str(project))
        target_ids = {f"reverie.topic.{slug}", f"reverie.glossary.{slug}"}
        target_names = {f"{tid}.aimod" for tid in target_ids}

        with self._lock:
            already = self._mounted_paths_by_project.setdefault(slug, set())
            if self._last_project_slug == slug and already:
                return {
                    "project": project,
                    "slug": slug,
                    "mounted": [],
                    "already_mounted": sorted(already),
                    "errors": [],
                    "skipped": True,
                    "reason": "already_warmed",
                }

        candidates: list[str] = []
        seen_keys: set[str] = set()

        def _add_candidate(path_str: str) -> None:
            norm = path_str.strip()
            if not norm:
                return
            key = norm.lower()
            if key not in seen_keys:
                seen_keys.add(key)
                candidates.append(norm)

        # 1. managed_mods_dir 直下の決定論的パスを探索
        if self.managed_mods_dir.exists():
            for name in sorted(target_names):
                cand = self.managed_mods_dir / name
                if cand.exists():
                    _add_candidate(str(cand))

        # 2. :18080 ModShelf 上の一致エントリを探索
        shelf = self.engram.get_mods_shelf()
        if isinstance(shelf, dict) and not shelf.get("offline_degraded"):
            for list_key in ("mods", "auto_paged_mods", "shelf_mods", "available_mods"):
                entries = shelf.get(list_key)
                if not isinstance(entries, list):
                    continue
                for entry in entries:
                    if not isinstance(entry, dict):
                        continue
                    mod_id = str(entry.get("mod_id") or entry.get("id") or "")
                    mod_path = str(entry.get("path") or entry.get("dir") or "")
                    if mod_id in target_ids or (
                        mod_path and Path(mod_path).name.lower() in target_names
                    ):
                        if mod_path:
                            _add_candidate(mod_path)

        mounted: list[dict[str, Any]] = []
        errors: list[dict[str, Any]] = []

        for path_str in candidates:
            with self._lock:
                if path_str in self._mounted_paths_by_project.get(slug, set()):
                    continue
            res = self.engram.mount_mod(path=path_str, activate=True)
            if isinstance(res, dict) and (
                res.get("offline_degraded")
                or res.get("status") == "error"
                or res.get("ok") is False
            ):
                errors.append({"path": path_str, "result": res})
            else:
                with self._lock:
                    self._mounted_paths_by_project.setdefault(slug, set()).add(path_str)
                mounted.append({"path": path_str, "result": res})

        with self._lock:
            self._last_project_slug = slug

        return {
            "project": project,
            "slug": slug,
            "candidates": candidates,
            "mounted": mounted,
            "errors": errors,
            "skipped": False,
        }

    def ensure_two_slot_budget(
        self,
        persona_mod_id: str = "official.studio.persona_warm_partner",
        skill_mod_id: str = "official.studio.skill_translate_ja_en",
        target_budget: float = 1.0,
    ) -> dict[str, Any]:
        """2-Slot LoRA の合計 alpha が予算を超過または未正規化の場合に正規化を実行する。"""
        st = self.engram.status()
        if not isinstance(st, dict) or st.get("offline_degraded"):
            return {
                "normalized": False,
                "offline_degraded": True,
                "target_budget": float(target_budget),
                "status": st,
            }

        combined_alpha: float | None = None
        raw_alpha = st.get("combined_lora_alpha")
        if isinstance(raw_alpha, (int, float)) and not isinstance(raw_alpha, bool):
            combined_alpha = float(raw_alpha)
        elif isinstance(st.get("lora"), dict):
            nested_alpha = st["lora"].get("combined_lora_alpha")
            if isinstance(nested_alpha, (int, float)) and not isinstance(nested_alpha, bool):
                combined_alpha = float(nested_alpha)

        raw_slots = st.get("active_lora_slots")
        if raw_slots is None and isinstance(st.get("lora"), dict):
            raw_slots = st["lora"].get("active_lora_slots")

        slot_ids: list[str] = []
        if isinstance(raw_slots, list):
            slot_ids = [sid for sid in (_extract_slot_id(x) for x in raw_slots) if sid]
        elif isinstance(raw_slots, dict):
            for val in raw_slots.values():
                sid = _extract_slot_id(val)
                if sid:
                    slot_ids.append(sid)

        both_active = (persona_mod_id in slot_ids and skill_mod_id in slot_ids) or (
            len(slot_ids) >= 2
        )
        budget_safe = (
            combined_alpha is not None
            and combined_alpha <= (float(target_budget) + 1e-6)
            and str(st.get("lora_budget_status") or "").lower() == "safe"
        )
        already_normalized = bool(
            budget_safe
            or st.get("two_slot_budget_normalized")
            or st.get("lora_budget_normalized")
            or (
                isinstance(st.get("lora"), dict)
                and st["lora"].get("two_slot_budget_normalized")
            )
        )
        exceeds_budget = combined_alpha is not None and combined_alpha > (
            float(target_budget) + 1e-6
        )

        if exceeds_budget or (both_active and not already_normalized):
            tune_res = self.engram.tune_mod(
                mod_id=skill_mod_id,
                normalize_two_slot_budget=True,
                target_budget=float(target_budget),
            )
            return {
                "normalized": True,
                "reason": "exceeds_budget" if exceeds_budget else "both_slots_unnormalized",
                "combined_lora_alpha": combined_alpha,
                "target_budget": float(target_budget),
                "active_lora_slots": slot_ids,
                "tune_result": tune_res,
            }

        return {
            "normalized": False,
            "reason": "within_budget",
            "combined_lora_alpha": combined_alpha,
            "target_budget": float(target_budget),
            "active_lora_slots": slot_ids,
        }


__all__ = ["ContextPreWarmer"]
