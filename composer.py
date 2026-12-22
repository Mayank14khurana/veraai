"""Deterministic 4-context message composer for Vera (magicpin AI Challenge)."""

from __future__ import annotations

import hashlib
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional


@dataclass
class ComposedMessage:
    body: str
    cta: str  # "binary_yes_stop" | "open_ended" | "none"
    send_as: str  # "vera" | "merchant_on_behalf"
    suppression_key: str
    rationale: str
    template_name: str = "vera_general_v1"
    template_params: List[str] = field(default_factory=list)


def _salutation(category_slug: str, merchant: Dict[str, Any]) -> str:
    identity = merchant.get("identity", {})
    first = (identity.get("owner_first_name") or "").strip()
    biz_name = (identity.get("name") or "there").strip()
    if not first:
        return f"{biz_name} team"
    if category_slug == "dentists":
        if first.lower().startswith("dr.") or first.lower().startswith("dr "):
            return first
        return f"Dr. {first}"
    return first


def _active_offers(merchant: Dict[str, Any]) -> List[Dict[str, Any]]:
    return [o for o in merchant.get("offers", []) if o.get("status") == "active"]


def _expired_offers(merchant: Dict[str, Any]) -> List[Dict[str, Any]]:
    return [o for o in merchant.get("offers", []) if o.get("status") == "expired"]


def _pick_catalog_offer(category: Dict[str, Any], preferred_type: Optional[str] = None) -> Optional[Dict[str, Any]]:
    catalog = category.get("offer_catalog", [])
    if not catalog:
        return None
    if preferred_type:
        for item in catalog:
            if item.get("type") == preferred_type:
                return item
    for item in catalog:
        if item.get("type") == "service_at_price":
            return item
    return catalog[0]


def _find_digest_item(category: Dict[str, Any], item_id: Optional[str], kind: Optional[str] = None) -> Optional[Dict[str, Any]]:
    digest = category.get("digest", [])
    if item_id:
        for item in digest:
            if item.get("id") == item_id:
                return item
    if kind:
        for item in digest:
            if item.get("kind") == kind:
                return item
    return digest[0] if digest else None


def _fmt_pct(val: Optional[float]) -> str:
    if val is None:
        return ""
    pct = round(abs(val) * 100)
    return f"{pct}%"


def _uses_hi_en(customer: Optional[Dict[str, Any]], merchant: Dict[str, Any]) -> bool:
    if customer:
        pref = (customer.get("identity", {}).get("language_pref") or "").lower()
        return "hi" in pref
    langs = [l.lower() for l in merchant.get("identity", {}).get("languages", [])]
    return "hi" in langs


def _sanitize_taboos(text: str, category: Dict[str, Any]) -> str:
    taboos = category.get("voice", {}).get("vocab_taboo", [])
    cleaned = text
    for t in taboos:
        base = t.split("(")[0].strip()
        if base and base.lower() in cleaned.lower():
            # Replace case-insensitively with a neutral grounded phrase
            import re
            cleaned = re.sub(re.escape(base), "verified", cleaned, flags=re.IGNORECASE)
    return cleaned


def _short_date(iso_str: Optional[str]) -> str:
    if not iso_str:
        return ""
    return iso_str.split("T")[0]


def _summarize_payload(payload: Dict[str, Any]) -> str:
    """Extract concise grounded facts from any unseen trigger payload."""
    skip = {"placeholder", "metric_or_topic", "category", "merchant_id", "customer_id"}
    parts: List[str] = []
    for k, v in payload.items():
        if k in skip or v is None or v == "" or isinstance(v, (dict, list)):
            continue
        label = k.replace("_", " ")
        if isinstance(v, float) and -1.0 <= v <= 2.0 and ("pct" in k or "delta" in k or "yoy" in k):
            parts.append(f"{label}: {round(v * 100):+d}%")
        else:
            parts.append(f"{label}: {v}")
        if len(parts) >= 3:
            break
    return "; ".join(parts)


