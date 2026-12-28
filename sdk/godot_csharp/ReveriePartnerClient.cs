// ReveriePartnerClient.cs
//
// Single-file async client SDK for the reverie-core local partner daemon
// (loopback HTTP / SSE event bus, default http://127.0.0.1:18090).
//
// Target : .NET 8 / C# 12 (Godot 4 .NET). Zero external NuGet dependencies:
//          only System.*, System.Net.Http and System.Text.Json are used.
//
// Contents:
//   * ReverieApiException       - structured HTTP error.
//   * Response records          - ReverieStatusResponse, AvatarStateResponse, ReverieChatResponse,
//                                 VisemePeak, AudioMeta, ReverieSseEvent.
//   * ReveriePartnerClient      - REST helpers + SubscribeEventsAsync (SSE -> IAsyncEnumerable).
//   * LipSync50HzPlayer         - thread-safe 50 Hz lip-sync / gaze / emotion state machine that can be
//                                 driven directly from Godot's _Process(double delta).

#nullable enable

using System;
using System.Collections.Generic;
using System.Globalization;
using System.IO;
using System.Net.Http;
using System.Net.Http.Headers;
using System.Runtime.CompilerServices;
using System.Text;
using System.Text.Json;
using System.Threading;
using System.Threading.Tasks;

namespace Reverie.Client;

/// <summary>
/// Raised when the reverie-core daemon answers with a non-success HTTP status code.
/// </summary>
public sealed class ReverieApiException : Exception
{
    /// <summary>Gets the HTTP status code returned by the daemon.</summary>
    public int StatusCode { get; }

    /// <summary>Gets the machine-readable error code (the <c>error</c> field of the JSON body), if any.</summary>
    public string? ErrorCode { get; }

    /// <summary>Gets the raw response body (possibly empty).</summary>
    public string RawBody { get; }

    /// <summary>Creates a new <see cref="ReverieApiException"/>.</summary>
    /// <param name="statusCode">HTTP status code.</param>
    /// <param name="errorCode">Machine-readable error code, or <c>null</c>.</param>
    /// <param name="message">Human-readable message.</param>
    /// <param name="rawBody">Raw response body.</param>
    public ReverieApiException(int statusCode, string? errorCode, string message, string rawBody)
        : base(message)
    {
        StatusCode = statusCode;
        ErrorCode = errorCode;
        RawBody = rawBody ?? string.Empty;
    }
}

/// <summary>Typed view of <c>GET /v1/status</c>. The untouched JSON is available via <see cref="Raw"/>.</summary>
/// <param name="Status">Overall status string (normally <c>"ok"</c>).</param>
/// <param name="Version">Daemon version string.</param>
/// <param name="UptimeSeconds">Daemon uptime in seconds.</param>
/// <param name="FocusState">Current user focus state (e.g. <c>IMMERSIVE_LOCK</c>).</param>
/// <param name="ActiveProject">Detected active project, if any.</param>
/// <param name="EngramOnline">Whether the upstream brain backend is reachable.</param>
/// <param name="PendingActionsCount">Number of actions waiting for approval.</param>
/// <param name="PendingProposalsCount">Number of pending ambient proposals.</param>
/// <param name="SseSubscribers">Number of connected SSE subscribers.</param>
/// <param name="Raw">Full JSON payload.</param>
public sealed record ReverieStatusResponse(
    string Status,
    string? Version,
    double UptimeSeconds,
    string? FocusState,
    string? ActiveProject,
    bool EngramOnline,
    int PendingActionsCount,
    int PendingProposalsCount,
    int SseSubscribers,
    JsonElement Raw);

/// <summary>Typed view of <c>GET /v1/avatar/state</c>. Missing fields fall back to neutral defaults.</summary>
/// <param name="Status">Overall status string.</param>
/// <param name="Mode">Avatar render mode (<c>layered_25d</c> or <c>procedural_2d</c>).</param>
/// <param name="Outfit">Active outfit identifier, if reported.</param>
/// <param name="AvailableOutfits">Outfits that can be selected.</param>
/// <param name="PowerSaverActive">Whether the game-aware power saver is active.</param>
/// <param name="VrmAvailable">Whether a VRM asset slot is available.</param>
/// <param name="Raw">Full JSON payload.</param>
public sealed record AvatarStateResponse(
    string Status,
    string? Mode,
    string? Outfit,
    IReadOnlyList<string> AvailableOutfits,
    bool PowerSaverActive,
    bool VrmAvailable,
    JsonElement Raw);

/// <summary>Typed view of the <c>POST /v1/chat</c> response.</summary>
/// <param name="Status">Overall status string.</param>
/// <param name="Route">Internal route that handled the message (chat, screen_query, ...).</param>
/// <param name="Reply">Partner reply text.</param>
/// <param name="Emotion">Emotion tag accompanying the reply.</param>
/// <param name="EngramOnline">Whether the upstream brain was online, when reported.</param>
/// <param name="FirstAudioReadyMs">Time to first audio when streaming TTS was requested.</param>
/// <param name="Raw">Full JSON payload.</param>
public sealed record ReverieChatResponse(
    string Status,
    string? Route,
    string Reply,
    string? Emotion,
    bool? EngramOnline,
    double? FirstAudioReadyMs,
    JsonElement Raw);

/// <summary>A viseme (mouth shape) peak inside one speech chunk.</summary>
/// <param name="TimeMs">Offset from the start of the chunk, in milliseconds.</param>
/// <param name="Viseme">Raw viseme label as sent by the daemon.</param>
/// <param name="Weight">Relative strength in [0, 1].</param>
public sealed record VisemePeak(double TimeMs, string Viseme, double Weight);

/// <summary>Audio-derived lip-sync metadata attached to <c>tts_speech_chunk</c> events.</summary>
/// <param name="RmsEnvelope50Hz">RMS loudness envelope sampled at 50 Hz (one value per 20 ms).</param>
/// <param name="VisemePeaks">Viseme peaks, ordered by time.</param>
/// <param name="DurationMs">Chunk duration in milliseconds, when reported.</param>
public sealed record AudioMeta(
    IReadOnlyList<float> RmsEnvelope50Hz,
    IReadOnlyList<VisemePeak> VisemePeaks,
    double? DurationMs);

