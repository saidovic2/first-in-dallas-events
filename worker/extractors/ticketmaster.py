"""
Ticketmaster Discovery API extractor.

Pulls upcoming Dallas-area events (concerts, sports, big touring shows, arts)
from the free Ticketmaster Discovery API and returns them in the worker's
event-dict shape, so they flow through the same pipeline as the venue sources
(fid_hash dedup, Supabase image caching, DRAFT -> auto-publish).

Quality fixes over the old manual hub import:
  * Picks the largest 16:9 image (typically 2048x1152) instead of images[0],
    which was often a small, low-res crop ("small and unclear" complaint).
  * Collapses recurring timed-entry slots (e.g. an exhibit sold every 15 min)
    to one event per title+day, so the calendar isn't flooded with near-dupes.
  * source_url is the Ticketmaster URL. When the API key is tied to the
    affiliate account the Discovery API already returns affiliate-wrapped URLs
    (impact.com /c/6497023/...), so "Get Tickets" clicks earn as-is. A plain
    ticketmaster.com URL is wrapped as a fallback.

Env:
  TICKETMASTER_API_KEY           - Discovery API consumer key (required).
  TICKETMASTER_AFFILIATE_PREFIX  - impact.com deep-link prefix used only when
                                   the API returns an un-wrapped URL. Defaults
                                   to the First in Dallas link; set "" to disable.
"""

import os
import requests
from datetime import datetime, timezone, timedelta
from urllib.parse import quote
from dateutil import parser as date_parser

from utils.timezone import ensure_utc

DISCOVERY_URL = "https://app.ticketmaster.com/discovery/v2/events.json"

# Drop events dated absurdly far out (placeholder/TBA listings, e.g. 2038/2039).
# Real Dallas listings rarely go past ~12 months; 15 gives headroom.
MAX_MONTHS_AHEAD = 15

# First in Dallas impact.com deep link: prefix + URL-encoded destination.
DEFAULT_AFFILIATE_PREFIX = "https://ticketmaster.evyy.net/c/6497023/264167/4272?u="

# Ticketmaster classification segment -> display category. Human-readable to
# match the venue extractors' style; the API boundary slugifies for fid-main.
SEGMENT_CATEGORY = {
    "Music": "Music & Concerts",
    "Sports": "Sports",
    "Arts & Theatre": "Arts & Theatre",
    "Film": "Movies & Film",
    "Miscellaneous": "Things to Do",
}


def _affiliate_url(event_url: str) -> str:
    """Return an affiliate-earning ticket URL.

    Affiliate-linked API keys already return wrapped URLs (impact.com via
    evyy.net) - use those as-is to avoid double-wrapping. Only a plain
    ticketmaster URL gets wrapped with the configured prefix.
    """
    if not event_url or "evyy.net" in event_url:
        return event_url
    prefix = os.getenv("TICKETMASTER_AFFILIATE_PREFIX", DEFAULT_AFFILIATE_PREFIX)
    if not prefix:
        return event_url
    return prefix + quote(event_url, safe="")


def _best_image(images: list) -> str:
    """Largest 16:9 image; fall back to the widest available, else ''."""
    if not images:
        return ""
    wide = [i for i in images if i.get("ratio") == "16_9" and i.get("url")]
    pool = wide or [i for i in images if i.get("url")]
    if not pool:
        return ""
    best = max(pool, key=lambda i: i.get("width", 0) or 0)
    return best.get("url", "")


def _category(tm_event: dict) -> str:
    cls = (tm_event.get("classifications") or [{}])[0] or {}
    segment = (cls.get("segment") or {}).get("name", "")
    if segment in SEGMENT_CATEGORY:
        return SEGMENT_CATEGORY[segment]
    genre = (cls.get("genre") or {}).get("name", "")
    return genre or "Things to Do"


def _start_at(tm_event: dict):
    """Return a UTC datetime for the event start, or None if undeterminable."""
    start = (tm_event.get("dates", {}) or {}).get("start", {}) or {}
    # Preferred: explicit UTC dateTime (already zone-aware with a Z).
    dt = start.get("dateTime")
    if dt:
        try:
            return ensure_utc(date_parser.parse(dt))
        except (ValueError, TypeError):
            return None
    # All-day / time-TBA: build from localDate (+ localTime), read as Dallas time.
    local_date = start.get("localDate")
    if not local_date:
        return None
    local_time = start.get("localTime") or "00:00:00"
    try:
        return ensure_utc(date_parser.parse(f"{local_date} {local_time}"))
    except (ValueError, TypeError):
        return None


