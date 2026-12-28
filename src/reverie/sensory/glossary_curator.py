"""用語集キュレーター (Track 1-C)。

口頭/チャット指示や画面上の `English Term（訳語）` から用語を engram 辞書へ登録し、
スコープ単位で純粋データ `.aimod` として `runtime/managed_mods/` 配下へ結晶化する。

- ユーザー自作の既存エントリ (notes に `authored_by:reverie-core` が無いもの) は上書きしない。
- `.aimod` は純粋データのみ。`reverie_meta.json` に `authored_by="reverie-core"` を刻印する。
依存は Python 標準ライブラリのみ。
"""

from __future__ import annotations

import inspect
import json
import re
import threading
import time
from pathlib import Path
from typing import Any, Callable

__all__ = ["parse_glossary_instruction", "GlossaryCurator", "AUTHORED_NOTE"]

AUTHORED_NOTE = "authored_by:reverie-core"
_MAX_TERM_LEN = 200
_MAX_PROPOSALS = 20

# ---------------------------------------------------------------------------
# 指示パース
# ---------------------------------------------------------------------------

_OPEN_Q = "「『\"“‘'"
_CLOSE_Q = "」』\"”’'"
_SCOPE_SUFFIX = re.compile(r"\s*[(（]\s*(?:scope|スコープ)\s*[:=：＝]\s*([A-Za-z0-9_.\-]{1,64})\s*[)）]\s*$", re.I)

_JP_QUOTED = re.compile(
    rf"^\s*(?P<src>.+?)\s*[はを]\s*[{_OPEN_Q}](?P<tgt>[^{_CLOSE_Q}]+)[{_CLOSE_Q}]\s*(?:と|に)\s*(?:訳|翻訳|登録|して|覚え)"
)
_JP_REGISTER = re.compile(
    r"^\s*(?:用語登録|用語追加|用語集登録|glossary(?:\s+add)?)\s*[:：]?\s*(?P<src>.+?)\s*(?:->|=>|→|＝|=)\s*(?P<tgt>.+?)\s*$",
    re.I,
)
_EN_QUOTED = re.compile(
    rf"^\s*translate\s+[{_OPEN_Q}](?P<src>[^{_CLOSE_Q}]+)[{_CLOSE_Q}]\s+(?:as|to|into)\s+[{_OPEN_Q}](?P<tgt>[^{_CLOSE_Q}]+)[{_CLOSE_Q}]\s*[.。!！]*\s*$",
    re.I,
)
_EN_UNQUOTED = re.compile(r"^\s*translate\s+(?P<src>.+?)\s+as\s+(?P<tgt>.+?)\s*[.。!！]*\s*$", re.I)


def _clean_term(s: str) -> str:
    return s.strip().strip(_OPEN_Q + _CLOSE_Q).strip()


def parse_glossary_instruction(text: str) -> dict[str, Any] | None:
    """用語登録指示を解析する。該当しなければ None。"""
    if not isinstance(text, str) or not text.strip():
        return None
    body = text.strip()
    scope = "global"
    m_scope = _SCOPE_SUFFIX.search(body)
    if m_scope:
        scope = m_scope.group(1)
        body = body[: m_scope.start()]
    for pat in (_JP_QUOTED, _EN_QUOTED, _JP_REGISTER, _EN_UNQUOTED):
        m = pat.match(body)
        if not m:
            continue
        src = _clean_term(m.group("src"))
        tgt = _clean_term(m.group("tgt"))
        if not src or not tgt or len(src) > _MAX_TERM_LEN or len(tgt) > _MAX_TERM_LEN:
            continue
        if src.lower() == tgt.lower():
            continue
        return {"source_term": src, "target_term": tgt, "direction": "both", "scope": scope}
    return None


# ---------------------------------------------------------------------------
# 本文からの対訳ペア抽出
# ---------------------------------------------------------------------------

_CJK = r"\u3040-\u30ff\u3400-\u9fff"
_EN_TERM = r"([A-Z][A-Za-z0-9'\-]*(?:[ \t]+[A-Z][A-Za-z0-9'\-]*){0,4})"
_PAREN_PAIR = re.compile(_EN_TERM + r"[ \t]*[（(][ \t]*([^()（）\n]{1,40}?)[ \t]*[）)]")
_ARROW_PAIR = re.compile(_EN_TERM + r"[ \t]*(?:->|=>|→|＝|=)[ \t]*([^\n,，。;；、]{1,40})")
_HAS_CJK = re.compile(f"[{_CJK}]")


def _extract_pairs(text: str) -> list[tuple[str, str]]:
    pairs: list[tuple[str, str]] = []
    seen: set[str] = set()
    for pat in (_PAREN_PAIR, _ARROW_PAIR):
        for m in pat.finditer(text):
            src, tgt = m.group(1).strip(), m.group(2).strip()
            if not tgt or not _HAS_CJK.search(tgt) or len(src) > _MAX_TERM_LEN:
                continue
            key = src.lower()
            if key in seen:
                continue
            seen.add(key)
            pairs.append((src, tgt))
    return pairs


