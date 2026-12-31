"""WP1: 根拠付き Web / URL / ローカル実コード・17k 学習シャード横断リサーチエンジン。

- 純粋 Python 標準ライブラリのみ（追加 pip 依存ゼロ）。
- SafeUrlReader: スキーム制限＋DNS 解決全 IP（ループバック / RFC1918 私的 / リンクローカル / CGNAT / マルチキャスト等）
  の接続前＆リダイレクト各ホップ（最大 3 ホップ）SSRF 完全防御、HTML 本文抽出、公開 X/Twitter 3 段 JSON 読解。
- PublicWebSearcher: PolicyConfig.web_research_enabled 連動（無効時は完全ローカル）、SearXNG / DuckDuckGo Lite /
  Wikipedia OpenSearch / GitHub Public Search フォールバック、オフライン時は local_fallback 自動退避。
- LocalWorkspaceScanner: 多拡張子コード・設定・ログの安全走査（デッドライン 1.5s・最大 120 ファイル・機密ファイル O(1) 除外）。
"""

from __future__ import annotations

import html
import ipaddress
import json
import os
import re
import socket
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from collections import deque
from dataclasses import dataclass, field
from html.parser import HTMLParser
from pathlib import Path
from typing import Any, Callable

from reverie.memory.corpus_taxonomy import _strip_os_usernames_from_text
from reverie.senses.privacy_filter import scrub_sensitive_text

__all__ = [
    "SSRFBlockedError",
    "EvidenceItem",
    "EvidenceBundle",
    "SafeUrlReader",
    "PublicWebSearcher",
    "LocalWorkspaceScanner",
    "ResearchEngine",
    "extract_urls",
    "detect_research_intent",
    "is_save_last_research_intent",
]

# ---------------------------------------------------------------------------
# 定数・安全境界
# ---------------------------------------------------------------------------
_CGNAT_NET = ipaddress.ip_network("100.64.0.0/10")
_MAX_REDIRECTS = 3
_DEFAULT_TIMEOUT_SEC = 6.0
_MAX_READ_BYTES = 512 * 1024
_USER_AGENT = "reverie-core/0.12.0 (+local-assistant; read-only)"

_ALLOWED_CONTENT_PREFIXES: tuple[str, ...] = (
    "text/",
    "application/json",
    "application/xml",
    "application/xhtml+xml",
    "application/rss+xml",
    "application/atom+xml",
)

_ALLOWED_CODE_EXTENSIONS = frozenset(
    {
        ".md",
        ".txt",
        ".py",
        ".js",
        ".ts",
        ".html",
        ".css",
        ".json",
        ".toml",
        ".yaml",
        ".yml",
        ".ini",
        ".cfg",
        ".bat",
        ".sh",
        ".cs",
        ".rs",
        ".cpp",
        ".h",
        ".log",
    }
)
_SKIP_DIRS = frozenset(
    {
        ".git",
        ".venv",
        "venv",
        "node_modules",
        "__pycache__",
        "runtime",
        "managed_mods",
        ".trash",
        "dist",
        "build",
    }
)
_SKIP_FILE_HINTS: tuple[str, ...] = ("secret", "token", "credential", "password")
_SKIP_FILE_SUFFIXES = frozenset({".pem", ".key", ".pfx", ".p12"})

_WIN_DRIVE_PATH_RE = re.compile(r"[A-Za-z]:[\\/][^\s\"'<>|]+")
_POSIX_ABS_PATH_RE = re.compile(
    r"(?:^|(?<=[\s(\['\"]))/(?:home|Users|mnt|var|opt|srv|etc|root)/[^\s\"'<>|]+"
)
_MULTI_SPACE_RE = re.compile(r"\s+")
_URL_RE = re.compile(r"https?://[^\s<>\"'\]\)」』】]+", re.IGNORECASE)
_X_POST_RE = re.compile(
    r"^https?://(?:(?:www|mobile)\.)?(?:x\.com|twitter\.com)/([A-Za-z0-9_]{1,32})/status/(\d+)",
    re.IGNORECASE,
)
_TOKEN_RE = re.compile(r"[ァ-ヴー]{2,}|[一-龥]{2,}|[A-Za-z0-9_.\-]{3,}")
_STOP_TOKENS = frozenset(
    {
        "調査",
        "調べ",
        "調べて",
        "教えて",
        "要約",
        "まとめ",
        "確認",
        "比較",
        "ネット",
        "ウェブ",
        "検索",
        "記事",
        "ポスト",
        "この",
        "url",
        "web",
        "http",
        "https",
        "search",
        "lookup",
        "summarize",
        "read",
        "about",
        "what",
        "the",
        "and",
        "for",
    }
)
_EXPLICIT_WEB_PATTERNS: tuple[re.Pattern[str], ...] = tuple(
    re.compile(p, re.IGNORECASE)
    for p in (
        r"(?:web|ウェブ|ネット|オンライン)(?:で|から|上)?.*(?:調べ|検索|探|確認|教え)",
        r"(?:最新|公式|ドキュメント).*(?:調べ|検索|確認)",
        r"(?:search\s+(?:the\s+)?web|look\s*up\s+online|web\s+search|check\s+online)",
        r"(?:この\s*url|この記事|このポスト|このページ|このリンク).*(?:読|要約|まとめ|教え|確認)",
        r"(?:summarize|read|check)\s+(?:this\s+)?(?:url|link|page|post|article)",
    )
)
_SAVE_LAST_RESEARCH_PATTERNS: tuple[re.Pattern[str], ...] = tuple(
    re.compile(p, re.IGNORECASE)
    for p in (
        r"(?:さっき|先ほど|今|直前|この)(?:の)?(?:調査|リサーチ|検索|要約)(?:結果|内容|レポート)?.*(?:ノート|メモ|ファイル).*(?:保存|残し|書き出し)",
        r"(?:調査|リサーチ)(?:結果|レポート)(?:を)?(?:ノート|メモ)に(?:保存|残して)",
        r"save\s+(?:the\s+|that\s+|last\s+)?(?:research|summary|findings?)\s+(?:to\s+)?(?:a\s+)?note",
    )
)

