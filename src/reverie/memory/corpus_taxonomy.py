"""Deterministic hybrid genre taxonomy, micro-shard naming, and 2-stage pinpoint corpus recall.

- Zero GPU / zero extra pip dependencies (Python stdlib only).
- Classifies corpus items into canonical genres + zero-PII `project_tag` in < 0.2 ms/file.
- Provides 2-stage FTS5 + CJK bigram hybrid recall (`CorpusRecallRouter`) with automatic
  PC/root/genre hint re-ranking and strict PII/home/LAN scrubbing.
"""

from __future__ import annotations

import functools
import getpass
import re
import time
from pathlib import Path
from typing import Any, Sequence

from reverie.memory.episodes_db import _build_corpus_search_tokens, _safe_corpus_fts_query
from reverie.senses.privacy_filter import scrub_sensitive_text

_PRIVATE_OR_CGNAT_IP_RE = re.compile(
    r"\b(?:"
    r"192\.168\.\d{1,3}\.\d{1,3}|"
    r"10\.\d{1,3}\.\d{1,3}\.\d{1,3}|"
    r"172\.(?:1[6-9]|2\d|3[0-1])\.\d{1,3}\.\d{1,3}|"
    r"100\.(?:6[4-9]|[7-9]\d|1[01]\d|12[0-7])\.\d{1,3}\.\d{1,3}"
    r")\b"
)
_POSIX_HOME_RE = re.compile(r"(?:/home|/Users)/[A-Za-z0-9._-]+")
_WIN_USERS_RE = re.compile(r"[A-Za-z]:[\\/]+Users[\\/]+[^\\/\s\"'<>|]+", re.IGNORECASE)


@functools.lru_cache(maxsize=1)
def _os_username_set() -> frozenset[str]:
    names: set[str] = set()
    try:
        u = getpass.getuser().strip().lower()
        if u:
            names.add(u)
    except Exception:
        pass
    try:
        hn = Path.home().resolve(strict=False).name.strip().lower()
        if hn:
            names.add(hn)
    except (OSError, RuntimeError):
        pass
    return frozenset(names)


def _scrub_taxonomy_text(text: str) -> str:
    """Scrub local/remote home paths, RFC1918/CGNAT IPs, and secrets without circular imports."""
    out = str(text) if text is not None else ""
    if not out:
        return out
    try:
        home = str(Path.home())
    except (RuntimeError, OSError):
        home = ""
    if home:
        back = home.replace("/", "\\")
        fwd = home.replace("\\", "/")
        for variant in sorted({home, back, fwd, back.replace("\\", "\\\\")}, key=len, reverse=True):
            if variant:
                out = re.sub(re.escape(variant), "<USER_HOME>", out, flags=re.IGNORECASE)
    out = _POSIX_HOME_RE.sub("<REMOTE_USER_HOME>", out)
    out = _WIN_USERS_RE.sub("<REMOTE_USER_HOME>", out)
    out = _PRIVATE_OR_CGNAT_IP_RE.sub("<LAN_HOST>", out)
    return scrub_sensitive_text(out)

CANONICAL_GENRES: tuple[str, ...] = (
    "ai_llm",
    "gamedev_3d",
    "app_web",
    "system_ops",
    "writing_docs",
    "data_schema",
    "general",
)

GENRE_LABELS: dict[str, dict[str, str]] = {
    "ja": {
        "ai_llm": "AI・LLM推論",
        "gamedev_3d": "3D・ゲーム開発",
        "app_web": "アプリ・UI開発",
        "system_ops": "システム・運用",
        "writing_docs": "文章・ドキュメント",
        "data_schema": "データ・スキーマ",
        "general": "一般・その他",
    },
    "en": {
        "ai_llm": "AI & LLM",
        "gamedev_3d": "3D & Game Dev",
        "app_web": "App & Web UI",
        "system_ops": "System & Ops",
        "writing_docs": "Writing & Docs",
        "data_schema": "Data & Schema",
        "general": "General",
    },
}

