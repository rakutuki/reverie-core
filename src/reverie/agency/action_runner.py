"""承認トークン付き・ホワイトリスト限定・ロールバック可能な Level 2 アクションランナー。

- 許可アクションは `ALLOWED_ACTION_KINDS` の 5 種のみ（任意コマンド実行系の機構は一切持たない）。
- 実行前に必ず `propose_action` → ユーザー承認トークン → `approve_action` を経る（1 回限り・TTL 付き）。
- すべてのアクションは `action_audit_log`（EpisodesDB）に監査記録され、`rollback_action` で復元できる。
"""

from __future__ import annotations

import copy
import hmac
import inspect
import math
import os
import secrets
import shutil
import threading
import time
from pathlib import Path
from typing import Any

from reverie.memory.mod_governor import FORBIDDEN_EXTENSIONS
from reverie.senses.privacy_filter import scrub_sensitive_text


class ActionSecurityViolationError(PermissionError):
    """ホワイトリスト・承認トークン・パスジェイル境界に違反した場合の例外。"""


ALLOWED_ACTION_KINDS = frozenset(
    {
        "glossary_upsert",
        "apply_mod_profile",
        "save_research_note",
        "compact_managed_mods",
        "enqueue_background_task",
        "commitment_upsert",
        "commitment_complete",
    }
)

_MAX_TTL_SEC = 3600.0
_MAX_NOTE_BYTES = 512 * 1024
_MAX_TARGET_SUMMARY_CHARS = 500
_STALE_TOKEN_GRACE_SEC = 3600.0
_INVALID_NAME_CHARS = frozenset('<>"|?*')


def _call_flexible(func: Any, /, **kwargs: Any) -> Any:
    """シグネチャが受け付けるキーワード引数のみを渡して呼び出す。"""
    try:
        sig = inspect.signature(func)
    except (TypeError, ValueError):
        return func(**kwargs)
    params = sig.parameters
    if any(p.kind is inspect.Parameter.VAR_KEYWORD for p in params.values()):
        return func(**kwargs)
    return func(**{k: v for k, v in kwargs.items() if k in params})