TransportFn = Callable[[str, dict[str, str], float], tuple[int, dict[str, str], bytes]]
ResolverFn = Callable[[str, int], list[str]]


class SSRFBlockedError(PermissionError):
    """許可されていないスキーム・内部アドレス・危険なリダイレクト先を遮断した例外。"""


def _clean_text(text: str, *, max_len: int = 1200) -> str:
    raw = str(text or "")
    if not raw:
        return ""
    out = _strip_os_usernames_from_text(scrub_sensitive_text(raw))
    out = _WIN_DRIVE_PATH_RE.sub("<PATH>", out)
    out = _POSIX_ABS_PATH_RE.sub("<PATH>", out)
    out = _MULTI_SPACE_RE.sub(" ", out).strip()
    if max_len > 0 and len(out) > max_len:
        out = out[: max_len - 1].rstrip() + "…"
    return out


def _clean_url_ref(url: str) -> str:
    """公開参照用に URL クエリの機密トークン等を除去した短い表記を返す。"""
    raw = str(url or "").strip()
    if not raw:
        return ""
    try:
        parts = urllib.parse.urlsplit(raw)
        if parts.scheme.lower() in ("http", "https") and parts.hostname:
            host = parts.hostname
            path = parts.path or ""
            ref = f"{parts.scheme.lower()}://{host}{path}"
            return _clean_text(ref, max_len=140)
    except Exception:
        pass
    return _clean_text(raw, max_len=140)


def extract_urls(text: str) -> list[str]:
    """テキストから http(s):// URL を重複除去して抽出する。"""
    if not isinstance(text, str) or not text:
        return []
    found: list[str] = []
    seen: set[str] = set()
    for m in _URL_RE.finditer(text):
        u = m.group(0).rstrip(".,;:!?。、）」』】")
        if u and u not in seen:
            seen.add(u)
            found.append(u)
    return found


def detect_research_intent(text: str) -> dict[str, Any]:
    """発話が URL 読解または明示的 Web/横断リサーチ要求かを軽量判定する。"""
    raw = str(text or "").strip()
    urls = extract_urls(raw)
    explicit_web = any(p.search(raw) for p in _EXPLICIT_WEB_PATTERNS) if raw else False
    if urls:
        return {
            "needs_research": True,
            "kind": "url",
            "urls": urls[:4],
            "explicit_web": explicit_web,
        }
    if explicit_web:
        return {
            "needs_research": True,
            "kind": "web",
            "urls": [],
            "explicit_web": True,
        }
    return {
        "needs_research": False,
        "kind": "none",
        "urls": [],
        "explicit_web": False,
    }


def is_save_last_research_intent(text: str) -> bool:
    """「さっきの調査結果をノートに保存して」等の引き継ぎ要求を判定する。"""
    raw = str(text or "").strip()
    if not raw:
        return False
    return any(p.search(raw) for p in _SAVE_LAST_RESEARCH_PATTERNS)


# ---------------------------------------------------------------------------
# HTML 抽出パーサ（標準ライブラリ html.parser）
# ---------------------------------------------------------------------------
class _ReadableHTMLParser(HTMLParser):
    """script/style/nav/footer/svg/noscript を除いて見出し・段落・メタ情報を抽出する。"""

    _SKIP_TAGS = frozenset({"script", "style", "nav", "footer", "svg", "noscript", "iframe", "template"})
    _BLOCK_TAGS = frozenset({"h1", "h2", "h3", "h4", "p", "li", "article", "section", "blockquote", "pre", "dd", "dt", "tr"})

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self._skip_depth = 0
        self._in_title = False
        self.title_parts: list[str] = []
        self.meta_desc: str = ""
        self._cur_parts: list[str] = []
        self.blocks: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        t = tag.lower()
        if t in self._SKIP_TAGS:
            self._skip_depth += 1
            return
        if self._skip_depth > 0:
            return
        if t == "title":
            self._in_title = True
        elif t == "meta":
            attr_map = {str(k).lower(): str(v or "") for k, v in attrs}
            name = attr_map.get("name", "").lower() or attr_map.get("property", "").lower()
            if name in ("description", "og:description") and not self.meta_desc:
                self.meta_desc = attr_map.get("content", "").strip()
        elif t in self._BLOCK_TAGS:
            self._flush_block()

    def handle_endtag(self, tag: str) -> None:
        t = tag.lower()
        if t in self._SKIP_TAGS:
            self._skip_depth = max(0, self._skip_depth - 1)
            return
        if self._skip_depth > 0:
            return
        if t == "title":
            self._in_title = False
        elif t in self._BLOCK_TAGS:
            self._flush_block()

    def handle_data(self, data: str) -> None:
        if self._skip_depth > 0:
            return
        if self._in_title:
            self.title_parts.append(data)
        else:
            self._cur_parts.append(data)

    def _flush_block(self) -> None:
        if not self._cur_parts:
            return
        joined = _MULTI_SPACE_RE.sub(" ", "".join(self._cur_parts)).strip()
        self._cur_parts.clear()
        if len(joined) >= 6:
            self.blocks.append(joined)

    def finalize(self) -> tuple[str, str]:
        self._flush_block()
        title = _MULTI_SPACE_RE.sub(" ", "".join(self.title_parts)).strip()
        pieces: list[str] = []
        if self.meta_desc:
            pieces.append(self.meta_desc)
        seen: set[str] = set()
        for blk in self.blocks:
            low = blk.lower()
            if low in seen:
                continue
            seen.add(low)
            pieces.append(blk)
            if sum(len(p) for p in pieces) >= 3600:
                break
        return title, "\n".join(pieces)


