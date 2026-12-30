"""プロセス負荷・PC 空き容量・隔離 Vault 使用量を計測する軽量テレメトリ。"""

from __future__ import annotations

import os
import shutil
import threading
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

import psutil

_MB = 1024.0 * 1024.0
_GB = 1024.0 * 1024.0 * 1024.0


@dataclass
class TelemetrySnapshot:
    """システム資源および管理対象 Vault ストレージのスナップショット。"""

    cpu_percent: float
    process_private_mb: float
    process_rss_mb: float
    disk_free_gb: float
    disk_total_gb: float
    vault_used_mb: float
    vault_budget_mb: float
    vault_usage_ratio: float
    managed_mod_count: int
    trash_mod_count: int
    storage_tier: str
    c_drive_free_gb: float = 0.0
    effective_free_gb: float = 0.0
    disk_hard_floor_gb: float = 0.0
    disk_headroom_gb: float = 0.0
    storage_freeze_active: bool = False
    storage_freeze_reason: str = ""

    def to_dict(self) -> dict[str, Any]:
        """辞書形式に変換する。"""
        return asdict(self)


def _dir_size_bytes(directory: Path) -> int:
    total = 0
    if not directory.exists():
        return 0
    try:
        for item in directory.rglob("*"):
            try:
                if item.is_file() and not item.is_symlink():
                    total += item.stat().st_size
            except OSError:
                continue
    except OSError:
        return total
    return total


def _count_mod_entries(directory: Path, exclude_trash: bool = False) -> int:
    if not directory.exists():
        return 0
    count = 0
    try:
        for entry in directory.iterdir():
            if exclude_trash and entry.name == ".trash":
                continue
            if entry.is_dir() or entry.suffix.lower() == ".aimod":
                count += 1
    except OSError:
        return 0
    return count


