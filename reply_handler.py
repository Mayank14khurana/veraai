"""Stateful reply handler for POST /v1/reply (Vera / magicpin AI Challenge)."""

from __future__ import annotations

import re
from typing import Any, Dict, Optional

from composer import _active_offers, _find_digest_item, _pick_catalog_offer, _salutation, _sanitize_taboos


AUTO_REPLY_PATTERNS = [
    r"thank you for contacting",
    r"thanks for contacting",
    r"our team will respond",
    r"we will get back to you",
    r"will get back to you shortly",
    r"currently away",
    r"currently unavailable",
    r"out of office",
    r"auto[- ]?reply",
    r"automated (message|response|reply)",
    r"business hours",
    r"reach out to you soon",
]

HOSTILE_OPTOUT_PATTERNS = [
    r"\bstop\b",
    r"\bunsubscribe\b",
    r"\bspam\b",
    r"\buseless\b",
    r"don'?t message",
    r"do not message",
    r"stop messaging",
    r"leave me alone",
    r"\bblock\b",
    r"not interested",
    r"band karo",
    r"mat bhejo",
]

WAIT_PATTERNS = [
    r"\bbusy\b",
    r"\blater\b",
    r"tomorrow",
    r"next week",
    r"in a meeting",
    r"with a (patient|customer|client)",
    r"call me (later|after)",
    r"abhi busy",
    r"baad mein",
]

COMMITMENT_PATTERNS = [
    r"\byes\b",
    r"\byep\b",
    r"\byeah\b",
    r"\bsure\b",
    r"\bok\b",
    r"\bokay\b",
    r"let'?s do it",
    r"lets do it",
    r"go ahead",
    r"what'?s next",
    r"whats next",
    r"\bsend\b",
    r"\bconfirm\b",
    r"i want to join",
    r"sounds good",
    r"please do",
    r"\bhaan\b",
    r"kar do",
    r"bhejo",
]


def _matches_any(text: str, patterns: list[str]) -> bool:
    return any(re.search(p, text, flags=re.IGNORECASE) for p in patterns)


