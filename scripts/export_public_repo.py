#!/usr/bin/env python
"""reverie-core 公開用クリーン Git リポジトリ・エクスポータ兼監査ツール（標準ライブラリのみ）。

- ローカルの `main` ブランチ・Git 履歴には一切触れない（読み取り専用で `git ls-files` を参照するのみ）。
- 個人データ（runtime/・DB・画像・モデル資産・バイナリ等）を除外した追跡可能ファイルだけを
  `--out-dir` へコピーし、署名がリリース専用の新規 Git リポジトリ（`main` 1 コミット）を作る。
- `audit_public_git_repo()` が `git log -p --all` とエクスポート済みファイルを走査し、
  OS ユーザー名・個人フォルダ/キャラクター名リテラル・未注釈の私的 LAN IP・5 MiB 超ファイル・
  必須リリースファイル欠落を検出する。

使い方:
    python scripts/export_public_repo.py --out-dir <TARGET> [--source-dir <SRC>] [--overwrite] [--json]
    python scripts/export_public_repo.py --out-dir <TARGET> --audit-only [--json]
"""

from __future__ import annotations

import argparse
import fnmatch
import getpass
import json
import os
import re
import shutil
import stat
import subprocess
import sys
from pathlib import Path
from typing import Any, Callable

DEFAULT_COMMIT_MESSAGE = "feat: initial public release of reverie-core v0.13.0"
RELEASE_GIT_USER_NAME = "reverie-core-release"
RELEASE_GIT_USER_EMAIL = "release@reverie-core.local"
SYNTHETIC_IP_MARKER = "# synthetic-test-ip"
MAX_FILE_BYTES = 5 * 1024 * 1024

# パス要素（ディレクトリ名）単位の除外
EXCLUDED_DIR_NAMES = frozenset({".venv", "runtime", "__pycache__", ".pytest_cache", ".git"})
# ファイル名 glob の除外
EXCLUDED_FILE_GLOBS = (
    "*.db",
    "*.db-wal",
    "*.db-shm",
    "*.aimod",
    "*.egm",
    "*.local.json",
    "*.log",
    "*.png",
    "*.webp",
    "*.jpg",
    "*.vrm",
    "*.glb",
    "*.exe",
    "*.dll",
    "*.pyd",
    "*.so",
    "*.pyc",
)

REQUIRED_RELEASE_FILES = (
    "LICENSE",
    "README.md",
    "README.ja.md",
    "SETUP-REVERIE.bat",
    "START-REVERIE-TRAY.bat",
    "OPEN-REVERIE-GUI.bat",
    "OPEN-REVERIE-OVERLAY.bat",
    "PREVIEW-REVERIE-DEMO.bat",
    "sdk/godot_csharp/ReveriePartnerClient.cs",
)

_RFC1918_PATTERNS = (
    re.compile(r"(?<![\d.])10\.\d{1,3}\.\d{1,3}\.\d{1,3}(?!\d)"),
    re.compile(r"(?<![\d.])192\.168\.\d{1,3}\.\d{1,3}(?!\d)"),
    re.compile(r"(?<![\d.])172\.(?:1[6-9]|2\d|3[01])\.\d{1,3}\.\d{1,3}(?!\d)"),
)

_PUSH_PROTECTION_PATTERNS = (
    re.compile(r"\b(?:sk|rk)_live_[0-9A-Za-z]{16,}\b"),
    re.compile(r"\bgh[pousr]_[0-9A-Za-z]{20,}\b"),
    re.compile(r"\bgithub_pat_[0-9A-Za-z_]{20,}\b"),
    re.compile(r"\bglpat-[0-9A-Za-z_\-]{16,}\b"),
    re.compile(r"\bxox[baprs]-[0-9A-Za-z\-]{16,}\b"),
)

_GIT_TIMEOUT_SEC = 300


# ---------------------------------------------------------------------------
# 低レベルヘルパー
# ---------------------------------------------------------------------------


