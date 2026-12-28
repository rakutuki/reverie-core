# Reverie Partner Client — Godot 4 (.NET 8 / C# 12) SDK

`reverie-core` 常駐パートナー・デーモン（既定 `http://127.0.0.1:18090`）を Godot 4 (.NET) から使うための **単一ファイル・ゼロ依存** 非同期クライアントです。

- 依存: `System.*` / `System.Net.Http` / `System.Text.Json` のみ（**NuGet パッケージ 0 個**）
- 全 `await` は `ConfigureAwait(false)`。SSE 購読は `IAsyncEnumerable<ReverieSseEvent>`
- `LipSync50HzPlayer` を同梱: `tts_speech_chunk`（50 Hz RMS エンベロープ＋viseme）をキュー連結再生し、`MouthOpen` / `CurrentVowel` / `GazeTargetXY` / `CurrentEmotion` を O(1) で供給

## 導入（ドロップイン）

1. `ReveriePartnerClient.cs` を Godot プロジェクト内（例: `res://addons/reverie/`）へコピーします。
2. プロジェクトが .NET 8 / C# 12 であること（`.csproj` の `TargetFramework` が `net8.0`）、`Nullable` が有効でも無効でもそのまま動作します（ファイル内で `#nullable enable`）。
3. ビルドして完了です。追加の NuGet 参照は不要です。

> [!NOTE]
> デーモンは Loopback 専用です。`127.0.0.1` 以外からの接続は `HTTP 403` になります。

## 主な API

| メソッド | 対応エンドポイント | 概要 |
| :--- | :--- | :--- |
| `GetStatusAsync` | `GET /v1/status` | デーモン状態 |
| `GetAvatarStateAsync` | `GET /v1/avatar/state` | アバターモード・衣装・省電力状態 |
| `SetPolicyAsync` | `POST /v1/policy` | `presence_mode` 等のライブ切替 |
| `SendChatAsync` | `POST /v1/chat` | チャット（`streamTts` で文単位ストリーミング発話） |
| `AskScreenAsync` | `POST /v1/sensory/screen_ask` | 画面への質問 |
| `StopTtsBargeInAsync` | `POST /v1/sensory/stop_tts` | Barge-In 停止 |
| `ApproveActionAsync` / `RollbackActionAsync` | `POST /v1/actions/{approve,rollback}` | 1 クリック承認／ロールバック |
| `SubscribeEventsAsync` | `GET /v1/events/stream` | SSE を型付きイベントで購読 |

HTTP エラーは `ReverieApiException`（`StatusCode` / `ErrorCode` / `RawBody`）で通知されます。

## 使用例（Godot ノード）

```csharp
using System;
using System.Threading;
using System.Threading.Tasks;
using Godot;
using Reverie.Client;

public partial class ReverieAvatarNode : Node
{
    private ReveriePartnerClient? _client;
    private CancellationTokenSource? _cts;
    private readonly LipSync50HzPlayer _lipSync = new();

    public override void _Ready()
    {
        _client = new ReveriePartnerClient(); // 既定: http://127.0.0.1:18090
        _cts = new CancellationTokenSource();
        _ = RunEventLoopAsync(_client, _cts.Token); // fire-and-forget（内部で例外処理）
    }

    // バックグラウンドスレッドで SSE を購読。Godot ノードには触れず、
    // スレッドセーフな LipSync50HzPlayer にだけ流し込む。
    private async Task RunEventLoopAsync(ReveriePartnerClient client, CancellationToken ct)
    {
        while (!ct.IsCancellationRequested)
        {
            try
            {
                await foreach (ReverieSseEvent evt in client.SubscribeEventsAsync(replay: 0, ct: ct).ConfigureAwait(false))
                {
                    _lipSync.IngestEvent(evt); // tts_speech_chunk / barge_in / gaze / emotion
                }
            }
            catch (OperationCanceledException)
            {
                break;
            }
            catch (Exception ex)
            {
                GD.PushWarning($"Reverie SSE disconnected: {ex.Message}");
            }

            try
            {
                await Task.Delay(TimeSpan.FromSeconds(2), ct).ConfigureAwait(false); // 再接続待ち
            }
            catch (OperationCanceledException)
            {
                break;
            }
        }
    }

    public override void _Process(double delta)
    {
        _lipSync.Update(delta); // 50 Hz 再生を進める（O(1)）

        double mouth = _lipSync.MouthOpen;      // 0..1
        string vowel = _lipSync.CurrentVowel;   // "n" | "a" | "i" | "u" | "e" | "o"
        var gaze = _lipSync.GazeTargetXY;       // (X, Y)? 画面座標
        string? emotion = _lipSync.CurrentEmotion;

        // 例: ここで VRM / Sprite のブレンドシェイプやパラメータへ反映
        // GetNode<AnimationTree>("AnimationTree").Set("parameters/mouth/blend_amount", mouth);
    }

    // UI ボタン等から（Godot のメインスレッドで呼ぶ）
    public async void OnSpeakPressed()
    {
        if (_client is null) return;
        try
        {
            var reply = await _client.SendChatAsync("こんにちは！", streamTts: true);
            GD.Print(reply.Reply);
        }
        catch (ReverieApiException ex)
        {
            GD.PushWarning($"Reverie API error {ex.StatusCode}: {ex.ErrorCode}");
        }
    }

    public async void OnBargeInPressed()
    {
        _lipSync.StopBargeIn(); // ローカルは即時に口を閉じる
        if (_client is not null)
        {
            try { await _client.StopTtsBargeInAsync(); }
            catch (Exception ex) { GD.PushWarning(ex.Message); }
        }
    }

    public override void _ExitTree()
    {
        _cts?.Cancel();
        _cts?.Dispose();
        _cts = null;
        _client?.Dispose(); // 冪等
        _client = null;
    }
}
```

## `LipSync50HzPlayer` の挙動

- `IngestEvent(evt)`: `tts_speech_chunk` をキューへ追加。`tts_stop` / `barge_in` / `stop_tts` で即停止。全イベントの `gaze_target_xy` と `emotion` を保持します。
- `Update(delta)`: 経過時間ぶん 20 ms/サンプルでキュー内チャンクを連結再生し、`MouthOpen` を `[0, 1]` で補間します。`viseme_peaks`（`aa/a`, `ii/i`, `uu/u`, `ee/e`, `oo/o`, `sil/n` を正規化）から `CurrentVowel` を決定します。
- `StopBargeIn()`: キューを破棄し口を閉じます（停止済み発話の遅延チャンクは無視）。
- `MouthGain`: エンベロープの倍率（既定 `1.0`）。モデルに合わせて調整できます。
- すべてのプロパティは `lock` で保護されており、SSE スレッドと `_Process` から同時に使えます。

## 注意事項

- Godot のノード／シーンツリー操作はメインスレッドのみで行ってください（SSE ループ内で触らない）。
- `SubscribeEventsAsync` の `replay` は再接続時の過去イベント再生用です。再生済みの音声チャンクが再度届くと再生され得るため、通常は `0` のままにしてください（キュー内の重複のみ無視されます）。
- 秘密情報（トークン・個人パス）をクライアント側へ埋め込まないでください。承認トークンは `ApproveActionAsync` の引数としてのみ扱います。