_EXT_WEIGHTS: dict[str, tuple[str, float]] = {
    ".gd": ("gamedev_3d", 4.0),
    ".shader": ("gamedev_3d", 4.5),
    ".gdshader": ("gamedev_3d", 4.5),
    ".hlsl": ("gamedev_3d", 4.5),
    ".glsl": ("gamedev_3d", 4.5),
    ".cginc": ("gamedev_3d", 4.0),
    ".tsx": ("app_web", 4.0),
    ".jsx": ("app_web", 4.0),
    ".css": ("app_web", 3.5),
    ".scss": ("app_web", 3.5),
    ".html": ("app_web", 3.0),
    ".htm": ("app_web", 3.0),
    ".bat": ("system_ops", 3.8),
    ".ps1": ("system_ops", 3.8),
    ".sh": ("system_ops", 3.5),
    ".toml": ("system_ops", 2.0),
    ".yaml": ("system_ops", 2.0),
    ".yml": ("system_ops", 2.0),
    ".ini": ("system_ops", 1.8),
    ".service": ("system_ops", 3.5),
    ".sql": ("data_schema", 4.5),
}

_DOC_EXTS: frozenset[str] = frozenset({".md", ".txt", ".rst"})

_GENRE_KEYWORDS: dict[str, tuple[tuple[str, float], ...]] = {
    "ai_llm": (
        ("openvino", 2.8),
        ("gguf", 2.8),
        ("onnx", 2.4),
        ("lora", 2.4),
        ("cvec", 2.4),
        ("engram", 2.4),
        ("aimod", 2.2),
        ("tokenizer", 2.4),
        ("embedding", 2.2),
        ("transformer", 2.4),
        ("qwen", 2.4),
        ("llm", 2.4),
        ("npu", 2.2),
        ("inference", 2.0),
        ("prompt", 1.5),
        ("benchmark", 1.4),
        ("rag", 1.8),
        ("fts5", 1.8),
        ("preempt", 1.8),
        ("quantiz", 2.2),
        ("kv_cache", 2.2),
        ("推論", 2.2),
        ("量子化", 2.2),
        ("プリエンプション", 2.2),
    ),
    "gamedev_3d": (
        ("vrm", 2.8),
        ("gltf", 2.8),
        ("humanoid", 2.6),
        ("blendshape", 2.8),
        ("shader", 2.6),
        ("hlsl", 2.8),
        ("glsl", 2.8),
        ("bone", 2.0),
        ("rig", 1.8),
        ("mesh", 2.2),
        ("collider", 2.6),
        ("raycast", 2.6),
        ("rigidbody", 2.6),
        ("sprite", 2.2),
        ("live2d", 2.8),
        ("monobehaviour", 3.0),
        ("node3d", 2.8),
        ("characterbody", 2.8),
        ("quaternion", 2.2),
        ("fps", 1.4),
        ("シェーダ", 2.8),
        ("ボーン", 2.4),
        ("リグ", 2.2),
        ("ゲーム", 1.6),
    ),
    "app_web": (
        ("tsx", 2.4),
        ("jsx", 2.4),
        ("tkinter", 2.6),
        ("ttk", 2.4),
        ("httpserver", 2.2),
        ("websocket", 2.2),
        ("endpoint", 1.8),
        ("component", 1.8),
        ("frontend", 2.2),
        ("ui_i18n", 2.6),
        ("dialog", 1.6),
        ("react", 2.2),
        ("vue", 2.0),
        ("nextjs", 2.2),
        ("tailwind", 2.2),
        ("sse", 1.5),
        ("canvas", 1.6),
        ("html", 1.5),
        ("css", 1.6),
        ("dom", 1.4),
    ),
    "system_ops": (
        ("dockerfile", 3.0),
        ("systemd", 3.0),
        ("openssh", 2.8),
        ("sshd", 2.8),
        ("tailscale", 2.6),
        ("powershell", 2.6),
        ("icacls", 2.6),
        ("psutil", 2.2),
        ("telemetry", 1.8),
        ("watchdog", 2.0),
        ("deploy", 1.8),
        ("setup", 1.4),
        ("ssh", 1.8),
        ("firewall", 2.2),
        ("cron", 2.0),
        ("nginx", 2.2),
        ("ansible", 2.4),
        ("容量保護", 2.0),
    ),
    "data_schema": (
        ("sqlite", 2.6),
        ("create table", 3.2),
        ("alter table", 2.8),
        ("primary key", 2.4),
        ("foreign key", 2.4),
        ("json schema", 2.8),
        ("parquet", 2.6),
        ("migration", 2.0),
        ("schema", 2.2),
        ("select ", 1.4),
        ("insert into", 2.0),
        ("index on", 2.2),
    ),
}

