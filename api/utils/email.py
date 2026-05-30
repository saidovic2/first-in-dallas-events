import logging
import os

import resend
from jinja2 import Environment, FileSystemLoader, select_autoescape

from config import settings

logger = logging.getLogger(__name__)

_template_dir = os.path.join(os.path.dirname(__file__), "..", "templates", "email")
_env = Environment(
    loader=FileSystemLoader(_template_dir),
    autoescape=select_autoescape(["html"]),
)


def render_template(name: str, **kwargs) -> str:
    return _env.get_template(name).render(**kwargs)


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