/// <summary>One server-sent event from <c>/v1/events/stream</c>.</summary>
/// <param name="Id">SSE <c>id:</c> value (empty when absent).</param>
/// <param name="EventType">Event type (SSE <c>event:</c> or the JSON <c>event_type</c>).</param>
/// <param name="RawJson">Raw JSON payload from the <c>data:</c> lines.</param>
/// <param name="UtteranceId">Utterance identifier of a speech chunk.</param>
/// <param name="ChunkIndex">Zero-based chunk index inside the utterance.</param>
/// <param name="IsFinalChunk">Whether this is the final chunk of the utterance.</param>
/// <param name="AudioMeta">Lip-sync metadata, if present.</param>
/// <param name="GazeTargetXY">Screen-space gaze target, if present.</param>
/// <param name="Emotion">Emotion tag (<c>emotion</c> or <c>emotion_hint</c>), if present.</param>
/// <param name="SpeechText">Text being spoken / displayed, if present.</param>
/// <param name="CommittedText">Committed (final) text, if present.</param>
public sealed record ReverieSseEvent(
    string Id,
    string EventType,
    string RawJson,
    string? UtteranceId,
    int ChunkIndex,
    bool IsFinalChunk,
    AudioMeta? AudioMeta,
    (double X, double Y)? GazeTargetXY,
    string? Emotion,
    string? SpeechText,
    string? CommittedText)
{
    /// <summary>
    /// Builds an event from one SSE frame. Never throws: malformed JSON yields an event that only
    /// carries <see cref="Id"/>, <see cref="EventType"/> and <see cref="RawJson"/>.
    /// </summary>
    /// <param name="id">SSE <c>id:</c> value.</param>
    /// <param name="eventName">SSE <c>event:</c> value.</param>
    /// <param name="data">Joined <c>data:</c> payload.</param>
    /// <returns>The strongly-typed event.</returns>
    public static ReverieSseEvent FromFrame(string id, string eventName, string data)
    {
        string type = eventName;
        try
        {
            using JsonDocument doc = JsonDocument.Parse(data);
            JsonElement root = doc.RootElement;
            if (root.ValueKind != JsonValueKind.Object)
            {
                return new ReverieSseEvent(id, type, data, null, 0, false, null, null, null, null, null);
            }

            if (string.IsNullOrEmpty(type))
            {
                type = ReverieJson.GetString(root, "event_type", false)
                    ?? ReverieJson.GetString(root, "type", false)
                    ?? "message";
            }

            AudioMeta? audio = null;
            if (ReverieJson.TryGet(root, "audio_meta", true, out JsonElement am))
            {
                audio = ReverieJson.ParseAudioMeta(am);
            }

            (double X, double Y)? gaze = null;
            if (ReverieJson.TryGet(root, "gaze_target_xy", true, out JsonElement gz))
            {
                gaze = ReverieJson.ParseGaze(gz);
            }

            return new ReverieSseEvent(
                id,
                type,
                data,
                ReverieJson.GetString(root, "utterance_id", true),
                ReverieJson.GetInt(root, "chunk_index", true) ?? 0,
                ReverieJson.GetBool(root, "is_final_chunk", true) ?? false,
                audio,
                gaze,
                ReverieJson.GetString(root, "emotion", true) ?? ReverieJson.GetString(root, "emotion_hint", true),
                ReverieJson.GetString(root, "speech_text", true),
                ReverieJson.GetString(root, "committed_text", true));
        }
        catch (JsonException)
        {
            return new ReverieSseEvent(id, string.IsNullOrEmpty(type) ? "message" : type, data, null, 0, false, null, null, null, null, null);
        }
    }
}

/// <summary>
/// Async client for the reverie-core partner daemon (loopback REST + SSE).
/// All requests are loopback-only on the server side; no credentials are required.
/// </summary>
public sealed class ReveriePartnerClient : IDisposable
{
    /// <summary>Default loopback base URL of the reverie-core daemon.</summary>
    public const string DefaultBaseUrl = "http://127.0.0.1:18090";

    private const int MaxSseFrameChars = 4 * 1024 * 1024;

    private static readonly JsonSerializerOptions JsonOpts = new()
    {
        PropertyNamingPolicy = null,
        DefaultIgnoreCondition = System.Text.Json.Serialization.JsonIgnoreCondition.Never,
    };

    private readonly HttpClient _http;
    private readonly bool _ownsHttpClient;
    private readonly TimeSpan _requestTimeout;
    private readonly Uri _baseUri;
    private readonly object _disposeLock = new();
    private volatile bool _disposed;

    /// <summary>Creates a client.</summary>
    /// <param name="baseUrl">Daemon base URL; defaults to <see cref="DefaultBaseUrl"/>.</param>
    /// <param name="httpClient">Optional injected <see cref="HttpClient"/> (not disposed by this client).</param>
    /// <param name="requestTimeout">Per-request timeout for REST calls (default 30 s). SSE streams remain open until cancelled.</param>
    /// <exception cref="ArgumentException">The URL is not an absolute http(s) URL.</exception>
    public ReveriePartnerClient(string? baseUrl = null, HttpClient? httpClient = null, TimeSpan? requestTimeout = null)
    {
        string url = string.IsNullOrWhiteSpace(baseUrl) ? DefaultBaseUrl : baseUrl.Trim();
        if (!Uri.TryCreate(url, UriKind.Absolute, out Uri? parsed)
            || (parsed.Scheme != Uri.UriSchemeHttp && parsed.Scheme != Uri.UriSchemeHttps))
        {
            throw new ArgumentException("baseUrl must be an absolute http(s) URL.", nameof(baseUrl));
        }

        _baseUri = new Uri(parsed.AbsoluteUri.EndsWith('/') ? parsed.AbsoluteUri : parsed.AbsoluteUri + "/");
        _requestTimeout = requestTimeout ?? TimeSpan.FromSeconds(30);
        if (httpClient is null)
        {
            _http = new HttpClient { Timeout = Timeout.InfiniteTimeSpan };
            _ownsHttpClient = true;
        }
        else
        {
            _http = httpClient;
            _ownsHttpClient = false;
        }
    }

