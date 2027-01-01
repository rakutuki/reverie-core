# reverie-core Horizon 2 / Step 3D-1 技術仕様書 — 追加依存ゼロの `d3d11.dll` + DirectComposition パーピクセル透過・クリック貫通 3D VRM デスクトップオーバーレイ PoC（`reverie.overlay_3d`）

- **対象フェーズ**: Horizon 2 / **Step 3D-1**（透過デスクトップ 3D VRM 描画・クリック貫通・SSE 口パク／感情／`embodied_state` 基本連動・ゲーム時 2.5D 自動退避）
- **前提ベースライン**: `v0.12.0`（公開 `da06b69` / ローカル `abcb199`）および WebGL2 モジュール物理拡張（`fa992f6`）
- **上位参照規約**: `GEMINI.md` §1・§2.1・§2.2、`docs/00_MASTER_ARCHITECTURE.md` §5.3〜§6

---

## 1. 目的と Step 3D-1 のスコープ定義

長期目標（Horizon 2）である **「画面の中で一緒に生きているように動き、今何をしているかが視覚的にも伝わる 3D 相棒」** に向けて、3 段階ロードマップ（Step 3D-1 → 3D-2 → 3D-3）の土台となる **Step 3D-1（透過デスクトップ 3D VRM 描画サイドカー `reverie.overlay_3d`）** の技術仕様を定義する。

### 1.1 なぜ WebView2 ではなく `d3d11.dll` + `dcomp.dll` ネイティブサイドカーか
既存の 2.5D `Win32MascotOverlay` が使用する `UpdateLayeredWindow`（GDI メモリ DC）は CPU ラスタ画像専用であり、ハードウェア 3D スワップチェーンを直接透過合成できない。一方、WebView2（Chromium 常駐）をオーバーレイのためだけに抱えると `180〜300 MB` の常駐 RAM 肥大が発生し、`reverie-core` の軽量哲学に反する。

Windows 10/11 に 100% 標準搭載されている **`d3d11.dll` + `dxgi.dll` + `d3dcompiler_47.dll` + `dcomp.dll`（DirectComposition）+ `gdiplus.dll`** を Python 標準ライブラリ `ctypes` から直接駆動することで、**追加 `pip` 依存ゼロ（`0` packages）** のまま GPU ハードウェアアクセラレーションによるパーピクセル透過・100% マウス貫通の 3D VRM デスクトップマスコットを実現する。

### 1.2 Step 3D-1（今回）と Step 3D-2 / 3D-3（次段階以降）の明確な責務境界

| 段階 | 到達目標とスコープ |
| :--- | :--- |
| **Step 3D-1（本仕様書）** | **「まずデスクトップ透過オーバーレイとして美しく軽く描画され、2.5D と同じ感覚で常駐・会話できること」**<br>・`WS_EX_NOREDIRECTIONBITMAP` + DirectComposition + Premultiplied Alpha による縁黒ずみゼロの透過 3D VRM 0.x/1.0 MToon 描画<br>・`Alt+Shift+L` 100% クリック貫通＋マウス接近時ゴーストフェード、ドラッグ移動・足元基準拡縮・マルチモニタ座標保存<br>・GPU 側モーフブレンド＋スキニングによる超低 CPU 負荷（`< 1%` CPU、Private RAM `< 75 MB`）<br>・`:18090` SSE 完全同期（50 Hz 5母音口パク、全 22 感情、2 パス `VRMC_node_constraint`、NatuPy バスト揺れ、`embodied_state` 頭部／視線連動）<br>・2.5D 既定維持＋GUI/HUD/チャットからの `2.5D ⇄ 3D` ワンクリック切替＋**3D ゲーム稼働時の `0 MB` 自動退避（2.5D 12fps へ自動フォールバック）** |
| **Step 3D-2（次段階）** | 透明ステージゾーン（例: `900×650 px`）内での左右歩行・横／後ろ向き回転・着座ポーズ遷移と、`VRMC_springBone`（髪・スカート・リボン揺れ）の統合 |
| **Step 3D-3（将来段階）** | `embodied_state`（`searching` / `thinking` / `eureka` 等）と全身モーション・小物演出が連動する「生きている仕草」および `./sdk/godot_csharp/` 上位外部身体との共通プロトコル連携 |

---

