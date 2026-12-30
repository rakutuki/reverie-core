"""Silent text-only Murmur Observer engine (`murmur_observer`) & confirmation/correction learning.

- Under `presence_mode="murmur_observer"`, proactive TTS audio and focus-stealing popups stay 0,
  while Reverie emits gentle 1-line text-only murmurs (`event_type="ambient_murmur"`) summarizing:
    1) Self-study progress (`kind="study_progress"`) across Notebook / Desktop PC / Ubuntu.
    2) Multi-PC activity observations (`kind="activity_observation"`) from local Win32Probe + pc-monitor.
- Supports user confirmation / correction feedback (`POST /v1/murmurs/feedback` and natural chat
  `route="murmur_feedback"`) persisted to `activity_murmur_log` and distilled into `PreferenceProfiler`.
- Pure Python stdlib only. Strictly honors privacy shield, C: 100.0 GB storage freeze, and zero-PII rules.
"""

from __future__ import annotations

import re
import threading
import time
import uuid
from typing import Any, Callable

from reverie.memory.corpus_taxonomy import (
    CANONICAL_GENRES,
    classify_corpus_item,
    get_genre_label,
)
from reverie.memory.rom_corpus_learner import _os_username_set, scrub_text_and_home
from reverie.memory.ssh_remote_learner import scrub_remote_text

_SHARD_SUFFIX_RE = re.compile(r"\.(s\d{2,})$")
_EXPLICIT_CORRECT_RE = re.compile(
    r"^(?:実況訂正|つぶやき訂正|訂正|activity\s*correction|correction)\s*[:：]\s*(.+)$",
    re.IGNORECASE,
)
_JA_CONFIRM_PHRASES = (
    "合ってる",
    "あってる",
    "その通り",
    "そのとおり",
    "正解",
    "そうだよ",
    "ビンゴ",
    "あたり",
)
_EN_CONFIRM_EXACT = frozenset(
    {
        "yes",
        "yep",
        "yeah",
        "correct",
        "confirm",
        "spot on",
        "that's right",
        "thats right",
        "you got it",
        "right",
    }
)
_JA_CORRECT_PREFIXES = (
    "違うよ",
    "ちがうよ",
    "違う",
    "ちがう",
    "いや",
    "そうじゃなくて",
    "じゃなくて",
)
_EN_CORRECT_PREFIXES = (
    "actually,",
    "actually ",
    "no, i'm ",
    "no, im ",
    "not quite,",
    "wrong,",
)
_DISMISS_PHRASES = (
    "今は黙ってて",
    "つぶやき止めて",
    "実況止めて",
    "実況いらない",
    "dismiss murmur",
    "stop murmurs",
)

_BROWSER_EXE_TOKENS: tuple[str, ...] = (
    "chrome",
    "msedge",
    "firefox",
    "brave",
    "vivaldi",
    "arc",
    "opera",
    "waterfox",
    "floorp",
)

_BROWSER_SUFFIX_RE = re.compile(
    r"\s*[-–—|]\s*(?:google\s+chrome|microsoft\s+edge|mozilla\s+firefox|brave|vivaldi|arc|opera|work|personal|profile\s*\d+)\s*$",
    re.IGNORECASE,
)
_RAW_URL_RE = re.compile(r"https?://[^\s]+", re.IGNORECASE)
_QUERY_STRING_RE = re.compile(r"\?[^\s#]{2,}")
_SENSITIVE_MAIL_BANK_RE = re.compile(
    r"(?:mail\.google\.com|outlook\.live\.com|webmail|受信トレイ|inbox\s*[-–—|]|銀行|bank\b|口座)",
    re.IGNORECASE,
)

_APP_GENRE_HINTS: tuple[tuple[tuple[str, ...], str, str, str], ...] = (
    (("blender", "godot", "unity", "unreal", "ue5", "aviutl", "vseeface", "live2d"), "gamedev_3d", "3D・映像・ゲーム制作作業", "3D, video & game creation"),
    (("antigravity",), "ai_llm", "Antigravity での開発・設計作業", "development in Antigravity"),
    (("code", "cursor", "devenv", "rider", "pycharm", "idea", "zed", "nvim", "vim"), "ai_llm", "コード編集・開発作業", "coding & development"),
    (("powershell", "pwsh", "wt", "cmd", "windowsterminal", "bash"), "system_ops", "ターミナル・コマンド作業", "terminal & command work"),
    (("obsidian", "notion", "winword", "typora", "notepad"), "writing_docs", "ドキュメント・執筆作業", "writing & documentation"),
    (("dbeaver", "datagrip", "sqlite"), "data_schema", "データ・スキーマ設計", "data & schema work"),
)

_BROWSER_AI_RULES: tuple[tuple[tuple[str, ...], str], ...] = (
    (("google ai studio", "ai studio", "aistudio"), "Google AI Studio"),
    (("notebooklm",), "NotebookLM"),
    (("gemini",), "Gemini"),
    (("chatgpt",), "ChatGPT"),
    (("perplexity",), "Perplexity"),
    (("grok",), "Grok"),
    (("claude",), "Claude"),
    (("copilot",), "Copilot"),
)

_BROWSER_TECH_RULES: tuple[tuple[tuple[str, ...], str], ...] = (
    (("github", "pull request", "issues"), "GitHub"),
    (("stack overflow", "stackoverflow"), "Stack Overflow"),
    (("qiita",), "Qiita"),
    (("zenn",), "Zenn"),
    (("mdn",), "MDN"),
    (("arxiv",), "ArXiv"),
    (("documentation", "docs", "api reference", "developer guide"), "Docs"),
)

