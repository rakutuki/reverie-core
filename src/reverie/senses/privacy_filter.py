"""可変プライバシー境界・口頭一時委任アンロック・超高速事前検査・秘密情報スクラブ。"""

from __future__ import annotations

import math
import re
import threading
import time
from dataclasses import dataclass
from typing import Any

from reverie.config import PolicyConfig
from reverie.senses.win32_probe import Win32Probe

_MAX_UNLOCK_TTL_SEC = 1800.0

_PASSWORD_MANAGER_EXES = frozenset(
    {
        "1password.exe",
        "bitwarden.exe",
        "keepass.exe",
        "keepassxc.exe",
        "dashlane.exe",
        "lastpass.exe",
        "nordpass.exe",
        "enpass.exe",
    }
)
_PASSWORD_MANAGER_TITLES = (
    "1password",
    "bitwarden",
    "keepass",
    "password manager",
    "パスワードマネージャー",
    "パスワード管理",
)
_PRIVATE_BROWSING_TITLES = (
    "inprivate",
    "incognito",
    "private browsing",
    "シークレット",
    "プライベート ブラウズ",
)
_AUTH_PAYMENT_TITLES = (
    "sign in",
    "log in",
    "login",
    "2fa",
    "two-factor",
    "otp",
    "authenticator",
    "checkout",
    "payment",
    "credit card",
    "billing",
    "internet banking",
    "online banking",
    "決済",
    "ログイン",
    "二段階認証",
    "パスワード入力",
    "オンラインバンキング",
    "ネットバンキング",
    "口座振込",
)
_SECRET_FILE_TITLES = (
    ".env",
    "id_rsa",
    "id_ed25519",
    ".pem",
    ".pfx",
    "credentials.json",
    "secrets.yaml",
    "secrets.json",
    ".netrc",
)

_PEM_RE = re.compile(
    r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY(?: BLOCK)?-----.*?-----END [A-Z0-9 ]*PRIVATE KEY(?: BLOCK)?-----",
    re.DOTALL | re.IGNORECASE,
)
_PEM_TRUNCATED_RE = re.compile(
    r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY(?: BLOCK)?-----[\s\S]*",
    re.IGNORECASE,
)
_BEARER_RE = re.compile(r"\b(?:Bearer|Basic)\s+[A-Za-z0-9\-._~+/]+=*", re.IGNORECASE)
_KEY_VALUE_SECRET_RE = re.compile(
    r"(?<![A-Za-z0-9])([A-Za-z0-9_]*?(?:api_?key|password|passwd|secret(?:_?key)?|private_?key|access_?key|token))(['\"]?)\s*([=:])\s*(?:(['\"])([^'\"\r\n]{1,256})\4|([^\s'\",;\]}]+))",
    re.IGNORECASE,
)
_PREFIXED_TOKEN_RE = re.compile(
    r"\b(?:sk-[A-Za-z0-9_\-]{12,}|sk_(?:live|test)_[A-Za-z0-9_\-]{12,}|ghp_[A-Za-z0-9]{16,}|github_pat_[A-Za-z0-9_]{20,}|glpat-[A-Za-z0-9_\-]{16,}|hf_[A-Za-z0-9]{16,}|npm_[A-Za-z0-9]{16,}|ya29\.[A-Za-z0-9_\-]{20,}|AIza[A-Za-z0-9_\-]{20,}|xox[bp]-[A-Za-z0-9\-]{16,}|AKIA[0-9A-Z]{16}|eyJ[A-Za-z0-9_\-]{10,}\.[A-Za-z0-9_\-]{10,}\.[A-Za-z0-9_\-]{10,})\b"
)
_URL_CRED_RE = re.compile(r"(https?://|postgres(?:ql)?://|mysql://|redis://|amqp://)([^:\s/@]+):([^@\s/]+)@", re.IGNORECASE)
_PRIVATE_IPV4_RE = re.compile(
    r"\b(?:192\.168\.\d{1,3}\.\d{1,3}|10\.\d{1,3}\.\d{1,3}\.\d{1,3}|172\.(?:1[6-9]|2\d|3[0-1])\.\d{1,3}\.\d{1,3})\b"
)
_WIN_USER_HOME_RE = re.compile(r"[A-Za-z]:[\\/]+Users[\\/]+[^\\/\s\"'<>|]+", re.IGNORECASE)


def scrub_sensitive_text(text: str) -> str:
    """秘密鍵・API トークン・認証情報・プライベート LAN IP・Windows ユーザーパスをマスクする。"""
    if not text:
        return text
    out = _PEM_RE.sub("<REDACTED_SECRET>", text)
    out = _PEM_TRUNCATED_RE.sub("<REDACTED_SECRET>", out)
    out = _BEARER_RE.sub("Bearer <REDACTED_SECRET>", out)
    out = _URL_CRED_RE.sub(r"\1<REDACTED_SECRET>@", out)
    out = _KEY_VALUE_SECRET_RE.sub(
        lambda m: (
            f"{m.group(1)}{m.group(2)}{m.group(3)}{m.group(4)}<REDACTED_SECRET>{m.group(4)}"
            if m.group(4)
            else f"{m.group(1)}{m.group(2)}{m.group(3)}<REDACTED_SECRET>"
        ),
        out,
    )
    out = _PREFIXED_TOKEN_RE.sub("<REDACTED_SECRET>", out)
    out = _PRIVATE_IPV4_RE.sub("<LAN_UPSTREAM_HOST>", out)
    out = _WIN_USER_HOME_RE.sub("<USER_HOME>", out)
    return out