def _price(tm_event: dict):
    """(price_tier, price_amount). Never mislabel an unknown price as free."""
    ranges = tm_event.get("priceRanges") or []
    if not ranges:
        return "PAID", None
    mn = ranges[0].get("min")
    if mn is not None and mn <= 0:
        return "FREE", None
    return "PAID", mn


def _venue_bits(tm_event: dict):
    venues = (tm_event.get("_embedded", {}) or {}).get("venues", []) or [{}]
    v = venues[0] or {}
    name = v.get("name") or ""
    address = (v.get("address", {}) or {}).get("line1") or ""
    city = (v.get("city", {}) or {}).get("name") or ""
    return name, address, city


def _transform(tm_event: dict):
    start_at = _start_at(tm_event)
    if not start_at:
        return None
    venue, address, city = _venue_bits(tm_event)
    tier, amount = _price(tm_event)
    info = tm_event.get("info") or tm_event.get("pleaseNote") or ""
    return {
        "title": tm_event.get("name") or "",
        "description": info[:500] if info else None,
        "start_at": start_at.isoformat(),
        "end_at": None,  # TM rarely provides a real end; fid-main falls back +2h
        "venue": venue,
        "address": address,
        "city": city or "Dallas",
        "price_tier": tier,
        "price_amount": amount,
        "image_url": _best_image(tm_event.get("images") or []),
        "source_url": _affiliate_url(tm_event.get("url") or ""),
        "source_type": "TICKETMASTER",
        "category": _category(tm_event),
    }


def extract_ticketmaster_events(city="Dallas", state_code="TX",
                                max_pages=3, page_size=200):
    """Fetch upcoming Dallas-area Ticketmaster events as worker event dicts."""
    api_key = os.getenv("TICKETMASTER_API_KEY")
    if not api_key:
        print("⚠️  TICKETMASTER_API_KEY not set. Cannot sync Ticketmaster events.")
        return []

    now = datetime.now(timezone.utc)
    now_utc = now.strftime("%Y-%m-%dT%H:%M:%SZ")
    end_utc = (now + timedelta(days=MAX_MONTHS_AHEAD * 30)).strftime("%Y-%m-%dT%H:%M:%SZ")
    cutoff = now + timedelta(days=MAX_MONTHS_AHEAD * 30)
    events = []
    # Collapse recurring timed-entry slots: keep the earliest start per
    # (title, calendar date). Key -> index into `events`.
    seen = {}
    print(f"🎟️  Fetching Ticketmaster events for {city}, {state_code}...")

    for page in range(max_pages):
        params = {
            "apikey": api_key,
            "city": city,
            "stateCode": state_code,
            "countryCode": "US",
            "size": page_size,
            "page": page,
            "sort": "date,asc",
            "startDateTime": now_utc,
            "endDateTime": end_utc,
        }
        try:
            resp = requests.get(DISCOVERY_URL, params=params, timeout=20)
            resp.raise_for_status()
            data = resp.json()
        except requests.exceptions.RequestException as e:
            print(f"❌ Ticketmaster API error on page {page}: {e}")
            break

        batch = (data.get("_embedded", {}) or {}).get("events", []) or []
        if not batch:
            break

        for tm_event in batch:
            try:
                ev = _transform(tm_event)
                if not ev or not ev["title"]:
                    continue
                # Drop placeholder/TBA listings dated absurdly far out.
                if date_parser.parse(ev["start_at"]) > cutoff:
                    continue
                key = (ev["title"].strip().lower(), ev["start_at"][:10])
                prev = seen.get(key)
                if prev is None:
                    seen[key] = len(events)
                    events.append(ev)
                elif ev["start_at"] < events[prev]["start_at"]:
                    events[prev] = ev  # keep the earliest slot that day
            except Exception as e:
                print(f"⚠️  Skipped a TM event: {str(e)[:80]}")
                continue

        total_pages = (data.get("page", {}) or {}).get("totalPages", 0)
        if page + 1 >= total_pages:
            break

    print(f"🎉 Total Ticketmaster events parsed: {len(events)}")
    return events