# ---------------------------------------------------------------------------
# 内部ヘルパー
# ---------------------------------------------------------------------------

def _call_flex(fn: Callable[..., Any], *args: Any, **kwargs: Any) -> Any:
    try:
        params = inspect.signature(fn).parameters
    except (TypeError, ValueError):
        return fn(*args, **kwargs)
    if any(p.kind is inspect.Parameter.VAR_KEYWORD for p in params.values()):
        return fn(*args, **kwargs)
    return fn(*args, **{k: v for k, v in kwargs.items() if k in params})


def _normalize_entries(resp: Any) -> list[dict[str, Any]]:
    if isinstance(resp, list):
        return [e for e in resp if isinstance(e, dict)]
    if isinstance(resp, dict):
        for key in ("entries", "terms", "glossary", "items"):
            v = resp.get(key)
            if isinstance(v, list):
                return [e for e in v if isinstance(e, dict)]
    return []


def _slugify_scope(scope: str) -> str:
    return re.sub(r"[^a-z0-9_]+", "_", scope.lower()).strip("_") or "global"


def _is_within(child: Path, parent: Path) -> bool:
    try:
        child.resolve().relative_to(parent.resolve())
        return True
    except (ValueError, OSError):
        return False


# ---------------------------------------------------------------------------
# GlossaryCurator
# ---------------------------------------------------------------------------