def _scrub_json_value(value: Any) -> Any:
    """監査ログ保存用に、文字列値を再帰的に秘密情報スクラブする。"""
    if isinstance(value, str):
        return scrub_sensitive_text(value)
    if isinstance(value, dict):
        return {str(k): _scrub_json_value(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_scrub_json_value(v) for v in value]
    return value


def _extract_entries(listing: Any) -> list[dict[str, Any]]:
    if isinstance(listing, dict):
        for key in ("entries", "terms", "items", "glossary"):
            val = listing.get(key)
            if isinstance(val, list):
                return [e for e in val if isinstance(e, dict)]
        return []
    if isinstance(listing, (list, tuple)):
        return [e for e in listing if isinstance(e, dict)]
    return []


class ApprovedActionRunner:
    """承認済みアクションのみをホワイトリスト内で実行・監査・ロールバックする。"""

    def __init__(
        self,
        db: Any,
        runtime_dir: Path,
        governor: Any = None,
        glossary: Any = None,
        engram: Any = None,
        prewarmer: Any = None,
        dual_brain: Any = None,
        event_bus: Any = None,
    ) -> None:
        self.db = db
        self.governor = governor
        self.glossary = glossary
        self.engram = engram
        self.prewarmer = prewarmer
        self.dual_brain = dual_brain
        self.event_bus = event_bus
        self.notes_dir = Path(runtime_dir) / "notes"
        self.notes_trash_dir = self.notes_dir / ".trash"
        self.notes_dir.mkdir(parents=True, exist_ok=True)
        self.notes_trash_dir.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._rollback_lock = threading.RLock()
        self._tokens: dict[str, dict[str, Any]] = {}

    # --- イベント発行 ---

    def _emit(self, event: str, payload: dict[str, Any]) -> None:
        bus = self.event_bus
        if bus is None:
            return
        for name in ("publish", "emit", "broadcast", "publish_event"):
            fn = getattr(bus, name, None)
            if not callable(fn):
                continue
            try:
                fn(event, dict(payload))
            except TypeError:
                try:
                    fn({"type": event, **payload})
                except Exception:
                    pass
            except Exception:
                pass
            return

    # --- パスジェイル ---

    def _resolve_note_path(self, slug_or_name: str) -> Path:
        """ノート名を検証し、notes_dir 直下の .md パスへ解決する（それ以外は拒否）。"""
        if not isinstance(slug_or_name, str):
            raise ActionSecurityViolationError("note name must be a string")
        name = slug_or_name
        if not name or not name.strip():
            raise ActionSecurityViolationError("empty note name")
        if "\x00" in name:
            raise ActionSecurityViolationError("null byte in note name")
        if ".." in name or "/" in name or "\\" in name or ":" in name:
            raise ActionSecurityViolationError(f"path traversal rejected: {name!r}")
        if name.startswith("."):
            raise ActionSecurityViolationError(f"hidden note name rejected: {name!r}")
        if name != name.strip() or name.endswith("."):
            raise ActionSecurityViolationError(f"invalid note name: {name!r}")
        if any(ord(ch) < 32 or ch in _INVALID_NAME_CHARS for ch in name):
            raise ActionSecurityViolationError(f"invalid character in note name: {name!r}")

        suffix = Path(name).suffix.lower()
        if suffix in FORBIDDEN_EXTENSIONS:
            raise ActionSecurityViolationError(f"forbidden executable extension: {suffix!r}")
        if not suffix:
            name = f"{name}.md"
        elif suffix != ".md":
            raise ActionSecurityViolationError(f"only .md notes are allowed: {name!r}")

        notes_root = self.notes_dir.resolve(strict=False)
        trash_root = (notes_root / ".trash").resolve(strict=False)
        candidate = notes_root / name
        resolved = candidate.resolve(strict=False)
        if not resolved.is_relative_to(notes_root) or resolved == notes_root:
            raise ActionSecurityViolationError(f"note path escapes notes root: {name!r}")
        if resolved == trash_root or resolved.is_relative_to(trash_root):
            raise ActionSecurityViolationError(f"note path inside .trash rejected: {name!r}")
        if resolved.parent != notes_root:
            raise ActionSecurityViolationError(f"nested note path rejected: {name!r}")
        if candidate.is_symlink():
            target = candidate.resolve(strict=False)
            if not target.is_relative_to(notes_root) or target.is_relative_to(trash_root):
                raise ActionSecurityViolationError(f"symlink escapes notes root: {name!r}")
        return resolved

    def _assert_existing_note_in_jail(self, raw_path: str) -> Path:
        """ロールバック用：記録済み note_path が notes_dir 直下の .md であることを再検証する。"""
        if not isinstance(raw_path, str) or not raw_path or "\x00" in raw_path:
            raise ActionSecurityViolationError("invalid note_path in rollback record")
        notes_root = self.notes_dir.resolve(strict=False)
        trash_root = (notes_root / ".trash").resolve(strict=False)
        resolved = Path(raw_path).resolve(strict=False)
        if not resolved.is_relative_to(notes_root) or resolved == notes_root:
            raise ActionSecurityViolationError("rollback note_path escapes notes root")
        if resolved == trash_root or resolved.is_relative_to(trash_root):
            raise ActionSecurityViolationError("rollback note_path inside .trash rejected")
        if resolved.suffix.lower() != ".md" or resolved.suffix.lower() in FORBIDDEN_EXTENSIONS:
            raise ActionSecurityViolationError("rollback note_path is not a .md note")
        return resolved

    # --- 提案 ---

    def propose_action(
        self,
        action_kind: str,
        params: dict[str, Any] | None = None,
        target_summary: str = "",
        ttl_sec: float = 600.0,
    ) -> dict[str, Any]:
        if action_kind not in ALLOWED_ACTION_KINDS:
            raise ActionSecurityViolationError(f"Action kind {action_kind!r} is not in whitelist")

        if isinstance(ttl_sec, bool) or not isinstance(ttl_sec, (int, float)):
            raise ActionSecurityViolationError("ttl_sec must be a number")
        ttl = float(ttl_sec)
        if not math.isfinite(ttl) or ttl <= 0:
            raise ActionSecurityViolationError("ttl_sec must be a finite positive number")
        ttl = min(ttl, _MAX_TTL_SEC)

        if params is None:
            params = {}
        if not isinstance(params, dict):
            raise ActionSecurityViolationError("params must be a dict")

        if action_kind == "save_research_note":
            name = params.get("slug") or params.get("filename")
            if name:
                self._resolve_note_path(name)

        summary = str(target_summary or "")[:_MAX_TARGET_SUMMARY_CHARS]
        action_id = f"act_{secrets.token_hex(6)}"
        approval_token = secrets.token_urlsafe(24)
        now_mono = time.monotonic()
        stored_params = copy.deepcopy(params)

        with self._lock:
            stale = [
                aid
                for aid, r in self._tokens.items()
                if now_mono > float(r["expires_at_mono"]) + _STALE_TOKEN_GRACE_SEC
            ]
            for aid in stale:
                del self._tokens[aid]
            self._tokens[action_id] = {
                "token": approval_token,
                "expires_at_mono": now_mono + ttl,
                "used": False,
                "action_kind": action_kind,
                "params": stored_params,
                "target_summary": summary,
            }

        self.db.upsert_action_audit(
            action_id=action_id,
            action_kind=action_kind,
            status="proposed",
            target_summary=summary,
            params=_scrub_json_value(copy.deepcopy(params)),
            created_at=time.time(),
        )
        self._emit(
            "action_proposed",
            {
                "action_id": action_id,
                "action_kind": action_kind,
                "target_summary": summary,
                "approval_token": approval_token,
                "reversible": True,
            },
        )
        return {
            "action_id": action_id,
            "action_kind": action_kind,
            "approval_token": approval_token,
            "target_summary": summary,
            "params": copy.deepcopy(params),
            "reversible": True,
            "expires_in_sec": ttl,
            "status": "proposed",
        }

    # --- 承認・実行 ---

    def approve_action(
        self,
        action_id: str,
        approval_token: str,
        params: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        with self._lock:
            rec = self._tokens.get(action_id)
            if rec is None:
                if self.db.get_action_audit(action_id) is not None:
                    raise ActionSecurityViolationError(
                        "approval token already consumed or unavailable"
                    )
                raise KeyError(f"Unknown action_id: {action_id}")
            if rec["used"]:
                raise ActionSecurityViolationError("approval token already used")
            if not isinstance(approval_token, str) or not hmac.compare_digest(
                rec["token"].encode("utf-8"), approval_token.encode("utf-8")
            ):
                raise ActionSecurityViolationError("invalid approval token")
            if time.monotonic() > rec["expires_at_mono"]:
                raise ActionSecurityViolationError("approval token expired")
            if params is not None and params != rec["params"]:
                raise ActionSecurityViolationError("tampered action parameters")
            rec["used"] = True
            action_kind = str(rec["action_kind"])
            run_params = copy.deepcopy(rec["params"])
            summary = str(rec["target_summary"])

        try:
            rollback = self._run_handler(action_kind, action_id, run_params)
        except Exception as exc:
            try:
                self.db.upsert_action_audit(
                    action_id=action_id,
                    action_kind=action_kind,
                    status="failed",
                    target_summary=summary,
                    rollback={"error": scrub_sensitive_text(str(exc))},
                )
            except Exception:
                pass
            self._emit(
                "action_failed",
                {"action_id": action_id, "action_kind": action_kind, "error": type(exc).__name__},
            )
            raise

        executed_at = time.time()
        self.db.upsert_action_audit(
            action_id=action_id,
            action_kind=action_kind,
            status="executed",
            target_summary=summary,
            rollback=rollback,
            executed_at=executed_at,
        )
        self._emit(
            "action_executed",
            {
                "action_id": action_id,
                "action_kind": action_kind,
                "target_summary": summary,
                "reversible": True,
            },
        )
        return {
            "action_id": action_id,
            "action_kind": action_kind,
            "status": "executed",
            "target_summary": summary,
            "executed_at": executed_at,
            "rollback": copy.deepcopy(rollback),
            "reversible": True,
        }

    def _run_handler(
        self, action_kind: str, action_id: str, params: dict[str, Any]
    ) -> dict[str, Any]:
        if action_kind not in ALLOWED_ACTION_KINDS:
            raise ActionSecurityViolationError(f"Action kind {action_kind!r} is not in whitelist")
        if action_kind == "glossary_upsert":
            return self._do_glossary_upsert(params)
        if action_kind == "apply_mod_profile":
            return self._do_apply_mod_profile(params)
        if action_kind == "save_research_note":
            return self._do_save_research_note(action_id, params)
        if action_kind == "compact_managed_mods":
            return self._do_compact_managed_mods(params)
        if action_kind == "commitment_upsert":
            return self._do_commitment_upsert(action_id, params)
        if action_kind == "commitment_complete":
            return self._do_commitment_complete(params)
        return self._do_enqueue_background_task(params)

    def _do_glossary_upsert(self, params: dict[str, Any]) -> dict[str, Any]:
        if self.glossary is None:
            raise RuntimeError("glossary is not available")
        source_term = str(params.get("source_term") or "").strip()
        target_term = str(params.get("target_term") or "").strip()
        if not source_term or not target_term:
            raise ValueError("glossary_upsert requires source_term and target_term")
        scope = str(params.get("scope") or "general")

        previous: dict[str, Any] | None = None
        try:
            listing = self.glossary.list_terms(scope=scope)
        except TypeError:
            listing = self.glossary.list_terms()
        for entry in _extract_entries(listing):
            if str(entry.get("source_term")) == source_term and (
                entry.get("scope") in (None, scope)
            ):
                previous = copy.deepcopy(entry)
                break

        kwargs: dict[str, Any] = {k: v for k, v in params.items() if k not in ("force_user_override",)}
        kwargs.update(source_term=source_term, target_term=target_term, scope=scope)
        _call_flexible(self.glossary.upsert_term, **kwargs)
        return {
            "had_existing": previous is not None,
            "previous_entry": previous,
            "source_term": source_term,
            "scope": scope,
        }

    @staticmethod
    def _mount_result_ok(res: Any) -> bool:
        if not isinstance(res, dict):
            return True
        if res.get("offline_degraded") or res.get("ok") is False:
            return False
        if res.get("status") in ("error", "failed", "offline_degraded"):
            return False
        code = res.get("http_status")
        return not (isinstance(code, int) and code >= 400)

    def _do_apply_mod_profile(self, params: dict[str, Any]) -> dict[str, Any]:
        mounted_mod_id: str | None = None
        mod_path = params.get("mod_path")
        if mod_path:
            if self.governor is None or self.engram is None:
                raise RuntimeError("governor and engram are required to mount a mod")
            resolved = self.governor.assert_path_in_vault(Path(str(mod_path)))
            verify = getattr(self.governor, "verify_pure_data_directory", None)
            if callable(verify):
                verify(resolved)
            res = self.engram.mount_mod(str(resolved), activate=bool(params.get("activate", True)))
            if not self._mount_result_ok(res):
                raise RuntimeError(f"mod mount failed: {res}")
            found: Any = None
            if isinstance(res, dict):
                inner = res.get("mod")
                found = (
                    res.get("mod_id")
                    or res.get("id")
                    or (inner.get("mod_id") if isinstance(inner, dict) else None)
                )
            mounted_mod_id = str(found or params.get("mod_id") or Path(str(resolved)).stem)
        if params.get("normalize_two_slot_budget"):
            if self.prewarmer is None:
                raise RuntimeError("prewarmer is not available")
            self.prewarmer.ensure_two_slot_budget()
        return {"mounted_mod_id": mounted_mod_id}

    def _do_save_research_note(self, action_id: str, params: dict[str, Any]) -> dict[str, Any]:
        path = self._resolve_note_path(
            params.get("slug") or params.get("filename") or action_id
        )
        title = scrub_sensitive_text(str(params.get("title") or ""))
        content = scrub_sensitive_text(str(params.get("content") or ""))
        text = f"# {title}\n\n{content}\n" if title else f"{content}\n"
        if len(text.encode("utf-8")) > _MAX_NOTE_BYTES:
            raise ValueError("research note is too large")

        previous_backup = ""
        if path.exists():
            if path.is_dir():
                raise ActionSecurityViolationError("note path is a directory")
            backup = self._unique_trash_path(f"prev_{path.name}")
            shutil.copy2(str(path), str(backup))
            previous_backup = str(backup)

        tmp_path = path.parent / f".{path.name}.{secrets.token_hex(4)}.tmp"
        try:
            with tmp_path.open("w", encoding="utf-8", newline="\n") as fh:
                fh.write(text)
                fh.flush()
                os.fsync(fh.fileno())
            os.replace(tmp_path, path)
        finally:
            if tmp_path.exists():
                try:
                    tmp_path.unlink()
                except OSError:
                    pass
        rollback: dict[str, Any] = {"note_path": str(path), "filename": path.name}
        if previous_backup:
            rollback["previous_backup"] = previous_backup
        return rollback

    def _unique_trash_path(self, name: str) -> Path:
        ts = int(time.time())
        dest = self.notes_trash_dir / f"{ts}_{name}"
        suffix = 1
        while dest.exists():
            dest = self.notes_trash_dir / f"{ts}_{suffix}_{name}"
            suffix += 1
        return dest

    def _do_compact_managed_mods(self, params: dict[str, Any]) -> dict[str, Any]:
        if self.governor is None:
            raise RuntimeError("governor is not available")
        res = self.governor.execute_cleanup_plan(
            candidate_mod_ids=params.get("candidate_mod_ids"),
            compact_daily_journals=bool(params.get("compact_daily_journals", False)),
        )
        res = res if isinstance(res, dict) else {}
        return {"trash_entries": list(res.get("trash_entries") or [])}

    def _do_enqueue_background_task(self, params: dict[str, Any]) -> dict[str, Any]:
        if self.dual_brain is None:
            raise RuntimeError("dual_brain is not available")
        res = self.dual_brain.enqueue_job(
            query=str(params.get("query") or ""),
            job_kind=str(params.get("job_kind") or "deep_research"),
            active_project=params.get("active_project"),
            worker_tier=params.get("worker_tier"),
        )
        job_id = res.get("job_id") if isinstance(res, dict) else None
        if not job_id:
            raise RuntimeError(f"enqueue_job returned no job_id: {res}")
        return {"job_id": job_id}

    def _do_commitment_upsert(self, action_id: str, params: dict[str, Any]) -> dict[str, Any]:
        cid = str(params.get("commitment_id") or "").strip()
        existing = self.db.get_commitment(cid) if cid else None
        if existing is not None:
            updated = self.db.update_commitment_status(
                cid,
                title=params.get("title"),
                detail=params.get("detail"),
                priority=params.get("priority"),
                due_at=params.get("due_at"),
                remind_at=params.get("remind_at"),
                trigger_mode=params.get("trigger_mode"),
                project_tag=params.get("project_tag"),
                status=params.get("status"),
            )
            return {
                "commitment_id": cid,
                "had_existing": True,
                "previous": copy.deepcopy(existing),
                "current": copy.deepcopy(updated),
            }
        new_cid = cid or f"cmt_{secrets.token_hex(5)}"
        title = str(params.get("title") or "").strip()
        if not title:
            raise ValueError("commitment_upsert requires title")
        created = self.db.create_commitment(
            commitment_id=new_cid,
            title=title,
            detail=str(params.get("detail") or ""),
            status=str(params.get("status") or "open"),
            priority=str(params.get("priority") or "normal"),
            due_at=params.get("due_at"),
            remind_at=params.get("remind_at"),
            trigger_mode=str(params.get("trigger_mode") or "micro_pause"),
            project_tag=str(params.get("project_tag") or ""),
            source=str(params.get("source") or "action_runner"),
        )
        return {
            "commitment_id": new_cid,
            "had_existing": False,
            "previous": None,
            "current": copy.deepcopy(created),
        }

    def _do_commitment_complete(self, params: dict[str, Any]) -> dict[str, Any]:
        cid = str(params.get("commitment_id") or "").strip()
        if not cid:
            raise ValueError("commitment_complete requires commitment_id")
        existing = self.db.get_commitment(cid)
        if existing is None:
            raise KeyError(f"Unknown commitment_id: {cid}")
        now = time.time()
        updated = self.db.update_commitment_status(
            cid,
            status="done",
            completed_at=now,
        )
        return {
            "commitment_id": cid,
            "previous": copy.deepcopy(existing),
            "current": copy.deepcopy(updated),
        }

    # --- ロールバック ---

    def rollback_action(self, action_id: str) -> dict[str, Any]:
        with self._rollback_lock:
            audit = self.db.get_action_audit(action_id)
            if audit is None:
                raise KeyError(f"Unknown action_id: {action_id}")
            if audit.get("status") != "executed":
                raise ValueError("action is not in executed state")
            kind = str(audit["action_kind"])
            if kind not in ALLOWED_ACTION_KINDS:
                raise ActionSecurityViolationError(f"Action kind {kind!r} is not in whitelist")
            rollback = audit.get("rollback") or {}

            if kind == "glossary_upsert":
                summary = self._undo_glossary_upsert(rollback)
            elif kind == "apply_mod_profile":
                summary = self._undo_apply_mod_profile(rollback)
            elif kind == "save_research_note":
                summary = self._undo_save_research_note(rollback)
            elif kind == "compact_managed_mods":
                summary = self._undo_compact_managed_mods(rollback)
            elif kind == "commitment_upsert":
                summary = self._undo_commitment_upsert(rollback)
            elif kind == "commitment_complete":
                summary = self._undo_commitment_complete(rollback)
            else:
                summary = self._undo_enqueue_background_task(rollback)

            rolled_back_at = time.time()
            self.db.upsert_action_audit(
                action_id=action_id,
                action_kind=kind,
                status="rolled_back",
                rolled_back_at=rolled_back_at,
            )
            self._emit(
                "action_rolled_back",
                {"action_id": action_id, "action_kind": kind},
            )
            return {
                "action_id": action_id,
                "action_kind": kind,
                "status": "rolled_back",
                "rolled_back_at": rolled_back_at,
                "details": summary,
            }

    def _purge_local_term(self, source_term: str, scope: str) -> None:
        local = getattr(self.glossary, "_local_terms", None)
        if local is None:
            return
        try:
            if isinstance(local, dict):
                for key in list(local.keys()):
                    val = local[key]
                    if isinstance(key, tuple):
                        if source_term in key and (scope in key or len(key) < 2):
                            local.pop(key, None)
                    elif key == source_term:
                        local.pop(key, None)
                    elif key == scope and isinstance(val, dict):
                        val.pop(source_term, None)
                        val.pop(source_term.lower(), None)
                    elif key == scope and isinstance(val, list):
                        local[key] = [
                            e
                            for e in val
                            if not (isinstance(e, dict) and e.get("source_term") == source_term)
                        ]
            elif isinstance(local, list):
                local[:] = [
                    e
                    for e in local
                    if not (
                        isinstance(e, dict)
                        and e.get("source_term") == source_term
                        and e.get("scope") in (None, scope)
                    )
                ]
        except Exception:
            pass

    def _undo_glossary_upsert(self, rollback: dict[str, Any]) -> dict[str, Any]:
        if self.glossary is None:
            raise RuntimeError("glossary is not available")
        source_term = str(rollback.get("source_term") or "")
        scope = str(rollback.get("scope") or "general")
        if not source_term:
            raise ValueError("rollback record has no source_term")
        previous = rollback.get("previous_entry")
        if rollback.get("had_existing") and isinstance(previous, dict):
            kwargs = dict(previous)
            kwargs.setdefault("source_term", source_term)
            kwargs.setdefault("scope", scope)
            kwargs["force_user_override"] = True
            _call_flexible(self.glossary.upsert_term, **kwargs)
            return {"restored_previous": True, "source_term": source_term, "scope": scope}
        if self.engram is not None:
            self.engram.delete_glossary(source_term=source_term, scope=scope)
        self._purge_local_term(source_term, scope)
        return {"deleted": True, "source_term": source_term, "scope": scope}

    def _undo_apply_mod_profile(self, rollback: dict[str, Any]) -> dict[str, Any]:
        mod_id = rollback.get("mounted_mod_id")
        if not mod_id:
            return {"unmounted": False}
        if self.engram is None:
            raise RuntimeError("engram is not available")
        self.engram.unmount_mod(str(mod_id))
        return {"unmounted": True, "mod_id": str(mod_id)}

    def _undo_save_research_note(self, rollback: dict[str, Any]) -> dict[str, Any]:
        path = self._assert_existing_note_in_jail(str(rollback.get("note_path") or ""))
        result: dict[str, Any] = {"note_path": str(path), "trashed": False}
        if path.exists():
            if path.is_dir():
                raise ActionSecurityViolationError("note path is a directory")
            self.notes_trash_dir.mkdir(parents=True, exist_ok=True)
            dest = self.notes_trash_dir / f"{int(time.time())}_{path.name}"
            suffix = 1
            while dest.exists():
                dest = self.notes_trash_dir / f"{int(time.time())}_{suffix}_{path.name}"
                suffix += 1
            os.replace(path, dest)
            result.update(trashed=True, trash_path=str(dest))

        backup_raw = rollback.get("previous_backup")
        if backup_raw:
            trash_root = self.notes_trash_dir.resolve(strict=False)
            backup = Path(str(backup_raw)).resolve(strict=False)
            if backup.is_relative_to(trash_root) and backup != trash_root and backup.is_file():
                shutil.copy2(str(backup), str(path))
                result["restored_previous"] = True
        return result

    def _undo_compact_managed_mods(self, rollback: dict[str, Any]) -> dict[str, Any]:
        if self.governor is None:
            raise RuntimeError("governor is not available")
        restored: list[str] = []
        errors: list[dict[str, str]] = []
        for entry in list(rollback.get("trash_entries") or []):
            try:
                self.governor.restore_from_trash(entry)
                restored.append(str(entry))
            except Exception as exc:
                errors.append({"entry": str(entry), "error": scrub_sensitive_text(str(exc))})
        return {"restored_entries": restored, "errors": errors}

    def _undo_enqueue_background_task(self, rollback: dict[str, Any]) -> dict[str, Any]:
        job_id = rollback.get("job_id")
        if not job_id:
            raise ValueError("rollback record has no job_id")
        if self.dual_brain is None:
            raise RuntimeError("dual_brain is not available")
        res = self.dual_brain.cancel_job(job_id)
        return {"cancelled_job_id": job_id, "result": res if isinstance(res, dict) else None}

    def _undo_commitment_upsert(self, rollback: dict[str, Any]) -> dict[str, Any]:
        cid = str(rollback.get("commitment_id") or "").strip()
        if not cid:
            raise ValueError("rollback record has no commitment_id")
        prev = rollback.get("previous")
        if rollback.get("had_existing") and isinstance(prev, dict):
            self.db.update_commitment_status(
                cid,
                title=prev.get("title"),
                detail=prev.get("detail"),
                status=prev.get("status"),
                priority=prev.get("priority"),
                due_at=prev.get("due_at"),
                remind_at=prev.get("remind_at"),
                clear_remind_at=prev.get("remind_at") is None,
                trigger_mode=prev.get("trigger_mode"),
                project_tag=prev.get("project_tag"),
                completed_at=prev.get("completed_at"),
                clear_completed_at=prev.get("completed_at") is None,
            )
            return {"restored_previous": True, "commitment_id": cid}
        deleted = self.db.delete_commitment(cid)
        return {"deleted": bool(deleted), "commitment_id": cid}

    def _undo_commitment_complete(self, rollback: dict[str, Any]) -> dict[str, Any]:
        cid = str(rollback.get("commitment_id") or "").strip()
        if not cid:
            raise ValueError("rollback record has no commitment_id")
        prev = rollback.get("previous")
        if not isinstance(prev, dict):
            raise ValueError("rollback record has no previous commitment state")
        self.db.update_commitment_status(
            cid,
            status=str(prev.get("status") or "open"),
            completed_at=prev.get("completed_at"),
            clear_completed_at=prev.get("completed_at") is None,
            remind_at=prev.get("remind_at"),
            clear_remind_at=prev.get("remind_at") is None,
        )
        return {"restored_status": str(prev.get("status") or "open"), "commitment_id": cid}

    # --- 一覧 ---

    def list_actions(
        self, limit: int = 50, include_pending_tokens: bool = False
    ) -> list[dict[str, Any]]:
        audits = self.db.list_action_audits(limit=limit)
        now_mono = time.monotonic()
        out: list[dict[str, Any]] = []
        for audit in audits:
            item = dict(audit)
            item.pop("approval_token", None)
            status = str(item.get("status"))
            with self._lock:
                rec = self._tokens.get(str(item.get("action_id")))
                pending = (
                    status == "proposed"
                    and rec is not None
                    and not rec["used"]
                    and now_mono <= float(rec["expires_at_mono"])
                )
                token = rec["token"] if (pending and rec is not None) else None
                expires_in = (
                    max(0.0, float(rec["expires_at_mono"]) - now_mono)
                    if (pending and rec is not None)
                    else 0.0
                )
            item["can_approve"] = bool(pending)
            item["can_rollback"] = status == "executed"
            item["expires_in_sec"] = expires_in
            if include_pending_tokens and token is not None:
                item["approval_token"] = token
            out.append(item)
        return out


__all__ = [
    "ALLOWED_ACTION_KINDS",
    "ActionSecurityViolationError",
    "ApprovedActionRunner",
]
