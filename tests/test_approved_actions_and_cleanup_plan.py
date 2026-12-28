"""承認済みアクション（ホワイトリスト・トークン・パスジェイル・スクラブ・ロールバック）と
非破壊ストレージクリーンアップ計画の結合テスト。
"""

from __future__ import annotations

import json
import sys
import tempfile
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
for _path in (ROOT / "src", ROOT / "tests"):
    _path_str = str(_path)
    if _path_str not in sys.path:
        sys.path.insert(0, _path_str)

from _mock_engram_v05 import MockEngramV05Server
from reverie.config import ReverieConfig
from reverie.server.daemon import ReverieDaemon


def _http_json(
    method: str,
    url: str,
    payload: dict[str, Any] | None = None,
    timeout: float = 5.0,
) -> tuple[int, dict[str, Any], str]:
    """JSON API を呼び出し、(HTTP ステータス, パース済み辞書, 生テキスト) を返す。"""
    headers: dict[str, str] = {"Accept": "application/json"}
    data: bytes | None = None
    if payload is not None:
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        headers["Content-Type"] = "application/json; charset=utf-8"
    req = urllib.request.Request(url=url, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read().decode("utf-8", errors="replace")
            body = json.loads(raw) if raw else {}
            return int(resp.status), body if isinstance(body, dict) else {"data": body}, raw
    except urllib.error.HTTPError as exc:
        raw = exc.read().decode("utf-8", errors="replace")
        try:
            body = json.loads(raw) if raw else {}
        except json.JSONDecodeError:
            body = {"raw": raw}
        return int(exc.code), body if isinstance(body, dict) else {"data": body}, raw


def _create_reverie_mod(
    managed_mods_dir: Path,
    mod_id: str,
    lifecycle_tier: str,
    timestamp: float,
    importance_score: float,
    filename: str = "notes.md",
    content: str = "",
) -> Path:
    """テスト用の reverie-core 著純粋データ .aimod ディレクトリを作成する。"""
    mod_dir = managed_mods_dir / f"{mod_id}.aimod"
    mod_dir.mkdir(parents=True, exist_ok=True)
    body = content or (f"# {mod_id}\n" + ("memory-chunk-" * 40) + "\n")
    (mod_dir / filename).write_text(body, encoding="utf-8")
    (mod_dir / "aimod.json").write_text(
        json.dumps({"mod_id": mod_id, "display_name": mod_id}, ensure_ascii=False),
        encoding="utf-8",
    )
    meta = {
        "authored_by": "reverie-core",
        "mod_id": mod_id,
        "lifecycle_tier": lifecycle_tier,
        "source_episode_ids": [1],
        "importance_score": float(importance_score),
        "compacted_into": None,
        "created_at": float(timestamp),
        "updated_at": float(timestamp),
        "last_recalled_at": 0.0,
        "recall_hit_count": 0,
        "recall_count": 0,
    }
    (mod_dir / "reverie_meta.json").write_text(
        json.dumps(meta, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    return mod_dir


def _create_foreign_mod(managed_mods_dir: Path, mod_id: str) -> tuple[Path, str]:
    """reverie_meta.json を持たないユーザー自作（外部）Mod を作成する。"""
    mod_dir = managed_mods_dir / f"{mod_id}.aimod"
    mod_dir.mkdir(parents=True, exist_ok=True)
    (mod_dir / "aimod.json").write_text(
        json.dumps({"mod_id": mod_id, "display_name": "User Custom Mod"}, ensure_ascii=False),
        encoding="utf-8",
    )
    knowledge_text = "# User Custom Knowledge\nDo not touch.\n"
    (mod_dir / "knowledge.md").write_text(knowledge_text, encoding="utf-8")
    return mod_dir, knowledge_text


def test_action_security_whitelist_tokens_and_path_jail_403() -> None:
    """ホワイトリスト外アクション・パストラバーサル・不正/期限切れ/改ざん/リプレイトークンを 403 で拒否し、トークン漏えいを防ぐ。"""
    with tempfile.TemporaryDirectory() as tmp:
        runtime_dir = Path(tmp) / "runtime"
        with MockEngramV05Server() as mock_engram:
            cfg = ReverieConfig.from_runtime_dir(
                runtime_dir,
                engram_url=mock_engram.base_url,
                port=0,
            )
            with ReverieDaemon(
                cfg,
                enable_background_loop=False,
                enable_sse_relay=False,
            ) as daemon:
                base = daemon.base_url

                # 1. ホワイトリスト外 action_kind は 403
                for bad_kind in ("run_shell", "exec_powershell"):
                    code, body, _ = _http_json(
                        "POST",
                        f"{base}/v1/actions/propose",
                        {"action_kind": bad_kind, "params": {"cmd": "whoami"}},
                    )
                    assert code == 403, f"expected 403 for {bad_kind}, got {code}: {body}"
                    assert body.get("error") == "action_security_violation", body

                # 2. save_research_note のパストラバーサルは 403
                for bad_slug in ("../escape.md", "../../evil.ps1", "sub/dir.md"):
                    code, body, _ = _http_json(
                        "POST",
                        f"{base}/v1/actions/propose",
                        {
                            "action_kind": "save_research_note",
                            "params": {"slug": bad_slug, "content": "should be rejected"},
                        },
                    )
                    assert code == 403, f"expected 403 for slug={bad_slug!r}, got {code}: {body}"
                    assert body.get("error") == "action_security_violation", body
                assert not (runtime_dir / "escape.md").exists()
                assert not (runtime_dir / "notes" / "sub" / "dir.md").exists()

                # 3. 誤った承認トークンと期限切れトークンは 403
                code, ttl_prop, _ = _http_json(
                    "POST",
                    f"{base}/v1/actions/propose",
                    {
                        "action_kind": "glossary_upsert",
                        "params": {
                            "source_term": "ExpiredTerm",
                            "target_term": "期限切れ用語",
                            "scope": "global",
                        },
                        "target_summary": "ttl test",
                        "ttl_sec": 0.08,
                    },
                )
                assert code == 200, ttl_prop
                ttl_action_id = ttl_prop["action_id"]
                ttl_token = ttl_prop["approval_token"]

                code, body, _ = _http_json(
                    "POST",
                    f"{base}/v1/actions/approve",
                    {"action_id": ttl_action_id, "approval_token": "wrong-token-value"},
                )
                assert code == 403, f"expected 403 for wrong token, got {code}: {body}"
                assert body.get("error") == "action_security_violation", body

                time.sleep(0.12)
                code, body, _ = _http_json(
                    "POST",
                    f"{base}/v1/actions/approve",
                    {"action_id": ttl_action_id, "approval_token": ttl_token},
                )
                assert code == 403, f"expected 403 for expired token, got {code}: {body}"
                assert body.get("error") == "action_security_violation", body
                assert "expired" in str(body.get("message", "")).lower(), body

                # 4. パラメータ改ざん 403 -> 正規承認 200 -> 同一トークン再利用 403
                valid_params = {
                    "source_term": "ReplayGuard",
                    "target_term": "リプレイ保護",
                    "scope": "global",
                }
                code, prop2, _ = _http_json(
                    "POST",
                    f"{base}/v1/actions/propose",
                    {
                        "action_kind": "glossary_upsert",
                        "params": valid_params,
                        "target_summary": "replay test",
                    },
                )
                assert code == 200, prop2
                action_id2 = prop2["action_id"]
                token2 = prop2["approval_token"]

                tampered_params = dict(valid_params, target_term="改ざんされた訳語")
                code, body, _ = _http_json(
                    "POST",
                    f"{base}/v1/actions/approve",
                    {
                        "action_id": action_id2,
                        "approval_token": token2,
                        "params": tampered_params,
                    },
                )
                assert code == 403, f"expected 403 for tampered params, got {code}: {body}"
                assert body.get("error") == "action_security_violation", body
                assert "tampered" in str(body.get("message", "")).lower(), body

                code, exec_body, _ = _http_json(
                    "POST",
                    f"{base}/v1/actions/approve",
                    {"action_id": action_id2, "approval_token": token2},
                )
                assert code == 200, exec_body
                assert exec_body.get("status") == "executed", exec_body

                code, replay_body, _ = _http_json(
                    "POST",
                    f"{base}/v1/actions/approve",
                    {"action_id": action_id2, "approval_token": token2},
                )
                assert code == 403, f"expected 403 for replayed token, got {code}: {replay_body}"
                assert replay_body.get("error") == "action_security_violation", replay_body

                # 5. 未承認アクションが存在しても GET /v1/actions は生 approval_token を露出しない
                code, pending_prop, _ = _http_json(
                    "POST",
                    f"{base}/v1/actions/propose",
                    {
                        "action_kind": "glossary_upsert",
                        "params": {
                            "source_term": "TokenLeakCheck",
                            "target_term": "トークン非露出",
                            "scope": "global",
                        },
                    },
                )
                assert code == 200, pending_prop
                pending_id = pending_prop["action_id"]
                pending_token = pending_prop["approval_token"]

                code, list_body, raw_text = _http_json("GET", f"{base}/v1/actions")
                assert code == 200, list_body
                assert pending_token not in raw_text, "raw approval_token leaked in GET /v1/actions"
                actions = list_body.get("actions") or []
                for item in actions:
                    assert "approval_token" not in item, f"approval_token key leaked: {item}"
                matched = [a for a in actions if a.get("action_id") == pending_id]
                assert len(matched) == 1, actions
                assert matched[0].get("status") == "proposed"
                assert matched[0].get("can_approve") is True


def test_glossary_and_research_note_execute_scrub_and_rollback() -> None:
    """glossary_upsert と save_research_note の実行・秘密情報スクラブ・ロールバック往復を検証する。"""
    with tempfile.TemporaryDirectory() as tmp:
        runtime_dir = Path(tmp) / "runtime"
        with MockEngramV05Server() as mock_engram:
            cfg = ReverieConfig.from_runtime_dir(
                runtime_dir,
                engram_url=mock_engram.base_url,
                port=0,
            )
            with ReverieDaemon(
                cfg,
                enable_background_loop=False,
                enable_sse_relay=False,
            ) as daemon:
                base = daemon.base_url

                # 1. glossary_upsert 実行 -> 確認 -> ロールバック
                code, g_prop, _ = _http_json(
                    "POST",
                    f"{base}/v1/actions/propose",
                    {
                        "action_kind": "glossary_upsert",
                        "params": {
                            "source_term": "Aether Spire",
                            "target_term": "エーテル尖塔",
                            "scope": "global",
                        },
                        "target_summary": "Add Aether Spire",
                    },
                )
                assert code == 200, g_prop
                g_id = g_prop["action_id"]
                g_token = g_prop["approval_token"]

                code, g_exec, _ = _http_json(
                    "POST",
                    f"{base}/v1/actions/approve",
                    {"action_id": g_id, "approval_token": g_token},
                )
                assert code == 200, g_exec
                assert g_exec.get("status") == "executed", g_exec

                code, gl_body, _ = _http_json("GET", f"{base}/v1/sensory/glossary")
                assert code == 200, gl_body
                entries = gl_body.get("entries") or []
                assert any(
                    e.get("source_term") == "Aether Spire"
                    and e.get("target_term") == "エーテル尖塔"
                    and e.get("scope") == "global"
                    for e in entries
                ), entries

                code, g_rb, _ = _http_json(
                    "POST",
                    f"{base}/v1/actions/rollback",
                    {"action_id": g_id},
                )
                assert code == 200, g_rb
                assert g_rb.get("status") == "rolled_back", g_rb

                code, gl_after, _ = _http_json("GET", f"{base}/v1/sensory/glossary")
                assert code == 200, gl_after
                assert not any(
                    e.get("source_term") == "Aether Spire"
                    for e in (gl_after.get("entries") or [])
                ), gl_after

                g_audit = daemon.db.get_action_audit(g_id)
                assert g_audit is not None and g_audit.get("status") == "rolled_back", g_audit

                # 2. save_research_note 実行 -> PII スクラブ確認 -> ロールバック退避
                secret_val = "sk-TOPSECRET123456789012345"
                lan_ip = "192.168.10.55"  # synthetic-test-ip
                code, n_prop, _ = _http_json(
                    "POST",
                    f"{base}/v1/actions/propose",
                    {
                        "action_kind": "save_research_note",
                        "params": {
                            "slug": "phase2_audit_note",
                            "content": f"Found issue with api_key={secret_val} and host {lan_ip}",
                        },
                        "target_summary": "Save phase2 audit note",
                    },
                )
                assert code == 200, n_prop
                n_id = n_prop["action_id"]
                n_token = n_prop["approval_token"]

                code, n_exec, _ = _http_json(
                    "POST",
                    f"{base}/v1/actions/approve",
                    {"action_id": n_id, "approval_token": n_token},
                )
                assert code == 200, n_exec
                assert n_exec.get("status") == "executed", n_exec

                note_path = runtime_dir / "notes" / "phase2_audit_note.md"
                assert note_path.is_file(), f"missing note file: {note_path}"
                note_text = note_path.read_text(encoding="utf-8")
                assert secret_val not in note_text, note_text
                assert lan_ip not in note_text, note_text
                assert "<REDACTED_SECRET>" in note_text, note_text
                assert "<LAN_UPSTREAM_HOST>" in note_text, note_text

                pre_audit = daemon.db.get_action_audit(n_id)
                assert pre_audit is not None
                assert secret_val not in pre_audit.get("params_json", "")
                assert lan_ip not in pre_audit.get("params_json", "")

                code, n_rb, _ = _http_json(
                    "POST",
                    f"{base}/v1/actions/rollback",
                    {"action_id": n_id},
                )
                assert code == 200, n_rb
                assert n_rb.get("status") == "rolled_back", n_rb
                assert not note_path.exists(), f"note should have been trashed: {note_path}"

                trashed_notes = list((runtime_dir / "notes" / ".trash").glob("*_phase2_audit_note.md"))
                assert len(trashed_notes) == 1, trashed_notes

                n_audit = daemon.db.get_action_audit(n_id)
                assert n_audit is not None and n_audit.get("status") == "rolled_back", n_audit


def test_storage_cleanup_plan_generation_limit_approve_and_rollback() -> None:
    """非破壊クリーンアップ計画・Pin/外部 Mod 保護・承認実行(.trash 退避)・完全復元ロールバックを検証する。"""
    with tempfile.TemporaryDirectory() as tmp:
        runtime_dir = Path(tmp) / "runtime"
        with MockEngramV05Server() as mock_engram:
            cfg = ReverieConfig.from_runtime_dir(
                runtime_dir,
                engram_url=mock_engram.base_url,
                port=0,
            )
            with ReverieDaemon(
                cfg,
                enable_background_loop=False,
                enable_sse_relay=False,
            ) as daemon:
                base = daemon.base_url
                vault = cfg.managed_mods_dir
                trash_dir = vault / ".trash"
                now = time.time()
                now_utc = datetime.now(timezone.utc)
                # 実行日時に依存せず 2 本の daily_journal を同一 UTC 月に収める
                month_base_ts = datetime(
                    now_utc.year, now_utc.month, 1, 12, 0, tzinfo=timezone.utc
                ).timestamp()

                alpha_dirs: dict[str, Path] = {}
                for i in range(1, 7):
                    mod_id = f"reverie.topic.alpha_v{i}"
                    alpha_dirs[mod_id] = _create_reverie_mod(
                        vault,
                        mod_id=mod_id,
                        lifecycle_tier="topic_memory",
                        timestamp=now - (7 - i) * 3600.0,
                        importance_score=0.50 + i * 0.08,
                    )

                pinned_id = "reverie.topic.alpha_v0"
                pinned_dir = _create_reverie_mod(
                    vault,
                    mod_id=pinned_id,
                    lifecycle_tier="topic_memory",
                    timestamp=now - 12 * 3600.0,
                    importance_score=0.10,
                )
                mock_engram.pinned_mods.append(pinned_id)

                foreign_id = "user.custom.helper"
                foreign_dir, foreign_text = _create_foreign_mod(vault, foreign_id)

                journal_dirs = {
                    "reverie.journal.day1": _create_reverie_mod(
                        vault,
                        mod_id="reverie.journal.day1",
                        lifecycle_tier="daily_journal",
                        timestamp=month_base_ts,
                        importance_score=0.60,
                        filename="journal.md",
                    ),
                    "reverie.journal.day2": _create_reverie_mod(
                        vault,
                        mod_id="reverie.journal.day2",
                        lifecycle_tier="daily_journal",
                        timestamp=month_base_ts + 3600.0,
                        importance_score=0.65,
                        filename="journal.md",
                    ),
                }

                all_original_dirs = [
                    *alpha_dirs.values(),
                    pinned_dir,
                    foreign_dir,
                    *journal_dirs.values(),
                ]

                # 1. 非破壊計画の算出
                code, plan, _ = _http_json(
                    "POST",
                    f"{base}/v1/mods/managed/plan_cleanup",
                    {"max_generations_per_topic": 3, "propose_action": True},
                )
                assert code == 200, plan
                assert plan.get("status") == "ok", plan

                # 計画段階では全ディレクトリがそのまま残る
                for d in all_original_dirs:
                    assert d.is_dir(), f"plan_cleanup must be non-destructive, missing {d}"

                assert int(plan.get("pinned_protected_count", 0)) >= 1, plan
                assert int(plan.get("foreign_protected_count", 0)) >= 1, plan

                candidate_ids = {c["mod_id"] for c in (plan.get("candidates") or [])}
                assert pinned_id not in candidate_ids, candidate_ids
                assert foreign_id not in candidate_ids, candidate_ids
                assert candidate_ids == {
                    "reverie.topic.alpha_v1",
                    "reverie.topic.alpha_v2",
                    "reverie.topic.alpha_v3",
                }, candidate_ids

                compaction_groups = plan.get("compaction_groups") or []
                compaction_mod_ids = {
                    mid for g in compaction_groups for mid in (g.get("mod_ids") or [])
                }
                assert compaction_mod_ids == set(journal_dirs.keys()), compaction_groups
                assert int(plan.get("estimated_reclaim_bytes", 0)) > 0, plan

                proposed = plan.get("proposed_action")
                assert isinstance(proposed, dict), plan
                assert proposed.get("action_kind") == "compact_managed_mods", proposed
                assert isinstance(proposed.get("approval_token"), str) and proposed["approval_token"]
                cleanup_action_id = proposed["action_id"]
                cleanup_token = proposed["approval_token"]

                # 2. 承認して実行 -> 退避対象のみ .trash/ へ移動し、Pin / 外部 Mod は無傷
                code, exec_body, _ = _http_json(
                    "POST",
                    f"{base}/v1/actions/approve",
                    {"action_id": cleanup_action_id, "approval_token": cleanup_token},
                )
                assert code == 200, exec_body
                assert exec_body.get("status") == "executed", exec_body

                trash_entries = list((exec_body.get("rollback") or {}).get("trash_entries") or [])
                assert len(trash_entries) == 5, exec_body
                for entry in trash_entries:
                    assert (trash_dir / entry).is_dir(), f"missing trash entry: {entry}"

                for old_id in (
                    "reverie.topic.alpha_v1",
                    "reverie.topic.alpha_v2",
                    "reverie.topic.alpha_v3",
                ):
                    assert not alpha_dirs[old_id].exists(), f"{old_id} should be trashed"
                for j_id, j_dir in journal_dirs.items():
                    assert not j_dir.exists(), f"{j_id} should be compacted and trashed"

                for kept_id in (
                    "reverie.topic.alpha_v4",
                    "reverie.topic.alpha_v5",
                    "reverie.topic.alpha_v6",
                ):
                    assert alpha_dirs[kept_id].is_dir(), f"{kept_id} should remain"

                assert pinned_dir.is_dir(), "pinned mod must remain untouched"
                assert foreign_dir.is_dir(), "foreign mod must remain untouched"
                assert (foreign_dir / "knowledge.md").read_text(encoding="utf-8") == foreign_text

                # 3. ロールバック -> .trash/ の全対象 Mod を完全に復元
                code, rb_body, _ = _http_json(
                    "POST",
                    f"{base}/v1/actions/rollback",
                    {"action_id": cleanup_action_id},
                )
                assert code == 200, rb_body
                assert rb_body.get("status") == "rolled_back", rb_body
                rb_details = rb_body.get("details") or {}
                assert rb_details.get("errors") == [], rb_details
                assert len(rb_details.get("restored_entries") or []) == len(trash_entries), rb_details

                for d in all_original_dirs:
                    assert d.is_dir(), f"expected restored mod directory: {d}"
                for entry in trash_entries:
                    assert not (trash_dir / entry).exists(), f"trash entry should be restored: {entry}"

                assert (foreign_dir / "knowledge.md").read_text(encoding="utf-8") == foreign_text
                c_audit = daemon.db.get_action_audit(cleanup_action_id)
                assert c_audit is not None and c_audit.get("status") == "rolled_back", c_audit


def main() -> None:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")

    tests = (
        test_action_security_whitelist_tokens_and_path_jail_403,
        test_glossary_and_research_note_execute_scrub_and_rollback,
        test_storage_cleanup_plan_generation_limit_approve_and_rollback,
    )
    for fn in tests:
        fn()
    print(f"[PASS] test_approved_actions_and_cleanup_plan.py ({len(tests)}/{len(tests)})")


if __name__ == "__main__":
    main()