    /// <summary>Releases the internally created <see cref="HttpClient"/>. Safe to call multiple times.</summary>
    public void Dispose()
    {
        lock (_disposeLock)
        {
            if (_disposed)
            {
                return;
            }

            _disposed = true;
        }

        if (_ownsHttpClient)
        {
            _http.Dispose();
        }
    }

    /// <summary>Fetches the aggregated daemon status (<c>GET /v1/status</c>).</summary>
    /// <param name="ct">Cancellation token.</param>
    /// <returns>Typed status response.</returns>
    public async Task<ReverieStatusResponse> GetStatusAsync(CancellationToken ct = default)
    {
        JsonElement r = await SendJsonAsync(HttpMethod.Get, "v1/status", null, ct).ConfigureAwait(false);
        return new ReverieStatusResponse(
            ReverieJson.GetString(r, "status", false) ?? "ok",
            ReverieJson.GetString(r, "version", false),
            ReverieJson.GetDouble(r, "uptime_s", false) ?? 0.0,
            ReverieJson.GetString(r, "focus_state", false),
            ReverieJson.GetString(r, "active_project", false),
            ReverieJson.GetBool(r, "engram_online", false) ?? false,
            ReverieJson.GetInt(r, "pending_actions_count", false) ?? 0,
            ReverieJson.GetInt(r, "pending_proposals_count", false) ?? 0,
            ReverieJson.GetInt(r, "sse_subscribers", false) ?? 0,
            r);
    }

    /// <summary>Fetches the avatar stage state (<c>GET /v1/avatar/state</c>).</summary>
    /// <param name="ct">Cancellation token.</param>
    /// <returns>Typed avatar state response.</returns>
    public async Task<AvatarStateResponse> GetAvatarStateAsync(CancellationToken ct = default)
    {
        JsonElement r = await SendJsonAsync(HttpMethod.Get, "v1/avatar/state", null, ct).ConfigureAwait(false);
        JsonElement scope = r;
        if (ReverieJson.TryGet(r, "config", false, out JsonElement cfg) && cfg.ValueKind == JsonValueKind.Object)
        {
            scope = cfg;
        }

        var outfits = new List<string>();
        if (ReverieJson.TryGet(r, "available_outfits", false, out JsonElement list) && list.ValueKind == JsonValueKind.Array)
        {
            foreach (JsonElement item in list.EnumerateArray())
            {
                if (item.ValueKind == JsonValueKind.String && item.GetString() is { Length: > 0 } s)
                {
                    outfits.Add(s);
                }
            }
        }

        return new AvatarStateResponse(
            ReverieJson.GetString(r, "status", false) ?? "ok",
            ReverieJson.GetString(r, "mode", false),
            ReverieJson.GetString(r, "outfit", false) ?? ReverieJson.GetString(scope, "outfit", false),
            outfits,
            ReverieJson.GetBool(r, "power_saver_active", false) ?? false,
            ReverieJson.GetBool(r, "vrm_available", false) ?? false,
            r);
    }

    /// <summary>Applies a live policy patch (<c>POST /v1/policy</c>), e.g. <c>presence_mode</c>.</summary>
    /// <param name="patch">Policy fields to change.</param>
    /// <param name="ct">Cancellation token.</param>
    /// <returns>The JSON response.</returns>
    public Task<JsonElement> SetPolicyAsync(IReadOnlyDictionary<string, object> patch, CancellationToken ct = default)
    {
        ArgumentNullException.ThrowIfNull(patch);
        return SendJsonAsync(HttpMethod.Post, "v1/policy", patch, ct);
    }

    /// <summary>Sends a chat message to the partner (<c>POST /v1/chat</c>).</summary>
    /// <param name="text">Message text (must not be empty).</param>
    /// <param name="streamTts">Stream sentence-level TTS chunks over the SSE bus.</param>
    /// <param name="playAudio">Let the daemon play audio locally.</param>
    /// <param name="ct">Cancellation token.</param>
    /// <returns>Typed chat response.</returns>
    public async Task<ReverieChatResponse> SendChatAsync(
        string text,
        bool streamTts = false,
        bool playAudio = false,
        CancellationToken ct = default)
    {
        ArgumentException.ThrowIfNullOrWhiteSpace(text);
        var body = new Dictionary<string, object>
        {
            ["text"] = text,
            ["stream_tts"] = streamTts,
            ["play_audio"] = playAudio,
        };
        JsonElement r = await SendJsonAsync(HttpMethod.Post, "v1/chat", body, ct).ConfigureAwait(false);
        return new ReverieChatResponse(
            ReverieJson.GetString(r, "status", false) ?? "ok",
            ReverieJson.GetString(r, "route", false),
            ReverieJson.GetString(r, "reply", false) ?? string.Empty,
            ReverieJson.GetString(r, "emotion", false),
            ReverieJson.GetBool(r, "engram_online", false),
            ReverieJson.GetDouble(r, "first_audio_ready_ms", false),
            r);
    }

    /// <summary>Asks a question about the current screen (<c>POST /v1/sensory/screen_ask</c>).</summary>
    /// <param name="question">Question about the screen.</param>
    /// <param name="speakTts">Speak the answer with TTS.</param>
    /// <param name="playAudio">Let the daemon play audio locally.</param>
    /// <param name="streamTts">Stream sentence-level TTS chunks over the SSE bus.</param>
    /// <param name="ct">Cancellation token.</param>
    /// <returns>The JSON response.</returns>
    public Task<JsonElement> AskScreenAsync(
        string question,
        bool speakTts = false,
        bool playAudio = false,
        bool streamTts = false,
        CancellationToken ct = default)
    {
        ArgumentException.ThrowIfNullOrWhiteSpace(question);
        var body = new Dictionary<string, object>
        {
            ["question"] = question,
            ["speak_tts"] = speakTts,
            ["play_audio"] = playAudio,
            ["stream_tts"] = streamTts,
        };
        return SendJsonAsync(HttpMethod.Post, "v1/sensory/screen_ask", body, ct);
    }

