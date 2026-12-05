import logging
import threading
import time
from concurrent.futures import ThreadPoolExecutor

from django.conf import settings
from django.core.mail import EmailMultiAlternatives
from django.db import close_old_connections, connection, transaction
from django.template.loader import render_to_string
from django.utils import timezone

from .models import EmailConfiguration, EmailLog, EmailTemplate

logger = logging.getLogger(__name__)

# Dedicated single-writer background executor prevents concurrent SQLite lock contention on EmailLog writes
_email_executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="boh_mailer_worker")


def _run_with_clean_db(fn, *args, **kwargs):
    """Execute background task with clean thread-local DB connection lifecycle."""
    close_old_connections()
    try:
        return fn(*args, **kwargs)
    finally:
        if threading.current_thread() is not threading.main_thread():
            try:
                connection.close()
            except Exception:
                pass


def submit_background_email_task(fn, *args, **kwargs):
    """Schedule a background email job strictly AFTER the current DB transaction commits."""
    transaction.on_commit(lambda: _email_executor.submit(_run_with_clean_db, fn, *args, **kwargs))


def render_branded_email(subject: str, content_html: str, context: dict = None, is_announcement: bool = False, unsubscribe_url: str = "") -> str:
    """Wraps body in an elegant, responsive Beacons of Hope email container."""
    ctx = context or {}
    config = EmailConfiguration.get_solo()
    logo_url = ''
    try:
        from core.models import SiteSetting
        site_settings = SiteSetting.get_solo()
        rel_logo = site_settings.get_dark_logo_url() or site_settings.get_light_logo_url()
        if rel_logo:
            base_url = getattr(settings, 'SITE_URL', 'http://127.0.0.1:8000').rstrip('/')
            logo_url = rel_logo if rel_logo.startswith('http') else f'{base_url}{rel_logo}'
    except Exception:
        pass

    safe_context = {
        'subject': subject,
        'content_html': content_html,
        'from_name': config.from_name,
        'contact_email': config.reply_to or config.from_email,
        'year': timezone.now().year,
        'is_announcement': is_announcement,
        'unsubscribe_url': unsubscribe_url,
        'logo_url': logo_url,
        **ctx,
    }
    try:
        return render_to_string('mailer/branded_email.html', safe_context)
    except Exception:
        # Fallback inline wrapper
        return f"""
        <!DOCTYPE html>
        <html>
        <body style="font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', Roboto, Helvetica, Arial, sans-serif; background-color: #f8fafc; padding: 24px;">
            <div style="max-width: 600px; margin: 0 auto; background-color: #ffffff; border-radius: 16px; padding: 32px; border: 1px solid #e2e8f0;">
                <h2 style="color: #d97706; margin-top: 0;">Beacons of Hope</h2>
                <div style="color: #334155; line-height: 1.6; font-size: 15px;">
                    {content_html}
                </div>
                <hr style="border: none; border-top: 1px solid #e2e8f0; margin: 24px 0;" />
                <p style="font-size: 12px; color: #94a3b8; text-align: center;">
                    Beacons of Hope Community Initiative • Kisii, Kenya
                </p>
            </div>
        </body>
        </html>
        """


def _deliver_email_worker(recipient: str, subject: str, html_body: str, text_body: str = "", attachments=None, sender_user=None, max_retries: int = 2):
    """
    Worker task executing SMTP transport in the background with automatic retries and logging.
    """
    config = EmailConfiguration.get_solo()
    from_header = config.formatted_from_header
    reply_to = [config.reply_to] if config.reply_to else None

    # Strip tags for plaintext body if not provided
    if not text_body:
        import re
        text_body = re.sub(r'<[^>]+>', '', html_body).strip()

    log_entry = EmailLog.objects.create(
        recipient=recipient,
        subject=subject,
        body_content=html_body[:2000],
        status=EmailLog.STATUS_PENDING,
        sent_by=sender_user,
    )

    attempt = 0
    success = False
    last_error = ""

    while attempt <= max_retries and not success:
        attempt += 1
        try:
            msg = EmailMultiAlternatives(
                subject=subject,
                body=text_body,
                from_email=from_header,
                to=[recipient],
                reply_to=reply_to,
            )
            msg.attach_alternative(html_body, "text/html")

            # Attach files if any
            if attachments:
                for att in attachments:
                    if isinstance(att, tuple):
                        # (filename, content, mimetype)
                        msg.attach(*att)
                    elif hasattr(att, 'read'):
                        msg.attach(att.name, att.read(), getattr(att, 'content_type', 'application/octet-stream'))

            msg.send(fail_silently=False)
            success = True
            log_entry.status = EmailLog.STATUS_SENT
            log_entry.error_message = ""
            log_entry.last_attempt_at = timezone.now()
            log_entry.save(update_fields=['status', 'error_message', 'last_attempt_at'])
            logger.info(f"Email successfully delivered to {recipient} (Attempt {attempt})")
            return True

        except Exception as e:
            last_error = str(e)
            logger.warning(f"Delivery attempt {attempt} to {recipient} failed: {last_error}")
            if attempt <= max_retries:
                time.sleep(1.5 * attempt)

    # If all attempts exhausted
    log_entry.status = EmailLog.STATUS_FAILED
    log_entry.error_message = f"Failed after {attempt} attempts: {last_error}"
    log_entry.last_attempt_at = timezone.now()
    log_entry.save(update_fields=['status', 'error_message', 'last_attempt_at'])
    return False


