import threading
import logging
import traceback
import base64
from email.utils import formataddr, parseaddr

from django.core.exceptions import ValidationError as DjangoValidationError
from django.core.mail import send_mail, EmailMultiAlternatives
from django.core.validators import validate_email as django_validate_email
from django.utils.html import escape as _html_escape
from django.conf import settings
from django.contrib.auth.tokens import default_token_generator
from django.utils.http import urlsafe_base64_encode
from django.utils.encoding import force_bytes
from django.urls import reverse
from django.utils import timezone

logger = logging.getLogger(__name__)


# ==============================
# Shared HTML Email Base
# ==============================
def build_html_email(title, body_content):
    safe_title = _html_escape(str(title or "Dooars Granthika"))
    return f"""
<!DOCTYPE html>
<html lang="en">
<head>
    <meta charset="UTF-8" />
    <meta name="viewport" content="width=device-width, initial-scale=1.0"/>
    <title>{safe_title}</title>
    <style>
        /* ── Reset & Base ── */
        *, *::before, *::after {{
            margin: 0;
            padding: 0;
            box-sizing: border-box;
        }}
        body {{
            background-color: #eef1f5;
            font-family: 'Segoe UI', Tahoma, Geneva, Verdana, sans-serif;
            color: #333333;
            padding: 48px 20px;
            -webkit-text-size-adjust: 100%;
            -ms-text-size-adjust: 100%;
        }}

        /* ── Outer Wrapper ── */
        .email-wrapper {{
            max-width: 620px;
            margin: 0 auto;
            background-color: #ffffff;
            border-radius: 16px;
            overflow: hidden;
            box-shadow: 0 8px 40px rgba(0, 0, 0, 0.10), 0 2px 8px rgba(0,0,0,0.06);
        }}

        /* ── Header ── */
        .email-header {{
            background: linear-gradient(135deg, #1e3a5f 0%, #2c3e50 40%, #4a6fa5 100%);
            padding: 44px 48px 40px;
            text-align: center;
            position: relative;
            overflow: hidden;
        }}
        .email-header::before {{
            content: '';
            position: absolute;
            top: -60px;
            right: -60px;
            width: 200px;
            height: 200px;
            background: rgba(255,255,255,0.04);
            border-radius: 50%;
        }}
        .email-header::after {{
            content: '';
            position: absolute;
            bottom: -80px;
            left: -40px;
            width: 240px;
            height: 240px;
            background: rgba(255,255,255,0.03);
            border-radius: 50%;
        }}
        .email-header h1 {{
            color: #ffffff;
            font-size: 28px;
            font-weight: 700;
            letter-spacing: 0.6px;
            text-shadow: 0 1px 4px rgba(0,0,0,0.2);
            position: relative;
            z-index: 1;
        }}
        .email-header p {{
            color: #a8c4e0;
            font-size: 11px;
            margin-top: 8px;
            letter-spacing: 2.5px;
            text-transform: uppercase;
            font-weight: 500;
            position: relative;
            z-index: 1;
        }}
        .header-badge {{
            display: inline-block;
            margin-top: 14px;
            background: rgba(255,255,255,0.12);
            border: 1px solid rgba(255,255,255,0.2);
            border-radius: 20px;
            padding: 4px 14px;
            font-size: 11px;
            color: #c8ddf0;
            letter-spacing: 0.5px;
            position: relative;
            z-index: 1;
        }}

        /* ── Body ── */
        .email-body {{
            padding: 44px 48px;
        }}
        .email-body p {{
            font-size: 15px;
            line-height: 1.75;
            color: #4a4a4a;
            margin-bottom: 18px;
        }}
        .email-body p:last-child {{
            margin-bottom: 0;
        }}

        /* ── Greeting ── */
        .greeting {{
            font-size: 22px !important;
            font-weight: 700;
            color: #1e3a5f !important;
            margin-bottom: 10px !important;
            letter-spacing: -0.3px;
        }}

        /* ── Credential Box ── */
        .credential-box {{
            background: linear-gradient(135deg, #f0f5ff 0%, #e8f0fe 100%);
            border-left: 5px solid #4a6fa5;
            border-radius: 10px;
            padding: 22px 26px;
            margin: 26px 0;
            box-shadow: 0 2px 12px rgba(74, 111, 165, 0.10);
        }}
        .credential-box p {{
            font-size: 14px;
            color: #2c3e50;
            margin-bottom: 12px;
            display: flex;
            align-items: center;
            gap: 8px;
        }}
        .credential-box p:last-child {{
            margin-bottom: 0;
        }}
        .credential-box strong {{
            color: #1e3a5f;
            font-weight: 700;
            min-width: 110px;
            display: inline-block;
        }}
        .credential-box span {{
            font-family: 'Courier New', 'Lucida Console', monospace;
            background-color: #ffffff;
            border: 1px solid #c5d5f0;
            padding: 4px 12px;
            border-radius: 6px;
            font-size: 14px;
            color: #1a3a5c;
            font-weight: 600;
            letter-spacing: 0.3px;
            box-shadow: inset 0 1px 3px rgba(0,0,0,0.06);
            word-break: break-all;
        }}

        /* ── Warning / Info / Danger / Success Boxes ── */
        .warning-box {{
            background: linear-gradient(135deg, #fffbf0 0%, #fff8e1 100%);
            border-left: 5px solid #e5a000;
            border-radius: 10px;
            padding: 16px 22px;
            margin: 22px 0;
            font-size: 14px;
            color: #6b4f00;
            line-height: 1.6;
            box-shadow: 0 2px 8px rgba(229, 160, 0, 0.10);
        }}
        .warning-box strong {{
            font-weight: 700;
            color: #5a4000;
        }}

        .danger-box {{
            background: linear-gradient(135deg, #fff5f5 0%, #fee8e8 100%);
            border-left: 5px solid #e53e3e;
            border-radius: 10px;
            padding: 16px 22px;
            margin: 22px 0;
            font-size: 14px;
            color: #742a2a;
            line-height: 1.6;
            box-shadow: 0 2px 8px rgba(229, 62, 62, 0.10);
        }}
        .danger-box strong {{
            font-weight: 700;
            color: #63171b;
        }}

        .success-box {{
            background: linear-gradient(135deg, #f0faf5 0%, #e6f7ee 100%);
            border-left: 5px solid #38a169;
            border-radius: 10px;
            padding: 16px 22px;
            margin: 22px 0;
            font-size: 14px;
            color: #1d4731;
            line-height: 1.6;
            box-shadow: 0 2px 8px rgba(56, 161, 105, 0.10);
        }}
        .success-box strong {{
            font-weight: 700;
            color: #1a3d2b;
        }}

        /* ── CTA Button ── */
        .btn-container {{
            text-align: center;
            margin: 36px 0 28px;
        }}
        .btn {{
            display: inline-block;
            background: linear-gradient(135deg, #4a6fa5, #2c3e50);
            color: #ffffff !important;
            text-decoration: none;
            padding: 15px 42px;
            border-radius: 50px;
            font-size: 15px;
            font-weight: 700;
            letter-spacing: 0.5px;
            box-shadow: 0 6px 20px rgba(44, 62, 80, 0.30), 0 2px 6px rgba(74, 111, 165, 0.25);
        }}
        .fallback-link {{
            font-size: 12px;
            color: #999;
            word-break: break-all;
            text-align: center;
            margin-top: 14px;
        }}
        .fallback-link a {{
            color: #4a6fa5;
            text-decoration: underline;
        }}

        /* ── Divider ── */
        .divider {{
            border: none;
            border-top: 1px solid #e8edf2;
            margin: 32px 0;
        }}

        /* ── Stats / Info Strip ── */
        .info-strip {{
            display: flex;
            gap: 12px;
            margin: 24px 0;
        }}
        .info-strip-item {{
            flex: 1;
            background: #f7f9fc;
            border: 1px solid #e2e8f0;
            border-radius: 10px;
            padding: 14px 16px;
            text-align: center;
        }}
        .info-strip-item .info-label {{
            font-size: 11px;
            color: #888;
            text-transform: uppercase;
            letter-spacing: 1px;
            margin-bottom: 4px;
        }}
        .info-strip-item .info-value {{
            font-size: 15px;
            font-weight: 700;
            color: #2c3e50;
        }}

        /* ── Footer ── */
        .email-footer {{
            background: linear-gradient(180deg, #f4f7fb 0%, #eef1f5 100%);
            padding: 28px 48px;
            text-align: center;
            border-top: 1px solid #e2e8f0;
        }}
        .email-footer p {{
            font-size: 12px;
            color: #9aa5b4;
            line-height: 1.8;
        }}
        .email-footer a {{
            color: #4a6fa5;
            text-decoration: none;
            font-weight: 500;
        }}
        .email-footer a:hover {{
            text-decoration: underline;
        }}
        .footer-logo {{
            font-size: 14px;
            font-weight: 700;
            color: #4a6fa5;
            margin-bottom: 8px;
            letter-spacing: 0.3px;
        }}

        /* ── Utilities ── */
        .highlight {{
            color: #4a6fa5;
            font-weight: 700;
        }}
        .muted {{
            color: #888;
            font-size: 13px;
        }}

        /* ── Responsive ── */
        @media only screen and (max-width: 640px) {{
            body {{
                padding: 20px 12px;
            }}
            .email-header {{
                padding: 32px 28px;
            }}
            .email-header h1 {{
                font-size: 22px;
            }}
            .email-body {{
                padding: 32px 28px;
            }}
            .email-footer {{
                padding: 22px 28px;
            }}
            .credential-box {{
                padding: 18px 18px;
            }}
            .credential-box p {{
                flex-direction: column;
                align-items: flex-start;
                gap: 4px;
            }}
            .btn {{
                padding: 14px 32px;
                font-size: 14px;
                display: block;
                width: 100%;
                text-align: center;
            }}
            .info-strip {{
                flex-direction: column;
            }}
        }}
    </style>
</head>
<body>
    <div class="email-wrapper">
        <div class="email-header">
            <h1>Dooars Granthika</h1>
            <p>Library Management System</p>
        </div>
        <div class="email-body">
            {body_content}
        </div>
        <div class="email-footer">
            <div class="footer-logo">Dooars Granthika</div>
            <p>
                &copy; {timezone.now().year} Dooars Granthika. All rights reserved.<br/>
                This is a transactional notification for your Dooars Granthika account.<br/>
                Need help? Contact <a href="mailto:{getattr(settings, 'DEFAULT_FROM_EMAIL', 'dooarsprajukti@gmail.com')}">{getattr(settings, 'DEFAULT_FROM_EMAIL', 'dooarsprajukti@gmail.com')}</a>
            </p>
        </div>
    </div>
</body>
</html>
"""


_BLOCKED_SMTP_DOMAINS = {"example.com", "example.org", "example.net", "test.com", "invalid", "localhost"}


def is_deliverable_recipient(recipient):
    """
    Validate email syntax and block obvious dummy/reserved domains when using
    live SMTP backends. Does NOT do fragile A/AAAA DNS lookups (MX-only
    domains and transient resolver failures caused false rejections).
    """
    clean = (recipient or "").strip()
    if not clean:
        return False
    try:
        django_validate_email(clean)
    except DjangoValidationError:
        return False

    backend = str(getattr(settings, "EMAIL_BACKEND", "")).lower()
    if "smtp" in backend:
        domain = clean.rsplit("@", 1)[-1].lower()
        if domain in _BLOCKED_SMTP_DOMAINS or domain.endswith((".invalid", ".local", ".localhost", ".test")):
            return False
    return True


def _get_formatted_sender():
    """
    Ensure From header has a clean display name and aligns with EMAIL_HOST_USER
    so SPF/DMARC checks do not flag a domain mismatch.
    """
    raw_default = str(getattr(settings, "DEFAULT_FROM_EMAIL", "") or "")
    host_user = str(getattr(settings, "EMAIL_HOST_USER", "") or "").strip()
    disp, addr = parseaddr(raw_default)
    sender_addr = addr or host_user or "noreply@dooarsgranthika.local"
    if host_user and "@" in host_user and sender_addr.lower() != host_user.lower():
        # Align From address with authenticated SMTP user to prevent DMARC/SPF spam flagging
        sender_addr = host_user
    display_name = disp or "Dooars Granthika"
    return formataddr((display_name, sender_addr)), sender_addr


# ==============================
# Basic Email Sender Function
# ==============================
def _send_email_task(subject, plain_message, html_message, recipient, attachments=None):
    """Internal: send a multipart email and return True on success, False on failure."""

    if not is_deliverable_recipient(recipient):
        logger.warning("Skipping email send — invalid or undeliverable recipient: %s", recipient)
        return False

    from_header, reply_addr = _get_formatted_sender()

    logger.info("=== EMAIL SEND ===")
    logger.info("EMAIL_BACKEND     : %s", getattr(settings, "EMAIL_BACKEND", "NOT SET"))
    logger.info("EMAIL_HOST        : %s", getattr(settings, "EMAIL_HOST", "NOT SET"))
    logger.info("FROM              : %s", from_header)
    logger.info("TO                : %s", recipient)
    logger.info("SUBJECT           : %s", subject)
    logger.info("==================")

    try:
        email = EmailMultiAlternatives(
            subject=subject,
            body=(plain_message or "").strip(),
            from_email=from_header,
            to=[recipient],
            reply_to=[reply_addr] if "@" in reply_addr else None,
            headers={
                "X-Auto-Response-Suppress": "OOF, AutoReply",
                "Auto-Submitted": "auto-generated",
            },
        )
        if html_message:
            email.attach_alternative(html_message, "text/html")
        if attachments:
            for att_name, att_bytes, att_mime in attachments:
                email.attach(att_name, att_bytes, att_mime)
        import smtplib
        import time

        last_exc = None
        sent_count = 0
        for attempt in range(2):
            try:
                sent_count = email.send(fail_silently=False)
                break
            except (smtplib.SMTPServerDisconnected, TimeoutError, OSError) as net_exc:
                last_exc = net_exc
                if attempt == 0:
                    logger.warning(
                        "Transient SMTP error sending to %s (%s); retrying with fresh connection...",
                        recipient,
                        net_exc,
                    )
                    email.connection = None
                    time.sleep(1.0)
                    continue
                raise
        if last_exc and not sent_count:
            raise last_exc
        if not sent_count:
            logger.error("Email backend returned 0 messages sent to %s", recipient)
            return False
        logger.info("Email sent successfully to %s", recipient)
        return True
    except Exception as e:
        logger.error("Email sending failed to %s | Error: %s", recipient, e)
        logger.error(traceback.format_exc())
        return False


