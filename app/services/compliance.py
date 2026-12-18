"""Rule-based campaign compliance warnings for a clip.

The result is advisory. ``compliance_status`` is never "compliant": the best
possible state is ``needs_manual_review``, because final approval is always the
user's decision (an AI or rule check cannot establish that a clip is permitted).
"""
from __future__ import annotations

from typing import Any, Dict, List, Optional

from app.services.caption_service import caption_problems, compose_post_text, target_platforms


def _w(code: str, severity: str, message: str) -> Dict[str, str]:
    return {"code": code, "severity": severity, "message": message}


def evaluate_compliance(
    clip: Dict[str, Any],
    campaign: Optional[Dict[str, Any]],
    source_check: Optional[Dict[str, Any]],
) -> Dict[str, Any]:
    warnings: List[Dict[str, str]] = []
    if campaign:
        if source_check and not source_check.get("approved"):
            warnings.append(_w("source_not_authorized", "high", source_check.get("message") or "Source is not authorized."))
        duration = float(clip["end_seconds"]) - float(clip["start_seconds"])
        lo, hi = campaign.get("min_duration"), campaign.get("max_duration")
        if lo is not None and duration < lo - 0.5:
            warnings.append(_w("too_short", "high", f"Clip is {duration:.1f}s; campaign minimum is {lo}s."))
        if hi is not None and duration > hi + 0.5:
            warnings.append(_w("too_long", "high", f"Clip is {duration:.1f}s; campaign maximum is {hi}s."))

        captions = clip.get("platform_captions") or {}
        required_tags = campaign.get("required_hashtags") or []
        required_text = (campaign.get("required_caption_text") or "").strip()
        for platform in target_platforms(campaign):
            cfg = captions.get(platform)
            if not cfg:
                warnings.append(_w("caption_missing", "medium", f"No {platform} caption prepared yet."))
                continue
            text = compose_post_text(platform, cfg).lower()
            missing = [t for t in required_tags if t.lower() not in text]
            if missing:
                warnings.append(_w("hashtags_missing", "medium", f"{platform}: missing required hashtags {' '.join(missing)}."))
            if required_text and required_text.lower() not in text:
                warnings.append(_w("caption_text_missing", "medium", f"{platform}: required caption text is missing."))
            for problem in caption_problems(platform, cfg):
                warnings.append(_w("caption_invalid", "medium", problem))

        if campaign.get("required_branding"):
            warnings.append(_w("branding_check", "info", f"Verify required branding manually: {campaign['required_branding']}"))
        if campaign.get("content_restrictions"):
            warnings.append(_w("restrictions_check", "info", f"Verify content restrictions manually: {campaign['content_restrictions']}"))

    for flag in clip.get("quality_flags") or []:
        warnings.append(_w(flag["code"], "low", flag["message"]))

    blocking = [w for w in warnings if w["severity"] in ("high", "medium")]
    status = "issues_found" if blocking else "needs_manual_review"
    if not campaign:
        status = "no_campaign"
    return {"compliance_status": status, "compliance_warnings": warnings}
