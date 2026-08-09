 Architectural Audit — FiD Events CMS

  1. Repo Map & Stack

  This is a monorepo with four services:

  ┌─────────┬─────────┬─────────────────────────────────────┬─────────────────────────────────────────────────────────────────┐   
  │ Service │  Path   │         Language/Framework          │                             Purpose                             │   
  ├─────────┼─────────┼─────────────────────────────────────┼─────────────────────────────────────────────────────────────────┤   
  │ API     │ api/    │ Python 3 + FastAPI 0.109            │ Railway backend — serves                                        │   
  │         │         │                                     │ wonderful-vibrancy-production.up.railway.app                    │   
  ├─────────┼─────────┼─────────────────────────────────────┼─────────────────────────────────────────────────────────────────┤   
  │ Worker  │ worker/ │ Python +                            │ Scraper — consumes Redis queue, writes to Postgres              │   
  │         │         │ BeautifulSoup/feedparser/ics        │                                                                 │   
  ├─────────┼─────────┼─────────────────────────────────────┼─────────────────────────────────────────────────────────────────┤   
  │ Web     │ web/    │ Next.js 14, React 18, TypeScript    │ Admin "add by URL" portal                                       │   
  ├─────────┼─────────┼─────────────────────────────────────┼─────────────────────────────────────────────────────────────────┤   
  │ Hub     │ hub/    │ Next.js 14, React 18, TypeScript    │ Organizer self-submission portal                                │   
  └─────────┴─────────┴─────────────────────────────────────┴─────────────────────────────────────────────────────────────────┘   

  Key deps:
  - DB: PostgreSQL (SQLAlchemy 2.0, Alembic 1.13 — but migrations/ folder is empty)
  - Queue: Redis 5.0 (APScheduler 3.10 in API; worker consumes extraction_queue)
  - Auth: JWT (api-side) + Supabase auth-helpers (web/hub)
  - Scraping: BeautifulSoup, feedparser, ics.py, dateutil
  - No date-fns-tz / luxon / dayjs — timezone handling is pure Python dateutil
  - WordPress: Custom utils (api/utils/wordpress.py) — auto-publishes on create/approve

  Confirmed: The API (api/) is what Railway hosts. NEXT_PUBLIC_EVENTS_API_URL = wonderful-vibrancy-production.up.railway.app      
  points to it.

  ---
  2. API Surface vs Contract

  All five endpoints fid-main calls exist:

  ┌─────────────────────────────────┬───────────────────────────┬────────────────────────────┬──────────┐
  │            Endpoint             │           File            │          Handler           │  Status  │
  ├─────────────────────────────────┼───────────────────────────┼────────────────────────────┼──────────┤
  │ GET /api/events/                │ api/routes/events.py:20   │ list_events                │ ✓ EXISTS │
  ├─────────────────────────────────┼───────────────────────────┼────────────────────────────┼──────────┤
  │ GET /api/events/{id}            │ api/routes/events.py:151  │ get_event                  │ ✓ EXISTS │
  ├─────────────────────────────────┼───────────────────────────┼────────────────────────────┼──────────┤
  │ GET /api/events/cities/list     │ api/routes/events.py:266  │ list_cities                │ ✓ EXISTS │
  ├─────────────────────────────────┼───────────────────────────┼────────────────────────────┼──────────┤
  │ GET /api/events/categories/list │ api/routes/events.py:271  │ list_categories            │ ✓ EXISTS │
  ├─────────────────────────────────┼───────────────────────────┼────────────────────────────┼──────────┤
  │ GET /api/featured/active        │ api/routes/featured.py:87 │ get_active_featured_events │ ✓ EXISTS │
  └─────────────────────────────────┴───────────────────────────┴────────────────────────────┴──────────┘

  Query params on GET /api/events/ — all supported: include_past (default False), limit (default 2000, max 5000), offset, city,   
  category, price_tier.

  Note on limit default: fid-main sends limit=50 for static params generation and limit=25 for browsing. The API default of 2000  
  is fine — explicit values override it.

  /api/featured/active — Monetization Seam (§2 deep-dive)

  # api/routes/featured.py:87-140
  @router.get("/active")
  def get_active_featured_events(db: Session = Depends(get_db)):
      now = datetime.utcnow()
      slots = db.query(FeaturedSlot).filter(
          FeaturedSlot.is_active == True,
          FeaturedSlot.payment_status == 'PAID',
          FeaturedSlot.starts_at <= now,
          FeaturedSlot.ends_at >= now
      ).join(Event).filter(
          Event.status == 'PUBLISHED',
          Event.start_at >= now
      ).order_by(FeaturedSlot.slot_position).all()
      return slots  # returns FeaturedSlot + joined Event details

  The model exists (api/models/featured_slot.py): FeaturedSlot has event_id, slot_position (1–4), tier
  (Platinum/Gold/Silver/Bronze), price_paid, payment_status (PENDING/PAID/FAILED/REFUNDED/EXPIRED), starts_at, ends_at. A
  FeaturedPricing table holds weekly base prices and monthly/quarterly/yearly discount tiers. No payment processor is wired up —  
  slots are created admin-only with manual payment tracking.

  ---
  3. Event Data Model vs Contract

  DB model (api/models/event.py:33–64) — all contract fields present. Notable extras: is_featured (Boolean), featured_tier (String   20), featured_until (DateTime).

  Mismatches against contract

  ┌────────────┬──────────────────────────────────────────┬─────────────────────────────────────┬─────────────────────────────┐   
  │   Field    │             Contract expects             │            Repo produces            │           Verdict           │   
  ├────────────┼──────────────────────────────────────────┼─────────────────────────────────────┼─────────────────────────────┤   
  │ venue      │ string (send "" not null)                │ Optional[str] → serializes as null  │ FAIL — schema returns None, │   
  │            │                                          │                                     │  contract says ""           │   
  ├────────────┼──────────────────────────────────────────┼─────────────────────────────────────┼─────────────────────────────┤   
  │ address    │ string or ""                             │ Optional[str] → null                │ FAIL — same issue           │   
  ├────────────┼──────────────────────────────────────────┼─────────────────────────────────────┼─────────────────────────────┤   
  │ city       │ string or ""                             │ Optional[str] → null                │ FAIL — same issue           │   
  ├────────────┼──────────────────────────────────────────┼─────────────────────────────────────┼─────────────────────────────┤   
  │ status     │ 'PUBLISHED'|'DRAFT'|'PENDING'|'REJECTED' │ Plain String column, no constraint  │ PARTIAL — accepts any       │   
  │            │                                          │                                     │ value; no DB-level enum     │   
  ├────────────┼──────────────────────────────────────────┼─────────────────────────────────────┼─────────────────────────────┤   
  │            │                                          │ Python Enum(free, paid, donation)   │ PARTIAL — donation is a     │   
  │ price_tier │ 'free'|'paid'                            │ serialized to str                   │ third value fid-main        │   
  │            │                                          │                                     │ doesn't recognize           │   
  ├────────────┼──────────────────────────────────────────┼─────────────────────────────────────┼─────────────────────────────┤   
  │ start_at   │ true UTC ISO 8601 with Z                 │ DateTime(timezone=True) — only if   │ DEPENDS — see §4            │   
  │            │                                          │ extractor stored tz-aware           │                             │   
  ├────────────┼──────────────────────────────────────────┼─────────────────────────────────────┼─────────────────────────────┤   
  │ end_at     │ same                                     │ same                                │ DEPENDS — see §4            │   
  └────────────┴──────────────────────────────────────────┴─────────────────────────────────────┴─────────────────────────────┘   

  The nullability gap on venue/address/city is the most consistent breakage: fid-main guards venue in JSON-LD but the contract    
  explicitly says send "" not null.

  ---
  4. Timezone Bug — Precise Diagnosis

  The mechanism

  All timezone bugs trace to the same root in worker/extractors/:

  from dateutil import parser as date_parser
  start_at = date_parser.parse(start_date)  # naive string → naive datetime

  Python's dateutil.parser.parse() returns a timezone-naive datetime when the input string has no offset. SQLAlchemy's
  DateTime(timezone=True) then stores it with whatever the DB session timezone is (PostgreSQL default: UTC). Result: Dallas local 
  time is recorded as if it were UTC — off by CDT (−5h) or CST (−6h).

  Source-by-source classification

  Extractor: Eventbrite
  File: extractors/eventbrite.py:179
  Raw format: start_data['utc'] — explicit UTC from API
  Time parse line: date_parser.parse(start_data['utc']) — Z suffix present
  Classification: NOT AFFECTED ✓
  ────────────────────────────────────────
  Extractor: JSON-LD (generic)
  File: extractors/json_ld.py:56,59
  Raw format: startDate from schema.org — may or may not have offset
  Time parse line: date_parser.parse(start_date) — no tz enforcement
  Classification: LIKELY AFFECTED ⚠️ — depends per-site
  ────────────────────────────────────────
  Extractor: Dallas Zoo
  File: extractors/dallas_zoo.py:127 (JSON-LD path) + :240 (HTML fallback)
  Raw format: JSON-LD or plain "November 15, 2025" from HTML
  Time parse line: date_parser.parse(matched_text)
  Classification: AFFECTED ❌  — HTML is definitely naive
  ────────────────────────────────────────
  Extractor: Dallas Arboretum
  File: extractors/dallas_arboretum.py:158
  Raw format: JSON-LD
  Time parse line: date_parser.parse(start_date)
  Classification: LIKELY AFFECTED ⚠️
  ────────────────────────────────────────
  Extractor: Fair Park
  File: extractors/fair_park.py:97 → calls _parse_json_ld_event()
  Raw format: JSON-LD
  Time parse line: Same shared method
  Classification: LIKELY AFFECTED ⚠️
  ────────────────────────────────────────
  Extractor: Klyde Warren, Perot, Dallas Library, House of Blues, Factory Deep Ellum
  File: Various
  Raw format: JSON-LD via same shared method
  Time parse line: Same
  Classification: LIKELY AFFECTED ⚠️

  Event 4434 specifically

  The contract example shows:
  - Stored: 2026-05-27T10:00:00Z
  - Correct: 2026-05-27T19:00:00Z (2:00 PM CDT = UTC−5)

  The stored value is exactly 9 hours earlier than correct, which does not match CDT (−5) or CST (−6). However the symptom in     
  fid-main is "displays 5:00 AM CT" → 10:00Z rendered in America/Chicago = 5:00 AM CDT ✓ that math checks out.

  Most likely source: Fair Park or a JSON-LD site that provided "2026-05-27T10:00:00" (10 AM naive, likely the website's display  
  time — perhaps it was a 10 AM event per the venue's own listing, not a 2 PM event). The contract's "correct answer" of 2 PM CDT 
  may conflict with the source's own stated time. This needs to be verified against the raw source — the raw time from the        
  scraper's source page is the ground truth.

  Fix scope

  The safe fix for all affected extractors:

  from pytz import timezone as pytz_tz

  DALLAS_TZ = pytz_tz('America/Chicago')

  def ensure_utc(dt):
      if dt is None:
          return None
      if dt.tzinfo is None:
          # Assume Dallas local time, convert to UTC
          dt = DALLAS_TZ.localize(dt)
      return dt.astimezone(timezone.utc)

  Apply ensure_utc() to every date_parser.parse() result before writing to DB. pytz.localize() handles CDT/CST automatically via  
  the IANA identifier — no manual offset math.

  Re-scrape scope: All events from JSON-LD/HTML sources may have wrong times. Eventbrite events are clean. A re-scrape (not       
  migration) is the right fix — re-fetch from sources with corrected parsers. Existing rows should be re-extracted rather than    
  arithmetic-adjusted, because the stored offset is non-uniform (depends on when each event was scraped relative to DST
  transitions).

  ---
  5. Submitter Portal

  Two separate portals

  web/ — Admin "add by URL" tool:
  - web/app/(dashboard)/add/page.tsx — pastes URLs, auto-detects source type (Instagram, ICS, RSS, Eventbrite, JSON-LD, generic   
  webpage), queues extraction
  - Protected by auth, admin-facing
  - No organizer-facing submission form here

  hub/ — Organizer self-submission portal:
  - hub/app/submit/ — Organizer submits their event
  - hub/app/submissions/ — Organizer views their submissions
  - hub/app/dashboard/ — Admin dashboard
  - hub/app/auth/ — Supabase auth flow

  Submit → store flow (hub → api)

  1. Organizer fills form in hub/app/submit/
  2. Hub POSTs to POST /api/submissions/ (api/routes/submissions.py:34)
  3. Handler creates Event with status='PENDING' (api/routes/submissions.py:55)
  4. Admin reviews at GET /api/submissions/pending
  5. Admin approves → PATCH /api/submissions/{id}/approve → status set to 'PUBLISHED', WordPress auto-publish triggered

  Submission schema fields (api/routes/submissions.py:13–32):
  title, primary_url, format, country, venue, address, city, state,
  zip_code, start_date (ISO 8601), end_date, price, price_tier,
  image_url, description, organizer_contact, submission_type (free|paid),
  organizer_id, organizer_email

  Timezone handling in submissions (api/routes/submissions.py:49–50):
  start_at = datetime.fromisoformat(start_date.replace('Z', '+00:00'))
  end_at   = datetime.fromisoformat(end_date.replace('Z', '+00:00'))
  This correctly handles UTC ISO 8601 strings submitted from the hub form — submissions are NOT affected by the timezone bug if   
  the hub sends Z-suffixed strings. Risk: if the hub sends a naive local string (e.g., "2026-05-27T14:00:00" without Z),
  fromisoformat returns a naive datetime and the same UTC-naive storage bug applies.

  Category input

  Unknown without reading the hub form component directly, but the API's submission schema takes format: str (not category). The  
  mapping from format → category is not visible in the routes file — this is a potential contract gap. The portal may allow       
  free-text category, which could produce categories that don't round-trip through /api/events/categories/list.

  Validation / spam / rate limits

  - No rate limiting middleware found in api/main.py
  - No CAPTCHA or spam protection visible in submission handler
  - No deduplication check in submission create (fid_hash dedup is in the scraper path, not submission path)

  ---
  6. Monetization Readiness

  What exists

  - FeaturedSlot model (api/models/featured_slot.py): full data model for paid featured placements — 4 positions
  (Platinum/Gold/Silver/Bronze), weekly pricing, discount tiers for longer commitments, payment lifecycle states
  - FeaturedPricing model (api/models/featured_slot.py:45–61): base weekly prices per tier, percentage discounts for
  monthly/quarterly/yearly purchase
  - /api/featured/ routes (api/routes/featured.py): pricing lookup, price calculation with discounts, availability check, CRUD for   slots
  - /api/featured/active endpoint: already live, returns active paid slots to fid-main

  What does NOT exist

  - No payment processor — no Stripe, PayPal, or any payment gateway keys in api/config.py
  - No checkout flow — no payment intent creation, no webhook handler
  - Slot creation is admin-only, payment status manually set to 'PAID'

  Environment variables (names only)

  DATABASE_URL, REDIS_URL, JWT_SECRET, JWT_ALGORITHM, ACCESS_TOKEN_EXPIRE_MINUTES,
  WP_BASE_URL, WP_USER, WP_APP_PASSWORD,
  eventbrite_api_token, ticketmaster_api_key, ticketmaster_affiliate_id,
  supabase_url, supabase_service_role_key,
  ftp_host, ftp_port, ftp_user, ftp_password, ftp_remote_path

  No Stripe key, no payment gateway keys.

  Natural paywall insertion point

  The FeaturedSlot → /api/featured/active pipeline is the complete monetization seam. The missing piece is: organizer pays (Stripe   checkout) → webhook sets payment_status='PAID' → slot becomes active → appears on fid-main event detail pages. The data model  
  is ready; only the payment processor integration is missing.

  ---
  7. Hub

  hub/ is the organizer-facing portal: submit events, view submission status, manage account. web/ is the admin tool: add events  
  by URL, bulk manage, sync. They share the same Supabase auth but serve different user types. Both call the same api/ backend.   

  ---
  8. Contract Checklist

  Timestamps
  - [ ] start_at true UTC with Z — FAIL for JSON-LD/HTML scrapers; PASS for Eventbrite
  - [ ] end_at true UTC with Z — FAIL same sources
  - [ ] America/Chicago IANA identifier used — FAIL — no timezone library used, naive datetimes passed through
  - [ ] DST handled correctly — FAIL — no DST handling at all in extractors
  - [ ] No zone-naive .toISOString() calls — FAIL — Python equivalent (date_parser.parse() on naive strings) present in 10+       
  extractors

  Required fields
  - [x] id positive integer, unique, stable — PASS
  - [x] title non-empty string — PASS
  - [ ] status is valid enum value — PARTIAL (string, no DB constraint)
  - [ ] start_at valid ISO 8601 UTC — FAIL (timezone bug)

  Optional fields
  - [ ] end_at provided with UTC — FAIL (same timezone bug)
  - [ ] venue is "" not null when unknown — FAIL — schema returns null
  - [ ] description not a placeholder — UNKNOWN (no filter in scraper; depends on source)
  - [x] image_url is direct image URL or "" — PASS (Supabase upload)
  - [x] source_url is ticket/RSVP URL — PASS
  - [x] price_tier is 'free' or 'paid' — PARTIAL (donation is a third value)
  - [x] price_amount positive number when known — PASS

  Category
  - [ ] category values consistent between list endpoint and event records — UNKNOWN (no normalization enforced)
  - [ ] Category slugs normalize to known 12 values — UNKNOWN (free-text from sources)
  - [x] No characters that produce empty slug — PASS (likely)

  Visibility
  - [x] Only PUBLISHED events shown publicly — PASS (filter in list_events)
  - [x] Past events — PASS (fid-main handles noindex)

  Slug compatibility
  - [x] id positive integer — PASS
  - [x] id stable across updates — PASS (auto-increment PK)
  - [x] title changes safe — PASS (fid-main handles 301)

  ---
  9. Biggest Risks / Unknowns

  Critical — fix before any other work:
  1. Timezone bug in 10+ extractors — affects every JSON-LD and HTML-scraped event. All stored UTC times are off by the CDT/CST   
  offset. Eventbrite events are clean. Fix: pytz.localize(naive_dt, 'America/Chicago').astimezone(UTC) in ensure_utc() helper,    
  applied to all date_parser.parse() results.
  2. Venue/address/city return null not "" — contract explicitly says send empty string. Low-effort fix: api/schemas/event.py     
  venue or "".

  High — before monetization work:

  3. No payment processor — featured slots model is complete but blocked on Stripe integration. The natural flow is ready; it just   needs a checkout route + webhook.
  4. Status column has no DB constraint — any string accepted. Could cause invisible failures.
  5. Hub category field — if organizers can enter free-text categories, they'll create categories that don't appear in
  /categories/list, causing fid-main category pages to miss those events.

  Unknowns:

  6. Event 4434's actual source — need to query the DB for source_type and source_url of that event to confirm which extractor    
  scraped it and what raw string it provided.
  7. Re-scrape scope — how many events in the DB came from JSON-LD/HTML sources (vs Eventbrite)? A SELECT source_type, COUNT(*)   
  FROM events GROUP BY source_type would quantify the re-scrape effort.
  8. Hub form category field — not read; unknown if free-text or constrained dropdown.
  9. Missing Alembic migrations — api/migrations/ is empty; no history of schema changes. Risky for any DB-touching work.

  ---
  10. Safe Starting Points

  Isolated, low-risk (change without ripple):

  1. api/schemas/event.py — change Optional[str] fields for venue/address/city to return field or "". Two-line change, no DB      
  touch, immediately fixes contract nullability gap.
  2. Add ensure_utc() helper to worker/utils/ and apply it in one extractor first (e.g., dallas_zoo.py) as a scoped test before   
  rolling out to all 10+.
  3. Query SELECT id, source_type, source_url, start_at FROM events WHERE id = 4434 to identify event 4434's origin and confirm   
  the timezone bug mechanism for that specific event.
  4. Query SELECT source_type, COUNT(*) FROM events GROUP BY source_type to scope re-scrape effort.

  Load-bearing — touch carefully:

  5. api/routes/events.py list_events — any change here affects all fid-main page renders. The include_past filter logic (lines   
  36–47) uses Dallas CT timezone to exclude past events — this is correct behavior but is the one place timezone logic already    
  exists on the API side.
  6. api/scheduler.py — runs auto-publish and scrape triggers. Changes here affect production data flow.
  7. fid_hash dedup logic in the scraper — determines whether an event gets updated or duplicated on re-scrape. Understand this   
  before doing any bulk re-scrape.
  8. WordPress auto-publish (api/utils/wordpress.py) — fires on every status='PUBLISHED' event creation. A bulk re-scrape that    
  re-creates events could spam WordPress with duplicate posts.