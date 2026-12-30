"""Deterministic 50 Hz 5-vowel (aa/ii/uu/ee/oo/sil) lip-sync fallback synthesizer.

Pure Python standard library (< 1 ms per utterance).
Generates `rms_envelope_50hz` and `viseme_peaks` from Japanese kana/kanji, romaji,
or English text for:
  1. Completing 5-vowel lip-sync when upstream `:18080` TTS omits fine-grained envelopes.
  2. Silent lip-sync + speech bubble playback when TTS audio is muted or `:18080` is offline.
"""

from __future__ import annotations

import math
from typing import Any

__all__ = ["synthesize_text_lipsync_50hz"]

_SAMPLE_RATE_HZ = 50
_STEP_MS = 20
_MAX_FRAMES = 600  # 12 seconds cap per chunk for snappy real-time animation

_KANA_AA = frozenset("あかさたなはまやらわがざだばぱぁゃゎ")
_KANA_II = frozenset("いきしちにひみりぎじぢびぴぃゐ")
_KANA_UU = frozenset("うくすつぬふむゆるぐずづぶぷぅゅゔ")
_KANA_EE = frozenset("えけせてねへめれげぜでべぺぇゑ")
_KANA_OO = frozenset("おこそとのほもよろをごぞどぼぽぉょ")
_KANA_PROLONG = frozenset("ー〜～")
_KANA_MORA_SIL = frozenset("っッ")
_KANA_NASAL = frozenset("んン")
_PUNCT_PAUSE = frozenset("、。！？!?,.;:…・/\\()（）「」『』[]【】\n\r\t ")
_KANJI_CADENCE = ("aa", "ii", "oo", "ee", "uu")
_EN_VOWEL_MAP = {"a": "aa", "i": "ii", "y": "ii", "u": "uu", "e": "ee", "o": "oo"}


def _to_hiragana(ch: str) -> str:
    code = ord(ch)
    if 0x30A1 <= code <= 0x30F6:
        return chr(code - 0x60)
    return ch


def _is_cjk_ideograph(ch: str) -> bool:
    code = ord(ch)
    return (0x4E00 <= code <= 0x9FFF) or (0x3400 <= code <= 0x4DBF)


def _classify_char(ch: str, prev_vowel: str, idx: int) -> tuple[str, float, float]:
    """Return `(viseme, peak_level, duration_weight)` for a single character."""
    if ch in _PUNCT_PAUSE:
        pause_w = 0.9 if ch in "。！？!?\n" else 0.45
        return ("sil", 0.0, pause_w)
    if ch in _KANA_PROLONG:
        v = prev_vowel if prev_vowel != "sil" else "aa"
        return (v, 0.72, 0.85)
    if ch in _KANA_MORA_SIL:
        return ("sil", 0.0, 0.45)
    if ch in _KANA_NASAL:
        return ("sil", 0.14, 0.65)

    h = _to_hiragana(ch)
    if h in _KANA_AA:
        return ("aa", 0.86, 1.0)
    if h in _KANA_II:
        return ("ii", 0.72, 0.95)
    if h in _KANA_UU:
        return ("uu", 0.68, 0.95)
    if h in _KANA_EE:
        return ("ee", 0.78, 1.0)
    if h in _KANA_OO:
        return ("oo", 0.82, 1.0)

    low = ch.lower()
    if "a" <= low <= "z":
        if low in _EN_VOWEL_MAP:
            v = _EN_VOWEL_MAP[low]
            amp = 0.84 if v in ("aa", "oo") else 0.74
            return (v, amp, 0.72)
        # Consonant bridge: keep subtle motion without freezing lips
        bridge_v = prev_vowel if prev_vowel != "sil" else _KANJI_CADENCE[(ord(low) + idx) % 5]
        return (bridge_v, 0.28, 0.32)

    if "0" <= ch <= "9":
        v = _KANJI_CADENCE[(ord(ch) - ord("0")) % 5]
        return (v, 0.70, 0.85)

    if _is_cjk_ideograph(ch):
        v = _KANJI_CADENCE[(ord(ch) + idx) % 5]
        return (v, 0.80, 1.15)

    return ("sil", 0.0, 0.25)


def synthesize_text_lipsync_50hz(
    text: str,
    *,
    rate_chars_per_sec: float = 7.5,
) -> dict[str, Any]:
    """Deterministically synthesize 50 Hz 5-vowel lip-sync envelope & viseme peaks (< 1 ms)."""
    clean = str(text or "").strip()
    if not clean:
        return {
            "sample_rate_hz": _SAMPLE_RATE_HZ,
            "duration_ms": 0,
            "rms_envelope_50hz": [],
            "viseme_peaks": [],
            "synthetic_fallback": True,
        }

    rate = max(2.0, min(25.0, float(rate_chars_per_sec)))
    base_frames = float(_SAMPLE_RATE_HZ) / rate

    rms_env: list[float] = []
    viseme_peaks: list[dict[str, Any]] = []
    prev_vowel = "sil"
    last_emitted_viseme = ""
    frame_idx = 0

    # Limit raw character scan so extremely long replies remain bounded & fast
    for idx, ch in enumerate(clean[:260]):
        if frame_idx >= _MAX_FRAMES - 2:
            break
        viseme, peak, weight = _classify_char(ch, prev_vowel, idx)
        n_frames = max(1, int(round(base_frames * weight)))
        if frame_idx + n_frames >= _MAX_FRAMES - 1:
            n_frames = max(1, (_MAX_FRAMES - 1) - frame_idx)

        is_prolong = ch in _KANA_PROLONG
        if viseme != last_emitted_viseme:
            viseme_peaks.append(
                {
                    "t_ms": frame_idx * _STEP_MS,
                    "viseme": viseme,
                    "level": round(peak, 3),
                }
            )
            last_emitted_viseme = viseme

        for j in range(n_frames):
            if peak <= 0.0:
                val = 0.0
            elif is_prolong:
                # Sustain smoothly across prolonged vowel
                phase = (j + 0.5) / n_frames
                val = peak * (0.78 + 0.22 * math.sin(math.pi * phase))
            else:
                phase = (j + 0.5) / n_frames
                val = peak * (0.28 + 0.72 * math.sin(math.pi * phase))
            rms_env.append(round(max(0.0, min(0.95, val)), 4))
            frame_idx += 1

        if viseme != "sil":
            prev_vowel = viseme

    # Trailing closure frame so mouth always returns cleanly to neutral
    rms_env.append(0.0)
    if last_emitted_viseme != "sil":
        viseme_peaks.append(
            {
                "t_ms": frame_idx * _STEP_MS,
                "viseme": "sil",
                "level": 0.0,
            }
        )

    return {
        "sample_rate_hz": _SAMPLE_RATE_HZ,
        "duration_ms": len(rms_env) * _STEP_MS,
        "rms_envelope_50hz": rms_env,
        "viseme_peaks": viseme_peaks,
        "synthetic_fallback": True,
    }