## 2. リソース予算とコア不変条件の保護

| 項目 | 契約上限 / 不変条件 | Step 3D-1 での技術的担保策 |
| :--- | :--- | :--- |
| **追加パッケージ依存** | **ゼロ**（Python `stdlib` + `psutil` のみ） | Windows 標準システム DLL 5 種（`d3d11`, `dxgi`, `d3dcompiler_47`, `dcomp`, `gdiplus`）の `ctypes` 64-bit COM vtable 直呼び出しのみで完結 |
| **既定モード（Out-of-the-Box）** | **2.5D（`Win32MascotOverlay` `~21.4 MB`）維持** | `overlay.local.json` の `backend` 既定値は `"25d"` とし、2.5D 選択時は `reverie.overlay_3d` プロセス自体を起動しない（追加消費 **`0 MB`**） |
| **`reverie.overlay_3d` RAM** | **`< 75 MB`**（非表示／ゲーム退避時 **`0 MB`**） | GLB 生バイト列は不変 GPU バッファ（`D3D11_USAGE_IMMUTABLE`）転送直後に解放して `gc.collect()` を実行し、Python ヒープに数万頂点の複製配列を残さない |
| **CPU / GPU 常駐負荷** | アイドル CPU **`< 1.0%`**、統合 GPU 負荷 **`< 3%`** | 頂点モーフ合成と 4 ボーンスキニングを **100% GPU（`vs_5_0`）** で実行。Python 側は毎フレーム約 150 ノードの行列更新（`< 0.4 ms/frame`）のみ行い、無発話・無変化時は `30 fps -> 15 fps` へ自動省電力スロットル |
| **3D ゲーム競合ゼロ保証** | `IMMERSIVE_LOCK` 時に VRAM / GPU 競合 **`0`** | `auto_power_save_in_game=True` 時、ゲーム検知で 3D プロセスを即座に終了（VRAM / RAM 完全解放 `0 MB`）し、`21.4 MB` の 2.5D オーバーレイ（12 fps）へ自動退避、ゲーム終了後に自動復帰 |
| **ハンドル・COM リーク** | クローズ `< 100 ms`、**`ΔGDI == 0, ΔUSER == 0`**、全 COM `Release()` | 逆順 `Release()` デストラクタ管理と `WARP` オフスクリーン CI テストでリークゼロを強制検証 |

---

## 3. 実機検証済み Win32 + DXGI + D3D11 + DirectComposition 透過合成パイプライン

Windows 11（Build `26300` / `Intel(R) Arc(TM) GPU`）実機にて `ctypes` 単体で全 `HRESULT == 0x0 (S_OK)` を実証済みの COM 初期化シーケンスと GUID・vtable 契約を以下に固定する。

### 3.1 実機検証済み COM IID および vtable インデックス表（64-bit `WINFUNCTYPE` 厳守）

> **注意**: 64-bit Windows の `ctypes` では、すべての DLL 関数および COM メソッドでポインタ引数の `argtypes`（`ctypes.c_void_p` / `ctypes.POINTER(...)`）を省略すると上位 32-bit が切り詰められてクラッシュまたは `E_NOINTERFACE` となるため、必ず全シグネチャを明示バインドすること。