class _DDGLiteParser(HTMLParser):
    """DuckDuckGo HTML Lite 結果からタイトル・リンク・スニペットを抽出する。"""

    def __init__(self, max_results: int = 4) -> None:
        super().__init__(convert_charrefs=True)
        self.max_results = max(1, int(max_results))
        self.results: list[dict[str, str]] = []
        self._in_link = False
        self._in_snippet = False
        self._cur_url = ""
        self._cur_title: list[str] = []
        self._cur_snippet: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if len(self.results) >= self.max_results and not self._in_snippet:
            return
        t = tag.lower()
        amap = {str(k).lower(): str(v or "") for k, v in attrs}
        cls = amap.get("class", "")
        if t == "a" and "result__a" in cls:
            href = amap.get("href", "").strip()
            self._cur_url = _unwrap_ddg_url(href)
            self._cur_title = []
            self._in_link = True
        elif t in ("a", "div", "span") and "result__snippet" in cls:
            self._cur_snippet = []
            self._in_snippet = True

    def handle_endtag(self, tag: str) -> None:
        t = tag.lower()
        if t == "a" and self._in_link:
            self._in_link = False
            title = _MULTI_SPACE_RE.sub(" ", "".join(self._cur_title)).strip()
            if title and self._cur_url and len(self.results) < self.max_results:
                self.results.append({"title": title, "url": self._cur_url, "snippet": ""})
        elif self._in_snippet and t in ("a", "div", "span"):
            self._in_snippet = False
            snip = _MULTI_SPACE_RE.sub(" ", "".join(self._cur_snippet)).strip()
            if self.results and snip and not self.results[-1]["snippet"]:
                self.results[-1]["snippet"] = snip

    def handle_data(self, data: str) -> None:
        if self._in_link:
            self._cur_title.append(data)
        elif self._in_snippet:
            self._cur_snippet.append(data)


def _unwrap_ddg_url(href: str) -> str:
    if not href:
        return ""
    if href.startswith("//"):
        href = "https:" + href
    parsed = urllib.parse.urlsplit(href)
    if "duckduckgo.com" in (parsed.hostname or "").lower() and parsed.path.startswith("/l/"):
        qs = urllib.parse.parse_qs(parsed.query)
        uddg = qs.get("uddg")
        if uddg and uddg[0]:
            return urllib.parse.unquote(uddg[0])
    return href


# ---------------------------------------------------------------------------
# SSRF 防御付き SafeUrlReader
# ---------------------------------------------------------------------------
def _is_ip_blocked(ip_str: str) -> tuple[bool, str]:
    """IP アドレスが内部・予約・CGNAT 帯域に該当するか判定する。"""
    try:
        ip = ipaddress.ip_address(ip_str.split("%", 1)[0])
    except ValueError:
        return True, "invalid_ip"

    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        ip = ip.ipv4_mapped

    if ip.is_loopback:
        return True, "loopback"
    if ip.is_private:
        return True, "private"
    if ip.is_link_local:
        return True, "link_local"
    if ip.is_multicast:
        return True, "multicast"
    if ip.is_reserved:
        return True, "reserved"
    if ip.is_unspecified:
        return True, "unspecified"
    if isinstance(ip, ipaddress.IPv4Address) and ip in _CGNAT_NET:
        return True, "cgnat"
    return False, "public"


