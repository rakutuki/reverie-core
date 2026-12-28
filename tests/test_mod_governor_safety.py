"""Offline deterministic tests for ModGovernor 4-layer safety guards, trash/restore roundtrip, and storage pressure tiers."""

from __future__ import annotations

import json
import sys
import tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path

from reverie.config import ReverieConfig
from reverie.memory.engram_client import EngramKernelClient
from reverie.memory.episodes_db import EpisodesDB
from reverie.memory.mod_governor import ModGovernanceViolationError, ModGovernor
from reverie.senses.system_telemetry import SystemTelemetry

sys.path.insert(0, str(Path(__file__).resolve().parent))
from _mock_engram_v05 import MockEngramV05Server


def _make_mod(
    root: Path,
    folder_name: str,
    *,
    authored_by: str | None = "reverie-core",
    lifecycle_tier: str = "topic_memory",
    age_days: int = 0,
    recall_hit_count: int = 0,
    importance_score: float = 0.5,
    extra_bad_file: str | None = None,
) -> Path:
    mod_dir = root / folder_name
    mod_dir.mkdir(parents=True, exist_ok=True)
    mod_id = folder_name[:-6] if folder_name.endswith(".aimod") else folder_name
    (mod_dir / "aimod.json").write_text(
        json.dumps({"mod_id": mod_id, "display_name": mod_id}, ensure_ascii=False),
        encoding="utf-8",
    )
    (mod_dir / "knowledge.md").write_text(f"# Knowledge for {mod_id}\nSample pure data.", encoding="utf-8")
    if authored_by is not None:
        ts = (datetime.now(timezone.utc) - timedelta(days=age_days)).isoformat()
        meta = {
            "authored_by": authored_by,
            "mod_id": mod_id,
            "lifecycle_tier": lifecycle_tier,
            "created_at": ts,
            "last_recalled_at": ts,
            "recall_hit_count": recall_hit_count,
            "importance_score": importance_score,
            "source_episode_ids": [1],
            "compacted_into": None,
        }
        (mod_dir / "reverie_meta.json").write_text(json.dumps(meta, ensure_ascii=False), encoding="utf-8")
    if extra_bad_file:
        (mod_dir / extra_bad_file).write_bytes(b"MZ_FAKE_BINARY")
    return mod_dir


def test_four_layer_safety_guards_and_trash_restore_roundtrip() -> None:
    with tempfile.TemporaryDirectory() as tmp, MockEngramV05Server() as mock_engram:
        tmp_path = Path(tmp)
        cfg = ReverieConfig.from_runtime_dir(tmp_path / "runtime", port=0, engram_url=mock_engram.base_url)
        cfg.ensure_dirs()
        db = EpisodesDB(cfg.episodes_db_path)
        engram = EngramKernelClient(mock_engram.base_url)
        gov = ModGovernor(cfg.managed_mods_dir, engram, db, trash_retention_days=7)

        try:
            # Guard 1: Path Jail rejects outside vault
            outside_mod = _make_mod(tmp_path / "external_mods", "reverie.outside.aimod")
            try:
                gov.safe_trash_mod(outside_mod)
                raise AssertionError("Guard 1 failed: outside vault path was not blocked!")
            except ModGovernanceViolationError:
                pass
            assert outside_mod.exists()

            # Guard 2: Provenance Signature Guard protects user-authored mods (no authored_by)
            user_mod = _make_mod(cfg.managed_mods_dir, "user.custom_lore.aimod", authored_by=None)
            try:
                gov.safe_trash_mod(user_mod)
                raise AssertionError("Guard 2 failed: user mod without authored_by was not protected!")
            except ModGovernanceViolationError:
                pass
            assert user_mod.exists()

            # Guard 2b: Pure-data check rejects executable files
            bad_mod = _make_mod(cfg.managed_mods_dir, "reverie.bad_exe.aimod", extra_bad_file="payload.dll")
            try:
                gov.verify_pure_data_directory(bad_mod)
                raise AssertionError("Pure-data verification failed to reject .dll!")
            except ModGovernanceViolationError:
                pass

            # Guard 3: Pinned mod protection on :18080
            pinned_mod = _make_mod(cfg.managed_mods_dir, "reverie.pinned_one.aimod")
            mock_engram.pinned_mods.append("reverie.pinned_one")
            try:
                gov.safe_trash_mod(pinned_mod)
                raise AssertionError("Guard 3 failed: pinned mod was not protected!")
            except ModGovernanceViolationError:
                pass
            assert pinned_mod.exists()

            # Guard 4: Valid reverie-authored auto-mounted mod -> unmounts -> moves to .trash/ -> restores!
            valid_mod = _make_mod(cfg.managed_mods_dir, "reverie.topic.demo.aimod")
            mock_engram.auto_paged_mods.append("reverie.topic.demo")
            mock_engram.mounted_mods.append("reverie.topic.demo")

            trash_res = gov.safe_trash_mod(valid_mod, reason="test_prune")
            assert not valid_mod.exists()
            assert "reverie.topic.demo" not in mock_engram.mounted_mods
            trash_list = gov.list_trash_mods()
            assert len(trash_list) == 1
            trash_entry_name = trash_list[0]["trash_entry"]

            # Path traversal on restore MUST be blocked
            try:
                gov.restore_from_trash("../escape")
                raise AssertionError("Path traversal on restore was not blocked!")
            except (ModGovernanceViolationError, ValueError):
                pass

            # Clean restore roundtrip
            restore_res = gov.restore_from_trash(trash_entry_name)
            assert restore_res["status"] == "ok"
            assert valid_mod.exists()
            assert len(gov.list_trash_mods()) == 0
            audits = db.get_mod_audit_logs(limit=10)
            actions = [a["action"] for a in audits]
            assert any("trash" in a for a in actions)
            assert any("restore" in a for a in actions)
        finally:
            db.close()


