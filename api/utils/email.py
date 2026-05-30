import logging

import resend

from config import settings

logger = logging.getLogger(__name__)


def send_email(to: str, subject: str, html: str) -> bool:
    """Send a transactional email via Resend. Never raises — returns False on any failure."""
    if not settings.RESEND_API_KEY:
        logger.error("send_email: RESEND_API_KEY not configured — skipping send to %s", to)
        return False
    try:
        resend.api_key = settings.RESEND_API_KEY
        resend.Emails.send({
            "from": settings.RESEND_FROM,
            "to": [to],
            "reply_to": [settings.INTERNAL_ALERT_EMAIL],
            "subject": subject,
            "html": html,
        })
        logger.info("Email sent: to=%s subject=%r", to, subject)
        return True
    except Exception as exc:
        logger.error(
            "Email send failed: to=%s subject=%r error=%s",
            to, subject, exc, exc_info=True,
        )
        return False
