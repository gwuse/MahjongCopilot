"""Game coach: AI agreement rate tracking, blunder detection, MJAI replay saving, and post-game review."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
import json
import math
import pathlib

from common.log_helper import LOGGER
from common.mj_helper import (
    GameInfo, MjaiType, MJAI_TILE_2_UNICODE,
    MJAI_MASK_LIST, MJAI_MASK_LIST_3P, mask_bits_to_bool_list,
)
from common.utils import Folder, GameMode, sub_folder


@dataclass
class DecisionRecord:
    """Single player decision compared against AI recommendation."""
    round_label: str
    hand: list[str]
    tsumohai: str | None
    ai_action: str
    player_action: str
    ai_prob: float
    player_prob: float
    prob_drop: float
    agreed: bool
    is_blunder: bool
    q_loss: float = 0.0
    score: float = 1.0


def _format_action(action_type: str, pai: str | None = None) -> str:
    if action_type == MjaiType.DAHAI and pai:
        return f"切{MJAI_TILE_2_UNICODE.get(pai, '')}{pai}"
    if action_type == MjaiType.REACH and pai:
        return f"立直+切{MJAI_TILE_2_UNICODE.get(pai, '')}{pai}"
    if action_type == MjaiType.REACH:
        return "立直"
    if action_type == MjaiType.NONE:
        return "跳过"
    if pai:
        return f"{action_type}({MJAI_TILE_2_UNICODE.get(pai, '')}{pai})"
    return action_type


def _lookup_option_prob(meta_options: list[tuple[str, float]], action_type: str, pai: str | None) -> float:
    """Look up probability of a player's chosen action from AI meta_options."""
    if not meta_options:
        return 0.0
    opt_map = dict(meta_options)
    if action_type == MjaiType.DAHAI and pai:
        return float(opt_map.get(pai, 0.0))
    if action_type == MjaiType.REACH:
        return float(opt_map.get('reach', 0.0))
    if action_type == MjaiType.PON:
        return float(opt_map.get('pon', 0.0))
    if action_type == MjaiType.CHI:
        return float(max(opt_map.get('chi_low', 0.0), opt_map.get('chi_mid', 0.0), opt_map.get('chi_high', 0.0)))
    if action_type in (MjaiType.ANKAN, MjaiType.KAKAN, MjaiType.DAIMINKAN):
        return float(opt_map.get('kan_select', 0.0))
    if action_type == MjaiType.NUKIDORA:
        return float(opt_map.get('nukidora', 0.0))
    if action_type == MjaiType.HORA:
        return float(opt_map.get('hora', 0.0))
    if action_type == MjaiType.RYUKYOKU:
        return float(opt_map.get('ryukyoku', 0.0))
    if action_type == MjaiType.NONE:
        return float(opt_map.get('none', 0.0))
    return 0.0


def _lookup_option_q(
    meta: dict | None,
    action_type: str,
    pai: str | None,
    is_3p: bool = False,
) -> float | None:
    """Look up raw Q-value of an action directly from reaction['meta'] if available."""
    if not meta or 'q_values' not in meta or 'mask_bits' not in meta:
        return None
    q_values = meta.get('q_values') or []
    mask_list = MJAI_MASK_LIST_3P if is_3p else MJAI_MASK_LIST
    mask = mask_bits_to_bool_list(meta['mask_bits'])
    q_map: dict[str, float] = {}
    q_idx = 0
    for i, code in enumerate(mask_list):
        if i < len(mask) and mask[i]:
            if q_idx < len(q_values):
                q_map[code] = float(q_values[q_idx])
            q_idx += 1

    if action_type == MjaiType.DAHAI and pai:
        return q_map.get(pai)
    if action_type == MjaiType.REACH:
        return q_map.get('reach')
    if action_type == MjaiType.PON:
        return q_map.get('pon')
    if action_type == MjaiType.CHI:
        vals = [q_map[k] for k in ('chi_low', 'chi_mid', 'chi_high') if k in q_map]
        return max(vals) if vals else None
    if action_type in (MjaiType.ANKAN, MjaiType.KAKAN, MjaiType.DAIMINKAN):
        return q_map.get('kan_select')
    if action_type == MjaiType.NUKIDORA:
        return q_map.get('nukidora')
    if action_type == MjaiType.HORA:
        return q_map.get('hora')
    if action_type == MjaiType.RYUKYOKU:
        return q_map.get('ryukyoku')
    if action_type == MjaiType.NONE:
        return q_map.get('none')
    return None


