"""自宅 LAN マルチ PC 横断コンテキストメッシュ（`pc-monitor` `:8090` 読み取りブリッジ＋衛星ハートビート）。

- `PcMonitorHubBridge` は厳格に読み取り専用の `GET <pc_monitor_url>/api/state` のみを発行し、
  変更系エンドポイント（`POST /api/start|stop|profile/switch` 等）を一切呼び出さない。
- OS マシンホスト名（`"host"` フィールド）はレスポンス・アラートから完全除去し、クリーンなノード
  エイリアス（`notebook`, `desktop`, `ubuntu` 等）のみを保持する。
- デスクトップ PC の GPU/CPU が高負荷（ゲーム・大規模推論）と検知された間は、当該ノードへの
  バックグラウンド SSH 自己学習を自動待機（`defer_ssh_when_remote_busy`）する。
- 依存は Python 標準ライブラリのみ。
"""

from __future__ import annotations

import ipaddress
import json
import math
import re
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

from reverie.config import PolicyConfig, _atomic_write_json
from reverie.senses.privacy_filter import PrivacyFilter, scrub_sensitive_text

MULTI_PC_MESH_FILENAME = "multi_pc_mesh.local.json"

_VALID_MESH_CONFIG_KEYS: frozenset[str] = frozenset(
    {
        "enabled",
        "pc_monitor_url",
        "poll_interval_sec",
        "defer_ssh_when_remote_busy",
        "remote_busy_gpu_pct",
        "remote_busy_cpu_pct",
        "allow_authenticated_lan_satellite",
        "satellite_shared_token",
    }
)
_NODE_ID_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,31}$")
_SATELLITE_TTL_SEC = 180.0
class _NoRedirectHandler(urllib.request.HTTPRedirectHandler):
    """3xx リダイレクトを拒否し、設定外ホストへの SSRF / ヘッダ転送を構造防止する。"""

    def redirect_request(self, req: Any, fp: Any, code: int, msg: str, headers: Any, newurl: str) -> Any:
        raise urllib.error.HTTPError(req.full_url, code, f"Redirect blocked ({code})", headers, fp)


_NO_PROXY_OPENER = urllib.request.build_opener(
    urllib.request.ProxyHandler({}),
    _NoRedirectHandler(),
)
_TAILSCALE_CGNAT_NET = ipaddress.IPv4Network((0x64400000, 10))  # 100.64.0.0/10
_RFC1918_NETS = (
    ipaddress.IPv4Network((0x0A000000, 8)),   # RFC1918 Class A (/8)
    ipaddress.IPv4Network((0xAC100000, 12)),  # RFC1918 Class B (/12)
    ipaddress.IPv4Network((0xC0A80000, 16)),  # RFC1918 Class C (/16)
)


class MultiPcMeshConfigError(ValueError):
    """Multi-PC Mesh 設定の検証エラー。"""


def _validate_mesh_url(raw_url: Any) -> str:
    if raw_url is None:
        return ""
    if not isinstance(raw_url, str):
        raise MultiPcMeshConfigError("pc_monitor_url must be a string")
    url = raw_url.strip().rstrip("/")
    if not url:
        return ""
    if any(ord(ch) < 0x20 or ord(ch) == 0x7F or ch.isspace() for ch in url) or len(url) > 256:
        raise MultiPcMeshConfigError("pc_monitor_url contains control/whitespace characters or is too long")
    parsed = urllib.parse.urlparse(url)
    if parsed.scheme.lower() not in ("http", "https"):
        raise MultiPcMeshConfigError("pc_monitor_url must use http:// or https://")
    if not parsed.hostname:
        raise MultiPcMeshConfigError("pc_monitor_url must include a valid hostname")
    try:
        _ = parsed.port
    except ValueError as exc:
        raise MultiPcMeshConfigError("pc_monitor_url contains an invalid port") from exc
    if parsed.username is not None or parsed.password is not None:
        raise MultiPcMeshConfigError("pc_monitor_url must not contain embedded credentials")
    return url


def _validate_finite(name: str, value: Any, lo: float, hi: float) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise MultiPcMeshConfigError(f"{name} must be a finite number")
    f = float(value)
    if not math.isfinite(f) or f < lo or f > hi:
        raise MultiPcMeshConfigError(f"{name} must be in [{lo}, {hi}]")
    return f


