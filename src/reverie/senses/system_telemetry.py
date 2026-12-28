"""プロセス負荷・PC 空き容量・隔離 Vault 使用量を計測する軽量テレメトリ。"""

from __future__ import annotations

import shutil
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
                if item.is_file():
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
    ) -> None:
        self.managed_mods_dir = Path(managed_mods_dir)
        self.vault_budget_mb = max(1.0, float(vault_budget_mb))
        self.disk_green_gb = float(disk_green_gb)
        self.disk_yellow_gb = float(disk_yellow_gb)
        self._proc = psutil.Process()
        # 初回の cpu_percent 計測をウォームアップしておく
        try:
            self._proc.cpu_percent(interval=None)
        except Exception:
            pass

    def _compute_storage_tier(self, disk_free_gb: float, vault_usage_ratio: float) -> str:
        if disk_free_gb < self.disk_yellow_gb or vault_usage_ratio >= 0.90:
            return "PRESSURE"
        if disk_free_gb < self.disk_green_gb or vault_usage_ratio >= 0.70:
            return "CONSOLIDATE"
        return "ABUNDANT"

    def sample(
        self,
        disk_free_gb_override: float | None = None,
        vault_used_mb_override: float | None = None,
    ) -> TelemetrySnapshot:
        """現在のテレメトリを取得してストレージティアを判定する。"""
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

        if disk_free_gb_override is not None:
            disk_free_gb = float(disk_free_gb_override)

        if vault_used_mb_override is not None:
            vault_used_mb = max(0.0, float(vault_used_mb_override))
        else:
            vault_used_mb = _dir_size_bytes(self.managed_mods_dir) / _MB

        vault_usage_ratio = vault_used_mb / self.vault_budget_mb
        managed_mod_count = _count_mod_entries(self.managed_mods_dir, exclude_trash=True)
        trash_mod_count = _count_mod_entries(self.managed_mods_dir / ".trash", exclude_trash=False)
        storage_tier = self._compute_storage_tier(disk_free_gb, vault_usage_ratio)

        return TelemetrySnapshot(
            cpu_percent=round(cpu_pct, 2),
            process_private_mb=round(private_mb, 2),
            process_rss_mb=round(rss_mb, 2),
            disk_free_gb=round(disk_free_gb, 2),
            disk_total_gb=round(disk_total_gb, 2),
            vault_used_mb=round(vault_used_mb, 2),
            vault_budget_mb=round(self.vault_budget_mb, 2),
            vault_usage_ratio=round(vault_usage_ratio, 4),
            managed_mod_count=managed_mod_count,
            trash_mod_count=trash_mod_count,
            storage_tier=storage_tier,
        )


__all__ = ["SystemTelemetry", "TelemetrySnapshot"]
