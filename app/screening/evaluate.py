from __future__ import annotations

from ..config import FilterConfig, LlmConfig, ScoreConfig
from ..llm.analyst import analyze
from ..models import Decision, TokenSnapshot
from .filters import apply_filters, hard_failed
from .scoring import score_token


def evaluate_snapshot(
    snap: TokenSnapshot,
    filter_cfg: FilterConfig,
    score_cfg: ScoreConfig,
    llm_cfg: LlmConfig,
    roundtrip_loss_pct=None,
    use_llm: bool = True,
) -> Decision:
    snap.roundtrip_loss_pct = roundtrip_loss_pct

    filters = apply_filters(snap, filter_cfg, roundtrip_loss_pct=roundtrip_loss_pct)
    score = score_token(snap, score_cfg)
    failed = hard_failed(filters)

    reasons: list[str] = []

    if failed:
        for f in failed:
            reasons.append(f"[{f.name}] {f.reason}")
        return Decision(
            action="SKIP", mint=snap.mint, symbol=snap.symbol,
            score=score.total, reasons=reasons, filters=filters, snapshot=snap,
        )

    # lolos filter hard
    if score.total < score_cfg.buy_threshold:
        reasons.append(f"skor {score.total:.0f} < ambang {score_cfg.buy_threshold:.0f}")
        return Decision("SKIP", snap.mint, snap.symbol, score.total, reasons + score.notes, filters, snap)

    reasons.append(f"skor {score.total:.0f} ≥ {score_cfg.buy_threshold:.0f}")
    reasons.extend(score.notes)

    # LLM: hanya boleh veto
    llm_result = None
    if use_llm:
        llm_result = analyze(snap, llm_cfg)
        if llm_result:
            if llm_result["verdict"] == "skip" and llm_result["confidence"] >= llm_cfg.veto_confidence:
                reasons.append(
                    f"LLM veto (conf={llm_result['confidence']:.2f}): "
                    + "; ".join(llm_result.get("red_flags") or llm_result.get("reasons") or [])
                )
                return Decision("SKIP", snap.mint, snap.symbol, score.total, reasons, filters, snap, llm_result)
            if llm_result.get("red_flags"):
                reasons.append("LLM red flags: " + "; ".join(llm_result["red_flags"]))

    return Decision("BUY", snap.mint, snap.symbol, score.total, reasons, filters, snap, llm_result)
