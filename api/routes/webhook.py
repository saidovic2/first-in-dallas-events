"""
POST /api/stripe/webhook

Handles Stripe Checkout and subscription lifecycle events for fid_events submissions.

HARD REQUIREMENT — cross-account isolation:
  This webhook endpoint is shared with a Stripe account that also serves the
  First in Dallas business directory (product="first_in_dallas"). The FIRST
  thing this handler does is check metadata.product. Any event that does not
  carry product="fid_events" is silently returned 200 and ignored.
  This prevents a directory subscription update from touching events flags here.

Handled events:
  checkout.session.completed   → PENDING → PUBLISHED + optional FeaturedSlot
  customer.subscription.updated → logged, no state change
  customer.subscription.deleted → logged; published events stay published
    (organizer loses new-submission ability but existing events are not unpublished)

Every received event type is logged whether processed or skipped.
"""

import logging
import re
from datetime import datetime, timezone
from decimal import Decimal

import stripe
from fastapi import APIRouter, BackgroundTasks, Depends, Header, HTTPException, Request
from sqlalchemy.orm import Session

from config import settings
from database import get_db, SessionLocal
from models.event import Event
from models.featured_slot import FeaturedSlot
from pricing import STRIPE_PRODUCT_TAG, FEATURED_PRICE_USD
from utils.email import send_email, render_template

logger = logging.getLogger(__name__)
router = APIRouter()


@router.post("/webhook")
async def stripe_webhook(
    request: Request,
    background_tasks: BackgroundTasks,
    stripe_signature: str = Header(None, alias="stripe-signature"),
    db: Session = Depends(get_db),
):
    """
    Stripe webhook endpoint.
    URL: POST https://wonderful-vibrancy-production.up.railway.app/api/stripe/webhook
    Register this URL in the Stripe dashboard with a SEPARATE signing secret
    from the directory's webhook. Set STRIPE_WEBHOOK_SECRET to that secret.
    """
    if not settings.STRIPE_WEBHOOK_SECRET:
        logger.error("STRIPE_WEBHOOK_SECRET not configured — cannot verify webhook signature")
        raise HTTPException(status_code=500, detail="Webhook secret not configured")

    payload = await request.body()

    # ── Verify Stripe signature ───────────────────────────────────────────────
    try:
        stripe.api_key = settings.STRIPE_SECRET_KEY.strip()
        event = stripe.Webhook.construct_event(
            payload, stripe_signature, settings.STRIPE_WEBHOOK_SECRET.strip()
        )
    except stripe.SignatureVerificationError:
        logger.warning("Stripe webhook signature verification failed")
        raise HTTPException(status_code=400, detail="Invalid Stripe signature")
    except Exception as exc:
        logger.error("Stripe webhook parse error: %s", exc)
        raise HTTPException(status_code=400, detail="Webhook parse error")

    event_type = event["type"]
    logger.info("Stripe webhook received: type=%s id=%s", event_type, event["id"])

    # ── Route by event type ───────────────────────────────────────────────────
    if event_type == "checkout.session.completed":
        published_event_id = _handle_checkout_completed(event["data"]["object"], db)
        if published_event_id:
            # WordPress push removed post-cutover; api/utils/wordpress.py retained
            # if re-enabling is ever needed.
            background_tasks.add_task(_notify_fid_main_background, published_event_id)

    elif event_type in ("customer.subscription.updated", "customer.subscription.deleted"):
        _handle_subscription_event(event_type, event["data"]["object"])

    else:
        logger.info("Stripe webhook: unhandled event type %r — returning 200", event_type)

    return {"status": "ok"}


# ── Handlers ──────────────────────────────────────────────────────────────────

def _handle_checkout_completed(session: dict, db: Session) -> int | None:
    """Flip event PENDING → PUBLISHED; create FeaturedSlot if purchased.
    Returns the event_id so the caller can trigger WordPress publish."""
    metadata = session.get("metadata") or {}

    # FIRST CHECK — ignore foreign Stripe events (directory, etc.)
    if metadata.get("product") != STRIPE_PRODUCT_TAG:
        logger.info(
            "checkout.session.completed: ignoring foreign product %r (session=%s)",
            metadata.get("product"), session.get("id"),
        )
        return

    raw_event_id = metadata.get("event_id")
    plan = metadata.get("plan", "single")
    featured = metadata.get("featured", "false").lower() == "true"

    if not raw_event_id:
        logger.error("checkout.session.completed: metadata missing event_id — session=%s", session.get("id"))
        return

    try:
        event_id = int(raw_event_id)
    except ValueError:
        logger.error("checkout.session.completed: non-integer event_id %r", raw_event_id)
        return

    db_event = db.query(Event).filter(Event.id == event_id).first()
    if not db_event:
        logger.error("checkout.session.completed: event_id=%s not found in DB", event_id)
        return

    if db_event.status != "PENDING":
        logger.info(
            "checkout.session.completed: event_id=%s already %s — skipping (idempotent)",
            event_id, db_event.status,
        )
        return

    # ── Atomic write: publish + optional featured slot ────────────────────────
    try:
        db_event.status = "PUBLISHED"

        if featured:
            now = datetime.now(timezone.utc)
            slot = FeaturedSlot(
                event_id=event_id,
                slot_position=1,           # position 1 = highest priority (PLATINUM)
                tier="PLATINUM",
                price_paid=Decimal(str(FEATURED_PRICE_USD)),
                payment_frequency="ONE_TIME",
                starts_at=now,
                ends_at=db_event.start_at,  # slot expires when the event itself starts
                payment_status="PAID",
                payment_method="STRIPE",
                notes=f"Stripe session {session.get('id')}",
                is_active=True,
            )
            db.add(slot)

        db.commit()
        logger.info(
            "checkout.session.completed: event_id=%s published; featured=%s plan=%s",
            event_id, featured, plan,
        )
        _send_payment_emails(session, db_event, plan, featured)
        return event_id  # caller will trigger WP publish as background task

    except Exception as exc:
        db.rollback()
        logger.error(
            "checkout.session.completed: DB write failed for event_id=%s — rolled back: %s",
            event_id, exc,
        )
        raise HTTPException(status_code=500, detail="DB write failed — Stripe will retry")


