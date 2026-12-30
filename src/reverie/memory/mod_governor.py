"""4 重安全ガード付き・隔離 Vault 限定の自律 Mod ライフサイクル管理（ModGovernor）。"""

from __future__ import annotations

import json
import os
import re
import shutil
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from reverie.memory.engram_client import EngramKernelClient
from reverie.memory.episodes_db import EpisodesDB
from reverie.senses.system_telemetry import TelemetrySnapshot


class ModGovernanceViolationError(PermissionError):
    """隔離 Vault 境界・純粋データ制約・著作者制約・Pin 保護に違反した場合の例外。"""


FORBIDDEN_EXTENSIONS: set[str] = {
    ".dll",
    ".exe",
    ".so",
    ".pyd",
    ".ps1",
    ".bat",
    ".cmd",
    ".vbs",
    ".js",
    ".msi",
    ".com",
    ".scr",
}

_TRASH_PREFIX_RE = re.compile(r"^(\d+)_")


def _atomic_write_json(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = path.with_name(f".{path.name}.tmp")
    text = json.dumps(payload, ensure_ascii=False, indent=2) + "\n"
    with tmp_path.open("w", encoding="utf-8", newline="\n") as fh:
        fh.write(text)
        fh.flush()
        os.fsync(fh.fileno())
    os.replace(tmp_path, path)


def _dir_size_bytes(path: Path) -> int:
    if not path.exists():
        return 0
    if path.is_file():
        try:
            return path.stat().st_size
        except OSError:
            return 0
    total = 0
    for item in path.rglob("*"):
        try:
            if item.is_file() and not item.is_symlink():
                total += item.stat().st_size
        except OSError:
            continue
    return total


def _extract_mod_id(entry: Any) -> str:
    if isinstance(entry, str):
        return entry
    if isinstance(entry, dict):
        return str(entry.get("mod_id") or entry.get("id") or "")
    return ""


def _read_meta_safe(mod_dir: Path) -> dict[str, Any] | None:
    meta_path = mod_dir / "reverie_meta.json"
    if not meta_path.is_file():
        return None
    try:
        with meta_path.open("r", encoding="utf-8") as fh:
            data = json.load(fh)
        return data if isinstance(data, dict) else None
    except Exception:
        return None


def _month_bucket_from_meta(meta: dict[str, Any] | None, fallback_ts: float) -> str:
    ts = fallback_ts
    if meta:
        val = meta.get("created_at")
        if isinstance(val, (int, float)):
            ts = float(val)
        elif isinstance(val, str) and val.strip():
            try:
                ts = datetime.fromisoformat(val.replace("Z", "+00:00")).timestamp()
            except ValueError:
                pass
    return datetime.fromtimestamp(ts, tz=timezone.utc).strftime("%Y%m")


_TOPIC_SUFFIX_RE = re.compile(r"(?:_v\d+|_gen\d+|_r\d+|_\d{8}|-\d+)+$")


def _extract_topic_key(mod_id: str, meta: dict[str, Any] | None) -> str:
    """meta の topic_key を優先し、無ければ mod_id から版数・世代・日付サフィックスを除去して返す。"""
    if isinstance(meta, dict):
        topic = meta.get("topic_key")
        if isinstance(topic, str) and topic.strip():
            return topic.strip()
    base = str(mod_id)
    stripped = _TOPIC_SUFFIX_RE.sub("", base)
    return stripped or base


def _to_epoch_safe(val: Any, fallback: float = 0.0) -> float:
    """数値・数値文字列・ISO8601 文字列を epoch 秒へ変換する（失敗時は fallback）。"""
    if val is None or val == "" or isinstance(val, bool):
        return fallback
    if isinstance(val, (int, float)):
        return float(val)
    try:
        return float(val)
    except (TypeError, ValueError):
        try:
            return datetime.fromisoformat(str(val).replace("Z", "+00:00")).timestamp()
        except ValueError:
            return fallback


class ModGovernor:
    """runtime/managed_mods/ 配下かつ reverie-core 著の純粋データ .aimod のみを安全に統治する。"""

    def __init__(
        self,
        managed_mods_dir: Path,
        engram: EngramKernelClient,
        db: EpisodesDB,
        trash_retention_days: int = 7,
    ) -> None:
        self.managed_mods_dir = Path(managed_mods_dir)
        self.trash_dir = self.managed_mods_dir / ".trash"
        self.engram = engram
        self.db = db
        self.trash_retention_days = max(1, int(trash_retention_days))
        self.managed_mods_dir.mkdir(parents=True, exist_ok=True)
        self.trash_dir.mkdir(parents=True, exist_ok=True)

    # --- 4 重安全ガード ---

    def assert_path_in_vault(self, mod_path: Path) -> Path:
        """Guard 1: 対象パスが管理 Vault 直下（.trash とルート自体を除く）にあることを検証する。"""
        vault_root = self.managed_mods_dir.resolve(strict=False)
        trash_root = (vault_root / ".trash").resolve(strict=False)
        raw = Path(mod_path)
        resolved = raw.resolve(strict=False)

        if not resolved.is_relative_to(vault_root):
            raise ModGovernanceViolationError(
                f"Path escapes managed vault: {raw} -> {resolved}"
            )
        if resolved == vault_root:
            raise ModGovernanceViolationError(
                f"Refusing operation on vault root itself: {resolved}"
            )
        if resolved == trash_root or resolved.is_relative_to(trash_root):
            raise ModGovernanceViolationError(
                f"Refusing vault operation inside .trash directory: {resolved}"
            )
        if raw.is_symlink():
            target = raw.resolve(strict=False)
            if not target.is_relative_to(vault_root) or target.is_relative_to(trash_root):
                raise ModGovernanceViolationError(
                    f"Symlink escapes managed vault: {raw} -> {target}"
                )
        if resolved.exists() and resolved.is_dir():
            for child in resolved.rglob("*"):
                if child.is_symlink():
                    child_target = child.resolve(strict=False)
                    if not child_target.is_relative_to(vault_root):
                        raise ModGovernanceViolationError(
                            f"Nested symlink escapes managed vault: {child} -> {child_target}"
                        )
        return resolved

    def verify_pure_data_directory(self, mod_path: Path) -> None:
        """Guard 2: 実行可能ファイル／スクリプト拡張子が混入していないことを検証する。"""
        target = Path(mod_path)
        if not target.exists():
            raise ModGovernanceViolationError(f"Mod path does not exist: {target}")
        if target.is_file():
            if target.suffix.lower() in FORBIDDEN_EXTENSIONS:
                raise ModGovernanceViolationError(
                    f"Forbidden executable extension in mod file: {target.name}"
                )
            return

        vault_root = self.managed_mods_dir.resolve(strict=False)
        for item in target.rglob("*"):
            if item.is_symlink():
                link_target = item.resolve(strict=False)
                if not link_target.is_relative_to(vault_root):
                    raise ModGovernanceViolationError(
                        f"Symlink inside mod escapes vault: {item} -> {link_target}"
                    )
            if item.is_file():
                ext = item.suffix.lower()
                if ext in FORBIDDEN_EXTENSIONS:
                    raise ModGovernanceViolationError(
                        f"Forbidden executable extension {ext!r} found in {item}"
                    )

    def assert_authored_by_reverie(self, mod_path: Path) -> dict[str, Any]:
        """Guard 3: reverie_meta.json の authored_by == 'reverie-core' を必須検証する。"""
        target = Path(mod_path)
        meta_path = target / "reverie_meta.json"
        if not meta_path.is_file():
            raise ModGovernanceViolationError(
                f"Missing reverie_meta.json in {target}; refusing to manage foreign mod"
            )
        try:
            with meta_path.open("r", encoding="utf-8") as fh:
                meta = json.load(fh)
        except Exception as exc:
            raise ModGovernanceViolationError(
                f"Invalid reverie_meta.json in {target}: {exc}"
            ) from exc

        if not isinstance(meta, dict) or meta.get("authored_by") != "reverie-core":
            raise ModGovernanceViolationError(
                f"Mod in {target} is not authored by 'reverie-core'"
            )
        return meta

    def assert_not_pinned_and_unmount(self, mod_id: str) -> None:
        """Guard 4: Pin 保護を確認し、マウント中であれば :18080 からアンマウントする。"""
        shelf = self.engram.get_mods_shelf()
        if not isinstance(shelf, dict):
            return

        pinned_ids = {
            mid
            for mid in (_extract_mod_id(x) for x in shelf.get("pinned_mods", []))
            if mid
        }
        if mod_id in pinned_ids:
            raise ModGovernanceViolationError(
                f"Mod {mod_id!r} is pinned and cannot be modified or trashed"
            )

        if shelf.get("offline_degraded"):
            return

        mounted_ids: set[str] = set()
        for entry in shelf.get("auto_paged_mods", []):
            mid = _extract_mod_id(entry)
            if mid:
                mounted_ids.add(mid)
        for entry in shelf.get("mods", []):
            mid = _extract_mod_id(entry)
            if not mid:
                continue
            if isinstance(entry, dict) and entry.get("mounted") is False:
                continue
            if isinstance(entry, dict) and entry.get("active") is False and "mounted" not in entry:
                continue
            mounted_ids.add(mid)

        if mod_id in mounted_ids:
            unmount_res = self.engram.unmount_mod(mod_id)
            if isinstance(unmount_res, dict) and not unmount_res.get("offline_degraded"):
                http_code = unmount_res.get("http_status")
                failed = (
                    unmount_res.get("ok") is False
                    or unmount_res.get("status") in ("error", "failed")
                    or (isinstance(http_code, int) and http_code >= 400)
                )
                if failed:
                    raise ModGovernanceViolationError(
                        f"Failed to unmount active mod {mod_id!r}: {unmount_res}"
                    )

    # --- メタデータ・一覧 ---

    VALID_DISTRIBUTION_TIERS: tuple[str, ...] = (
        "private_local",
        "sanitized_shareable",
    )

    def write_reverie_meta(
        self,
        mod_dir: Path,
        mod_id: str,
        lifecycle_tier: str,
        source_episode_ids: list[int] | None = None,
        importance_score: float = 0.7,
        compacted_into: str | None = None,
        distribution_tier: str = "private_local",
        extra_meta: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """reverie_meta.json をアトミックに作成・更新する。"""
        tier = str(distribution_tier or "private_local").strip()
        if tier not in self.VALID_DISTRIBUTION_TIERS:
            raise ValueError(
                f"Invalid distribution_tier {tier!r}; expected one of {self.VALID_DISTRIBUTION_TIERS}"
            )
        resolved = self.assert_path_in_vault(Path(mod_dir))
        resolved.mkdir(parents=True, exist_ok=True)
        now = time.time()
        existing = _read_meta_safe(resolved) or {}
        payload: dict[str, Any] = {
            "authored_by": "reverie-core",
            "mod_id": str(mod_id),
            "lifecycle_tier": str(lifecycle_tier),
            "distribution_tier": tier,
            "source_episode_ids": [int(x) for x in (source_episode_ids or [])],
            "importance_score": round(max(0.0, min(1.0, float(importance_score))), 4),
            "compacted_into": compacted_into,
            "created_at": float(existing.get("created_at", now)),
            "updated_at": now,
            "last_recalled_at": float(existing.get("last_recalled_at", 0.0)),
            "recall_hit_count": int(
                existing.get("recall_hit_count", existing.get("recall_count", 0))
            ),
            "recall_count": int(
                existing.get("recall_hit_count", existing.get("recall_count", 0))
            ),
        }
        if isinstance(extra_meta, dict):
            _protected = {"authored_by", "mod_id", "lifecycle_tier", "distribution_tier"}
            for k, v in extra_meta.items():
                if isinstance(k, str) and k not in _protected:
                    payload[k] = v
        _atomic_write_json(resolved / "reverie_meta.json", payload)
        return payload

    def list_managed_mods(self) -> list[dict[str, Any]]:
        """管理対象 Vault 内の Mod 一覧を返す（.trash は除外）。"""
        if not self.managed_mods_dir.exists():
            return []
        items: list[dict[str, Any]] = []
        for entry in sorted(self.managed_mods_dir.iterdir(), key=lambda p: p.name):
            if entry.name == ".trash" or entry.name.startswith("."):
                continue
            if not entry.is_dir() and entry.suffix.lower() != ".aimod":
                continue
            meta = _read_meta_safe(entry) if entry.is_dir() else None
            mod_id = str(meta.get("mod_id")) if meta and meta.get("mod_id") else entry.stem
            items.append(
                {
                    "name": entry.name,
                    "path": str(entry),
                    "mod_id": mod_id,
                    "authored_by": meta.get("authored_by") if meta else None,
                    "is_reverie_authored": bool(meta and meta.get("authored_by") == "reverie-core"),
                    "lifecycle_tier": meta.get("lifecycle_tier") if meta else None,
                    "distribution_tier": (
                        str(meta.get("distribution_tier") or "private_local")
                        if meta
                        else None
                    ),
                    "importance_score": float(meta.get("importance_score", 0.0)) if meta else 0.0,
                    "size_bytes": _dir_size_bytes(entry),
                    "meta": meta,
                }
            )
        return items

    def list_trash_mods(self) -> list[dict[str, Any]]:
        """隔離 Vault の .trash 内の退避済み Mod 一覧を返す。"""
        if not self.trash_dir.exists():
            return []
        items: list[dict[str, Any]] = []
        for entry in sorted(self.trash_dir.iterdir(), key=lambda p: p.name):
            if entry.name.startswith("."):
                continue
            meta = _read_meta_safe(entry) if entry.is_dir() else None
            match = _TRASH_PREFIX_RE.match(entry.name)
            try:
                fallback_mtime = entry.stat().st_mtime
            except OSError:
                fallback_mtime = 0.0
            trashed_at = float(match.group(1)) if match else fallback_mtime
            items.append(
                {
                    "name": entry.name,
                    "trash_entry": entry.name,
                    "path": str(entry),
                    "mod_id": str(meta.get("mod_id")) if meta and meta.get("mod_id") else entry.stem,
                    "size_bytes": _dir_size_bytes(entry),
                    "trashed_at": trashed_at,
                    "meta": meta,
                }
            )
        return items

    # --- 退避・復元 ---

    def _resolve_mod_candidate(self, mod_path_or_id: Path | str) -> Path:
        if isinstance(mod_path_or_id, Path):
            return mod_path_or_id if mod_path_or_id.is_absolute() else (self.managed_mods_dir / mod_path_or_id)

        raw_str = str(mod_path_or_id)
        if os.sep in raw_str or "/" in raw_str or "\\" in raw_str or raw_str.startswith(".."):
            cand = Path(raw_str)
            return cand if cand.is_absolute() else (self.managed_mods_dir / cand)

        direct_aimod = self.managed_mods_dir / (
            raw_str if raw_str.lower().endswith(".aimod") else f"{raw_str}.aimod"
        )
        if direct_aimod.exists():
            return direct_aimod
        direct_exact = self.managed_mods_dir / raw_str
        if direct_exact.exists():
            return direct_exact

        if self.managed_mods_dir.exists():
            for entry in self.managed_mods_dir.iterdir():
                if entry.name == ".trash" or not entry.is_dir():
                    continue
                meta = _read_meta_safe(entry)
                if meta and meta.get("mod_id") == raw_str:
                    return entry

        return direct_aimod

    def safe_trash_mod(
        self,
        mod_path_or_id: Path | str,
        reason: str = "pruned",
        target_mod_id: str | None = None,
    ) -> dict[str, Any]:
        """4 重安全ガードをすべて通過した対象 Mod のみを .trash/ へ安全退避する。"""
        candidate = self._resolve_mod_candidate(mod_path_or_id)
        resolved = self.assert_path_in_vault(candidate)
        if not resolved.exists():
            raise ModGovernanceViolationError(f"Mod does not exist in vault: {resolved}")

        self.verify_pure_data_directory(resolved)
        meta = self.assert_authored_by_reverie(resolved)
        mod_id = str(meta.get("mod_id") or resolved.stem)
        self.assert_not_pinned_and_unmount(mod_id)

        size_bytes = _dir_size_bytes(resolved)
        self.trash_dir.mkdir(parents=True, exist_ok=True)
        ts = int(time.time())
        dest = self.trash_dir / f"{ts}_{resolved.name}"
        suffix = 1
        while dest.exists():
            dest = self.trash_dir / f"{ts}_{suffix}_{resolved.name}"
            suffix += 1

        shutil.move(str(resolved), str(dest))
        self.db.record_mod_audit(
            action="trash",
            mod_id=mod_id,
            reason=reason,
            target_mod_id=target_mod_id,
            bytes_delta=-size_bytes,
            details={"trash_name": dest.name, "from_path": str(resolved)},
        )
        return {
            "status": "trashed",
            "mod_id": mod_id,
            "trash_name": dest.name,
            "trash_path": str(dest),
            "bytes_delta": -size_bytes,
            "reason": reason,
            "target_mod_id": target_mod_id,
        }

    def restore_from_trash(self, trash_entry_name: str) -> dict[str, Any]:
        """退避済み Mod を検証のうえ Vault へ復元し、:18080 Shelf を再同期する。"""
        if (
            not trash_entry_name
            or "/" in trash_entry_name
            or "\\" in trash_entry_name
            or ".." in trash_entry_name
            or Path(trash_entry_name).name != trash_entry_name
        ):
            raise ModGovernanceViolationError(
                f"Invalid trash entry name (path traversal rejected): {trash_entry_name!r}"
            )

        trash_root = self.trash_dir.resolve(strict=False)
        src = (self.trash_dir / trash_entry_name).resolve(strict=False)
        if not src.is_relative_to(trash_root) or src == trash_root or not src.exists():
            raise ModGovernanceViolationError(
                f"Trash entry not found inside .trash: {trash_entry_name!r}"
            )

        self.verify_pure_data_directory(src)
        meta = self.assert_authored_by_reverie(src)
        mod_id = str(meta.get("mod_id") or src.stem)

        restored_name = _TRASH_PREFIX_RE.sub("", trash_entry_name, count=1) or trash_entry_name
        dest = self.assert_path_in_vault(self.managed_mods_dir / restored_name)
        if dest.exists():
            dest = self.assert_path_in_vault(
                self.managed_mods_dir / f"{dest.stem}_restored_{int(time.time())}{dest.suffix}"
            )

        size_bytes = _dir_size_bytes(src)
        shutil.move(str(src), str(dest))
        self.db.record_mod_audit(
            action="restore",
            mod_id=mod_id,
            reason="user_restore",
            bytes_delta=size_bytes,
            details={"trash_name": trash_entry_name, "restored_path": str(dest)},
        )
        shelf_sync = self.engram.configure_mods_shelf(
            add_shelf_dir=str(self.managed_mods_dir.resolve()),
            rescan=True,
        )
        return {
            "status": "ok",
            "action": "restored",
            "mod_id": mod_id,
            "trash_name": trash_entry_name,
            "restored_path": str(dest),
            "bytes_delta": size_bytes,
            "shelf_sync": shelf_sync,
        }

    # --- ストレージティア連動ガバナンス ---

    def _compact_daily_journals(self, skipped: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """reverie-core 著の daily_journal Mod を月次アーカイブ純粋データ .aimod へ圧縮統合する。"""
        now = time.time()
        shelf = self.engram.get_mods_shelf()
        pinned_ids: set[str] = set()
        if isinstance(shelf, dict):
            pinned_ids = {
                mid
                for mid in (_extract_mod_id(x) for x in shelf.get("pinned_mods", []))
                if mid
            }

        journals_by_month: dict[str, list[dict[str, Any]]] = {}
        for item in self.list_managed_mods():
            if not item["is_reverie_authored"]:
                continue
            meta = item.get("meta") or {}
            if meta.get("lifecycle_tier") != "daily_journal":
                continue
            if str(item["mod_id"]) in pinned_ids:
                skipped.append({"mod_id": item["mod_id"], "reason": "pinned_mod_protected"})
                continue
            bucket = _month_bucket_from_meta(meta, now)
            journals_by_month.setdefault(bucket, []).append(item)

        compacted: list[dict[str, Any]] = []
        for month, group in sorted(journals_by_month.items()):
            if not group:
                continue
            archive_mod_id = f"reverie.archive.{month}"
            archive_dir = self.assert_path_in_vault(
                self.managed_mods_dir / f"{archive_mod_id}.aimod"
            )
            archive_dir.mkdir(parents=True, exist_ok=True)
            sections: list[str] = [f"# Reverie Monthly Archive {month}\n"]
            combined_episode_ids: list[int] = []
            merged_sources: list[str] = []

            for entry in group:
                entry_path = Path(entry["path"])
                meta = entry.get("meta") or {}
                merged_sources.append(str(entry["mod_id"]))
                for eid in meta.get("source_episode_ids", []):
                    if isinstance(eid, int):
                        combined_episode_ids.append(eid)
                if entry_path.is_dir():
                    for md_file in sorted(entry_path.rglob("*.md")):
                        try:
                            text = md_file.read_text(encoding="utf-8", errors="replace")
                            sections.append(f"\n## {entry['mod_id']} / {md_file.name}\n\n{text}\n")
                        except OSError:
                            continue

            archive_md = archive_dir / "archive.md"
            with archive_md.open("a", encoding="utf-8", newline="\n") as fh:
                fh.write("\n".join(sections))
            manifest_path = archive_dir / "manifest.json"
            _atomic_write_json(
                manifest_path,
                {
                    "mod_id": archive_mod_id,
                    "display_name": f"Reverie Monthly Archive {month}",
                    "lifecycle_tier": "monthly_archive",
                    "merged_from": merged_sources,
                    "updated_at": now,
                },
            )
            self.write_reverie_meta(
                mod_dir=archive_dir,
                mod_id=archive_mod_id,
                lifecycle_tier="monthly_archive",
                source_episode_ids=sorted(set(combined_episode_ids)),
                importance_score=0.8,
            )
            self.verify_pure_data_directory(archive_dir)
            archive_size = _dir_size_bytes(archive_dir)
            self.db.record_mod_audit(
                action="compact",
                mod_id=archive_mod_id,
                reason="yellow_tier_compaction",
                bytes_delta=archive_size,
                details={"merged_from": merged_sources},
            )

            trashed_originals: list[str] = []
            for entry in group:
                try:
                    self.safe_trash_mod(
                        Path(entry["path"]),
                        reason="compacted_to_archive",
                        target_mod_id=archive_mod_id,
                    )
                    trashed_originals.append(str(entry["mod_id"]))
                except ModGovernanceViolationError as exc:
                    skipped.append({"mod_id": entry["mod_id"], "reason": str(exc)})

            compacted.append(
                {
                    "archive_mod_id": archive_mod_id,
                    "archive_path": str(archive_dir),
                    "merged_mods": trashed_originals,
                }
            )
        return compacted

    def _purge_expired_trash(
        self, now: float, skipped: list[dict[str, Any]]
    ) -> list[dict[str, Any]]:
        """保持期限を超えた .trash/ 内の reverie-core 著純粋データのみを完全削除する。"""
        cutoff_sec = self.trash_retention_days * 86400.0
        purged: list[dict[str, Any]] = []
        trash_root = self.trash_dir.resolve(strict=False)
        for item in self.list_trash_mods():
            age_sec = now - float(item["trashed_at"])
            if age_sec < cutoff_sec:
                continue
            entry_path = Path(item["path"]).resolve(strict=False)
            if not entry_path.is_relative_to(trash_root) or entry_path == trash_root:
                skipped.append({"trash_name": item["name"], "reason": "outside_trash_root"})
                continue
            try:
                self.verify_pure_data_directory(entry_path)
                meta = self.assert_authored_by_reverie(entry_path)
                size_bytes = _dir_size_bytes(entry_path)
                if entry_path.is_dir():
                    shutil.rmtree(entry_path)
                else:
                    entry_path.unlink()
                mod_id = str(meta.get("mod_id") or item["mod_id"])
                self.db.record_mod_audit(
                    action="purge_trash",
                    mod_id=mod_id,
                    reason="trash_retention_expired",
                    bytes_delta=-size_bytes,
                    details={"trash_name": item["name"], "age_days": round(age_sec / 86400.0, 2)},
                )
                purged.append(
                    {
                        "trash_name": item["name"],
                        "mod_id": mod_id,
                        "bytes_delta": -size_bytes,
                    }
                )
            except ModGovernanceViolationError as exc:
                skipped.append({"trash_name": item["name"], "reason": str(exc)})
        return purged

    def evaluate_storage_and_govern(
        self,
        telemetry: TelemetrySnapshot,
        stale_days: int = 30,
    ) -> dict[str, Any]:
        """ストレージティアに応じて圧縮統合・古い低重要度 Mod 退避・期限切れゴミ箱掃除を実行する。"""
        tier = str(telemetry.storage_tier).upper()
        now = time.time()
        compacted: list[dict[str, Any]] = []
        pruned: list[dict[str, Any]] = []
        purged_trash: list[dict[str, Any]] = []
        skipped: list[dict[str, Any]] = []
        freeze_active = bool(getattr(telemetry, "storage_freeze_active", False))

        if tier == "ABUNDANT":
            return {
                "storage_tier": tier,
                "action_taken": False,
                "compacted": compacted,
                "pruned": pruned,
                "purged_trash": purged_trash,
                "skipped": skipped,
                "storage_freeze_active": freeze_active,
            }

        if tier == "STORAGE_FLOOR_FREEZE":
            # 空き容量がハードフロア未満の間は新規ファイルを 1 バイトも書かない（圧縮統合を禁止）。
            eff_free = float(getattr(telemetry, "effective_free_gb", 0.0))
            hard_floor = float(getattr(telemetry, "disk_hard_floor_gb", 0.0))
            freeze_reason = str(getattr(telemetry, "storage_freeze_reason", "") or "")
            if freeze_reason != "disk_below_hard_floor" and not (hard_floor > 0.0 and eff_free < hard_floor):
                compacted = self._compact_daily_journals(skipped)
            else:
                skipped.append({"mod_id": None, "reason": "compaction_blocked_disk_hard_floor"})
            # 期限切れゴミ箱の完全削除は書き込みを伴わず空き容量を回復できるため常に実行する。
            purged_trash = self._purge_expired_trash(now, skipped)

        if tier in ("CONSOLIDATE", "PRESSURE"):
            compacted = self._compact_daily_journals(skipped)

        if tier == "PRESSURE":
            stale_cutoff = max(0.0, float(stale_days)) * 86400.0
            for item in self.list_managed_mods():
                if not item["is_reverie_authored"]:
                    skipped.append({"mod_id": item["mod_id"], "reason": "foreign_mod"})
                    continue
                meta = item.get("meta") or {}
                lifecycle = str(meta.get("lifecycle_tier") or "")
                importance = float(meta.get("importance_score", 0.7))
                recall_count = int(meta.get("recall_hit_count", meta.get("recall_count", 0)))

                def _to_epoch(val: Any, fallback: float) -> float:
                    if val is None or val == "":
                        return fallback
                    if isinstance(val, (int, float)):
                        return float(val)
                    try:
                        return float(val)
                    except (TypeError, ValueError):
                        try:
                            return datetime.fromisoformat(str(val).replace("Z", "+00:00")).timestamp()
                        except ValueError:
                            return fallback

                last_recalled = _to_epoch(meta.get("last_recalled_at"), 0.0)
                ref_ts = max(
                    last_recalled,
                    _to_epoch(meta.get("updated_at", meta.get("created_at")), now),
                )
                age_sec = now - ref_ts

                if (
                    lifecycle != "monthly_archive"
                    and recall_count == 0
                    and importance < 0.5
                    and age_sec >= stale_cutoff
                ):
                    try:
                        res = self.safe_trash_mod(
                            Path(item["path"]),
                            reason="storage_pressure_prune",
                        )
                        pruned.append(res)
                    except ModGovernanceViolationError as exc:
                        skipped.append({"mod_id": item["mod_id"], "reason": str(exc)})

            purged_trash = self._purge_expired_trash(now, skipped)

        return {
            "storage_tier": tier,
            "action_taken": bool(compacted or pruned or purged_trash),
            "compacted": compacted,
            "pruned": pruned,
            "purged_trash": purged_trash,
            "skipped": skipped,
            "storage_freeze_active": freeze_active,
        }

    # --- 非破壊クリーンアップ計画 / 承認後実行 ---

    def plan_storage_cleanup(
        self,
        telemetry: TelemetrySnapshot | None = None,
        max_managed_mods: int = 64,
        max_generations_per_topic: int = 5,
        vault_budget_mb: float = 512.0,
        stale_days: int = 30,
    ) -> dict[str, Any]:
        """クリーンアップ計画を算出する（読み取り専用：ファイルの書込・移動・削除は一切行わない）。"""
        now = time.time()
        tier = str(telemetry.storage_tier).upper() if telemetry is not None else "UNKNOWN"

        shelf = self.engram.get_mods_shelf()
        pinned_ids: set[str] = set()
        if isinstance(shelf, dict):
            pinned_ids = {
                mid
                for mid in (_extract_mod_id(x) for x in (shelf.get("pinned_mods") or []))
                if mid
            }

        all_mods = self.list_managed_mods()
        total_bytes = sum(int(m.get("size_bytes", 0)) for m in all_mods)

        pinned_protected_count = 0
        foreign_protected_count = 0
        eligible: list[dict[str, Any]] = []  # reverie 著・非 Pin の管理対象
        for item in all_mods:
            if str(item["mod_id"]) in pinned_ids:
                pinned_protected_count += 1
                continue
            if not item["is_reverie_authored"]:
                foreign_protected_count += 1
                continue
            eligible.append(item)

        def _meta(item: dict[str, Any]) -> dict[str, Any]:
            m = item.get("meta")
            return m if isinstance(m, dict) else {}

        def _sort_key(item: dict[str, Any]) -> tuple[float, float]:
            m = _meta(item)
            ts = _to_epoch_safe(m.get("updated_at"), 0.0) or _to_epoch_safe(m.get("created_at"), 0.0)
            return (ts, float(item.get("importance_score", 0.0)))

        def _make_candidate(item: dict[str, Any], reason: str) -> dict[str, Any]:
            m = _meta(item)
            return {
                "mod_id": str(item["mod_id"]),
                "name": item["name"],
                "path": item["path"],
                "size_bytes": int(item.get("size_bytes", 0)),
                "reason": reason,
                "topic_key": _extract_topic_key(str(item["mod_id"]), m),
                "importance_score": float(item.get("importance_score", 0.0)),
            }

        # 日次ジャーナルの月次圧縮グループ
        journals_by_month: dict[str, list[dict[str, Any]]] = {}
        for item in eligible:
            m = _meta(item)
            if m.get("lifecycle_tier") != "daily_journal":
                continue
            bucket = _month_bucket_from_meta(m, now)
            journals_by_month.setdefault(bucket, []).append(item)
        compaction_groups: list[dict[str, Any]] = []
        compaction_bytes = 0
        for month, group in sorted(journals_by_month.items()):
            group_bytes = sum(int(g.get("size_bytes", 0)) for g in group)
            compaction_bytes += group_bytes
            compaction_groups.append(
                {
                    "month": month,
                    "archive_mod_id": f"reverie.archive.{month}",
                    "mod_ids": [str(g["mod_id"]) for g in group],
                    "estimated_reclaim_bytes": group_bytes,
                }
            )

        # トピック世代上限超過
        candidates: list[dict[str, Any]] = []
        seen: set[str] = set()

        def _add(item: dict[str, Any], reason: str) -> None:
            mid = str(item["mod_id"])
            if mid in seen:
                return
            seen.add(mid)
            candidates.append(_make_candidate(item, reason))

        non_journal_non_archive = [
            it
            for it in eligible
            if _meta(it).get("lifecycle_tier") not in ("monthly_archive", "daily_journal")
        ]
        gen_limit = max(1, int(max_generations_per_topic))
        topics: dict[str, list[dict[str, Any]]] = {}
        for item in non_journal_non_archive:
            key = _extract_topic_key(str(item["mod_id"]), _meta(item))
            topics.setdefault(key, []).append(item)
        for key in sorted(topics):
            group = topics[key]
            if len(group) > gen_limit:
                ordered = sorted(group, key=_sort_key)
                for item in ordered[: len(group) - gen_limit]:
                    _add(item, "generation_limit_exceeded")

        # Vault 件数・容量・ストレージティア超過
        budget_bytes = float(vault_budget_mb) * 1024 * 1024
        over_count = len(all_mods) > int(max_managed_mods)
        over_bytes = total_bytes > budget_bytes
        under_pressure = tier in ("CONSOLIDATE", "PRESSURE", "STORAGE_FLOOR_FREEZE")
        if over_count or over_bytes or under_pressure:
            remaining_count = len(all_mods) - len(candidates)
            remaining_bytes = total_bytes - sum(c["size_bytes"] for c in candidates)

            def _take(item: dict[str, Any]) -> None:
                nonlocal remaining_count, remaining_bytes
                before = len(candidates)
                _add(item, "vault_budget_or_count_exceeded")
                if len(candidates) > before:
                    remaining_count -= 1
                    remaining_bytes -= int(item.get("size_bytes", 0))

            pool = sorted(
                (it for it in non_journal_non_archive if str(it["mod_id"]) not in seen),
                key=_sort_key,
            )
            if under_pressure:
                stale_cutoff = max(0.0, float(stale_days)) * 86400.0
                for item in list(pool):
                    m = _meta(item)
                    importance = float(m.get("importance_score", 0.7))
                    recall_count = int(m.get("recall_hit_count", m.get("recall_count", 0)) or 0)
                    ref_ts = max(
                        _to_epoch_safe(m.get("last_recalled_at"), 0.0),
                        _to_epoch_safe(m.get("updated_at", m.get("created_at")), now),
                    )
                    if recall_count == 0 and importance < 0.5 and (now - ref_ts) >= stale_cutoff:
                        _take(item)
            for item in pool:
                if remaining_count <= int(max_managed_mods) and remaining_bytes <= budget_bytes:
                    break
                if str(item["mod_id"]) in seen:
                    continue
                _take(item)

        estimated_reclaim_bytes = sum(c["size_bytes"] for c in candidates) + compaction_bytes
        return {
            "status": "ok",
            "storage_tier": tier,
            "total_managed_mods": len(all_mods),
            "total_vault_bytes": total_bytes,
            "pinned_protected_count": pinned_protected_count,
            "foreign_protected_count": foreign_protected_count,
            "candidates": candidates,
            "compaction_groups": compaction_groups,
            "estimated_reclaim_bytes": estimated_reclaim_bytes,
            "recommended_action_params": {
                "candidate_mod_ids": [c["mod_id"] for c in candidates],
                "compact_daily_journals": bool(compaction_groups),
            },
        }

    def execute_cleanup_plan(
        self,
        candidate_mod_ids: list[str] | None = None,
        compact_daily_journals: bool = False,
    ) -> dict[str, Any]:
        """承認済み計画を 4 重ガード経由で実行し、ロールバック用に全ゴミ箱エントリ名を返す。"""
        trash_before = {x["trash_entry"] for x in self.list_trash_mods()}
        skipped: list[dict[str, Any]] = []
        compacted: list[dict[str, Any]] = []
        trashed: list[dict[str, Any]] = []
        trash_entries: list[str] = []
        known_entries: set[str] = set(trash_before)

        if compact_daily_journals:
            try:
                compacted = self._compact_daily_journals(skipped)
            except (ModGovernanceViolationError, OSError) as exc:
                skipped.append({"mod_id": None, "reason": f"compaction_failed: {exc}"})
            for item in self.list_trash_mods():
                name = item["trash_entry"]
                if name not in known_entries:
                    known_entries.add(name)
                    trash_entries.append(name)

        seen_ids: set[str] = set()
        for mid in candidate_mod_ids or []:
            if not isinstance(mid, str) or not mid.strip() or mid in seen_ids:
                continue
            seen_ids.add(mid)
            try:
                res = self.safe_trash_mod(mid, reason="approved_cleanup_plan")
            except (ModGovernanceViolationError, OSError) as exc:
                skipped.append({"mod_id": mid, "reason": str(exc)})
                continue
            trashed.append(res)
            name = str(res.get("trash_name") or "")
            if name and name not in known_entries:
                known_entries.add(name)
                trash_entries.append(name)

        # 念のため、上記経路で拾えなかった新規ゴミ箱エントリも漏れなく回収する。
        for item in self.list_trash_mods():
            name = item["trash_entry"]
            if name not in known_entries:
                known_entries.add(name)
                trash_entries.append(name)

        trash_sizes = {x["trash_entry"]: int(x["size_bytes"]) for x in self.list_trash_mods()}
        gross = sum(trash_sizes.get(n, 0) for n in trash_entries)
        archive_added = 0
        for c in compacted:
            archive_added += _dir_size_bytes(Path(str(c.get("archive_path", ""))))
        reclaimed_bytes = max(0, gross - archive_added)
        return {
            "status": "ok",
            "compacted": compacted,
            "trashed": trashed,
            "trash_entries": trash_entries,
            "skipped": skipped,
            "reclaimed_bytes": reclaimed_bytes,
        }


__all__ = [
    "FORBIDDEN_EXTENSIONS",
    "ModGovernanceViolationError",
    "ModGovernor",
]