class SafeUrlReader:
    """SSRF 完全防御・リダイレクト各ホップ検証付きの読み取り専用 URL リーダ。"""

    def __init__(
        self,
        *,
        timeout_sec: float = _DEFAULT_TIMEOUT_SEC,
        max_bytes: int = _MAX_READ_BYTES,
        max_redirects: int = _MAX_REDIRECTS,
        transport_fn: TransportFn | None = None,
        resolver_fn: ResolverFn | None = None,
        allow_network: bool = True,
    ) -> None:
        self.timeout_sec = max(0.5, min(20.0, float(timeout_sec)))
        self.max_bytes = max(4096, min(2 * 1024 * 1024, int(max_bytes)))
        self.max_redirects = max(0, min(5, int(max_redirects)))
        self.transport_fn = transport_fn
        self.resolver_fn = resolver_fn
        self.allow_network = bool(allow_network)

    def validate_url(self, url: str, *, allow_private_explicit: bool = False) -> str:
        """URL のスキーム・ホスト・解決済み全 IP を検証し、危険なら SSRFBlockedError を送出する。"""
        if not isinstance(url, str) or not url.strip():
            raise SSRFBlockedError("Empty URL")
        clean = url.strip()
        parts = urllib.parse.urlsplit(clean)
        scheme = parts.scheme.lower()
        if scheme not in ("http", "https"):
            raise SSRFBlockedError(f"Disallowed URL scheme: {scheme!r}")
        host = (parts.hostname or "").strip().lower()
        if not host:
            raise SSRFBlockedError("URL missing host")
        if parts.username or parts.password:
            raise SSRFBlockedError("Embedded URL credentials are not allowed")

        port = parts.port or (443 if scheme == "https" else 80)

        if not allow_private_explicit:
            if host in ("localhost", "localhost.localdomain") or host.endswith(".localhost") or host.endswith(".local"):
                raise SSRFBlockedError(f"Blocked local hostname: {host!r}")

            # 直接 IP リテラルの場合は DNS 前に即ブロック
            is_ip_literal = False
            try:
                ipaddress.ip_address(host.split("%", 1)[0])
                is_ip_literal = True
            except ValueError:
                is_ip_literal = False

            if is_ip_literal:
                blocked, reason = _is_ip_blocked(host)
                if blocked:
                    raise SSRFBlockedError(f"Blocked IP literal ({reason}): {host}")
                return clean

            # DNS 解決して全返却 IP を検証
            ips = self._resolve_host(host, port)
            if not ips:
                raise SSRFBlockedError(f"Could not resolve host: {host!r}")
            for ip_s in ips:
                blocked, reason = _is_ip_blocked(ip_s)
                if blocked:
                    raise SSRFBlockedError(f"Blocked resolved IP ({reason}) for host {host!r}")
        return clean

    def _resolve_host(self, host: str, port: int) -> list[str]:
        if self.resolver_fn is not None:
            return [str(x) for x in (self.resolver_fn(host, port) or []) if str(x).strip()]
        # テスト等で transport_fn 注入かつ allow_network=False 時は、ローカル DNS 未到達のモックホストを安全検証
        if self.transport_fn is not None and not self.allow_network:
            return ["93.184.216.34"]
        try:
            infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
        except OSError as exc:
            raise SSRFBlockedError(f"DNS resolution failed for {host!r}: {exc}") from exc
        ips: list[str] = []
        seen: set[str] = set()
        for info in infos:
            sockaddr = info[4]
            if sockaddr and sockaddr[0] not in seen:
                seen.add(sockaddr[0])
                ips.append(str(sockaddr[0]))
        return ips

    def fetch_raw(
        self,
        url: str,
        *,
        accept: str = "text/html,application/json,text/plain;q=0.9",
        allow_private_explicit: bool = False,
    ) -> tuple[int, dict[str, str], bytes, str]:
        """SSRF 検証＋最大 3 ホップのリダイレクト各段検証を経て生バイト列を取得する。"""
        current_url = self.validate_url(url, allow_private_explicit=allow_private_explicit)
        headers = {
            "User-Agent": _USER_AGENT,
            "Accept": accept,
        }

        if self.transport_fn is not None:
            for hop in range(self.max_redirects + 1):
                status, resp_headers, body = self.transport_fn(current_url, dict(headers), self.timeout_sec)
                low_h = {str(k).lower(): str(v) for k, v in (resp_headers or {}).items()}
                if status in (301, 302, 303, 307, 308):
                    loc = low_h.get("location", "").strip()
                    if not loc or hop >= self.max_redirects:
                        raise SSRFBlockedError("Too many redirects or missing Location header")
                    next_url = urllib.parse.urljoin(current_url, loc)
                    current_url = self.validate_url(next_url, allow_private_explicit=allow_private_explicit)
                    continue
                return int(status), low_h, bytes(body or b"")[: self.max_bytes], current_url
            raise SSRFBlockedError("Redirect limit exceeded")

        if not self.allow_network:
            raise OSError("Network access disabled")

        reader = self

        class _SafeRedirectHandler(urllib.request.HTTPRedirectHandler):
            def __init__(self) -> None:
                super().__init__()
                self._hops = 0

            def redirect_request(self, req: Any, fp: Any, code: int, msg: str, hdrs: Any, newurl: str) -> Any:
                self._hops += 1
                if self._hops > reader.max_redirects:
                    raise SSRFBlockedError("Redirect limit exceeded")
                abs_url = urllib.parse.urljoin(req.full_url, newurl)
                safe_next = reader.validate_url(abs_url, allow_private_explicit=allow_private_explicit)
                return super().redirect_request(req, fp, code, msg, hdrs, safe_next)

        opener = urllib.request.build_opener(_SafeRedirectHandler())
        req = urllib.request.Request(current_url, headers=headers, method="GET")
        with opener.open(req, timeout=self.timeout_sec) as resp:
            final_url = str(resp.geturl() or current_url)
            self.validate_url(final_url, allow_private_explicit=allow_private_explicit)
            low_h = {str(k).lower(): str(v) for k, v in resp.headers.items()}
            data = resp.read(self.max_bytes)
            return int(getattr(resp, "status", 200)), low_h, data, final_url

    def _check_content_type(self, headers: dict[str, str]) -> str:
        ctype = str(headers.get("content-type", "text/plain") or "text/plain").split(";", 1)[0].strip().lower()
        if not ctype:
            return "text/plain"
        if any(ctype.startswith(p) for p in _ALLOWED_CONTENT_PREFIXES):
            return ctype
        raise ValueError(f"Unsupported non-text Content-Type: {ctype!r}")

    def read_x_post(self, url: str) -> dict[str, Any]:
        """公開 X/Twitter ポスト URL を API キー不要の 3 段 JSON フォールバックで読解する。"""
        m = _X_POST_RE.match(url.strip())
        if not m:
            raise ValueError("Not a recognized X/Twitter status URL")
        user, status_id = m.group(1), m.group(2)
        canonical = f"https://x.com/{user}/status/{status_id}"

        tiers = (
            ("fxtwitter", f"https://api.fxtwitter.com/{user}/status/{status_id}"),
            ("vxtwitter", f"https://api.vxtwitter.com/{user}/status/{status_id}"),
            ("oembed", f"https://publish.twitter.com/oembed?url={urllib.parse.quote(canonical, safe='')}"),
        )
        last_err = ""
        for tier_name, api_url in tiers:
            try:
                status, hdrs, raw, _final = self.fetch_raw(api_url, accept="application/json")
                if status < 200 or status >= 300:
                    last_err = f"{tier_name}:http_{status}"
                    continue
                self._check_content_type(hdrs)
                payload = json.loads(raw.decode("utf-8", errors="replace"))
                if not isinstance(payload, dict):
                    continue
                extracted = self._parse_x_tier_json(tier_name, payload, user)
                if extracted is not None:
                    return {
                        "ok": True,
                        "kind": "x_post",
                        "tier": tier_name,
                        "url": canonical,
                        "title": _clean_text(extracted["title"], max_len=140),
                        "text": _clean_text(extracted["text"], max_len=1600),
                    }
            except SSRFBlockedError:
                raise
            except Exception as exc:
                last_err = f"{tier_name}:{type(exc).__name__}"
                continue
        return {
            "ok": False,
            "kind": "x_post",
            "url": canonical,
            "error": last_err or "x_post_unavailable",
            "title": f"@{user} post",
            "text": "",
        }

    @staticmethod
    def _parse_x_tier_json(tier: str, data: dict[str, Any], fallback_user: str) -> dict[str, str] | None:
        if tier == "fxtwitter":
            tweet = data.get("tweet") if isinstance(data.get("tweet"), dict) else data
            text = str(tweet.get("text") or "").strip()
            if not text:
                return None
            author_obj = tweet.get("author") if isinstance(tweet.get("author"), dict) else {}
            author_name = str(author_obj.get("name") or fallback_user).strip()
            screen = str(author_obj.get("screen_name") or fallback_user).strip()
            quote = tweet.get("quote") if isinstance(tweet.get("quote"), dict) else None
            parts = [f"@{screen} ({author_name}): {text}"]
            if quote and quote.get("text"):
                q_author = (quote.get("author") or {}).get("screen_name") if isinstance(quote.get("author"), dict) else ""
                parts.append(f"[引用 @{q_author or 'quote'}]: {str(quote.get('text') or '').strip()}")
            return {"title": f"X Post by @{screen}", "text": "\n".join(parts)}

        if tier == "vxtwitter":
            text = str(data.get("text") or "").strip()
            if not text:
                return None
            screen = str(data.get("user_screen_name") or fallback_user).strip()
            author_name = str(data.get("user_name") or screen).strip()
            parts = [f"@{screen} ({author_name}): {text}"]
            qrt = data.get("qrt") if isinstance(data.get("qrt"), dict) else None
            if qrt and qrt.get("text"):
                q_screen = str(qrt.get("user_screen_name") or "quote").strip()
                parts.append(f"[引用 @{q_screen}]: {str(qrt.get('text') or '').strip()}")
            return {"title": f"X Post by @{screen}", "text": "\n".join(parts)}

        # oembed
        raw_html = str(data.get("html") or "").strip()
        if not raw_html:
            return None
        author_name = str(data.get("author_name") or fallback_user).strip()
        parser = _ReadableHTMLParser()
        parser.feed(raw_html)
        _, body_txt = parser.finalize()
        if not body_txt:
            body_txt = re.sub(r"<[^>]+>", " ", html.unescape(raw_html))
        return {
            "title": f"X Post by {author_name}",
            "text": f"{author_name}: {body_txt.strip()}",
        }

    def read_url(self, url: str) -> dict[str, Any]:
        """公開 URL を安全に取得してクリーンな本文・タイトルを返す。"""
        self.validate_url(url)
        if _X_POST_RE.match(url.strip()):
            return self.read_x_post(url)

        status, hdrs, raw, final_url = self.fetch_raw(url)
        if status < 200 or status >= 300:
            return {
                "ok": False,
                "kind": "url",
                "url": final_url,
                "error": f"http_{status}",
                "title": _clean_url_ref(final_url),
                "text": "",
            }
        ctype = self._check_content_type(hdrs)
        decoded = raw.decode("utf-8", errors="replace")
        if "html" in ctype:
            parser = _ReadableHTMLParser()
            parser.feed(decoded)
            title, body = parser.finalize()
            return {
                "ok": True,
                "kind": "url",
                "url": final_url,
                "title": _clean_text(title or _clean_url_ref(final_url), max_len=140),
                "text": _clean_text(body, max_len=1800),
            }
        if "json" in ctype:
            try:
                parsed_json = json.loads(decoded)
                pretty = json.dumps(parsed_json, ensure_ascii=False)[:1800]
            except Exception:
                pretty = decoded[:1800]
            return {
                "ok": True,
                "kind": "url",
                "url": final_url,
                "title": _clean_url_ref(final_url),
                "text": _clean_text(pretty, max_len=1800),
            }
        return {
            "ok": True,
            "kind": "url",
            "url": final_url,
            "title": _clean_url_ref(final_url),
            "text": _clean_text(decoded, max_len=1800),
        }


