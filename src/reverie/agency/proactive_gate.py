"""可変プレゼンス方針と親和度学習に基づく能動声かけゲート（AdaptivePresenceEngine）。"""

from __future__ import annotations

import threading
import time
import uuid
from dataclasses import asdict, dataclass, field
from typing import Any

from reverie.agency.focus_fsm import (
    DEEP_FLOW,
    IDLE_REVERIE,
    IMMERSIVE_LOCK,
    MICRO_PAUSE,
    PRIVACY_SHIELD,
)
from reverie.config import PolicyConfig
from reverie.memory.episodes_db import EpisodesDB
from reverie.senses.privacy_filter import scrub_sensitive_text

_ACCEPT_ACTIONS = frozenset({"accept", "accepted", "ok"})
_DISMISS_ACTIONS = frozenset({"dismiss", "dismissed", "ignore", "ignored", "reject"})
_SNOOZE_ACTIONS = frozenset({"snooze", "snoozed"})


def _compute_decay_weight(fb: dict[str, Any]) -> float:
    """proposal_feedback レコードから減衰重みを取得（未保持時は履歴から算出）する。"""
    raw = fb.get("decay_weight")
    if isinstance(raw, (int, float)) and not isinstance(raw, bool):
        return max(0.1, min(1.0, float(raw)))
    accepted = int(fb.get("accepted_count", 0))
    dismissed = int(fb.get("dismissed_count", 0))
    weight = (accepted + 2.0) / (accepted + dismissed + 2.0)
    return round(max(0.15, min(1.0, weight)), 4)


@dataclass
class ProposalCandidate:
    """AI からの能動声かけ・アドバイス提案の候補データ。"""

    proposal_id: str
    category: str
    title: str
    speech_text: str
    emotion: str
    utility: float
    confidence: float
    app_exe: str
    focus_state: str
    active_project: str | None = None
    actions: list[dict[str, Any]] = field(default_factory=list)
    created_at: float = field(default_factory=time.time)

    def to_dict(self) -> dict[str, Any]:
        """辞書形式へ変換する。"""
        return asdict(self)