def _is_lan_or_loopback_ip(addr: str) -> bool:
    """ループバック・RFC1918 私的 LAN・Tailscale CGNAT (100.64.0.0/10) のみ True。"""
    cleaned = (addr or "").strip()
    if not cleaned:
        return False
    if cleaned.startswith("[") and "]" in cleaned:
        cleaned = cleaned[1 : cleaned.index("]")]
    elif cleaned.count(":") == 1 and "." in cleaned:
        cleaned = cleaned.split(":", 1)[0]
    if cleaned.lower() == "localhost":
        return True
    try:
        ip_obj = ipaddress.ip_address(cleaned)
    except ValueError:
        return False
    if isinstance(ip_obj, ipaddress.IPv6Address) and ip_obj.ipv4_mapped is not None:
        ip_obj = ip_obj.ipv4_mapped
    if ip_obj.is_loopback:
        return True
    if isinstance(ip_obj, ipaddress.IPv4Address):
        if any(ip_obj in net for net in _RFC1918_NETS):
            return True
        if ip_obj in _TAILSCALE_CGNAT_NET:
            return True
    return False


def _get_all_headers(headers: Any, name: str) -> list[str]:
    if headers is None:
        return []
    get_all = getattr(headers, "get_all", None)
    if callable(get_all):
        vals = get_all(name)
        return [str(v) for v in (vals or []) if v]
    if hasattr(headers, "get"):
        val = headers.get(name)
        return [str(val)] if val else []
    return []


def is_allowed_satellite_peer(client_ip: str, headers: Any = None) -> bool:
    """サテライト用エンドポイントのピア IP および全転送ヘッダ行が LAN / Loopback であることを検証する。"""
    if not _is_lan_or_loopback_ip(client_ip):
        return False
    for xff in _get_all_headers(headers, "X-Forwarded-For"):
        for part in xff.split(","):
            if not _is_lan_or_loopback_ip(part):
                return False
    for forwarded in _get_all_headers(headers, "Forwarded"):
        for seg in forwarded.split(","):
            for kv in seg.split(";"):
                kv_s = kv.strip()
                if kv_s.lower().startswith("for="):
                    val = kv_s[4:].strip().strip('"')
                    if not _is_lan_or_loopback_ip(val):
                        return False
    return True