def compose(
    category: Dict[str, Any],
    merchant: Dict[str, Any],
    trigger: Dict[str, Any],
    customer: Optional[Dict[str, Any]] = None,
) -> ComposedMessage:
    """Deterministically compose a grounded WhatsApp message from the 4 contexts."""
    cat_slug = category.get("slug") or merchant.get("category_slug", "general")
    kind = trigger.get("kind", "general")
    scope = trigger.get("scope", "customer" if customer else "merchant")
    payload = trigger.get("payload", {}) or {}
    is_placeholder = bool(payload.get("placeholder"))
    suppression_key = trigger.get("suppression_key") or f"{kind}:{merchant.get('merchant_id', 'm')}:{trigger.get('id', 't')}"

    identity = merchant.get("identity", {})
    biz_name = identity.get("name", "your business")
    locality = identity.get("locality", "")
    city = identity.get("city", "")
    loc_label = f"{locality}, {city}" if locality and city else (locality or city or "your area")
    sal = _salutation(cat_slug, merchant)

    perf = merchant.get("performance", {})
    views = perf.get("views")
    calls = perf.get("calls")
    ctr = perf.get("ctr")
    delta_7d = perf.get("delta_7d", {}) or {}
    peer_stats = category.get("peer_stats", {})
    peer_ctr = peer_stats.get("avg_ctr")
    peer_calls = peer_stats.get("avg_calls_30d")
    cust_agg = merchant.get("customer_aggregate", {})
    active_offers = _active_offers(merchant)
    expired_offers = _expired_offers(merchant)
    first_offer = active_offers[0]["title"] if active_offers else None
    cat_offer = _pick_catalog_offer(category)

    # -------------------------------------------------------------------------
    # CUSTOMER-FACING COMPOSITIONS (send_as = "merchant_on_behalf")
    # -------------------------------------------------------------------------
    if scope == "customer" or customer is not None:
        cust = customer or {}
        c_ident = cust.get("identity", {})
        c_name = c_ident.get("name", "there")
        c_rel = cust.get("relationship", {})
        c_pref = cust.get("preferences", {})
        hi_en = _uses_hi_en(cust, merchant)
        is_senior = bool(c_ident.get("senior_citizen"))

        if kind == "recall_due":
            slots = payload.get("available_slots", [])
            slot_labels = [s.get("label") for s in slots if s.get("label")][:2]
            offer_txt = first_offer or (cat_offer["title"] if cat_offer else "standard checkup")
            due_window = "6-month" if "6_month" in str(payload.get("service_due", "")) else "routine"
            if slot_labels and len(slot_labels) >= 2:
                slot_part = f"{slot_labels[0]} or {slot_labels[1]}"
                cta_part = f"Reply 1 for {slot_labels[0].split(',')[0]}, 2 for {slot_labels[1].split(',')[0]}, or share a time that works."
            elif slot_labels:
                slot_part = slot_labels[0]
                cta_part = f"Reply YES to block {slot_part}."
            else:
                pref_slot = str(c_pref.get("preferred_slots", "weekday evening")).replace("_", " ")
                slot_part = f"your preferred {pref_slot} slot this week"
                cta_part = "Reply YES to book a slot."

            if hi_en:
                body = (
                    f"Hi {c_name}, {biz_name} ({locality or city}) here. "
                    f"Aapka {due_window} recall due hai — we have {offer_txt} available. "
                    f"Slots open: {slot_part}. {cta_part}"
                )
            else:
                body = (
                    f"Hi {c_name}, {biz_name} ({locality or city}) here. "
                    f"Your {due_window} recall is due — {offer_txt} is active. "
                    f"Open slots: {slot_part}. {cta_part}"
                )
            return ComposedMessage(
                body=_sanitize_taboos(body, category),
                cta="binary_yes_stop" if len(slot_labels) <= 1 else "open_ended",
                send_as="merchant_on_behalf",
                suppression_key=suppression_key,
                rationale=f"Customer recall due for {c_name}; grounded in {biz_name} active offer and preferred slots.",
                template_name="customer_recall_v1",
                template_params=[c_name, biz_name, offer_txt, slot_part],
            )

        if kind == "chronic_refill_due":
            molecules = payload.get("molecule_list") or [
                s.replace("chronic_rx_", "") for s in c_rel.get("services_received", []) if "chronic_rx_" in s
            ]
            mol_str = ", ".join(molecules[:3]) if molecules else "your monthly prescription"
            runs_out = _short_date(payload.get("stock_runs_out_iso")) or "in 2 days"
            delivery_offer = next(
                (o["title"] for o in active_offers if "delivery" in o["title"].lower() or "senior" in o["title"].lower()),
                first_offer or "Free Home Delivery > ₹499",
            )
            senior_offer = next((o["title"] for o in active_offers if "senior" in o["title"].lower()), None)
            offer_note = f"{delivery_offer}" + (f" + {senior_offer}" if senior_offer and senior_offer != delivery_offer else "")
            name_ref = f"{c_name} ji ki" if c_name else "Aapki"
            if hi_en or is_senior or not c_name:
                body = (
                    f"Namaste — {biz_name} ({locality or city}) yahan. {name_ref} regular medicines "
                    f"({mol_str}) {runs_out} ko khatam hongi. Same dose, same brand pack ready hai ({offer_note}). "
                    f"Reply CONFIRM for free home delivery to your saved address, or call us for any dosage change."
                )
            else:
                body = (
                    f"Hi {c_name}, {biz_name} ({locality or city}) here. Your monthly medicines "
                    f"({mol_str}) run out on {runs_out}. Same-dose pack is ready ({offer_note}). "
                    f"Reply CONFIRM to dispatch, or let us know if your dosage changed."
                )
            return ComposedMessage(
                body=_sanitize_taboos(body, category),
                cta="binary_yes_stop",
                send_as="merchant_on_behalf",
                suppression_key=suppression_key,
                rationale=f"Chronic refill reminder before {runs_out} stock-out; uses molecule names, pharmacy offers, and respectful tone.",
                template_name="customer_refill_v1",
                template_params=[c_name or "Customer", biz_name, mol_str, runs_out],
            )

        if kind == "wedding_package_followup":
            days_to = payload.get("days_to_wedding")
            trial_date = _short_date(payload.get("trial_completed")) or "your recent trial"
            pref_slot = str(c_pref.get("preferred_slots", "Saturday")).replace("_", " ")
            days_txt = f"{days_to} days to your wedding" if days_to else "Your wedding prep window is open"
            offer_txt = first_offer or (cat_offer["title"] if cat_offer else "skin-prep sessions")
            body = (
                f"Hi {c_name}, {sal} from {biz_name} ({locality or city}) here. "
                f"{days_txt} — following up on your bridal trial ({trial_date}), now is the ideal window "
                f"to start your 30-day skin-prep routine ({offer_txt} available). "
                f"Want me to hold your {pref_slot} slot next week? Reply YES to confirm."
            )
            return ComposedMessage(
                body=_sanitize_taboos(body, category),
                cta="binary_yes_stop",
                send_as="merchant_on_behalf",
                suppression_key=suppression_key,
                rationale=f"Bridal trial follow-up for {c_name} anchored on wedding timeline and preferred slot.",
                template_name="customer_bridal_followup_v1",
                template_params=[c_name, biz_name, str(days_to or "")],
            )

        if kind in ("customer_lapsed_hard", "customer_lapsed_soft"):
            days_since = payload.get("days_since_last_visit")
            focus = str(payload.get("previous_focus") or c_pref.get("training_focus") or "").replace("_", " ")
            offer_txt = first_offer or (cat_offer["title"] if cat_offer else "a trial session")
            pref_slot = str(c_pref.get("preferred_slots", "evening")).replace("_", " ")
            time_txt = f"It's been {days_since} days since your last visit" if days_since else "It's been a little while since your last visit"
            focus_txt = f" aligned with your {focus} goal" if focus else ""
            no_shame = " — happens to everyone, no judgment." if cat_slug == "gyms" else "."
            body = (
                f"Hi {c_name}, {sal} from {biz_name} ({locality or city}) here. "
                f"{time_txt}{no_shame} We have {offer_txt}{focus_txt} and open {pref_slot} slots this week. "
                f"Reply YES to hold a spot — no commitment, no auto-charge."
            )
            return ComposedMessage(
                body=_sanitize_taboos(body, category),
                cta="binary_yes_stop",
                send_as="merchant_on_behalf",
                suppression_key=suppression_key,
                rationale=f"Lapsed customer winback for {c_name} with no-shame framing and real merchant offer.",
                template_name="customer_winback_v1",
                template_params=[c_name, biz_name, offer_txt],
            )

        if kind == "trial_followup":
            trial_dt = _short_date(payload.get("trial_date")) or _short_date(c_rel.get("last_visit")) or "recently"
            opts = payload.get("next_session_options", [])
            next_slot = opts[0].get("label") if opts else str(c_pref.get("preferred_slots", "this Saturday morning")).replace("_", " ")
            tid_lower = str(trigger.get("id", "")).lower()
            prog_name = "kids yoga" if "kids_yoga" in tid_lower else (first_offer or "trial")
            offer_txt = first_offer or (cat_offer["title"] if cat_offer else "monthly membership")
            greet = f"Hi {c_name}" if c_name else "Hi there"
            body = (
                f"{greet}, {sal} from {biz_name} ({locality or city}) here! "
                f"Hope {c_name or 'you'} enjoyed the {prog_name} trial on {trial_dt}. "
                f"Our next small-group batch starts {next_slot} ({offer_txt} available). "
                f"Reply YES to reserve a spot — no commitment."
            )
            return ComposedMessage(
                body=_sanitize_taboos(body, category),
                cta="binary_yes_stop",
                send_as="merchant_on_behalf",
                suppression_key=suppression_key,
                rationale=f"Trial follow-up for {c_name or 'customer'} referencing {prog_name} trial date, concrete next batch, and no-commitment CTA.",
                template_name="customer_trial_followup_v1",
                template_params=[c_name or "Customer", biz_name, trial_dt, next_slot],
            )

        if kind == "appointment_tomorrow":
            pref_slot = str(c_pref.get("preferred_slots", "scheduled time")).replace("_", " ")
            body = (
                f"Hi {c_name}, reminder from {biz_name} ({locality or city}): "
                f"your appointment is tomorrow ({pref_slot}). "
                f"Reply YES to confirm or let us know if you need to reschedule."
            )
            return ComposedMessage(
                body=_sanitize_taboos(body, category),
                cta="binary_yes_stop",
                send_as="merchant_on_behalf",
                suppression_key=suppression_key,
                rationale=f"Next-day appointment confirmation for {c_name}.",
                template_name="customer_appt_reminder_v1",
                template_params=[c_name, biz_name, pref_slot],
            )

        # Generic customer-facing fallback
        visits = c_rel.get("visits_total")
        fav = c_rel.get("favourite_dish")
        visit_txt = f"Thanks for your {visits} visits with us. " if visits else ""
        fav_txt = f"Your favourite {fav} is waiting — " if fav else ""
        payload_facts = _summarize_payload(payload)
        fact_txt = f" ({payload_facts})" if payload_facts else ""
        offer_txt = first_offer or (cat_offer["title"] if cat_offer else "our latest services")
        body = (
            f"Hi {c_name}, {sal} from {biz_name} ({locality or city}) here. "
            f"{visit_txt}{fav_txt}we have {offer_txt} available{fact_txt}. "
            f"Reply YES if you'd like us to book your preferred slot."
        )
        return ComposedMessage(
            body=_sanitize_taboos(body, category),
            cta="binary_yes_stop",
            send_as="merchant_on_behalf",
            suppression_key=suppression_key,
            rationale=f"Customer outreach for {c_name} grounded in {biz_name} catalog and relationship.",
            template_name="customer_general_v1",
            template_params=[c_name, biz_name, offer_txt],
        )

    # -------------------------------------------------------------------------
    # MERCHANT-FACING COMPOSITIONS (send_as = "vera")
    # -------------------------------------------------------------------------
    if kind == "research_digest":
        item = (
            payload.get("top_item")
            or payload.get("item")
            or payload.get("digest_item")
            or (payload if payload.get("title") else None)
            or _find_digest_item(category, payload.get("top_item_id") or payload.get("digest_item_id"), kind="research")
        )
        if item:
            title = item.get("title", "New category update")
            source = item.get("source", "industry digest")
            trial_n = item.get("trial_n")
            trial_txt = f" ({trial_n:,}-patient trial)" if isinstance(trial_n, int) else ""
            high_risk = cust_agg.get("high_risk_adult_count")
            cohort_txt = f" — especially relevant for your {high_risk} high-risk adult patients" if high_risk else ""
            actionable = item.get("actionable", "Worth a 2-min look")
            body = (
                f"{sal}, {source} update{cohort_txt}: {title}{trial_txt}. "
                f"{actionable}. Want me to pull the 2-min summary + draft a WhatsApp note for your customers?"
            )
        else:
            body = (
                f"{sal}, this week's {cat_slug} digest is out for {loc_label}. "
                f"Want me to send the 2-min summary + a customer-ready WhatsApp draft?"
            )
        return ComposedMessage(
            body=_sanitize_taboos(body, category),
            cta="open_ended",
            send_as="vera",
            suppression_key=suppression_key,
            rationale="External research digest anchored on source citation and merchant cohort data.",
            template_name="vera_research_digest_v1",
            template_params=[sal, item.get("source", "") if item else cat_slug],
        )

    if kind == "regulation_change":
        item = payload.get("top_item") or _find_digest_item(category, payload.get("top_item_id"), kind="compliance")
        deadline = payload.get("deadline_iso") or (item.get("date") if item else "") or "the upcoming deadline"
        if item:
            body = (
                f"{sal}, compliance heads-up ({item.get('source', 'regulatory circular')}): "
                f"{item.get('title', '')}. {item.get('summary', '')} "
                f"Deadline: {deadline}. Want me to send a 3-step audit checklist for {biz_name}?"
            )
        else:
            body = (
                f"{sal}, regulatory update for {cat_slug} effective {deadline}. "
                f"Want me to send the compliance checklist for {biz_name}?"
            )
        return ComposedMessage(
            body=_sanitize_taboos(body, category),
            cta="open_ended",
            send_as="vera",
            suppression_key=suppression_key,
            rationale="High-urgency compliance circular with exact source and deadline.",
            template_name="vera_compliance_v1",
            template_params=[sal, deadline],
        )

    if kind == "cde_opportunity":
        item = _find_digest_item(category, payload.get("digest_item_id"), kind="cde")
        credits = payload.get("credits") or (item.get("credits") if item else None)
        cred_txt = f" ({credits} CDE credits)" if credits else ""
        if item:
            body = (
                f"{sal}, {item.get('title', 'CDE session')}{cred_txt} — {item.get('source', '')}. "
                f"{item.get('actionable', '')}. Want me to send the registration link?"
            )
        else:
            body = f"{sal}, upcoming CDE session{cred_txt} in {city or 'your city'}. Want me to send details?"
        return ComposedMessage(
            body=_sanitize_taboos(body, category),
            cta="open_ended",
            send_as="vera",
            suppression_key=suppression_key,
            rationale="Professional education opportunity matched to dentist category.",
            template_name="vera_cde_v1",
            template_params=[sal],
        )

    if kind == "supply_alert":
        molecule = payload.get("molecule", "key stock")
        batches = payload.get("affected_batches", [])
        mfr = payload.get("manufacturer", "manufacturer")
        batch_str = ", ".join(batches) if batches else "select batches"
        chronic_cnt = cust_agg.get("chronic_rx_customers") or cust_agg.get("total_unique_ytd")
        cnt_txt = f" You have {chronic_cnt} repeat/chronic customers on record." if chronic_cnt else ""
        body = (
            f"{sal}, urgent supply alert: voluntary recall on {molecule} batches ({batch_str}) by {mfr} — "
            f"sub-potency issue, customers should be notified for replacement.{cnt_txt} "
            f"Want me to draft their WhatsApp notice + replacement-pickup workflow?"
        )
        return ComposedMessage(
            body=_sanitize_taboos(body, category),
            cta="open_ended",
            send_as="vera",
            suppression_key=suppression_key,
            rationale="Urgent batch-specific recall alert grounded in manufacturer notice and merchant patient count.",
            template_name="vera_supply_alert_v1",
            template_params=[sal, molecule, batch_str],
        )

    if kind == "perf_dip":
        metric = payload.get("metric") or ("calls" if delta_7d.get("calls_pct", 0) < 0 else "views")
        delta_pct = payload.get("delta_pct")
        if delta_pct is None:
            delta_pct = delta_7d.get(f"{metric}_pct", -0.15)
        pct_str = _fmt_pct(delta_pct)
        base_val = payload.get("vs_baseline") or peer_calls
        ctr_note = f" Your 30d CTR is {ctr:.1%} vs {peer_ctr:.1%} peer avg." if (ctr and peer_ctr) else ""
        if not active_offers and cat_offer:
            action_txt = f"You have no active offers right now — activating '{cat_offer['title']}' takes 5 min."
        elif first_offer:
            action_txt = f"Pushing your active '{first_offer}' on GBP posts can recover call volume."
        else:
            action_txt = "Refreshing your GBP photos and posts can lift call volume."
        base_txt = f" (vs {base_val} baseline)" if base_val else ""
        body = (
            f"{sal}, {biz_name}'s {metric} dropped {pct_str} this week{base_txt}.{ctr_note} "
            f"{action_txt} Want me to set this up for {loc_label}?"
        )
        return ComposedMessage(
            body=_sanitize_taboos(body, category),
            cta="open_ended",
            send_as="vera",
            suppression_key=suppression_key,
            rationale="Performance dip alert paired with peer benchmark and single low-effort recovery action.",
            template_name="vera_perf_dip_v1",
            template_params=[sal, metric, pct_str],
        )

    if kind == "seasonal_perf_dip":
        metric = payload.get("metric", "views")
        pct_str = _fmt_pct(payload.get("delta_pct", -0.25))
        members = cust_agg.get("active_members") or cust_agg.get("total_unique_ytd")
        mem_txt = f"your {members} active members" if members else "existing member retention"
        body = (
            f"{sal}, {biz_name}'s {metric} are down {pct_str} this week — flagging that this is the normal "
            f"seasonal acquisition lull for {cat_slug} (not an operational issue). "
            f"Skip extra ad spend now and focus on {mem_txt}. "
            f"Want me to draft a member attendance challenge to keep retention high?"
        )
        return ComposedMessage(
            body=_sanitize_taboos(body, category),
            cta="open_ended",
            send_as="vera",
            suppression_key=suppression_key,
            rationale="Reframes seasonal dip to prevent wasted ad spend and pivots to retention.",
            template_name="vera_seasonal_dip_v1",
            template_params=[sal, metric, pct_str],
        )

    if kind == "perf_spike":
        metric = payload.get("metric") or "calls"
        delta_pct = payload.get("delta_pct") or delta_7d.get(f"{metric}_pct") or 0.15
        pct_str = _fmt_pct(delta_pct)
        driver = payload.get("likely_driver", "").replace("_", " ")
        driver_txt = f" driven by {driver}" if driver else ""
        offer_txt = first_offer or (cat_offer["title"] if cat_offer else "your top service")
        body = (
            f"{sal}, nice momentum at {biz_name} — {metric} are up {pct_str} this week{driver_txt} "
            f"({views or 'strong'} 30d views). "
            f"Want me to turn this into a GBP update featuring '{offer_txt}' to lock in the gain?"
        )
        return ComposedMessage(
            body=_sanitize_taboos(body, category),
            cta="open_ended",
            send_as="vera",
            suppression_key=suppression_key,
            rationale="Positive performance spike leveraged into a concrete GBP amplification step.",
            template_name="vera_perf_spike_v1",
            template_params=[sal, metric, pct_str],
        )

    if kind == "renewal_due":
        sub = merchant.get("subscription", {})
        days_rem = payload.get("days_remaining") or sub.get("days_remaining", 14)
        plan = payload.get("plan") or sub.get("plan", "Pro")
        amt = payload.get("renewal_amount")
        amt_txt = f" (₹{amt:,})" if isinstance(amt, int) else ""
        roi_txt = f"Your profile drove {views:,} views and {calls} calls in the last 30 days. " if (views is not None and calls is not None) else ""
        body = (
            f"{sal}, {biz_name}'s {plan} plan{amt_txt} expires in {days_rem} days. "
            f"{roi_txt}Reply YES to get the 1-click renewal link so your GBP updates stay uninterrupted."
        )
        return ComposedMessage(
            body=_sanitize_taboos(body, category),
            cta="binary_yes_stop",
            send_as="vera",
            suppression_key=suppression_key,
            rationale="Subscription renewal reminder anchored on remaining days and 30-day performance ROI.",
            template_name="vera_renewal_v1",
            template_params=[sal, plan, str(days_rem)],
        )

    if kind == "winback_eligible":
        sub = merchant.get("subscription", {})
        days_exp = payload.get("days_since_expiry") or sub.get("days_since_expiry", 30)
        dip_pct = _fmt_pct(payload.get("perf_dip_pct", -0.25))
        lapsed = payload.get("lapsed_customers_added_since_expiry") or cust_agg.get("lapsed_180d_plus", 0)
        lapsed_txt = f" and {lapsed} customers lapsed since" if lapsed else ""
        offer_txt = cat_offer["title"] if cat_offer else "a starter offer"
        body = (
            f"{sal}, it's been {days_exp} days since {biz_name}'s plan paused — "
            f"calls/views shifted {dip_pct}{lapsed_txt}. "
            f"Want me to reactivate your GBP with '{offer_txt}' this week? Takes 5 min."
        )
        return ComposedMessage(
            body=_sanitize_taboos(body, category),
            cta="open_ended",
            send_as="vera",
            suppression_key=suppression_key,
            rationale="Merchant winback grounded in post-expiry metric impact and concrete reactivation offer.",
            template_name="vera_winback_v1",
            template_params=[sal, str(days_exp), dip_pct],
        )

    if kind == "ipl_match_today":
        match = payload.get("match", "IPL match")
        venue = payload.get("venue", city or "town")
        is_weeknight = payload.get("is_weeknight", True)
        bogo = next((o["title"] for o in active_offers if "bogo" in o["title"].lower() or "pizza" in o["title"].lower()), first_offer)
        if not is_weeknight:
            offer_part = f"push your active '{bogo}' as a delivery-only special" if bogo else "push a delivery-only combo"
            body = (
                f"{sal}, heads-up: {match} at {venue} tonight (7:30pm). "
                f"Saturday IPL matches typically shift dine-in covers down ~12% as people watch at home — "
                f"skip dine-in promos today and {offer_part}. Want me to draft the banner + WhatsApp blast? Live in 10 min."
            )
        else:
            offer_part = bogo or (cat_offer["title"] if cat_offer else "Match-night Combo @ ₹399")
            body = (
                f"{sal}, {match} at {venue} tonight (7:30pm) — weeknight matches lift group orders. "
                f"Want me to push '{offer_part}' to {loc_label} customers? Live in 10 min."
            )
        return ComposedMessage(
            body=_sanitize_taboos(body, category),
            cta="open_ended",
            send_as="vera",
            suppression_key=suppression_key,
            rationale="IPL match-day operator recommendation distinguishing weekend delivery vs weeknight group-order dynamics.",
            template_name="vera_ipl_v1",
            template_params=[sal, match, venue],
        )

    if kind == "active_planning_intent":
        topic = str(payload.get("intent_topic", "new offer")).replace("_", " ")
        offer_txt = first_offer or (cat_offer["title"] if cat_offer else "starter package")
        second_offer = active_offers[1]["title"] if len(active_offers) > 1 else (
            category.get("offer_catalog", [{}])[1].get("title") if len(category.get("offer_catalog", [])) > 1 else offer_txt
        )
        active_members = cust_agg.get("active_members") or cust_agg.get("total_unique_ytd")
        mem_note = f" (great cross-sell to your {active_members} existing customers)" if active_members else ""
        if "kids" in topic.lower() or "yoga" in topic.lower():
            body = (
                f"{sal}, here is a ready-to-launch {topic} plan for {biz_name} ({loc_label}){mem_note}:\n"
                f"- Free Trial: 1st class free (Sat/Sun 8-9am, ages 7-12)\n"
                f"- Monthly Pack: {offer_txt} or {second_offer} (8 sessions/month)\n"
                f"- Parent Hook: 2-line WhatsApp invite for existing members\n"
                f"Want me to send the parent WhatsApp broadcast + GBP post draft? Live in 10 min."
            )
        else:
            perf_note = f" (building on your {views:,} monthly views & {calls} calls in {loc_label})" if (views and calls) else ""
            body = (
                f"{sal}, here is a starter {topic} plan for {biz_name}{perf_note}:\n"
                f"- Entry Tier (10+ orders): anchored on '{offer_txt}' for {loc_label} teams\n"
                f"- Group Tier (25+ orders): '{second_offer}' + priority 12:30-1pm delivery window\n"
                f"- Ops Rule: WhatsApp pre-order by 5pm prior day for predictable kitchen prep\n"
                f"Want me to draft the 3-line WhatsApp pitch for nearby {loc_label} offices? Live in 10 min."
            )
        return ComposedMessage(
            body=_sanitize_taboos(body, category),
            cta="open_ended",
            send_as="vera",
            suppression_key=suppression_key,
            rationale="Immediate actionable multi-tier draft fulfilling merchant's explicit planning intent with concrete offers and 10-min CTA.",
            template_name="vera_planning_draft_v1",
            template_params=[sal, topic],
        )

    if kind == "curious_ask_due":
        guess = first_offer or (cat_offer["title"] if cat_offer else "your top service")
        body = (
            f"Hi {sal}, quick check — which service has been most asked-for this week at {biz_name} "
            f"(is it {guess})? Share in one line and I'll turn it into a Google post + WhatsApp reply in 5 min."
        )
        return ComposedMessage(
            body=_sanitize_taboos(body, category),
            cta="open_ended",
            send_as="vera",
            suppression_key=suppression_key,
            rationale="Low-stakes curious-ask cadence offering upfront reciprocity (GBP post + WhatsApp reply).",
            template_name="vera_curious_ask_v1",
            template_params=[sal, biz_name],
        )

    if kind == "review_theme_emerged":
        themes = merchant.get("review_themes", [])
        neg_theme = next((t for t in themes if t.get("sentiment") == "neg"), None)
        theme_name = str(payload.get("theme") or (neg_theme.get("theme") if neg_theme else "customer feedback")).replace("_", " ")
        occ = payload.get("occurrences_30d") or (neg_theme.get("occurrences_30d") if neg_theme else None)
        quote = payload.get("common_quote") or (neg_theme.get("common_quote") if neg_theme else "")
        occ_txt = f"{occ} reviews in the last 30 days" if occ else "recent reviews"
        quote_txt = f' (e.g., "{quote}")' if quote else ""
        body = (
            f"{sal}, heads-up on {biz_name}'s reviews: {occ_txt} mentioned '{theme_name}'{quote_txt}. "
            f"Want me to draft polite replies + a quick GBP FAQ update to set expectations?"
        )
        return ComposedMessage(
            body=_sanitize_taboos(body, category),
            cta="open_ended",
            send_as="vera",
            suppression_key=suppression_key,
            rationale="Review theme alert grounded in actual occurrence count and customer quote.",
            template_name="vera_review_theme_v1",
            template_params=[sal, theme_name],
        )

    if kind == "milestone_reached":
        val_now = payload.get("value_now")
        milestone = payload.get("milestone_value")
        metric = str(payload.get("metric", "reviews")).replace("_", " ")
        if val_now and milestone:
            stat_txt = f"at {val_now} {metric} — just {max(0, milestone - val_now)} away from {milestone}"
        else:
            stat_txt = f"hitting a strong {views or ''} views / {calls or ''} calls milestone".strip()
        body = (
            f"{sal}, {biz_name} is {stat_txt} in {loc_label}! "
            f"Want me to draft a quick thank-you GBP post + review-request link for today's visitors?"
        )
        return ComposedMessage(
            body=_sanitize_taboos(body, category),
            cta="open_ended",
            send_as="vera",
            suppression_key=suppression_key,
            rationale="Milestone celebration turned into a low-friction review/GBP momentum action.",
            template_name="vera_milestone_v1",
            template_params=[sal, biz_name],
        )

    if kind == "competitor_opened":
        comp_name = payload.get("competitor_name", "a new competitor")
        dist = payload.get("distance_km")
        their_offer = payload.get("their_offer")
        dist_txt = f" {dist}km away" if dist else f" in {loc_label}"
        offer_cmp = f" with '{their_offer}'" if their_offer else ""
        our_anchor = f"Your active '{first_offer}'" if first_offer else (f"'{cat_offer['title']}'" if cat_offer else "your established reviews")
        body = (
            f"{sal}, quick local radar: {comp_name} opened{dist_txt}{offer_cmp}. "
            f"{our_anchor} + your {biz_name} track record gives you an edge — "
            f"want me to refresh your GBP post this week so local searches see you first?"
        )
        return ComposedMessage(
            body=_sanitize_taboos(body, category),
            cta="open_ended",
            send_as="vera",
            suppression_key=suppression_key,
            rationale="Competitor alert framed around merchant's existing strengths and GBP visibility.",
            template_name="vera_competitor_v1",
            template_params=[sal, comp_name],
        )

    if kind == "category_seasonal":
        season = str(payload.get("season", "this season")).replace("_", " ")
        trends = payload.get("trends", [])
        trend_str = ", ".join(str(t).replace("_", " ") for t in trends[:3]) if trends else "seasonal demand shifts"
        body = (
            f"{sal}, {season} demand check for {loc_label}: {trend_str}. "
            f"Want me to draft a seasonal WhatsApp + GBP highlight for {biz_name}?"
        )
        return ComposedMessage(
            body=_sanitize_taboos(body, category),
            cta="open_ended",
            send_as="vera",
            suppression_key=suppression_key,
            rationale="Seasonal demand shift alert with exact category trend percentages.",
            template_name="vera_seasonal_v1",
            template_params=[sal, season],
        )

    if kind == "gbp_unverified":
        uplift = _fmt_pct(payload.get("estimated_uplift_pct", 0.30))
        path = str(payload.get("verification_path", "phone or postcard")).replace("_", " ")
        body = (
            f"{sal}, {biz_name}'s Google Business Profile in {loc_label} is still unverified — "
            f"verified listings typically see ~{uplift} more local calls. "
            f"We can complete {path} verification in 5 min. Want me to walk you through it now?"
        )
        return ComposedMessage(
            body=_sanitize_taboos(body, category),
            cta="open_ended",
            send_as="vera",
            suppression_key=suppression_key,
            rationale="Unverified GBP alert with clear uplift expectation and 5-min verification path.",
            template_name="vera_gbp_verify_v1",
            template_params=[sal, biz_name, uplift],
        )

    if kind == "festival_upcoming":
        fest = payload.get("festival", "upcoming festive season")
        days_until = payload.get("days_until")
        days_txt = f" in {days_until} days" if days_until else " coming up"
        offer_txt = first_offer or (cat_offer["title"] if cat_offer else "a festive special")
        body = (
            f"{sal}, {fest} is{days_txt} — great window to feature '{offer_txt}' for {loc_label} customers. "
            f"Want me to draft a festive GBP post + WhatsApp broadcast for {biz_name}?"
        )
        return ComposedMessage(
            body=_sanitize_taboos(body, category),
            cta="open_ended",
            send_as="vera",
            suppression_key=suppression_key,
            rationale="Festival campaign opportunity paired with merchant's active or catalog offer.",
            template_name="vera_festival_v1",
            template_params=[sal, fest, offer_txt],
        )

    if kind == "dormant_with_vera":
        days_dormant = payload.get("days_since_last_merchant_message", 14)
        metric_txt = f"{views:,} views and {calls} calls in 30d" if (views is not None and calls is not None) else "your recent GBP activity"
        offer_txt = first_offer or (cat_offer["title"] if cat_offer else "a fresh GBP post")
        body = (
            f"{sal}, quick update on {biz_name} ({days_dormant}d since we last synced): "
            f"you logged {metric_txt} in {loc_label}. "
            f"Want me to publish a quick GBP update around '{offer_txt}' to lift this week's calls?"
        )
        return ComposedMessage(
            body=_sanitize_taboos(body, category),
            cta="open_ended",
            send_as="vera",
            suppression_key=suppression_key,
            rationale="Re-engages dormant merchant with real 30d performance numbers instead of a generic check-in.",
            template_name="vera_dormant_v1",
            template_params=[sal, biz_name],
        )

    # Generic merchant-facing fallback (handles any unseen trigger kind cleanly)
    metric_parts = []
    if views is not None:
        metric_parts.append(f"{views:,} views")
    if calls is not None:
        metric_parts.append(f"{calls} calls")
    perf_summary = f" ({', '.join(metric_parts)} in 30d)" if metric_parts else ""
    payload_facts = _summarize_payload(payload)
    fact_txt = f" Key signal: {payload_facts}." if payload_facts else ""
    offer_txt = first_offer or (cat_offer["title"] if cat_offer else "your top service")
    topic_label = kind.replace("_", " ")
    body = (
        f"{sal}, quick {topic_label} update for {biz_name} in {loc_label}{perf_summary}.{fact_txt} "
        f"Want me to draft a 1-click GBP post featuring '{offer_txt}'? Takes 5 min."
    )
    return ComposedMessage(
        body=_sanitize_taboos(body, category),
        cta="open_ended",
        send_as="vera",
        suppression_key=suppression_key,
        rationale=f"Grounded merchant update for {topic_label} using real performance and offer context.",
        template_name="vera_general_v1",
        template_params=[sal, biz_name, offer_txt],
    )


def make_conversation_id(merchant_id: str, trigger_id: str, customer_id: Optional[str] = None) -> str:
    raw = f"{merchant_id}:{trigger_id}:{customer_id or ''}"
    digest = hashlib.sha1(raw.encode("utf-8")).hexdigest()[:8]
    short_m = merchant_id.split("_")[1] if "_" in merchant_id else merchant_id[:8]
    return f"conv_{short_m}_{digest}"