    /// <summary>Immediately stops TTS (Barge-In) via <c>POST /v1/sensory/stop_tts</c>.</summary>
    /// <param name="muted">Optionally set (true) or clear (false) the mute flag; <c>null</c> leaves it unchanged.</param>
    /// <param name="ct">Cancellation token.</param>
    /// <returns>The JSON response.</returns>
    public Task<JsonElement> StopTtsBargeInAsync(bool? muted = null, CancellationToken ct = default)
    {
        var body = new Dictionary<string, object>();
        if (muted.HasValue)
        {
            body["muted"] = muted.Value;
        }

        return SendJsonAsync(HttpMethod.Post, "v1/sensory/stop_tts", body, ct);
    }

    /// <summary>Approves a proposed action with its one-time token (<c>POST /v1/actions/approve</c>).</summary>
    /// <param name="actionId">Action identifier.</param>
    /// <param name="approvalToken">One-time approval token.</param>
    /// <param name="ct">Cancellation token.</param>
    /// <returns>The JSON response.</returns>
    public Task<JsonElement> ApproveActionAsync(string actionId, string approvalToken, CancellationToken ct = default)
    {
        ArgumentException.ThrowIfNullOrWhiteSpace(actionId);
        ArgumentException.ThrowIfNullOrWhiteSpace(approvalToken);
        var body = new Dictionary<string, object>
        {
            ["action_id"] = actionId,
            ["approval_token"] = approvalToken,
        };
        return SendJsonAsync(HttpMethod.Post, "v1/actions/approve", body, ct);
    }

    /// <summary>Rolls back an executed action (<c>POST /v1/actions/rollback</c>).</summary>
    /// <param name="actionId">Action identifier.</param>
    /// <param name="ct">Cancellation token.</param>
    /// <returns>The JSON response.</returns>
    public Task<JsonElement> RollbackActionAsync(string actionId, CancellationToken ct = default)
    {
        ArgumentException.ThrowIfNullOrWhiteSpace(actionId);
        var body = new Dictionary<string, object> { ["action_id"] = actionId };
        return SendJsonAsync(HttpMethod.Post, "v1/actions/rollback", body, ct);
    }

    /// <summary>
    /// Subscribes to <c>/v1/events/stream</c> (SSE) and yields strongly-typed events until the
    /// stream ends or <paramref name="ct"/> is cancelled.
    /// </summary>
    /// <param name="replay">Number of recent events to replay on connect (0 = none).</param>
    /// <param name="ct">Cancellation token.</param>
    /// <returns>An async sequence of <see cref="ReverieSseEvent"/>.</returns>
    /// <exception cref="ReverieApiException">The daemon rejected the subscription.</exception>
    public async IAsyncEnumerable<ReverieSseEvent> SubscribeEventsAsync(
        int replay = 0,
        [EnumeratorCancellation] CancellationToken ct = default)
    {
        ObjectDisposedException.ThrowIf(_disposed, this);

        string rel = replay > 0
            ? "v1/events/stream?replay=" + replay.ToString(CultureInfo.InvariantCulture)
            : "v1/events/stream";
        using var request = new HttpRequestMessage(HttpMethod.Get, new Uri(_baseUri, rel));
        request.Headers.Accept.ParseAdd("text/event-stream");
        request.Headers.CacheControl = new CacheControlHeaderValue { NoCache = true };

        using HttpResponseMessage response = await _http
            .SendAsync(request, HttpCompletionOption.ResponseHeadersRead, ct)
            .ConfigureAwait(false);

        if (!response.IsSuccessStatusCode)
        {
            string errBody = await response.Content.ReadAsStringAsync(ct).ConfigureAwait(false);
            throw BuildException((int)response.StatusCode, errBody);
        }

        using Stream stream = await response.Content.ReadAsStreamAsync(ct).ConfigureAwait(false);
        using var reader = new StreamReader(stream, Encoding.UTF8);

        string eventId = string.Empty;
        string eventName = string.Empty;
        var dataLines = new List<string>();
        int dataChars = 0;
        bool overflow = false;

        while (true)
        {
            string? line = await reader.ReadLineAsync(ct).ConfigureAwait(false);
            if (line is null)
            {
                break;
            }

            if (line.Length == 0)
            {
                if (dataLines.Count > 0 && !overflow)
                {
                    yield return ReverieSseEvent.FromFrame(eventId, eventName, string.Join("\n", dataLines));
                }

                eventId = string.Empty;
                eventName = string.Empty;
                dataLines.Clear();
                dataChars = 0;
                overflow = false;
                continue;
            }

            if (line[0] == ':')
            {
                continue; // comment / heartbeat
            }

            int colon = line.IndexOf(':');
            string field = colon < 0 ? line : line[..colon];
            string value = colon < 0 ? string.Empty : line[(colon + 1)..];
            if (value.Length > 0 && value[0] == ' ')
            {
                value = value[1..];
            }

            switch (field)
            {
                case "id":
                    eventId = value;
                    break;
                case "event":
                    eventName = value;
                    break;
                case "data":
                    dataChars += value.Length;
                    if (dataChars > MaxSseFrameChars)
                    {
                        overflow = true;
                        dataLines.Clear();
                    }
                    else if (!overflow)
                    {
                        dataLines.Add(value);
                    }

                    break;
            }
        }

        if (dataLines.Count > 0 && !overflow)
        {
            yield return ReverieSseEvent.FromFrame(eventId, eventName, string.Join("\n", dataLines));
        }
    }

