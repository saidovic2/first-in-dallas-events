# Build Scope — Paid Event Submission Wizard (Step 1)

**Repo:** events-scraper monorepo (api/ FastAPI on Railway, worker/, web/, hub/)
**Read contract:** `EVENTS-CONTRACT.md` at repo root — fid-main consumes this API.
**This is step 1 of 4.** Newsletter feature, dashboard re-offer, and any
extractor cleanup are explicitly OUT of scope here.

---

## What this step ships

A complete **paid** event-submission wizard in `hub/` (the organizer portal):

1. Organizer fills in all event info (existing steps, unchanged).
2. Event is saved as `status='PENDING'` BEFORE the payment gate, so a completed
   form survives abandonment.
3. Final step is the payment gate, in this user-facing order:
   - First they choose a plan: **$19** one-time single submission, OR
     **$49/mo** unlimited submissions (subscription).
   - Then they see a **Featured** preview card (a side-by-side comparison of a
     standard listing vs a top-of-calendar listing) with an optional checkbox
     to add Featured for **+$29**.
4. There is exactly **ONE** Stripe Checkout session. The featured checkbox is
   NOT a second payment — it adds a line item to the same session. The user
   reaches Stripe **once**, enters their card **once**.
5. Stripe webhook flips the event `PENDING → PUBLISHED` and, if featured was
   purchased, creates a `FeaturedSlot` with `payment_status='PAID'`.

There is NO free submission tier. All external submissions are paid.

---

## CRITICAL — the single-checkout rule (read carefully)

The user-facing order is: choose plan → see featured upsell card → one button.
But "featured comes after the plan choice" refers ONLY to screen order. It does
NOT mean two charges or two trips to Stripe.

- Featured is a **checkbox/toggle** on the final step. Checking it updates the
  displayed total (e.g. "$19 + $29 = $48") in the UI BEFORE any redirect.
- There is ONE CTA button. Clicking it opens Stripe Checkout ONE time with all
  selected line items already on it.
- DO NOT build a flow where the user pays for submission, returns to the app,
  and is then redirected to Stripe a second time for featured. That double
  checkout is explicitly forbidden — it sheds buyers and doubles webhook risk.

Combined-session composition:
- $19 one-time + featured → TWO one-time line items in ONE session.
- $49/mo subscription + featured → ONE recurring line item + ONE one-time
  line item in ONE session (Stripe supports mixed recurring + one-time in a
  single Checkout session; use mode='subscription' with the one-time item added).

---

## Pricing (final)

| Product | Price | Stripe type | Fulfillment |
|---|---|---|---|
| Single submission | $19 | one-time | automatic (webhook → PUBLISHED) |
| Unlimited submissions | $49/mo | subscription | automatic |
| Featured (top of calendar) | $29 | one-time per event | automatic (`/api/featured/active`) |
| Newsletter feature | $99 | one-time | **OUT OF SCOPE — step 3** |

Put all prices in a single config module (e.g. `api/config/pricing.py`) — never
hardcode amounts in handlers. Said will tune the featured price after launch;
it must be a one-line change.

---

## HARD REQUIREMENT — Stripe account separation

This repo shares ONE Stripe account with the First in Dallas business directory
(the portal at business.firstindallas.com). The directory already tags its
objects with `product:"first_in_dallas"`. There is a documented history of
webhook bugs from cross-wiring (wrong subdomain "businesses" vs "business",
Price IDs confused with Product IDs, crashes on customer.subscription.updated).

Therefore, NON-NEGOTIABLE:

- Every Stripe object this repo creates (Checkout Session, Subscription,
  PaymentIntent) MUST carry metadata `product: "fid_events"`.
- This repo's webhook handler MUST inspect that metadata and **ignore any event
  whose `product` is not `"fid_events"`.** Silently return 200 for foreign
  events — do not process, do not error.
- Use a SEPARATE webhook endpoint URL on the Railway domain (confirm the exact
  domain in Section 0; do not assume it).
- Use a SEPARATE webhook signing secret from the directory's.

If these aren't all true, a directory subscription update could flip an event
flag (or vice versa). Treat this as the highest-risk part of the build.

---

## Build sequence (STOP after each section, wait for review)

### SECTION 0 — Read-only recon (no code)
Before writing anything, report:
- The exact current hub submission flow: files in `hub/app/submit/`, what the
  form collects, and how it POSTs to `POST /api/submissions/`.
- How `POST /api/submissions/` currently creates the event (the audit says it
  sets `status='PENDING'` — confirm, and confirm it does NOT require payment
  today so PENDING-save can happen before the gate).
- Whether Stripe is referenced ANYWHERE in this repo today (it should not be).
- The exact Railway production domain for the API (for the webhook URL).
- Confirm `FeaturedSlot` model fields and how `/api/featured/active` reads them
  (starts_at, ends_at, payment_status, slot_position, event_id).

**STOP.** Show findings before any code.

### SECTION 1 — Pricing config + Stripe wiring (no UI yet)
- Add the Stripe SDK to `api/`. Add env vars (names only, do not invent values):
  `STRIPE_SECRET_KEY`, `STRIPE_WEBHOOK_SECRET`, `STRIPE_PUBLISHABLE_KEY`, plus
  the price IDs for: single submission ($19, one-time), unlimited ($49/mo,
  recurring), featured ($29, one-time). NOTE the price-vs-product-ID distinction
  explicitly (use `price_...` IDs, not `prod_...` — this bit the directory
  build before).