def send_basic_email_sync(subject, plain_message, html_message, recipient):
    """Send an email synchronously and return the real delivery result (used for OTPs)."""
    if not is_deliverable_recipient(recipient):
        logger.warning("send_basic_email_sync() rejected invalid/undeliverable recipient=%s", recipient)
        return False
    return _send_email_task(subject, plain_message, html_message, recipient)


def send_email_with_attachments(subject, plain_message, html_message, recipient, attachments=None):
    """Validate recipient and dispatch an email with binary attachments in a background thread."""
    if not is_deliverable_recipient(recipient):
        logger.warning("send_email_with_attachments() rejected invalid/undeliverable recipient=%s", recipient)
        return False
    thread = threading.Thread(
        target=_send_email_task,
        args=(subject, plain_message, html_message, recipient, attachments or []),
        daemon=False,
    )
    thread.start()
    return True



def send_email_with_attachments_sync(
    subject,
    plain_message,
    html_message,
    recipient,
    attachments=None,
):
    """Send an attachment email synchronously and return the real backend result."""
    if not is_deliverable_recipient(recipient):
        logger.warning(
            "send_email_with_attachments_sync() rejected recipient=%s",
            recipient,
        )
        return False
    return _send_email_task(
        subject,
        plain_message,
        html_message,
        recipient,
        attachments=attachments or [],
    )


def send_basic_email(subject, plain_message, html_message, recipient):
    """Validate recipient and dispatch non-critical email in a background thread."""
    if not is_deliverable_recipient(recipient):
        logger.warning("send_basic_email() rejected invalid/undeliverable recipient=%s", recipient)
        return False
    logger.info("send_basic_email() called → recipient=%s subject=%s", recipient, subject)
    thread = threading.Thread(
        target=_send_email_task,
        args=(subject, plain_message, html_message, recipient),
        daemon=False,   # FIX: daemon=True caused threads to be killed on Render
    )
    thread.start()
    return True


def _deliver_email_delivery(delivery_id):
    """Claim one persisted outbox row, send it, and persist its final state."""
    from datetime import timedelta
    from django.db import close_old_connections, transaction
    from .models import EmailDelivery

    close_old_connections()
    try:
        with transaction.atomic():
            delivery = EmailDelivery.objects.select_for_update().get(pk=delivery_id)
            if delivery.status == EmailDelivery.STATUS_SENT or delivery.attempt_count >= delivery.max_attempts:
                return False
            delivery.status = EmailDelivery.STATUS_SENDING
            delivery.attempt_count += 1
            delivery.last_error = ""
            delivery.save(update_fields=["status", "attempt_count", "last_error", "updated_at"])
            payload = {
                "subject": delivery.subject,
                "plain_message": delivery.plain_message,
                "html_message": delivery.html_message,
                "recipient": delivery.recipient,
                "attachments": [
                    (item["filename"], base64.b64decode(item["content"]), item["mime_type"])
                    for item in delivery.attachments
                ],
            }

        sent = _send_email_task(**payload)
        with transaction.atomic():
            delivery = EmailDelivery.objects.select_for_update().get(pk=delivery_id)
            now = timezone.now()
            if sent:
                delivery.status = EmailDelivery.STATUS_SENT
                delivery.sent_at = now
                delivery.next_retry_at = None
                delivery.last_error = ""
            else:
                delivery.status = EmailDelivery.STATUS_FAILED
                delivery.last_error = "Email backend reported a delivery failure; see application logs for details."
                delay_minutes = min(1440, 5 * (2 ** max(0, delivery.attempt_count - 1)))
                delivery.next_retry_at = now + timedelta(minutes=delay_minutes) if delivery.attempt_count < delivery.max_attempts else None
            delivery.save(update_fields=["status", "sent_at", "next_retry_at", "last_error", "updated_at"])
        return sent
    except Exception:
        logger.exception("Tracked email delivery failed for outbox row %s", delivery_id)
        try:
            EmailDelivery.objects.filter(pk=delivery_id).update(
                status=EmailDelivery.STATUS_FAILED,
                last_error="Unexpected email worker failure; see application logs.",
                next_retry_at=timezone.now() + timedelta(minutes=5),
                updated_at=timezone.now(),
            )
        except Exception:
            logger.exception("Could not persist tracked email failure for row %s", delivery_id)
        return False
    finally:
        close_old_connections()


def send_tracked_email(subject, plain_message, html_message, recipient, *, template_key, attachments=None, dedupe_key=None):
    """Persist an email and asynchronously deliver it with retry metadata."""
    from django.db import transaction
    from .models import EmailDelivery

    attachment_payload = [
        {
            "filename": name,
            "mime_type": mime,
            "content": base64.b64encode(content).decode("ascii"),
        }
        for name, content, mime in (attachments or [])
    ]
    defaults = {
        "template_key": template_key[:80],
        "recipient": (recipient or "").strip().lower(),
        "subject": subject[:255],
        "plain_message": plain_message or "",
        "html_message": html_message or "",
        "attachments": attachment_payload,
    }
    if dedupe_key:
        delivery, created = EmailDelivery.objects.get_or_create(
            dedupe_key=dedupe_key[:160], defaults=defaults
        )
        if not created:
            return delivery
    else:
        delivery = EmailDelivery.objects.create(**defaults)

    def start_delivery(pk=delivery.pk):
        thread = threading.Thread(target=_deliver_email_delivery, args=(pk,), daemon=False)
        thread.start()

    transaction.on_commit(start_delivery)
    return delivery


def retry_due_email_deliveries(limit=100):
    """Retry failed deliveries whose exponential backoff has elapsed."""
    from django.db.models import F, Q
    from .models import EmailDelivery

    now = timezone.now()
    ids = list(
        EmailDelivery.objects.filter(
            status=EmailDelivery.STATUS_FAILED,
            attempt_count__lt=F("max_attempts"),
        ).filter(Q(next_retry_at__isnull=True) | Q(next_retry_at__lte=now))
        .order_by("created_at")
        .values_list("pk", flat=True)[:max(1, min(int(limit), 1000))]
    )
    return sum(1 for delivery_id in ids if _deliver_email_delivery(delivery_id))


def _send_tracked_member_notice(member, *, template_key, subject, heading, detail, link_url="", dedupe_key=None):
    recipient = getattr(member, "email", "")
    if not recipient:
        return False
    safe_name = _html_escape(getattr(member, "full_name", "Member"))
    safe_detail = _html_escape(detail)
    button = (
        f'<p style="margin-top:20px"><a href="{_html_escape(link_url)}" '
        'style="display:inline-block;padding:11px 18px;background:#2563eb;color:#fff;text-decoration:none;border-radius:7px">Open Portal</a></p>'
        if link_url else ""
    )
    html = build_html_email(heading, f"<p>Hello {safe_name},</p><p>{safe_detail}</p>{button}")
    plain = f"Hello {getattr(member, 'full_name', 'Member')},\n\n{detail}"
    return send_tracked_email(subject, plain, html, recipient, template_key=template_key, dedupe_key=dedupe_key)


def send_book_request_email(member, book_request, event, *, detail="", link_url=""):
    event_text = {
        "submitted": "Your book request was submitted and is waiting for librarian review.",
        "approved": "Your book request has been approved.",
        "ordered": "Your requested book has been ordered or added to the library collection.",
        "added": "Good news! Your requested book has been added to the library collection and is now available.",
        "rejected": "Your book request was rejected.",
        "cancelled": "Your book request was cancelled.",
    }.get(event, "Your book request status has changed.")
    note = f" {detail}" if detail and event == "added" else (f" Librarian note: {detail}" if detail else "")
    subject_label = "available in library" if event == "added" else event
    heading_label = "Added to Library" if event == "added" else event.title()
    return _send_tracked_member_notice(
        member,
        template_key=f"book_request_{event}",
        subject=f"Book request {subject_label}: {book_request.title}",
        heading=f"Book Request {heading_label}",
        detail=f"{event_text} Title: {book_request.title}.{note}",
        link_url=link_url or reverse("portal:book_requests"),
        dedupe_key=f"book-request:{book_request.pk}:{event}",
    )


def send_clearance_request_email(member, clearance_request, event, *, detail=""):
    event_text = {
        "submitted": "Your clearance request has been submitted for librarian review.",
        "approved": "Your clearance request was approved. Your certificate is available in the portal.",
        "rejected": "Your clearance request was rejected.",
        "cancelled": "Your clearance request was cancelled.",
        "auto_cancelled": "Your clearance request was cancelled because a new blocking library issue was recorded.",
    }.get(event, "Your clearance request status has changed.")
    note = f" Reason: {detail}" if detail else ""
    return _send_tracked_member_notice(
        member,
        template_key=f"clearance_{event}",
        subject=f"Library clearance request {event.replace('_', ' ')}",
        heading=f"Clearance Request {event.replace('_', ' ').title()}",
        detail=f"{event_text}{note}",
        link_url=reverse("portal:clearance_request"),
        dedupe_key=f"clearance:{clearance_request.pk}:{event}",
    )


def send_clearance_auto_cancelled_email(member, reason):
    return _send_tracked_member_notice(
        member,
        template_key="clearance_auto_cancelled",
        subject="Clearance request cancelled after a new library issue",
        heading="Clearance Request Cancelled",
        detail=f"A new blocking issue was recorded, so your pending clearance request was cancelled. {reason}",
        link_url=reverse("portal:clearance_request"),
    )


def send_prebooking_confirmation_email(prebooking, portal_url=""):
    member = getattr(prebooking, "member", None)
    book = getattr(prebooking, "book", None)
    library = getattr(prebooking, "library", None)
    if not member or not book or not library:
        return False
    return _send_tracked_member_notice(
        member,
        template_key="prebooking_confirmation",
        subject=f"Pre-booking confirmed: {book.title}",
        heading="Pre-booking Confirmed",
        detail=f'Your request for "{book.title}" at {library.library_name} is confirmed. We will email you when a copy is ready.',
        link_url=portal_url,
        dedupe_key=f"prebooking:{prebooking.pk}:confirmed",
    )


def send_prebooking_cancelled_email(prebooking):
    member = getattr(prebooking, "member", None)
    book = getattr(prebooking, "book", None)
    library = getattr(prebooking, "library", None)
    if not member or not book or not library:
        return False
    return _send_tracked_member_notice(
        member,
        template_key="prebooking_cancelled",
        subject=f"Pre-booking cancelled: {book.title}",
        heading="Pre-booking Cancelled",
        detail=f'Your pre-booking for "{book.title}" at {library.library_name} was cancelled.',
        link_url=reverse("portal:student_prebookings") if member.role == "student" else (reverse("portal:teacher_prebookings") if member.role == "teacher" else reverse("portal:member_prebookings")),
        dedupe_key=f"prebooking:{prebooking.pk}:cancelled",
    )


def send_payment_receipt_email(payment):
    fine = getattr(payment, "fine", None)
    transaction = getattr(fine, "transaction", None) if fine else None
    member = getattr(transaction, "member", None) if transaction else None
    library = getattr(payment, "library", None)
    if member is None or library is None or not getattr(member, "email", ""):
        return False
    try:
        from finance.receipt_pdf import build_payment_receipt_pdf
        receipt_no = payment.receipt_number or payment.gateway_payment_id or f"DG-RCT-{payment.pk:08d}"
        pdf = build_payment_receipt_pdf(payment=payment, library=library, fines=[fine] if fine else [])
    except Exception:
        logger.exception("Could not build receipt PDF for payment %s", getattr(payment, "pk", None))
        return False
    subject = f"Payment receipt {receipt_no} â€” {library.library_name}"
    plain = f"Hello {member.full_name},\n\nYour payment of ₹{payment.amount} was received. Receipt number: {receipt_no}. The PDF receipt is attached."
    html = build_html_email("Payment Receipt", f"<p>Hello {_html_escape(member.full_name)},</p><p>Your payment of ₹{_html_escape(payment.amount)} was received.</p><p>Receipt number: <strong>{_html_escape(receipt_no)}</strong>. Your PDF receipt is attached.</p>")
    return send_tracked_email(
        subject, plain, html, member.email,
        template_key="payment_receipt",
        attachments=[(f"receipt_{receipt_no}.pdf", pdf, "application/pdf")],
        dedupe_key=f"payment-receipt:{payment.pk}",
    )


def send_password_change_confirmation_email(user, *, context_label="Dooars Granthika"):
    recipient = getattr(user, "email", "")
    if not recipient:
        return False
    name = getattr(user, "get_full_name", lambda: "")() or getattr(user, "username", "User")
    safe_name = _html_escape(name)
    html = build_html_email("Password Changed", f"<p>Hello {safe_name},</p><p>The password for your { _html_escape(context_label) } account was changed successfully.</p><p>If you did not make this change, contact your library administrator immediately.</p>")
    plain = f"Hello {name},\n\nThe password for your {context_label} account was changed successfully. If you did not make this change, contact your library administrator immediately."
    return send_tracked_email("Password changed successfully", plain, html, recipient, template_key="password_change_confirmation")


def send_admin_activity_notification_email(library, *, subject, message):
    admin = getattr(library, "user", None)
    recipient = getattr(admin, "email", "")
    if not recipient:
        return False
    html = build_html_email(subject, f"<p>{_html_escape(message)}</p>")
    return send_tracked_email(subject, message, html, recipient, template_key="admin_activity_notification")