def _forbidden_literals(extra: list[str] | None = None) -> list[str]:
    """個人フォルダ名・キャラクター名リテラルを動的結合で生成する（本ファイルに生文字列を置かない）。"""
    literals = [
        "".join(["X", "_", "Archive"]),
        "".join(["ku", "zu", "ha"]),
        "".join(["ca", "rol"]),
    ]
    env_extra = os.environ.get("REVERIE_EXTRA_FORBIDDEN_TOKENS", "")
    for tok in env_extra.split(","):
        tok = tok.strip()
        if tok:
            literals.append(tok)
    for tok in extra or []:
        tok = str(tok).strip()
        if tok:
            literals.append(tok)
    seen: set[str] = set()
    out: list[str] = []
    for lit in literals:
        key = lit.lower()
        if key not in seen:
            seen.add(key)
            out.append(lit)
    return out


def _os_username() -> str:
    try:
        name = getpass.getuser()
    except Exception:
        return ""
    name = (name or "").strip()
    return name if len(name) >= 3 else ""


def _git_env() -> dict[str, str]:
    env = dict(os.environ)
    for key in ("GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE"):
        env.pop(key, None)
    env.update(
        {
            "GIT_AUTHOR_NAME": RELEASE_GIT_USER_NAME,
            "GIT_AUTHOR_EMAIL": RELEASE_GIT_USER_EMAIL,
            "GIT_COMMITTER_NAME": RELEASE_GIT_USER_NAME,
            "GIT_COMMITTER_EMAIL": RELEASE_GIT_USER_EMAIL,
            "GIT_TERMINAL_PROMPT": "0",
        }
    )
    return env


def _run_git(args: list[str], cwd: Path, *, check: bool = True) -> subprocess.CompletedProcess[bytes]:
    git = shutil.which("git")
    if not git:
        raise RuntimeError("git executable not found on PATH")
    proc = subprocess.run(
        [git, *args],
        cwd=str(cwd),
        env=_git_env(),
        stdin=subprocess.DEVNULL,
        capture_output=True,
        timeout=_GIT_TIMEOUT_SEC,
    )
    if check and proc.returncode != 0:
        err = proc.stderr.decode("utf-8", errors="replace").strip()
        raise RuntimeError(f"git {' '.join(args[:2])} failed (rc={proc.returncode}): {err[-500:]}")
    return proc


def _is_excluded(rel_posix: str) -> bool:
    parts = rel_posix.split("/")
    if any(p in EXCLUDED_DIR_NAMES for p in parts[:-1]):
        return True
    name = parts[-1]
    if name in EXCLUDED_DIR_NAMES:
        return True
    lowered = name.lower()
    return any(fnmatch.fnmatch(lowered, pat) for pat in EXCLUDED_FILE_GLOBS)


def collect_exportable_files(source_dir: str | Path) -> list[str]:
    """`git ls-files --cached --others --exclude-standard` から公開可能な相対パス（POSIX 形式）を収集する。"""
    src = Path(source_dir).resolve()
    proc = _run_git(["ls-files", "--cached", "--others", "--exclude-standard", "-z"], src)
    selected: list[str] = []
    seen: set[str] = set()
    for raw in proc.stdout.split(b"\0"):
        if not raw:
            continue
        rel = raw.decode("utf-8", errors="surrogateescape").replace("\\", "/")
        if rel in seen:
            continue
        seen.add(rel)
        if rel.startswith("/") or ".." in rel.split("/"):
            continue  # パストラバーサル防御
        if _is_excluded(rel):
            continue
        path = src / rel
        if path.is_symlink() or not path.is_file():
            continue
        selected.append(rel)
    selected.sort()
    return selected


def _rmtree_onerror(func: Callable[..., Any], path: str, _exc: Any) -> None:
    try:
        os.chmod(path, stat.S_IWRITE)
        func(path)
    except Exception:
        pass


def _is_relative_to(child: Path, parent: Path) -> bool:
    try:
        child.relative_to(parent)
        return True
    except ValueError:
        return False


def _validate_out_dir(out_dir: Path, source_dir: Path) -> None:
    """誤削除・自己コピー防止ガード。"""
    if out_dir == source_dir or _is_relative_to(out_dir, source_dir) or _is_relative_to(source_dir, out_dir):
        raise ValueError("out-dir must not equal, contain, or live inside source-dir")
    if out_dir == Path(out_dir.anchor) or out_dir == Path.home().resolve() or len(out_dir.parts) < 3:
        raise ValueError(f"refusing unsafe out-dir: {out_dir}")