class MultiPcMeshConfig:
    """スレッドセーフなマルチ PC メッシュ設定（`runtime/multi_pc_mesh.local.json`）。"""

    def __init__(
        self,
        *,
        enabled: bool = True,
        pc_monitor_url: str = "http://127.0.0.1:8090",
        poll_interval_sec: float = 15.0,
        defer_ssh_when_remote_busy: bool = True,
        remote_busy_gpu_pct: float = 75.0,
        remote_busy_cpu_pct: float = 85.0,
        allow_authenticated_lan_satellite: bool = False,
        satellite_shared_token: str = "",
        path: Path | None = None,
    ) -> None:
        self._lock = threading.RLock()
        self._path: Path | None = Path(path) if path is not None else None
        self._enabled = True
        self._pc_monitor_url = "http://127.0.0.1:8090"
        self._poll_interval_sec = 15.0
        self._defer_ssh_when_remote_busy = True
        self._remote_busy_gpu_pct = 75.0
        self._remote_busy_cpu_pct = 85.0
        self._allow_authenticated_lan_satellite = False
        self._satellite_shared_token = ""

        self.update(
            {
                "enabled": enabled,
                "pc_monitor_url": pc_monitor_url,
                "poll_interval_sec": poll_interval_sec,
                "defer_ssh_when_remote_busy": defer_ssh_when_remote_busy,
                "remote_busy_gpu_pct": remote_busy_gpu_pct,
                "remote_busy_cpu_pct": remote_busy_cpu_pct,
                "allow_authenticated_lan_satellite": allow_authenticated_lan_satellite,
                "satellite_shared_token": satellite_shared_token,
            },
            persist=False,
        )

    @property
    def enabled(self) -> bool:
        with self._lock:
            return self._enabled

    @property
    def pc_monitor_url(self) -> str:
        with self._lock:
            return self._pc_monitor_url

    @property
    def poll_interval_sec(self) -> float:
        with self._lock:
            return self._poll_interval_sec

    @property
    def defer_ssh_when_remote_busy(self) -> bool:
        with self._lock:
            return self._defer_ssh_when_remote_busy

    @property
    def remote_busy_gpu_pct(self) -> float:
        with self._lock:
            return self._remote_busy_gpu_pct

    @property
    def remote_busy_cpu_pct(self) -> float:
        with self._lock:
            return self._remote_busy_cpu_pct

    @property
    def allow_authenticated_lan_satellite(self) -> bool:
        with self._lock:
            return self._allow_authenticated_lan_satellite

    @property
    def satellite_shared_token(self) -> str:
        with self._lock:
            return self._satellite_shared_token

    def get_satellite_auth_state(self) -> tuple[bool, str]:
        """サテライト許可フラグと共有トークンを単一ロック下で原子的に読み出す。"""
        with self._lock:
            return self._allow_authenticated_lan_satellite, self._satellite_shared_token

    def snapshot(self, *, include_secret: bool = False) -> dict[str, Any]:
        """設定スナップショットを返す。API 応答用（既定）では生トークンを絶対に返さない。"""
        with self._lock:
            data: dict[str, Any] = {
                "enabled": self._enabled,
                "pc_monitor_url": self._pc_monitor_url,
                "poll_interval_sec": self._poll_interval_sec,
                "defer_ssh_when_remote_busy": self._defer_ssh_when_remote_busy,
                "remote_busy_gpu_pct": self._remote_busy_gpu_pct,
                "remote_busy_cpu_pct": self._remote_busy_cpu_pct,
                "allow_authenticated_lan_satellite": self._allow_authenticated_lan_satellite,
                "token_configured": len(self._satellite_shared_token) >= 24,
            }
            if include_secret:
                data["satellite_shared_token"] = self._satellite_shared_token
            return data

    def _persisted_dict_locked(self) -> dict[str, Any]:
        return {
            "enabled": self._enabled,
            "pc_monitor_url": self._pc_monitor_url,
            "poll_interval_sec": self._poll_interval_sec,
            "defer_ssh_when_remote_busy": self._defer_ssh_when_remote_busy,
            "remote_busy_gpu_pct": self._remote_busy_gpu_pct,
            "remote_busy_cpu_pct": self._remote_busy_cpu_pct,
            "allow_authenticated_lan_satellite": self._allow_authenticated_lan_satellite,
            "satellite_shared_token": self._satellite_shared_token,
        }

    def update(self, patch: dict[str, Any], persist: bool = True) -> dict[str, Any]:
        if not isinstance(patch, dict):
            raise MultiPcMeshConfigError("patch must be a dict")
        unknown = set(patch.keys()) - _VALID_MESH_CONFIG_KEYS
        if unknown:
            raise MultiPcMeshConfigError(f"Unknown multi-PC mesh config keys: {sorted(unknown)}")

        with self._lock:
            new_enabled = self._enabled
            new_url = self._pc_monitor_url
            new_poll = self._poll_interval_sec
            new_defer = self._defer_ssh_when_remote_busy
            new_gpu = self._remote_busy_gpu_pct
            new_cpu = self._remote_busy_cpu_pct
            new_allow_sat = self._allow_authenticated_lan_satellite
            new_token = self._satellite_shared_token

            if "enabled" in patch:
                if not isinstance(patch["enabled"], bool):
                    raise MultiPcMeshConfigError("enabled must be bool")
                new_enabled = patch["enabled"]
            if "pc_monitor_url" in patch:
                new_url = _validate_mesh_url(patch["pc_monitor_url"])
            if "poll_interval_sec" in patch:
                new_poll = _validate_finite("poll_interval_sec", patch["poll_interval_sec"], 1.0, 3600.0)
            if "defer_ssh_when_remote_busy" in patch:
                if not isinstance(patch["defer_ssh_when_remote_busy"], bool):
                    raise MultiPcMeshConfigError("defer_ssh_when_remote_busy must be bool")
                new_defer = patch["defer_ssh_when_remote_busy"]
            if "remote_busy_gpu_pct" in patch:
                new_gpu = _validate_finite("remote_busy_gpu_pct", patch["remote_busy_gpu_pct"], 10.0, 100.0)
            if "remote_busy_cpu_pct" in patch:
                new_cpu = _validate_finite("remote_busy_cpu_pct", patch["remote_busy_cpu_pct"], 10.0, 100.0)
            if "allow_authenticated_lan_satellite" in patch:
                if not isinstance(patch["allow_authenticated_lan_satellite"], bool):
                    raise MultiPcMeshConfigError("allow_authenticated_lan_satellite must be bool")
                new_allow_sat = patch["allow_authenticated_lan_satellite"]
            if "satellite_shared_token" in patch:
                tok = patch["satellite_shared_token"]
                if not isinstance(tok, str):
                    raise MultiPcMeshConfigError("satellite_shared_token must be str")
                tok = tok.strip()
                if len(tok) > 256 or any(ord(c) < 0x20 for c in tok):
                    raise MultiPcMeshConfigError("satellite_shared_token is invalid")
                new_token = tok

            self._enabled = new_enabled
            self._pc_monitor_url = new_url
            self._poll_interval_sec = new_poll
            self._defer_ssh_when_remote_busy = new_defer
            self._remote_busy_gpu_pct = new_gpu
            self._remote_busy_cpu_pct = new_cpu
            self._allow_authenticated_lan_satellite = new_allow_sat
            self._satellite_shared_token = new_token

            if persist and self._path is not None:
                _atomic_write_json(self._path, self._persisted_dict_locked())
            return self.snapshot(include_secret=False)

    @classmethod
    def load(cls, path: Path) -> MultiPcMeshConfig:
        target = Path(path)
        if not target.exists():
            return cls(path=target)
        try:
            with target.open("r", encoding="utf-8") as fh:
                raw = json.load(fh)
        except (OSError, ValueError):
            return cls(path=target)
        if not isinstance(raw, dict):
            return cls(path=target)
        cfg = cls(path=target)
        filtered = {k: v for k, v in raw.items() if k in _VALID_MESH_CONFIG_KEYS}
        try:
            cfg.update(filtered, persist=False)
        except MultiPcMeshConfigError:
            pass
        return cfg


