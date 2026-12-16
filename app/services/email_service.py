"""
Wave - Transactional Email Service
Renders Wave-themed Jinja2 HTML/text email templates and sends via async-offloaded SMTP.
"""

import asyncio
from datetime import datetime, timezone
from email.message import EmailMessage
from email.utils import formataddr, formatdate, make_msgid
import logging
from pathlib import Path
import smtplib
import ssl
from typing import Optional, Tuple

from jinja2 import Environment, FileSystemLoader, select_autoescape

from app.config import settings

logger = logging.getLogger(__name__)

_TEMPLATE_DIR = Path(__file__).resolve().parent.parent / "templates" / "emails"

_jinja_env = Environment(
    loader=FileSystemLoader(str(_TEMPLATE_DIR)),
    autoescape=select_autoescape(["html", "xml"]),
    trim_blocks=True,
    lstrip_blocks=True,
)


class EmailDeliveryError(Exception):
    """Raised when transactional email delivery fails or is not configured."""


def mask_email(email: str) -> str:
    """Return a privacy-safe masked representation of an email address for logs."""
    cleaned = (email or "").strip()
    if "@" not in cleaned:
        return "***"
    local, domain = cleaned.split("@", 1)
    if len(local) <= 2:
        masked_local = local[:1] + "*"
    else:
        masked_local = local[:2] + ("*" * min(4, len(local) - 2))
    return f"{masked_local}@{domain}"


def render_verification_otp_email(
    recipient_email: str,
    otp_code: str,
    recipient_name: Optional[str] = None,
    expires_minutes: Optional[int] = None,
) -> Tuple[str, str, str]:
    """Render subject, HTML body, and plain-text body for account verification OTP."""
    ttl_mins = expires_minutes if expires_minutes is not None else settings.otp_expire_minutes
    display_name = (recipient_name or "").strip() or recipient_email.split("@")[0]
    subject = f"{otp_code} is your Wave verification code"
    context = {
        "subject": subject,
        "preheader": f"Your Wave confirmation code is {otp_code} (valid for {ttl_mins} minutes).",
        "recipient_email": recipient_email,
        "recipient_name": display_name,
        "otp_code": otp_code,
        "expires_minutes": ttl_mins,
        "current_year": datetime.now(timezone.utc).year,
    }
    html_body = _jinja_env.get_template("verification_otp.html").render(**context)
    text_body = _jinja_env.get_template("verification_otp.txt").render(**context)
    return subject, html_body, text_body


def render_password_reset_otp_email(
    recipient_email: str,
    otp_code: str,
    recipient_name: Optional[str] = None,
    expires_minutes: Optional[int] = None,
    reset_url: Optional[str] = None,
) -> Tuple[str, str, str]:
    """Render subject, HTML body, and plain-text body for forgot-password OTP."""
    ttl_mins = (
        expires_minutes
        if expires_minutes is not None
        else settings.password_reset_expire_minutes
    )
    display_name = (recipient_name or "").strip() or recipient_email.split("@")[0]
    subject = "Reset your Wave password"
    context = {
        "subject": subject,
        "preheader": f"Use code {otp_code} to reset your Wave password (valid for {ttl_mins} minutes).",
        "recipient_email": recipient_email,
        "recipient_name": display_name,
        "otp_code": otp_code,
        "expires_minutes": ttl_mins,
        "reset_url": (reset_url or "").strip() or None,
        "current_year": datetime.now(timezone.utc).year,
    }
    html_body = _jinja_env.get_template("password_reset_otp.html").render(**context)
    text_body = _jinja_env.get_template("password_reset_otp.txt").render(**context)
    return subject, html_body, text_body


def _build_email_message(
    to_email: str,
    subject: str,
    html_body: str,
    text_body: str,
) -> EmailMessage:
    """Construct an RFC-compliant multipart/alternative email message."""
    sender_email = (settings.email_address or "").strip()
    sender_name = (settings.email_from_name or "Wave").strip() or "Wave"

    msg = EmailMessage()
    msg["Subject"] = subject
    msg["From"] = formataddr((sender_name, sender_email))
    msg["To"] = to_email
    msg["Date"] = formatdate(localtime=False)
    domain = sender_email.split("@", 1)[1] if "@" in sender_email else "wave.local"
    msg["Message-ID"] = make_msgid(domain=domain)
    msg.set_content(text_body, subtype="plain", charset="utf-8")
    msg.add_alternative(html_body, subtype="html", charset="utf-8")
    return msg


def _send_smtp_sync(msg: EmailMessage) -> None:
    """Synchronous SMTP sender executed inside a worker thread."""
    sender_email = (settings.email_address or "").strip()
    sender_password = (settings.email_password or "").strip()
    host = (settings.smtp_host or "smtp.gmail.com").strip()
    port = int(settings.smtp_port or 587)

    if not sender_email or not sender_password:
        raise EmailDeliveryError("Email service is not configured")

    tls_context = ssl.create_default_context()
    if port == 465:
        with smtplib.SMTP_SSL(host, port, timeout=15, context=tls_context) as server:
            server.login(sender_email, sender_password)
            server.send_message(msg)
    else:
        with smtplib.SMTP(host, port, timeout=15) as server:
            server.ehlo()
            server.starttls(context=tls_context)
            server.ehlo()
            server.login(sender_email, sender_password)
            server.send_message(msg)


async def send_email(
    to_email: str,
    subject: str,
    html_body: str,
    text_body: str,
) -> None:
    """Send a multipart email asynchronously without blocking the ASGI event loop."""
    if not settings.email_configured:
        raise EmailDeliveryError("Email service is not configured")

    msg = _build_email_message(
        to_email=to_email,
        subject=subject,
        html_body=html_body,
        text_body=text_body,
    )
    try:
        await asyncio.to_thread(_send_smtp_sync, msg)
        logger.info(f"Email dispatched to {mask_email(to_email)} ({subject})")
    except EmailDeliveryError:
        raise
    except Exception as exc:
        logger.error(f"Failed to send email to {mask_email(to_email)}: {type(exc).__name__}")
        raise EmailDeliveryError("Unable to send email at this time. Please try again shortly.") from exc


async def send_verification_otp_email(
    recipient_email: str,
    otp_code: str,
    recipient_name: Optional[str] = None,
    expires_minutes: Optional[int] = None,
) -> None:
    """Render and send the account-confirmation OTP email."""
    subject, html_body, text_body = render_verification_otp_email(
        recipient_email=recipient_email,
        otp_code=otp_code,
        recipient_name=recipient_name,
        expires_minutes=expires_minutes,
    )
    await send_email(
        to_email=recipient_email,
        subject=subject,
        html_body=html_body,
        text_body=text_body,
    )


async def send_password_reset_otp_email(
    recipient_email: str,
    otp_code: str,
    recipient_name: Optional[str] = None,
    expires_minutes: Optional[int] = None,
    reset_url: Optional[str] = None,
) -> None:
    """Render and send the forgot-password OTP email."""
    subject, html_body, text_body = render_password_reset_otp_email(
        recipient_email=recipient_email,
        otp_code=otp_code,
        recipient_name=recipient_name,
        expires_minutes=expires_minutes,
        reset_url=reset_url,
    )
    await send_email(
        to_email=recipient_email,
        subject=subject,
        html_body=html_body,
        text_body=text_body,
    )
