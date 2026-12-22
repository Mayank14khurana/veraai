# Vera Message Engine — magicpin AI Challenge

A deterministic, context-grounded WhatsApp message engine implementing `compose(category, merchant, trigger, customer?)` and all 5 required HTTP endpoints (`/v1/healthz`, `/v1/metadata`, `/v1/context`, `/v1/tick`, `/v1/reply`).

## Approach & Architecture

1. **Deterministic 4-Context Composer (`composer.py`)**:
   - **Zero hallucination**: Every number, price, offer, date, batch ID, and citation is pulled strictly from `CategoryContext`, `MerchantContext`, `TriggerContext`, and `CustomerContext`.
   - **Category Voice & Taboo Enforcement**: Adapts salutation, register, and domain vocabulary per vertical (`dentists`, `salons`, `restaurants`, `gyms`, `pharmacies`) and strips category taboos.
   - **Trigger-Aware Decision Quality**: Distinguishes merchant-facing (`send_as="vera"`) vs. customer-facing (`send_as="merchant_on_behalf"`), handles contrarian operator logic (e.g., Saturday IPL delivery pivot vs. weeknight dine-in, seasonal gym dip reframe), and resolves digest/compliance citations.
   - **Single Low-Friction CTA**: Ends every outreach with one clear, low-effort next step.

2. **Stateful Reply State Machine (`reply_handler.py`)**:
   - **Auto-Reply Detection**: Immediately detects WhatsApp Business canned auto-replies and returns `action: "end"` on the first hit so no session turns are wasted.
   - **Intent Handoff**: Immediately switches to action mode (`Done`, `Sending`, `Here is...`) with zero qualifying questions when a merchant commits.
   - **Hostile / Opt-Out & Deferral Handling**: Ends gracefully on opt-out/hostility (suppressing future non-critical outreach) and backs off (`action: "wait"`) when busy.

3. **Zero-Dependency HTTP Server (`server.py`)**:
   - Built on Python 3.11 `ThreadingHTTPServer` with thread-safe in-memory state (`BotState`), atomic context versioning (`200` idempotent on same version, `409 stale_version` on older version), `suppression_key` deduplication, expiration checks, and customer opt-in enforcement.

## Tradeoffs

- **Deterministic Rule + Template Engine vs. Runtime LLM**: Guarantees sub-10ms latency, 100% determinism for identical inputs, zero API cost/rate-limit risk, and zero fabricated facts. The tradeoff is less free-form paraphrasing on unseen conversational turns, which is mitigated by grounding every fallback in live merchant metrics and offers.

## Running Locally & Testing

```bash
# 1. Generate the expanded dataset (if not already present)
python dataset/generate_dataset.py --seed-dir dataset --out expanded

# 2. Run the full verification suite
python test_bot.py

# 3. Start the HTTP server (default http://0.0.0.0:8080)
python server.py

# 4. Run the official judge simulator (after setting LLM_PROVIDER and LLM_API_KEY in judge_simulator.py)
python judge_simulator.py
```

## Deployment

Deploy `server.py`, `composer.py`, and `reply_handler.py` on any Python 3.11+ host (Railway, Render, Fly.io, Cloud Run, EC2) with `PORT` configured by the platform, then submit the public base URL.
