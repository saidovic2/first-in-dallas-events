from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from routes import auth, events, tasks, stats, sync, ticketmaster, featured, scheduler_control, checkout, webhook, submissions
from database import engine, Base

app = FastAPI(
    title="Local Event CMS API",
    description="API for managing and aggregating local events",
    version="1.0.0"
)

# Create database tables on startup
@app.on_event("startup")
async def startup_event():
    Base.metadata.create_all(bind=engine)
    print("✅ Database tables created/verified")

    # Add columns that may not exist in older deployments (idempotent)
    from sqlalchemy import text
    migrations = [
        "ALTER TABLE events ADD COLUMN IF NOT EXISTS organizer_id VARCHAR",
        "ALTER TABLE events ADD COLUMN IF NOT EXISTS organizer_email VARCHAR",
        "CREATE INDEX IF NOT EXISTS ix_events_organizer_id ON events (organizer_id)",
        "ALTER TABLE events ADD COLUMN IF NOT EXISTS upsell_sent_at TIMESTAMPTZ NULL",
        # Backfill: mark pre-existing published submissions as done so the scheduler
        # doesn't blast them with upsell emails on first deploy.
        # Safe to run on every startup — only touches rows where upsell_sent_at IS NULL
        # AND the event is >2 hours old (i.e. well outside the 30-min upsell window).
        """UPDATE events SET upsell_sent_at = NOW()
           WHERE source_type = 'organizer_submission'
             AND status = 'PUBLISHED'
             AND upsell_sent_at IS NULL
             AND created_at < NOW() - INTERVAL '2 hours'""",
    ]
    try:
        with engine.connect() as conn:
            for sql in migrations:
                conn.execute(text(sql))
            conn.commit()
        print("✅ Column migrations applied")
    except Exception as e:
        print(f"⚠️  Column migration warning: {e}")
    
    # Start automated scheduler
    try:
        from scheduler import start_scheduler
        start_scheduler()
        print("✅ Automated scheduler started (2x daily syncs)")
    except Exception as e:
        print(f"⚠️  Scheduler not started: {e}")

# CORS middleware
app.add_middleware(
    CORSMiddleware,
    allow_origins=[
        "http://localhost:3000", 
        "http://localhost:3001",
        "http://first-in-dallas.local",
        "https://first-in-dallas.local",
        "https://hub.firstindallas.com",
        "https://firstindallas.com",
        "https://www.firstindallas.com",
        "https://wonderful-vibrancy-production.up.railway.app",
        "https://events-cms-frontend-production.up.railway.app",
    ],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# Include routers
app.include_router(auth.router, prefix="/api/auth", tags=["Authentication"])
app.include_router(events.router, prefix="/api/events", tags=["Events"])
app.include_router(featured.router, prefix="/api/featured", tags=["Featured Events"])
app.include_router(tasks.router, prefix="/api/tasks", tags=["Tasks"])
app.include_router(stats.router, prefix="/api/stats", tags=["Statistics"])
app.include_router(sync.router, prefix="/api/sync", tags=["Bulk Sync"])
app.include_router(ticketmaster.router, prefix="/api/ticketmaster", tags=["Ticketmaster"])
app.include_router(scheduler_control.router, prefix="/api/scheduler", tags=["Scheduler"])
app.include_router(checkout.router, prefix="/api/checkout", tags=["Checkout"])
app.include_router(webhook.router, prefix="/api/stripe", tags=["Stripe Webhook"])
app.include_router(submissions.router, prefix="/api/submissions", tags=["Submissions"])

@app.get("/")
async def root():
    return {
        "message": "Local Event CMS API",
        "version": "1.0.0",
        "docs": "/docs"
    }

@app.get("/health")
async def health_check():
    return {"status": "healthy"}

@app.on_event("shutdown")
async def shutdown_event():
    try:
        from scheduler import stop_scheduler
        stop_scheduler()
        print("✅ Scheduler stopped")
    except:
        pass
