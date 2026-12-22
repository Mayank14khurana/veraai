

from __future__ import annotations

import json
import os
import threading
import time
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Dict, List, Optional, Set, Tuple

from composer import compose, make_conversation_id
from reply_handler import handle_reply

import utils.transport
import utils.session
MAX_ACTIONS_PER_TICK = 20
VALID_SCOPES = {"category", "merchant", "customer", "trigger"}


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def _parse_iso(ts: Optional[str]) -> Optional[datetime]:
    if not ts:
        return None
    try:
        norm = ts.replace("Z", "+00:00")
        dt = datetime.fromisoformat(norm)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt
    except Exception:
        return None


class BotState:
    """Thread-safe stateful store for contexts, suppression, and conversations."""

    def __init__(self) -> None:
        self.lock = threading.RLock()
        self.started_at = time.time()
        self.contexts: Dict[str, Dict[str, Dict[str, Any]]] = {
            "category": {},
            "merchant": {},
            "customer": {},
            "trigger": {},
        }
        self.versions: Dict[Tuple[str, str], int] = {}
        self.sent_suppression_keys: Set[str] = set()
        self.opted_out_merchants: Set[str] = set()
        self.conversations: Dict[str, Dict[str, Any]] = {}

    def push_context(
        self, scope: str, context_id: str, version: int, payload: Dict[str, Any], delivered_at: Optional[str] = None
    ) -> Tuple[int, Dict[str, Any]]:
        if scope not in VALID_SCOPES:
            return 400, {"accepted": False, "reason": "invalid_scope", "details": f"Unknown scope: {scope}"}
        if not context_id or not isinstance(version, int) or not isinstance(payload, dict):
            return 400, {"accepted": False, "reason": "invalid_payload", "details": "Missing context_id, version, or payload"}

        with self.lock:
            key = (scope, context_id)
            cur_ver = self.versions.get(key)
            if cur_ver is not None:
                if version < cur_ver:
                    return 409, {
                        "accepted": False,
                        "reason": "stale_version",
                        "current_version": cur_ver,
                    }
                if version == cur_ver:
                    return 200, {
                        "accepted": True,
                        "ack_id": f"ack_{context_id}_v{version}",
                        "stored_at": _utc_now_iso(),
                    }

            stored = dict(payload)
            if delivered_at:
                stored["_delivered_at"] = delivered_at
            self.contexts[scope][context_id] = stored
            self.versions[key] = version
            return 200, {
                "accepted": True,
                "ack_id": f"ack_{context_id}_v{version}",
                "stored_at": _utc_now_iso(),
            }

    def healthz(self) -> Dict[str, Any]:
        with self.lock:
            return {
                "status": "ok",
                "uptime_seconds": int(time.time() - self.started_at),
                "contexts_loaded": {
                    scope: len(items) for scope, items in self.contexts.items()
                },
            }

    def metadata(self) -> Dict[str, Any]:
        members_raw = os.environ.get("TEAM_MEMBERS", "Candidate")
        members = [m.strip() for m in members_raw.split(",") if m.strip()]
        return {
            "team_name": os.environ.get("TEAM_NAME", "Vera Core"),
            "team_members": members,
            "model": "deterministic-4context-composer-v1",
            "approach": (
                "Deterministic 4-context message composer with category voice profiles, "
                "peer benchmarking, strict fact grounding, suppression dedup, and stateful reply state machine"
            ),
            "contact_email": os.environ.get("CONTACT_EMAIL", "candidate@example.com"),
            "version": "1.0.0",
            "submitted_at": "2026-04-26T08:00:00Z",
        }

    def tick(self, now_iso: Optional[str], available_triggers: List[str]) -> Dict[str, Any]:
        now_dt = _parse_iso(now_iso)
        actions: List[Dict[str, Any]] = []

        with self.lock:
            candidates: List[Dict[str, Any]] = []
            for tid in available_triggers:
                trig = self.contexts["trigger"].get(tid)
                if trig:
                    candidates.append(trig)

            # Deterministic priority ordering: highest urgency first, then trigger id
            candidates.sort(key=lambda t: (-int(t.get("urgency", 1)), str(t.get("id", ""))))

            merchants_touched_this_tick: Set[str] = set()

            for trig in candidates:
                if len(actions) >= MAX_ACTIONS_PER_TICK:
                    break

                tid = trig.get("id", "")
                mid = trig.get("merchant_id", "")
                cid = trig.get("customer_id")
                urgency = int(trig.get("urgency", 1))
                sup_key = trig.get("suppression_key") or f"{trig.get('kind', 'gen')}:{mid}:{tid}"

                # Dedup by suppression_key
                if sup_key in self.sent_suppression_keys:
                    continue

                # Expiration check: only enforce if trigger was not already past expires_at when delivered
                exp_dt = _parse_iso(trig.get("expires_at"))
                deliv_dt = _parse_iso(trig.get("_delivered_at"))
                if now_dt and exp_dt and exp_dt < now_dt:
                    if not deliv_dt or deliv_dt <= exp_dt:
                        continue

                # Merchant opt-out check (allow urgency 5 compliance/safety alerts only)
                if mid in self.opted_out_merchants and urgency < 5:
                    continue

                merchant = self.contexts["merchant"].get(mid)
                if not merchant:
                    continue

                cat_slug = merchant.get("category_slug", "")
                category = self.contexts["category"].get(cat_slug, {"slug": cat_slug})

                customer = None
                if cid:
                    customer = self.contexts["customer"].get(cid)
                    if customer is None:
                        # Fallback if caller (e.g. local simulator) did not push customer context
                        parts = cid.split("_")
                        raw_name = parts[2] if len(parts) >= 3 else "Customer"
                        if raw_name.lower() in ("grandfather", "grandmother", "senior", "parent"):
                            fallback_name = ""
                            is_senior = True
                        else:
                            fallback_name = raw_name.title()
                            is_senior = False
                        customer = {
                            "customer_id": cid,
                            "identity": {"name": fallback_name, "senior_citizen": is_senior},
                        }
                    # Respect customer opt-out
                    if customer.get("preferences", {}).get("reminder_opt_in") is False:
                        continue

                # Avoid spamming same merchant in one tick unless critical urgency >= 4
                if mid in merchants_touched_this_tick and urgency < 4 and not cid:
                    continue

                composed = compose(category, merchant, trig, customer)

                # Ensure suppression_key wasn't already sent
                if composed.suppression_key in self.sent_suppression_keys:
                    continue

                conv_id = make_conversation_id(mid, tid, cid)
                while conv_id in self.conversations:
                    conv_id = f"{conv_id}_1"

                action_obj = {
                    "conversation_id": conv_id,
                    "merchant_id": mid,
                    "customer_id": cid,
                    "send_as": composed.send_as,
                    "trigger_id": tid,
                    "template_name": composed.template_name,
                    "template_params": composed.template_params,
                    "body": composed.body,
                    "cta": composed.cta,
                    "suppression_key": composed.suppression_key,
                    "rationale": composed.rationale,
                }
                actions.append(action_obj)
                self.sent_suppression_keys.add(composed.suppression_key)
                merchants_touched_this_tick.add(mid)
                self.conversations[conv_id] = {
                    "conversation_id": conv_id,
                    "merchant_id": mid,
                    "customer_id": cid,
                    "trigger_id": tid,
                    "turns": [{"from": composed.send_as, "body": composed.body}],
                }

        return {"actions": actions}

    def reply(self, payload: Dict[str, Any]) -> Dict[str, Any]:
        conv_id = payload.get("conversation_id", "")
        mid = payload.get("merchant_id", "")
        cid = payload.get("customer_id")
        from_role = payload.get("from_role", "merchant")
        message = payload.get("message", "")
        turn_number = int(payload.get("turn_number", 2))

        with self.lock:
            conv = self.conversations.get(conv_id)
            if not cid and conv:
                cid = conv.get("customer_id")
            tid = conv.get("trigger_id") if conv else None

            merchant = self.contexts["merchant"].get(mid, {"merchant_id": mid, "identity": {"name": "your business"}})
            cat_slug = merchant.get("category_slug", "")
            category = self.contexts["category"].get(cat_slug, {"slug": cat_slug})
            trigger = self.contexts["trigger"].get(tid) if tid else None
            customer = self.contexts["customer"].get(cid) if cid else None

            resp, side_effect = handle_reply(
                message=message,
                from_role=from_role,
                turn_number=turn_number,
                merchant=merchant,
                category=category,
                trigger=trigger,
                customer=customer,
                conv_state=conv,
            )

            if side_effect == "opt_out" and mid:
                self.opted_out_merchants.add(mid)

            if conv is not None:
                conv["turns"].append({"from": from_role, "body": message})
                if resp.get("action") == "send":
                    conv["turns"].append({"from": "vera", "body": resp.get("body", "")})

            return resp