_PATH_HINTS: dict[str, tuple[str, ...]] = {
    "ai_llm": ("llm", "npu", "engram", "aimod", "model", "models", "inference", "rag", "lora", "bench"),
    "gamedev_3d": ("shader", "shaders", "vrm", "avatar", "game", "gamedev", "3d", "unity", "godot", "blender", "rig"),
    "app_web": ("ui", "gui", "web", "frontend", "components", "pages", "views", "hud", "server"),
    "system_ops": ("ops", "infra", "scripts", "deploy", "docker", "ssh", "systemd", "ci", "setup"),
    "data_schema": ("sql", "schema", "schemas", "migrations", "db", "database", "warehouse"),
    "writing_docs": ("docs", "doc", "notes", "essays", "articles", "blog", "journal", "diary", "writing"),
}

_GENERIC_PROJECT_SEGMENTS: frozenset[str] = frozenset(
    {
        "workspace",
        "workspaces",
        "hermes_workspace",
        "projects",
        "project",
        "repos",
        "repo",
        "repositories",
        "src",
        "source",
        "docs",
        "doc",
        "notes",
        "desktop",
        "documents",
        "downloads",
        "users",
        "home",
        "user_home",
        "remote_user_home",
        "user_dir",
        "remote_user",
        "tmp",
        "temp",
        "data",
        "work",
        "archive",
        "archives",
        "root",
        "var",
        "opt",
        "srv",
        "mnt",
        "media",
        "public",
        "private",
        "shared",
        "files",
        "misc",
        "tests",
        "test",
    }
    | {f"drive_{c}" for c in "abcdefghijklmnopqrstuvwxyz"}
)

_TAG_SANITIZE_RE = re.compile(r"[^a-z0-9_-]+")
_TAG_VALID_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,23}$")
_CODE_PUNCT_RE = re.compile(r"[{};()=>]")
_WORD_TOK_RE = re.compile(r"[a-z0-9]+")


def _split_genre_keywords() -> tuple[
    dict[str, tuple[tuple[str, float], ...]],
    dict[str, tuple[tuple[str, float], ...]],
]:
    token_kws: dict[str, list[tuple[str, float]]] = {}
    substr_kws: dict[str, list[tuple[str, float]]] = {}
    for g_name, pairs in _GENRE_KEYWORDS.items():
        t_list: list[tuple[str, float]] = []
        s_list: list[tuple[str, float]] = []
        for kw, w in pairs:
            if " " in kw or "_" in kw or any(ord(ch) > 127 for ch in kw):
                s_list.append((kw, w))
            else:
                t_list.append((kw, w))
        token_kws[g_name] = tuple(t_list)
        substr_kws[g_name] = tuple(s_list)
    return token_kws, substr_kws


_GENRE_TOKEN_KWS, _GENRE_SUBSTR_KWS = _split_genre_keywords()


def get_genre_label(genre: str, lang: str = "ja") -> str:
    """Return localized display label for a canonical genre."""
    norm_lang = "ja" if str(lang or "ja").strip().lower().startswith("ja") else "en"
    g = str(genre or "general").strip().lower()
    return GENRE_LABELS[norm_lang].get(g, GENRE_LABELS[norm_lang]["general"])


def extract_search_tokens(rel_path: str, excerpt_summary: str) -> str:
    """Build FTS5 hybrid tokens (ASCII identifiers + CJK bigrams)."""
    return _build_corpus_search_tokens(rel_path, excerpt_summary)


def build_safe_fts_query(query_text: str) -> str:
    """Convert arbitrary user text into safe quoted FTS5 OR terms."""
    return _safe_corpus_fts_query(query_text)


def _strip_os_usernames_from_text(text: str, extra_users: set[str] | frozenset[str] | None = None) -> str:
    out = _scrub_taxonomy_text(str(text or ""))
    users = set(_os_username_set())
    if extra_users:
        for u in extra_users:
            us = str(u or "").strip().lower()
            if len(us) >= 3:
                users.add(us)
    for uname in sorted((u for u in users if len(u) >= 3), key=len, reverse=True):
        out = re.sub(
            r"(?i)(?<![a-z0-9_])" + re.escape(uname) + r"(?![a-z0-9_])",
            "<USER>",
            out,
        )
    return out