| インターフェース / DLL | 実機検証済み UUID（`uuid.UUID(...).bytes_le`） | 使用メソッドと正確な vtable インデックス |
| :--- | :--- | :--- |
| `IUnknown` | `00000000-0000-0000-C000-000000000046` | `[0] QueryInterface`, `[1] AddRef`, `[2] Release` |
| `IDXGIDevice` (`dxgi.dll`) | `54ec77fa-1377-44e6-8c32-88fd5f44c84c` | `ID3D11Device.QueryInterface` で取得し `DCompositionCreateDevice` に渡す |
| `IDXGIFactory2` (`dxgi.dll`) | `50c83a1c-e072-4c48-87b0-3630fa36a6d0` | `CreateDXGIFactory2(0, ...)` で取得、`[24] CreateSwapChainForComposition` |
| `IDXGISwapChain1` | スワップチェーン返却ポインタ | `[8] Present(SyncInterval, Flags)`, `[9] GetBuffer(0, IID_ID3D11Texture2D, ...)`、`[13] ResizeBuffers` |
| `ID3D11Texture2D` (`d3d11.dll`) | `6f15aaf2-d208-4e89-9ab4-489535d34f9c` | バックバッファ・デプスバッファ・GDI+ デコード済み BGRA8 テクスチャ・モーフテクスチャ |
| `ID3D11Device` (`d3d11.dll`) | `D3D11CreateDevice`（`Flags=0x20` `BGRA_SUPPORT`, `SDKVersion=7`） | `[3] CreateBuffer`, `[5] CreateTexture2D`, `[7] CreateShaderResourceView`, `[9] CreateRenderTargetView`, `[10] CreateDepthStencilView`, `[11] CreateInputLayout`, `[12] CreateVertexShader`, `[15] CreatePixelShader`, `[20] CreateBlendState`, `[21] CreateDepthStencilState`, `[22] CreateRasterizerState`, `[23] CreateSamplerState` |
| `IDCompositionDevice` (`dcomp.dll`) | **`C37EA93A-E7AA-450D-B16F-9746CB0407F3`**（※末尾 `46CB0407F3` 厳守） | `[3] Commit()`, `[6] CreateTargetForHwnd(hwnd, topmost=1, &target)`, `[7] CreateVisual(&visual)` |
| `IDCompositionTarget` | `CreateTargetForHwnd` 返却ポインタ | `[3] SetRoot(visual)` |
| `IDCompositionVisual` | `CreateVisual` 返却ポインタ | `[15] SetContent(swapchain)` |
| `ID3DBlob` (`d3dcompiler_47.dll`) | `D3DCompile` 返却ポインタ | `[3] GetBufferPointer()`, `[4] GetBufferSize()` |

### 3.2 パーピクセル透過ウィンドウ＆クリック貫通の構成

1. **ウィンドウ生成（`CreateWindowExW`）**:
   - スタイル: `WS_POPUP`（`0x80000000`、タイトルバー・枠なし）。
   - 拡張スタイル（ロック＝クリック貫通時、既定）:
     `WS_EX_NOREDIRECTIONBITMAP (0x00200000) | WS_EX_TOPMOST (0x00000008) | WS_EX_TOOLWINDOW (0x00000080) | WS_EX_LAYERED (0x00080000) | WS_EX_TRANSPARENT (0x00000020) | WS_EX_NOACTIVATE (0x08000000)`。
   - **`WS_EX_NOREDIRECTIONBITMAP` の役割**: DWM の不透明 GDI リダイレクションサーフェスを無効化し、DirectComposition ビジュアルツリーにバインドした `DXGI_ALPHA_MODE_PREMULTIPLIED`（`1`）の Flip モデルスワップチェーン（`DXGI_SWAP_EFFECT_FLIP_SEQUENTIAL = 3`, `DXGI_FORMAT_B8G8R8A8_UNORM = 87`, `BufferCount = 2`）をデスクトップと直接アルファ合成させる。
   - **アンロック時（ドラッグ移動・ホイール拡縮・右クリックメニュー操作モード）**:
     `Alt+Shift+L`（または GUI／トレイ／チャット指示）で `WS_EX_TRANSPARENT` を外すことでマウス入力を受け取り、`SetWindowPos` によるゼロ再確保ドラッグ移動・足元（下端中央）アンカー基準のホイール拡縮（`50%〜150%`）・右クリックコンテキストメニューを既存 2.5D と完全同一の操作感で提供する。
   - **ロック時のホバー・ゴーストフェード**:
     `hover_fade_when_locked=True` かつロック中、`100 ms` タイマーで `GetCursorPos` がウィンドウ内のキャラクター描画バウンディング領域に入ったことを検知すると、シェーダ定数バッファの `u_globalOpacity` を滑らかに `opacity -> opacity * 0.28` へ減衰させ、背後のコードやボタンの視認性を確保する。

---

## 4. Python オーバーヘッドを極小化する GPU 主導 VRM 0.x / 1.0 描画設計

純粋 Python（NumPy 不使用）で 60,000 ポリゴン級の VRM を軽快に動かす最大の鍵は、**「頂点数（$O(V)$、数万要素）のループを Python で 1 回も毎フレーム回さず、ボーン・ノード数（$O(N)$、約 150 要素）だけを Python で更新する」** アーキテクチャにある。

### 4.1 ロード時 1 回限りのバイナリ転送（`overlay_3d/vrm_loader.py`）