def handle_reply(
    *,
    message: str,
    from_role: str,
    turn_number: int,
    merchant: Dict[str, Any],
    category: Dict[str, Any],
    trigger: Optional[Dict[str, Any]] = None,
    customer: Optional[Dict[str, Any]] = None,
    conv_state: Optional[Dict[str, Any]] = None,
) -> tuple[Dict[str, Any], Optional[str]]:
    """
    Decide next reply action: send | wait | end.
    Returns (response_dict, side_effect_flag) where side_effect_flag can be 'opt_out' or None.
    """
    msg = (message or "").strip()
    cat_slug = category.get("slug") or merchant.get("category_slug", "general")
    identity = merchant.get("identity", {})
    biz_name = identity.get("name", "your business")
    locality = identity.get("locality") or identity.get("city") or "your area"
    sal = _salutation(cat_slug, merchant)

    active_offers = _active_offers(merchant)
    offer_title = active_offers[0]["title"] if active_offers else None
    cat_offer = _pick_catalog_offer(category)
    best_offer = offer_title or (cat_offer["title"] if cat_offer else "your featured service")

    # 1. Auto-reply detection (end immediately to avoid burning 24h session turns)
    if _matches_any(msg, AUTO_REPLY_PATTERNS):
        return (
            {
                "action": "end",
                "rationale": "Detected WhatsApp Business canned auto-reply; ending immediately to avoid wasting session turns.",
            },
            None,
        )

    # 2. Hostile / opt-out detection (end immediately and suppress future outreach)
    if _matches_any(msg, HOSTILE_OPTOUT_PATTERNS):
        return (
            {
                "action": "end",
                "rationale": "Recipient requested to stop or expressed hostility; ending gracefully and opting out.",
            },
            "opt_out",
        )

    # 3. Deferral / busy detection (back off gracefully)
    if _matches_any(msg, WAIT_PATTERNS):
        return (
            {
                "action": "wait",
                "wait_seconds": 3600,
                "rationale": "Recipient asked to defer; backing off 60 minutes.",
            },
            None,
        )

    # 4. Customer-facing reply handling
    if from_role == "customer" or customer is not None:
        c_name = (customer or {}).get("identity", {}).get("name", "there")
        if _matches_any(msg, COMMITMENT_PATTERNS) or re.fullmatch(r"[12]", msg):
            body = (
                f"Confirmed, {c_name}! {biz_name} ({locality}) has locked your request for {best_offer}. "
                f"Here is your next step: arrive 5 min early or reply here if you need to reschedule."
            )
            return (
                {
                    "action": "send",
                    "body": _sanitize_taboos(body, category),
                    "cta": "none",
                    "rationale": "Customer confirmed; sending immediate booking confirmation.",
                },
                None,
            )
        body = (
            f"Hi {c_name}, {biz_name} ({locality}) has {best_offer} available. "
            f"Reply YES to confirm your slot."
        )
        return (
            {
                "action": "send",
                "body": _sanitize_taboos(body, category),
                "cta": "binary_yes_stop",
                "rationale": "Clarifying customer query with merchant's active offer and binary CTA.",
            },
            None,
        )

    # 5. Merchant commitment / intent-to-act -> immediate ACTION mode (NO qualifying questions!)
    if _matches_any(msg, COMMITMENT_PATTERNS):
        t_kind = (trigger or {}).get("kind", "")
        if t_kind == "research_digest" or "abstract" in msg.lower():
            item = _find_digest_item(category, (trigger or {}).get("payload", {}).get("top_item_id"), kind="research")
            summary = item.get("summary", "Key clinical finding ready.") if item else "Summary ready."
            source = item.get("source", "digest") if item else "digest"
            body = (
                f"Sending now, {sal} ({source}): {summary} "
                f"Here is a ready-to-share WhatsApp note for your {biz_name} patients: "
                f"'Routine checkups & preventive care keep small issues from becoming big ones — "
                f"book your {best_offer} slot at {biz_name}, {locality} this week.' "
                f"Confirmed and ready to post."
            )
        elif t_kind == "renewal_due":
            body = (
                f"Done, {sal} — sending the 1-click Pro renewal link for {biz_name} now. "
                f"Here is your confirmation: once completed, your GBP posts and {best_offer} campaign stay live without interruption."
            )
        else:
            body = (
                f"Done, {sal} — here is the live-ready draft for {biz_name} ({locality}) featuring '{best_offer}': "
                f"'Visit {biz_name} in {locality} this week — {best_offer}. Limited slots available, message to book.' "
                f"Next step: confirm to publish this to your Google Business Profile."
            )
        return (
            {
                "action": "send",
                "body": _sanitize_taboos(body, category),
                "cta": "none",
                "rationale": "Merchant expressed commitment/intent; switched immediately to action mode with concrete deliverable and zero qualifying questions.",
            },
            None,
        )

    # 6. Merchant objection / question / general turn
    if turn_number >= 5:
        return (
            {
                "action": "end",
                "rationale": "Reached conversation turn cap without clear commitment; closing politely.",
            },
            None,
        )

    msg_lower = msg.lower()
    perf = merchant.get("performance", {})
    views = perf.get("views")
    calls = perf.get("calls")
    stat_txt = f" ({views:,} views, {calls} calls in 30d)" if (views is not None and calls is not None) else ""

    if any(w in msg_lower for w in ["price", "cost", "how much", "charge", "fee"]):
        body = (
            f"{sal}, drafting and posting this for {biz_name} is included in your current plan — "
            f"the customer-facing offer stays '{best_offer}'. Reply YES to preview the draft in 2 min."
        )
    elif any(w in msg_lower for w in ["no time", "too long", "effort", "complicated"]):
        body = (
            f"{sal}, zero effort needed from your side — I'll write the full post for {biz_name} ({locality}) "
            f"around '{best_offer}' so you only review and tap approve. Reply YES to see it."
        )
    elif any(w in msg_lower for w in ["discount", "didn't work", "already tried"]):
        body = (
            f"Fair point, {sal}. Instead of a flat discount, '{best_offer}' frames a fixed service price "
            f"which converts better for {locality} traffic{stat_txt}. Want me to draft a non-discount GBP update instead?"
        )
    else:
        body = (
            f"{sal}, for {biz_name} in {locality}{stat_txt}, '{best_offer}' is the highest-converting next step. "
            f"Reply YES and I will draft and queue the GBP post in 5 min."
        )
    return (
        {
            "action": "send",
            "body": _sanitize_taboos(body, category),
            "cta": "binary_yes_stop",
            "rationale": "Addressed merchant follow-up with grounded performance data and single binary CTA.",
        },
        None,
    )