class VeraRequestHandler(BaseHTTPRequestHandler):
    state: BotState = BotState()

    def log_message(self, format: str, *args: Any) -> None:
        # Keep stdout clean for test runners
        pass

    def _send_json(self, status_code: int, data: Dict[str, Any]) -> None:
        body = json.dumps(data, ensure_ascii=False).encode("utf-8")
        self.send_response(status_code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _read_json(self) -> Optional[Dict[str, Any]]:
        try:
            length = int(self.headers.get("Content-Length", "0"))
            raw = self.rfile.read(length) if length > 0 else b"{}"
            return json.loads(raw.decode("utf-8"))
        except Exception:
            return None

    def do_GET(self) -> None:
        path = self.path.split("?")[0]
        if path == "/v1/healthz":
            self._send_json(200, self.state.healthz())
        elif path == "/v1/metadata":
            self._send_json(200, self.state.metadata())
        else:
            self._send_json(404, {"error": "not_found"})

    def do_POST(self) -> None:
        path = self.path.split("?")[0]
        body = self._read_json()
        if body is None or not isinstance(body, dict):
            self._send_json(400, {"accepted": False, "reason": "invalid_json", "details": "Request body must be JSON object"})
            return

        if path == "/v1/context":
            code, resp = self.state.push_context(
                scope=body.get("scope", ""),
                context_id=body.get("context_id", ""),
                version=body.get("version"),
                payload=body.get("payload"),
                delivered_at=body.get("delivered_at"),
            )
            self._send_json(code, resp)
        elif path == "/v1/tick":
            resp = self.state.tick(
                now_iso=body.get("now"),
                available_triggers=body.get("available_triggers", []),
            )
            self._send_json(200, resp)
        elif path == "/v1/reply":
            resp = self.state.reply(body)
            self._send_json(200, resp)
        else:
            self._send_json(404, {"error": "not_found"})


def create_server(host: str = "0.0.0.0", port: int = 8080, state: Optional[BotState] = None) -> ThreadingHTTPServer:
    class BoundHandler(VeraRequestHandler):
        pass

    BoundHandler.state = state or BotState()
    return ThreadingHTTPServer((host, port), BoundHandler)


def main() -> None:
    host = os.environ.get("HOST", "0.0.0.0")
    port = int(os.environ.get("PORT", "8080"))
    server = create_server(host=host, port=port)
    print(f"Vera Message Engine listening on http://{host}:{port}", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