def _extract_project_tag(rel_path: str, banned_users: set[str]) -> str:
    norm = str(rel_path or "").replace("\\", "/").strip("/")
    if not norm:
        return "general"
    parts = [p for p in norm.split("/") if p]
    dir_parts = parts[:-1] if len(parts) > 1 else []
    for seg in dir_parts:
        raw = seg.strip()
        if not raw or (raw.startswith("<") and raw.endswith(">")):
            continue
        low = raw.lower()
        if len(low) <= 1 or (len(low) == 2 and low[1] == ":"):
            continue
        norm_tag = _TAG_SANITIZE_RE.sub("_", low).strip("_-")[:24].strip("_-")
        if not norm_tag:
            continue
        if low in _GENERIC_PROJECT_SEGMENTS or norm_tag in _GENERIC_PROJECT_SEGMENTS:
            continue
        if low in banned_users or norm_tag in banned_users:
            continue
        if any(len(u) >= 3 and (u == low or u == norm_tag or f"_{u}_" in f"_{norm_tag}_") for u in banned_users):
            continue
        if not norm_tag[0].isalnum():
            norm_tag = re.sub(r"^[^a-z0-9]+", "", norm_tag)
        if norm_tag and _TAG_VALID_RE.match(norm_tag):
            return norm_tag
    return "general"


def classify_corpus_item(
    rel_path: str,
    text_excerpt: str,
    *,
    os_usernames: set[str] | frozenset[str] | None = None,
) -> tuple[str, str]:
    """Deterministically classify `(rel_path, text_excerpt)` into `(genre, project_tag)` in < 0.2 ms."""
    norm_path = str(rel_path or "").replace("\\", "/").strip()
    path_low = norm_path.lower()
    excerpt_sample = str(text_excerpt or "")[:2048]
    text_low = excerpt_sample.lower()
    combined_low = f"{path_low}\n{text_low}"

    # Banned usernames for zero-PII project_tag extraction
    banned: set[str] = set(_os_username_set())
    if os_usernames:
        for u in os_usernames:
            us = str(u or "").strip().lower()
            if us:
                banned.add(us)
                s_us = _TAG_SANITIZE_RE.sub("_", us).strip("_")
                if s_us:
                    banned.add(s_us)

    project_tag = _extract_project_tag(norm_path, banned)

    scores: dict[str, float] = {g: 0.0 for g in CANONICAL_GENRES if g != "general"}

    # 1) Extension signal
    dot_idx = path_low.rfind(".")
    ext = path_low[dot_idx:] if dot_idx != -1 and "/" not in path_low[dot_idx:] else ""
    if ext in _EXT_WEIGHTS:
        g_ext, w_ext = _EXT_WEIGHTS[ext]
        scores[g_ext] += w_ext

    # 2) Normalized path segment hints
    path_tokens = {tok for tok in _TAG_SANITIZE_RE.split(path_low) if tok}
    for g_name, hints in _PATH_HINTS.items():
        for h in hints:
            if h in path_tokens:
                scores[g_name] += 1.6

    # 3) Fast O(1)-token + substring keyword signals across path + excerpt
    word_tokens = set(_WORD_TOK_RE.findall(combined_low))
    for g_name in _GENRE_KEYWORDS:
        g_score = 0.0
        for kw, weight in _GENRE_TOKEN_KWS[g_name]:
            if kw in word_tokens:
                g_score += weight
                if g_score >= 12.0:
                    break
        if g_score < 12.0:
            for kw, weight in _GENRE_SUBSTR_KWS[g_name]:
                if kw in combined_low:
                    g_score += weight
                    if g_score >= 12.0:
                        break
        scores[g_name] += g_score

    # 4) C# game-script boost (.cs + game terms)
    if ext == ".cs" and scores["gamedev_3d"] >= 1.5:
        scores["gamedev_3d"] += 2.0

    # 5) Natural-language Markdown/text prose signal
    if ext in _DOC_EXTS:
        code_punct_hits = len(_CODE_PUNCT_RE.findall(excerpt_sample))
        prose_bonus = 2.6 if code_punct_hits < 12 else 1.4
        scores["writing_docs"] += prose_bonus

    best_genre = "general"
    best_score = 0.0
    # Stable tie-break order prioritizing technical domains before writing_docs
    tie_order = ("ai_llm", "gamedev_3d", "data_schema", "app_web", "system_ops", "writing_docs")
    for g_name in tie_order:
        sc = scores[g_name]
        if sc > best_score:
            best_score = sc
            best_genre = g_name

    if best_score < 1.5:
        best_genre = "general"

    return best_genre, project_tag


