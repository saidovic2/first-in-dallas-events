"""
Automated Event Sync & Publish Scheduler
Runs 2x daily: 8 AM and 6 PM Central Time
"""

import os
import asyncio
import logging
from datetime import datetime, timezone, timedelta
from apscheduler.schedulers.asyncio import AsyncIOScheduler
from apscheduler.triggers.cron import CronTrigger
import redis
import json
from sqlalchemy.orm import Session
from database import SessionLocal
from models.event import Event
from models.featured_slot import FeaturedSlot
from utils.email import send_email, render_template
# WordPress push removed post-cutover; api/utils/wordpress.py retained
# if re-enabling is ever needed.

# Configure logging
logging.basicConfig(
    level=logging.INFO,
    format='%(asctime)s - %(name)s - %(levelname)s - %(message)s'
)
logger = logging.getLogger(__name__)

# Redis connection
REDIS_URL = os.getenv("REDIS_URL", "redis://localhost:6379")
redis_client = redis.from_url(REDIS_URL, decode_responses=True)

# Event sources to sync
EVENT_SOURCES = [
    {"name": "Eventbrite Dallas", "type": "eventbrite_bulk", "url": "bulk:eventbrite:dallas"},
    {"name": "Dallas Arboretum", "type": "dallas_arboretum", "url": "https://www.dallasarboretum.org/events-activities/"},
    {"name": "Klyde Warren Park", "type": "klyde_warren", "url": "https://www.klydewarrenpark.org/things-to-do/events.html"},
    {"name": "Perot Museum", "type": "perot_museum", "url": "https://www.perotmuseum.org/explore-the-museum/calendar/index.html"},
    {"name": "Dallas Library", "type": "dallas_library", "url": "https://dallaslibrary2.org/events/"},
    {"name": "Dallas Zoo", "type": "dallas_zoo", "url": "https://www.dallaszoo.com/events/"},
    {"name": "Fair Park", "type": "fair_park", "url": "https://fairpark.org/events/"},
    {"name": "House of Blues", "type": "house_of_blues", "url": "https://www.houseofblues.com/dallas"},
    {"name": "Factory Deep Ellum", "type": "factory_deep_ellum", "url": "https://www.factorydeepellum.com/events"},
]


async def queue_sync_task(source_type: str, url: str, name: str):
    """Queue a sync task in Redis"""
    try:
        task_id = redis_client.incr("task_counter")
        task_data = {
            "task_id": task_id,
            "url": url,
            "source_type": source_type,
            "status": "queued",
            "queued_at": datetime.now().isoformat()
        }
        
        redis_client.lpush("extraction_queue", json.dumps(task_data))
        logger.info(f"✓ Queued sync task for {name} (ID: {task_id})")
        return task_id
        
    except Exception as e:
        logger.error(f"✗ Failed to queue {name}: {e}")
        return None


async def sync_all_sources():
    """Sync all event sources"""
    logger.info("="*80)
    logger.info("🔄 STARTING AUTOMATED SYNC FOR ALL SOURCES")
    logger.info(f"⏰ Time: {datetime.now().strftime('%Y-%m-%d %I:%M %p')}")
    logger.info("="*80)
    
    queued_tasks = []
    
    for source in EVENT_SOURCES:
        task_id = await queue_sync_task(
            source["type"],
            source["url"],
            source["name"]
        )
        
        if task_id:
            queued_tasks.append((source["name"], task_id))
        
        # Small delay between tasks
        await asyncio.sleep(2)
    
    logger.info(f"\n✓ Queued {len(queued_tasks)} sync tasks")
    for name, task_id in queued_tasks:
        logger.info(f"  - {name} (Task #{task_id})")
    
    # Wait a bit, then trigger auto-publish
    await asyncio.sleep(300)  # Wait 5 minutes for syncs to complete
    await auto_publish_new_events()


async def auto_publish_new_events():
    """Auto-publish newly imported DRAFT events to WordPress"""
    logger.info("\n" + "="*80)
    logger.info("📤 AUTO-PUBLISHING NEW EVENTS TO WORDPRESS")
    logger.info("="*80)
    
    db = SessionLocal()
    
    try:
        # Get all DRAFT events without wp_post_id (never published)
        new_events = db.query(Event).filter(
            Event.status == "DRAFT",
            Event.wp_post_id == None
        ).limit(50).all()  # Publish max 50 at a time
        
        if not new_events:
            logger.info("✓ No new events to publish")
            return
        
        logger.info(f"📋 Found {len(new_events)} new events to publish")
        
        published_count = 0
        failed_count = 0
        
        for event in new_events:
            try:
                event.status = "PUBLISHED"
                db.commit()

                published_count += 1
                logger.info(f"  ✓ Published: {event.title[:50]}")

                # Notify fid-main to revalidate ISR cache
                try:
                    from utils.fid_main_client import notify_fid_main_event_published
                    await notify_fid_main_event_published(event.id, event.title)
                except Exception as notify_exc:
                    logger.warning(f"  fid-main notify failed for {event.title[:50]}: {notify_exc}")

                # Rate limiting
                await asyncio.sleep(1)
                
            except Exception as e:
                failed_count += 1
                logger.error(f"  ✗ Error publishing {event.title[:50]}: {e}")
                db.rollback()
                continue
        
        logger.info(f"\n📊 PUBLISH SUMMARY")
        logger.info(f"  ✓ Published: {published_count}")
        logger.info(f"  ✗ Failed: {failed_count}")
        logger.info("="*80)
        
    except Exception as e:
        logger.error(f"✗ Auto-publish error: {e}")
        db.rollback()
    finally:
        db.close()