def _num(val: Any) -> float | None:
    if isinstance(val, bool) or val is None:
        return None
    try:
        f = float(val)
    except (TypeError, ValueError):
        return None
    return round(f, 2) if math.isfinite(f) else None


def _bytes_or_mb_to_mb(val: Any) -> float | None:
    n = _num(val)
    if n is None:
        return None
    # pc-monitor reports *_mem_used / *_mem_total in raw bytes (e.g. 34_139_537_408)
    if n > 1_048_576.0:
        return round(n / (1024.0 * 1024.0), 2)
    return n


def _extract_gpu_metrics(hw: dict[str, Any], entry: dict[str, Any]) -> tuple[float | None, float | None, float | None, float | None]:
    """pc-monitor の多様な GPU フィールド形式（フラット arc_*/nv_*/amd_* 含む）から (util_pct, vram_used_mb, vram_total_mb, temp_c) を抽出する。"""
    candidates: list[dict[str, Any]] = []
    for src in (hw, entry):
        if not isinstance(src, dict):
            continue
        # pc-monitor flat vendor telemetry (arc_*, nv_*, amd_*)
        for vendor in ("arc", "nv", "amd"):
            if src.get(f"{vendor}_present") is False:
                continue
            v_util = src.get(f"{vendor}_util")
            v_used = src.get(f"{vendor}_mem_used", src.get(f"{vendor}_vram_used_mb"))
            v_tot = src.get(f"{vendor}_mem_total", src.get(f"{vendor}_vram_total_mb"))
            v_temp = src.get(f"{vendor}_temp")
            if any(x is not None for x in (v_util, v_used, v_tot, v_temp)):
                candidates.append(
                    {
                        "util": v_util,
                        "vram_used_mb": _bytes_or_mb_to_mb(v_used),
                        "vram_total_mb": _bytes_or_mb_to_mb(v_tot),
                        "temp_c": v_temp,
                    }
                )
        for key in ("gpu", "arc", "dgpu", "nvidia", "igpu"):
            sub = src.get(key)
            if isinstance(sub, dict):
                candidates.append(sub)
        gpus = src.get("gpus")
        if isinstance(gpus, list):
            for item in gpus:
                if isinstance(item, dict):
                    candidates.append(item)

    best_util: float | None = None
    vram_used: float | None = None
    vram_total: float | None = None
    temp_c: float | None = None

    for c in candidates:
        u = _num(c.get("util", c.get("util_pct", c.get("gpu_util", c.get("busy_pct")))))
        vu = _bytes_or_mb_to_mb(c.get("vram_used_mb", c.get("vram_used", c.get("mem_used"))))
        vt = _bytes_or_mb_to_mb(c.get("vram_total_mb", c.get("vram_total", c.get("mem_total"))))
        tc = _num(c.get("temp_c", c.get("temp")))
        is_better = u is not None and (best_util is None or u > best_util)
        if is_better:
            best_util = u
            if vu is not None:
                vram_used = vu
            if vt is not None:
                vram_total = vt
            if tc is not None:
                temp_c = tc
        if vu is not None and vram_used is None:
            vram_used = vu
        if vt is not None and vram_total is None:
            vram_total = vt
        if tc is not None and temp_c is None:
            temp_c = tc

    if best_util is None:
        best_util = _num(hw.get("gpu_util_pct", hw.get("gpu_util", entry.get("gpu_util_pct", entry.get("gpu_util")))))
    if vram_used is None:
        vram_used = _bytes_or_mb_to_mb(hw.get("vram_used_mb", entry.get("vram_used_mb")))
    if vram_total is None:
        vram_total = _bytes_or_mb_to_mb(hw.get("vram_total_mb", entry.get("vram_total_mb")))
    if temp_c is None:
        temp_c = _num(hw.get("gpu_temp_c", entry.get("gpu_temp_c")))

    return best_util, vram_used, vram_total, temp_c