class AdaptivePresenceEngine:
    """ユーザーの集中状態・可変ポリシー・反応履歴学習に応じて声かけ可否を判定する。"""

    def __init__(
        self,
        policy: PolicyConfig,
        db: EpisodesDB,
        cooldown_sec: float = 30.0,
    ) -> None:
        self._policy = policy
        self._db = db
        self.cooldown_sec = max(0.0, float(cooldown_sec))
        self._lock = threading.RLock()
        self._pending: dict[str, ProposalCandidate] = {}
        self._last_emitted_at: float | None = None

    def can_accept_user_chat(self, focus_state: str, privacy_blocked: bool) -> bool:
        """プライバシー保護中を除き、ユーザーからの対話は常に受け付ける。"""
        _ = focus_state
        return not bool(privacy_blocked)

    def can_emit_proactive(
        self,
        candidate: ProposalCandidate,
        now: float | None = None,
        bypass_cooldown: bool = False,
    ) -> tuple[bool, dict[str, Any]]:
        """現在のプレゼンスモード・スヌーズ・クールダウン・親和度から能動発話可否を判定する。"""
        ts = time.time() if now is None else float(now)
        mode = self._policy.presence_mode

        if candidate.focus_state == PRIVACY_SHIELD:
            return False, {"reason": "privacy_shield", "presence_mode": mode}

        with self._lock:
            fb = self._db.get_proposal_feedback(candidate.category)
            aff = self._db.get_presence_affinity(candidate.app_exe, candidate.focus_state)
            affinity_score = float(aff.get("affinity_score", 0.5))
            decay_weight = _compute_decay_weight(fb)
            score = (
                float(candidate.utility)
                * float(candidate.confidence)
                * affinity_score
                * decay_weight
            )
            details: dict[str, Any] = {
                "presence_mode": mode,
                "focus_state": candidate.focus_state,
                "category": candidate.category,
                "affinity_score": round(affinity_score, 4),
                "decay_weight": round(decay_weight, 4),
                "score": round(score, 4),
            }

            if mode == "silent_observer_rom":
                return False, {**details, "reason": "silent_observer_rom_suppressed"}

            if mode == "murmur_observer":
                return False, {**details, "reason": "murmur_observer_suppressed"}

            snoozed_until = float(fb.get("snoozed_until", 0.0))
            if snoozed_until > ts:
                return False, {
                    "reason": "category_snoozed",
                    "presence_mode": mode,
                    "snoozed_until": snoozed_until,
                }

            if (
                not bypass_cooldown
                and self._last_emitted_at is not None
                and (ts - self._last_emitted_at) < self.cooldown_sec
            ):
                remaining = max(0.0, self.cooldown_sec - (ts - self._last_emitted_at))
                return False, {
                    "reason": "cooldown",
                    "presence_mode": mode,
                    "remaining_sec": round(remaining, 3),
                }

            if mode == "strict_silence":
                if candidate.focus_state in (IMMERSIVE_LOCK, DEEP_FLOW):
                    details["reason"] = "strict_silence_flow_lock"
                    return False, details
                allowed = (
                    candidate.category != "casual_checkin"
                    and float(candidate.confidence) >= 0.80
                    and score >= 0.45
                )
                details["reason"] = (
                    "strict_silence_pause_allowed" if allowed else "strict_silence_filtered"
                )
                return allowed, details

            if mode == "companion_chat":
                details["reason"] = "companion_chat_allowed"
                return True, details

            if mode == "adaptive_learned":
                if (
                    candidate.category == "subtle_stuck_advice"
                    and candidate.focus_state in (MICRO_PAUSE, DEEP_FLOW)
                ):
                    allowed = affinity_score >= 0.20 and score >= 0.20
                elif candidate.focus_state == IMMERSIVE_LOCK:
                    allowed = affinity_score >= 0.60 and score >= 0.35
                elif candidate.focus_state == DEEP_FLOW:
                    allowed = affinity_score >= 0.70 and score >= 0.45
                else:
                    # MICRO_PAUSE / IDLE_REVERIE
                    allowed = score >= 0.28 and affinity_score >= 0.35

                details["reason"] = (
                    "adaptive_allowed" if allowed else "adaptive_threshold_not_met"
                )
                return allowed, details

            details["reason"] = "unknown_presence_mode"
            return False, details

    def build_casual_checkin(
        self,
        app_exe: str,
        focus_state: str,
        active_project: str | None = None,
    ) -> ProposalCandidate:
        """ゲーム・作業の合間向けのさりげない雑談声かけ候補を生成する。"""
        proj_label = f"（{active_project}）" if active_project else ""
        return ProposalCandidate(
            proposal_id=f"checkin-{uuid.uuid4().hex[:10]}",
            category="casual_checkin",
            title=f"ちょっとひと声{proj_label}",
            speech_text="今何やってるの？ いいペースだね、どこまで進んだ？",
            emotion="cheerful",
            utility=0.75,
            confidence=0.85,
            app_exe=app_exe,
            focus_state=focus_state,
            active_project=active_project,
            actions=[
                {"id": "accept", "label": "話す"},
                {"id": "snooze", "label": "あとで"},
                {"id": "dismiss", "label": "今は集中"},
            ],
        )

    def build_stuck_advice(
        self,
        app_exe: str,
        focus_state: str,
        active_project: str | None = None,
        context_hint: str = "",
    ) -> ProposalCandidate:
        """詰まり検知時の控えめなワンポイントアドバイス候補を生成する。"""
        clean_hint = scrub_sensitive_text(context_hint.strip()) if context_hint else ""
        if clean_hint:
            speech = f"少し手が止まってるみたいだね。{clean_hint}のあたり、一緒に整理してみようか？"
        else:
            speech = "少し手が止まってるみたいだね。詰まってるところがあれば、いつでも声かけてね。"
        return ProposalCandidate(
            proposal_id=f"advice-{uuid.uuid4().hex[:10]}",
            category="subtle_stuck_advice",
            title="さりげないサポート提案",
            speech_text=speech,
            emotion="gentle",
            utility=0.85,
            confidence=0.85,
            app_exe=app_exe,
            focus_state=focus_state,
            active_project=active_project,
            actions=[
                {"id": "accept", "label": "一緒に見る"},
                {"id": "snooze", "label": "あとで"},
                {"id": "dismiss", "label": "大丈夫"},
            ],
        )

    def maybe_emit_proposal(
        self,
        candidate: ProposalCandidate,
        now: float | None = None,
        bypass_cooldown: bool = False,
    ) -> tuple[bool, dict[str, Any]]:
        """判定を通過した提案のみ保留キューへ追加し、クールダウン時刻を更新する。"""
        ts = time.time() if now is None else float(now)
        with self._lock:
            allowed, meta = self.can_emit_proactive(
                candidate, now=ts, bypass_cooldown=bypass_cooldown
            )
            result = dict(meta)
            result["proposal_id"] = candidate.proposal_id
            if allowed:
                self._pending[candidate.proposal_id] = candidate
                self._last_emitted_at = ts
                result["proposal"] = candidate.to_dict()
            return allowed, result

    def record_engagement(
        self,
        app_exe: str,
        focus_state: str,
        category: str,
        engaged: bool,
        outcome: str | None = None,
        is_stuck_assist: bool = False,
    ) -> dict[str, Any]:
        """声かけに対するユーザー反応を親和度テーブルと提案フィードバックへ記録する。"""
        fb_outcome = outcome if outcome is not None else ("accept" if engaged else "dismiss")
        with self._lock:
            affinity = self._db.record_presence_engagement(
                app_exe=app_exe,
                focus_state=focus_state,
                engaged=bool(engaged),
                is_stuck_assist=bool(is_stuck_assist),
            )
            feedback = self._db.record_proposal_feedback(
                category=category,
                outcome=fb_outcome,
            )
        return {
            "engaged": bool(engaged),
            "outcome": fb_outcome,
            "affinity": affinity,
            "feedback": feedback,
        }

    def list_pending(self) -> list[dict[str, Any]]:
        """保留中の提案一覧を辞書リストで返す。"""
        with self._lock:
            return [cand.to_dict() for cand in self._pending.values()]

    def respond_proposal(self, proposal_id: str, action: str) -> dict[str, Any]:
        """保留中提案へ accept / dismiss / snooze で応答し、学習履歴へ反映する。"""
        norm = (action or "").strip().lower()
        if norm in _ACCEPT_ACTIONS:
            canonical = "accept"
            engaged = True
        elif norm in _DISMISS_ACTIONS:
            canonical = "dismiss"
            engaged = False
        elif norm in _SNOOZE_ACTIONS:
            canonical = "snooze"
            engaged = False
        else:
            raise ValueError(
                f"Invalid proposal action {action!r}; expected accept, dismiss, or snooze"
            )

        with self._lock:
            candidate = self._pending.pop(proposal_id, None)
        if candidate is None:
            return {
                "found": False,
                "proposal_id": proposal_id,
                "action": canonical,
            }

        eng = self.record_engagement(
            app_exe=candidate.app_exe,
            focus_state=candidate.focus_state,
            category=candidate.category,
            engaged=engaged,
            outcome=canonical,
            is_stuck_assist=(candidate.category == "subtle_stuck_advice"),
        )
        return {
            "found": True,
            "proposal_id": proposal_id,
            "action": canonical,
            "proposal": candidate.to_dict(),
            **eng,
        }


__all__ = [
    "AdaptivePresenceEngine",
    "DEEP_FLOW",
    "IDLE_REVERIE",
    "IMMERSIVE_LOCK",
    "MICRO_PAUSE",
    "PRIVACY_SHIELD",
    "ProposalCandidate",
]