def send_membership_renewal_approved_email(member, renewal):
    expiry = member.membership_expires_at.strftime("%d %b %Y") if member.membership_expires_at else "N/A"
    return _send_tracked_member_notice(
        member,
        template_key="membership_renewal_approved",
        subject="Your library membership has been renewed",
        heading="Membership Renewed",
        detail=f"Your membership was renewed for {renewal.billing_months} month(s). It is valid until {expiry}. Your Member ID remains {member.member_id}.",
        link_url=reverse("portal:member_dashboard"),
        dedupe_key=f"membership-renewal:{renewal.pk}:approved",
    )


def send_member_status_change_email(member, old_status, new_status, *, reason=""):
    note = f" Reason: {reason}" if reason else ""
    return _send_tracked_member_notice(
        member,
        template_key="membership_status_change",
        subject=f"Library membership status: {new_status}",
        heading="Membership Status Changed",
        detail=f"Your library membership status changed from {old_status} to {new_status}.{note}",
        dedupe_key=f"member-status:{member.pk}:{new_status}:{timezone.now().date().isoformat()}",
    )


# ==============================
# 1️⃣ Account Credentials Email
# ==============================
def send_account_credentials(email, password, Username, library_code=""):
    subject = "Registration Confirmed — Your Library Account Details | Dooars Granthika"

    code_line = f"\nInstitutional / Library Code: {library_code}" if library_code else ""
    plain_message = f"""
Welcome to Dooars Granthika!
Your library account has been created successfully.{code_line}
Login User ID: {Username}
Registered Email: {email}

Sign in anytime using your Login User ID ({Username}) with Email OTP verification (no password needed).
"""

    safe_code = _html_escape(str(library_code))
    safe_user = _html_escape(str(Username))
    safe_email = _html_escape(str(email))
    code_html = (
        f'<p><strong>Institutional / Library Code:</strong> <span>{safe_code}</span></p>'
        if library_code else ""
    )
    body_content = f"""
        <p class="greeting">Welcome aboard! 🎉</p>
        <p>Your account at <span class="highlight">Dooars Granthika</span> has been created successfully. Use your Login User ID below with Email OTP to sign in:</p>

        <div class="credential-box">
            {code_html}
            <p><strong>Login User ID:</strong> <span>{safe_user}</span></p>
            <p><strong>Registered Email:</strong> <span>{safe_email}</span></p>
        </div>

        <div class="success-box">
            🔐 <strong>Passwordless OTP Login:</strong> Enter your Login User ID (<strong>{safe_user}</strong>) on the Admin or Sign In page to receive a 6-digit verification OTP.
        </div>

        <hr class="divider"/>

        <p>Once logged in, you'll have access to our full library catalogue, borrowing history, and member resources.</p>
        <p>Happy reading and enjoy exploring our collection! 📖</p>
    """

    html_message = build_html_email("Library Account Details", body_content)
    return send_basic_email(subject, plain_message, html_message, email)


# ==============================
# 2️⃣ Welcome Email
# ==============================
def send_welcome_email(user):
    subject = "Welcome to Dooars Granthika"
    safe_user = _html_escape(str(user.username))

    plain_message = f"""
Hello {user.username},
Welcome to Dooars Granthika Library System.
We are happy to have you with us.
Happy Reading!
"""

    body_content = f"""
        <p class="greeting">Hello, {safe_user}! 👋</p>
        <p>Welcome to the <span class="highlight">Dooars Granthika Library System</span>. We're thrilled to have you as a member!</p>

        <div class="success-box">
            ✅ Your membership is now <strong>active</strong>. You have full access to our library collection and services.
        </div>

        <hr class="divider"/>

        <p>You can now browse our growing catalogue of books and resources, manage your borrowing history, and take advantage of all member benefits.</p>

        <p>If you ever have questions or need assistance, our library team is always happy to help.</p>

        <p style="margin-top: 24px; font-size: 18px;">Happy Reading! 🌟</p>
    """

    html_message = build_html_email("Welcome", body_content)
    return send_basic_email(subject, plain_message, html_message, user.email)


# ==============================
# 3️⃣ Password Reset Email
# ==============================
def send_password_reset_email(user, new_password, lib_name, username):
    subject = "Your New Password - Dooars Granthika"
    safe_lib = _html_escape(str(lib_name))
    safe_user = _html_escape(str(username))
    safe_pw = _html_escape(str(new_password))

    plain_message = f"""
Hello {lib_name},

Your password has been reset successfully.

Your username is: {username}
Your new temporary password is: {new_password}

Please log in and change your password immediately.

If you did not request this, please contact support.
"""

    body_content = f"""
        <p class="greeting">Password Reset</p>
        <p>Hello <span class="highlight">{safe_lib}</span>, your password has been reset successfully. Use the temporary password below to log in:</p>

        <div class="credential-box">
            <p><strong>Username:</strong> <span>{safe_user}</span></p>
            <p><strong>New Password:</strong> <span>{safe_pw}</span></p>
        </div>

        <div class="warning-box">
            ⚠️ <strong>Action Required:</strong> Please log in using this password and change it immediately for security reasons.
        </div>

        <div class="danger-box">
            🛡️ <strong>Didn't request this?</strong> If you did not initiate a password reset, please contact our support team immediately as your account may be at risk.
        </div>
    """

    html_message = build_html_email("Password Reset", body_content)
    return send_basic_email(subject, plain_message, html_message, user.email)


def send_password_reset_link_email(user, reset_url, lib_name):
    from django.utils.html import escape
    subject = "Reset Your Password - Dooars Granthika"
    safe_lib = escape(lib_name)
    safe_user = escape(user.username)
    safe_url = escape(reset_url)

    plain_message = (
        f"Hello {lib_name},\n\n"
        f"We received a request to reset the password for your account ({user.username}).\n"
        f"Click the link below to set a new password:\n\n{reset_url}\n\n"
        f"If you did not request this, you can safely ignore this email."
    )

    body_content = f"""
        <p class="greeting">Password Reset Request</p>
        <p>Hello <span class="highlight">{safe_lib}</span>, click the button below to choose a new password for <strong>{safe_user}</strong>:</p>

        <p style="margin: 24px 0;">
            <a href="{safe_url}" style="display:inline-block;padding:12px 24px;background:#2563eb;color:#ffffff;text-decoration:none;border-radius:8px;font-weight:600;">
                Reset Password
            </a>
        </p>

        <div class="warning-box">
            If the button does not work, copy and paste this link into your browser:<br/>
            <span style="word-break:break-all;">{safe_url}</span>
        </div>

        <div class="danger-box">
            If you did not request a password reset, please ignore this email — your password will remain unchanged.
        </div>
    """

    html_message = build_html_email("Reset Password", body_content)
    return send_basic_email(subject, plain_message, html_message, user.email)


# ==============================
# 4️⃣ Member Registration Confirmation Email
# ==============================
def send_member_confirmation_email(member):
    subject = "Membership Confirmed – Your Member ID | Dooars Granthika"

    plain_message = f"""
Hello {member.full_name},

Congratulations! Your membership at Dooars Granthika has been confirmed.

Your Member ID: {member.member_id}
Registered On:  {member.created_at.strftime('%d %b %Y') if member.created_at else 'N/A'}

Please keep your Member ID safe — you will need it for borrowing books,
visiting the library, and any future correspondence.

Happy Reading!
Dooars Granthika
"""

    safe_full = _html_escape(str(member.full_name))
    safe_mid = _html_escape(str(member.member_id))
    safe_role = _html_escape(str(member.get_role_display()))
    safe_phone = _html_escape(str(member.phone)) if getattr(member, 'phone', None) else ''
    phone_row = (
        f'<p><strong>Phone:</strong> <span>{safe_phone}</span></p>'
        if safe_phone else ''
    )

    body_content = f"""
        <p class="greeting">Membership Confirmed! 🎊</p>
        <p>Hello <span class="highlight">{safe_full}</span>, congratulations! Your membership at <span class="highlight">Dooars Granthika Library</span> has been officially confirmed.</p>

        <div class="credential-box">
            <p><strong>Member ID:</strong> <span>{safe_mid}</span></p>
            <p><strong>Full Name:</strong> <span>{safe_full}</span></p>
            <p><strong>Registered On:</strong> <span>{member.created_at.strftime('%d %b %Y') if member.created_at else 'N/A'}</span></p>
            {phone_row}
        </div>

        <div class="success-box">
            ✅ Your membership is now <strong>active</strong>. Please keep your <strong>Member ID</strong> safe — you will need it for borrowing books, library visits, and all future correspondence.
        </div>

        <div class="info-strip">
            <div class="info-strip-item">
                <div class="info-label">Member ID</div>
                <div class="info-value">{safe_mid}</div>
            </div>
            <div class="info-strip-item">
                <div class="info-label">Status</div>
                <div class="info-value" style="color: #38a169;">Active ✓</div>
            </div>
            <div class="info-strip-item">
                <div class="info-label">Role</div>
                <div class="info-value" style="font-size:13px;">{safe_role}</div>
            </div>
        </div>

        <hr class="divider"/>

        <p>You can now borrow books from our catalogue, track your borrowing history, and access all member benefits. Simply quote your <span class="highlight">Member ID</span> at the library counter or when contacting us.</p>
        <p style="margin-top: 24px; font-size: 18px;">Welcome to the family — Happy Reading! 📚</p>
    """

    html_message = build_html_email("Membership Confirmation", body_content)
    return send_basic_email(subject, plain_message, html_message, member.email)


# ==============================
# 5️⃣ Member Reactivation Email
# ==============================
def send_member_reactivation_email(member):
    subject = "Your Library Membership Has Been Reactivated | Dooars Granthika"

    plain_message = f"""
Hello {member.full_name},

Great news! Your membership at Dooars Granthika has been reactivated.

Member ID: {member.member_id}
Status: Active

You now have full access to borrow books and use all library services again.

Happy Reading!
Dooars Granthika
"""

    safe_full = _html_escape(str(member.full_name))
    safe_mid = _html_escape(str(member.member_id))
    safe_role = _html_escape(str(member.get_role_display()))
    safe_phone = _html_escape(str(member.phone)) if getattr(member, 'phone', None) else ''
    phone_row = (
        f'<p><strong>Phone:</strong> <span>{safe_phone}</span></p>'
        if safe_phone else ''
    )

    body_content = f"""
        <p class="greeting">Welcome Back! 🎉</p>
        <p>Hello <span class="highlight">{safe_full}</span>, your membership at <span class="highlight">Dooars Granthika Library</span> has been successfully reactivated.</p>

        <div class="credential-box">
            <p><strong>Member ID:</strong> <span>{safe_mid}</span></p>
            <p><strong>Full Name:</strong> <span>{safe_full}</span></p>
            {phone_row}
        </div>

        <div class="success-box">
            ✅ Your account is now <strong>active</strong> again. You have full access to borrow books and use all library services.
        </div>

        <div class="info-strip">
            <div class="info-strip-item">
                <div class="info-label">Member ID</div>
                <div class="info-value">{safe_mid}</div>
            </div>
            <div class="info-strip-item">
                <div class="info-label">Status</div>
                <div class="info-value" style="color: #38a169;">Active ✓</div>
            </div>
            <div class="info-strip-item">
                <div class="info-label">Role</div>
                <div class="info-value" style="font-size:13px;">{safe_role}</div>
            </div>
        </div>

        <hr class="divider"/>

        <p>If you did not expect this reactivation or have any concerns, please contact our library team immediately.</p>
        <p style="margin-top: 24px; font-size: 18px;">Happy Reading! 📖</p>
    """

    html_message = build_html_email("Membership Reactivated", body_content)
    return send_basic_email(subject, plain_message, html_message, member.email)


# ==============================
# 6️⃣ Clearance Confirmed Email
# ==============================
def send_clearance_confirmation_email(member):
    subject = "Library Clearance Confirmed | Dooars Granthika"

    clearance_date_str = (
        member.clearance_date.strftime('%d %b %Y')
        if member.clearance_date else 'N/A'
    )
    cleared_by_name = 'Library Administration'
    if member.cleared_by:
        cleared_by_name = member.cleared_by.get_full_name() or member.cleared_by.username

    dept_name = member.department.name if member.department else 'N/A'

    plain_message = f"""
Hello {member.full_name},

Your library clearance has been confirmed at Dooars Granthika.

Member ID     : {member.member_id}
Department    : {dept_name}
Clearance Date: {clearance_date_str}
Cleared By    : {cleared_by_name}

You have no outstanding books or dues. You may collect your clearance
certificate from the library if required.

Dooars Granthika
"""

    safe_full = _html_escape(str(member.full_name))
    safe_mid = _html_escape(str(member.member_id))
    safe_dept = _html_escape(str(dept_name))
    safe_cleared = _html_escape(str(cleared_by_name))
    body_content = f"""
        <p class="greeting">Clearance Confirmed! ✅</p>
        <p>Hello <span class="highlight">{safe_full}</span>, we are pleased to confirm that your library clearance at <span class="highlight">Dooars Granthika</span> has been completed successfully.</p>

        <div class="credential-box">
            <p><strong>Member ID:</strong> <span>{safe_mid}</span></p>
            <p><strong>Full Name:</strong> <span>{safe_full}</span></p>
            <p><strong>Department:</strong> <span>{safe_dept}</span></p>
            <p><strong>Clearance Date:</strong> <span>{clearance_date_str}</span></p>
            <p><strong>Cleared By:</strong> <span>{safe_cleared}</span></p>
        </div>

        <div class="success-box">
            ✅ You have <strong>no outstanding books, fines, or dues</strong>. Your library record is fully clear.
        </div>

        <div class="info-strip">
            <div class="info-strip-item">
                <div class="info-label">Books Pending</div>
                <div class="info-value" style="color: #38a169;">0</div>
            </div>
            <div class="info-strip-item">
                <div class="info-label">Fines Due</div>
                <div class="info-value" style="color: #38a169;">₹0</div>
            </div>
            <div class="info-strip-item">
                <div class="info-label">Clearance</div>
                <div class="info-value" style="color: #38a169;">Cleared ✓</div>
            </div>
        </div>

        <hr class="divider"/>

        <p>You may visit the library to collect your official <strong>Clearance Certificate</strong> if required for institutional purposes.</p>
        <p>Thank you for being a valued member of Dooars Granthika Library. We wish you all the best!</p>
    """

    html_message = build_html_email("Library Clearance Confirmed", body_content)
    return send_tracked_email(
        subject, plain_message, html_message, member.email,
        template_key="clearance_approved",
        dedupe_key=f"clearance-member-approved:{member.pk}:{member.clearance_date.isoformat() if member.clearance_date else 'current'}",
    )