async def send_featured_upsell_emails():
    """Every 5 min: email organizers who submitted 30+ min ago without featured."""
    db = SessionLocal()
    try:
        cutoff = datetime.now(timezone.utc) - timedelta(minutes=2)  # TESTING: restore to 30 before Section 6

        paid_event_ids = db.query(FeaturedSlot.event_id).filter(
            FeaturedSlot.payment_status == "PAID"
        )

        candidates = db.query(Event).filter(
            Event.status == "PUBLISHED",
            Event.source_type == "organizer_submission",
            Event.created_at <= cutoff,
            Event.upsell_sent_at == None,
            Event.id.notin_(paid_event_ids),
        ).all()

        if not candidates:
            return

        logger.info("📧 Featured upsell: %d events due", len(candidates))

        for event in candidates:
            if not event.organizer_email:
                logger.warning("  event_id=%s has no organizer_email — marking sent to skip", event.id)
                event.upsell_sent_at = datetime.now(timezone.utc)
                db.commit()
                continue

            start_at = event.start_at
            event_start_date = (
                f"{start_at.strftime('%B')} {start_at.day}, {start_at.year}"
                if start_at else "TBD"
            )
            featured_upgrade_url = (
                f"https://hub.firstindallas.com?event_id={event.id}&featured=true"
            )

            html = render_template(
                "featured_upsell.html",
                event_title=event.title,
                event_start_date=event_start_date,
                featured_upgrade_url=featured_upgrade_url,
            )

            success = send_email(event.organizer_email, "Want more eyes on your event?", html)

            if success:
                event.upsell_sent_at = datetime.now(timezone.utc)
                db.commit()
                logger.info("  ✓ Upsell sent: event_id=%s to=%s", event.id, event.organizer_email)
            else:
                logger.error("  ✗ Upsell send failed: event_id=%s — will retry next run", event.id)

    except Exception as exc:
        logger.error("send_featured_upsell_emails error: %s", exc)
        db.rollback()
    finally:
        db.close()


async def cleanup_old_events():
    """Clean up events from yesterday and earlier (Dallas/Central Time)"""
    logger.info("\n🧹 Running maintenance: Cleaning old events...")
    
    db = SessionLocal()
    
    try:
        from datetime import timedelta
        import pytz
        
        # Get current date in Dallas time (Central Time)
        dallas_tz = pytz.timezone('America/Chicago')
        dallas_now = datetime.now(dallas_tz)
        
        # Calculate start of today (midnight) in Dallas time
        start_of_today = dallas_now.replace(hour=0, minute=0, second=0, microsecond=0)
        
        # Delete events that ended BEFORE today (keep today's events!)
        deleted = db.query(Event).filter(
            Event.start_at < start_of_today
        ).delete()
        
        db.commit()
        logger.info(f"✓ Cleaned up {deleted} events from before today")
        logger.info(f"  Dallas time: {dallas_now.strftime('%Y-%m-%d %I:%M %p %Z')}")
        logger.info(f"  Kept all events from: {start_of_today.strftime('%Y-%m-%d')} onwards")
        
    except Exception as e:
        logger.error(f"✗ Cleanup error: {e}")
        db.rollback()
    finally:
        db.close()


# Initialize scheduler
scheduler = AsyncIOScheduler()


def start_scheduler():
    """Start the automated scheduler"""
    
    # Hourly sync: Every hour at :00 minutes
    scheduler.add_job(
        sync_all_sources,
        CronTrigger(minute=0, timezone='America/Chicago'),
        id='hourly_sync',
        name='Hourly Event Sync & Publish',
        replace_existing=True
    )
    
    # Auto-publish check: Every hour at :30 minutes (backup)
    scheduler.add_job(
        auto_publish_new_events,
        CronTrigger(minute=30, timezone='America/Chicago'),
        id='hourly_publish',
        name='Hourly Auto-Publish Check',
        replace_existing=True
    )
    
    # Daily cleanup: 2 AM Central Time (removes events before today)
    scheduler.add_job(
        cleanup_old_events,
        CronTrigger(hour=2, minute=0, timezone='America/Chicago'),
        id='daily_cleanup',
        name='Daily Event Cleanup - Keep Today (2 AM CT)',
        replace_existing=True
    )

    # Featured upsell emails: every 5 minutes
    scheduler.add_job(
        send_featured_upsell_emails,
        CronTrigger(minute='*/1', timezone='America/Chicago'),  # TESTING: restore to */5 before Section 6
        id='featured_upsell_emails',
        name='Featured Upsell Email Check (TESTING: every 1 min — restore to */5 before Section 6)',
        replace_existing=True
    )
    
    scheduler.start()
    logger.info("="*80)
    logger.info("🚀 AUTOMATED SCHEDULER STARTED")
    logger.info("="*80)
    logger.info("📅 Schedule:")
    logger.info("  - Hourly Sync: Every hour at :00 (CT)")
    logger.info("  - Hourly Auto-Publish: Every hour at :30 (CT)")
    logger.info("  - Daily Cleanup: 2:00 AM Central Time")
    logger.info("  - Featured Upsell Emails: Every 5 minutes")
    logger.info("="*80)
    logger.info("\n✓ Scheduler is now running in background...")
    logger.info("✓ Events will auto-sync and publish EVERY HOUR")
    logger.info("✓ No manual intervention needed!\n")


def stop_scheduler():
    """Stop the scheduler"""
    if scheduler.running:
        scheduler.shutdown()
        logger.info("⏹ Scheduler stopped")


# For manual trigger (testing)
async def trigger_sync_now():
    """Manually trigger sync (for testing)"""
    logger.info("🔄 MANUAL SYNC TRIGGERED")
    await sync_all_sources()