def test_green_yellow_red_storage_governance() -> None:
    with tempfile.TemporaryDirectory() as tmp, MockEngramV05Server() as mock_engram:
        cfg = ReverieConfig.from_runtime_dir(Path(tmp) / "runtime", port=0, engram_url=mock_engram.base_url)
        cfg.ensure_dirs()
        db = EpisodesDB(cfg.episodes_db_path)
        engram = EngramKernelClient(mock_engram.base_url)
        gov = ModGovernor(cfg.managed_mods_dir, engram, db, trash_retention_days=7)
        tele = SystemTelemetry(cfg.managed_mods_dir, vault_budget_mb=512.0, disk_green_gb=30.0, disk_yellow_gb=15.0)

        try:
            # Create 2 old daily journals (10 days old) + 1 stale low-importance topic mod (45 days old, 0 recalls)
            d1 = _make_mod(cfg.managed_mods_dir, "reverie.journal.20261201.aimod", lifecycle_tier="daily_journal", age_days=10)
            d2 = _make_mod(cfg.managed_mods_dir, "reverie.journal.20261202.aimod", lifecycle_tier="daily_journal", age_days=10)
            stale = _make_mod(
                cfg.managed_mods_dir,
                "reverie.topic.old_unused.aimod",
                lifecycle_tier="topic_memory",
                age_days=45,
                recall_hit_count=0,
                importance_score=0.2,
            )

            # Green (ABUNDANT): 50 GB free, low vault usage -> no forced compaction/pruning
            snap_green = tele.sample(disk_free_gb_override=50.0, vault_used_mb_override=10.0)
            assert snap_green.storage_tier == "ABUNDANT"
            res_g = gov.evaluate_storage_and_govern(snap_green)
            assert res_g["storage_tier"] == "ABUNDANT"
            assert d1.exists() and d2.exists() and stale.exists()

            # Yellow (CONSOLIDATE): 20 GB free -> compacts old daily_journal mods into monthly archive & trashes originals
            snap_yellow = tele.sample(disk_free_gb_override=20.0, vault_used_mb_override=50.0)
            assert snap_yellow.storage_tier == "CONSOLIDATE"
            res_y = gov.evaluate_storage_and_govern(snap_yellow)
            assert res_y["storage_tier"] == "CONSOLIDATE"
            assert not d1.exists() and not d2.exists(), "Old daily journals should be compacted & trashed in CONSOLIDATE"
            managed_ids = [m["mod_id"] for m in gov.list_managed_mods()]
            assert any("archive" in mid or "monthly" in mid for mid in managed_ids), f"Expected compacted archive mod: {managed_ids}"

            # Red (PRESSURE): 8 GB free -> prunes stale un-recalled low-importance mod to .trash/
            snap_red = tele.sample(disk_free_gb_override=8.0, vault_used_mb_override=490.0)
            assert snap_red.storage_tier == "PRESSURE"
            res_r = gov.evaluate_storage_and_govern(snap_red)
            assert res_r["storage_tier"] == "PRESSURE"
            assert not stale.exists(), "Stale un-recalled mod should be pruned to .trash in PRESSURE"
        finally:
            db.close()


def main() -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    test_four_layer_safety_guards_and_trash_restore_roundtrip()
    test_green_yellow_red_storage_governance()
    print("[PASS] test_mod_governor_safety.py (2/2)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