# ==============================
# 7️⃣ Overdue Reminder Email
# ==============================
def send_overdue_reminder_email(member, overdue_transactions):
    """
    Send an overdue reminder to a member.

    Args:
        member               – Member model instance
        overdue_transactions – QuerySet or list of Transaction objects
                               with .book.title, .issue_date, .due_date,
                               .fine_amount populated.
    """
    subject = "Overdue Books Notice — Dooars Granthika"

    overdue_list = list(overdue_transactions)
    total_fine   = sum(float(t.fine_amount or 0) for t in overdue_list)
    book_count   = len(overdue_list)

    # Plain-text book lines
    book_lines = "\n".join(
        f"  • {t.book.title} — Due: {t.due_date.strftime('%d %b %Y')} | Fine: ₹{t.fine_amount or 0}"
        for t in overdue_list
    )

    plain_message = f"""
Hello {member.full_name},

This is a reminder that you have {book_count} overdue book(s) at Dooars Granthika Library.

Member ID    : {member.member_id}
Overdue Books:
{book_lines}

Total Fine Accrued: ₹{total_fine:.2f}

Please return the books at the earliest to avoid additional fines.
Visit the library or contact us for any assistance.

Dooars Granthika
"""

    # Build HTML table rows for each overdue transaction
    safe_full = _html_escape(str(member.full_name))
    safe_mid = _html_escape(str(member.member_id))
    book_rows = ""
    for t in overdue_list:
        due_date = t.due_date
        if hasattr(due_date, 'date'):
            days_overdue = (timezone.now().date() - due_date.date()).days
        else:
            days_overdue = (timezone.now().date() - due_date).days if due_date else 0

        book_rows += f"""
            <tr>
                <td style="padding:10px 14px; border-bottom:1px solid #e8edf2; font-size:14px; color:#2c3e50;">{_html_escape(str(t.book.title))}</td>
                <td style="padding:10px 14px; border-bottom:1px solid #e8edf2; font-size:14px; color:#666; text-align:center;">{t.issue_date.strftime('%d %b %Y')}</td>
                <td style="padding:10px 14px; border-bottom:1px solid #e8edf2; font-size:14px; color:#e53e3e; text-align:center; font-weight:600;">{t.due_date.strftime('%d %b %Y')}</td>
                <td style="padding:10px 14px; border-bottom:1px solid #e8edf2; font-size:14px; color:#e53e3e; text-align:center;">{max(0, days_overdue)}d</td>
                <td style="padding:10px 14px; border-bottom:1px solid #e8edf2; font-size:14px; font-weight:700; color:#742a2a; text-align:right;">₹{t.fine_amount or 0}</td>
            </tr>
        """

    body_content = f"""
        <p class="greeting">Overdue Notice ⚠️</p>
        <p>Hello <span class="highlight">{safe_full}</span>, this is a friendly reminder that you have overdue books at <span class="highlight">Dooars Granthika Library</span>. Please return them as soon as possible to avoid further fines.</p>

        <div class="credential-box">
            <p><strong>Member ID:</strong> <span>{safe_mid}</span></p>
            <p><strong>Overdue Books:</strong> <span>{book_count} book(s)</span></p>
            <p><strong>Total Fine:</strong> <span>₹{total_fine:.2f}</span></p>
        </div>

        <table width="100%" cellpadding="0" cellspacing="0" style="border-collapse:collapse; margin:24px 0; border:1px solid #e8edf2; border-radius:10px; overflow:hidden;">
            <thead>
                <tr style="background:linear-gradient(135deg, #1e3a5f, #2c3e50);">
                    <th style="padding:12px 14px; text-align:left; font-size:12px; color:#a8c4e0; text-transform:uppercase; letter-spacing:1px; font-weight:600;">Book Title</th>
                    <th style="padding:12px 14px; text-align:center; font-size:12px; color:#a8c4e0; text-transform:uppercase; letter-spacing:1px; font-weight:600;">Issued</th>
                    <th style="padding:12px 14px; text-align:center; font-size:12px; color:#a8c4e0; text-transform:uppercase; letter-spacing:1px; font-weight:600;">Due Date</th>
                    <th style="padding:12px 14px; text-align:center; font-size:12px; color:#a8c4e0; text-transform:uppercase; letter-spacing:1px; font-weight:600;">Overdue</th>
                    <th style="padding:12px 14px; text-align:right; font-size:12px; color:#a8c4e0; text-transform:uppercase; letter-spacing:1px; font-weight:600;">Fine</th>
                </tr>
            </thead>
            <tbody>
                {book_rows}
                <tr style="background:#f7f9fc;">
                    <td colspan="4" style="padding:12px 14px; font-size:14px; font-weight:700; color:#1e3a5f; text-align:right;">Total Fine:</td>
                    <td style="padding:12px 14px; font-size:15px; font-weight:700; color:#742a2a; text-align:right;">₹{total_fine:.2f}</td>
                </tr>
            </tbody>
        </table>

        <div class="danger-box">
            ⏰ <strong>Please return all overdue books immediately.</strong> Fines continue to accrue daily until the books are returned. Failure to return books may result in membership suspension.
        </div>

        <div class="info-strip">
            <div class="info-strip-item">
                <div class="info-label">Books Overdue</div>
                <div class="info-value" style="color:#e53e3e;">{book_count}</div>
            </div>
            <div class="info-strip-item">
                <div class="info-label">Total Fine</div>
                <div class="info-value" style="color:#e53e3e;">₹{total_fine:.2f}</div>
            </div>
            <div class="info-strip-item">
                <div class="info-label">Action</div>
                <div class="info-value" style="font-size:12px; color:#e53e3e;">Return ASAP</div>
            </div>
        </div>

        <hr class="divider"/>
        <p>If you have already returned the books, please ignore this notice or contact us so we can update your record. We're always here to help!</p>
    """

    html_message = build_html_email("Overdue Books Notice", body_content)
    return send_basic_email(subject, plain_message, html_message, member.email)


# ==============================
# 8️⃣ Member Account Closed Email
# ==============================
def send_member_deletion_email(member_name, member_id, member_email):
    """
    Send a farewell / account-closed notice.

    Accepts raw values (not the model instance) because the member will
    already be deleted from the DB when this is called.
    IMPORTANT: Call this BEFORE member.delete() in the view.
    """
    subject = "Your Library Membership Has Been Closed | Dooars Granthika"

    plain_message = f"""
Hello {member_name},

Your membership at Dooars Granthika Library has been closed.

Member ID: {member_id}

All your borrowing records have been archived. If you believe this was
done in error, please contact our library team immediately.

Thank you for being a member of Dooars Granthika.
"""

    safe_name = _html_escape(str(member_name))
    safe_mid = _html_escape(str(member_id))
    body_content = f"""
        <p class="greeting">Membership Closed</p>
        <p>Hello <span class="highlight">{safe_name}</span>, we are writing to inform you that your membership at <span class="highlight">Dooars Granthika Library</span> has been closed.</p>

        <div class="credential-box">
            <p><strong>Member ID:</strong> <span>{safe_mid}</span></p>
            <p><strong>Full Name:</strong> <span>{safe_name}</span></p>
            <p><strong>Status:</strong> <span>Closed</span></p>
        </div>

        <div class="warning-box">
            ⚠️ <strong>Your membership is no longer active.</strong> All borrowing privileges have been revoked and your records have been archived.
        </div>

        <div class="danger-box">
            🛡️ <strong>Not expecting this?</strong> If you did not request account closure or believe this was done in error, please contact our library support team immediately.
        </div>

        <hr class="divider"/>
        <p>Thank you for being a valued member of Dooars Granthika Library. We hope to welcome you back in the future.</p>
        <p style="margin-top: 16px;">Goodbye and best wishes! 👋</p>
    """

    html_message = build_html_email("Membership Closed", body_content)
    return send_basic_email(subject, plain_message, html_message, member_email)


# ==============================
# 9️⃣ Book Issued Confirmation Email
# ==============================
def send_book_issued_email(member, transaction):
    """
    Send a book-issued confirmation to a member.

    Args:
        member      – Member model instance
        transaction – Transaction model instance with .book.title,
                      .issue_date, .due_date, .copy_id (optional),
                      .fine_rate_per_day populated.
    """
    subject = "Book Issued — Dooars Granthika"

    issue_date_str = (
        transaction.issue_date.strftime('%d %b %Y')
        if transaction.issue_date else 'N/A'
    )
    due_date_str = (
        transaction.due_date.strftime('%d %b %Y')
        if transaction.due_date else 'N/A'
    )
    copy_id_str = getattr(transaction, 'copy_id', None) or getattr(transaction, 'book_copy_id', 'N/A')
    fine_rate   = getattr(transaction, 'fine_rate_per_day', 'N/A')

    plain_message = f"""
Hello {member.full_name},

A book has been successfully issued to you at Dooars Granthika Library.

Member ID  : {member.member_id}
Book Title : {transaction.book.title}
Issue Date : {issue_date_str}
Due Date   : {due_date_str}

Please return the book on or before the due date to avoid late fines.

Happy Reading!
Dooars Granthika
"""

    safe_full = _html_escape(str(member.full_name))
    safe_mid = _html_escape(str(member.member_id))
    safe_title = _html_escape(str(transaction.book.title))
    safe_copy = _html_escape(str(copy_id_str))
    body_content = f"""
        <p class="greeting">Book Issued! 📖</p>
        <p>Hello <span class="highlight">{safe_full}</span>, a book has been successfully issued to you from <span class="highlight">Dooars Granthika Library</span>.</p>

        <div class="credential-box">
            <p><strong>Member ID:</strong> <span>{safe_mid}</span></p>
            <p><strong>Book Title:</strong> <span>{safe_title}</span></p>
            <p><strong>Copy ID:</strong> <span>{safe_copy}</span></p>
            <p><strong>Issue Date:</strong> <span>{issue_date_str}</span></p>
            <p><strong>Due Date:</strong> <span>{due_date_str}</span></p>
        </div>

        <div class="info-strip">
            <div class="info-strip-item">
                <div class="info-label">Issued On</div>
                <div class="info-value">{issue_date_str}</div>
            </div>
            <div class="info-strip-item">
                <div class="info-label">Return By</div>
                <div class="info-value" style="color:#e5a000;">{due_date_str}</div>
            </div>
            <div class="info-strip-item">
                <div class="info-label">Fine / Day</div>
                <div class="info-value" style="font-size:13px;">₹{_html_escape(str(fine_rate))}</div>
            </div>
        </div>

        <div class="warning-box">
            📅 <strong>Return Reminder:</strong> Please return <strong>{safe_title}</strong> on or before <strong>{due_date_str}</strong> to avoid late fines of ₹{_html_escape(str(fine_rate))} per day.
        </div>

        <hr class="divider"/>
        <p>You can track your borrowing history and due dates from your member portal. If you need an extension, please contact the library in advance.</p>
        <p style="margin-top: 24px; font-size: 18px;">Happy Reading! 🌟</p>
    """

    html_message = build_html_email("Book Issued", body_content)
    return send_basic_email(subject, plain_message, html_message, member.email)


# ==============================
# 🔟 Book Returned Confirmation Email
# ==============================
def send_book_returned_email(member, transaction, total_fine=None):
    """
    Send a book-returned confirmation to a member.

    Args:
        member      – Member model instance
        transaction – Transaction model instance with .book.title,
                      .issue_date, .due_date, .return_date.
        total_fine  – Decimal or None; the combined overdue + damage fine
                      created at return time (passed from views.py).
                      Falls back to transaction.fine_amount if not supplied.
    """
    subject = "Book Returned — Dooars Granthika"

    issue_date_str  = (
        transaction.issue_date.strftime('%d %b %Y')
        if transaction.issue_date else 'N/A'
    )
    due_date_str    = (
        transaction.due_date.strftime('%d %b %Y')
        if transaction.due_date else 'N/A'
    )
    return_date_str = (
        transaction.return_date.strftime('%d %b %Y')
        if getattr(transaction, 'return_date', None) else 'N/A'
    )

    # Use the caller-supplied total_fine; fall back to the model property
    if total_fine is None:
        total_fine = getattr(transaction, 'fine_amount', None) or 0
    fine_paid = float(total_fine) > 0

    fine_block = f"""
        <div class="danger-box">
            💳 <strong>Outstanding Fine:</strong> A fine of <strong>₹{total_fine}</strong> has been recorded on your account for this transaction. Please clear it at the library counter.
        </div>
    """ if fine_paid else f"""
        <div class="success-box">
            ✅ <strong>No fines accrued.</strong> This book was returned on time — great job!
        </div>
    """

    plain_message = f"""
Hello {member.full_name},

Your book has been successfully returned at Dooars Granthika Library.

Member ID   : {member.member_id}
Book Title  : {transaction.book.title}
Issue Date  : {issue_date_str}
Due Date    : {due_date_str}
Return Date : {return_date_str}
Fine Amount : ₹{total_fine}

Thank you for returning the book.
Dooars Granthika
"""

    safe_full = _html_escape(str(member.full_name))
    safe_mid = _html_escape(str(member.member_id))
    safe_title = _html_escape(str(transaction.book.title))
    body_content = f"""
        <p class="greeting">Book Returned! ✅</p>
        <p>Hello <span class="highlight">{safe_full}</span>, your book has been successfully returned to <span class="highlight">Dooars Granthika Library</span>. Thank you!</p>

        <div class="credential-box">
            <p><strong>Member ID:</strong> <span>{safe_mid}</span></p>
            <p><strong>Book Title:</strong> <span>{safe_title}</span></p>
            <p><strong>Issue Date:</strong> <span>{issue_date_str}</span></p>
            <p><strong>Due Date:</strong> <span>{due_date_str}</span></p>
            <p><strong>Returned On:</strong> <span>{return_date_str}</span></p>
        </div>

        <div class="info-strip">
            <div class="info-strip-item">
                <div class="info-label">Issued On</div>
                <div class="info-value">{issue_date_str}</div>
            </div>
            <div class="info-strip-item">
                <div class="info-label">Returned On</div>
                <div class="info-value" style="color:#38a169;">{return_date_str}</div>
            </div>
            <div class="info-strip-item">
                <div class="info-label">Fine</div>
                <div class="info-value" style="color:{'#e53e3e' if fine_paid else '#38a169'};">₹{total_fine}</div>
            </div>
        </div>

        {fine_block}

        <hr class="divider"/>
        <p>Your borrowing record has been updated. You are now eligible to borrow another book from our collection.</p>
        <p style="margin-top: 24px; font-size: 18px;">Thank you and Happy Reading! 📚</p>
    """

    html_message = build_html_email("Book Returned", body_content)
    return send_basic_email(subject, plain_message, html_message, member.email)