1. **ゼロコピー GLB チャンク解析（`struct` + `memoryview` + `array('f')`）**:
   - GLB ヘッダ（Magic `0x46546C67`, Version `2`）、JSON チャンク、BIN チャンクを検証し、`vrm_webgl_lite.js` と同じ境界チェック（`MAX_ACC_ELEMS`, `MAX_NODES`, `sparse` アクセサ対応、正規化整数アクセサ対応）で頂点属性を読み出す。
   - テクスチャ画像は `gdiplus.dll`（`shlwapi.SHCreateMemStream` → `GdipCreateBitmapFromStream` → `GdipBitmapLockBits(PixelFormat32bppARGB)`）でデコードする。リトルエンディアン x64 上の `PixelFormat32bppARGB` メモリ配列（`B, G, R, A`）は **`DXGI_FORMAT_B8G8R8A8_UNORM`（`87`）と 1 バイト単位で完全一致** するため、Python でのピクセル変換ループ無しにそのまま `CreateTexture2D` へ一発転送できる。
2. **GPU モーフターゲット・デルタテクスチャの構築（毎フレームの CPU 頂点加算ゼロ化）**:
   - 各プリミティブが持つモーフターゲット（`POSITION` 差分、最大 `32` ターゲット：5 母音 `aa/ih/ou/ee/oh`＋瞬き `blink/blinkLeft/blinkRight`＋主要感情モーフ）を、ロード時に **`DXGI_FORMAT_R32G32B32A32_FLOAT` の不変 2D テクスチャ（または `Buffer<float4>` SRV）** として GPU VRAM へアップロードする。
   - 毎フレーム Python が GPU に送るのは、**「現在重みが `> 0.001` になっているアクティブモーフの `(slot_index, weight)` 配列（最大 16 個＝わずか 128 バイトの Constant Buffer）」のみ** とする。`vs_5_0` 側で `uint vid : SV_VertexID` を使ってアクティブな `1〜4` 個のモーフ差分だけをフェッチ加算することで、CPU 負荷を実質 `0.0 ms` にする。
3. **ロード完了後の即時メモリ解放**:
   - GPU バッファ（`D3D11_USAGE_IMMUTABLE`）生成後、Python 側の生 `BIN` バイト列および一時頂点配列への参照を即座に破棄して `gc.collect()` を呼び、常駐 Private RAM を `< 75 MB` に抑え込む。

### 4.2 HLSL Shader Model 5.0（`vs_5_0` / `ps_5_0`）MToon シェーダ仕様（`overlay_3d/hlsl_mtoon.py`）

`vrm_webgl_lite.js` と視覚・数式互換のシェーダを `d3dcompiler_47.dll`（`D3DCompile`）で実行時コンパイルする。

1. **座標系変換（glTF 右手系 → D3D11 クリップ空間 `[0, 1]` Z）**:
   - glTF / VRM の右手座標系（`+Y` 上、VRM 1.0 `+Z` 前面／VRM 0.x `-Z` 前面は既存の `_rootYaw = PI` で統一）のままワールド・ビュー変換を行い、射影行列のみ D3D11 の深度範囲 $z_{ndc} \in [0, 1]$（OpenGL の $[-1, 1]$ ではなく `zn / (zn - zf)` 系右手透視射影）およびテクスチャ UV（glTF 標準の左上原点と D3D11 テクスチャ座標は一致）に合わせる。
2. **Vertex Shader（`vs_5_0`）**:
   - `SV_VertexID` によるアクティブモーフ加算 → 4 ボーンスキニング（ボーン行列は `cbuffer` または `Texture2D<float4>` `4 x N_joints` から `Load`）→ ワールド座標・法線・クリップ座標出力。
