# Section 2 closeout — verify instant publish works end to end

Section 2's wiring is in place (api/utils/fid_main_client.py + call sites in
all publish paths). REVALIDATE_SECRET has now been set on both this repo
(Railway) and fid-main (Vercel) with identical values, and both apps were
redeployed. This prompt verifies it actually works, and handles whatever it
finds.

Three phases. STOP gates between them.

================================================================
PHASE A — DB diagnostic (Railway CLI)
================================================================
Connect to the Railway Postgres:
    railway run psql   (or: railway connect postgres)

Run:
    SELECT id, title, status, source_type, created_at, updated_at
    FROM events
    WHERE source_type = 'organizer_submission'
    ORDER BY created_at DESC
    LIMIT 5;

Report ALL rows returned. Specifically call out the most recent paid-
submission test event and its exact `status` value.

Also confirm: does the events table have a row for a Stripe-paid submission
made during testing, OR are all rows here organic? If the wizard tests
weren't tagged with source_type='organizer_submission', widen the query
(check whatever source_type value the wizard route actually sets — read
api/routes/submissions.py or whatever route the wizard posts to).

STOP. Show me the rows before doing anything else.

================================================================
PHASE B — Branch on the Phase A finding
================================================================

────────────────────────────────────────────────────────────────
BRANCH 1 — most recent test event is PENDING
────────────────────────────────────────────────────────────────
The Stripe webhook never flipped the event. The revalidation work doesn't
fix this — the event isn't even published. Inspect api/routes/webhook.py:

  - Pull the Checkout Session ID for the test payment from Stripe's dashboard
    (test mode logs). Note the exact metadata object Stripe sent.
  - Cross-check against the webhook handler:
      * Does metadata.product == "fid_events" pass? (Case sensitive.)
      * Is metadata.event_id parsed as the correct type (str vs int)?
      * Is the DB write swallowed in a try/except?
      * Does the handler return 200 even on internal errors (so Stripe stops
        retrying), while logging the failure loudly?
  - Check Railway application logs around the test event's updated_at
    timestamp. Report what the webhook actually logged when the payment hit.

Fix the root cause. Manually flip the existing test event to PUBLISHED so
Phase C can verify the revalidation path.

Commit alone. Then continue to Branch 2 (verification) because the cache
delay still needs proving.

────────────────────────────────────────────────────────────────
BRANCH 2 — most recent test event is PUBLISHED
────────────────────────────────────────────────────────────────
The publish flow works; this phase verifies the revalidation call reaches
fid-main with the new shared secret. No code changes expected unless
verification fails.

  - Read api/utils/fid_main_client.py and confirm: it reads REVALIDATE_SECRET
    from env, sends it correctly (header name + format that fid-main expects
    — if uncertain, attempt a manual curl with the same shape as the helper
    sends).
  - Run a manual probe from the Railway environment:
      curl -i -X POST https://firstindallas.com/api/revalidate \
        -H "<auth header the helper uses, with $REVALIDATE_SECRET>" \
        -H "Content-Type: application/json" \
        -d '{"paths": ["/events"]}'
    Report the exact response status + body. 200 = secret matches, plumbing
    works. 401 = secrets mismatch (the human needs to recheck both sides).
    404/other = the endpoint shape is different than assumed.

  - If 401: STOP and tell the human. Do NOT modify the helper to "work
    around" auth — the secret is the right primitive, the values just need
    to match. The human re-checks Railway + Vercel env vars and redeploys.

  - If 200: continue to Phase C.

================================================================
PHASE C — End-to-end verification (only after Phase B succeeds)
================================================================
Trigger a fresh revalidation for the existing PUBLISHED test event via
api/utils/fid_main_client.py (or directly via the helper function from a
Railway shell). Then immediately:

  1. Curl fid-main's event list API or page to confirm the test event is
     present in the rendered output. Note timestamp.
  2. Report the total elapsed time from publish → visible on fid-main. Target:
     under 10 seconds. If it's still ~10 minutes, the call isn't actually
     invalidating fid-main's cache and we need to look at the response shape.

If verification succeeds, Section 2 is closed. Note in the final message:
  - Phase A finding (status)
  - Phase B branch taken
  - Phase C elapsed time
  - One known caveat to flag to the human: the timezone re-scrape (now
    unblocked by Section 3) will trigger one revalidation POST PER ROW
    across 34 rows in rapid succession. Recommend that future re-scrape
    prompt either batches the notify or temporarily disables it during the
    bulk run.

================================================================
Guardrails
================================================================
- Do not modify the Stripe checkout flow or pricing config.
- Do not modify fid-main from this repo. If Phase B reveals fid-main's
  endpoint has a different shape than the helper assumes, surface it as a
  cross-repo to-do — don't try to fix it from here.
- One commit per code change. If Phase B Branch 2 succeeds without code
  changes, no commit needed.
- Do not run the 34-row timezone re-scrape — separate operation.