# ==============================
# 1️⃣1️⃣ Fine Payment Confirmation Email
# ==============================
def send_fine_payment_confirmation_email(member, fine, payment_reference=None):
    """
    Send a fine payment confirmation to a member.

    Args:
        member            – Member model instance
        fine              – Fine model instance with .fine_type, .amount,
                            .transaction.book.title, .updated_at.
        payment_reference – Optional string reference / receipt number.
    """
    subject = "Fine Payment Confirmed — Dooars Granthika"

    fine_type_display = fine.get_fine_type_display() if hasattr(fine, 'get_fine_type_display') else str(fine.fine_type)
    paid_on_str       = (
        fine.updated_at.strftime('%d %b %Y, %I:%M %p')
        if getattr(fine, 'updated_at', None) else 'N/A'
    )
    book_title        = 'N/A'
    try:
        book_title = fine.transaction.book.title
    except Exception:
        pass

    safe_full = _html_escape(str(member.full_name))
    safe_mid = _html_escape(str(member.member_id))
    safe_book = _html_escape(str(book_title))
    safe_type = _html_escape(str(fine_type_display))
    safe_ref = _html_escape(str(payment_reference)) if payment_reference else ''
    ref_row = (
        f'<p><strong>Receipt Ref:</strong> <span>{safe_ref}</span></p>'
        if payment_reference else ''
    )
    ref_plain = f"Receipt Ref : {payment_reference}\n" if payment_reference else ""

    plain_message = f"""
Hello {member.full_name},

Your fine payment has been confirmed at Dooars Granthika Library.

Member ID  : {member.member_id}
Book       : {book_title}
Fine Type  : {fine_type_display}
Amount Paid: ₹{fine.amount}
Paid On    : {paid_on_str}
{ref_plain}
Your account is now clear of this fine.

Dooars Granthika
"""

    body_content = f"""
        <p class="greeting">Payment Confirmed! 💳</p>
        <p>Hello <span class="highlight">{safe_full}</span>, your fine payment at <span class="highlight">Dooars Granthika Library</span> has been successfully processed.</p>

        <div class="credential-box">
            <p><strong>Member ID:</strong> <span>{safe_mid}</span></p>
            <p><strong>Book:</strong> <span>{safe_book}</span></p>
            <p><strong>Fine Type:</strong> <span>{safe_type}</span></p>
            <p><strong>Amount Paid:</strong> <span>₹{fine.amount}</span></p>
            <p><strong>Paid On:</strong> <span>{paid_on_str}</span></p>
            {ref_row}
        </div>

        <div class="success-box">
            ✅ <strong>Payment received.</strong> This fine has been marked as <strong>Paid</strong> on your account. No further action is required.
        </div>

        <div class="info-strip">
            <div class="info-strip-item">
                <div class="info-label">Fine Type</div>
                <div class="info-value" style="font-size:13px;">{safe_type}</div>
            </div>
            <div class="info-strip-item">
                <div class="info-label">Amount Paid</div>
                <div class="info-value" style="color:#38a169;">₹{fine.amount}</div>
            </div>
            <div class="info-strip-item">
                <div class="info-label">Status</div>
                <div class="info-value" style="color:#38a169;">Paid ✓</div>
            </div>
        </div>

        <hr class="divider"/>
        <p>Please retain this email as your payment confirmation. If you have any queries regarding this transaction, please contact our library team with your Member ID and receipt reference.</p>
        <p style="margin-top: 24px;">Thank you for settling your dues promptly! 🙏</p>
    """

    html_message = build_html_email("Fine Payment Confirmed", body_content)
    return send_basic_email(subject, plain_message, html_message, member.email)


# ==============================
# 1️⃣2️⃣ Membership Renewal Reminder Email
# ==============================
def send_membership_renewal_reminder_email(member, expiry_date, days_remaining):
    """
    Send a membership renewal reminder to a member.

    Args:
        member         – Member model instance
        expiry_date    – date object representing membership expiry
        days_remaining – int, number of days until expiry
    """
    subject = "Membership Renewal Reminder — Dooars Granthika"

    expiry_date_str = (
        expiry_date.strftime('%d %b %Y')
        if hasattr(expiry_date, 'strftime') else str(expiry_date)
    )

    # Urgency styling based on days remaining
    if days_remaining <= 7:
        urgency_box = f"""
        <div class="danger-box">
            🚨 <strong>Urgent:</strong> Your membership expires in <strong>{days_remaining} day(s)</strong> on <strong>{expiry_date_str}</strong>. Renew immediately to avoid losing access.
        </div>
        """
        urgency_colour = "#e53e3e"
    elif days_remaining <= 30:
        urgency_box = f"""
        <div class="warning-box">
            ⚠️ <strong>Reminder:</strong> Your membership expires in <strong>{days_remaining} day(s)</strong> on <strong>{expiry_date_str}</strong>. Please renew soon to avoid any interruption.
        </div>
        """
        urgency_colour = "#e5a000"
    else:
        urgency_box = f"""
        <div class="success-box">
            📅 <strong>Heads up:</strong> Your membership will expire on <strong>{expiry_date_str}</strong> ({days_remaining} days remaining). Renew early to enjoy uninterrupted access.
        </div>
        """
        urgency_colour = "#38a169"

    plain_message = f"""
Hello {member.full_name},

This is a reminder that your library membership at Dooars Granthika
will expire soon.

Member ID      : {member.member_id}
Expiry Date    : {expiry_date_str}
Days Remaining : {days_remaining} day(s)

Please visit the library or contact us to renew your membership before
it expires to avoid any interruption to your borrowing privileges.

Dooars Granthika
"""

    safe_full = _html_escape(str(member.full_name))
    safe_mid = _html_escape(str(member.member_id))
    body_content = f"""
        <p class="greeting">Renewal Reminder 🔔</p>
        <p>Hello <span class="highlight">{safe_full}</span>, this is a friendly reminder that your membership at <span class="highlight">Dooars Granthika Library</span> is approaching its expiry date.</p>

        <div class="credential-box">
            <p><strong>Member ID:</strong> <span>{safe_mid}</span></p>
            <p><strong>Full Name:</strong> <span>{safe_full}</span></p>
            <p><strong>Expiry Date:</strong> <span>{expiry_date_str}</span></p>
            <p><strong>Days Remaining:</strong> <span style="color:{urgency_colour}; font-weight:700;">{days_remaining} day(s)</span></p>
        </div>

        {urgency_box}

        <div class="info-strip">
            <div class="info-strip-item">
                <div class="info-label">Member ID</div>
                <div class="info-value">{safe_mid}</div>
            </div>
            <div class="info-strip-item">
                <div class="info-label">Expires On</div>
                <div class="info-value" style="color:{urgency_colour}; font-size:13px;">{expiry_date_str}</div>
            </div>
            <div class="info-strip-item">
                <div class="info-label">Days Left</div>
                <div class="info-value" style="color:{urgency_colour};">{days_remaining}</div>
            </div>
        </div>

        <hr class="divider"/>
        <p>To renew your membership, please visit the library in person or contact our team. Renewing on time ensures you continue to enjoy uninterrupted access to our full catalogue and member benefits.</p>
        <p style="margin-top: 24px;">We look forward to seeing you! 📚</p>
    """

    html_message = build_html_email("Membership Renewal Reminder", body_content)
    return send_basic_email(subject, plain_message, html_message, member.email)


# ==============================
# 1️⃣3️⃣ Book Renewed Email  ← NEW
# ==============================
def send_book_renewed_email(member, transaction, late_fine_amount=None):
    """
    Send a loan-renewal confirmation to a member.

    Args:
        member           – Member model instance
        transaction      – Transaction after renewal (.due_date is the NEW due date,
                           .renewal_count is the updated count,
                           .loan_duration_days for the period).
        late_fine_amount – Decimal or None; the overdue fine created at renewal time.
    """
    subject = "Book Loan Renewed — Dooars Granthika"

    new_due_date_str = (
        transaction.due_date.strftime('%d %b %Y')
        if transaction.due_date else 'N/A'
    )
    max_renewals = getattr(transaction, 'max_renewal_count', '—')

    fine_block = ""
    if late_fine_amount and float(late_fine_amount) > 0:
        fine_block = f"""
        <div class="warning-box">
            ⚠️ <strong>Late Renewal Fine:</strong> Because this loan was overdue at the time of renewal,
            a fine of <strong>₹{late_fine_amount}</strong> has been applied to your account.
            Please clear it at the library counter.
        </div>
        """
    else:
        fine_block = """
        <div class="success-box">
            ✅ <strong>No late fine.</strong> Your loan was renewed on time — no extra charges applied.
        </div>
        """

    plain_message = f"""
Hello {member.full_name},

Your book loan has been successfully renewed at Dooars Granthika Library.

Member ID     : {member.member_id}
Book Title    : {transaction.book.title}
New Due Date  : {new_due_date_str}
Renewal Count : {transaction.renewal_count}
Late Fine     : {'₹' + str(late_fine_amount) if late_fine_amount and float(late_fine_amount) > 0 else 'None'}

Please return the book on or before the new due date to avoid further fines.

Dooars Granthika
"""

    safe_full = _html_escape(str(member.full_name))
    safe_mid = _html_escape(str(member.member_id))
    safe_title = _html_escape(str(transaction.book.title))
    body_content = f"""
        <p class="greeting">Loan Renewed! 🔄</p>
        <p>Hello <span class="highlight">{safe_full}</span>, your book loan at <span class="highlight">Dooars Granthika Library</span> has been successfully renewed.</p>

        <div class="credential-box">
            <p><strong>Member ID:</strong> <span>{safe_mid}</span></p>
            <p><strong>Book Title:</strong> <span>{safe_title}</span></p>
            <p><strong>New Due Date:</strong> <span>{new_due_date_str}</span></p>
            <p><strong>Renewal Count:</strong> <span>{transaction.renewal_count}</span></p>
        </div>

        <div class="info-strip">
            <div class="info-strip-item">
                <div class="info-label">Renewal #</div>
                <div class="info-value">{transaction.renewal_count}</div>
            </div>
            <div class="info-strip-item">
                <div class="info-label">New Due Date</div>
                <div class="info-value" style="color:#e5a000; font-size:13px;">{new_due_date_str}</div>
            </div>
            <div class="info-strip-item">
                <div class="info-label">Late Fine</div>
                <div class="info-value" style="color:{'#e53e3e' if late_fine_amount and float(late_fine_amount) > 0 else '#38a169'};">
                    {'₹' + str(late_fine_amount) if late_fine_amount and float(late_fine_amount) > 0 else '₹0'}
                </div>
            </div>
        </div>

        {fine_block}

        <div class="warning-box">
            📅 <strong>New Return Deadline:</strong> Please return <strong>{safe_title}</strong>
            on or before <strong>{new_due_date_str}</strong> to avoid further late fines.
        </div>

        <hr class="divider"/>
        <p>If you need another extension, please contact the library before the new due date. Further renewals may be subject to library policy.</p>
        <p style="margin-top: 24px; font-size: 18px;">Happy Reading! 📚</p>
    """

    html_message = build_html_email("Book Loan Renewed", body_content)
    return send_basic_email(subject, plain_message, html_message, member.email)