_BROWSER_WRITING_RULES: tuple[tuple[tuple[str, ...], str], ...] = (
    (("google docs", "google ドキュメント"), "Google Docs"),
    (("notion",), "Notion"),
    (("下書き", "エディタ", "scrapbox", "cosense", "hackmd", "confluence"), "エディタ"),
)

_BROWSER_VIDEO_RULES: tuple[tuple[tuple[str, ...], str], ...] = (
    (("youtube",), "YouTube"),
    (("twitch",), "Twitch"),
    (("ニコニコ", "niconico"), "ニコニコ"),
)

_BROWSER_SNS_RULES: tuple[tuple[tuple[str, ...], str], ...] = (
    (("reddit",), "Reddit"),
    (("twitter", " / x", " on x", "(x)", "x.com"), "X"),
)


def _is_browser_exe(exe: str) -> bool:
    base = str(exe or "").strip().replace("\\", "/").rsplit("/", 1)[-1].lower()
    stem = base[:-4] if base.endswith(".exe") else base
    return stem in _BROWSER_EXE_TOKENS or any(
        base == f"{tok}.exe" or stem.startswith(f"{tok}_") or stem.startswith(f"{tok}-")
        for tok in _BROWSER_EXE_TOKENS
    )


def _sanitize_browser_title(title: str) -> str:
    """Strip browser suffixes, raw URLs, query strings, and sensitive mail/bank details."""
    s = _scrub_murmur_text(str(title or ""))
    s = _RAW_URL_RE.sub("", s)
    s = _QUERY_STRING_RE.sub("", s)
    for _ in range(3):
        nxt = _BROWSER_SUFFIX_RE.sub("", s).strip()
        if nxt == s:
            break
        s = nxt
    s = re.sub(r"\s+", " ", s).strip(" -–—|")
    if _SENSITIVE_MAIL_BANK_RE.search(s):
        return ""
    return s


def _classify_browser_activity(
    title: str,
    *,
    is_typing: bool,
    lang: str,
    node_label: str,
) -> tuple[str, str, str]:
    """Classify a privacy-cleared browser window title into (genre, inferred_activity, murmur_text)."""
    clean_title = _sanitize_browser_title(title)
    low = clean_title.lower()
    is_ja = lang == "ja"

    # 1) AI chat & prompt authoring
    for tokens, svc in _BROWSER_AI_RULES:
        if any(tok in low for tok in tokens):
            if is_ja:
                if is_typing:
                    act = f"ブラウザで{svc}に相談文やプロンプトを入力中"
                    txt = f"ブラウザで {svc} に相談文やプロンプトを打ち込んでいるところですね！"
                else:
                    act = f"ブラウザで{svc}と設計・相談中"
                    txt = f"ブラウザで {svc} と設計や相談を進めているんですね！"
            else:
                if is_typing:
                    act = f"typing prompts in {svc} (browser)"
                    txt = f"Typing a prompt or question into {svc} in the browser!"
                else:
                    act = f"collaborating with {svc} (browser)"
                    txt = f"Working through design and ideas with {svc} in the browser!"
            return "ai_llm", act, txt

    # 2) Technical research & developer platforms
    for tokens, site in _BROWSER_TECH_RULES:
        if any(tok in low for tok in tokens):
            genre, _ = classify_corpus_item("browser_tech.txt", clean_title)
            eff_g = genre if genre != "general" else "ai_llm"
            if is_ja:
                site_ja = "技術ドキュメント" if site == "Docs" else site
                if is_typing:
                    act = f"ブラウザの{site_ja}で技術調査・開発作業中"
                    txt = f"ブラウザの {site_ja} で技術調査やコメント入力を進めているんですね！"
                else:
                    act = f"ブラウザで{site_ja}の技術調査中"
                    txt = f"ブラウザで {site_ja} を見ながら技術調査を進めているんですね！"
            else:
                site_en = "technical docs" if site == "Docs" else site
                if is_typing:
                    act = f"working on {site_en} in browser"
                    txt = f"Working on technical notes or reviews on {site_en} in the browser!"
                else:
                    act = f"researching on {site_en} in browser"
                    txt = f"Researching technical references on {site_en} in the browser!"
            return eff_g, act, txt

    # 3) Article writing & document editing
    matched_writing = ""
    for tokens, site in _BROWSER_WRITING_RULES:
        if any(tok in low for tok in tokens):
            matched_writing = site
            break
    if not matched_writing and re.search(r"(?:^|[\s\-–—|])note(?:$|[\s\-–—|])", low):
        matched_writing = "note"
    if matched_writing:
        if is_ja:
            site_ja = matched_writing
            if is_typing:
                act = f"ブラウザの{site_ja}で記事・ドキュメント執筆中"
                txt = f"ブラウザの {site_ja} で記事やドキュメントを執筆しているところですね！"
            else:
                act = f"ブラウザの{site_ja}で記事・ドキュメント確認中"
                txt = f"ブラウザの {site_ja} で記事やドキュメントを推敲しているんですね！"
        else:
            site_en = "document editor" if matched_writing == "エディタ" else matched_writing
            if is_typing:
                act = f"writing in {site_en} (browser)"
                txt = f"Writing and editing a document in {site_en}!"
            else:
                act = f"reviewing draft in {site_en} (browser)"
                txt = f"Reviewing a document in {site_en}!"
        return "writing_docs", act, txt

    # 4) Video / streaming media
    for tokens, site in _BROWSER_VIDEO_RULES:
        if any(tok in low for tok in tokens):
            if is_ja:
                act = f"ブラウザの{site}で動画視聴・情報収集中"
                txt = f"ブラウザの {site} で動画や配信をチェックしているんですね！"
            else:
                act = f"watching {site} in browser"
                txt = f"Watching media on {site} in the browser!"
            return "general", act, txt

    # 5) SNS / community feeds
    for tokens, site in _BROWSER_SNS_RULES:
        if any(tok in low for tok in tokens) or low == "x":
            if is_ja:
                act = f"ブラウザの{site}で情報収集中"
                txt = f"ブラウザの {site} で最新情報をチェックしているんですね！"
            else:
                act = f"browsing {site} in browser"
                txt = f"Catching up on {site} in the browser!"
            return "general", act, txt

    # 6) Natural single-sentence fallback (never duplicated or generic "一般・その他まわり")
    if is_ja:
        if is_typing:
            act = f"{node_label}のブラウザで調べもの・入力中"
            txt = f"{node_label}のブラウザで調べものや入力を進めているんですね。"
        else:
            act = f"{node_label}のブラウザで調べもの中"
            txt = f"{node_label}のブラウザで調べものを進めているんですね。"
    else:
        if is_typing:
            act = f"browsing and typing on {node_label}"
            txt = f"Browsing and typing in the browser on {node_label}."
        else:
            act = f"browsing and researching on {node_label}"
            txt = f"Browsing and researching on {node_label}."
    return "general", act, txt