class SystemTelemetry:
    """自プロセス・ディスク空き容量・managed_mods Vault の使用状況をサンプリングする。"""

    def __init__(
        self,
        managed_mods_dir: Path,
        vault_budget_mb: float = 512.0,
        disk_green_gb: float = 30.0,
        disk_yellow_gb: float = 15.0,
        disk_hard_floor_gb: float = 0.0,
        enforce_c_drive_floor: bool = False,
    ) -> None:
        self._lock = threading.RLock()
        self.managed_mods_dir = Path(managed_mods_dir)
        self.vault_budget_mb = max(1.0, float(vault_budget_mb))
        self.disk_green_gb = float(disk_green_gb)
        self.disk_yellow_gb = float(disk_yellow_gb)
        self.disk_hard_floor_gb = max(0.0, float(disk_hard_floor_gb))
        self.enforce_c_drive_floor = bool(enforce_c_drive_floor)
        self.disk_free_gb_override: float | None = None
        self._proc = psutil.Process()
        # 初回の cpu_percent 計測をウォームアップしておく
        try:
            self._proc.cpu_percent(interval=None)
        except Exception:
            pass

    def configure_limits(
        self,
        *,
        vault_budget_mb: float | None = None,
        disk_green_gb: float | None = None,
        disk_yellow_gb: float | None = None,
        disk_hard_floor_gb: float | None = None,
        enforce_c_drive_floor: bool | None = None,
    ) -> None:
        """ストレージ上限と空き容量フロア設定をスレッドセーフに更新する。"""
        with self._lock:
            if vault_budget_mb is not None:
                self.vault_budget_mb = max(1.0, float(vault_budget_mb))
            if disk_green_gb is not None:
                self.disk_green_gb = float(disk_green_gb)
            if disk_yellow_gb is not None:
                self.disk_yellow_gb = float(disk_yellow_gb)
            if disk_hard_floor_gb is not None:
                self.disk_hard_floor_gb = max(0.0, float(disk_hard_floor_gb))
            if enforce_c_drive_floor is not None:
                self.enforce_c_drive_floor = bool(enforce_c_drive_floor)

    def _compute_storage_tier(self, disk_free_gb: float, vault_usage_ratio: float) -> str:
        with self._lock:
            yellow_gb = self.disk_yellow_gb
            green_gb = self.disk_green_gb
        if disk_free_gb < yellow_gb or vault_usage_ratio >= 0.90:
            return "PRESSURE"
        if disk_free_gb < green_gb or vault_usage_ratio >= 0.70:
            return "CONSOLIDATE"
        return "ABUNDANT"

    def sample(
        self,
        disk_free_gb_override: float | None = None,
        vault_used_mb_override: float | None = None,
    ) -> TelemetrySnapshot:
        """現在のテレメトリを取得してストレージティアを判定する。"""
        with self._lock:
            vault_budget_mb = self.vault_budget_mb
            disk_hard_floor_gb = self.disk_hard_floor_gb
            enforce_c_drive_floor = self.enforce_c_drive_floor
            stored_override = self.disk_free_gb_override

        cpu_pct = 0.0
        private_mb = 0.0
        rss_mb = 0.0
        try:
            cpu_pct = float(self._proc.cpu_percent(interval=None))
            mem = self._proc.memory_info()
            rss_mb = float(mem.rss) / _MB
            private_bytes = getattr(mem, "private", None)
            if private_bytes is None:
                private_bytes = mem.rss
            private_mb = float(private_bytes) / _MB
        except (psutil.Error, OSError):
            pass

        disk_target = self.managed_mods_dir
        while not disk_target.exists() and disk_target.parent != disk_target:
            disk_target = disk_target.parent

        disk_free_gb = 0.0
        disk_total_gb = 0.0
        try:
            usage = shutil.disk_usage(disk_target)
            disk_free_gb = float(usage.free) / _GB
            disk_total_gb = float(usage.total) / _GB
        except OSError:
            pass

        c_drive_free_gb = disk_free_gb
        if os.name == "nt":
            c_root = Path("C:\\")
            if c_root.exists():
                try:
                    c_usage = shutil.disk_usage(c_root)
                    c_drive_free_gb = float(c_usage.free) / _GB
                except OSError:
                    c_drive_free_gb = disk_free_gb

        eff_override = (
            disk_free_gb_override if disk_free_gb_override is not None else stored_override
        )
        if eff_override is not None:
            disk_free_gb = c_drive_free_gb = effective_free_gb = float(eff_override)
        else:
            effective_free_gb = (
                min(disk_free_gb, c_drive_free_gb) if enforce_c_drive_floor else disk_free_gb
            )

        if vault_used_mb_override is not None:
            vault_used_mb = max(0.0, float(vault_used_mb_override))
        else:
            vault_used_mb = _dir_size_bytes(self.managed_mods_dir) / _MB

        vault_usage_ratio = vault_used_mb / vault_budget_mb
        managed_mod_count = _count_mod_entries(self.managed_mods_dir, exclude_trash=True)
        trash_mod_count = _count_mod_entries(self.managed_mods_dir / ".trash", exclude_trash=False)

        disk_headroom_gb = effective_free_gb - disk_hard_floor_gb
        if disk_hard_floor_gb > 0.0 and effective_free_gb < disk_hard_floor_gb:
            storage_freeze_active = True
            storage_freeze_reason = "disk_below_hard_floor"
            storage_tier = "STORAGE_FLOOR_FREEZE"
        elif vault_usage_ratio >= 1.0:
            storage_freeze_active = True
            storage_freeze_reason = "vault_budget_reached"
            storage_tier = "STORAGE_FLOOR_FREEZE"
        else:
            storage_freeze_active = False
            storage_freeze_reason = ""
            storage_tier = self._compute_storage_tier(effective_free_gb, vault_usage_ratio)

        return TelemetrySnapshot(
            cpu_percent=round(cpu_pct, 2),
            process_private_mb=round(private_mb, 2),
            process_rss_mb=round(rss_mb, 2),
            disk_free_gb=round(disk_free_gb, 2),
            disk_total_gb=round(disk_total_gb, 2),
            vault_used_mb=round(vault_used_mb, 2),
            vault_budget_mb=round(vault_budget_mb, 2),
            vault_usage_ratio=round(vault_usage_ratio, 4),
            managed_mod_count=managed_mod_count,
            trash_mod_count=trash_mod_count,
            storage_tier=storage_tier,
            c_drive_free_gb=round(c_drive_free_gb, 2),
            effective_free_gb=round(effective_free_gb, 2),
            disk_hard_floor_gb=round(disk_hard_floor_gb, 2),
            disk_headroom_gb=round(disk_headroom_gb, 2),
            storage_freeze_active=storage_freeze_active,
            storage_freeze_reason=storage_freeze_reason,
        )


__all__ = ["SystemTelemetry", "TelemetrySnapshot"]