@dataclass
class PrivacyDecision:
    """事前検査の判定結果。"""

    blocked: bool
    reason: str
    matched_category: str | None
    unlocked_by_delegation: bool
    unlock_remaining_sec: float
    precheck_mode: str
    elapsed_ms: float


class PrivacyFilter:
    """可変ルールと TTL 付き口頭委任アンロックを備えたプライバシー保護フィルタ。"""

    def __init__(self, policy: PolicyConfig) -> None:
        self._policy = policy
        self._lock = threading.RLock()
        self._unlocks: dict[str, tuple[float, str]] = {}
        self._blocked_count = 0

    @property
    def blocked_count(self) -> int:
        with self._lock:
            return self._blocked_count

    def _purge_expired_unlocked(self, now: float) -> None:
        expired = [scope for scope, (exp, _) in self._unlocks.items() if exp <= now]
        for scope in expired:
            del self._unlocks[scope]

    def grant_temporary_unlock(
        self, scope: str, ttl_sec: float = 120.0, reason: str = ""
    ) -> dict[str, Any]:
        """指定スコープに対して TTL 付きの一時アンロックを付与する。"""
        if not scope or not isinstance(scope, str):
            raise ValueError("scope must be a non-empty string")
        if (
            isinstance(ttl_sec, bool)
            or not isinstance(ttl_sec, (int, float))
            or not math.isfinite(float(ttl_sec))
            or float(ttl_sec) <= 0
        ):
            raise ValueError(f"ttl_sec must be finite and > 0, got {ttl_sec!r}")

        scope = scope.strip().lower()
        capped_ttl = min(float(ttl_sec), _MAX_UNLOCK_TTL_SEC)
        now = time.monotonic()
        expires_at = now + capped_ttl
        clean_reason = scrub_sensitive_text(reason or "")
        with self._lock:
            self._purge_expired_unlocked(now)
            self._unlocks[scope] = (expires_at, clean_reason)
        return {
            "scope": scope,
            "ttl_sec": capped_ttl,
            "remaining_sec": capped_ttl,
            "reason": clean_reason,
        }

    def revoke_unlock(self, scope: str | None = None) -> dict[str, Any]:
        """指定スコープ（None の場合は全スコープ）の一時アンロックを取り消す。"""
        with self._lock:
            if scope is None:
                removed = sorted(self._unlocks.keys())
                self._unlocks.clear()
            else:
                scope_norm = scope.strip().lower()
                removed = [scope_norm] if self._unlocks.pop(scope_norm, None) is not None else []
        return {"revoked": removed, "scope": scope}

    def active_unlocks(self) -> list[dict[str, Any]]:
        """現在有効な一時アンロックの一覧を返す。"""
        now = time.monotonic()
        with self._lock:
            self._purge_expired_unlocked(now)
            return [
                {
                    "scope": scope,
                    "remaining_sec": round(max(0.0, exp - now), 3),
                    "reason": reason,
                }
                for scope, (exp, reason) in sorted(self._unlocks.items())
            ]

    def _match_category(self, exe: str, title: str) -> str | None:
        exe_l = (exe or "").lower()
        title_l = (title or "").lower()

        if exe_l in _PASSWORD_MANAGER_EXES or any(k in title_l for k in _PASSWORD_MANAGER_TITLES):
            return "password_managers"
        if any(k in title_l for k in _PRIVATE_BROWSING_TITLES):
            return "private_browsing"
        if any(k in title_l for k in _SECRET_FILE_TITLES):
            return "secret_files"
        if any(k in title_l for k in _AUTH_PAYMENT_TITLES):
            return "auth_payment"
        return None

    def _unlock_remaining_for(self, category: str, exe: str = "") -> float:
        now = time.monotonic()
        with self._lock:
            self._purge_expired_unlocked(now)
            keys = [category, "*", "all"]
            exe_l = (exe or "").strip().lower()
            if exe_l:
                keys.append(exe_l)
            candidates: list[float] = []
            for key in keys:
                entry = self._unlocks.get(key)
                if entry is not None:
                    candidates.append(max(0.0, entry[0] - now))
            return max(candidates) if candidates else 0.0

    def check_window(
        self, exe: str, title: str, precheck_mode: str | None = None
    ) -> PrivacyDecision:
        """アプリ名とウィンドウタイトルからプライバシー保護要否を判定する。"""
        mode = precheck_mode if precheck_mode is not None else self._policy.precheck_mode
        if mode == "off":
            return PrivacyDecision(
                blocked=False,
                reason="precheck_off",
                matched_category=None,
                unlocked_by_delegation=False,
                unlock_remaining_sec=0.0,
                precheck_mode=mode,
                elapsed_ms=0.0,
            )

        t0 = time.perf_counter()
        if not self._policy.default_shield:
            elapsed_ms = (time.perf_counter() - t0) * 1000.0
            return PrivacyDecision(
                blocked=False,
                reason="default_shield_disabled",
                matched_category=None,
                unlocked_by_delegation=False,
                unlock_remaining_sec=0.0,
                precheck_mode=mode,
                elapsed_ms=elapsed_ms,
            )

        matched = self._match_category(exe, title)
        if matched is None:
            elapsed_ms = (time.perf_counter() - t0) * 1000.0
            return PrivacyDecision(
                blocked=False,
                reason="allowed",
                matched_category=None,
                unlocked_by_delegation=False,
                unlock_remaining_sec=0.0,
                precheck_mode=mode,
                elapsed_ms=elapsed_ms,
            )

        categories = self._policy.privacy_categories
        if not categories.get(matched, True):
            elapsed_ms = (time.perf_counter() - t0) * 1000.0
            return PrivacyDecision(
                blocked=False,
                reason=f"category_disabled:{matched}",
                matched_category=matched,
                unlocked_by_delegation=False,
                unlock_remaining_sec=0.0,
                precheck_mode=mode,
                elapsed_ms=elapsed_ms,
            )

        remaining = self._unlock_remaining_for(matched, exe)
        if remaining > 0.0:
            elapsed_ms = (time.perf_counter() - t0) * 1000.0
            return PrivacyDecision(
                blocked=False,
                reason=f"delegated_unlock:{matched}",
                matched_category=matched,
                unlocked_by_delegation=True,
                unlock_remaining_sec=remaining,
                precheck_mode=mode,
                elapsed_ms=elapsed_ms,
            )

        with self._lock:
            self._blocked_count += 1
        elapsed_ms = (time.perf_counter() - t0) * 1000.0
        return PrivacyDecision(
            blocked=True,
            reason=f"shielded:{matched}",
            matched_category=matched,
            unlocked_by_delegation=False,
            unlock_remaining_sec=0.0,
            precheck_mode=mode,
            elapsed_ms=elapsed_ms,
        )

    def check_probe(
        self, probe: Win32Probe, precheck_mode: str | None = None
    ) -> PrivacyDecision:
        """事前検査モードに応じてキャッシュまたは軽量 Win32 取得で検査を行う。"""
        mode = precheck_mode if precheck_mode is not None else self._policy.precheck_mode
        if mode == "off":
            return PrivacyDecision(
                blocked=False,
                reason="precheck_off",
                matched_category=None,
                unlocked_by_delegation=False,
                unlock_remaining_sec=0.0,
                precheck_mode=mode,
                elapsed_ms=0.0,
            )

        t0 = time.perf_counter()
        if mode == "strict_live":
            snap = probe.query_live_window_lightweight()
        else:
            snap = probe.get_cached_window_snapshot()
        decision = self.check_window(snap.foreground_exe, snap.foreground_title, precheck_mode=mode)
        decision.elapsed_ms = (time.perf_counter() - t0) * 1000.0
        return decision

    def parse_verbal_unlock_intent(self, text: str) -> dict[str, Any] | None:
        """自然言語（日本語・英語）から一時アンロック／再ロックの意図を抽出する。"""
        if not text:
            return None
        raw = text.strip()
        lower = raw.lower()

        revoke_keywords = (
            "ロックに戻して",
            "保護を再開",
            "ロック再開",
            "アンロック解除",
            "見ないで",
            "re-lock",
            "relock",
            "revoke unlock",
            "resume shield",
            "lock it back",
        )
        if any(k in raw or k in lower for k in revoke_keywords):
            return {"action": "revoke", "scope": None}

        grant_cues = (
            "見て",
            "手伝って",
            "解除",
            "アンロック",
            "許可",
            "確認して",
            "代行",
            "unlock",
            "allow",
            "help me login",
            "help me sign in",
            "look at",
        )
        if not any(k in raw or k in lower for k in grant_cues):
            return None

        scope: str | None = None
        if any(k in lower for k in _PASSWORD_MANAGER_TITLES):
            scope = "password_managers"
        elif any(k in lower for k in _PRIVATE_BROWSING_TITLES):
            scope = "private_browsing"
        elif any(k in lower for k in (*_SECRET_FILE_TITLES, "秘密鍵", "env")):
            scope = "secret_files"
        elif any(k in lower for k in _AUTH_PAYMENT_TITLES):
            scope = "auth_payment"

        if scope is None:
            return None

        return {
            "action": "grant",
            "scope": scope,
            "ttl_sec": 120,
            "reason": raw,
        }


__all__ = [
    "PrivacyDecision",
    "PrivacyFilter",
    "scrub_sensitive_text",
]