class GameCoach:
    """Tracks MJAI events, AI rating, Q-loss deviation, blunder alerts, and post-game review."""

    BLUNDER_Q_LOSS_THRESHOLD = 1.8      # ~ p_player <= p_ai / 6
    INACCURACY_Q_LOSS_THRESHOLD = 0.8   # ~ p_player <= p_ai / 2.2
    BLUNDER_PLAYER_PROB_MAX = 0.15
    PROB_EPS = 1e-4

    def __init__(self) -> None:
        self.mjai_events: list[dict] = []
        self.decisions: list[DecisionRecord] = []
        self._pending_ai_reaction: dict | None = None
        self._pending_game_info: GameInfo | None = None
        self.last_blunder_alert: str | None = None
        self._turns_since_blunder: int = 0
        self.last_saved_paths: tuple[str, str] | None = None
        self.last_review_summary: str | None = None

    def record_mjai_event(self, event: dict) -> None:
        """Append an MJAI protocol event for replay export."""
        if not event:
            return
        clean = {k: v for k, v in event.items() if k != 'can_act'}
        self.mjai_events.append(clean)

    def set_pending_decision(self, reaction: dict, gi: GameInfo | None) -> None:
        """Store the AI recommendation awaiting the player's actual move."""
        if reaction is None or gi is None:
            return
        self._pending_ai_reaction = reaction
        self._pending_game_info = gi

    def clear_pending_decision(self) -> None:
        self._pending_ai_reaction = None
        self._pending_game_info = None

    def evaluate_player_action(self, actual_type: str, actual_pai: str | None = None) -> DecisionRecord | None:
        """Compare player's actual action with the pending AI recommendation."""
        if self._pending_ai_reaction is None or self._pending_game_info is None:
            return None

        reaction = self._pending_ai_reaction
        gi = self._pending_game_info
        self._pending_ai_reaction = None
        self._pending_game_info = None

        ai_type = reaction.get('type')
        ai_pai = reaction.get('pai')
        reach_dahai = reaction.get('reach_dahai') if isinstance(reaction.get('reach_dahai'), dict) else None
        ai_reach_pai = reach_dahai.get('pai') if (ai_type == MjaiType.REACH and reach_dahai) else None
        ai_display_pai = ai_reach_pai if ai_type == MjaiType.REACH else ai_pai

        meta_options = reaction.get('meta_options') or []

        # Skip forced single-option turns (e.g. post-riichi forced tsumogiri) so they don't inflate agreement rate
        if meta_options and len(meta_options) <= 1 and actual_type == ai_type and ai_type != MjaiType.REACH:
            return None
        if gi.self_reached and ai_type == MjaiType.DAHAI and actual_type == MjaiType.DAHAI:
            # After riichi, discarding can only be a real decision if a non-discard alternative (e.g. ankan/hora/nukidora) existed
            if len(meta_options) <= 1:
                return None

        ai_prob = _lookup_option_prob(meta_options, ai_type, ai_pai)
        if ai_prob == 0.0 and meta_options:
            ai_prob = float(meta_options[0][1])

        has_meta_for_blunder = bool(meta_options)
        is_3p = bool(getattr(gi, 'is_3p', False))
        active_meta = reaction.get('meta') if isinstance(reaction.get('meta'), dict) else None
        eval_ai_type, eval_ai_pai = ai_type, ai_pai
        eval_player_type, eval_player_pai = actual_type, actual_pai

        # Determine exact agreement
        if ai_type == MjaiType.DAHAI:
            agreed = (actual_type == MjaiType.DAHAI and actual_pai == ai_pai)
            player_prob = ai_prob if agreed else _lookup_option_prob(meta_options, actual_type, actual_pai)
        elif ai_type == MjaiType.REACH:
            if actual_type != MjaiType.REACH:
                agreed = False
                player_prob = _lookup_option_prob(meta_options, actual_type, actual_pai)
            elif ai_reach_pai is not None and actual_pai is not None:
                agreed = (actual_pai == ai_reach_pai)
                if agreed:
                    player_prob = ai_prob
                else:
                    reach_meta = (reach_dahai.get('meta_options') or []) if reach_dahai else []
                    active_meta = reach_dahai.get('meta') if (reach_dahai and isinstance(reach_dahai.get('meta'), dict)) else None
                    eval_ai_type, eval_ai_pai = MjaiType.DAHAI, ai_reach_pai
                    eval_player_type, eval_player_pai = MjaiType.DAHAI, actual_pai
                    if reach_meta:
                        ai_prob = _lookup_option_prob(reach_meta, MjaiType.DAHAI, ai_reach_pai)
                        if ai_prob == 0.0:
                            ai_prob = float(reach_meta[0][1])
                        player_prob = _lookup_option_prob(reach_meta, MjaiType.DAHAI, actual_pai)
                        has_meta_for_blunder = True
                    else:
                        player_prob = 0.0
                        has_meta_for_blunder = False
            else:
                agreed = True
                player_prob = ai_prob
        else:
            agreed = (actual_type == ai_type)
            player_prob = ai_prob if agreed else _lookup_option_prob(meta_options, actual_type, actual_pai)

        prob_drop = max(0.0, ai_prob - player_prob) if has_meta_for_blunder else 0.0

        # Calculate value deviation ΔQ = Q* - Q_player (prefer exact raw Q-values; fall back to ln(p*/p))
        if agreed:
            q_loss = 0.0
            score = 1.0
        elif has_meta_for_blunder:
            ai_q = _lookup_option_q(active_meta, eval_ai_type, eval_ai_pai, is_3p=is_3p)
            pl_q = _lookup_option_q(active_meta, eval_player_type, eval_player_pai, is_3p=is_3p)
            if ai_q is not None and pl_q is not None:
                q_loss = max(0.0, ai_q - pl_q)
            else:
                p_best = max(ai_prob, self.PROB_EPS)
                p_pl = max(player_prob, self.PROB_EPS)
                q_loss = max(0.0, math.log(p_best / p_pl))
            score = math.exp(-0.5 * q_loss)
        else:
            q_loss = 0.0
            score = 0.0

        is_blunder = (
            not agreed
            and has_meta_for_blunder
            and q_loss >= self.BLUNDER_Q_LOSS_THRESHOLD
            and player_prob <= self.BLUNDER_PLAYER_PROB_MAX
        )

        round_label = f"{gi.bakaze or '?'}{gi.kyoku or '?'}-{gi.honba or 0}"
        ai_str = _format_action(ai_type, ai_display_pai)
        player_str = _format_action(actual_type, actual_pai)

        record = DecisionRecord(
            round_label=round_label,
            hand=list(gi.my_tehai) if gi.my_tehai else [],
            tsumohai=gi.my_tsumohai,
            ai_action=ai_str,
            player_action=player_str,
            ai_prob=ai_prob,
            player_prob=player_prob,
            prob_drop=prob_drop,
            agreed=agreed,
            is_blunder=is_blunder,
            q_loss=q_loss,
            score=score,
        )
        self.decisions.append(record)

        if is_blunder:
            self.last_blunder_alert = (
                f"[{round_label}] {player_str}({player_prob*100:.0f}%)→{ai_str}({ai_prob*100:.0f}%) ΔQ={q_loss:.2f}"
            )
            self._turns_since_blunder = 0
            LOGGER.info("[Coach] 恶手: %s", self.last_blunder_alert)
        else:
            self._turns_since_blunder += 1

        return record

    def get_recent_blunders(self, max_count: int = 5) -> list[str]:
        """Return formatted strings for the most recent `max_count` blunders in this match."""
        blunders = [d for d in self.decisions if d.is_blunder]
        recent = blunders[-max_count:]
        return [
            f"⚠ [{d.round_label}] {d.player_action}({d.player_prob*100:.0f}%)→{d.ai_action}({d.ai_prob*100:.0f}%) ΔQ={d.q_loss:.2f}"
            for d in recent
        ]

    @property
    def total_decisions(self) -> int:
        return len(self.decisions)

    @property
    def agreed_decisions(self) -> int:
        return sum(1 for d in self.decisions if d.agreed)

    @property
    def blunder_count(self) -> int:
        return sum(1 for d in self.decisions if d.is_blunder)

    @property
    def agreement_rate(self) -> float | None:
        if not self.decisions:
            return None
        return self.agreed_decisions / self.total_decisions

    @property
    def ai_rating(self) -> float | None:
        """0-100 Mortal-style quality rating based on mean sqrt(p_player / p_best)."""
        if not self.decisions:
            return None
        return (sum(d.score for d in self.decisions) / self.total_decisions) * 100.0

    @property
    def avg_q_loss(self) -> float | None:
        """Mean Q-value loss (ΔQ) across evaluated decisions."""
        if not self.decisions:
            return None
        return sum(d.q_loss for d in self.decisions) / self.total_decisions

    def get_status_line(self, max_blunders: int = 5) -> str:
        """Multi-line summary for HUD / GUI: AI rating, agreement rate, and up to 5 recent blunders."""
        if not self.decisions:
            return ""
        rating = self.ai_rating
        rate = self.agreement_rate * 100
        lines = [
            f"AI评分: {rating:.1f} | 一致: {rate:.1f}%({self.agreed_decisions}/{self.total_decisions}) | 恶手: {self.blunder_count}"
        ]
        recent = self.get_recent_blunders(max_blunders)
        if recent:
            lines.extend(recent)
        return "\n".join(lines)

    def build_review_summary(self, top_n: int = 5) -> str:
        """Build human-readable post-game review summary sorted by Q-loss (ΔQ)."""
        lines = ["=== 对局 AI 复盘摘要 ==="]
        if not self.decisions:
            lines.append("本局无有效决策记录。")
            return "\n".join(lines)

        rating = self.ai_rating
        avg_q = self.avg_q_loss
        rate = self.agreement_rate * 100
        lines.append(
            f"总决策: {self.total_decisions} | AI评分: {rating:.1f} | 均偏ΔQ: {avg_q:.2f} | "
            f"AI一致率: {rate:.1f}% ({self.agreed_decisions}/{self.total_decisions}) | 恶手数: {self.blunder_count}"
        )

        mistakes = [d for d in self.decisions if not d.agreed and (d.q_loss > 0 or d.prob_drop > 0)]
        mistakes.sort(key=lambda d: (d.q_loss, d.prob_drop), reverse=True)
        if mistakes:
            lines.append(f"\n最大 {min(top_n, len(mistakes))} 个分歧/失误 (按ΔQ排序):")
            for idx, m in enumerate(mistakes[:top_n], 1):
                hand_str = ''.join(MJAI_TILE_2_UNICODE.get(t, t) for t in m.hand)
                if m.tsumohai:
                    hand_str += f"+{MJAI_TILE_2_UNICODE.get(m.tsumohai, m.tsumohai)}"
                if m.is_blunder:
                    tag = "[恶手]"
                elif m.q_loss >= self.INACCURACY_Q_LOSS_THRESHOLD:
                    tag = "[微瑕]"
                else:
                    tag = "[分歧]"
                lines.append(
                    f"{idx}. {tag} [{m.round_label}] 实际: {m.player_action}({m.player_prob*100:.0f}%) "
                    f"vs AI: {m.ai_action}({m.ai_prob*100:.0f}%) | ΔQ={m.q_loss:.2f} | 手牌: {hand_str}"
                )
        else:
            lines.append("完美对局！所有决策均与 AI 一致。")

        return "\n".join(lines)

    def save_replay_and_review(
        self,
        game_mode: GameMode | None,
        seat: int,
        output_dir: str | pathlib.Path | None = None,
    ) -> tuple[str, str] | None:
        """Save MJAI replay (.mjai.json JSONL) and review summary (.txt) to disk."""
        if not self.mjai_events and not self.decisions:
            return None

        target_dir = pathlib.Path(output_dir) if output_dir else sub_folder(Folder.REPLAY)
        target_dir.mkdir(parents=True, exist_ok=True)
        ts = datetime.now().strftime("%Y%m%d_%H%M%S")
        mode_str = game_mode.value if isinstance(game_mode, GameMode) else "MJ"
        stem = f"{ts}_{mode_str}_seat{seat}"

        replay_path = target_dir / f"{stem}.mjai.json"
        review_path = target_dir / f"{stem}_review.txt"

        with open(replay_path, 'w', encoding='utf-8') as f:
            for ev in self.mjai_events:
                f.write(json.dumps(ev, ensure_ascii=False) + '\n')

        summary = self.build_review_summary(top_n=5)
        self.last_review_summary = summary
        with open(review_path, 'w', encoding='utf-8') as f:
            f.write(summary + '\n')

        self.last_saved_paths = (str(replay_path), str(review_path))
        LOGGER.info("Saved MJAI replay to %s and review to %s", replay_path, review_path)
        return self.last_saved_paths