def make_shard_mod_id(root_slug: str, genre: str, project_tag: str, shard_index: int) -> str:
    """Build deterministic micro-shard .aimod identifier."""
    safe_root = _TAG_SANITIZE_RE.sub("_", str(root_slug or "root").strip().lower()).strip("_") or "root"
    safe_genre = str(genre or "general").strip().lower()
    if safe_genre not in CANONICAL_GENRES:
        safe_genre = "general"
    safe_proj = _TAG_SANITIZE_RE.sub("_", str(project_tag or "general").strip().lower()).strip("_-")[:24].strip("_-") or "general"
    idx = max(1, int(shard_index))
    return f"reverie.rom.{safe_root}.{safe_genre}.{safe_proj}.s{idx:02d}"


def infer_source_label(root_slug: str, lang: str = "ja") -> str:
    """Derive a clean, zero-PII display label for a local or SSH root_slug."""
    slug_low = str(root_slug or "").strip().lower()
    is_ja = str(lang or "ja").strip().lower().startswith("ja")
    if slug_low.startswith("ssh_"):
        if "ubuntu" in slug_low or "linux" in slug_low:
            return "Ubuntu機" if is_ja else "Ubuntu"
        if "desktop" in slug_low or "win" in slug_low:
            return "デスクトップPC" if is_ja else "Desktop PC"
        return "リモートPC" if is_ja else "Remote PC"
    return "ノートPC" if is_ja else "Notebook"


_ELLIPTICAL_FOLLOWUP_PATTERNS: tuple[str, ...] = (
    "それ",
    "これ",
    "あれ",
    "さっき",
    "先ほど",
    "続き",
    "もっと詳しく",
    "もう少し詳しく",
    "詳しく",
    "他には",
    "ほかに",
    "別の",
    "関係は",
    "どうだった",
    "デスクトップの方",
    "デスクトップ側",
    "ubuntuの方",
    "ubuntu側",
    "ノートの方",
    "ノート側",
    "具体的には",
    "more about",
    "tell me more",
    "elaborate",
    "what else",
    "any other",
    "how about desktop",
    "how about ubuntu",
    "that shard",
    "that file",
    "previous",
    "earlier",
)

_FOLLOWUP_STOPWORDS: frozenset[str] = frozenset(
    {
        "それ",
        "これ",
        "あれ",
        "さっき",
        "先ほど",
        "もっと",
        "もう少し",
        "詳しく",
        "教えて",
        "関係",
        "どう",
        "だった",
        "他に",
        "ほか",
        "です",
        "ます",
        "ある",
        "いる",
        "する",
        "して",
        "what",
        "that",
        "this",
        "more",
        "about",
        "tell",
        "else",
        "with",
        "from",
        "have",
        "been",
    }
)