# ---------------------------------------------------------------------------
# PublicWebSearcher（オプトイン軽量 Web 検索）
# ---------------------------------------------------------------------------
class PublicWebSearcher:
    """API キー不要の公開軽量 Web 検索（ポリシー切替・オフライン自動退避対応）。"""

    def __init__(
        self,
        *,
        policy: Any = None,
        url_reader: SafeUrlReader | None = None,
        max_results: int = 4,
    ) -> None:
        self.policy = policy
        self.url_reader = url_reader or SafeUrlReader()
        self.max_results = max(1, min(6, int(max_results)))

    def is_enabled(self, allow_web: bool | None = None) -> bool:
        if allow_web is False:
            return False
        if self.policy is not None and not bool(getattr(self.policy, "web_research_enabled", True)):
            return False
        return True

    def _searxng_url(self) -> str:
        from_pol = str(getattr(self.policy, "searxng_url", "") or "").strip() if self.policy is not None else ""
        if from_pol:
            return from_pol
        return str(os.environ.get("REVERIE_SEARXNG_URL", "") or "").strip()

    def search(self, query: str, *, allow_web: bool | None = None, lang: str = "ja") -> tuple[list[dict[str, str]], str]:
        """(results, status) を返す。status は 'web', 'local_only', 'local_fallback'。"""
        if not self.is_enabled(allow_web=allow_web):
            return [], "local_only"
        if not self.url_reader.allow_network and self.url_reader.transport_fn is None:
            return [], "local_fallback"

        clean_q = _clean_text(query, max_len=160)
        if not clean_q:
            return [], "local_only"

        # 1) ユーザー明示設定の SearXNG（任意）
        searx = self._searxng_url()
        if searx:
            res = self._search_searxng(searx, clean_q)
            if res:
                return res[: self.max_results], "web"

        # 2) DuckDuckGo HTML Lite
        res = self._search_ddg_lite(clean_q)
        if res:
            return res[: self.max_results], "web"

        # 3) Wikipedia OpenSearch API
        res = self._search_wikipedia(clean_q, lang=lang)
        if res:
            return res[: self.max_results], "web"

        # 4) GitHub Public Search API（技術・OSS クエリ向け最終フォールバック）
        res = self._search_github(clean_q)
        if res:
            return res[: self.max_results], "web"

        return [], "local_fallback"

    def _search_searxng(self, base_url: str, query: str) -> list[dict[str, str]]:
        try:
            endpoint = base_url.rstrip("/")
            if not endpoint.endswith("/search"):
                endpoint += "/search"
            url = f"{endpoint}?q={urllib.parse.quote(query)}&format=json"
            # 明示設定されたローカル/LAN SearXNG インスタンスのみ allow_private_explicit を許可
            status, _, raw, _ = self.url_reader.fetch_raw(url, accept="application/json", allow_private_explicit=True)
            if status < 200 or status >= 300:
                return []
            payload = json.loads(raw.decode("utf-8", errors="replace"))
            items = payload.get("results") if isinstance(payload, dict) else []
            out: list[dict[str, str]] = []
            for it in list(items or [])[: self.max_results]:
                if not isinstance(it, dict):
                    continue
                t = _clean_text(str(it.get("title") or ""), max_len=120)
                u = str(it.get("url") or "").strip()
                s = _clean_text(str(it.get("content") or it.get("snippet") or ""), max_len=240)
                if t and u:
                    out.append({"title": t, "url": u, "snippet": s})
            return out
        except Exception:
            return []

    def _search_ddg_lite(self, query: str) -> list[dict[str, str]]:
        try:
            url = f"https://html.duckduckgo.com/html/?q={urllib.parse.quote(query)}"
            status, _, raw, _ = self.url_reader.fetch_raw(url, accept="text/html")
            if status < 200 or status >= 300:
                return []
            parser = _DDGLiteParser(max_results=self.max_results)
            parser.feed(raw.decode("utf-8", errors="replace"))
            out: list[dict[str, str]] = []
            for it in parser.results[: self.max_results]:
                out.append(
                    {
                        "title": _clean_text(it["title"], max_len=120),
                        "url": it["url"],
                        "snippet": _clean_text(it["snippet"], max_len=240),
                    }
                )
            return out
        except Exception:
            return []

    def _search_wikipedia(self, query: str, *, lang: str = "ja") -> list[dict[str, str]]:
        try:
            has_jp = bool(re.search(r"[\u3040-\u30ff\u4e00-\u9fff]", query))
            wiki_lang = "ja" if (has_jp or str(lang).lower().startswith("ja")) else "en"
            url = (
                f"https://{wiki_lang}.wikipedia.org/w/api.php?"
                f"action=opensearch&search={urllib.parse.quote(query)}&limit={self.max_results}&format=json"
            )
            status, _, raw, _ = self.url_reader.fetch_raw(url, accept="application/json")
            if status < 200 or status >= 300:
                return []
            data = json.loads(raw.decode("utf-8", errors="replace"))
            if not (isinstance(data, list) and len(data) >= 4):
                return []
            titles, descs, links = data[1], data[2], data[3]
            out: list[dict[str, str]] = []
            for t, d, u in zip(titles, descs, links):
                if t and u:
                    out.append(
                        {
                            "title": _clean_text(str(t), max_len=120),
                            "url": str(u),
                            "snippet": _clean_text(str(d or ""), max_len=240),
                        }
                    )
            return out[: self.max_results]
        except Exception:
            return []

    def _search_github(self, query: str) -> list[dict[str, str]]:
        try:
            url = f"https://api.github.com/search/repositories?q={urllib.parse.quote(query)}&per_page={self.max_results}"
            status, _, raw, _ = self.url_reader.fetch_raw(url, accept="application/json")
            if status < 200 or status >= 300:
                return []
            data = json.loads(raw.decode("utf-8", errors="replace"))
            items = data.get("items") if isinstance(data, dict) else []
            out: list[dict[str, str]] = []
            for it in list(items or [])[: self.max_results]:
                if not isinstance(it, dict):
                    continue
                name = str(it.get("full_name") or it.get("name") or "").strip()
                link = str(it.get("html_url") or "").strip()
                desc = str(it.get("description") or "").strip()
                if name and link:
                    out.append(
                        {
                            "title": _clean_text(name, max_len=120),
                            "url": link,
                            "snippet": _clean_text(desc, max_len=240),
                        }
                    )
            return out
        except Exception:
            return []