def send_templated_email(template_key: str, recipient: str, context: dict, attachments=None, sender_user=None, async_send: bool = True) -> bool:
    """
    Sends an email rendered from a database EmailTemplate.
    """
    try:
        template = EmailTemplate.objects.get(template_key=template_key)
    except EmailTemplate.DoesNotExist:
        EmailTemplate.seed_default_templates()
        try:
            template = EmailTemplate.objects.get(template_key=template_key)
        except EmailTemplate.DoesNotExist:
            logger.error(f"EmailTemplate '{template_key}' does not exist.")
            return False

    config = EmailConfiguration.get_solo()
    context.setdefault('site_name', config.from_name)
    context.setdefault('contact_email', config.reply_to or config.from_email)

    subject, raw_html, text_body = template.render_content(context)
    branded_html = render_branded_email(subject, raw_html, context)

    is_test_locmem = 'locmem' in getattr(settings, 'EMAIL_BACKEND', '').lower()
    is_serverless_eager = bool(getattr(settings, 'IS_VERCEL', False)) and not (
        getattr(settings, 'CELERY_BROKER_URL', '') and not getattr(settings, 'CELERY_TASK_ALWAYS_EAGER', True)
    )
    if async_send and not is_test_locmem and not is_serverless_eager:
        if getattr(settings, 'CELERY_BROKER_URL', '') and not getattr(settings, 'CELERY_TASK_ALWAYS_EAGER', True):
            try:
                import base64
                from donations.tasks import dispatch_email_task

                encoded_attachments = []
                for att in attachments or []:
                    if isinstance(att, tuple) and len(att) == 3:
                        fname, content, mime = att
                        raw = content.encode('utf-8') if isinstance(content, str) else content
                        encoded_attachments.append([fname, base64.b64encode(raw).decode('ascii'), mime])
                dispatch_email_task.delay(
                    recipient,
                    subject,
                    branded_html,
                    text_body,
                    attachments_b64=encoded_attachments or None,
                    sender_user_id=sender_user.id if sender_user else None,
                )
                return True
            except Exception as exc:
                logger.warning('Celery email queue unavailable (%s); falling back to local async executor.', exc)
        submit_background_email_task(_deliver_email_worker, recipient, subject, branded_html, text_body, attachments, sender_user)
        return True
    else:
        return _deliver_email_worker(
            recipient, subject, branded_html, text_body, attachments, sender_user,
            max_retries=(0 if is_test_locmem else 1),
        )


def send_broadcast_email(subject: str, raw_html_content: str, recipients: list, attachments=None, sender_user=None, is_announcement: bool = True) -> int:
    """
    Dispatches a broadcast to multiple recipients asynchronously.
    Uses Celery when external Redis broker is active; executes synchronously on serverless runtimes
    without Celery so Vercel does not freeze background threads mid-send.
    """
    is_test_locmem = 'locmem' in getattr(settings, 'EMAIL_BACKEND', '').lower()
    use_celery = bool(getattr(settings, 'CELERY_BROKER_URL', '')) and not getattr(settings, 'CELERY_TASK_ALWAYS_EAGER', True)
    is_serverless_sync = bool(getattr(settings, 'IS_VERCEL', False)) and not use_celery
    count = 0
    for r in recipients:
        if not r or '@' not in r:
            continue
        unsub_link = f"/newsletter/unsubscribe/?email={r}" if is_announcement else ""
        branded_html = render_branded_email(subject, raw_html_content, is_announcement=is_announcement, unsubscribe_url=unsub_link)
        if is_test_locmem or is_serverless_sync:
            _deliver_email_worker(r, subject, branded_html, "", attachments, sender_user, max_retries=0)
        elif use_celery:
            import base64
            from donations.tasks import dispatch_email_task
            encoded_att = [
                [fn, base64.b64encode(c.encode('utf-8') if isinstance(c, str) else c).decode('ascii'), mime]
                for fn, c, mime in (attachments or [])
                if isinstance((fn, c, mime), tuple)
            ]
            dispatch_email_task.delay(
                r, subject, branded_html, "", attachments_b64=encoded_att or None,
                sender_user_id=sender_user.id if sender_user else None,
            )
        else:
            submit_background_email_task(_deliver_email_worker, r, subject, branded_html, "", attachments, sender_user)
        count += 1
    return count