def _scrub_murmur_text(text: str) -> str:
    """Scrub local/remote home paths, IPs, secrets, and OS usernames from murmur strings."""
    out = scrub_remote_text(scrub_text_and_home(str(text or "")))
    for uname in sorted((u for u in _os_username_set() if len(u) >= 3), key=len, reverse=True):
        out = re.sub(
            r"(?i)(?<![a-z0-9_])" + re.escape(uname) + r"(?![a-z0-9_])",
            "<USER>",
            out,
        )
    return out.strip()


def _clean_corrected_activity(raw: str) -> str:
    s = str(raw or "").strip()
    s = re.sub(r"^(?:今は|いまは|現在|現在は|actually\s*,?\s*|i['’]?m\s+|im\s+)", "", s, flags=re.IGNORECASE).strip()
    s = re.sub(r"(?:をしてるよ|しているよ|してるよ|をしてる|している|してる|中だよ|だよ|です|よ|ね|！|!|。|\.)+$", "", s).strip()
    return _scrub_murmur_text(s)[:120]


def parse_murmur_feedback_instruction(
    text: str,
    *,
    has_recent_observation: bool = True,
) -> dict[str, Any] | None:
    """Parse natural JA/EN confirmation or correction replies to recent observation murmurs."""
    raw = str(text or "").strip()
    if not raw or len(raw) > 240:
        return None

    # 1) Explicit correction prefix works even without checking recency
    m_exp = _EXPLICIT_CORRECT_RE.match(raw)
    if m_exp:
        cleaned = _clean_corrected_activity(m_exp.group(1))
        if cleaned:
            g, _ = classify_corpus_item("activity.txt", cleaned)
            return {
                "verdict": "correct",
                "corrected_activity": cleaned,
                "corrected_genre": g,
            }
        return None

    if not has_recent_observation:
        return None

    low = raw.lower().strip(" !！。.?？")

    # 2) Dismiss phrases
    if any(p in low for p in _DISMISS_PHRASES):
        return {
            "verdict": "dismiss",
            "corrected_activity": "",
            "corrected_genre": "",
        }

    # 3) Correction phrases ("違うよ、今はVRMリグ調整をしてるよ" / "actually, I'm tweaking shaders")
    for pref in _JA_CORRECT_PREFIXES:
        if raw.startswith(pref):
            rest = raw[len(pref) :].lstrip("、,。!！:： 　")
            cleaned = _clean_corrected_activity(rest)
            if cleaned:
                g, _ = classify_corpus_item("activity.txt", cleaned)
                return {
                    "verdict": "correct",
                    "corrected_activity": cleaned,
                    "corrected_genre": g,
                }
            return None

    for pref in _EN_CORRECT_PREFIXES:
        if low.startswith(pref):
            rest = raw[len(pref) :].strip(" ,.!:")
            cleaned = _clean_corrected_activity(rest)
            if cleaned:
                g, _ = classify_corpus_item("activity.txt", cleaned)
                return {
                    "verdict": "correct",
                    "corrected_activity": cleaned,
                    "corrected_genre": g,
                }
            return None

    # 4) Confirm phrases (short utterances only so normal questions never false-trigger)
    if len(raw) <= 48:
        if low in _EN_CONFIRM_EXACT or low.startswith("yes, that's right") or low.startswith("yes thats right"):
            return {
                "verdict": "confirm",
                "corrected_activity": "",
                "corrected_genre": "",
            }
        if any(p in raw for p in _JA_CONFIRM_PHRASES) and not any(q in raw for q in ("?", "？", "どう", "なに", "何")):
            return {
                "verdict": "confirm",
                "corrected_activity": "",
                "corrected_genre": "",
            }

    return None