# ==============================
# 1️⃣4️⃣ Book Lost Notification Email  ← NEW
# ==============================
def send_book_lost_email(member, transaction, penalty_amount=None):
    """
    Notify a member that their borrowed book has been marked as lost
    (either manually via mark_lost or automatically by the overdue daemon).

    Args:
        member         – Member model instance
        transaction    – Transaction instance (.book.title, .lost_date, .fine_amount).
        penalty_amount – Explicit Decimal/float penalty amount (preferred over transaction.fine_amount,
                         which returns 0 once status is set to STATUS_LOST).
    """
    subject = "Book Marked as Lost — Dooars Granthika"

    lost_date_str = (
        transaction.lost_date.strftime('%d %b %Y')
        if getattr(transaction, 'lost_date', None) else 'N/A'
    )
    fine_amount = penalty_amount if penalty_amount is not None else (getattr(transaction, 'fine_amount', None) or 0)
    safe_full = _html_escape(str(member.full_name))
    safe_mid = _html_escape(str(member.member_id))
    safe_title = _html_escape(str(transaction.book.title))
    safe_title_short = _html_escape(str(transaction.book.title[:20]) + ('…' if len(transaction.book.title) > 20 else ''))

    plain_message = f"""
Hello {member.full_name},

The following book on your account has been marked as LOST at Dooars Granthika Library.

Member ID  : {member.member_id}
Book Title : {transaction.book.title}
Lost Date  : {lost_date_str}
Fine / Penalty : ₹{fine_amount}

Please visit the library at the earliest to discuss replacement or payment.

Dooars Granthika
"""

    body_content = f"""
        <p class="greeting">Book Marked as Lost 📕</p>
        <p>Hello <span class="highlight">{safe_full}</span>, the following book on your account has been marked as <strong>Lost</strong> at <span class="highlight">Dooars Granthika Library</span>.</p>

        <div class="credential-box">
            <p><strong>Member ID:</strong> <span>{safe_mid}</span></p>
            <p><strong>Book Title:</strong> <span>{safe_title}</span></p>
            <p><strong>Marked Lost On:</strong> <span>{lost_date_str}</span></p>
            <p><strong>Fine / Penalty:</strong> <span>₹{fine_amount}</span></p>
        </div>

        <div class="danger-box">
            🚨 <strong>Action Required:</strong> A lost-book penalty of <strong>₹{fine_amount}</strong> has been
            applied to your account. Please visit the library to arrange replacement or payment at the earliest.
        </div>

        <div class="info-strip">
            <div class="info-strip-item">
                <div class="info-label">Book</div>
                <div class="info-value" style="font-size:12px;">{safe_title_short}</div>
            </div>
            <div class="info-strip-item">
                <div class="info-label">Lost On</div>
                <div class="info-value" style="font-size:13px;">{lost_date_str}</div>
            </div>
            <div class="info-strip-item">
                <div class="info-label">Penalty</div>
                <div class="info-value" style="color:#e53e3e;">₹{fine_amount}</div>
            </div>
        </div>

        <hr class="divider"/>
        <p>If you believe this is an error or have already returned the book, please contact our library team immediately with your Member ID so we can investigate and update your record.</p>
    """

    html_message = build_html_email("Book Marked as Lost", body_content)
    return send_basic_email(subject, plain_message, html_message, member.email)


# ==============================
# 1️⃣5️⃣ Member Account Blocked Email  ← NEW
# ==============================
def send_member_blocked_email(member):
    """
    Notify a member that their account has been blocked due to overdue loans.

    Args:
        member – Member model instance (.full_name, .member_id, .email).
    """
    subject = "Library Account Status Update — Dooars Granthika"

    plain_message = f"""
Hello {member.full_name},

Your library account at Dooars Granthika has been blocked.

Member ID : {member.member_id}
Reason    : One or more overdue books have not been returned.

Your borrowing privileges are suspended until all overdue books are returned
and any outstanding fines are cleared.

Please visit the library as soon as possible.

Dooars Granthika
"""

    safe_full = _html_escape(str(member.full_name))
    safe_mid = _html_escape(str(member.member_id))
    body_content = f"""
        <p class="greeting">Account Blocked 🚫</p>
        <p>Hello <span class="highlight">{safe_full}</span>, your library account at <span class="highlight">Dooars Granthika</span> has been <strong>blocked</strong>.</p>

        <div class="credential-box">
            <p><strong>Member ID:</strong> <span>{safe_mid}</span></p>
            <p><strong>Full Name:</strong> <span>{safe_full}</span></p>
            <p><strong>Status:</strong> <span style="color:#e53e3e;">Blocked</span></p>
            <p><strong>Reason:</strong> <span>Overdue book(s) not returned</span></p>
        </div>

        <div class="danger-box">
            🚫 <strong>Account Suspended.</strong> You cannot borrow new books or renew existing loans
            until all overdue books are returned and outstanding fines are cleared.
        </div>

        <div class="info-strip">
            <div class="info-strip-item">
                <div class="info-label">Member ID</div>
                <div class="info-value">{safe_mid}</div>
            </div>
            <div class="info-strip-item">
                <div class="info-label">Status</div>
                <div class="info-value" style="color:#e53e3e;">Blocked</div>
            </div>
            <div class="info-strip-item">
                <div class="info-label">Action</div>
                <div class="info-value" style="font-size:11px; color:#e53e3e;">Return Books</div>
            </div>
        </div>

        <hr class="divider"/>
        <p>To restore your account, please visit the library and return all overdue books. Once all loans are cleared, your account will be automatically reactivated.</p>
        <p>If you have any questions, our library team is happy to assist.</p>
    """

    html_message = build_html_email("Account Blocked", body_content)
    return send_basic_email(subject, plain_message, html_message, member.email)


# ==============================
# 1️⃣6️⃣ Fine Paid Receipt Email  ← NEW
# ==============================
def send_fine_paid_email(member, fine, transaction):
    """
    Send a fine-paid receipt to a member when a fine is marked paid
    via the mark_fine_paid view.

    Args:
        member      – Member model instance
        fine        – Fine model instance (.fine_type, .amount, .paid_date or .updated_at)
        transaction – Transaction instance (.book.title)
    """
    subject = "Fine Payment Receipt — Dooars Granthika"

    fine_type_display = (
        fine.get_fine_type_display()
        if hasattr(fine, 'get_fine_type_display') else str(fine.fine_type)
    )
    paid_on_str = 'N/A'
    if getattr(fine, 'paid_date', None):
        paid_on_str = fine.paid_date.strftime('%d %b %Y')
    elif getattr(fine, 'updated_at', None):
        paid_on_str = fine.updated_at.strftime('%d %b %Y, %I:%M %p')

    book_title = 'N/A'
    try:
        book_title = transaction.book.title
    except Exception:
        pass

    plain_message = f"""
Hello {member.full_name},

Your fine payment has been received at Dooars Granthika Library.

Member ID  : {member.member_id}
Book       : {book_title}
Fine Type  : {fine_type_display}
Amount Paid: ₹{fine.amount}
Paid On    : {paid_on_str}

Thank you for clearing your dues.
Dooars Granthika
"""

    safe_full = _html_escape(str(member.full_name))
    safe_mid = _html_escape(str(member.member_id))
    safe_book = _html_escape(str(book_title))
    safe_type = _html_escape(str(fine_type_display))
    body_content = f"""
        <p class="greeting">Fine Receipt ✅</p>
        <p>Hello <span class="highlight">{safe_full}</span>, we confirm that your fine payment at
        <span class="highlight">Dooars Granthika Library</span> has been received and your account updated.</p>

        <div class="credential-box">
            <p><strong>Member ID:</strong> <span>{safe_mid}</span></p>
            <p><strong>Book:</strong> <span>{safe_book}</span></p>
            <p><strong>Fine Type:</strong> <span>{safe_type}</span></p>
            <p><strong>Amount Paid:</strong> <span>₹{fine.amount}</span></p>
            <p><strong>Paid On:</strong> <span>{paid_on_str}</span></p>
        </div>

        <div class="success-box">
            ✅ <strong>Payment received.</strong> This fine is now marked as <strong>Paid</strong>.
            No further action is required for this charge.
        </div>

        <div class="info-strip">
            <div class="info-strip-item">
                <div class="info-label">Fine Type</div>
                <div class="info-value" style="font-size:12px;">{safe_type}</div>
            </div>
            <div class="info-strip-item">
                <div class="info-label">Amount</div>
                <div class="info-value" style="color:#38a169;">₹{fine.amount}</div>
            </div>
            <div class="info-strip-item">
                <div class="info-label">Status</div>
                <div class="info-value" style="color:#38a169;">Paid ✓</div>
            </div>
        </div>

        <hr class="divider"/>
        <p>Please retain this email as your receipt. For any queries, contact the library with your Member ID.</p>
        <p style="margin-top: 24px;">Thank you! 🙏</p>
    """

    html_message = build_html_email("Fine Payment Receipt", body_content)
    return send_tracked_email(
        subject, plain_message, html_message, member.email,
        template_key="fine_payment_confirmation",
        dedupe_key=f"fine-payment:{fine.pk}:{fine.payment_ref or fine.paid_date or 'paid'}",
    )


# ==============================
# 1️⃣7️⃣ Fine Created / Applied Email  ← NEW
# ==============================
def send_fine_created_email(member, fine, transaction):
    """
    Notify a member when a new fine is applied to their account
    (e.g. lost-book penalty via add_penalty view).

    Args:
        member      – Member model instance
        fine        – Fine model instance (.fine_type, .amount)
        transaction – Transaction instance (.book.title)
    """
    subject = "Fine Applied to Your Account — Dooars Granthika"

    fine_type_display = (
        fine.get_fine_type_display()
        if hasattr(fine, 'get_fine_type_display') else str(fine.fine_type)
    )
    created_on_str = (
        fine.created_at.strftime('%d %b %Y')
        if getattr(fine, 'created_at', None) else 'N/A'
    )

    book_title = 'N/A'
    try:
        book_title = transaction.book.title
    except Exception:
        pass

    plain_message = f"""
Hello {member.full_name},

A fine has been applied to your library account at Dooars Granthika.

Member ID  : {member.member_id}
Book       : {book_title}
Fine Type  : {fine_type_display}
Amount     : ₹{fine.amount}
Applied On : {created_on_str}

Please visit the library to clear this fine at your earliest convenience.

Dooars Granthika
"""

    safe_full = _html_escape(str(member.full_name))
    safe_mid = _html_escape(str(member.member_id))
    safe_book = _html_escape(str(book_title))
    safe_type = _html_escape(str(fine_type_display))
    body_content = f"""
        <p class="greeting">Fine Applied ⚠️</p>
        <p>Hello <span class="highlight">{safe_full}</span>, a new fine has been applied to your account
        at <span class="highlight">Dooars Granthika Library</span>.</p>

        <div class="credential-box">
            <p><strong>Member ID:</strong> <span>{safe_mid}</span></p>
            <p><strong>Book:</strong> <span>{safe_book}</span></p>
            <p><strong>Fine Type:</strong> <span>{safe_type}</span></p>
            <p><strong>Amount Due:</strong> <span>₹{fine.amount}</span></p>
            <p><strong>Applied On:</strong> <span>{created_on_str}</span></p>
        </div>

        <div class="danger-box">
            💳 <strong>Payment Required:</strong> Please visit the library counter or contact us to
            clear this fine of <strong>₹{fine.amount}</strong> as soon as possible.
            Outstanding fines may restrict your borrowing privileges.
        </div>

        <div class="info-strip">
            <div class="info-strip-item">
                <div class="info-label">Fine Type</div>
                <div class="info-value" style="font-size:12px;">{safe_type}</div>
            </div>
            <div class="info-strip-item">
                <div class="info-label">Amount Due</div>
                <div class="info-value" style="color:#e53e3e;">₹{fine.amount}</div>
            </div>
            <div class="info-strip-item">
                <div class="info-label">Status</div>
                <div class="info-value" style="color:#e53e3e;">Unpaid</div>
            </div>
        </div>

        <hr class="divider"/>
        <p>If you believe this fine was applied in error, please visit the library with your Member ID so we can review the record.</p>
    """

    html_message = build_html_email("Fine Applied", body_content)
    return send_basic_email(subject, plain_message, html_message, member.email)


# ==============================
# 1️⃣8️⃣ Book Recovered Email  ← NEW
# ==============================
def send_book_recovered_email(member, missing):
    """
    Notify a member that a book previously marked as lost/missing has
    been recovered.

    Args:
        member  – Member model instance
        missing – MissingBook model instance (.book.title, .status,
                  .reported_date).
    """
    subject = "Book Recovered — Dooars Granthika"

    book_title    = 'N/A'
    reported_date = 'N/A'
    try:
        book_title    = missing.book.title
        reported_date = missing.reported_date.strftime('%d %b %Y') if missing.reported_date else 'N/A'
    except Exception:
        pass

    recovered_on_str = timezone.now().strftime('%d %b %Y')

    plain_message = f"""
Hello {member.full_name},

Good news! A book previously reported as lost/missing on your account has been recovered.

Member ID    : {member.member_id}
Book Title   : {book_title}
Reported On  : {reported_date}
Recovered On : {recovered_on_str}

Please visit the library if you have any questions about fines or penalties
related to this book.

Dooars Granthika
"""

    safe_full = _html_escape(str(member.full_name))
    safe_mid = _html_escape(str(member.member_id))
    safe_book = _html_escape(str(book_title))
    safe_book_short = _html_escape(str(book_title[:20]) + ('…' if len(book_title) > 20 else ''))
    body_content = f"""
        <p class="greeting">Book Recovered! 📗</p>
        <p>Hello <span class="highlight">{safe_full}</span>, we're pleased to let you know that a book
        previously reported as lost or missing on your account has been <strong>recovered</strong>.</p>

        <div class="credential-box">
            <p><strong>Member ID:</strong> <span>{safe_mid}</span></p>
            <p><strong>Book Title:</strong> <span>{safe_book}</span></p>
            <p><strong>Originally Reported:</strong> <span>{reported_date}</span></p>
            <p><strong>Recovered On:</strong> <span>{recovered_on_str}</span></p>
        </div>

        <div class="success-box">
            ✅ <strong>Book recovered.</strong> The library inventory has been updated to reflect this.
        </div>

        <div class="info-strip">
            <div class="info-strip-item">
                <div class="info-label">Book</div>
                <div class="info-value" style="font-size:12px;">{safe_book_short}</div>
            </div>
            <div class="info-strip-item">
                <div class="info-label">Recovered On</div>
                <div class="info-value" style="font-size:13px;">{recovered_on_str}</div>
            </div>
            <div class="info-strip-item">
                <div class="info-label">Status</div>
                <div class="info-value" style="color:#38a169;">Recovered ✓</div>
            </div>
        </div>

        <hr class="divider"/>
        <p>If any fines or penalties were applied in relation to this book, please visit the library counter
        and our team will review your account accordingly.</p>
        <p style="margin-top: 24px;">Thank you! 📚</p>
    """

    html_message = build_html_email("Book Recovered", body_content)
    return send_basic_email(subject, plain_message, html_message, member.email)


