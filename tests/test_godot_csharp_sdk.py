"""Godot 4 (.NET 8) C# SDK (`sdk/godot_csharp/ReveriePartnerClient.cs`) の静的契約・ビルド・実機 E2E 検証テスト。

- 静的契約: NuGet 依存ゼロ / namespace / 全 await の ConfigureAwait(false) / 個人情報ハードコード無し / 必須 API 存在
- 動的 E2E: `dotnet` が存在する場合のみ、最小 csproj + ハーネスをビルドして実デーモン（port=0・モック Engram）へ接続
"""

from __future__ import annotations

import getpass
import html
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import urllib.request
from pathlib import Path
from typing import Any

_REPO_ROOT = Path(__file__).resolve().parents[1]
_SRC_DIR = _REPO_ROOT / "src"
_TESTS_DIR = _REPO_ROOT / "tests"
for _p in (str(_SRC_DIR), str(_TESTS_DIR)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from _mock_engram_v05 import MockEngramV05Server  # noqa: E402
import reverie  # noqa: E402
from reverie.config import ReverieConfig  # noqa: E402
from reverie.server.daemon import ReverieDaemon  # noqa: E402

_SDK_DIR = _REPO_ROOT / "sdk" / "godot_csharp"
_SDK_CS = _SDK_DIR / "ReveriePartnerClient.cs"
_SDK_README = _SDK_DIR / "README.md"

_REQUIRED_API_METHODS = (
    "GetStatusAsync",
    "GetAvatarStateAsync",
    "SetPolicyAsync",
    "SendChatAsync",
    "AskScreenAsync",
    "StopTtsBargeInAsync",
    "ApproveActionAsync",
    "RollbackActionAsync",
    "SubscribeEventsAsync",
)

# `dotnet restore` がオフライン/ターゲティングパック欠如で失敗した場合はスキップ扱いにするシグネチャ
_ENV_LIMITATION_MARKERS = (
    "NU1100",
    "NU1101",
    "NU1102",
    "NU1301",
    "NETSDK1045",
    "NETSDK1100",
    "Unable to load the service index",
)

_CSHARP_PROGRAM = r"""using System;
using System.Collections.Generic;
using System.Threading;
using System.Threading.Tasks;
using Reverie.Client;

internal static class Program
{
    private static void Check(bool condition, string message)
    {
        if (!condition)
        {
            throw new InvalidOperationException("ASSERT FAILED: " + message);
        }
    }

    private static async Task<int> Main(string[] args)
    {
        if (args.Length < 1)
        {
            Console.Error.WriteLine("usage: ReverieSdkE2E <baseUrl>");
            return 2;
        }

        using var cts = new CancellationTokenSource(TimeSpan.FromSeconds(90));
        CancellationToken ct = cts.Token;
        Task? sseTask = null;
        try
        {
            using var client = new ReveriePartnerClient(args[0]);

            ReverieStatusResponse status = await client.GetStatusAsync(ct).ConfigureAwait(false);
            Check(status.Version == "__REVERIE_VERSION__", "Version == __REVERIE_VERSION__ but was " + status.Version);

            AvatarStateResponse avatar = await client.GetAvatarStateAsync(ct).ConfigureAwait(false);
            Check(avatar.Mode == "procedural_2d" || avatar.Mode == "layered_25d", "unexpected avatar mode: " + avatar.Mode);

            var patch = new Dictionary<string, object> { ["presence_mode"] = "companion_chat" };
            await client.SetPolicyAsync(patch, ct).ConfigureAwait(false);

            ReverieChatResponse chat = await client.SendChatAsync("\u3053\u3093\u306b\u3061\u306f", streamTts: false, playAudio: false, ct: ct).ConfigureAwait(false);
            Check(!string.IsNullOrWhiteSpace(chat.Reply), "chat reply must be non-empty");

            int baseline = status.SseSubscribers;
            var player = new LipSync50HzPlayer();
            int chunkEvents = 0;
            string? sseError = null;
            sseTask = Task.Run(async () =>
            {
                try
                {
                    await foreach (ReverieSseEvent evt in client.SubscribeEventsAsync(replay: 0, ct: ct).ConfigureAwait(false))
                    {
                        player.IngestEvent(evt);
                        if (string.Equals(evt.EventType, "tts_speech_chunk", StringComparison.Ordinal))
                        {
                            Interlocked.Increment(ref chunkEvents);
                        }
                    }
                }
                catch (OperationCanceledException)
                {
                }
                catch (Exception ex)
                {
                    sseError = ex.ToString();
                }
            });

            // SSE 購読がデーモン側に登録されるまで待機（登録されない場合は短い猶予後に続行）。
            bool registered = false;
            for (int i = 0; i < 100 && !registered; i++)
            {
                if (sseTask.IsCompleted)
                {
                    throw new InvalidOperationException("SSE task ended early: " + sseError);
                }

                ReverieStatusResponse s = await client.GetStatusAsync(ct).ConfigureAwait(false);
                registered = s.SseSubscribers > baseline;
                if (!registered)
                {
                    await Task.Delay(50, ct).ConfigureAwait(false);
                }
            }

            if (!registered)
            {
                await Task.Delay(500, ct).ConfigureAwait(false);
            }

            Console.WriteLine("SSE_READY");
            Console.Out.Flush();

            double maxMouthOpen = 0.0;
            var vowels = new HashSet<string>(StringComparer.Ordinal);
            DateTime deadline = DateTime.UtcNow.AddSeconds(40);
            while (DateTime.UtcNow < deadline)
            {
                player.Update(0.02);
                double mouth = player.MouthOpen;
                if (mouth > maxMouthOpen)
                {
                    maxMouthOpen = mouth;
                }

                string vowel = player.CurrentVowel;
                if (vowel == "a" || vowel == "i" || vowel == "u" || vowel == "e" || vowel == "o")
                {
                    vowels.Add(vowel);
                }

                if (Volatile.Read(ref chunkEvents) > 0 && maxMouthOpen > 0.1f && vowels.Count > 0)
                {
                    break;
                }

                await Task.Delay(20, ct).ConfigureAwait(false);
            }

            Check(sseError is null, "SSE error: " + sseError);
            Check(Volatile.Read(ref chunkEvents) > 0, $"no tts_speech_chunk events were received (registered={registered}, sseCompleted={sseTask.IsCompleted})");
            Check(maxMouthOpen > 0.1f, "maxMouthOpen too small: " + maxMouthOpen.ToString(System.Globalization.CultureInfo.InvariantCulture));
            Check(vowels.Count > 0, "no non-'n' vowel was observed");

            player.StopBargeIn();
            Check(player.MouthOpen == 0f, "MouthOpen must be 0 after StopBargeIn");
            Check(player.CurrentVowel == "n", "CurrentVowel must be n after StopBargeIn");
            Check(!player.IsSpeaking, "IsSpeaking must be false after StopBargeIn");

            Console.WriteLine("CSHARP_E2E_OK");
            Console.Out.Flush();
            return 0;
        }
        catch (Exception ex)
        {
            Console.Error.WriteLine("CSHARP_E2E_FAIL: " + ex);
            return 1;
        }
        finally
        {
            cts.Cancel();
            if (sseTask is not null)
            {
                try
                {
                    await sseTask.ConfigureAwait(false);
                }
                catch (Exception)
                {
                }
            }
        }
    }
}
"""


# ---------------------------------------------------------------------------
# 静的解析ヘルパー
# ---------------------------------------------------------------------------


def _strip_csharp_comments(src: str) -> str:
    """`//`・`/* */` コメントを空白へ置換する（文字列/文字リテラル内は保持・改行は維持）。"""
    out: list[str] = []
    i = 0
    n = len(src)
    while i < n:
        c = src[i]
        nxt = src[i + 1] if i + 1 < n else ""
        if c == "/" and nxt == "/":
            while i < n and src[i] != "\n":
                i += 1
            continue
        if c == "/" and nxt == "*":
            j = src.find("*/", i + 2)
            j = n if j < 0 else j + 2
            out.append("".join("\n" if ch == "\n" else " " for ch in src[i:j]))
            i = j
            continue
        if c == '"':
            verbatim = "@" in src[max(0, i - 2) : i]
            j = i + 1
            while j < n:
                if verbatim:
                    if src[j] == '"':
                        if j + 1 < n and src[j + 1] == '"':
                            j += 2
                            continue
                        break
                else:
                    if src[j] == "\\":
                        j += 2
                        continue
                    if src[j] == '"' or src[j] == "\n":
                        break
                j += 1
            out.append(src[i : j + 1])
            i = j + 1
            continue
        if c == "'":
            j = i + 1
            while j < n and src[j] != "'" and src[j] != "\n":
                j += 2 if src[j] == "\\" else 1
            out.append(src[i : j + 1])
            i = j + 1
            continue
        out.append(c)
        i += 1
    return "".join(out)


def _await_statements(code: str) -> list[tuple[int, str]]:
    """コード中の各 `await` から文終端（深さ 0 の `;` または閉じ括弧）までの断片を (行番号, 断片) で返す。"""
    found: list[tuple[int, str]] = []
    for m in re.finditer(r"\bawait\b", code):
        depth = 0
        j = m.end()
        while j < len(code):
            ch = code[j]
            if ch == "(":
                depth += 1
            elif ch == ")":
                depth -= 1
                if depth < 0:
                    break
            elif ch == ";" and depth == 0:
                break
            j += 1
        line_no = code.count("\n", 0, m.start()) + 1
        found.append((line_no, code[m.start() : j]))
    return found


def _forbidden_personal_markers() -> list[tuple[str, re.Pattern[str]]]:
    markers: list[tuple[str, re.Pattern[str]]] = [
        ("private LAN IP 192.168.x.x", re.compile(r"192\.168\.")),
        ("private LAN IP 10.x.x.x", re.compile(r"(?<![\d.])10\.\d{1,3}\.\d{1,3}\.\d{1,3}(?![\d])")),
        ("private LAN IP 172.16-31.x.x", re.compile(r"(?<![\d.])172\.(?:1[6-9]|2\d|3[01])\.\d{1,3}\.\d{1,3}")),
        ("Windows user profile path", re.compile(r"[A-Za-z]:[\\/]+Users[\\/]", re.IGNORECASE)),
        ("POSIX home path", re.compile(r"(?:/home/|/Users/)\w+")),
        ("absolute Windows drive path", re.compile(r"(?<![\w])[A-Za-z]:\\\\?[A-Za-z0-9_]")),
        ("personal archive folder name", re.compile(r"\b\w+_archive\b", re.IGNORECASE)),
    ]
    names: set[str] = set()
    try:
        names.add(getpass.getuser())
    except Exception:
        pass
    try:
        names.add(Path.home().name)
    except Exception:
        pass
    for name in names:
        if len(name) >= 4:
            markers.append(("OS username", re.compile(re.escape(name), re.IGNORECASE)))
    return markers


# ---------------------------------------------------------------------------
# Test 1: 静的契約
# ---------------------------------------------------------------------------


def test_csharp_sdk_static_contracts() -> None:
    """C# SDK の NuGet ゼロ依存・namespace・ConfigureAwait(false)・個人情報無し・必須 API を静的検証する。"""
    assert _SDK_CS.is_file(), f"Missing SDK source: {_SDK_CS}"
    assert _SDK_README.is_file(), f"Missing SDK README: {_SDK_README}"
    raw = _SDK_CS.read_text(encoding="utf-8")
    readme = _SDK_README.read_text(encoding="utf-8")
    code = _strip_csharp_comments(raw)

    # 1) using ディレクティブは System* のみ（外部 NuGet 名前空間ゼロ）
    usings = re.findall(r"^\s*(?:global\s+)?using\s+(?:static\s+)?([A-Za-z_][\w.]*)\s*;", code, re.MULTILINE)
    assert len(usings) >= 5, f"Too few using directives parsed: {usings}"
    bad_usings = [u for u in usings if not (u == "System" or u.startswith("System."))]
    assert not bad_usings, f"Non-System using directives found: {bad_usings}"
    assert "PackageReference" not in raw, "SDK source must not reference NuGet packages"
    assert not re.search(r"#r\s+\"nuget", raw, re.IGNORECASE), "SDK must not use '#r nuget'"
    assert "NuGet" in readme, "README should state the zero-NuGet policy"

    # 2) namespace
    assert re.search(r"^namespace\s+Reverie\.Client\s*;", code, re.MULTILINE), "Missing 'namespace Reverie.Client;'"

    # 3) すべての await に .ConfigureAwait(false)
    awaits = _await_statements(code)
    assert len(awaits) >= 8, f"Suspiciously few await statements parsed: {len(awaits)}"
    missing = [
        (line, " ".join(seg.split())[:120])
        for line, seg in awaits
        if not re.search(r"\.\s*ConfigureAwait\s*\(\s*false\s*\)", seg)
    ]
    assert not missing, f"await without .ConfigureAwait(false): {missing}"

    # 4) 個人情報・私的ネットワークのハードコード無し（コメント・README も対象）
    for label, text in (("ReveriePartnerClient.cs", raw), ("README.md", readme)):
        for name, pattern in _forbidden_personal_markers():
            hit = pattern.search(text)
            assert hit is None, f"{label}: forbidden {name} found: {hit.group(0)!r}"

    # 5) 必須 API と LipSync50HzPlayer
    for method in _REQUIRED_API_METHODS:
        assert re.search(rf"\b{method}\s*\(", code), f"Missing API method in SDK: {method}"
        assert method in readme, f"README does not document {method}"
    assert re.search(r"\bclass\s+LipSync50HzPlayer\b", code), "Missing class LipSync50HzPlayer"
    assert re.search(r"\bclass\s+ReveriePartnerClient\b", code), "Missing class ReveriePartnerClient"
    for member in ("IngestEvent", "Update", "StopBargeIn", "MouthOpen", "CurrentVowel", "IsSpeaking"):
        assert re.search(rf"\b{member}\b", code), f"LipSync50HzPlayer is missing member: {member}"


# ---------------------------------------------------------------------------
# Test 2: dotnet ビルド + 実デーモン E2E
# ---------------------------------------------------------------------------


def _post_json(url: str, payload: dict[str, Any], timeout: float = 15.0) -> dict[str, Any]:
    data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(
        url=url,
        data=data,
        method="POST",
        headers={"Content-Type": "application/json; charset=utf-8", "Accept": "application/json"},
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


def _wait_until(predicate: Any, timeout_sec: float = 3.0, poll_sec: float = 0.01) -> bool:
    deadline = time.monotonic() + timeout_sec
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(poll_sec)
    return bool(predicate())


def _wait_for_relay_ready(mock: MockEngramV05Server, daemon: ReverieDaemon, timeout_sec: float = 3.0) -> None:
    def _ready() -> bool:
        with mock._lock:
            has_sub = bool(mock._hud_subs)
        return has_sub and daemon.voice_relay.relay_stats.get("connects", 0) >= 1

    assert _wait_until(_ready, timeout_sec=timeout_sec), (
        f"SSE relay did not connect in time: stats={daemon.voice_relay.relay_stats}"
    )


def _dotnet_env() -> dict[str, str]:
    env = dict(os.environ)
    env.update(
        {
            "DOTNET_CLI_TELEMETRY_OPTOUT": "1",
            "DOTNET_NOLOGO": "1",
            "DOTNET_SKIP_FIRST_TIME_EXPERIENCE": "1",
            "DOTNET_CLI_USE_MSBUILD_SERVER": "0",
            "MSBUILDDISABLENODEREUSE": "1",
            "DOTNET_ROLL_FORWARD": "Major",
        }
    )
    return env


def _rmtree_retry(path: Path, attempts: int = 5) -> None:
    for _ in range(attempts):
        shutil.rmtree(path, ignore_errors=True)
        if not path.exists():
            return
        time.sleep(0.2)


def test_csharp_sdk_dotnet_build_and_live_e2e() -> None:
    """dotnet があれば SDK を実ビルドし、実デーモンへ C# ハーネスを接続して 50 Hz リップシンクまで検証する。"""
    dotnet = shutil.which("dotnet")
    if not dotnet:
        print("[SKIP] test_csharp_sdk_dotnet_build_and_live_e2e: 'dotnet' not found on PATH (graceful fallback)")
        return

    work_dir = Path(tempfile.mkdtemp(prefix="reverie_cs_sdk_"))
    proc: subprocess.Popen[str] | None = None
    reader: threading.Thread | None = None
    try:
        proj_dir = work_dir / "proj"
        out_dir = work_dir / "out"
        proj_dir.mkdir()
        sdk_path = html.escape(str(_SDK_CS.resolve()), quote=True)
        (proj_dir / "ReverieSdkE2E.csproj").write_text(
            "\n".join(
                [
                    '<Project Sdk="Microsoft.NET.Sdk">',
                    "  <PropertyGroup>",
                    "    <OutputType>Exe</OutputType>",
                    "    <TargetFramework>net8.0</TargetFramework>",
                    "    <AssemblyName>ReverieSdkE2E</AssemblyName>",
                    "    <RootNamespace>ReverieSdkE2E</RootNamespace>",
                    "    <Nullable>enable</Nullable>",
                    "    <ImplicitUsings>disable</ImplicitUsings>",
                    "    <LangVersion>12.0</LangVersion>",
                    "    <RollForward>Major</RollForward>",
                    "    <InvariantGlobalization>true</InvariantGlobalization>",
                    "    <NuGetAudit>false</NuGetAudit>",
                    "  </PropertyGroup>",
                    "  <ItemGroup>",
                    f'    <Compile Include="{sdk_path}" Link="ReveriePartnerClient.cs" />',
                    "  </ItemGroup>",
                    "</Project>",
                    "",
                ]
            ),
            encoding="utf-8",
        )
        (proj_dir / "Program.cs").write_text(
            _CSHARP_PROGRAM.replace("__REVERIE_VERSION__", reverie.__version__), encoding="utf-8"
        )

        env = _dotnet_env()
        build = subprocess.run(
            [
                dotnet,
                "build",
                "-c",
                "Release",
                "--nologo",
                "-v",
                "q",
                "-o",
                str(out_dir),
                "-nodeReuse:false",
                "-p:UseSharedCompilation=false",
            ],
            cwd=str(proj_dir),
            env=env,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=300,
        )
        build_log = (build.stdout or "") + (build.stderr or "")
        if build.returncode != 0 and any(marker in build_log for marker in _ENV_LIMITATION_MARKERS):
            print(
                "[SKIP] test_csharp_sdk_dotnet_build_and_live_e2e: dotnet restore/targeting pack for net8.0 "
                "is unavailable in this offline environment"
            )
            return
        assert build.returncode == 0, f"dotnet build failed (rc={build.returncode}):\n{build_log[-4000:]}"
        dll = out_dir / "ReverieSdkE2E.dll"
        assert dll.is_file(), f"Built DLL not found: {dll}"

        with tempfile.TemporaryDirectory() as runtime_tmp:
            with MockEngramV05Server() as mock_engram:
                cfg = ReverieConfig.from_runtime_dir(runtime_tmp, port=0, engram_url=mock_engram.base_url)
                daemon = ReverieDaemon(cfg, enable_background_loop=False, enable_sse_relay=True)
                daemon.start()
                try:
                    _wait_for_relay_ready(mock_engram, daemon)

                    proc = subprocess.Popen(
                        [dotnet, str(dll), daemon.base_url],
                        stdout=subprocess.PIPE,
                        stderr=subprocess.STDOUT,
                        text=True,
                        encoding="utf-8",
                        errors="replace",
                        cwd=str(work_dir),
                        env=env,
                    )
                    lines: list[str] = []
                    lines_lock = threading.Lock()
                    ready = threading.Event()

                    def _pump() -> None:
                        assert proc is not None and proc.stdout is not None
                        for line in proc.stdout:
                            with lines_lock:
                                lines.append(line.rstrip("\r\n"))
                            if line.strip() == "SSE_READY":
                                ready.set()

                    reader = threading.Thread(target=_pump, name="test-csharp-stdout", daemon=True)
                    reader.start()

                    deadline = time.monotonic() + 60.0
                    while not ready.is_set() and time.monotonic() < deadline and proc.poll() is None:
                        ready.wait(timeout=0.1)
                    with lines_lock:
                        early_output = "\n".join(lines)
                    assert ready.is_set(), f"C# harness never printed SSE_READY (rc={proc.poll()}):\n{early_output}"
                    _wait_for_relay_ready(mock_engram, daemon, timeout_sec=3.0)
                    time.sleep(0.05)

                    resp = _post_json(
                        f"{daemon.base_url}/v1/sensory/speak_stream",
                        {
                            "prompt": "テスト発話です。元気にいくよ！",
                            "play_audio": False,
                            "priority": "p0",
                        },
                    )
                    assert resp.get("status") == "ok", f"Unexpected speak_stream response: {resp}"

                    try:
                        rc = proc.wait(timeout=90)
                    except subprocess.TimeoutExpired:
                        proc.kill()
                        proc.wait(timeout=10)
                        rc = -1
                    reader.join(timeout=5)
                    with lines_lock:
                        output = "\n".join(lines)
                    assert rc == 0, f"C# harness exited with rc={rc}:\n{output}"
                    assert "CSHARP_E2E_OK" in output, f"CSHARP_E2E_OK missing in output:\n{output}"
                finally:
                    daemon.stop()
    finally:
        if proc is not None and proc.poll() is None:
            try:
                proc.kill()
                proc.wait(timeout=10)
            except Exception:
                pass
        if reader is not None and reader.is_alive():
            reader.join(timeout=3)
        _rmtree_retry(work_dir)


def main() -> None:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    tests = [
        test_csharp_sdk_static_contracts,
        test_csharp_sdk_dotnet_build_and_live_e2e,
    ]
    for fn in tests:
        fn()
    print(f"[PASS] test_godot_csharp_sdk.py ({len(tests)}/{len(tests)})")


if __name__ == "__main__":
    main()