- Create the pricing config module.
- Create `POST /api/checkout/session` that builds ONE Stripe Checkout Session.
  Input: plan (`single` | `unlimited`) + featured (bool) + the PENDING event id.
  Output: checkout URL.
  - Tag session metadata: `product:"fid_events"`, `event_id`, `plan`, `featured`.
  - `single` + featured → two one-time line items, mode='payment'.
  - `unlimited` + featured → recurring line item + one-time featured line item,
    mode='subscription'.
  - `unlimited` alone → recurring line item, mode='subscription'.
  - `single` alone → one one-time line item, mode='payment'.
- Do NOT build the webhook yet. Do NOT touch the UI yet.

**STOP.** Show the route. Confirm each of the four combinations creates a valid
session in **test mode** (test keys only — no live keys until Section 4).

### SECTION 2 — Webhook handler
- Create `POST /api/stripe/webhook` (confirm exact path against the Railway
  domain from Section 0).
- Verify the Stripe signature against `STRIPE_WEBHOOK_SECRET`.
- **First line of logic: if `metadata.product != "fid_events"`, return 200 and
  do nothing.** (Protects against directory events hitting this endpoint.)
- On `checkout.session.completed` for our product:
  - Flip the event (`metadata.event_id`) from `PENDING → PUBLISHED`.
  - If `metadata.featured == true`, create a `FeaturedSlot` for that event:
    `payment_status='PAID'`, `starts_at=now`, `ends_at=event.start_at` (the slot
    lives until the event happens, then naturally expires).
  - Make the two writes ATOMIC — wrap in a transaction. If slot creation fails,
    do not leave the event published-but-unfeatured after they paid for featured.
- Subscription lifecycle for the $49/mo plan:
  - On `customer.subscription.updated` and `customer.subscription.deleted`,
    guard EVERY field access — do not assume fields exist. (This exact event
    crashed the directory webhook before.)
  - On cancellation: the organizer's already-PUBLISHED events stay published
    (don't unpublish past or live events). They simply lose the ability to
    submit new ones until they resubscribe. Decide and document this behavior
    in a comment.
- Log every received event type + whether it was processed or skipped.

**STOP.** Show the handler. In Stripe test mode verify:
  1. A `single` test checkout flips a test PENDING event to PUBLISHED.
  2. A `single + featured` checkout also mints a PAID FeaturedSlot.
  3. An `unlimited` checkout creates the subscription and publishes the event.
  4. An `unlimited + featured` checkout does both + the slot.
  5. A foreign (`product != fid_events`) test event is skipped with 200.
  6. A `customer.subscription.updated` test event does not crash.

### SECTION 3 — Wizard UI (hub/)
- Keep all existing info-collection steps unchanged.
- On completion of info steps, save the event as PENDING via the existing
  submission route (decouple PENDING-save from payment if needed so it happens
  BEFORE the gate).
- Add the final payment step:
  - **Plan selector:** $19 single vs $49/mo unlimited, with clear copy on the
    difference (one event vs recurring unlimited submissions).
  - **Featured preview card:** side-by-side "Standard listing" vs "Featured —
    top of the calendar," rendered with THIS event's real data (mirror the
    directory Phase 20a side-by-side-with-real-data pattern). A checkbox/toggle
    adds Featured for +$29.
  - **Live total:** the displayed total updates as the featured checkbox is
    toggled, BEFORE any redirect (e.g. "$19" ↔ "$48", or "$49/mo" ↔
    "$49/mo + $29 today").
  - **ONE CTA button** → calls `POST /api/checkout/session` → redirects to
    Stripe once. Use the 400ms-delay-before-redirect pattern from
    GA4-TRACKING.md if a GA event fires on click (`begin_checkout` already
    exists in the portal; add an equivalent here with `product:"fid_events"`
    context if GA is wired in hub).
- Success return page: confirm the event is now live, or show "publishing…"
  with a short poll if the webhook is still processing.
- Cancel return: event stays PENDING; let them return and pay later.

**STOP.** Full test-mode walkthrough end to end before any live keys.

### SECTION 4 — Go live (only after everything above is verified in test mode)
Mirror the directory's live-mode checklist:
- Complete Stripe KYC if not already done on this account for this product.
- Recreate the three products/prices in LIVE mode; capture the `price_live_...`
  IDs.
- Get `sk_live_` / `pk_live_` keys.
- Create the LIVE webhook at the confirmed Railway path; capture its signing
  secret.
- Configure Stripe Tax and the Customer Portal for live if used.
- Update the Railway env vars; redeploy.
- Run a $1-equivalent real verification: submit a real test event, pay, confirm
  it publishes and (if featured) tops the calendar via `/api/featured/active`
  on fid-main. Then refund.

---

## Out of scope (later steps — do NOT build now)
- **Step 3 — Newsletter feature:** a $99 one-time charge PLUS a MANUAL
  fulfillment admin queue. There is NO automatic Beehiiv injection — when an
  organizer pays, the system flags the event for newsletter inclusion and Said
  places it in the issue manually. Build later. Note only.
- **Step 4 — Dashboard re-offer:** buttons on the organizer dashboard to buy
  Featured (top placement) or Newsletter promotion AFTER the fact, if they
  skipped either in the wizard.
- `PREMIUM`-at-source extractor cleanup (house_of_blues.py:167,
  factory_deep_ellum.py:168 — should emit `paid`, not `PREMIUM`).
- The 34-row timezone re-scrape (separate, carefully-sequenced operation; must
  suppress WordPress auto-publish during the run to avoid duplicate WP posts).

## Guardrails throughout
- Test mode only until Section 4. No live keys before then.
- One logical change per commit, clear messages.
- Do not modify `api/routes/events.py` `list_events`.
- Do not touch the Eventbrite extractor.
- Every Stripe object tagged `product:"fid_events"`; webhook ignores all else.
- ONE Stripe Checkout session per submission — never two charges, never two
  redirects.
- If anything contradicts `EVENTS-CONTRACT.md`, surface it — don't silently
  change the contract.