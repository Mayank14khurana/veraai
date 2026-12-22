"""End-to-end verification suite for the Vera Message Engine."""

from __future__ import annotations

import json
import threading
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any, Dict, Tuple

from composer import compose
from server import BotState, create_server

ROOT = Path(__file__).parent
EXPANDED = ROOT / "expanded"


def _req(base_url: str, method: str, path: str, body: Dict[str, Any] | None = None) -> Tuple[int, Dict[str, Any]]:
    data = json.dumps(body).encode("utf-8") if body is not None else None
    req = urllib.request.Request(
        f"{base_url}{path}",
        data=data,
        method=method,
        headers={"Content-Type": "application/json"},
    )
    try:
        with urllib.request.urlopen(req, timeout=5) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read().decode("utf-8"))


def run_tests() -> None:
    state = BotState()
    srv = create_server(host="127.0.0.1", port=0, state=state)
    port = srv.server_address[1]
    base_url = f"http://127.0.0.1:{port}"
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()

    try:
        # 1. Healthz & Metadata
        code, hz = _req(base_url, "GET", "/v1/healthz")
        assert code == 200 and hz["status"] == "ok"
        assert hz["contexts_loaded"] == {"category": 0, "merchant": 0, "customer": 0, "trigger": 0}

        code, meta = _req(base_url, "GET", "/v1/metadata")
        assert code == 200 and "team_name" in meta and "model" in meta

        # 2. Load expanded dataset and push via /v1/context
        categories: Dict[str, Any] = {}
        for f in sorted((EXPANDED / "categories").glob("*.json")):
            d = json.loads(f.read_text(encoding="utf-8"))
            categories[d["slug"]] = d
            code, res = _req(base_url, "POST", "/v1/context", {
                "scope": "category", "context_id": d["slug"], "version": 1, "payload": d
            })
            assert code == 200 and res["accepted"] is True

        # Version idempotency + stale_version + invalid_scope
        first_cat = next(iter(categories.values()))
        code, res = _req(base_url, "POST", "/v1/context", {
            "scope": "category", "context_id": first_cat["slug"], "version": 1, "payload": first_cat
        })
        assert code == 200 and res["accepted"] is True  # idempotent same version

        code, res = _req(base_url, "POST", "/v1/context", {
            "scope": "category", "context_id": first_cat["slug"], "version": 2, "payload": first_cat
        })
        assert code == 200 and res["accepted"] is True

        code, res = _req(base_url, "POST", "/v1/context", {
            "scope": "category", "context_id": first_cat["slug"], "version": 1, "payload": first_cat
        })
        assert code == 409 and res["reason"] == "stale_version" and res["current_version"] == 2

        code, res = _req(base_url, "POST", "/v1/context", {
            "scope": "unknown", "context_id": "x", "version": 1, "payload": {}
        })
        assert code == 400 and res["reason"] == "invalid_scope"

        merchants: Dict[str, Any] = {}
        for f in sorted((EXPANDED / "merchants").glob("*.json")):
            d = json.loads(f.read_text(encoding="utf-8"))
            merchants[d["merchant_id"]] = d
            code, res = _req(base_url, "POST", "/v1/context", {
                "scope": "merchant", "context_id": d["merchant_id"], "version": 1, "payload": d
            })
            assert code == 200 and res["accepted"] is True

        customers: Dict[str, Any] = {}
        for f in sorted((EXPANDED / "customers").glob("*.json")):
            d = json.loads(f.read_text(encoding="utf-8"))
            customers[d["customer_id"]] = d
            code, res = _req(base_url, "POST", "/v1/context", {
                "scope": "customer", "context_id": d["customer_id"], "version": 1, "payload": d
            })
            assert code == 200 and res["accepted"] is True

        triggers: Dict[str, Any] = {}
        for f in sorted((EXPANDED / "triggers").glob("*.json")):
            d = json.loads(f.read_text(encoding="utf-8"))
            triggers[d["id"]] = d
            code, res = _req(base_url, "POST", "/v1/context", {
                "scope": "trigger", "context_id": d["id"], "version": 1, "payload": d
            })
            assert code == 200 and res["accepted"] is True

        code, hz = _req(base_url, "GET", "/v1/healthz")
        assert hz["contexts_loaded"] == {"category": 5, "merchant": 50, "customer": 200, "trigger": 100}

        # 3. Verify determinism, grounding, and zero taboos on all 30 canonical test pairs
        pairs = json.loads((EXPANDED / "test_pairs.json").read_text(encoding="utf-8"))["pairs"]
        assert len(pairs) == 30
        for p in pairs:
            trig = triggers[p["trigger_id"]]
            merch = merchants[p["merchant_id"]]
            cat = categories[merch["category_slug"]]
            cust = customers[p["customer_id"]] if p.get("customer_id") else None

            c1 = compose(cat, merch, trig, cust)
            c2 = compose(cat, merch, trig, cust)
            assert c1 == c2, f"Non-deterministic compose on {p['test_id']}"
            assert len(c1.body) > 25, f"Body too short on {p['test_id']}"
            assert "placeholder" not in c1.body.lower()
            assert "none" not in c1.body.lower().split()
            for taboo in cat.get("voice", {}).get("vocab_taboo", []):
                base = taboo.split("(")[0].strip().lower()
                assert base not in c1.body.lower(), f"Taboo '{base}' found in {p['test_id']}: {c1.body}"

        # 4. Tick test + suppression dedup
        pair_tids = [p["trigger_id"] for p in pairs[:10]]
        code, tick_res = _req(base_url, "POST", "/v1/tick", {
            "now": "2026-04-26T10:35:00Z",
            "available_triggers": pair_tids,
        })
        assert code == 200 and len(tick_res["actions"]) > 0
        for act in tick_res["actions"]:
            assert act["conversation_id"]
            assert act["body"]
            assert act["suppression_key"]
            assert act["rationale"]

        # Re-ticking already-sent triggers must suppress duplicates
        sent_tids = [a["trigger_id"] for a in tick_res["actions"]]
        code, tick_res2 = _req(base_url, "POST", "/v1/tick", {
            "now": "2026-04-26T10:40:00Z",
            "available_triggers": sent_tids,
        })
        assert code == 200 and len(tick_res2["actions"]) == 0

        # 5. Reply scenarios matching judge_simulator.py
        mid0 = next(iter(merchants.keys()))

        # auto_reply_hell -> immediate end
        code, r = _req(base_url, "POST", "/v1/reply", {
            "conversation_id": "conv_auto_1",
            "merchant_id": mid0,
            "customer_id": None,
            "from_role": "merchant",
            "message": "Thank you for contacting us! Our team will respond shortly.",
            "received_at": "2026-04-26T10:45:00Z",
            "turn_number": 2,
        })
        assert code == 200 and r["action"] == "end"

        # intent_transition -> action mode without qualifying words
        code, r = _req(base_url, "POST", "/v1/reply", {
            "conversation_id": "conv_intent_1",
            "merchant_id": mid0,
            "customer_id": None,
            "from_role": "merchant",
            "message": "Ok lets do it. Whats next?",
            "received_at": "2026-04-26T10:46:00Z",
            "turn_number": 2,
        })
        assert code == 200 and r["action"] == "send"
        body_lower = r["body"].lower()
        assert any(w in body_lower for w in ["done", "sending", "draft", "here", "confirm", "proceed", "next"])
        assert not any(w in body_lower for w in ["would you", "do you", "can you tell", "what if", "how about"])

        # hostile -> immediate end
        code, r = _req(base_url, "POST", "/v1/reply", {
            "conversation_id": "conv_hostile",
            "merchant_id": mid0,
            "customer_id": None,
            "from_role": "merchant",
            "message": "Stop messaging me. This is useless spam.",
            "received_at": "2026-04-26T10:47:00Z",
            "turn_number": 2,
        })
        assert code == 200 and r["action"] == "end"

        # wait -> backoff
        code, r = _req(base_url, "POST", "/v1/reply", {
            "conversation_id": "conv_wait",
            "merchant_id": mid0,
            "customer_id": None,
            "from_role": "merchant",
            "message": "I am busy with a patient right now, ping me later",
            "received_at": "2026-04-26T10:48:00Z",
            "turn_number": 2,
        })
        assert code == 200 and r["action"] == "wait" and r["wait_seconds"] > 0

        print("ALL VERIFICATION TESTS PASSED (30 test pairs, 100 triggers, all 5 endpoints, all reply scenarios)")
    finally:
        srv.shutdown()
        srv.server_close()


if __name__ == "__main__":
    run_tests()