    private async Task<JsonElement> SendJsonAsync(HttpMethod method, string relativePath, object? body, CancellationToken ct)
    {
        ObjectDisposedException.ThrowIf(_disposed, this);

        using var request = new HttpRequestMessage(method, new Uri(_baseUri, relativePath));
        request.Headers.Accept.ParseAdd("application/json");
        if (body is not null)
        {
            request.Content = new StringContent(JsonSerializer.Serialize(body, JsonOpts), Encoding.UTF8, "application/json");
        }

        using var reqCts = CancellationTokenSource.CreateLinkedTokenSource(ct);
        if (_requestTimeout > TimeSpan.Zero && _requestTimeout != Timeout.InfiniteTimeSpan)
        {
            reqCts.CancelAfter(_requestTimeout);
        }

        using HttpResponseMessage response = await _http
            .SendAsync(request, HttpCompletionOption.ResponseHeadersRead, reqCts.Token)
            .ConfigureAwait(false);
        string raw = await response.Content.ReadAsStringAsync(reqCts.Token).ConfigureAwait(false);

        if (!response.IsSuccessStatusCode)
        {
            throw BuildException((int)response.StatusCode, raw);
        }

        if (string.IsNullOrWhiteSpace(raw))
        {
            using JsonDocument empty = JsonDocument.Parse("{}");
            return empty.RootElement.Clone();
        }

        try
        {
            using JsonDocument doc = JsonDocument.Parse(raw);
            return doc.RootElement.Clone();
        }
        catch (JsonException ex)
        {
            throw new ReverieApiException((int)response.StatusCode, "invalid_json", "Response was not valid JSON: " + ex.Message, raw);
        }
    }

    private static ReverieApiException BuildException(int statusCode, string raw)
    {
        string? code = null;
        string message = "HTTP " + statusCode.ToString(CultureInfo.InvariantCulture);
        try
        {
            using JsonDocument doc = JsonDocument.Parse(raw);
            JsonElement root = doc.RootElement;
            code = ReverieJson.GetString(root, "error", false);
            string? msg = ReverieJson.GetString(root, "message", false);
            if (!string.IsNullOrEmpty(code) || !string.IsNullOrEmpty(msg))
            {
                message = $"HTTP {statusCode.ToString(CultureInfo.InvariantCulture)}: {code}{(string.IsNullOrEmpty(msg) ? string.Empty : " - " + msg)}";
            }
        }
        catch (JsonException)
        {
            // Non-JSON error body: keep the generic message.
        }

        return new ReverieApiException(statusCode, code, message, raw);
    }
}

/// <summary>
/// Thread-safe 50 Hz lip-sync / gaze / emotion state machine. Feed it with
/// <see cref="IngestEvent"/> from any thread (e.g. the SSE loop) and call
/// <see cref="Update"/> from Godot's <c>_Process(double delta)</c>.
/// </summary>
/// <remarks>
/// Speech chunks are queued in order and played back at 50 Hz (20 ms per envelope sample); the playhead
/// is a fractional frame position, so each <see cref="Update"/> costs O(1) regardless of frame rate.
/// <see cref="VisemePeak.TimeMs"/> is interpreted relative to the start of its chunk.
/// </remarks>
public sealed class LipSync50HzPlayer
{
    private const double FrameSeconds = 0.02;
    private const double FramesPerSecond = 50.0;
    private const double MaxStepSeconds = 0.5;
    private const double VisemeHoldMs = 240.0;
    private const double VisemeLookAheadMs = 40.0;
    private const double MouthClosedThreshold = 0.04;
    private const double CloseDecayPerSecond = 18.0;
    private const double GapGraceSeconds = 1.0;
    private const int MaxQueuedChunks = 256;
    private const int MaxFramesPerChunk = 6000;
    private const int MaxStoppedUtterances = 32;

    private static readonly string[] VowelOrder = { "n", "a", "i", "u", "e", "o" };

    private sealed class Chunk
    {
        public Chunk(string utteranceId, int chunkIndex, bool isFinal, float[] envelope, VisemePeak[] peaks)
        {
            UtteranceId = utteranceId;
            ChunkIndex = chunkIndex;
            IsFinal = isFinal;
            Envelope = envelope;
            Peaks = peaks;
        }

        public string UtteranceId { get; }

        public int ChunkIndex { get; }

        public bool IsFinal { get; }

        public float[] Envelope { get; }

        public VisemePeak[] Peaks { get; }

        public double Position { get; set; }

        public int PeakCursor { get; set; }
    }

    private readonly object _sync = new();
    private readonly List<Chunk> _queue = new();
    private readonly HashSet<string> _stoppedUtterances = new(StringComparer.Ordinal);
    private Chunk? _current;
    private bool _awaitingMore;
    private double _idleSeconds;
    private double _mouthOpen;
    private double _mouthGain = 1.0;
    private string _currentVowel = "n";
    private (double X, double Y)? _gaze;
    private double _gazeAgeSeconds;
    private string? _emotion;
    private string? _lastEnqueuedUtterance;

    /// <summary>Gets the current mouth openness in [0, 1].</summary>
    public double MouthOpen
    {
        get { lock (_sync) { return _mouthOpen; } }
    }

    /// <summary>Gets the current vowel: one of <c>n</c> (closed), <c>a</c>, <c>i</c>, <c>u</c>, <c>e</c>, <c>o</c>.</summary>
    public string CurrentVowel
    {
        get { lock (_sync) { return _currentVowel; } }
    }

    /// <summary>Gets the latest gaze target in screen coordinates, or <c>null</c> if none was received.</summary>
    public (double X, double Y)? GazeTargetXY
    {
        get { lock (_sync) { return _gaze; } }
    }

    /// <summary>Gets the seconds elapsed since <see cref="GazeTargetXY"/> was last updated.</summary>
    public double GazeAgeSeconds
    {
        get { lock (_sync) { return _gazeAgeSeconds; } }
    }

    /// <summary>Gets the latest emotion tag (e.g. <c>warm</c>, <c>cheerful</c>), or <c>null</c>.</summary>
    public string? CurrentEmotion
    {
        get { lock (_sync) { return _emotion; } }
    }

    /// <summary>Gets a value indicating whether speech is currently playing (or about to continue).</summary>
    public bool IsSpeaking
    {
        get
        {
            lock (_sync)
            {
                return _current is not null
                    || _queue.Count > 0
                    || (_awaitingMore && _idleSeconds < GapGraceSeconds);
            }
        }
    }