# ---------------------------------------------------------------------------
# LocalWorkspaceScanner（多拡張子コード・設定・ログ走査）
# ---------------------------------------------------------------------------
class LocalWorkspaceScanner:
    """ワークスペース内の多拡張子テキストを安全・非ブロッキングで走査する。"""

    def __init__(
        self,
        *,
        deadline_sec: float = 1.5,
        max_files: int = 120,
        max_bytes_per_file: int = 32 * 1024,
        max_depth: int = 4,
        max_hits: int = 8,
    ) -> None:
        self.deadline_sec = max(0.2, float(deadline_sec))
        self.max_files = max(10, int(max_files))
        self.max_bytes_per_file = max(1024, int(max_bytes_per_file))
        self.max_depth = max(1, int(max_depth))
        self.max_hits = max(1, int(max_hits))

    @staticmethod
    def is_secret_filename(filename: str) -> bool:
        low = str(filename or "").strip().lower()
        if not low:
            return True
        if low == ".env" or low.startswith(".env."):
            return True
        if Path(low).suffix in _SKIP_FILE_SUFFIXES:
            return True
        return any(hint in low for hint in _SKIP_FILE_HINTS)

    @staticmethod
    def extract_tokens(query: str) -> list[str]:
        tokens: list[str] = []
        seen: set[str] = set()
        for m in _TOKEN_RE.findall(str(query or "")):
            tok = m.lower()
            if tok in _STOP_TOKENS or tok in seen:
                continue
            seen.add(tok)
            tokens.append(tok)
            if len(tokens) >= 10:
                break
        return tokens

    def scan(
        self,
        roots: list[Path],
        query: str,
        *,
        cancel_event: threading.Event | None = None,
    ) -> list[dict[str, str]]:
        tokens = self.extract_tokens(query)
        if not tokens or not roots:
            return []

        hits: list[dict[str, str]] = []
        deadline = time.monotonic() + self.deadline_sec
        files_seen = 0

        for raw_root in list(roots)[:4]:
            try:
                root_path = Path(raw_root)
                if not root_path.is_dir():
                    continue
                base_depth = len(root_path.parts)
                root_label = _clean_text(root_path.name or "workspace", max_len=40)
                for dirpath, dirnames, filenames in os.walk(root_path):
                    if (cancel_event is not None and cancel_event.is_set()) or time.monotonic() > deadline:
                        return hits
                    depth = len(Path(dirpath).parts) - base_depth
                    if depth >= self.max_depth:
                        dirnames[:] = []
                    else:
                        dirnames[:] = [
                            d for d in sorted(dirnames) if d not in _SKIP_DIRS and not d.startswith(".")
                        ]
                    for fname in sorted(filenames):
                        if self.is_secret_filename(fname):
                            continue
                        if Path(fname).suffix.lower() not in _ALLOWED_CODE_EXTENSIONS:
                            continue
                        files_seen += 1
                        if files_seen > self.max_files or len(hits) >= self.max_hits:
                            return hits
                        fpath = Path(dirpath) / fname
                        if fpath.is_symlink():
                            continue
                        try:
                            with fpath.open("rb") as fh:
                                raw = fh.read(self.max_bytes_per_file)
                        except OSError:
                            continue
                        if b"\x00" in raw[:512]:
                            continue
                        text = raw.decode("utf-8", errors="replace")
                        for line_no, line in enumerate(text.splitlines(), 1):
                            low = line.lower()
                            if any(tok in low for tok in tokens):
                                rel_posix = fpath.relative_to(root_path).as_posix()
                                safe_ref = _clean_text(f"{root_label}/{rel_posix}#L{line_no}", max_len=120)
                                snippet = _clean_text(line, max_len=180)
                                hits.append(
                                    {
                                        "title": safe_ref,
                                        "ref": safe_ref,
                                        "snippet": snippet,
                                    }
                                )
                                break
            except (OSError, ValueError):
                continue
        return hits


