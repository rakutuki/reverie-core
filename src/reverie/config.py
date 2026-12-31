"""Reverie Core の設定と可変ポリシー管理（Mechanism と Policy の分離）。"""

from __future__ import annotations

import json
import math
import os
import threading
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 18090
DEFAULT_ENGRAM_URL = "http://127.0.0.1:18080"
FORBIDDEN_LOCAL_PORT = 8080

VALID_PRESENCE_MODES: tuple[str, ...] = (
    "strict_silence",
    "silent_observer_rom",
    "murmur_observer",
    "companion_chat",
    "adaptive_learned",
)
VALID_OBSERVATION_MODES: tuple[str, ...] = (
    "metadata_only",
    "ambient_screen_learn",
    "input_habit_and_assist",
)
VALID_PRECHECK_MODES: tuple[str, ...] = (
    "cached_fast",
    "strict_live",
    "off",
)
DEFAULT_PRIVACY_CATEGORIES: dict[str, bool] = {
    "password_managers": True,
    "private_browsing": True,
    "auth_payment": True,
    "secret_files": True,
}

_VALID_POLICY_KEYS = frozenset(
    {
        "presence_mode",
        "observation_mode",
        "ambient_screen_interval_sec",
        "privacy_categories",
        "precheck_mode",
        "default_shield",
        "web_research_enabled",
        "searxng_url",
        "auto_discover_project_logs",
        "auto_morning_briefing",
        "clipboard_assist_enabled",
    }
)