def _slugify(text: str) -> str:
    text = text.lower().strip()
    text = re.sub(r"[^\w\s-]", "", text)
    text = re.sub(r"[\s_]+", "-", text)
    return re.sub(r"-+", "-", text).strip("-")


def _send_payment_emails(session: dict, db_event, plan: str, featured: bool) -> None:
    """Render and send organizer confirmation + internal alert after a successful publish.
    Never raises — email failures must not affect the 200 already returned to Stripe."""
    try:
        organizer_email = db_event.organizer_email
        if not organizer_email:
            logger.warning(
                "_send_payment_emails: no organizer_email on event_id=%s — skipping", db_event.id
            )
            return

        # Shared context values
        start_at = db_event.start_at
        event_start_date = (
            f"{start_at.strftime('%B')} {start_at.day}, {start_at.year}" if start_at else "TBD"
        )
        event_url = f"https://firstindallas.com/events/{_slugify(db_event.title)}-{db_event.id}/"

        # Amount from Stripe session (cents → dollars)
        amount_cents = session.get("amount_total") or 0
        amount = f"{amount_cents / 100:.2f}"

        # Stripe dashboard deep-link (test vs live detected from session ID prefix)
        session_id = session.get("id", "")
        path_prefix = "test/" if session_id.startswith("cs_test_") else ""
        stripe_session_url = (
            f"https://dashboard.stripe.com/{path_prefix}checkout/sessions/{session_id}"
        )

        mode = session.get("mode", "payment")

        # ── Organizer confirmation ────────────────────────────────────────────
        if mode == "payment":
            html = render_template(
                "submission_confirmation.html",
                event_title=db_event.title,
                plan="single",
                featured=featured,
                event_start_date=event_start_date,
                event_url=event_url,
            )
            send_email(organizer_email, "Your event is live on First in Dallas", html)
        else:
            html = render_template(
                "subscription_confirmation.html",
                featured=featured,
                event_title=db_event.title,
                hub_url=settings.HUB_URL,
            )
            send_email(organizer_email, "Your unlimited plan is active", html)

        # ── Internal alert (both modes) ───────────────────────────────────────
        alert_html = render_template(
            "internal_alert.html",
            plan=plan,
            featured=featured,
            amount=amount,
            organizer_email=organizer_email,
            event_title=db_event.title,
            event_id=db_event.id,
            stripe_session_url=stripe_session_url,
        )
        send_email(
            settings.INTERNAL_ALERT_EMAIL,
            f"💰 FiD payment: ${amount} — {plan}",
            alert_html,
        )

    except Exception as exc:
        logger.error(
            "_send_payment_emails: unexpected error for event_id=%s: %s",
            db_event.id, exc, exc_info=True,
        )


async def _notify_fid_main_background(event_id: int) -> None:
    """Background task: bust fid-main ISR cache after event is published."""
    db = SessionLocal()
    try:
        event = db.query(Event).filter(Event.id == event_id).first()
        if not event:
            logger.error("fid-main notify: event_id=%s not found", event_id)
            return
        from utils.fid_main_client import notify_fid_main_event_published
        await notify_fid_main_event_published(event_id, event.title)
    except Exception as exc:
        logger.error("fid-main notify background failed for event_id=%s: %s", event_id, exc)
    finally:
        db.close()


def _handle_subscription_event(event_type: str, subscription: dict) -> None:
    """
    Log subscription lifecycle events.

    On cancellation (customer.subscription.deleted):
      Organizer loses the ability to submit new events under the unlimited plan.
      Already-PUBLISHED events are NOT unpublished — they remain live.
      To submit new events they must resubscribe.

    All field accesses are guarded because missing fields on subscription objects
    have crashed webhook handlers before (see directory webhook incident history).
    """
    # Guard every access — subscription object shape can vary by Stripe API version
    sub_id = subscription.get("id", "<unknown>")
    sub_status = subscription.get("status", "<unknown>")
    sub_metadata = {}
    try:
        sub_metadata = subscription.get("metadata") or {}
    except Exception:
        pass

    # FIRST CHECK — ignore foreign subscriptions
    if sub_metadata.get("product") != STRIPE_PRODUCT_TAG:
        logger.info(
            "%s: ignoring foreign subscription product=%r sub=%s",
            event_type, sub_metadata.get("product"), sub_id,
        )
        return

    if event_type == "customer.subscription.deleted":
        logger.info(
            "customer.subscription.deleted: sub=%s status=%s — "
            "organizer loses new-submission access; existing PUBLISHED events unchanged",
            sub_id, sub_status,
        )
    elif event_type == "customer.subscription.updated":
        current_period_end = None
        try:
            current_period_end = subscription.get("current_period_end")
        except Exception:
            pass
        logger.info(
            "customer.subscription.updated: sub=%s status=%s period_end=%s",
            sub_id, sub_status, current_period_end,
        )