3. **Pixel Shader（`ps_5_0` — Premultiplied Alpha MToon）**:
   - ベースカラー × テクスチャサンプリング。`alphaMode == "MASK"` 時は `clip(c.a - u_alphaCutoff)`。
   - トゥーン陰影 `smoothstep`（`shadeToony`, `shadingShiftFactor`）× `shadeColorFactor` ＋ 半球環境光（空色・地面色補間）＋ フレネルリムライト（`parametricRimColorFactor`）。
   - **Premultiplied Alpha 出力（DirectComposition 透過の核心）**:
     ```hlsl
     float outA = (u_alphaMode == 2) ? (c.a * u_globalOpacity) : u_globalOpacity;
     return float4(rgb * outA, outA);
     ```
   - クリアカラーは `float4(0.0, 0.0, 0.0, 0.0)`（完全透明）、不透明／マスク描画後、半透明プリミティブ（`alphaMode == "BLEND"`）を背面→前面順かつ `SrcBlend = D3D11_BLEND_ONE, DestBlend = D3D11_BLEND_INV_SRC_ALPHA, SrcBlendAlpha = D3D11_BLEND_ONE, DestBlendAlpha = D3D11_BLEND_INV_SRC_ALPHA` で描画することで、背景に黒や白のフリンジ（縁取り汚れ）が一切出ない美しい透過合成を実現する。

### 4.3 毎フレーム `< 0.4 ms` のノード姿勢・拘束・物理・SSE 同期（`overlay_3d/pose_and_sse.py`）

`vrm_webgl_lite.js`（`v0.9.1`〜`v0.12.0`）および `natupy_lite.js`（`fa992f6`）で検証済みのロジックを Python 標準ライブラリ（事前確保済み固定長リストによる Zero-GC 演算）へ移植する。

1. **VRM 1.0 / 0.x 完全準拠の姿勢・表情・拘束**:
   - 自然な A ポーズ腕下げ角（`_calcArms` 修正済み符号）、呼吸による胸郭・脊柱・肩の微細揺れ。
   - 全 22 感情プリセット（`neutral, warm, gentle, cheerful, happy, relaxed, proud, curious, surprised, sleepy, worried, sad, angry, shy, serious, focused, jitome, teasing, sparkle, excited, smug, teary`）および VRM 1.0 `overrideBlink` / `overrideMouth` / `overrideLookAt` 完全準拠。
   - **2 パス連鎖 `VRMC_node_constraint-1.0`（`roll` / `aim` / `rotation`）**: ツイストボーンや袖・肩拘束を残差 `< 0.1°` で収束させる。
   - **Zero-GC NatuPy バスト物理**: モデルにバスト揺れボーン（`bust_l`/`bust_r` または `J_Sec_L_Bust1` 等）が存在する場合、呼吸・振り向き・`eureka` バウンスの慣性加速度に応じた 2 次バネ減衰揺れを適用する。
2. **`:18090/v1/events/stream` SSE リアルタイム連動**:
   - `tts_speech_chunk` / `partner_reply` / `tts_stop`: 50 Hz 5 母音（`aa/ih/ou/ee/oh`）口パクと即時閉口（`Alt+Shift+X`）。
   - **`embodied_state`（Step 3D-1 基本連動 → Step 3D-2/3D-3 への布石）**:
     - `searching`: `serious` 表情＋頭部・眼球の水平スキャン回転
     - `thinking`: `curious` 表情＋小首かしげ（頭ロール角）＋斜め上視線
     - `eureka`: `sparkle` 表情＋軽快な上半身バウンス
     - `listening`: ユーザー正面への視線・頭部ロックと微細な頷き
     - `consolidating`: `sleepy` 表情＋ゆったりした呼吸周期
     - `idle_wander`: 長時間静穏時の自然な横向き視線・上半身ヨー回転（2D では不可能な立体角度変化の第一歩！）
   - `avatar_config_updated` / `avatar_state_change` / `overlay_state_updated`: プロファイル（衣装 VRM）のライブホットスワップ、ロック切替、座標リセット、終了指示に即応。
3. **吹き出し＆ミニ状態ピルの軽量オーバーレイ表示**:
   - 返信テキスト吹き出しや `embodied_state` バッジ（`調査中...` / `思考中...` / `発見！`）は、GDI+ で小さな `BGRA8` テクスチャクワッドへラスタライズして 3D キャラクター頭上／肩口にビルボード合成する（テキスト変化時のみテクスチャ更新するため毎フレーム負荷 `0`）。

---

## 5. デーモン・GUI・ランチャー統合と 2.5D ⇄ 3D 安全切替