# ==============================
# 1️⃣9️⃣ Daily Fine Reminder Email
# ==============================
def send_fine_daily_reminder(member, unpaid_fines, library_name="Dooars Granthika"):
    """
    Send a daily reminder to a member who has one or more unpaid fines.

    Called automatically by the fine_sync background daemon once per day
    (when FINE_DAILY_REMINDER is True in settings).

    Args:
        member        – Member model instance (.full_name, .member_id, .email)
        unpaid_fines  – QuerySet / list of unpaid Fine instances, each with:
                          .fine_type, .amount, .transaction.book.title
        library_name  – Display name of the library (default: Dooars Granthika)

    Returns:
        True if the email was sent successfully, False otherwise.
    """
    if not unpaid_fines:
        return False

    subject = f"Outstanding Fine Reminder — {library_name}"

    # ── Aggregate totals ──────────────────────────────────────────────────
    total_amount = sum(f.amount for f in unpaid_fines)
    fine_count   = len(unpaid_fines)

    # ── Build plain-text fine rows ────────────────────────────────────────
    plain_rows = ""
    for idx, fine in enumerate(unpaid_fines, 1):
        fine_type_label = (
            fine.get_fine_type_display()
            if hasattr(fine, "get_fine_type_display") else str(fine.fine_type)
        )
        try:
            book_title = fine.transaction.book.title
        except Exception:
            book_title = "N/A"
        plain_rows += f"  {idx}. {book_title} — {fine_type_label}: ₹{fine.amount}\n"

    plain_message = f"""
Hello {member.full_name},

This is a friendly reminder that you have {fine_count} outstanding fine(s) on your
library account at {library_name}.

Member ID : {member.member_id}

Outstanding Fines:
{plain_rows}
Total Due : ₹{total_amount}

Please visit the library counter at your earliest convenience to clear your dues.
Unpaid fines may restrict your borrowing privileges.

{library_name}
"""

    # ── Build HTML fine rows ──────────────────────────────────────────────
    safe_full = _html_escape(str(member.full_name))
    safe_mid = _html_escape(str(member.member_id))
    safe_lib_name = _html_escape(str(library_name))
    html_fine_rows = ""
    for fine in unpaid_fines:
        fine_type_label = (
            fine.get_fine_type_display()
            if hasattr(fine, "get_fine_type_display") else str(fine.fine_type)
        )
        try:
            book_title = fine.transaction.book.title
        except Exception:
            book_title = "N/A"
        html_fine_rows += f"""
            <p>
                <strong>{_html_escape(str(fine_type_label))}:</strong>
                <span>{_html_escape(str(book_title))}</span>
                &nbsp;—&nbsp;
                <span style="color:#e53e3e; font-weight:700;">₹{fine.amount}</span>
            </p>"""

    body_content = f"""
        <p class="greeting">Outstanding Fine Reminder 🔔</p>
        <p>Hello <span class="highlight">{safe_full}</span>, this is a daily reminder
        from <span class="highlight">{safe_lib_name}</span> that you have unpaid fine(s) on your account.
        Please clear your dues at the earliest to avoid any borrowing restrictions.</p>

        <div class="credential-box">
            <p><strong>Member ID:</strong> <span>{safe_mid}</span></p>
            <p><strong>Total Fines:</strong> <span>{fine_count} unpaid</span></p>
            {html_fine_rows}
            <p style="margin-top:10px; border-top:1px solid #c5d5f0; padding-top:10px;">
                <strong>Total Due:</strong>
                <span style="color:#e53e3e; font-weight:700; font-size:15px;">₹{total_amount}</span>
            </p>
        </div>

        <div class="danger-box">
            ⚠️ <strong>Action Required:</strong> You have <strong>{fine_count} unpaid fine(s)</strong>
            totalling <strong>₹{total_amount}</strong>. Fines continue to accrue daily until cleared.
            Outstanding fines may restrict your borrowing privileges.
        </div>

        <div class="info-strip">
            <div class="info-strip-item">
                <div class="info-label">Fines Due</div>
                <div class="info-value" style="color:#e53e3e;">{fine_count}</div>
            </div>
            <div class="info-strip-item">
                <div class="info-label">Total Amount</div>
                <div class="info-value" style="color:#e53e3e;">₹{total_amount}</div>
            </div>
            <div class="info-strip-item">
                <div class="info-label">Status</div>
                <div class="info-value" style="color:#e53e3e;">Unpaid</div>
            </div>
        </div>

        <hr class="divider"/>
        <p>Please visit the library counter with your Member ID to settle these dues.
        If you have already paid, kindly disregard this reminder.</p>
        <p style="margin-top: 24px;">Thank you for being a valued member! 📚</p>
    """

    html_message = build_html_email("Outstanding Fine Reminder", body_content)
    return send_basic_email(subject, plain_message, html_message, member.email)

# ==============================
# 2️⃣0️⃣ Staff Credentials Email
# ==============================
def send_staff_credentials_email(staff_member, username, password, added_by_name=None):
    """
    Send login credentials to a newly created staff member.

    Called from superuser/views.py → staff_add() immediately after the
    Django User + StaffMember records are saved.

    Args:
        staff_member   – StaffMember model instance
                         (.full_name, .email, .employee_id,
                          .primary_role.name, .primary_role.level,
                          .primary_role.get_department_display())
        username       – The Django User username just created
        password       – The plain-text password (before hashing) — only
                         available at creation time, never stored
        added_by_name  – Display name of the person who created the account
                         (e.g. "Superuser" or the manager's full_name)

    Returns:
        True if the email was dispatched to the background thread,
        False if the staff member has no email address.
    """
    recipient = getattr(staff_member, 'email', None)
    if not recipient:
        logger.warning(
            "send_staff_credentials_email: staff member %s has no email — skipping.",
            staff_member.employee_id,
        )
        return False

    full_name    = staff_member.full_name
    employee_id  = staff_member.employee_id
    role_name    = staff_member.primary_role.name
    role_level   = staff_member.primary_role.level
    department   = staff_member.primary_role.get_department_display()
    added_by     = added_by_name or "Superuser"
    joined_date  = timezone.now().strftime('%d %b %Y')

    subject = "Welcome to the Team — Staff Portal Access | Dooars Granthika"

    plain_message = f"""
Hello {full_name},

Welcome to the Dooars Granthika team! Your staff account has been created.

Your Staff Details
──────────────────
Staff Login : /staff/login/
Employee ID : {employee_id}  (use this Employee ID to sign in)
Email       : {recipient}
Role        : {role_name} (Level {role_level})
Department  : {department}

🔐  Sign in using Email OTP at /staff/login/ strictly with your Employee ID ({employee_id}).
    Email ID and User ID are not used for company staff accounts.

Added by    : {added_by}
Account created on : {joined_date}

Dooars Granthika — Internal Staff Portal
"""

    safe_full = _html_escape(str(full_name))
    safe_emp = _html_escape(str(employee_id))
    safe_rec = _html_escape(str(recipient))
    safe_role = _html_escape(str(role_name))
    safe_dept = _html_escape(str(department))
    safe_added = _html_escape(str(added_by))
    body_content = f"""
        <p class="greeting">Welcome to the Team! 🎉</p>
        <p>Hello <span class="highlight">{safe_full}</span>, your staff account at
        <span class="highlight">Dooars Granthika</span> has been set up by
        <span class="highlight">{safe_added}</span>.
        Use your assigned <strong>Employee ID</strong> below with Email OTP to sign in.</p>

        <div class="credential-box">
            <p><strong>Employee ID (For Login):</strong> <span>{safe_emp}</span></p>
            <p><strong>Email (OTP Delivery):</strong>    <span>{safe_rec}</span></p>
            <p><strong>Role:</strong>                    <span>{safe_role} — Level {role_level}</span></p>
            <p><strong>Department:</strong>              <span>{safe_dept}</span></p>
        </div>

        <div class="success-box">
            🔐 <strong>Passwordless OTP Login:</strong> Visit <code>/staff/login/</code> and enter your <strong>Employee ID ({safe_emp})</strong> to receive a one-time login code on this email.
        </div>

        <div class="info-strip">
            <div class="info-strip-item">
                <div class="info-label">Employee ID</div>
                <div class="info-value">{safe_emp}</div>
            </div>
            <div class="info-strip-item">
                <div class="info-label">Role Level</div>
                <div class="info-value">L{role_level}</div>
            </div>
            <div class="info-strip-item">
                <div class="info-label">Department</div>
                <div class="info-value" style="font-size:12px;">{safe_dept}</div>
            </div>
            <div class="info-strip-item">
                <div class="info-label">Joined</div>
                <div class="info-value" style="font-size:12px;">{joined_date}</div>
            </div>
        </div>

        <hr class="divider"/>
        <p>If you have any questions about your role or access permissions, please reach out
        to your line manager or the platform administrator.</p>
        <p style="margin-top:24px;">Welcome aboard — let's build something great together! 🚀</p>
    """

    html_message = build_html_email("Staff Account Credentials", body_content)
    return send_basic_email(subject, plain_message, html_message, recipient)


# ==============================
# 🎓 Portal Credentials Email (Student / Teacher / Member)
# ==============================
def send_portal_credentials_email(member, username, password, library, portal_url="", *, synchronous=False):
    recipient = getattr(member, "email", None)
    if not recipient:
        return False

    from django.utils.html import escape

    full_name = escape(member.full_name)
    role_label = escape(member.get_role_display())
    lib_name = escape(getattr(library, "library_name", "Dooars Granthika"))
    portal_label = {
        "student": "Student Portal",
        "teacher": "Teacher & Classroom Portal",
        "general": "Library Member Portal",
    }.get(member.role, "Member Portal")

    login_note = f"\nPortal URL : {portal_url}" if portal_url else ""
    subject = f"Your {portal_label} Access Details — {getattr(library, 'library_name', 'Dooars Granthika')}"

    if member.role == "student":
        id_label = "Student ID"
        id_html_label = "Student ID (Login ID):"
        signin_line = f"Sign in anytime using your Student ID ({username}) with Email OTP verification."
        signin_html = (
            f'Sign in using your <strong>Student ID ({escape(username)})</strong>'
            f' — a 6-digit OTP will be sent to this email.'
        )
    elif member.role == "teacher":
        id_label = "Teacher ID"
        id_html_label = "Teacher / Member ID (Login ID):"
        signin_line = f"Sign in anytime using your Teacher ID ({username}) or registered Email ID with Email OTP verification."
        signin_html = (
            f'Sign in using your <strong>Teacher ID ({escape(username)})</strong>'
            f' or registered <strong>Email ID</strong> — a 6-digit OTP will be sent to this email.'
        )
    else:
        id_label = "Member ID"
        id_html_label = "Member ID (Login ID):"
        signin_line = f"Sign in anytime using your Member ID ({username}) or registered Email ID with Email OTP verification."
        signin_html = (
            f'Sign in using your <strong>Member ID ({escape(username)})</strong>'
            f' or registered <strong>Email ID</strong> — a 6-digit OTP will be sent to this email.'
        )

    plain_message = f"""
Hello {member.full_name},

Your {portal_label} account has been created by {getattr(library, 'library_name', 'your library')}.

Portal Access Details
─────────────────────
Role             : {member.get_role_display()}
{id_label:<16} : {username}  (use this {id_label} to sign in)
Email            : {recipient}{login_note}

{signin_line}

Dooars Granthika — {getattr(library, 'library_name', '')}
"""

    button_html = (
        f'<table role="presentation" align="center" cellpadding="0" cellspacing="0" style="margin:26px auto 22px;border-collapse:separate;">'
        f'<tr><td bgcolor="#0f766e" style="border-radius:9px;background:#0f766e;text-align:center;">'
        f'<a href="{escape(portal_url)}" style="display:inline-block;padding:14px 24px;border:1px solid #0f766e;border-radius:9px;color:#ffffff;text-decoration:none;font-family:Arial,Helvetica,sans-serif;font-size:15px;line-height:20px;font-weight:700;">Open {escape(portal_label)}</a>'
        f'</td></tr></table>'
        if portal_url else ""
    )

    detail_rows = "".join(
        f'<tr><td style="width:38%;padding:11px 12px;border-bottom:1px solid #e2e8f0;color:#475569;font-size:13px;line-height:19px;font-weight:700;vertical-align:top;">{label}</td>'
        f'<td style="padding:11px 12px;border-bottom:1px solid #e2e8f0;color:#0f172a;font-size:14px;line-height:20px;vertical-align:top;word-break:break-word;">{value}</td></tr>'
        for label, value in (
            ("Portal", escape(portal_label)),
            (id_html_label, escape(username)),
            ("Email for OTP", escape(recipient)),
        )
    )

    body_content = f"""
        <p class="greeting">Welcome to {escape(portal_label)}! 🎓</p>
        <p>Hello <span class="highlight">{full_name}</span>, your <strong>{role_label}</strong>
        account at <span class="highlight">{lib_name}</span> is ready.</p>

        <table role="presentation" width="100%" cellpadding="0" cellspacing="0" style="margin:22px 0;border:1px solid #cbd5e1;border-left:4px solid #0f766e;border-radius:9px;border-collapse:separate;border-spacing:0;background:#f8fafc;overflow:hidden;">
            {detail_rows}
        </table>

        {button_html}

        <div class="success-box">
            🔐 {signin_html}
        </div>
    """

    html_message = build_html_email(f"{portal_label} Credentials", body_content)
    sender = send_basic_email_sync if synchronous else send_basic_email
    return sender(subject, plain_message, html_message, recipient)