def _clear_dir_contents(target: Path) -> None:
    for child in target.iterdir():
        if child.is_symlink() or child.is_file():
            try:
                os.chmod(child, stat.S_IWRITE)
            except OSError:
                pass
            child.unlink()
        else:
            shutil.rmtree(child, onerror=_rmtree_onerror)


# ---------------------------------------------------------------------------
# 監査
# ---------------------------------------------------------------------------


def _scan_lines(
    text: str,
    label: str,
    username: str,
    literals: list[str],
    violations: list[str],
    counters: dict[str, int],
    limit_per_kind: int = 20,
) -> None:
    user_l = username.lower()
    lits_l = [(lit, lit.lower()) for lit in literals]
    for lineno, line in enumerate(text.splitlines(), 1):
        low = line.lower()
        if user_l and user_l in low:
            counters["username"] += 1
            if counters["username"] <= limit_per_kind:
                violations.append(f"os_username: {label}:{lineno}")
        for _lit, lit_l in lits_l:
            if lit_l in low:
                counters["literal"] += 1
                if counters["literal"] <= limit_per_kind:
                    violations.append(f"personal_literal: {label}:{lineno}")
        if SYNTHETIC_IP_MARKER not in line and any(p.search(line) for p in _RFC1918_PATTERNS):
            counters["lan_ip"] += 1
            if counters["lan_ip"] <= limit_per_kind:
                violations.append(f"unannotated_private_lan_ip: {label}:{lineno}")
        if any(p.search(line) for p in _PUSH_PROTECTION_PATTERNS):
            counters["secret_pat"] = counters.get("secret_pat", 0) + 1
            if counters["secret_pat"] <= limit_per_kind:
                violations.append(f"push_protection_token_pattern: {label}:{lineno}")


def audit_public_git_repo(
    target_dir: str | Path,
    extra_forbidden_tokens: list[str] | None = None,
) -> dict[str, Any]:
    """公開用リポジトリを監査する。

    戻り値: {"ok", "violations", "file_count", "max_file_bytes", "commit_count"}
    """
    target = Path(target_dir).resolve()
    violations: list[str] = []
    counters = {"username": 0, "literal": 0, "lan_ip": 0}
    username = _os_username()
    literals = _forbidden_literals(extra_forbidden_tokens)
    commit_count = 0

    if not target.is_dir():
        return {
            "ok": False,
            "violations": [f"target_dir_missing: {target.name}"],
            "file_count": 0,
            "max_file_bytes": 0,
            "commit_count": 0,
        }

    # 1-3) git log -p --all
    if not (target / ".git").exists():
        violations.append("not_a_git_repository")
    else:
        try:
            cnt = _run_git(["rev-list", "--all", "--count"], target, check=False)
            if cnt.returncode == 0:
                commit_count = int(cnt.stdout.decode("utf-8", errors="replace").strip() or "0")
            log = _run_git(
                [
                    "-c",
                    "core.quotepath=false",
                    "-c",
                    "log.showSignature=false",
                    "log",
                    "-p",
                    "--all",
                    "--no-color",
                    "--no-ext-diff",
                    "--format=fuller",
                ],
                target,
            )
            log_text = log.stdout.decode("utf-8", errors="replace")
            _scan_lines(log_text, "git-log", username, literals, violations, counters)
        except Exception as exc:  # noqa: BLE001
            violations.append(f"git_log_failed: {type(exc).__name__}: {str(exc)[:200]}")
        if commit_count < 1:
            violations.append("no_commits")

    # 4) ファイルサイズ + 作業ツリーのテキスト走査
    file_count = 0
    max_file_bytes = 0
    for root, dirs, files in os.walk(target):
        dirs[:] = [d for d in dirs if d != ".git"]
        for name in files:
            fpath = Path(root) / name
            try:
                if fpath.is_symlink():
                    continue
                size = fpath.stat().st_size
            except OSError:
                continue
            file_count += 1
            rel = fpath.relative_to(target).as_posix()
            max_file_bytes = max(max_file_bytes, size)
            if size > MAX_FILE_BYTES:
                violations.append(f"file_too_large: {rel} ({size} bytes)")
                continue
            _scan_lines(rel, f"path:{rel}", username, literals, violations, counters)
            try:
                data = fpath.read_bytes()
            except OSError:
                continue
            if b"\0" in data[:8192]:
                continue
            _scan_lines(data.decode("utf-8", errors="replace"), f"file:{rel}", username, literals, violations, counters)

    # 5) 必須リリースファイル
    for rel in REQUIRED_RELEASE_FILES:
        if not (target / rel).is_file():
            violations.append(f"missing_required_file: {rel}")

    return {
        "ok": not violations,
        "violations": violations,
        "file_count": file_count,
        "max_file_bytes": max_file_bytes,
        "commit_count": commit_count,
    }