def _atomic_write_json(path: Path, payload: dict[str, Any]) -> None:
    """JSON ファイルを同一ディレクトリの一時ファイル経由でアトミックに書き込む。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = path.with_name(f".{path.name}.tmp")
    data = json.dumps(payload, ensure_ascii=False, indent=2) + "\n"
    with tmp_path.open("w", encoding="utf-8", newline="\n") as fh:
        fh.write(data)
        fh.flush()
        os.fsync(fh.fileno())
    os.replace(tmp_path, path)


class PolicyConfig:
    """実行時に動的変更可能な可変ポリシー（スレッドセーフ・JSON 永続化）。"""

    def __init__(
        self,
        presence_mode: str = "adaptive_learned",
        observation_mode: str = "metadata_only",
        ambient_screen_interval_sec: float = 45.0,
        privacy_categories: dict[str, bool] | None = None,
        precheck_mode: str = "cached_fast",
        default_shield: bool = True,
        web_research_enabled: bool = True,
        searxng_url: str | None = None,
        auto_discover_project_logs: bool = True,
        auto_morning_briefing: bool = True,
        clipboard_assist_enabled: bool = True,
        path: Path | None = None,
    ) -> None:
        self._lock = threading.RLock()
        self.path: Path | None = Path(path) if path is not None else None
        self._presence_mode = "adaptive_learned"
        self._observation_mode = "metadata_only"
        self._ambient_screen_interval_sec = 45.0
        self._privacy_categories = dict(DEFAULT_PRIVACY_CATEGORIES)
        self._precheck_mode = "cached_fast"
        self._default_shield = True
        self._web_research_enabled = True
        self._searxng_url = str(os.environ.get("REVERIE_SEARXNG_URL", "") or "").strip()
        self._auto_discover_project_logs = True
        self._auto_morning_briefing = True
        self._clipboard_assist_enabled = True

        init_patch: dict[str, Any] = {
            "presence_mode": presence_mode,
            "observation_mode": observation_mode,
            "ambient_screen_interval_sec": ambient_screen_interval_sec,
            "precheck_mode": precheck_mode,
            "default_shield": default_shield,
            "web_research_enabled": web_research_enabled,
            "auto_discover_project_logs": auto_discover_project_logs,
            "auto_morning_briefing": auto_morning_briefing,
            "clipboard_assist_enabled": clipboard_assist_enabled,
        }
        if searxng_url is not None:
            init_patch["searxng_url"] = searxng_url
        if privacy_categories is not None:
            init_patch["privacy_categories"] = privacy_categories
        self.update(init_patch, persist=False)

    @property
    def presence_mode(self) -> str:
        with self._lock:
            return self._presence_mode

    @property
    def observation_mode(self) -> str:
        with self._lock:
            return self._observation_mode

    @property
    def ambient_screen_interval_sec(self) -> float:
        with self._lock:
            return self._ambient_screen_interval_sec

    @property
    def privacy_categories(self) -> dict[str, bool]:
        with self._lock:
            return dict(self._privacy_categories)

    @property
    def precheck_mode(self) -> str:
        with self._lock:
            return self._precheck_mode

    @property
    def default_shield(self) -> bool:
        with self._lock:
            return self._default_shield

    @property
    def web_research_enabled(self) -> bool:
        with self._lock:
            return self._web_research_enabled

    @property
    def searxng_url(self) -> str:
        with self._lock:
            return self._searxng_url

    @property
    def auto_discover_project_logs(self) -> bool:
        with self._lock:
            return self._auto_discover_project_logs

    @property
    def auto_morning_briefing(self) -> bool:
        with self._lock:
            return self._auto_morning_briefing

    @property
    def clipboard_assist_enabled(self) -> bool:
        with self._lock:
            return self._clipboard_assist_enabled

    def snapshot(self) -> dict[str, Any]:
        """現在のポリシー状態のスナップショット辞書を返す。"""
        with self._lock:
            return {
                "presence_mode": self._presence_mode,
                "observation_mode": self._observation_mode,
                "ambient_screen_interval_sec": self._ambient_screen_interval_sec,
                "privacy_categories": dict(self._privacy_categories),
                "precheck_mode": self._precheck_mode,
                "default_shield": self._default_shield,
                "web_research_enabled": self._web_research_enabled,
                "searxng_url": self._searxng_url,
                "auto_discover_project_logs": self._auto_discover_project_logs,
                "auto_morning_briefing": self._auto_morning_briefing,
                "clipboard_assist_enabled": self._clipboard_assist_enabled,
            }

    def update(self, patch: dict[str, Any], persist: bool = True) -> dict[str, Any]:
        """パッチを検証したうえで適用し、必要に応じてファイルへ保存する。"""
        if not isinstance(patch, dict):
            raise ValueError("patch must be a dict")

        unknown_keys = set(patch.keys()) - _VALID_POLICY_KEYS
        if unknown_keys:
            raise ValueError(f"Unknown policy keys: {sorted(unknown_keys)}")

        with self._lock:
            new_presence = self._presence_mode
            new_observation = self._observation_mode
            new_interval = self._ambient_screen_interval_sec
            new_categories = dict(self._privacy_categories)
            new_precheck = self._precheck_mode
            new_default_shield = self._default_shield
            new_web_research = self._web_research_enabled
            new_searxng_url = self._searxng_url
            new_auto_discover = self._auto_discover_project_logs
            new_auto_morning = self._auto_morning_briefing
            new_clipboard_assist = self._clipboard_assist_enabled

            if "presence_mode" in patch:
                val = patch["presence_mode"]
                if val not in VALID_PRESENCE_MODES:
                    raise ValueError(
                        f"Invalid presence_mode {val!r}; expected one of {VALID_PRESENCE_MODES}"
                    )
                new_presence = val

            if "observation_mode" in patch:
                val = patch["observation_mode"]
                if val not in VALID_OBSERVATION_MODES:
                    raise ValueError(
                        f"Invalid observation_mode {val!r}; expected one of {VALID_OBSERVATION_MODES}"
                    )
                new_observation = val

            if "ambient_screen_interval_sec" in patch:
                raw_val = patch["ambient_screen_interval_sec"]
                if isinstance(raw_val, bool) or not isinstance(raw_val, (int, float)):
                    raise ValueError(
                        f"Invalid ambient_screen_interval_sec {raw_val!r}; expected float >= 1.0"
                    )
                val = float(raw_val)
                if not math.isfinite(val) or val < 1.0:
                    raise ValueError(
                        f"ambient_screen_interval_sec must be finite and >= 1.0, got {val!r}"
                    )
                new_interval = val

            if "privacy_categories" in patch:
                cat_patch = patch["privacy_categories"]
                if not isinstance(cat_patch, dict):
                    raise ValueError("privacy_categories must be a dict")
                for key, enabled in cat_patch.items():
                    if key not in DEFAULT_PRIVACY_CATEGORIES:
                        raise ValueError(
                            f"Unknown privacy category {key!r}; expected one of "
                            f"{sorted(DEFAULT_PRIVACY_CATEGORIES.keys())}"
                        )
                    if not isinstance(enabled, bool):
                        raise ValueError(
                            f"privacy_categories[{key!r}] must be bool, got {type(enabled).__name__}"
                        )
                    new_categories[key] = enabled

            if "precheck_mode" in patch:
                val = patch["precheck_mode"]
                if val not in VALID_PRECHECK_MODES:
                    raise ValueError(
                        f"Invalid precheck_mode {val!r}; expected one of {VALID_PRECHECK_MODES}"
                    )
                new_precheck = val

            if "default_shield" in patch:
                val = patch["default_shield"]
                if not isinstance(val, bool):
                    raise ValueError(
                        f"default_shield must be bool, got {type(val).__name__}"
                    )
                new_default_shield = val

            if "web_research_enabled" in patch:
                val = patch["web_research_enabled"]
                if not isinstance(val, bool):
                    raise ValueError(
                        f"web_research_enabled must be bool, got {type(val).__name__}"
                    )
                new_web_research = val

            if "searxng_url" in patch:
                val = patch["searxng_url"]
                if val is None:
                    new_searxng_url = ""
                elif not isinstance(val, str):
                    raise ValueError(
                        f"searxng_url must be str, got {type(val).__name__}"
                    )
                else:
                    cleaned = val.strip()
                    if cleaned and not (
                        cleaned.startswith("http://") or cleaned.startswith("https://")
                    ):
                        raise ValueError("searxng_url must start with http:// or https://")
                    new_searxng_url = cleaned

            if "auto_discover_project_logs" in patch:
                val = patch["auto_discover_project_logs"]
                if not isinstance(val, bool):
                    raise ValueError(
                        f"auto_discover_project_logs must be bool, got {type(val).__name__}"
                    )
                new_auto_discover = val

            if "auto_morning_briefing" in patch:
                val = patch["auto_morning_briefing"]
                if not isinstance(val, bool):
                    raise ValueError(
                        f"auto_morning_briefing must be bool, got {type(val).__name__}"
                    )
                new_auto_morning = val

            if "clipboard_assist_enabled" in patch:
                val = patch["clipboard_assist_enabled"]
                if not isinstance(val, bool):
                    raise ValueError(
                        f"clipboard_assist_enabled must be bool, got {type(val).__name__}"
                    )
                new_clipboard_assist = val

            self._presence_mode = new_presence
            self._observation_mode = new_observation
            self._ambient_screen_interval_sec = new_interval
            self._privacy_categories = new_categories
            self._precheck_mode = new_precheck
            self._default_shield = new_default_shield
            self._web_research_enabled = new_web_research
            self._searxng_url = new_searxng_url
            self._auto_discover_project_logs = new_auto_discover
            self._auto_morning_briefing = new_auto_morning
            self._clipboard_assist_enabled = new_clipboard_assist

            snap = self.snapshot()
            if persist and self.path is not None:
                _atomic_write_json(self.path, snap)
            return snap

    def save(self) -> None:
        """現在のポリシーを JSON ファイルへアトミック保存する。"""
        with self._lock:
            if self.path is None:
                return
            _atomic_write_json(self.path, self.snapshot())

    @classmethod
    def load(cls, path: Path) -> PolicyConfig:
        """指定パスからポリシーを読み込む（存在しない場合は既定値で生成）。"""
        target = Path(path)
        if not target.exists():
            return cls(path=target)

        with target.open("r", encoding="utf-8") as fh:
            raw = json.load(fh)
        if not isinstance(raw, dict):
            raise ValueError(f"Policy file {target} must contain a JSON object")

        cfg = cls(path=target)
        filtered = {k: v for k, v in raw.items() if k in _VALID_POLICY_KEYS}
        if "privacy_categories" in filtered and isinstance(filtered["privacy_categories"], dict):
            filtered["privacy_categories"] = {
                k: v
                for k, v in filtered["privacy_categories"].items()
                if k in DEFAULT_PRIVACY_CATEGORIES
            }
        cfg.update(filtered, persist=False)
        return cfg


@dataclass
class ReverieConfig:
    """Reverie Core の起動・ディレクトリ・ストレージ閾値設定。"""

    host: str = DEFAULT_HOST
    port: int = DEFAULT_PORT
    engram_url: str = DEFAULT_ENGRAM_URL
    deep_cortex_url: str | None = None
    runtime_dir: Path = field(default_factory=lambda: Path("runtime"))
    managed_mods_dir: Path = field(default_factory=lambda: Path("runtime") / "managed_mods")
    episodes_db_path: Path = field(default_factory=lambda: Path("runtime") / "episodes.db")
    policy_path: Path = field(default_factory=lambda: Path("runtime") / "policy.json")
    workspace_roots: list[Path] = field(default_factory=list)
    managed_vault_budget_mb: float = 512.0
    max_managed_mods: int = 64
    disk_green_gb: float = 30.0
    disk_yellow_gb: float = 15.0
    enable_c_drive_floor_by_default: bool = False
    trash_retention_days: int = 7
    poll_interval_sec: float = 1.5
    idle_reverie_sec: float = 300.0
    max_generations_per_topic: int = 5
    fast_probe_timeout_sec: float = 0.8
    max_concurrent_jobs: int = 2
    callback_min_turn_gap_sec: float = 1.5
    avatar_assets_dir: Path | None = None
    watched_log_paths: list[Path] = field(default_factory=list)
    allow_os_audio_playback: bool = True
    policy: PolicyConfig = field(default_factory=PolicyConfig)

    def __post_init__(self) -> None:
        if int(self.port) == FORBIDDEN_LOCAL_PORT:
            raise ValueError(
                f"Port {FORBIDDEN_LOCAL_PORT} is reserved for the upstream LLM and cannot be bound locally."
            )
        self.runtime_dir = Path(self.runtime_dir)
        self.managed_mods_dir = Path(self.managed_mods_dir)
        self.episodes_db_path = Path(self.episodes_db_path)
        self.policy_path = Path(self.policy_path)
        self.workspace_roots = [Path(p) for p in self.workspace_roots]
        self.avatar_assets_dir = (
            Path(self.avatar_assets_dir) if self.avatar_assets_dir is not None and str(self.avatar_assets_dir).strip() else None
        )
        self.watched_log_paths = [Path(p) for p in self.watched_log_paths]
        if os.environ.get("REVERIE_DISABLE_OS_AUDIO", "").strip().lower() in ("1", "true", "yes"):
            self.allow_os_audio_playback = False
        else:
            self.allow_os_audio_playback = bool(self.allow_os_audio_playback)

    def ensure_dirs(self) -> None:
        """必要なランタイムディレクトリを作成する。"""
        self.runtime_dir.mkdir(parents=True, exist_ok=True)
        self.managed_mods_dir.mkdir(parents=True, exist_ok=True)
        (self.managed_mods_dir / ".trash").mkdir(parents=True, exist_ok=True)
        (self.runtime_dir / "notes").mkdir(parents=True, exist_ok=True)
        (self.runtime_dir / "notes" / ".trash").mkdir(parents=True, exist_ok=True)
        self.episodes_db_path.parent.mkdir(parents=True, exist_ok=True)
        self.policy_path.parent.mkdir(parents=True, exist_ok=True)

    @classmethod
    def from_runtime_dir(cls, runtime_dir: Path | str, **overrides: Any) -> ReverieConfig:
        """runtime_dir を基準に既定パスを組み立て、既存 policy.json があれば読み込む。"""
        base = Path(runtime_dir)
        kw = dict(overrides)

        port = kw.get("port", DEFAULT_PORT)
        if int(port) == FORBIDDEN_LOCAL_PORT:
            raise ValueError(
                f"Port {FORBIDDEN_LOCAL_PORT} is reserved for the upstream LLM and cannot be bound locally."
            )

        managed_mods_dir = Path(kw.pop("managed_mods_dir", base / "managed_mods"))
        episodes_db_path = Path(kw.pop("episodes_db_path", base / "episodes.db"))
        policy_path = Path(kw.pop("policy_path", base / "policy.json"))
        workspace_roots = [
            Path(p) for p in kw.pop("workspace_roots", [base.resolve().parent])
        ]
        policy = kw.pop("policy", None)
        if policy is None:
            policy = PolicyConfig.load(policy_path)

        return cls(
            runtime_dir=base,
            managed_mods_dir=managed_mods_dir,
            episodes_db_path=episodes_db_path,
            policy_path=policy_path,
            workspace_roots=workspace_roots,
            policy=policy,
            **kw,
        )