class GlossaryCurator:
    """engram 用語集の安全な追記と、スコープ別 `.aimod` 結晶化。"""

    def __init__(self, engram: Any, governor: Any, managed_mods_dir: Path, db: Any = None) -> None:
        self.engram = engram
        self.governor = governor
        self.managed_mods_dir = Path(managed_mods_dir)
        self.db = db
        self._lock = threading.Lock()
        self._scopes: set[str] = set()
        self._local_terms: dict[str, dict[str, dict[str, Any]]] = {}

    # -- 登録 ------------------------------------------------------------
    def _existing_entry(self, source_term: str, scope: str) -> dict[str, Any] | None:
        try:
            entries = _normalize_entries(self.engram.list_glossary(scope=scope))
        except Exception:
            return None
        key = source_term.lower()
        for e in entries:
            if str(e.get("source_term", "")).lower() == key:
                return e
        return None

    def upsert_term(
        self,
        source_term: str,
        target_term: str,
        scope: str = "global",
        direction: str = "both",
        priority: int = 100,
        force_user_override: bool = False,
    ) -> dict[str, Any]:
        source_term = (source_term or "").strip()
        target_term = (target_term or "").strip()
        if not source_term or not target_term:
            return {"status": "invalid", "protected": False, "source_term": source_term}
        if len(source_term) > _MAX_TERM_LEN or len(target_term) > _MAX_TERM_LEN:
            return {"status": "invalid", "reason": "term_too_long", "protected": False, "source_term": source_term}

        existing = self._existing_entry(source_term, scope)
        if (
            existing is not None
            and AUTHORED_NOTE not in (existing.get("notes") or "")
            and not force_user_override
        ):
            return {
                "status": "skipped_user_protected",
                "protected": True,
                "source_term": source_term,
                "existing_target": existing.get("target_term"),
            }

        entry = {
            "source_term": source_term,
            "target_term": target_term,
            "direction": direction,
            "scope": scope,
            "priority": priority,
            "notes": AUTHORED_NOTE,
        }
        try:
            resp = self.engram.upsert_glossary(entry)
            if isinstance(resp, dict) and (
                resp.get("offline_degraded")
                or str(resp.get("status", "")).lower() in ("offline_degraded", "error", "failed")
            ):
                status = "offline_degraded"
            else:
                status = "ok"
        except Exception as exc:
            resp = {"error": f"{type(exc).__name__}: {exc}"}
            status = "offline_degraded"
        with self._lock:
            self._scopes.add(scope)
            self._local_terms.setdefault(scope, {})[source_term.lower()] = dict(entry)
        return {
            "status": status,
            "protected": False,
            "source_term": source_term,
            "target_term": target_term,
            "scope": scope,
            "response": resp,
        }

    def extract_and_propose_from_text(self, text: str, scope: str = "global") -> list[dict[str, Any]]:
        if not isinstance(text, str) or not text:
            return []
        results: list[dict[str, Any]] = []
        for src, tgt in _extract_pairs(text)[:_MAX_PROPOSALS]:
            results.append(self.upsert_term(src, tgt, scope=scope, force_user_override=False))
        return results

    def list_terms(self, scope: str | None = None) -> dict[str, Any]:
        try:
            raw = self.engram.list_glossary(scope=scope) if scope else self.engram.list_glossary()
            if isinstance(raw, dict) and (
                raw.get("offline_degraded")
                or str(raw.get("status", "")).lower() in ("offline_degraded", "error", "failed")
            ):
                raise ConnectionError(str(raw.get("error") or "engram_offline"))
            return {"status": "ok", "scope": scope, "entries": _normalize_entries(raw)}
        except Exception as exc:
            with self._lock:
                scopes = [scope] if scope else sorted(self._local_terms)
                entries = [dict(e) for s in scopes for e in self._local_terms.get(s, {}).values()]
            return {
                "status": "offline_degraded",
                "scope": scope,
                "entries": entries,
                "error": f"{type(exc).__name__}: {exc}",
            }

    # -- .aimod 結晶化 ---------------------------------------------------
    def _write_fallback_aimod(self, mod_id: str, scope: str) -> Path:
        out = self.managed_mods_dir / f"{mod_id}.aimod"
        if hasattr(self.governor, "assert_path_in_vault"):
            out = self.governor.assert_path_in_vault(out)
        out.mkdir(parents=True, exist_ok=True)
        entries = _normalize_entries(self.list_terms(scope).get("entries"))
        manifest = {
            "id": mod_id,
            "display_name": f"Reverie Glossary ({scope})",
            "kind": "glossary",
            "version": "1.0.0",
            "scope": scope,
            "created_at": time.time(),
        }
        with (out / "aimod.json").open("w", encoding="utf-8", newline="") as f:
            json.dump(manifest, f, ensure_ascii=False, indent=2)
        with (out / "glossary.json").open("w", encoding="utf-8", newline="") as f:
            json.dump({"scope": scope, "entries": entries}, f, ensure_ascii=False, indent=2)
        return out

    def _stamp_meta(self, out_path: Path, mod_id: str, scope: str) -> None:
        self.governor.write_reverie_meta(
            mod_dir=out_path,
            mod_id=mod_id,
            lifecycle_tier="glossary_memory",
        )

    def _verify_pure(self, out_path: Path) -> bool:
        try:
            result = self.governor.verify_pure_data_directory(out_path)
        except Exception:
            return False
        if isinstance(result, tuple) and result:
            result = result[0]
        if isinstance(result, list):  # 違反リスト形式: 空なら純粋データ
            return not result
        if isinstance(result, dict):
            return bool(result.get("ok", result.get("pure", result.get("is_pure", True))))
        return result is None or bool(result)

    def _record_audit(self, **fields: Any) -> None:
        if self.db is None:
            return
        for name in ("record_mod_audit", "record_audit", "log_audit", "record_event"):
            fn = getattr(self.db, name, None)
            if callable(fn):
                try:
                    _call_flex(fn, **fields)
                except Exception:
                    pass
                return

    def export_scope_to_aimod(self, scope: str, mount: bool = False) -> dict[str, Any]:
        scope_slug = re.sub(r"[^a-z0-9_]+", "_", scope.lower()).strip("_") or "global"
        mod_id = f"reverie.glossary.{scope_slug}"
        self.managed_mods_dir.mkdir(parents=True, exist_ok=True)

        target_mod_dir = self.managed_mods_dir / f"{mod_id}.aimod"
        out_path: Path | None = None
        source = "engram"
        engram_error = ""
        try:
            resp = self.engram.export_glossary_aimod(
                scope=scope,
                mod_id=mod_id,
                display_name=f"Reverie Glossary ({scope})",
                out_dir=str(target_mod_dir),
                register_to_shelf=True,
                mount=mount,
            )
            if isinstance(resp, dict) and not resp.get("offline_degraded") and str(resp.get("status", "")).lower() not in ("offline_degraded", "error", "failed"):
                raw = resp.get("out_path") or resp.get("path")
                if raw:
                    cand = Path(str(raw))
                    # engram が返したパスでも managed_mods 配下のディレクトリのみ刻印対象とする
                    if cand.is_dir() and _is_within(cand, self.managed_mods_dir):
                        out_path = cand
            elif isinstance(resp, dict) and resp.get("error"):
                engram_error = str(resp.get("error"))
        except Exception as exc:
            engram_error = f"{type(exc).__name__}: {exc}"

        if out_path is None:
            source = "fallback_pure_data"
            out_path = self._write_fallback_aimod(mod_id, scope)

        self._stamp_meta(out_path, mod_id, scope)
        pure = self._verify_pure(out_path)
        status = "ok" if pure else "rejected_impure"
        result = {
            "status": status,
            "mod_id": mod_id,
            "scope": scope,
            "out_path": str(out_path),
            "source": source,
            "mounted": bool(mount and source == "engram" and pure),
            "pure_data": pure,
        }
        if engram_error:
            result["engram_error"] = engram_error
        self._record_audit(
            action="glossary_export",
            mod_id=mod_id,
            scope=scope,
            path=str(out_path),
            status=status,
            authored_by="reverie-core",
        )
        return result

    def crystallize_scopes_to_aimod(self, scopes: list[str] | None = None) -> list[dict[str, Any]]:
        with self._lock:
            targets = list(scopes) if scopes else sorted(self._scopes)
        if not targets:
            targets = ["global"]
        return [self.export_scope_to_aimod(s) for s in targets]