    /// <summary>Gets or sets a multiplier applied to the envelope before clamping to [0, 1] (default 1).</summary>
    public double MouthGain
    {
        get { lock (_sync) { return _mouthGain; } }
        set
        {
            lock (_sync)
            {
                _mouthGain = double.IsFinite(value) && value > 0.0 ? Math.Min(value, 16.0) : 1.0;
            }
        }
    }

    /// <summary>
    /// Feeds an SSE event: queues <c>tts_speech_chunk</c>, stops on <c>tts_stop</c> / <c>barge_in</c> /
    /// <c>stop_tts</c>, and tracks gaze and emotion from any event that carries them.
    /// </summary>
    /// <param name="evt">The event to ingest.</param>
    public void IngestEvent(ReverieSseEvent evt)
    {
        ArgumentNullException.ThrowIfNull(evt);
        string type = evt.EventType ?? string.Empty;

        if (IsStopEvent(type))
        {
            StopBargeIn();
        }

        lock (_sync)
        {
            if (evt.GazeTargetXY is { } g && double.IsFinite(g.X) && double.IsFinite(g.Y))
            {
                _gaze = g;
                _gazeAgeSeconds = 0.0;
            }

            if (!string.IsNullOrWhiteSpace(evt.Emotion))
            {
                _emotion = evt.Emotion;
            }
        }

        if (string.Equals(type, "tts_speech_chunk", StringComparison.OrdinalIgnoreCase)
            && evt.AudioMeta is { } meta
            && meta.RmsEnvelope50Hz.Count > 0)
        {
            EnqueueChunk(evt.UtteranceId ?? string.Empty, evt.ChunkIndex, evt.IsFinalChunk, meta.RmsEnvelope50Hz, meta.VisemePeaks);
        }
    }

    /// <summary>Queues one speech chunk for playback (chunks of one utterance are ordered by index).</summary>
    /// <param name="utteranceId">Utterance identifier.</param>
    /// <param name="chunkIndex">Zero-based chunk index.</param>
    /// <param name="isFinalChunk">Whether this is the final chunk of the utterance.</param>
    /// <param name="rmsEnvelope50Hz">RMS envelope at 50 Hz (values are clamped to [0, 1]).</param>
    /// <param name="visemePeaks">Optional viseme peaks relative to the chunk start.</param>
    public void EnqueueChunk(
        string utteranceId,
        int chunkIndex,
        bool isFinalChunk,
        IReadOnlyList<float> rmsEnvelope50Hz,
        IReadOnlyList<VisemePeak>? visemePeaks = null)
    {
        ArgumentNullException.ThrowIfNull(rmsEnvelope50Hz);
        string utt = utteranceId ?? string.Empty;
        int n = Math.Min(rmsEnvelope50Hz.Count, MaxFramesPerChunk);
        if (n <= 0)
        {
            return;
        }

        var env = new float[n];
        for (int i = 0; i < n; i++)
        {
            float v = rmsEnvelope50Hz[i];
            env[i] = float.IsFinite(v) ? Math.Clamp(v, 0f, 1f) : 0f;
        }

        VisemePeak[] peaks = Array.Empty<VisemePeak>();
        if (visemePeaks is { Count: > 0 })
        {
            var list = new List<VisemePeak>(visemePeaks.Count);
            foreach (VisemePeak p in visemePeaks)
            {
                if (p is not null && double.IsFinite(p.TimeMs))
                {
                    list.Add(p);
                }
            }

            list.Sort(static (a, b) => a.TimeMs.CompareTo(b.TimeMs));
            peaks = list.ToArray();
        }

        lock (_sync)
        {
            if (_stoppedUtterances.Contains(utt))
            {
                return; // late chunk of a barged-in utterance
            }

            foreach (Chunk q in _queue)
            {
                if (q.ChunkIndex == chunkIndex && string.Equals(q.UtteranceId, utt, StringComparison.Ordinal))
                {
                    return; // duplicate (e.g. SSE replay)
                }
            }

            if (_current is not null
                && _current.ChunkIndex == chunkIndex
                && string.Equals(_current.UtteranceId, utt, StringComparison.Ordinal))
            {
                return;
            }

            var chunk = new Chunk(utt, chunkIndex, isFinalChunk, env, peaks);
            int at = _queue.Count;
            while (at > 0
                && string.Equals(_queue[at - 1].UtteranceId, utt, StringComparison.Ordinal)
                && _queue[at - 1].ChunkIndex > chunkIndex)
            {
                at--;
            }

            _queue.Insert(at, chunk);
            if (_queue.Count > MaxQueuedChunks)
            {
                _queue.RemoveAt(0);
            }

            _lastEnqueuedUtterance = utt;
            _idleSeconds = 0.0;
        }
    }

    /// <summary>Immediately stops playback, clears the queue and closes the mouth (Barge-In).</summary>
    public void StopBargeIn()
    {
        lock (_sync)
        {
            if (_stoppedUtterances.Count >= MaxStoppedUtterances)
            {
                _stoppedUtterances.Clear();
            }

            if (_current is not null && !string.IsNullOrEmpty(_current.UtteranceId))
            {
                _stoppedUtterances.Add(_current.UtteranceId);
            }

            foreach (Chunk q in _queue)
            {
                if (!string.IsNullOrEmpty(q.UtteranceId))
                {
                    _stoppedUtterances.Add(q.UtteranceId);
                }
            }

            if (_awaitingMore && !string.IsNullOrEmpty(_lastEnqueuedUtterance))
            {
                _stoppedUtterances.Add(_lastEnqueuedUtterance);
            }

            _queue.Clear();
            _current = null;
            _awaitingMore = false;
            _idleSeconds = 0.0;
            _mouthOpen = 0.0;
            _currentVowel = "n";
        }
    }