# ==============================
# 🔐 OTP Verification Email
# ==============================
def send_otp_email(recipient, otp_code, *, purpose_label="Verification", context_label="Dooars Granthika", ttl_minutes=10):
    """Send a 6-digit One-Time Passcode (OTP) via email."""
    if not recipient:
        return False

    from django.utils.html import escape

    safe_purpose = escape(purpose_label)
    safe_context = escape(context_label)
    safe_code = escape(str(otp_code))

    subject = f"{otp_code} is your {context_label} {purpose_label} OTP"

    plain_message = f"""
Hello,

Your One-Time Passcode (OTP) for {context_label} ({purpose_label}) is:

    {otp_code}

This code is valid for {ttl_minutes} minutes. Do not share this OTP with anyone.

If you did not request this code, you can safely ignore this email.

Dooars Granthika
"""

    body_content = f"""
        <p class="greeting">One-Time Verification Code 🔐</p>
        <p>Use the 6-digit OTP below to complete your <strong>{safe_purpose}</strong> for
        <span class="highlight">{safe_context}</span>.</p>

        <div style="text-align:center; margin:28px 0; padding:24px; background:#f8fafc; border:2px dashed #93c5fd; border-radius:14px;">
            <div style="font-size:12px; text-transform:uppercase; letter-spacing:2px; color:#64748b; margin-bottom:8px;">Your Verification OTP</div>
            <div style="font-family:'Courier New',monospace; font-size:36px; font-weight:800; letter-spacing:10px; color:#0f172a;">{safe_code}</div>
            <div style="font-size:12px; color:#64748b; margin-top:10px;">Expires in {ttl_minutes} minutes</div>
        </div>

        <div class="warning-box">
            ⚠️ <strong>Security Notice:</strong> Never share this OTP with anyone. Our team will never ask you for this code.
        </div>
    """

    html_message = build_html_email(f"{purpose_label} OTP", body_content)
    return send_basic_email_sync(subject, plain_message, html_message, recipient)

def send_prebooking_available_email(prebooking, portal_url=""):
    member = getattr(prebooking, "member", None)
    book = getattr(prebooking, "book", None)
    library = getattr(prebooking, "library", None)
    recipient = getattr(member, "email", None)
    if not recipient or not book or not library:
        return False

    from django.utils.html import escape

    full_name = escape(member.full_name)
    book_title = escape(book.title)
    book_author = escape(getattr(book, "author", ""))
    lib_name = escape(library.library_name)
    expires_text = (
        prebooking.expires_at.strftime("%d %b %Y")
        if getattr(prebooking, "expires_at", None) else "within 3 days"
    )

    subject = f"'{book.title}' Is Now Available — {library.library_name}"
    link_line = f"\nView in Portal : {portal_url}" if portal_url else ""

    plain_message = f"""
Hello {member.full_name},

Your pre-booked book at {library.library_name} is now back in stock and ready for pickup!

Book Title   : {book.title}
Author       : {getattr(book, 'author', '')}
Library      : {library.library_name}
Hold Valid   : Until {expires_text}{link_line}

Please collect your book from the library desk before the hold expires.

Dooars Granthika
"""

    button_html = (
        f'<div style="text-align:center;margin:28px 0;">'
        f'<a href="{escape(portal_url)}" class="btn">View Pre-Booking in Portal</a>'
        f'</div>'
        if portal_url else ""
    )

    body_content = f"""
        <p class="greeting">Your Pre-Booked Book Is Ready! 📚</p>
        <p>Hello <span class="highlight">{full_name}</span>, the book you pre-booked at
        <span class="highlight">{lib_name}</span> has been returned and is now available.</p>

        <div class="credential-box">
            <p><strong>Book:</strong>       <span>{book_title}</span></p>
            <p><strong>Author:</strong>     <span>{book_author}</span></p>
            <p><strong>Library:</strong>    <span>{lib_name}</span></p>
            <p><strong>Hold Until:</strong> <span>{escape(expires_text)}</span></p>
        </div>

        {button_html}

        <div class="success-box">
            ✅ Visit the library counter with your Member ID (<strong>{escape(member.member_id)}</strong>)
            before <strong>{escape(expires_text)}</strong> to issue this copy.
        </div>
    """

    html_message = build_html_email("Pre-Booked Book Available", body_content)
    return send_tracked_email(
        subject, plain_message, html_message, recipient,
        template_key="book_availability",
        dedupe_key=f"prebooking:{prebooking.pk}:available:{prebooking.notified_at.isoformat() if prebooking.notified_at else 'ready'}",
    )


# ==============================
# Registration & Login Confirmation Emails
# ==============================
def send_registration_confirmation_email(
    recipient,
    *,
    username,
    account_label="Dooars Granthika Account",
    id_label="User ID",
    extra_details=None,
):
    """Send registration confirmation email with the newly created User ID or Employee ID."""
    if not recipient:
        return False

    from django.utils.html import escape

    safe_user = escape(str(username))
    safe_label = escape(str(account_label))
    safe_id_label = escape(str(id_label))
    safe_email = escape(str(recipient))
    extra_details = extra_details or {}

    extra_plain = "".join(f"\n{k:<16}: {v}" for k, v in extra_details.items() if v)
    extra_html = "".join(
        f"<p><strong>{escape(str(k))}:</strong> <span>{escape(str(v))}</span></p>"
        for k, v in extra_details.items() if v
    )

    subject = f"Registration Confirmed — Your {account_label} {id_label} | Dooars Granthika"

    plain_message = f"""
Hello,

Your registration for {account_label} on Dooars Granthika is confirmed.

Account Details
───────────────
{id_label:<16}: {username}
Registered Email: {recipient}{extra_plain}

You can sign in anytime using your {id_label} and Email OTP verification.

Dooars Granthika
"""

    body_content = f"""
        <p class="greeting">Registration Confirmed</p>
        <p>Your <span class="highlight">{safe_label}</span> has been registered successfully on Dooars Granthika. Keep your {safe_id_label} below for future logins:</p>

        <div class="credential-box">
            <p><strong>{safe_id_label}:</strong> <span>{safe_user}</span></p>
            <p><strong>Email:</strong>            <span>{safe_email}</span></p>
            {extra_html}
        </div>

        <div class="success-box">
            Your account is active and protected with passwordless {safe_id_label} + Email OTP login.
        </div>
    """

    html_message = build_html_email("Registration Confirmed", body_content)
    return send_basic_email(subject, plain_message, html_message, recipient)


def send_login_confirmation_email(
    recipient,
    *,
    username,
    display_name="",
    account_label="Dooars Granthika",
    id_label="User ID",
    ip_address="",
):
    """Send login confirmation email to the authenticated account's email."""
    if not recipient:
        return False

    from django.utils.html import escape

    login_time = timezone.now().strftime("%d %b %Y, %I:%M %p UTC")
    greeting_name = display_name or username
    safe_name = escape(str(greeting_name))
    safe_user = escape(str(username))
    safe_label = escape(str(account_label))
    safe_id_label = escape(str(id_label))
    safe_ip = escape(str(ip_address)) if ip_address else ""

    subject = f"Login Confirmation — {account_label} | Dooars Granthika"

    ip_plain = f"\nIP Address   : {ip_address}" if ip_address else ""
    ip_html = f"<p><strong>IP Address:</strong> <span>{safe_ip}</span></p>" if ip_address else ""

    plain_message = f"""
Hello {greeting_name},

Your {account_label} account was just signed in on Dooars Granthika.

Sign-In Summary
───────────────
{id_label:<13}: {username}
Account      : {account_label}
Time         : {login_time}{ip_plain}

If this was you, no action is needed. If you did not authorize this sign-in, please contact your administrator immediately.

Dooars Granthika
"""

    body_content = f"""
        <p class="greeting">Login Confirmed</p>
        <p>Hello <span class="highlight">{safe_name}</span>, your account has just signed in to <strong>{safe_label}</strong>.</p>

        <div class="credential-box">
            <p><strong>{safe_id_label}:</strong> <span>{safe_user}</span></p>
            <p><strong>Portal:</strong>          <span>{safe_label}</span></p>
            <p><strong>Time:</strong>            <span>{escape(login_time)}</span></p>
            {ip_html}
        </div>

        <div class="warning-box">
            If this sign-in was not performed by you, please contact your administrator immediately.
        </div>
    """

    html_message = build_html_email("Login Confirmation", body_content)
    return send_basic_email(subject, plain_message, html_message, recipient)


def send_membership_card_email(
    member,
    library,
    pdf_bytes: bytes,
    filename: str,
    verify_url: str,
    portal_url: str = "",
    synchronous: bool = False,
    *,
    login_id: str = "",
    application_number: str = "",
) -> bool:
    """
    Send the member's confirmed/approved Membership + Login ID confirmation and attach
    their Printable Foldable Landscape A5 Digital Membership Card PDF (with QR code).
    """
    from django.utils.html import escape

    recipient = (getattr(member, "email", "") or "").strip()
    if not is_deliverable_recipient(recipient):
        logger.warning("send_membership_card_email() rejected invalid/empty recipient=%s", recipient)
        return False

    lib_name = (getattr(library, "library_name", None) or "Dooars Granthika").strip()
    lib_code = (getattr(library, "library_code", None) or "").strip()
    effective_login_id = (
        login_id
        or getattr(getattr(member, "user", None), "username", None)
        or getattr(member, "member_id", "")
        or ""
    ).strip()

    role_key = getattr(member, "role", "general")
    role_display = member.get_role_display() if hasattr(member, "get_role_display") else str(role_key).title()
    portal_label = {
        "student": "Student Portal",
        "teacher": "Teacher & Classroom Portal",
        "general": "Library Member Portal",
    }.get(role_key, "Member Portal")
    id_label = {
        "student": "Student ID (Login ID)",
        "teacher": "Teacher ID (Login ID)",
        "general": "Member ID (Login ID)",
    }.get(role_key, "Member / Login ID")

    valid_from = (
        member.membership_valid_from.strftime("%d %b %Y")
        if getattr(member, "membership_valid_from", None)
        else (member.date_joined.strftime("%d %b %Y") if getattr(member, "date_joined", None) else "Active")
    )
    valid_until = (
        member.membership_expires_at.strftime("%d %b %Y")
        if getattr(member, "membership_expires_at", None)
        else "Permanent"
    )

    app_plain = f"\nApplication No.   : {application_number}" if application_number else ""
    subject = f"Membership Confirmed, Login ID & Digital Library Card — {lib_name}"
    plain_message = f"""
Hello {member.full_name},

Congratulations! Your {role_display} account at {lib_name} ({lib_code}) has been confirmed and is now active.{app_plain}

Membership & Login Details
──────────────────────────
Role              : {role_display}
{id_label:<18}: {effective_login_id}
Library           : {lib_name} ({lib_code})
Valid From        : {valid_from}
Valid Until       : {valid_until}
Sign-In Method    : {effective_login_id} or registered email + 6-digit Email OTP (No password needed)
Card QR Verify URL: {verify_url}
Portal Sign In    : {portal_url or 'Sign in with your Login ID + Email OTP'}

Your Digital Library Card (PNG image with scannable QR code and barcode) is attached to this email.
"""

    safe_portal = (
        f'<table role="presentation" align="center" cellpadding="0" cellspacing="0" style="margin:24px auto 8px;border-collapse:separate;">'
        f'<tr><td bgcolor="#0f766e" style="border-radius:9px;background:#0f766e;text-align:center;">'
        f'<a href="{escape(portal_url)}" style="display:inline-block;padding:13px 22px;border:1px solid #0f766e;border-radius:9px;color:#ffffff;text-decoration:none;font-family:Arial,Helvetica,sans-serif;font-size:14px;line-height:20px;font-weight:700;">Sign in to {escape(portal_label)}</a>'
        f'</td></tr></table>'
        if portal_url else ""
    )
    info_items = [
        ("Account Role", escape(role_display)),
        (id_label, f"<strong>{escape(effective_login_id)}</strong>"),
    ]
    if application_number:
        info_items.append(("Application No.", escape(application_number)))
    info_items.extend([
        ("Library", f"{escape(lib_name)} ({escape(lib_code)})" if lib_code else escape(lib_name)),
        ("Valid from", escape(valid_from)),
        ("Valid until", escape(valid_until)),
        ("Sign-in method", f"<strong>{escape(effective_login_id)}</strong> or Email + 6-digit Email OTP (No password needed)"),
    ])
    card_rows = "".join(
        f'<tr><td style="width:36%;padding:10px 12px;border-bottom:1px solid #e2e8f0;color:#475569;font-size:13px;line-height:19px;font-weight:700;vertical-align:top;">{label}</td>'
        f'<td style="padding:10px 12px;border-bottom:1px solid #e2e8f0;color:#0f172a;font-size:14px;line-height:20px;vertical-align:top;word-break:break-word;">{value}</td></tr>'
        for label, value in info_items
    )
    body_content = f"""
        <p class="greeting">Welcome to {escape(lib_name)}!</p>
        <p>Hello <span class="highlight">{escape(member.full_name)}</span>, your <strong>{escape(role_display)}</strong> membership is confirmed and active. Your Login ID and Digital Library Card (PNG) are included below.</p>

        <table role="presentation" width="100%" cellpadding="0" cellspacing="0" style="margin:22px 0;border:1px solid #cbd5e1;border-left:4px solid #0f766e;border-radius:9px;border-collapse:separate;border-spacing:0;background:#f8fafc;overflow:hidden;">
            {card_rows}
        </table>

        <div style="margin:20px 0;padding:16px 18px;border:1px solid #a7f3d0;border-left:4px solid #059669;border-radius:9px;background:#ecfdf5;color:#065f46;font-size:14px;line-height:23px;">
            Your <strong>Digital Library Membership Card (PNG)</strong> with its scannable QR verification code and circulation barcode is attached to this email.
        </div>
        <p style="font-size:13px;line-height:21px;color:#475569;word-break:break-word;"><strong>QR verification link:</strong><br/><a style="color:#0f766e;" href="{escape(verify_url)}">{escape(verify_url)}</a></p>
        {safe_portal}
    """
    html_message = build_html_email("Membership Confirmed, Login ID & Digital Card", body_content)
    is_png = str(filename or "").lower().endswith(".png") or (
        isinstance(pdf_bytes, (bytes, bytearray)) and bytes(pdf_bytes).startswith(b"\x89PNG")
    )
    mime_type = "image/png" if is_png else "application/pdf"
    attachments = [(filename, pdf_bytes, mime_type)]
    if synchronous:
        return send_email_with_attachments_sync(
            subject,
            plain_message,
            html_message,
            recipient,
            attachments=attachments,
        )
    return send_email_with_attachments(
        subject,
        plain_message,
        html_message,
        recipient,
        attachments=attachments,
    )