def _scrub_hostname(text: str, raw_hosts: set[str]) -> str:
    out = scrub_sensitive_text(str(text or ""))
    for host in sorted((h for h in raw_hosts if len(h) >= 3), key=len, reverse=True):
        out = re.sub(re.escape(host), "<HOST>", out, flags=re.IGNORECASE)
    return out


class PcMonitorHubBridge:
    """`pc-monitor` `:8090` 読み取り専用ブリッジ ＋ 軽量 `reverie-satellite` 合流ストア。"""

    def __init__(
        self,
        config: MultiPcMeshConfig,
        *,
        privacy_filter: PrivacyFilter | None = None,
        timeout_sec: float = 1.2,
    ) -> None:
        self.config = config
        self._timeout_sec = max(0.2, float(timeout_sec))
        self._lock = threading.RLock()
        self._privacy = privacy_filter or PrivacyFilter(PolicyConfig(default_shield=True))
        self._hub_online = False
        self._last_poll_mono = 0.0
        self._last_updated_ts = 0.0
        self._monitor_nodes: dict[str, dict[str, Any]] = {}
        self._satellite_nodes: dict[str, dict[str, Any]] = {}

    def _classify_node(
        self,
        *,
        online: bool,
        cpu_pct: float | None,
        gpu_util_pct: float | None,
        idle_sec: float | None,
    ) -> tuple[str, bool]:
        if not online:
            return "offline", False
        busy_gpu = gpu_util_pct is not None and gpu_util_pct >= self.config.remote_busy_gpu_pct
        busy_cpu = cpu_pct is not None and cpu_pct >= self.config.remote_busy_cpu_pct
        if busy_gpu or busy_cpu:
            return "heavy_game_or_compute", bool(self.config.defer_ssh_when_remote_busy)
        if idle_sec is not None and idle_sec >= 120.0:
            return "idle", False
        if (cpu_pct is not None and cpu_pct < 10.0) and (gpu_util_pct is None or gpu_util_pct < 10.0):
            return "idle", False
        return "active", False

    def poll_once(self, *, force: bool = False) -> dict[str, Any]:
        """`GET <pc_monitor_url>/api/state` を読み取り専用ポーリングしてノード状態を更新する。"""
        now_mono = time.monotonic()
        with self._lock:
            if not self.config.enabled or not self.config.pc_monitor_url:
                self._hub_online = False
                return self.get_status(refresh=False)
            if not force and self._last_poll_mono > 0.0 and (now_mono - self._last_poll_mono) < self.config.poll_interval_sec:
                return self.get_status(refresh=False)
            url = f"{self.config.pc_monitor_url}/api/state"

        raw_data: dict[str, Any] | None = None
        try:
            req = urllib.request.Request(url, headers={"Accept": "application/json"}, method="GET")
            with _NO_PROXY_OPENER.open(req, timeout=self._timeout_sec) as resp:
                if int(resp.status) == 200:
                    parsed = json.loads(resp.read(2 * 1024 * 1024).decode("utf-8", errors="replace"))
                    if isinstance(parsed, dict):
                        raw_data = parsed
        except Exception:
            raw_data = None

        now_ts = time.time()
        with self._lock:
            self._last_poll_mono = time.monotonic()
            if raw_data is None:
                self._hub_online = False
                return self._build_status_locked()

            self._hub_online = True
            self._last_updated_ts = now_ts
            pcs = raw_data.get("pcs") if isinstance(raw_data.get("pcs"), dict) else {}
            global_alerts = raw_data.get("alerts") if isinstance(raw_data.get("alerts"), list) else []

            raw_hosts: set[str] = set()
            for _k, v in pcs.items():
                if isinstance(v, dict):
                    for hk in (v.get("host"), (v.get("hw") or {}).get("host") if isinstance(v.get("hw"), dict) else None):
                        if isinstance(hk, str) and hk.strip():
                            raw_hosts.add(hk.strip())

            new_nodes: dict[str, dict[str, Any]] = {}
            for raw_id, entry in pcs.items():
                node_id = re.sub(r"[^a-z0-9_-]+", "_", str(raw_id or "").strip().lower()).strip("_")[:32]
                if not node_id or not isinstance(entry, dict):
                    continue
                online = bool(entry.get("online", True))
                hw = entry.get("hw") if isinstance(entry.get("hw"), dict) else {}
                cpu_pct = _num(hw.get("cpu_pct", hw.get("cpu", entry.get("cpu_pct", entry.get("cpu")))))
                gpu_util, vram_used, vram_total, gpu_temp = _extract_gpu_metrics(hw, entry)
                disk_free = _num(
                    hw.get(
                        "disk_c_free_gb",
                        hw.get(
                            "disk_root_free_gb",
                            hw.get("disk_free_gb", entry.get("disk_c_free_gb", entry.get("disk_free_gb"))),
                        ),
                    )
                )

                node_alerts: list[str] = []
                for a in global_alerts:
                    msg = a.get("msg") if isinstance(a, dict) else str(a)
                    if msg and node_id in str(msg).lower():
                        node_alerts.append(_scrub_hostname(str(msg), raw_hosts)[:160])
                raw_local_alerts = entry.get("alerts") if isinstance(entry.get("alerts"), list) else []
                for a in raw_local_alerts:
                    msg = a.get("msg") if isinstance(a, dict) else str(a)
                    if msg:
                        node_alerts.append(_scrub_hostname(str(msg), raw_hosts)[:160])

                act_state, defer = self._classify_node(
                    online=online,
                    cpu_pct=cpu_pct,
                    gpu_util_pct=gpu_util,
                    idle_sec=None,
                )
                new_nodes[node_id] = {
                    "node_id": node_id,
                    "online": online,
                    "source": "pc_monitor",
                    "cpu_pct": cpu_pct,
                    "gpu_util_pct": gpu_util,
                    "vram_used_mb": vram_used,
                    "vram_total_mb": vram_total,
                    "gpu_temp_c": gpu_temp,
                    "disk_c_free_gb": disk_free,
                    "activity_state": act_state,
                    "busy_defer_ssh": defer,
                    "foreground_app": "",
                    "foreground_summary": "",
                    "idle_sec": None,
                    "alerts": node_alerts[:8],
                    "updated_at": now_ts,
                }
            self._monitor_nodes = new_nodes
            return self._build_status_locked()

    def ingest_satellite_heartbeat(self, payload: dict[str, Any]) -> dict[str, Any]:
        """認証済み `reverie-satellite` からのハートビートを二重スクラブして統合する。"""
        if not isinstance(payload, dict):
            raise ValueError("Satellite heartbeat payload must be a JSON object")
        raw_node = str(payload.get("node_id") or "").strip().lower()
        if not _NODE_ID_RE.match(raw_node):
            raise ValueError("Invalid satellite 'node_id'; expected ^[a-z0-9][a-z0-9_-]{0,31}$")

        fg_app = str(payload.get("foreground_app") or "").strip()[:120]
        fg_summary = str(payload.get("foreground_summary") or payload.get("window_title") or "").strip()[:240]
        # サーバー側二重プライバシー防御: パスワード管理・認証・シークレット窓を強制遮断
        decision = self._privacy.check_window(fg_app, fg_summary, precheck_mode="cached_fast")
        if decision.blocked:
            fg_app = ""
            fg_summary = "[privacy_shielded]"
        else:
            fg_app = scrub_sensitive_text(fg_app)
            fg_summary = scrub_sensitive_text(fg_summary)

        idle_sec = _num(payload.get("idle_sec"))
        if idle_sec is not None and idle_sec < 0.0:
            idle_sec = 0.0
        cpu_pct = _num(payload.get("cpu_pct"))
        gpu_util_pct = _num(payload.get("gpu_util_pct"))
        disk_free = _num(payload.get("disk_c_free_gb", payload.get("disk_free_gb")))
        now_ts = time.time()

        with self._lock:
            self._satellite_nodes[raw_node] = {
                "node_id": raw_node,
                "online": True,
                "source": "satellite",
                "cpu_pct": cpu_pct,
                "gpu_util_pct": gpu_util_pct,
                "disk_c_free_gb": disk_free,
                "foreground_app": fg_app,
                "foreground_summary": fg_summary,
                "idle_sec": idle_sec,
                "privacy_shielded": bool(decision.blocked),
                "updated_at": now_ts,
            }
            self._last_updated_ts = now_ts
            merged = self._merged_nodes_locked().get(raw_node)
        return {
            "status": "ok",
            "node_id": raw_node,
            "privacy_shielded": bool(decision.blocked),
            "node": merged,
        }

    def _merged_nodes_locked(self) -> dict[str, dict[str, Any]]:
        now_ts = time.time()
        expired = [k for k, v in self._satellite_nodes.items() if (now_ts - float(v.get("updated_at", 0.0))) > _SATELLITE_TTL_SEC]
        for k in expired:
            del self._satellite_nodes[k]

        all_ids = sorted(set(self._monitor_nodes.keys()) | set(self._satellite_nodes.keys()))
        merged: dict[str, dict[str, Any]] = {}
        for nid in all_ids:
            m = self._monitor_nodes.get(nid)
            s = self._satellite_nodes.get(nid)
            if m and s:
                online = bool(m.get("online", False) or s.get("online", False))
                cpu_pct = m.get("cpu_pct") if m.get("cpu_pct") is not None else s.get("cpu_pct")
                gpu_pct = m.get("gpu_util_pct") if m.get("gpu_util_pct") is not None else s.get("gpu_util_pct")
                disk_free = m.get("disk_c_free_gb") if m.get("disk_c_free_gb") is not None else s.get("disk_c_free_gb")
                idle_sec = s.get("idle_sec")
                act_state, defer = self._classify_node(
                    online=online,
                    cpu_pct=cpu_pct,
                    gpu_util_pct=gpu_pct,
                    idle_sec=idle_sec,
                )
                merged[nid] = {
                    **m,
                    "online": online,
                    "source": "merged",
                    "cpu_pct": cpu_pct,
                    "gpu_util_pct": gpu_pct,
                    "disk_c_free_gb": disk_free,
                    "foreground_app": str(s.get("foreground_app") or ""),
                    "foreground_summary": str(s.get("foreground_summary") or ""),
                    "idle_sec": idle_sec,
                    "activity_state": act_state,
                    "busy_defer_ssh": defer,
                    "updated_at": max(float(m.get("updated_at", 0.0)), float(s.get("updated_at", 0.0))),
                }
            elif m:
                act_state, defer = self._classify_node(
                    online=bool(m.get("online", False)),
                    cpu_pct=m.get("cpu_pct"),
                    gpu_util_pct=m.get("gpu_util_pct"),
                    idle_sec=None,
                )
                merged[nid] = {**m, "activity_state": act_state, "busy_defer_ssh": defer}
            elif s:
                act_state, defer = self._classify_node(
                    online=True,
                    cpu_pct=s.get("cpu_pct"),
                    gpu_util_pct=s.get("gpu_util_pct"),
                    idle_sec=s.get("idle_sec"),
                )
                merged[nid] = {
                    "node_id": nid,
                    "online": True,
                    "source": "satellite",
                    "cpu_pct": s.get("cpu_pct"),
                    "gpu_util_pct": s.get("gpu_util_pct"),
                    "vram_used_mb": None,
                    "vram_total_mb": None,
                    "gpu_temp_c": None,
                    "disk_c_free_gb": s.get("disk_c_free_gb"),
                    "activity_state": act_state,
                    "busy_defer_ssh": defer,
                    "foreground_app": str(s.get("foreground_app") or ""),
                    "foreground_summary": str(s.get("foreground_summary") or ""),
                    "idle_sec": s.get("idle_sec"),
                    "alerts": [],
                    "updated_at": float(s.get("updated_at", now_ts)),
                }
        return merged

    def _build_status_locked(self) -> dict[str, Any]:
        nodes = self._merged_nodes_locked()
        online_nodes = [nid for nid, n in nodes.items() if n.get("online")]
        return {
            "status": "ok",
            "enabled": self.config.enabled,
            "hub_online": self._hub_online,
            "pc_monitor_url": self.config.pc_monitor_url,
            "defer_ssh_when_remote_busy": self.config.defer_ssh_when_remote_busy,
            "nodes": nodes,
            "online_nodes": online_nodes,
            "updated_at": self._last_updated_ts,
            "config": self.config.snapshot(include_secret=False),
        }

    def get_status(self, *, refresh: bool = False) -> dict[str, Any]:
        if refresh:
            return self.poll_once(force=True)
        with self._lock:
            return self._build_status_locked()

    def should_defer_ssh(self, node_id: str) -> bool:
        """指定ノードがゲーム・高 GPU/CPU 負荷中で SSH 走査を待機すべきなら True を返す。"""
        if not self.config.defer_ssh_when_remote_busy:
            return False
        key = str(node_id or "").strip().lower()
        if not key:
            return False
        with self._lock:
            node = self._merged_nodes_locked().get(key)
        if not node or not node.get("online"):
            return False
        return bool(node.get("busy_defer_ssh", False))

    def online_node_ids(self) -> list[str]:
        with self._lock:
            return [nid for nid, n in self._merged_nodes_locked().items() if n.get("online")]

    def mesh_summary(self) -> str:
        """チャット応答・システムプロンプト向けの 1 行サマリを返す（PII ゼロ）。"""
        with self._lock:
            nodes = self._merged_nodes_locked()
        if not nodes:
            return ""
        parts: list[str] = []
        for nid, n in nodes.items():
            if not n.get("online"):
                parts.append(f"{nid}: offline")
                continue
            metrics: list[str] = []
            if n.get("gpu_util_pct") is not None:
                metrics.append(f"GPU {n['gpu_util_pct']:.0f}%")
            if n.get("cpu_pct") is not None:
                metrics.append(f"CPU {n['cpu_pct']:.0f}%")
            if n.get("disk_c_free_gb") is not None:
                metrics.append(f"Disk {n['disk_c_free_gb']:.0f}GB")
            if n.get("foreground_app"):
                metrics.append(f"app={n['foreground_app']}")
            m_str = f" ({', '.join(metrics)})" if metrics else ""
            parts.append(f"{nid}: {n.get('activity_state', 'active')}{m_str}")
        return " | ".join(parts)


__all__ = [
    "MULTI_PC_MESH_FILENAME",
    "MultiPcMeshConfig",
    "MultiPcMeshConfigError",
    "PcMonitorHubBridge",
    "is_allowed_satellite_peer",
]