    /// <summary>
    /// Advances playback by <paramref name="deltaSeconds"/> (call from <c>_Process(double delta)</c>).
    /// Updates <see cref="MouthOpen"/> and <see cref="CurrentVowel"/>.
    /// </summary>
    /// <param name="deltaSeconds">Elapsed frame time in seconds.</param>
    public void Update(double deltaSeconds)
    {
        if (!double.IsFinite(deltaSeconds) || deltaSeconds <= 0.0)
        {
            return;
        }

        double dt = Math.Min(deltaSeconds, MaxStepSeconds);
        lock (_sync)
        {
            _gazeAgeSeconds += dt;

            double advance = dt * FramesPerSecond; // frames to consume
            bool playedAny = false;
            while (advance > 0.0)
            {
                if (_current is null)
                {
                    if (_queue.Count == 0)
                    {
                        break;
                    }

                    _current = _queue[0];
                    _queue.RemoveAt(0);
                }

                double remaining = _current.Envelope.Length - _current.Position;
                double step = Math.Min(advance, remaining);
                _current.Position += step;
                advance -= step;
                playedAny = true;

                if (_current.Position >= _current.Envelope.Length - 1e-9)
                {
                    _awaitingMore = !_current.IsFinal;
                    _current = null;
                }
            }

            if (_current is null && _queue.Count > 0)
            {
                // The previous chunk ended exactly on a boundary: start the next one right away.
                _current = _queue[0];
                _queue.RemoveAt(0);
            }

            if (_current is not null)
            {
                _idleSeconds = 0.0;
                double target = SampleEnvelope(_current) * _mouthGain;
                _mouthOpen = Math.Clamp(target, 0.0, 1.0);
                _currentVowel = _mouthOpen < MouthClosedThreshold ? "n" : ResolveVowel(_current, _mouthOpen);
            }
            else
            {
                if (!playedAny)
                {
                    _idleSeconds += dt;
                }

                _mouthOpen *= Math.Exp(-CloseDecayPerSecond * dt);
                if (_mouthOpen < 0.005)
                {
                    _mouthOpen = 0.0;
                }

                _currentVowel = "n";
            }
        }
    }

    /// <summary>
    /// Normalizes a daemon viseme label to one of <c>n</c>, <c>a</c>, <c>i</c>, <c>u</c>, <c>e</c>, <c>o</c>
    /// (<c>aa/a</c>, <c>ii/i</c>, <c>uu/u</c>, <c>ee/e</c>, <c>oo/o</c>, <c>sil/n</c>).
    /// </summary>
    /// <param name="viseme">Raw viseme label.</param>
    /// <returns>The normalized vowel.</returns>
    public static string NormalizeVowel(string? viseme)
    {
        if (string.IsNullOrWhiteSpace(viseme))
        {
            return "n";
        }

        string v = viseme.Trim().ToLowerInvariant();
        switch (v)
        {
            case "aa":
            case "a":
            case "ah":
                return "a";
            case "ii":
            case "i":
            case "ih":
                return "i";
            case "uu":
            case "u":
            case "uh":
                return "u";
            case "ee":
            case "e":
            case "eh":
                return "e";
            case "oo":
            case "o":
            case "oh":
                return "o";
            case "sil":
            case "n":
            case "x":
            case "pau":
            case "silence":
                return "n";
        }

        foreach (string vowel in VowelOrder)
        {
            if (vowel != "n" && v[0] == vowel[0])
            {
                return vowel;
            }
        }

        return "n";
    }

    private static bool IsStopEvent(string type) =>
        string.Equals(type, "tts_stop", StringComparison.OrdinalIgnoreCase)
        || string.Equals(type, "barge_in", StringComparison.OrdinalIgnoreCase)
        || string.Equals(type, "stop_tts", StringComparison.OrdinalIgnoreCase);

    private static double SampleEnvelope(Chunk c)
    {
        float[] env = c.Envelope;
        int i = (int)c.Position;
        if (i >= env.Length)
        {
            i = env.Length - 1;
        }

        double frac = c.Position - i;
        double a = env[i];
        double b = i + 1 < env.Length ? env[i + 1] : a;
        return a + ((b - a) * frac);
    }

    private static string ResolveVowel(Chunk c, double mouthOpen)
    {
        VisemePeak[] peaks = c.Peaks;
        if (peaks.Length == 0)
        {
            return "a";
        }

        double tMs = c.Position * FrameSeconds * 1000.0;
        int cur = c.PeakCursor;
        while (cur + 1 < peaks.Length && peaks[cur + 1].TimeMs <= tMs + VisemeLookAheadMs)
        {
            cur++;
        }

        c.PeakCursor = cur;
        VisemePeak p = peaks[cur];
        double since = tMs - p.TimeMs;
        if (since >= -VisemeLookAheadMs && since <= VisemeHoldMs)
        {
            string v = NormalizeVowel(p.Viseme);
            return v == "n" ? (mouthOpen > 0.2 ? "a" : "n") : v;
        }

        return "n";
    }
}

/// <summary>Internal tolerant JSON readers shared by the response and SSE parsers.</summary>
internal static class ReverieJson
{
    private static readonly string[] PeakLabelKeys = { "viseme", "vowel", "label", "v", "name", "phoneme" };
    private static readonly string[] PeakTimeMsKeys = { "t_ms", "time_ms", "start_ms", "offset_ms", "ms", "t" };
    private static readonly string[] PeakTimeSecKeys = { "time_sec", "t_sec", "time_s", "t_s" };
    private static readonly string[] PeakFrameKeys = { "frame", "index", "idx" };
    private static readonly string[] PeakWeightKeys = { "weight", "level", "amplitude", "amp", "value", "strength", "rms", "peak" };

    internal static bool TryGet(JsonElement el, string name, bool deep, out JsonElement value)
    {
        value = default;
        if (el.ValueKind != JsonValueKind.Object)
        {
            return false;
        }

        if (el.TryGetProperty(name, out JsonElement direct) && direct.ValueKind != JsonValueKind.Null)
        {
            value = direct;
            return true;
        }

        if (deep
            && el.TryGetProperty("hud_event", out JsonElement hud)
            && hud.ValueKind == JsonValueKind.Object
            && hud.TryGetProperty(name, out JsonElement nested)
            && nested.ValueKind != JsonValueKind.Null)
        {
            value = nested;
            return true;
        }

        return false;
    }