# ---------------------------------------------------------------------------
# Evidence データモデル ＆ ResearchEngine
# ---------------------------------------------------------------------------
@dataclass
class EvidenceItem:
    id: str
    kind: str  # "url" | "x_post" | "web" | "workspace" | "corpus" | "episode"
    title: str
    ref: str
    snippet: str

    def to_source_dict(self) -> dict[str, str]:
        return {
            "id": self.id,
            "kind": self.kind,
            "title": self.title,
            "ref": self.ref,
        }


@dataclass
class EvidenceBundle:
    query: str
    mode: str  # "url" | "web+local" | "local_only" | "local_fallback"
    items: list[EvidenceItem] = field(default_factory=list)
    blocked_urls: list[dict[str, str]] = field(default_factory=list)
    evidence_block: str = ""
    created_at: float = field(default_factory=time.time)

    def to_context_dict(self) -> dict[str, Any]:
        return {
            "used": bool(self.items),
            "mode": self.mode,
            "source_count": len(self.items),
            "sources": [it.to_source_dict() for it in self.items],
            "blocked_urls": list(self.blocked_urls),
        }

    def format_evidence_block(self, max_chars: int = 1400) -> str:
        if not self.items:
            return ""
        lines: list[str] = [f"[ResearchEvidence mode={self.mode}]"]
        budget = max(240, int(max_chars))
        used = len(lines[0])
        for it in self.items:
            entry = f"[{it.id}][{it.kind}] {it.title} ({it.ref}): {it.snippet}"
            if used + len(entry) + 1 > budget:
                remain = budget - used - 2
                if remain > 40:
                    lines.append(entry[: remain - 1].rstrip() + "…")
                break
            lines.append(entry)
            used += len(entry) + 1
        return "\n".join(lines)


