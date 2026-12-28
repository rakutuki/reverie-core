"""ワークスペース内のプロジェクト名を高速に推定する検出器。"""

from __future__ import annotations

import re
import threading
import time
from pathlib import Path

_SCAN_TTL_SEC = 60.0
_IGNORED_DIRS = frozenset(
    {
        ".git",
        ".venv",
        "venv",
        "__pycache__",
        "node_modules",
        ".mypy_cache",
        ".pytest_cache",
        ".ruff_cache",
        "runtime",
        "dist",
        "build",
    }
)
_IDE_TITLE_SPLIT_RE = re.compile(r"\s+[-–—]\s+")


class WorkspaceDetector:
    """浅いディレクトリキャッシュと IDE タイトル解析でアクティブプロジェクトを判定する。"""

    def __init__(self, workspace_roots: list[Path] | None = None) -> None:
        self._roots: list[Path] = [Path(p) for p in (workspace_roots or [])]
        self._lock = threading.RLock()
        self._last_scan_at = 0.0
        self._projects: dict[str, str] = {}

    def _refresh_if_needed(self) -> None:
        now = time.monotonic()
        with self._lock:
            if self._last_scan_at > 0.0 and (now - self._last_scan_at) < _SCAN_TTL_SEC:
                return
            discovered: dict[str, str] = {}
            for root in self._roots:
                try:
                    if not root.exists() or not root.is_dir():
                        continue
                    for entry in root.iterdir():
                        if not entry.is_dir():
                            continue
                        name = entry.name
                        if name.startswith(".") or name in _IGNORED_DIRS:
                            continue
                        discovered[name.lower()] = name
                except OSError:
                    continue
            self._projects = discovered
            self._last_scan_at = now

    def _extract_from_ide_title(self, exe_l: str, title: str) -> str | None:
        parts = [p.strip() for p in _IDE_TITLE_SPLIT_RE.split(title) if p.strip()]
        if len(parts) < 2:
            return None

        # VS Code / Cursor: "<file> - <project> - Visual Studio Code" / "Cursor"
        if any(k in exe_l for k in ("code.exe", "cursor.exe")) or parts[-1].lower() in (
            "visual studio code",
            "cursor",
        ):
            if len(parts) >= 3:
                return parts[-2]
            return parts[0]

        # Godot: "<scene> - <project> - Godot Engine"
        if "godot" in exe_l or "godot" in parts[-1].lower():
            if len(parts) >= 3:
                return parts[-2]
            return parts[0]

        # PyCharm: "<project> – <file>" or "<project> - <file> - PyCharm"
        if "pycharm" in exe_l or "pycharm" in parts[-1].lower():
            return parts[0]

        return None

    def detect_project(self, exe: str, title: str) -> str | None:
        """既知リポジトリ名または IDE タイトル形式からプロジェクト名を返す。"""
        if not title:
            return None
        self._refresh_if_needed()
        title_l = title.lower()
        with self._lock:
            projects = dict(self._projects)

        # 長いフォルダ名を優先して一致させる（誤一致防止）
        for name_l in sorted(projects.keys(), key=len, reverse=True):
            if name_l in title_l:
                return projects[name_l]

        return self._extract_from_ide_title((exe or "").lower(), title)


__all__ = ["WorkspaceDetector"]