class CorpusRecallRouter:
    """2-stage pinpoint corpus recall router (SQLite FTS5 + CJK bigrams + contextual/recency/diversity re-ranking)."""

    def __init__(
        self,
        db: Any,
        engram: Any = None,
        managed_mods_dir: Path | None = None,
    ) -> None:
        self.db = db
        self.engram = engram
        self.managed_mods_dir = Path(managed_mods_dir) if managed_mods_dir is not None else None

    @staticmethod
    def _infer_pc_hint(query_low: str) -> str:
        if any(k in query_low for k in ("ubuntu", "linux", "ウブントゥ")):
            return "ubuntu"
        if any(k in query_low for k in ("desktop", "デスクトップ")):
            return "desktop"
        if any(k in query_low for k in ("notebook", "laptop", "ノートpc", "ノート")):
            return "local"
        return ""

    @staticmethod
    def _is_elliptical_followup(query: str) -> bool:
        raw = str(query or "").strip()
        if not raw:
            return False
        low = raw.lower()
        if any(pat in low for pat in _ELLIPTICAL_FOLLOWUP_PATTERNS):
            return True
        if len(raw) <= 14:
            content_toks = [
                tok
                for tok in re.findall(r"[a-z0-9]{2,}|[\u3040-\u30ff\u3400-\u9fff]{2,}", low)
                if tok not in _FOLLOWUP_STOPWORDS
            ]
            if len(content_toks) <= 1:
                return True
        return False

    @staticmethod
    def _extract_followup_terms(
        recent_chat_turns: Sequence[dict[str, Any]] | None,
        *,
        now_ts: float,
        window_sec: float = 1800.0,
    ) -> tuple[list[str], set[str]]:
        """Extract carry-over keywords and referenced shard mod_ids from recent chat turns."""
        if not recent_chat_turns:
            return [], set()
        terms: list[str] = []
        seen: set[str] = set()
        ref_mods: set[str] = set()
        cutoff = now_ts - max(60.0, float(window_sec))
        # Inspect newest turns first
        for turn in reversed(list(recent_chat_turns)):
            if not isinstance(turn, dict):
                continue
            created_at = float(turn.get("created_at") or 0.0)
            if created_at > 0.0 and created_at < cutoff:
                continue
            mods = turn.get("referenced_mods")
            if isinstance(mods, list):
                for m in mods:
                    ms = str(m or "").strip()
                    if ms:
                        ref_mods.add(ms)
                        # Extract project_tag from reverie.rom.<root>.<genre>.<proj>.sNN
                        parts = ms.split(".")
                        if len(parts) >= 6 and parts[0] == "reverie" and parts[1] == "rom":
                            pt = parts[4].strip().lower()
                            if pt and pt != "general" and pt not in seen:
                                seen.add(pt)
                                terms.append(pt)
            role = str(turn.get("role") or "").lower()
            if role == "user":
                content = str(turn.get("content") or "")
                for tok in re.findall(r"[A-Za-z0-9_]{2,}|[\u30a0-\u30ff\u4e00-\u9fff]{2,}", content):
                    low = tok.lower()
                    if low in _FOLLOWUP_STOPWORDS or low in seen:
                        continue
                    seen.add(low)
                    terms.append(tok)
                    if len(terms) >= 8:
                        break
            if len(terms) >= 8:
                break
        return terms[:8], ref_mods

    @staticmethod
    def _recency_bonus(row: dict[str, Any], now_ts: float) -> float:
        mtime_ns = int(row.get("mtime_ns") or 0)
        mtime_sec = (mtime_ns / 1_000_000_000.0) if mtime_ns > 1_000_000_000_000_000_000 else 0.0
        ingested_sec = float(row.get("ingested_at") or 0.0)
        latest_ts = max(mtime_sec, ingested_sec)
        if latest_ts <= 0.0:
            return 0.0
        age_sec = max(0.0, now_ts - min(latest_ts, now_ts))
        if age_sec <= 86400.0:
            return 0.22
        if age_sec <= 7.0 * 86400.0:
            return 0.12
        if age_sec <= 30.0 * 86400.0:
            return 0.05
        return 0.0

    @staticmethod
    def _apply_diversity_cap(scored: list[dict[str, Any]], limit: int) -> list[dict[str, Any]]:
        """Prevent a single shard or folder from monopolizing top results when limit >= 3."""
        if limit < 3 or len(scored) <= 2:
            return scored[:limit]
        max_per_group = 2
        selected: list[dict[str, Any]] = []
        deferred: list[dict[str, Any]] = []
        mod_counts: dict[str, int] = {}
        folder_counts: dict[str, int] = {}

        for item in scored:
            mod_key = str(item.get("mod_id") or "")
            rel = str(item.get("rel_path") or "").replace("\\", "/")
            parent_dir = rel.rsplit("/", 1)[0].lower() if "/" in rel else ""
            folder_key = f"{str(item.get('project_tag') or 'general').lower()}:{parent_dir}"
            m_ok = (not mod_key) or (mod_counts.get(mod_key, 0) < max_per_group)
            f_ok = folder_counts.get(folder_key, 0) < max_per_group
            if m_ok and f_ok:
                selected.append(item)
                if mod_key:
                    mod_counts[mod_key] = mod_counts.get(mod_key, 0) + 1
                folder_counts[folder_key] = folder_counts.get(folder_key, 0) + 1
                if len(selected) >= limit:
                    return selected
            else:
                deferred.append(item)

        for item in deferred:
            if len(selected) >= limit:
                break
            selected.append(item)
        return selected

    def recall(
        self,
        query: str,
        *,
        active_project: str | None = None,
        recent_project_tags: Sequence[str] | None = None,
        recent_chat_turns: Sequence[dict[str, Any]] | None = None,
        genre: str | None = None,
        root_slug: str | None = None,
        limit: int = 4,
        lang: str = "ja",
        now_ts: float | None = None,
    ) -> dict[str, Any]:
        """Search indexed local/SSH corpus with recency, active-project, diversity, and follow-up expansion in < 15 ms."""
        t0 = time.perf_counter()
        now = float(now_ts) if now_ts is not None else time.time()
        raw_q = str(query or "").strip()
        lim = max(1, min(20, int(limit)))
        clean_q = _strip_os_usernames_from_text(raw_q)

        explicit_genre = str(genre).strip().lower() if genre and str(genre).strip() else None
        if explicit_genre and explicit_genre not in CANONICAL_GENRES:
            explicit_genre = None

        is_followup = self._is_elliptical_followup(raw_q)
        followup_terms, followup_ref_mods = self._extract_followup_terms(
            recent_chat_turns,
            now_ts=now,
            window_sec=1800.0,
        )

        effective_q = raw_q
        expanded_query_used = False
        raw_rows = self.db.search_corpus_fts(
            raw_q,
            genre=explicit_genre,
            root_slug=root_slug,
            limit=max(lim * 6, 24),
        )

        # Follow-up expansion when the utterance is elliptical or has weak/no standalone hits
        if followup_terms and (is_followup or len(raw_rows) < min(2, lim)):
            expanded_q = f"{raw_q} {' '.join(followup_terms)}".strip()
            exp_rows = self.db.search_corpus_fts(
                expanded_q,
                genre=explicit_genre,
                root_slug=root_slug,
                limit=max(lim * 6, 24),
            )
            if exp_rows:
                merged_by_key: dict[str, dict[str, Any]] = {}
                for r in raw_rows:
                    merged_by_key[str(r.get("path_key") or "")] = r
                for r in exp_rows:
                    pk = str(r.get("path_key") or "")
                    if pk not in merged_by_key:
                        merged_by_key[pk] = r
                raw_rows = list(merged_by_key.values())
                effective_q = expanded_q
                expanded_query_used = True

        inferred_genre, _ = classify_corpus_item("query.txt", effective_q)
        target_genre_hint = explicit_genre or (inferred_genre if inferred_genre != "general" else "")
        pc_hint = self._infer_pc_hint(raw_q.lower())

        q_tokens = [
            tok
            for tok in re.findall(r"[a-z0-9]{2,}|[\u3040-\u30ff\u3400-\u9fff]{2,}", effective_q.lower())
            if tok not in _FOLLOWUP_STOPWORDS
        ]
        active_proj_low = str(active_project or "").strip().lower()
        recent_proj_set = {
            str(pt or "").strip().lower()
            for pt in (recent_project_tags or ())
            if str(pt or "").strip() and str(pt or "").strip().lower() not in ("general", "none")
        }

        scored: list[dict[str, Any]] = []
        for row in raw_rows:
            bm25 = float(row.get("bm25_rank", 0.0) or 0.0)
            # SQLite FTS5 bm25() returns smaller (more negative) values for better matches
            base_score = max(0.05, 1.0 / (1.0 + max(0.0, 2.0 + bm25)))
            if bm25 < 0.0:
                base_score = min(1.5, 0.55 + min(0.95, abs(bm25) * 0.12))

            row_genre = str(row.get("genre") or "general")
            row_proj = str(row.get("project_tag") or "general")
            row_proj_low = row_proj.lower()
            row_slug = str(row.get("root_slug") or "")
            row_mod_id = str(row.get("mod_id") or "")
            row_rel = str(row.get("rel_path") or "")
            row_rel_low = row_rel.lower()

            bonus = 0.0
            if active_proj_low and (active_proj_low == row_proj_low or active_proj_low in row_rel_low):
                bonus += 0.35
            if recent_proj_set and (
                row_proj_low in recent_proj_set
                or any(len(rp) >= 3 and rp in row_rel_low for rp in recent_proj_set)
            ):
                bonus += 0.20
            bonus += self._recency_bonus(row, now)
            if target_genre_hint and row_genre == target_genre_hint:
                bonus += 0.25
            if pc_hint == "ubuntu" and row_slug.startswith("ssh_") and "ubuntu" in row_slug:
                bonus += 0.35
            elif pc_hint == "desktop" and row_slug.startswith("ssh_") and "desktop" in row_slug:
                bonus += 0.35
            elif pc_hint == "local" and not row_slug.startswith("ssh_"):
                bonus += 0.25
            if expanded_query_used and row_mod_id and row_mod_id in followup_ref_mods:
                bonus += 0.15

            path_hits = sum(1 for tok in q_tokens[:8] if tok in row_rel_low)
            if path_hits > 0:
                bonus += min(0.30, 0.12 * path_hits)

            final_score = round(base_score + bonus, 4)
            clean_rel = _strip_os_usernames_from_text(row_rel)
            clean_excerpt = _strip_os_usernames_from_text(str(row.get("excerpt_summary") or ""))[:420]
            scored.append(
                {
                    "mod_id": row_mod_id,
                    "root_slug": row_slug,
                    "source_label": infer_source_label(row_slug, lang=lang),
                    "genre": row_genre,
                    "genre_label": get_genre_label(row_genre, lang=lang),
                    "project_tag": row_proj,
                    "shard_index": int(row.get("shard_index") or 1),
                    "rel_path": clean_rel,
                    "excerpt_summary": clean_excerpt,
                    "score": final_score,
                }
            )

        scored.sort(key=lambda item: (-float(item["score"]), str(item["rel_path"])))
        top_hits = self._apply_diversity_cap(scored, lim)

        recalled_shards: list[str] = []
        seen_shards: set[str] = set()
        for h in top_hits:
            mid = h["mod_id"]
            if mid and mid not in seen_shards:
                seen_shards.add(mid)
                recalled_shards.append(mid)

        prompt_snippet = self.format_recall_context(top_hits, max_chars=950)
        elapsed_ms = (time.perf_counter() - t0) * 1000.0
        return {
            "status": "ok",
            "query": clean_q,
            "inferred_genre": inferred_genre,
            "expanded_query_used": expanded_query_used,
            "hits": top_hits,
            "recalled_shards": recalled_shards,
            "prompt_snippet": prompt_snippet,
            "hit_count": len(top_hits),
            "latency_ms": round(elapsed_ms, 3),
        }

    def format_recall_context(self, hits: list[dict[str, Any]], max_chars: int = 1200) -> str:
        """Build a compact, scrubbed prompt grounding block from recalled corpus hits."""
        if not hits:
            return ""
        budget = max(200, int(max_chars))
        lines: list[str] = []
        used = 0
        for h in hits:
            src = str(h.get("source_label") or h.get("root_slug") or "local")
            g_lbl = str(h.get("genre_label") or h.get("genre") or "general")
            rel = _strip_os_usernames_from_text(str(h.get("rel_path") or ""))
            mod_id = str(h.get("mod_id") or "")
            raw_ex = _strip_os_usernames_from_text(str(h.get("excerpt_summary") or ""))
            compact_ex = re.sub(r"\s+", " ", raw_ex).strip()[:220]
            entry = f"- [{src} / {g_lbl}] {rel} (shard: {mod_id}): {compact_ex}"
            if used + len(entry) + 1 > budget:
                remain = budget - used - 1
                if remain > 40:
                    lines.append(entry[: remain - 1] + "…")
                break
            lines.append(entry)
            used += len(entry) + 1
        return "\n".join(lines)

    def synthesize_offline_answer(
        self,
        query: str,
        hits: list[dict[str, Any]],
        *,
        mesh_summary: str = "",
        lang: str = "ja",
    ) -> str:
        """Synthesize a concise grounded answer from recalled shards when :18080 is offline."""
        if not hits:
            return ""
        is_ja = str(lang or "ja").strip().lower().startswith("ja")
        bullet_lines: list[str] = []
        for h in hits[:3]:
            src = str(h.get("source_label") or "local")
            g_lbl = str(h.get("genre_label") or h.get("genre") or "general")
            rel = _strip_os_usernames_from_text(str(h.get("rel_path") or ""))
            ex = re.sub(r"\s+", " ", _strip_os_usernames_from_text(str(h.get("excerpt_summary") or ""))).strip()[:140]
            bullet_lines.append(f"・[{src} / {g_lbl}] {rel} — {ex}")
        joined = "\n".join(bullet_lines)
        if is_ja:
            head = (
                f"今は :18080 推論エンジンがオフラインだけど、学習済みシャードから関連知識を {len(hits)} 件想起したよ:\n"
                f"{joined}"
            )
            if mesh_summary:
                head += f"\n（マルチPC状況: {mesh_summary}）"
            return head
        head_en = (
            f"The :18080 engine is offline right now, but I recalled {len(hits)} matching corpus entries:\n"
            f"{joined}"
        )
        if mesh_summary:
            head_en += f"\n(Multi-PC status: {mesh_summary})"
        return head_en


__all__ = [
    "CANONICAL_GENRES",
    "CorpusRecallRouter",
    "GENRE_LABELS",
    "build_safe_fts_query",
    "classify_corpus_item",
    "extract_search_tokens",
    "get_genre_label",
    "infer_source_label",
    "make_shard_mod_id",
]