# ---------------------------------------------------------------------------
# エクスポート
# ---------------------------------------------------------------------------


def _git_init_main(target: Path) -> None:
    proc = _run_git(["init", "-b", "main"], target, check=False)
    if proc.returncode != 0:  # 古い Git: -b 未対応
        _run_git(["init"], target)
        _run_git(["symbolic-ref", "HEAD", "refs/heads/main"], target)


def export_public_repo(
    out_dir: str | Path,
    source_dir: str | Path | None = None,
    *,
    overwrite: bool = False,
    extra_forbidden_tokens: list[str] | None = None,
    commit_message: str = DEFAULT_COMMIT_MESSAGE,
) -> dict[str, Any]:
    """クリーンな公開用 Git リポジトリを `out_dir` に生成し、監査結果を返す。

    ソース側の履歴・ブランチ・作業ツリーは変更しない。
    """
    src = Path(source_dir).resolve() if source_dir else Path(__file__).resolve().parent.parent
    out = Path(out_dir).resolve()
    if not src.is_dir():
        raise FileNotFoundError(f"source-dir not found: {src}")
    _validate_out_dir(out, src)

    if out.exists():
        if not out.is_dir():
            raise ValueError(f"out-dir exists and is not a directory: {out}")
        if any(out.iterdir()):
            if not overwrite:
                raise FileExistsError("out-dir already exists and is non-empty; pass --overwrite to replace it")
            _clear_dir_contents(out)
    else:
        out.mkdir(parents=True)

    files = collect_exportable_files(src)
    for rel in files:
        dst = out / rel
        # コピー先が out 配下に収まることを再確認
        if not _is_relative_to(dst.resolve(), out):
            raise ValueError(f"unsafe export path: {rel}")
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(src / rel, dst)

    _git_init_main(out)
    _run_git(["config", "--local", "user.name", RELEASE_GIT_USER_NAME], out)
    _run_git(["config", "--local", "user.email", RELEASE_GIT_USER_EMAIL], out)
    _run_git(["config", "--local", "commit.gpgsign", "false"], out)
    _run_git(["config", "--local", "core.autocrlf", "false"], out)
    _run_git(["add", "-A"], out)
    _run_git(["commit", "-q", "--no-verify", "-m", commit_message], out)

    result = audit_public_git_repo(out, extra_forbidden_tokens)
    result["out_dir"] = str(out)
    result["exported_files"] = len(files)
    return result


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------


def _build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description="Export a clean public git repo of reverie-core and audit it.")
    p.add_argument("--out-dir", required=True, help="export target directory (or audit target with --audit-only)")
    p.add_argument("--source-dir", default=None, help="source repo (default: this repo root)")
    p.add_argument("--overwrite", action="store_true", help="allow replacing a non-empty out-dir")
    p.add_argument("--audit-only", action="store_true", help="only audit --out-dir (no export)")
    p.add_argument("--json", action="store_true", help="print result as JSON")
    return p


def main(argv: list[str] | None = None) -> int:
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")
    args = _build_parser().parse_args(argv)
    try:
        if args.audit_only:
            result = audit_public_git_repo(args.out_dir)
        else:
            result = export_public_repo(args.out_dir, args.source_dir, overwrite=args.overwrite)
    except Exception as exc:  # noqa: BLE001
        msg = f"{type(exc).__name__}: {exc}"
        if args.json:
            print(json.dumps({"ok": False, "violations": [msg], "error": msg}, ensure_ascii=False))
        else:
            print(f"[FAIL] {msg}")
        return 1

    if args.json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
    else:
        status = "PASS" if result["ok"] else "FAIL"
        print(
            f"[{status}] public repo audit: files={result['file_count']} "
            f"max_file_bytes={result['max_file_bytes']} commits={result['commit_count']} "
            f"violations={len(result['violations'])}"
        )
        for v in result["violations"]:
            print(f"  - {v}")
    return 0 if result["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