class AmbientMurmurEngine:
    """Thread-safe text-only murmur emitter and activity feedback learner."""

    def __init__(
        self,
        *,
        policy: Any,
        db: Any,
        privacy: Any,
        event_bus: Any,
        telemetry: Any,
        multi_pc_mesh: Any = None,
        preference_profiler: Any = None,
        get_lang_cb: Callable[[], str] | None = None,
        min_activity_interval_sec: float = 90.0,
    ) -> None:
        self.policy = policy
        self.db = db
        self.privacy = privacy
        self.event_bus = event_bus
        self.telemetry = telemetry
        self.multi_pc_mesh = multi_pc_mesh
        self.preference_profiler = preference_profiler
        self._get_lang_cb = get_lang_cb
        self.min_activity_interval_sec = max(0.0, float(min_activity_interval_sec))

        self._lock = threading.RLock()
        self._prev_node_states: dict[str, str] = {}
        self._last_activity_sig: tuple[str, str] | None = None
        self._last_activity_mono: float = 0.0
        self._last_observation_ts: float = 0.0
        self._recent_mem: list[dict[str, Any]] = []

    def _lang(self) -> str:
        if callable(self._get_lang_cb):
            try:
                val = str(self._get_lang_cb() or "ja").strip().lower()
                return "ja" if val.startswith("ja") else "en"
            except Exception:
                pass
        return "ja"

    def _is_storage_frozen(self) -> bool:
        if self.telemetry is None:
            return False
        try:
            snap = self.telemetry.sample()
            return bool(getattr(snap, "storage_freeze_active", False))
        except Exception:
            return False

    @staticmethod
    def _node_label(node_key: str, lang: str) -> str:
        is_ja = lang == "ja"
        key = str(node_key or "notebook").strip().lower()
        if key in ("notebook", "local", "laptop"):
            return "ノートPC" if is_ja else "Notebook"
        if key == "desktop":
            return "デスクトップPC" if is_ja else "Desktop PC"
        if key == "ubuntu":
            return "Ubuntu機" if is_ja else "Ubuntu"
        if key == "desktop+notebook":
            return "デスクトップPC＆ノートPC" if is_ja else "Desktop & Notebook"
        if key == "ubuntu+notebook":
            return "Ubuntu機＆ノートPC" if is_ja else "Ubuntu & Notebook"
        if "+" in key:
            parts = [AmbientMurmurEngine._node_label(p, lang) for p in key.split("+") if p]
            sep = "＆" if is_ja else " & "
            return sep.join(parts)
        return "リモートPC" if is_ja else "Remote PC"

    @staticmethod
    def _resolve_pc_target(source: str, linked_mesh_node: str, alias: str) -> str:
        if str(source or "").lower() == "local":
            return "notebook"
        node_l = str(linked_mesh_node or "").strip().lower()
        alias_l = str(alias or "").strip().lower()
        for cand in (node_l, alias_l):
            if "ubuntu" in cand or "linux" in cand:
                return "ubuntu"
            if "desktop" in cand or "win" in cand:
                return "desktop"
        return "remote"

    def _emit_record(
        self,
        *,
        kind: str,
        pc_target: str,
        inferred_genre: str,
        inferred_activity: str,
        murmur_text: str,
    ) -> dict[str, Any]:
        now = time.time()
        murmur_id = f"mrm_{uuid.uuid4().hex[:10]}"
        clean_text = _scrub_murmur_text(murmur_text)
        clean_act = _scrub_murmur_text(inferred_activity)
        genre = str(inferred_genre or "general").strip().lower()
        if genre not in CANONICAL_GENRES:
            genre = "general"

        frozen = self._is_storage_frozen()
        if not frozen and self.db is not None:
            record = self.db.insert_activity_murmur(
                murmur_id=murmur_id,
                kind=kind,
                pc_target=pc_target,
                inferred_genre=genre,
                inferred_activity=clean_act,
                murmur_text=clean_text,
                created_at=now,
            )
        else:
            record = {
                "murmur_id": murmur_id,
                "created_at": now,
                "kind": kind,
                "pc_target": pc_target,
                "inferred_genre": genre,
                "inferred_activity": clean_act,
                "murmur_text": clean_text,
                "feedback_verdict": "",
                "corrected_activity": "",
                "feedback_at": None,
            }

        event_payload = {
            **record,
            "play_audio": False,
            "text_only": True,
            "storage_freeze_active": frozen,
            "pc_label": self._node_label(pc_target, self._lang()),
            "genre_label": get_genre_label(genre, self._lang()),
        }
        with self._lock:
            self._recent_mem.append(dict(event_payload))
            if len(self._recent_mem) > 50:
                self._recent_mem = self._recent_mem[-50:]
            if kind == "activity_observation":
                self._last_observation_ts = now

        if self.event_bus is not None:
            self.event_bus.publish("ambient_murmur", event_payload)
        return event_payload

    # ------------------------------------------------------------------
    # Stream 1: Self-Study Progress Murmurs
    # ------------------------------------------------------------------

    def on_study_scan_completed(
        self,
        *,
        source: str = "local",
        processed_files: int = 0,
        total_indexed_files: int = 0,
        genres_touched: dict[str, int] | None = None,
        shards_updated: list[str] | None = None,
        alias: str = "",
        linked_mesh_node: str = "",
        emit_murmur: bool = False,
    ) -> dict[str, Any] | None:
        """Emit a text-only study progress murmur when new files were indexed."""
        proc = int(processed_files or 0)
        if proc <= 0:
            return None
        mode = getattr(self.policy, "presence_mode", "")
        if mode != "murmur_observer" and not emit_murmur:
            return None

        lang = self._lang()
        pc_target = self._resolve_pc_target(source, linked_mesh_node, alias)
        node_lbl = self._node_label(pc_target, lang)

        top_genre = "general"
        if isinstance(genres_touched, dict) and genres_touched:
            top_genre = max(
                genres_touched.items(),
                key=lambda kv: (int(kv[1]), str(kv[0])),
            )[0]
            if top_genre not in CANONICAL_GENRES:
                top_genre = "general"
        genre_lbl = get_genre_label(top_genre, lang)

        shard_suffix = ""
        if shards_updated:
            last_shard = str(shards_updated[-1])
            m = _SHARD_SUFFIX_RE.search(last_shard)
            if m:
                shard_suffix = m.group(1)

        total_i = max(proc, int(total_indexed_files or 0))
        if lang == "ja":
            shard_part = f"・シャード {shard_suffix}" if shard_suffix else ""
            text = (
                f"{node_lbl}の {genre_lbl} に関するファイルを {proc} 件学習したよ"
                f"（累計 {total_i:,} 件{shard_part}）。"
            )
            act = f"{node_lbl}の{genre_lbl}学習 ({proc}件)"
        else:
            shard_part = f", shard {shard_suffix}" if shard_suffix else ""
            text = (
                f"Studied {proc} {genre_lbl} files on {node_lbl} "
                f"({total_i:,} total{shard_part})."
            )
            act = f"Studied {genre_lbl} on {node_lbl} ({proc} files)"

        return self._emit_record(
            kind="study_progress",
            pc_target=pc_target,
            inferred_genre=top_genre,
            inferred_activity=act,
            murmur_text=text,
        )

    # ------------------------------------------------------------------
    # Stream 2: Multi-PC Activity Observation Murmurs
    # ------------------------------------------------------------------

    def _infer_local_activity(
        self,
        exe: str,
        title: str,
        active_project: str | None,
        lang: str,
        *,
        idle_sec: float | None = None,
        typing_velocity: float = 0.0,
    ) -> tuple[str, str, str]:
        """Return (genre, inferred_activity, optional_direct_murmur_text)."""
        exe_l = str(exe or "").strip().lower()
        proj_clean = _scrub_murmur_text(str(active_project or "")).strip()
        title_clean = _scrub_murmur_text(str(title or "")).strip()
        title_l = title_clean.lower()
        is_typing = (
            (isinstance(idle_sec, (int, float)) and float(idle_sec) < 5.0)
            or float(typing_velocity or 0.0) >= 0.15
        )
        node_lbl = self._node_label("notebook", lang)

        # 1) Fine-grained browser activity recognition (post-PrivacyFilter)
        if _is_browser_exe(exe_l):
            b_genre, b_act, b_txt = _classify_browser_activity(
                title_clean, is_typing=is_typing, lang=lang, node_label=node_lbl
            )
            return b_genre, b_act, b_txt

        # 2) Check learned confirmed activities for matching project hint
        learned_hint = ""
        learned_genre = ""
        if self.db is not None and hasattr(self.db, "list_confirmed_activity_murmurs"):
            try:
                confirmed = self.db.list_confirmed_activity_murmurs(limit=10)
            except Exception:
                confirmed = []
            for row in confirmed:
                cand_act = str(row.get("corrected_activity") or row.get("inferred_activity") or "").strip()
                cand_genre = str(row.get("inferred_genre") or "general").strip()
                if cand_act and proj_clean and proj_clean.lower() in cand_act.lower():
                    learned_hint = cand_act
                    learned_genre = cand_genre
                    break

        if learned_hint:
            return learned_genre or "general", learned_hint, ""

        # 3) Local desktop dev / creative apps (by exe or Antigravity window title)
        inferred_genre, _ = classify_corpus_item(
            f"{proj_clean}/{exe_l}" if proj_clean else exe_l,
            f"{proj_clean} {title_clean}",
        )
        if "antigravity" in exe_l or "antigravity" in title_l:
            eff_g = inferred_genre if inferred_genre != "general" else "ai_llm"
            if lang == "ja":
                act = f"Antigravity での開発・設計作業" + (f"（{proj_clean}）" if proj_clean else "")
                txt = (
                    f"{node_lbl}の Antigravity で {proj_clean} の開発を進めているんですね！"
                    if proj_clean
                    else f"{node_lbl}の Antigravity で開発・設計を進めているんですね！"
                )
            else:
                act = f"developing in Antigravity" + (f" ({proj_clean})" if proj_clean else "")
                txt = (
                    f"Developing {proj_clean} in Antigravity on {node_lbl}!"
                    if proj_clean
                    else f"Developing and designing in Antigravity on {node_lbl}!"
                )
            return eff_g, act, txt

        for exe_tokens, g_fallback, ja_desc, en_desc in _APP_GENRE_HINTS:
            if any(tok in exe_l for tok in exe_tokens):
                eff_g = inferred_genre if inferred_genre != "general" else g_fallback
                return eff_g, (ja_desc if lang == "ja" else en_desc), ""

        if proj_clean:
            eff_g = inferred_genre if inferred_genre != "general" else "ai_llm"
            return eff_g, (f"{proj_clean} の作業" if lang == "ja" else f"working on {proj_clean}"), ""

        return inferred_genre, ("作業" if lang == "ja" else "working"), ""

    def _infer_remote_satellite_activity(
        self,
        nid: str,
        info: dict[str, Any],
        lang: str,
        local_coding: bool,
        local_genre: str,
        local_act: str,
    ) -> tuple[str, str, str, str] | None:
        """Infer active game/tool usage on a remote PC from `reverie-satellite` foreground metadata."""
        if not info.get("online"):
            return None
        fg_app = str(info.get("foreground_app") or "").strip()
        fg_sum = str(info.get("foreground_summary") or "").strip()
        if not fg_app or fg_sum == "[privacy_shielded]":
            return None
        idle_s = info.get("idle_sec")
        if isinstance(idle_s, (int, float)) and float(idle_s) >= 180.0:
            return None

        exe_base = fg_app.replace("\\", "/").rsplit("/", 1)[-1]
        exe_l = exe_base.lower()
        stem = exe_base[:-4] if exe_l.endswith(".exe") else exe_base
        if exe_l in ("explorer.exe", "lockapp.exe", "logonui.exe", "searchhost.exe", "shellexperiencehost.exe", "dwm.exe"):
            return None

        title_clean = _scrub_murmur_text(fg_sum)[:64]
        app_label = title_clean if title_clean else _scrub_murmur_text(stem)[:48]
        if not app_label:
            return None

        node_lbl = self._node_label(nid, lang)
        gpu_u = info.get("gpu_util_pct")
        gpu_val = float(gpu_u) if isinstance(gpu_u, (int, float)) else 0.0

        matched_dev: tuple[str, str] | None = None
        for exe_tokens, g_fb, ja_desc, en_desc in _APP_GENRE_HINTS:
            if any(tok in exe_l for tok in exe_tokens):
                matched_dev = (g_fb, ja_desc if lang == "ja" else en_desc)
                break
        is_browser = _is_browser_exe(exe_l)

        if matched_dev is not None:
            genre, dev_desc = matched_dev
            act_ja = f"{node_lbl}で{dev_desc}（{app_label}）"
            act_en = f"{dev_desc} ({app_label}) on {node_lbl}"
            if local_coding:
                target = f"{nid}+notebook"
                txt = (
                    f"今{node_lbl}で{dev_desc}（{app_label}）を開きながら、ノートPCで{local_act}を進めているんですね！"
                    if lang == "ja"
                    else f"Working on {dev_desc} ({app_label}) on {node_lbl} while doing {local_act} on Notebook!"
                )
                return target, genre, (act_ja if lang == "ja" else act_en), txt
            txt = (
                f"今{node_lbl}で{dev_desc}（{app_label}）を進めているんですね！"
                if lang == "ja"
                else f"Looks like you're doing {dev_desc} ({app_label}) on {node_lbl}!"
            )
            return nid, genre, (act_ja if lang == "ja" else act_en), txt

        if is_browser:
            act = f"{node_lbl}ブラウジング（{app_label}）" if lang == "ja" else f"{node_lbl} browsing ({app_label})"
            txt = (
                f"今{node_lbl}のブラウザで『{app_label}』を見ているんですね！"
                if lang == "ja"
                else f"Browsing '{app_label}' on {node_lbl}!"
            )
            return nid, "general", act, txt

        # Non-dev/non-browser foreground app -> game or multimedia app!
        is_likely_game = gpu_val >= 25.0 or not any(s in exe_l for s in ("discord", "slack", "spotify", "obs64", "vlc"))
        genre = "gamedev_3d" if is_likely_game else "general"
        if local_coding:
            target = f"{nid}+notebook"
            act = f"{node_lbl}『{app_label}』 & ノートPC{local_act}" if lang == "ja" else f"{node_lbl} '{app_label}' & Notebook {local_act}"
            txt = (
                f"今{node_lbl}で『{app_label}』を起動しながら、ノートPCで{local_act}を進めているんですね！"
                if lang == "ja"
                else f"Running '{app_label}' on {node_lbl} while doing {local_act} on Notebook!"
            )
            return target, (local_genre if local_genre != "general" else genre), act, txt

        verb_ja = "プレイ中（起動中）" if is_likely_game else "起動中"
        act = f"{node_lbl}で『{app_label}』を{verb_ja}" if lang == "ja" else f"Playing/using '{app_label}' on {node_lbl}"
        txt = (
            f"今{node_lbl}で『{app_label}』を{verb_ja}なんですね！"
            if lang == "ja"
            else f"Looks like you're playing '{app_label}' on {node_lbl}!"
        )
        return nid, genre, act, txt

    def evaluate_activity_transition(
        self,
        *,
        probe_snapshot: Any = None,
        active_project: str | None = None,
        focus_state: str = "MICRO_PAUSE",
        force: bool = False,
    ) -> dict[str, Any] | None:
        """Observe local + multi-PC state and emit a sanitized text-only murmur on meaningful change."""
        mode = getattr(self.policy, "presence_mode", "")
        if mode != "murmur_observer" and not force:
            return None

        exe = str(getattr(probe_snapshot, "foreground_exe", "") or "").strip()
        title = str(getattr(probe_snapshot, "foreground_title", "") or "").strip()
        raw_idle = getattr(probe_snapshot, "idle_sec", None)
        idle_sec = float(raw_idle) if isinstance(raw_idle, (int, float)) else None
        raw_vel = getattr(probe_snapshot, "typing_velocity", 0.0)
        typing_vel = float(raw_vel) if isinstance(raw_vel, (int, float)) else 0.0

        # Privacy Gate: 0 murmurs while password managers, private browsing, or auth/payment windows are active!
        if self.privacy is not None:
            decision = self.privacy.check_window(exe, title)
            if getattr(decision, "blocked", False):
                return None

        lang = self._lang()
        now_mono = time.monotonic()

        mesh_nodes: dict[str, dict[str, Any]] = {}
        if self.multi_pc_mesh is not None and hasattr(self.multi_pc_mesh, "get_status"):
            try:
                mesh_snap = self.multi_pc_mesh.get_status(refresh=False)
                if isinstance(mesh_snap, dict) and isinstance(mesh_snap.get("nodes"), dict):
                    mesh_nodes = mesh_snap["nodes"]
            except Exception:
                mesh_nodes = {}

        local_genre, local_act, local_direct_murmur = self._infer_local_activity(
            exe,
            title,
            active_project,
            lang,
            idle_sec=idle_sec,
            typing_velocity=typing_vel,
        )
        local_coding = bool(active_project) or any(
            tok in exe.lower()
            for tok in ("code", "cursor", "devenv", "rider", "pycharm", "powershell", "wt", "blender", "godot", "antigravity")
        ) or ("antigravity" in title.lower())

        # Inspect remote node transitions
        pc_target = "notebook"
        inferred_genre = local_genre
        inferred_activity = local_act
        murmur_text = ""
        significant_transition = False

        with self._lock:
            prev_states = dict(self._prev_node_states)

        remote_candidates = [
            (nid, info)
            for nid, info in sorted(mesh_nodes.items())
            if nid not in ("notebook", "local", "laptop") and isinstance(info, dict)
        ]

        # Update tracked node states
        next_node_states: dict[str, str] = {}
        for nid, info in remote_candidates:
            st = str(info.get("activity_state") or ("online" if info.get("online") else "offline"))
            next_node_states[nid] = st

        # Priority 1: Remote node transitioned heavy_game_or_compute -> idle/active
        for nid, info in remote_candidates:
            cur_st = next_node_states.get(nid, "offline")
            prev_st = prev_states.get(nid, "")
            if prev_st == "heavy_game_or_compute" and cur_st in ("idle", "active"):
                significant_transition = True
                pc_target = nid
                inferred_genre = "system_ops"
                node_lbl = self._node_label(nid, lang)
                if lang == "ja":
                    inferred_activity = f"{node_lbl}のGPU負荷落ち着き・SSH学習再開"
                    murmur_text = f"{node_lbl}のGPU負荷が落ち着いたみたい。読み取り専用のSSH学習をそっと再開するね。"
                else:
                    inferred_activity = f"{node_lbl} GPU load settled; resuming SSH study"
                    murmur_text = f"GPU load on {node_lbl} has settled. Quietly resuming read-only SSH study."
                break

        # Priority 1.5: Remote node has active foreground app/game from `reverie-satellite`
        if not murmur_text:
            for nid, info in remote_candidates:
                sat_obs = self._infer_remote_satellite_activity(
                    nid, info, lang, local_coding, local_genre, local_act
                )
                if sat_obs is not None:
                    pc_target, inferred_genre, inferred_activity, murmur_text = sat_obs
                    break

        # Priority 2: Remote node running heavy GPU/CPU compute (especially while Notebook is active)
        if not murmur_text:
            for nid, info in remote_candidates:
                if not info.get("online"):
                    continue
                cur_st = next_node_states.get(nid, "")
                gpu_u = info.get("gpu_util_pct")
                is_heavy = cur_st == "heavy_game_or_compute" or (
                    isinstance(gpu_u, (int, float)) and float(gpu_u) >= 75.0
                )
                if is_heavy:
                    prev_st = prev_states.get(nid, "")
                    if prev_st != "heavy_game_or_compute":
                        significant_transition = True
                    node_lbl = self._node_label(nid, lang)
                    gpu_str = f" ({float(gpu_u):.0f}%)" if isinstance(gpu_u, (int, float)) else ""
                    deferring = bool(info.get("busy_defer_ssh", False))
                    if local_coding:
                        pc_target = f"{nid}+notebook"
                        inferred_genre = local_genre if local_genre != "general" else "ai_llm"
                        if lang == "ja":
                            inferred_activity = f"{node_lbl}高負荷GPU処理 & ノートPC{local_act}"
                            murmur_text = (
                                f"今{node_lbl}で高負荷なGPU処理{gpu_str}を回しながら、"
                                f"ノートPCで{local_act}を進めているんですね！"
                            )
                        else:
                            inferred_activity = f"{node_lbl} heavy GPU compute & Notebook {local_act}"
                            murmur_text = (
                                f"Running heavy GPU workload{gpu_str} on {node_lbl} "
                                f"while doing {local_act} on Notebook!"
                            )
                    else:
                        pc_target = nid
                        inferred_genre = "ai_llm"
                        if lang == "ja":
                            inferred_activity = f"{node_lbl}高負荷GPU処理{gpu_str}"
                            tail_ja = (
                                "SSH学習はそっと待機しておくね。"
                                if deferring
                                else "負荷に影響しない範囲で読み取り学習もそっと続けているよ。"
                            )
                            murmur_text = f"今{node_lbl}で高負荷なGPU処理{gpu_str}が動いているみたい。{tail_ja}"
                        else:
                            inferred_activity = f"{node_lbl} heavy GPU compute{gpu_str}"
                            tail_en = (
                                "Deferring SSH study until it finishes."
                                if deferring
                                else "Continuing lightweight read-only study in the background."
                            )
                            murmur_text = f"Detected heavy GPU load{gpu_str} on {node_lbl}. {tail_en}"
                    break

        # Priority 3: Local notebook activity observation
        if not murmur_text:
            node_lbl = self._node_label("notebook", lang)
            if local_direct_murmur:
                murmur_text = local_direct_murmur
            elif lang == "ja":
                if active_project:
                    clean_proj = _scrub_murmur_text(active_project)
                    genre_lbl = get_genre_label(inferred_genre, lang)
                    if inferred_genre != "general":
                        murmur_text = f"今{node_lbl}で {genre_lbl}（{clean_proj}）の{local_act}を進めているんですね！"
                    else:
                        murmur_text = f"今{node_lbl}で {clean_proj} の{local_act}を進めているんですね！"
                elif inferred_genre != "general":
                    genre_lbl = get_genre_label(inferred_genre, lang)
                    murmur_text = f"今{node_lbl}で {genre_lbl} の{local_act}を進めているんですね！"
                elif local_act and local_act != "作業" and node_lbl not in local_act:
                    murmur_text = f"今{node_lbl}で{local_act}を進めているんですね。"
                else:
                    murmur_text = f"今{node_lbl}で作業を進めているんですね。"
            else:
                if active_project:
                    clean_proj = _scrub_murmur_text(active_project)
                    genre_lbl = get_genre_label(inferred_genre, lang)
                    if inferred_genre != "general":
                        murmur_text = f"Looks like you're working on {genre_lbl} ({clean_proj}) on {node_lbl}!"
                    else:
                        murmur_text = f"Looks like you're working on {clean_proj} on {node_lbl}!"
                elif inferred_genre != "general":
                    genre_lbl = get_genre_label(inferred_genre, lang)
                    murmur_text = f"Looks like you're focusing on {genre_lbl} ({local_act}) on {node_lbl}!"
                elif local_act and local_act != "working" and node_lbl.lower() not in local_act.lower():
                    murmur_text = f"Looks like you're {local_act} on {node_lbl}."
                else:
                    murmur_text = f"Working on {node_lbl}."

        sig = (pc_target, inferred_activity)
        with self._lock:
            self._prev_node_states.update(next_node_states)
            if not force and not significant_transition:
                if self._last_activity_sig == sig:
                    return None
                if self._last_activity_mono > 0.0 and (now_mono - self._last_activity_mono) < self.min_activity_interval_sec:
                    return None
            self._last_activity_sig = sig
            self._last_activity_mono = now_mono

        return self._emit_record(
            kind="activity_observation",
            pc_target=pc_target,
            inferred_genre=inferred_genre,
            inferred_activity=inferred_activity,
            murmur_text=murmur_text,
        )

    # ------------------------------------------------------------------
    # Confirmation & Correction Learning Loop
    # ------------------------------------------------------------------

    def record_feedback(
        self,
        *,
        murmur_id: str | None = None,
        verdict: str,
        corrected_activity: str = "",
        corrected_genre: str = "",
    ) -> dict[str, Any]:
        """Record user confirmation/correction/dismissal for an activity murmur and refresh preferences."""
        v = str(verdict or "").strip().lower()
        if v not in ("confirm", "correct", "dismiss"):
            raise ValueError(f"Invalid verdict {verdict!r}; expected one of ('confirm', 'correct', 'dismiss').")

        if self._is_storage_frozen():
            return {
                "status": "frozen_disk_floor",
                "storage_freeze_active": True,
                "bytes_written": 0,
            }

        target: dict[str, Any] | None = None
        if murmur_id and str(murmur_id).strip():
            target = self.db.get_activity_murmur(str(murmur_id).strip())
        if target is None:
            target = self.db.get_latest_activity_murmur(kind="activity_observation")
        if target is None:
            target = self.db.get_latest_activity_murmur()

        clean_corr = _scrub_murmur_text(corrected_activity)[:160] if corrected_activity else ""
        eff_genre = str(corrected_genre or "").strip().lower()
        if eff_genre and eff_genre not in CANONICAL_GENRES:
            eff_genre = ""
        if not eff_genre and clean_corr:
            eff_genre, _ = classify_corpus_item("activity.txt", clean_corr)

        if target is None:
            if v == "correct" and clean_corr:
                target = self.db.insert_activity_murmur(
                    murmur_id=f"mrm_{uuid.uuid4().hex[:10]}",
                    kind="activity_observation",
                    pc_target="notebook",
                    inferred_genre=eff_genre or "general",
                    inferred_activity=clean_corr,
                    murmur_text=clean_corr,
                )
            else:
                return {"status": "not_found", "error": "no_murmur_found"}

        updated = self.db.update_activity_murmur_feedback(
            murmur_id=str(target["murmur_id"]),
            feedback_verdict=v,
            corrected_activity=clean_corr,
            corrected_genre=eff_genre,
        )
        if updated is None:
            return {"status": "not_found", "error": "murmur_not_found"}

        learned_activity = clean_corr or str(updated.get("inferred_activity") or "")
        learned_genre = str(updated.get("inferred_genre") or "general")

        if v in ("confirm", "correct") and learned_activity:
            pc_t = str(updated.get("pc_target") or "notebook")
            self.db.record_or_extend_episode(
                app_exe=f"pc:{pc_t}",
                window_title=learned_activity[:120],
                active_project=learned_genre,
                focus_state="MICRO_PAUSE",
                delta_sec=0.0,
                summary=_scrub_murmur_text(f"[{pc_t}] {learned_activity} ({learned_genre})"),
                source_kind="murmur_confirmed",
            )
            if self.preference_profiler is not None:
                try:
                    self.preference_profiler.refresh_profile(crystallize_mod=False)
                except Exception:
                    pass

        if self.event_bus is not None:
            self.event_bus.publish(
                "murmur_feedback_recorded",
                {
                    "murmur_id": updated["murmur_id"],
                    "verdict": v,
                    "learned_activity": learned_activity,
                    "learned_genre": learned_genre,
                    "pc_target": updated.get("pc_target", "notebook"),
                },
            )
        return {
            "status": "ok",
            "verdict": v,
            "murmur": updated,
            "learned_activity": learned_activity,
            "learned_genre": learned_genre,
        }

    def recent_murmurs(self, limit: int = 20, kind: str | None = None) -> list[dict[str, Any]]:
        """Return recent murmurs from DB (or in-memory fallback when DB empty during freeze)."""
        lim = max(1, min(100, int(limit)))
        rows = self.db.list_recent_activity_murmurs(limit=lim, kind=kind) if self.db is not None else []
        if rows:
            return rows
        with self._lock:
            items = list(reversed(self._recent_mem))
        if kind:
            items = [i for i in items if i.get("kind") == kind]
        return items[:lim]

    def has_recent_observation(self, within_sec: float = 600.0) -> bool:
        """Return True if an `activity_observation` murmur was emitted within `within_sec`."""
        now = time.time()
        with self._lock:
            if self._last_observation_ts > 0.0 and (now - self._last_observation_ts) <= within_sec:
                return True
        if self.db is not None:
            latest = self.db.get_latest_activity_murmur(kind="activity_observation")
            if latest is not None and (now - float(latest.get("created_at", 0.0))) <= within_sec:
                return True
        return False


__all__ = [
    "AmbientMurmurEngine",
    "parse_murmur_feedback_instruction",
]