class ResearchEngine:
    """URL / Web / ローカル実コード / 17k 学習シャード / エピソードを束ねる横断リサーチ基盤。"""

    def __init__(
        self,
        *,
        config: Any = None,
        policy: Any = None,
        db: Any = None,
        corpus_recall: Any = None,
        transport_fn: TransportFn | None = None,
        resolver_fn: ResolverFn | None = None,
        allow_network: bool = True,
        max_recent_results: int = 16,
    ) -> None:
        self.config = config
        self.policy = policy if policy is not None else getattr(config, "policy", None)
        self.db = db
        self.corpus_recall = corpus_recall
        self.url_reader = SafeUrlReader(
            transport_fn=transport_fn,
            resolver_fn=resolver_fn,
            allow_network=allow_network,
        )
        self.web_searcher = PublicWebSearcher(policy=self.policy, url_reader=self.url_reader)
        self.workspace_scanner = LocalWorkspaceScanner()
        self._lock = threading.RLock()
        self._recent_results: deque[dict[str, Any]] = deque(maxlen=max(4, min(32, int(max_recent_results))))

    def record_result(
        self,
        *,
        query: str,
        summary: str,
        mode: str = "local_only",
        sources: list[dict[str, Any]] | None = None,
        job_id: str | None = None,
    ) -> dict[str, Any]:
        """完了した調査結果を上限付きリングバッファ（最大 16 件・各 <= 8 KB）へ記録する。"""
        clean_summary = _clean_text(summary, max_len=4000)
        entry = {
            "query": _clean_text(query, max_len=240),
            "summary": clean_summary,
            "mode": str(mode or "local_only"),
            "sources": list(sources or [])[:12],
            "job_id": str(job_id or ""),
            "created_at": time.time(),
        }
        with self._lock:
            self._recent_results.append(entry)
        return dict(entry)

    def get_last_result(self) -> dict[str, Any] | None:
        with self._lock:
            if not self._recent_results:
                return None
            return dict(self._recent_results[-1])

    def list_recent_results(self, limit: int = 16) -> list[dict[str, Any]]:
        lim = max(1, min(32, int(limit)))
        with self._lock:
            return [dict(x) for x in list(self._recent_results)[-lim:]][::-1]

    def research(
        self,
        query: str,
        *,
        urls: list[str] | None = None,
        allow_web: bool | None = None,
        active_project: str | None = None,
        lang: str = "ja",
        max_block_chars: int = 1400,
        cancel_event: threading.Event | None = None,
    ) -> EvidenceBundle:
        """URL・Web・ローカルコード・17k シャード・エピソードを横断収集して EvidenceBundle を返す。"""
        raw_query = str(query or "").strip()
        target_urls: list[str] = []
        seen_u: set[str] = set()
        for u in list(urls or []) + extract_urls(raw_query):
            u_s = str(u or "").strip()
            if u_s and u_s not in seen_u:
                seen_u.add(u_s)
                target_urls.append(u_s)

        items: list[EvidenceItem] = []
        blocked_urls: list[dict[str, str]] = []
        idx = 0

        def _add(kind: str, title: str, ref: str, snippet: str) -> None:
            nonlocal idx
            if not snippet and not title:
                return
            idx += 1
            items.append(
                EvidenceItem(
                    id=f"S{idx}",
                    kind=kind,
                    title=_clean_text(title, max_len=120),
                    ref=_clean_text(ref, max_len=140),
                    snippet=_clean_text(snippet, max_len=520),
                )
            )

        # 1) 明示 URL 読解（SSRF ブロックは安全に記録）
        url_hit_count = 0
        for u in target_urls[:3]:
            if cancel_event is not None and cancel_event.is_set():
                break
            try:
                res = self.url_reader.read_url(u)
                if res.get("ok"):
                    url_hit_count += 1
                    _add(
                        str(res.get("kind") or "url"),
                        str(res.get("title") or _clean_url_ref(u)),
                        _clean_url_ref(str(res.get("url") or u)),
                        str(res.get("text") or ""),
                    )
            except SSRFBlockedError as exc:
                blocked_urls.append({"url": _clean_url_ref(u), "reason": _clean_text(str(exc), max_len=120)})
            except Exception:
                continue

        # 2) Web 検索（URL 読解が無く、Web 許可かつ要求あり／または allow_web=True のとき）
        web_status = "local_only"
        should_web = (allow_web is True) or (allow_web is None and not target_urls)
        if should_web and not (cancel_event is not None and cancel_event.is_set()):
            web_hits, web_status = self.web_searcher.search(raw_query, allow_web=allow_web, lang=lang)
            for wh in web_hits[:4]:
                _add(
                    "web",
                    wh.get("title") or _clean_url_ref(wh.get("url", "")),
                    _clean_url_ref(wh.get("url", "")),
                    wh.get("snippet") or wh.get("title", ""),
                )

        # 3) ローカル多拡張子ワークスペース走査
        roots = list(getattr(self.config, "workspace_roots", None) or [])
        if roots and not (cancel_event is not None and cancel_event.is_set()):
            ws_hits = self.workspace_scanner.scan(roots, raw_query, cancel_event=cancel_event)
            for h in ws_hits[:5]:
                _add("workspace", h["title"], h["ref"], h["snippet"])

        # 4) 17k 学習シャード（CorpusRecallRouter）
        if self.corpus_recall is not None and not (cancel_event is not None and cancel_event.is_set()):
            try:
                rec = self.corpus_recall.recall(
                    raw_query,
                    active_project=active_project,
                    limit=5,
                    lang=lang,
                )
                for h in list(rec.get("hits") or [])[:5]:
                    if not isinstance(h, dict):
                        continue
                    rel = str(h.get("rel_path") or h.get("path_key") or "corpus")
                    mod_id = str(h.get("mod_id") or "corpus")
                    excerpt = str(h.get("excerpt_summary") or h.get("snippet") or "")
                    _add("corpus", rel, mod_id, excerpt)
            except Exception:
                pass

        # 5) エピソード記憶（EpisodesDB）
        if self.db is not None and not (cancel_event is not None and cancel_event.is_set()):
            try:
                rows = self.db.search_episodes(raw_query, limit=6)
                for row in list(rows or [])[:4]:
                    if not isinstance(row, dict):
                        continue
                    app = str(row.get("app_exe") or "episode")
                    title = str(row.get("window_title") or "")
                    summary = str(row.get("summary") or "")
                    snip = " / ".join(p for p in (title, summary) if p)
                    _add("episode", app, f"episode:{row.get('id', '')}", snip)
            except Exception:
                pass

        # モード決定
        if url_hit_count > 0:
            mode = "url"
        elif web_status == "web":
            mode = "web+local"
        elif web_status == "local_fallback":
            mode = "local_fallback"
        else:
            mode = "local_only"

        bundle = EvidenceBundle(
            query=_clean_text(raw_query, max_len=240),
            mode=mode,
            items=items,
            blocked_urls=blocked_urls,
        )
        bundle.evidence_block = bundle.format_evidence_block(max_chars=max_block_chars)
        return bundle

    @staticmethod
    def synthesize_offline_answer(bundle: EvidenceBundle, *, lang: str = "ja") -> str:
        """LLM がオフライン時でも根拠ソース付きで構造化要約を返す決定論的フォールバック。"""
        is_ja = str(lang or "ja").strip().lower().startswith("ja")
        if bundle.blocked_urls and not bundle.items:
            if is_ja:
                return "安全ポリシー（SSRF 防御）により、内部アドレスまたは非対応スキームの URL は取得をブロックしたよ。"
            return "Blocked URL fetch due to SSRF safety policy (private/loopback/disallowed scheme)."

        if not bundle.items:
            if is_ja:
                return "手元の記憶・ワークスペース・検索からは直接の手がかりが見つからなかったよ。キーワードを少し変えて調べてみようか？"
            return "I couldn't find direct evidence from local memory, workspace, or web search yet. Try narrowing the keywords."

        lines: list[str] = []
        if is_ja:
            lines.append(f"根拠を {len(bundle.items)} 件集めたよ（モード: {bundle.mode}）。要点を整理するね：")
        else:
            lines.append(f"Gathered {len(bundle.items)} evidence source(s) (mode: {bundle.mode}):")
        for it in bundle.items[:5]:
            short_snip = _clean_text(it.snippet, max_len=140)
            lines.append(f"- [{it.id}] {it.title}: {short_snip}")
        return "\n".join(lines)