    internal static string? GetString(JsonElement el, string name, bool deep)
    {
        if (!TryGet(el, name, deep, out JsonElement v))
        {
            return null;
        }

        return v.ValueKind switch
        {
            JsonValueKind.String => v.GetString(),
            JsonValueKind.Number => v.GetRawText(),
            JsonValueKind.True => "true",
            JsonValueKind.False => "false",
            _ => null,
        };
    }

    internal static bool? GetBool(JsonElement el, string name, bool deep)
    {
        if (!TryGet(el, name, deep, out JsonElement v))
        {
            return null;
        }

        switch (v.ValueKind)
        {
            case JsonValueKind.True:
                return true;
            case JsonValueKind.False:
                return false;
            case JsonValueKind.Number:
                return v.TryGetDouble(out double d) ? d != 0.0 : null;
            case JsonValueKind.String:
                return bool.TryParse(v.GetString(), out bool b) ? b : null;
            default:
                return null;
        }
    }

    internal static double? GetDouble(JsonElement el, string name, bool deep)
    {
        return TryGet(el, name, deep, out JsonElement v) ? ToDouble(v) : null;
    }

    internal static int? GetInt(JsonElement el, string name, bool deep)
    {
        double? d = GetDouble(el, name, deep);
        if (d is null || !double.IsFinite(d.Value) || d.Value > int.MaxValue || d.Value < int.MinValue)
        {
            return null;
        }

        return (int)Math.Round(d.Value);
    }

    internal static double? ToDouble(JsonElement v)
    {
        if (v.ValueKind == JsonValueKind.Number && v.TryGetDouble(out double d))
        {
            return d;
        }

        if (v.ValueKind == JsonValueKind.String
            && double.TryParse(v.GetString(), NumberStyles.Float, CultureInfo.InvariantCulture, out double s))
        {
            return s;
        }

        return null;
    }

    internal static (double X, double Y)? ParseGaze(JsonElement el)
    {
        if (el.ValueKind == JsonValueKind.Array)
        {
            var vals = new List<double>(2);
            foreach (JsonElement item in el.EnumerateArray())
            {
                double? d = ToDouble(item);
                if (d is null)
                {
                    return null;
                }

                vals.Add(d.Value);
                if (vals.Count == 2)
                {
                    break;
                }
            }

            if (vals.Count == 2)
            {
                return (vals[0], vals[1]);
            }

            return null;
        }

        if (el.ValueKind == JsonValueKind.Object)
        {
            double? x = GetDouble(el, "x", false);
            double? y = GetDouble(el, "y", false);
            if (x is not null && y is not null)
            {
                return (x.Value, y.Value);
            }

            return null;
        }

        return null;
    }

    internal static AudioMeta? ParseAudioMeta(JsonElement el)
    {
        if (el.ValueKind != JsonValueKind.Object)
        {
            return null;
        }

        var rms = new List<float>();
        if (TryGet(el, "rms_envelope_50hz", false, out JsonElement env) && env.ValueKind == JsonValueKind.Array)
        {
            foreach (JsonElement item in env.EnumerateArray())
            {
                rms.Add((float)(ToDouble(item) ?? 0.0));
            }
        }

        var peaks = new List<VisemePeak>();
        if (TryGet(el, "viseme_peaks", false, out JsonElement arr) && arr.ValueKind == JsonValueKind.Array)
        {
            foreach (JsonElement item in arr.EnumerateArray())
            {
                VisemePeak? p = ParsePeak(item);
                if (p is not null)
                {
                    peaks.Add(p);
                }
            }
        }

        return new AudioMeta(rms, peaks, GetDouble(el, "duration_ms", false));
    }

    private static VisemePeak? ParsePeak(JsonElement e)
    {
        if (e.ValueKind == JsonValueKind.Array)
        {
            // [time_ms, "label", weight?]
            double? t = null;
            string? label = null;
            double weight = 1.0;
            int idx = 0;
            foreach (JsonElement item in e.EnumerateArray())
            {
                if (idx == 0)
                {
                    t = ToDouble(item);
                }
                else if (idx == 1 && item.ValueKind == JsonValueKind.String)
                {
                    label = item.GetString();
                }
                else if (idx == 2)
                {
                    weight = ToDouble(item) ?? 1.0;
                }

                idx++;
            }

            return t is not null && !string.IsNullOrEmpty(label)
                ? new VisemePeak(t.Value, label, Math.Clamp(weight, 0.0, 1.0))
                : null;
        }

        if (e.ValueKind != JsonValueKind.Object)
        {
            return null;
        }

        string? viseme = null;
        foreach (string k in PeakLabelKeys)
        {
            viseme = GetString(e, k, false);
            if (!string.IsNullOrEmpty(viseme))
            {
                break;
            }
        }

        if (string.IsNullOrEmpty(viseme))
        {
            return null;
        }

        double? timeMs = null;
        foreach (string k in PeakTimeMsKeys)
        {
            timeMs = GetDouble(e, k, false);
            if (timeMs is not null)
            {
                break;
            }
        }

        if (timeMs is null)
        {
            foreach (string k in PeakTimeSecKeys)
            {
                double? s = GetDouble(e, k, false);
                if (s is not null)
                {
                    timeMs = s.Value * 1000.0;
                    break;
                }
            }
        }

        if (timeMs is null)
        {
            foreach (string k in PeakFrameKeys)
            {
                double? f = GetDouble(e, k, false);
                if (f is not null)
                {
                    timeMs = f.Value * 20.0;
                    break;
                }
            }
        }

        if (timeMs is null)
        {
            return null;
        }

        double w = 1.0;
        foreach (string k in PeakWeightKeys)
        {
            double? wv = GetDouble(e, k, false);
            if (wv is not null)
            {
                w = wv.Value;
                break;
            }
        }

        return new VisemePeak(timeMs.Value, viseme, Math.Clamp(double.IsFinite(w) ? w : 1.0, 0.0, 1.0));
    }
}