1. **設定スキーマ拡張（後方互換 100% 維持）**:
   - `runtime/overlay.local.json` に `"backend": "25d" | "3d_vrm"`（既定 `"25d"`）を追加する。
   - 選択中のアバタープロファイルに `.vrm` / `.glb` が未登録の状態で `"3d_vrm"` が指定された場合は、組み込みのプロシージャル 3D マスコットメッシュ（軽量カプセル＋目／口モーフ付きのゼロ外部資産フォールバックモデル）を描画するか、ユーザー設定に応じて 2.5D へ安全フォールバックする（OSS クローン直後でも個人 VRM 無しで 100% 動作確認・自動テスト可能！）。
2. **ランチャー・API・チャット・GUI 統合**:
   - 新規 ASCII+CRLF バッチ `OPEN-REVERIE-OVERLAY-3D.bat`（`pythonw.exe -m reverie.overlay_3d` 起動）を追加し、既存 `OPEN-REVERIE-OVERLAY.bat` も `--3d` フラグまたは設定値 `"backend": "3d_vrm"` に応じて透過的に起動先を切り替えられるようにする。
   - `POST /v1/overlay/config`（`{"backend": "3d_vrm" | "25d", ...}`）、チャット指示（「3Dオーバーレイに切り替えて」「2Dマスコットに戻して」「switch overlay to 3D / 2.5D」）、および Native Partner GUI / Web HUD のオーバーレイ設定からワンクリックで `2.5D ⇄ 3D` をホットスイッチ可能にする（切替時は旧プロセスを `< 100 ms` で完全終了してから新プロセスを起動し、二重起動を単一インスタンス Mutex で防止）。
3. **3D ゲーム自動省電力退避**:
   - デーモンが 3D ゲーム（`IMMERSIVE_LOCK`）を検知した際、`backend == "3d_vrm"` かつ `auto_power_save_in_game == True` であれば `reverie.overlay_3d` を一時停止終了（`0 MB`）して `Win32MascotOverlay`（2.5D 12fps）へ自動退避し、ゲーム終了後に自動で `3d_vrm` へ復帰する。

---

## 6. オフスクリーン `WARP` 自動検証と受入基準（Suite #21）

新規テストスイート `tests/test_phase13_step3d1_d3d11_dcomp_vrm_overlay.py`（Suite #21）を追加し、デスクトップにウィンドウをちらつかせず（`--offscreen-test`、`D3D_DRIVER_TYPE_WARP` / オフスクリーン `ID3D11Texture2D` レンダーターゲット＋`D3D11_USAGE_STAGING` ピクセルリードバック）決定論的に以下を検証する：

1. **Check 1（D3D11 + DirectComposition + HLSL `vs_5_0`/`ps_5_0` コンパイル＆Premultiplied 透過ピクセル検証）**:
   - 追加依存ゼロでデバイス・シェーダ・パイプラインが初期化でき、合成テスト用 VRM 1.0（スキニング＋モーフ＋MToon `MASK`/`BLEND`＋`VRMC_node_constraint` 付きインメモリ生成 `.glb`）をオフスクリーン描画した際、**背景ピクセルが完全透明 `(R=0, G=0, B=0, A=0)` かつキャラクター領域に非ゼロ Premultiplied RGBA ピクセルが描画されること**、さらに `aa` 口パクモーフおよび `embodied_state="searching"` ヨー回転で頂点投影ピクセルが変化すること。
2. **Check 2（`WS_EX_NOREDIRECTIONBITMAP | WS_EX_TRANSPARENT` 貫通フラグ・ホバーフェード・COM/GDI/USER リークゼロ検証）**:
   - 非表示オフスクリーン HWND に対する DirectComposition ターゲット／ビジュアル接続とロック切替、複数回の生成→描画→`close()` 反復で **`close() < 100 ms`・`ΔGDI == 0`・`ΔUSER == 0`・Private RAM `< 75 MB`** を満たすこと。
3. **Check 3（デーモン `2.5D ⇄ 3D` 切替・3D ゲーム自動 2.5D 退避・公開衛生）**:
   - `/v1/overlay/config` および `/v1/chat` からの `backend: "25d" <-> "3d_vrm"` 切替、`IMMERSIVE_LOCK` 遷移時の 3D→2.5D 自動省電力退避＆復帰、`OPEN-REVERIE-OVERLAY-3D.bat` の純粋 ASCII+CRLF、および `test_oss_release_readiness.py` 違反 `0` 件（全 21 スイート `cp932` PASS）。
