# Bug triage — post-launch checkout works, but three issues

The paid submission wizard ships and Stripe checkout completes successfully.
Three issues to investigate AND only then fix. Each section has a STOP gate.
Do not batch fixes. Do not skip the diagnostic phase — for issues 2 and 3,
the fix depends entirely on the findings.

================================================================
SECTION 0 — Read-only diagnostics (no code, no fixes)
================================================================
Investigate all three issues in parallel. Report findings in one block before
touching any code.

0a. The most recent successful paid submission — find it:
    SELECT id, slug, status, payment_status, start_at, source_type,
           created_at, updated_at
    FROM events
    WHERE source_type = 'submission' OR source_type IS NULL
    ORDER BY created_at DESC
    LIMIT 5;
    -- adjust source_type filter to match how wizard-submitted events are tagged
    -- (check the submission route in api/routes/ to confirm the value used).

0b. For that most recent event, report:
    - Its `status` field exact value (PENDING / PUBLISHED / other).
    - Whether it has a `slug` populated, and what the slug looks like.
    - Whether a corresponding row exists in featured_slots (if featured was
      purchased — confirm against the Stripe Checkout Session metadata).
    - Whether the Stripe webhook actually fired and processed it — check any
      webhook event log table or application logs around its updated_at time.

0c. Issue 1 (View Event link redirects to firstindallas.com):
    - Locate the "View Event" link on the hub dashboard post-submission.
    - Report the EXACT URL it constructs (template + values it interpolates).
    - Compare against fid-main's event detail route pattern. The route exists
      somewhere like fid-main app/events/[slug]/page.tsx — but we are in the
      events-scraper repo, so check EVENTS-CONTRACT.md for the documented URL
      shape fid-main expects. Identify the mismatch (wrong path? slug vs id?
      missing field at the time the link is rendered?).

0d. Issue 3 (WordPress integration — should it still exist?):
    - Inspect api/utils/wordpress.py: what does it do? When is it called?
      What endpoint does it POST to?
    - Search for every import / call site of that module across the repo.
    - Report whether it currently fires on wizard-submitted events (it's
      tied to PUBLISHED event creation per project notes).
    - Report what URL/host it pushes to (likely cms.firstindallas.com) and
      whether that's still consumed by anything downstream.

0e. Issue 2 (event missing from fid-main directory):
    - From 0b, confirm status. If PENDING, the webhook didn't flip it — that's
      the bug.
    - If PUBLISHED, check whether fid-main's event list is fed by this repo's
      API (per EVENTS-CONTRACT.md) and whether there's any cache/revalidation
      mechanism this repo is supposed to trigger when an event publishes. The
      directory portal has a REVALIDATE_SECRET pattern that POSTs to
      fid-main's /api/revalidate after writes — search this repo to see if
      anything similar exists or is wired in.

STOP. Report all findings. Do NOT propose or write fixes yet — wait for the
human to read the diagnostics and confirm the direction.

================================================================
SECTION 1 — Fix Issue 1 (View Event link)
================================================================
Only after the human confirms Section 0 diagnostic.

Fix the link constructor on the hub dashboard so it builds a URL fid-main can
actually resolve. The shape must match what EVENTS-CONTRACT.md documents for
event detail pages. If the event lacks the needed field at render time (e.g.
slug only generated on publish), either:
  (a) wait/poll until the field exists before showing "View Event", or
  (b) read the field from a fresh API fetch on the success page rather than
      from stale wizard-state.

Commit alone.

STOP.

================================================================
SECTION 2 — Fix Issue 2 (event not appearing on fid-main)
================================================================
The fix depends on Section 0e findings. Two branches — do NOT do both:

BRANCH A — if the event is stuck in PENDING (webhook didn't process):
  - This is a webhook bug. Inspect the Stripe webhook handler for the failure.
    Check application logs for the Checkout Session ID. Verify the metadata
    `product:"fid_events"` filter isn't accidentally rejecting our own events.
    Verify the `event_id` metadata is being parsed correctly. Verify the DB
    write isn't silently failing in the transaction.
  - Fix the webhook so paid events flip to PUBLISHED.
  - Manually flip the existing test event so the human can verify it appears.

BRANCH B — if the event IS PUBLISHED but doesn't appear on fid-main:
  - This is a cache / revalidation gap. fid-main is Next.js and likely caches
    the event list. Add a cache-busting call to fid-main's /api/revalidate
    endpoint when this repo publishes an event (mirror the directory portal's
    pattern — POST with a shared REVALIDATE_SECRET).
  - Add the REVALIDATE_SECRET env var to this repo (Railway side) and document
    that the same secret must exist on the fid-main side.
  - Trigger revalidation for the existing test event so the human can verify.

DO NOT touch fid-main code from this repo. If the fix requires a change on
fid-main, surface it as a separate to-do — that's a different repo / different
prompt.

Commit alone.

STOP.

================================================================
SECTION 3 — WordPress integration (depends on Section 0d findings)
================================================================
Context from the project: First in Dallas completed a frontend cutover from
WordPress to a Next.js site (fid-main). WordPress now lives only at
cms.firstindallas.com as the headless CMS for the blog. But api/utils/wordpress.py
in THIS repo is a separate legacy integration that pushes scraped events to
the old WordPress events plugin. With fid-main reading events directly from
this API per EVENTS-CONTRACT.md, the WordPress push is likely dead weight for
wizard-submitted events — but DO NOT remove it without confirming.

Based on Section 0d findings, present options to the human:
  A. WordPress push serves no current purpose for events → disable / remove
     the calls from the event publish path. Leave api/utils/wordpress.py in
     place but unwired (less destructive than deleting).
  B. Something downstream still reads it → keep, but add a guard so it only
     fires for non-wizard sources (scraped events, not paid submissions), to
     prevent surprise duplicates.
  C. Unclear → propose a 30-minute investigation plan (e.g. check WP DB for
     recent event posts, ask if any frontend still queries WP for events).

Present recommendation with reasoning. Do NOT change code yet.

STOP. Human decides A/B/C.

================================================================
Guardrails
================================================================
- Diagnose before fixing. The first turn is read-only.
- Do not touch the timezone fix or re-scrape (separate operation, separate prompt).
- Do not modify the Stripe checkout/webhook beyond what Issue 2 Branch A might require.
- One commit per fix; clear messages.
- Do not touch fid-main from this repo — surface cross-repo work as separate to-dos.
- If anything contradicts EVENTS-CONTRACT.md, surface it rather than silently
  changing the contract.