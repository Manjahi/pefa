# core/tasks.py
from celery import shared_task
from django.core.mail import send_mail
from django.conf import settings
from django.contrib.auth import get_user_model
from django.template.loader import render_to_string
from django.utils.html import strip_tags
from django.contrib.auth.tokens import default_token_generator
from django.utils.http import urlsafe_base64_encode
from django.utils.encoding import force_bytes

import logging

logger = logging.getLogger(__name__)
User = get_user_model()


@shared_task(bind=True, max_retries=3, default_retry_delay=60)
def send_verification_email_task(self, user_id):
    """Async email verification"""
    try:
        user = User.objects.get(id=user_id)
        
        token = default_token_generator.make_token(user)
        uid = urlsafe_base64_encode(force_bytes(user.pk))
        verification_url = f"{settings.FRONTEND_URL}/verify-email?uid={uid}&token={token}"
        
        subject = "Verify Your Email Address"
        
        try:
            html_message = render_to_string('email/verification.html', {
                'user': user,
                'verification_url': verification_url,
                'support_email': settings.SUPPORT_EMAIL
            })
            text_message = strip_tags(html_message)
        except Exception:
            text_message = f"Verify your email: {verification_url}"
            html_message = None
        
        send_mail(
            subject,
            text_message,
            settings.DEFAULT_FROM_EMAIL,
            [user.email],
            html_message=html_message,
            fail_silently=False
        )
        
        logger.info(f"✓ Verification email sent to {user.email}")
        return f"Email sent to {user.email}"
        
    except User.DoesNotExist:
        logger.error(f"User {user_id} not found")
        return f"User {user_id} not found"
    except Exception as exc:
        logger.error(f"✗ Verification email error: {exc}", exc_info=True)
        raise self.retry(exc=exc, countdown=60)


@shared_task(bind=True, max_retries=3, default_retry_delay=60)
def send_bulk_notification_task(self, member_ids, message, notification_type):
    """Async bulk notifications"""
    from core.models import Member, Notification
    from core.services.messenger import send_sms, send_email_notification
    
    results = {'success': 0, 'failed': 0, 'errors': []}
    
    try:
        members = Member.objects.filter(member_number__in=member_ids)
        
        for member in members:
            try:
                sent = False
                
                if notification_type == 'sms' and member.sms_notifications:
                    sent = send_sms(member.phone, message)
                    
                elif notification_type == 'email' and member.email_notifications:
                    sent = send_email_notification(
                        member.email,
                        "Church Notification",
                        message
                    )
                
                if sent:
                    # Create notification record
                    Notification.objects.create(
                        member=member,
                        message=message,
                        type=notification_type
                    )
                    results['success'] += 1
                else:
                    results['failed'] += 1
                    results['errors'].append(f"{member.member_number}: Send failed")
                    
            except Exception as e:
                logger.error(f"✗ Notification to {member.member_number}: {e}")
                results['failed'] += 1
                results['errors'].append(f"{member.member_number}: {str(e)}")
        
        logger.info(f"Bulk notification: {results['success']} sent, {results['failed']} failed")
        return results
        
    except Exception as exc:
        logger.error(f"✗ Bulk notification task failed: {exc}", exc_info=True)
        raise self.retry(exc=exc, countdown=60)


@shared_task(bind=True, max_retries=3, default_retry_delay=10)
def send_tithe_notifications(self, tithe_id: int):
    """
    Send SMS + Email confirmations for confirmed tithes
    Respects member preferences
    """
    try:
        from core.models import Tithe, TitheConfirmation
        from core.services.messenger import send_tithe_confirmation

        tithe = Tithe.objects.select_related('member').get(id=tithe_id)
        
        # Only send when confirmed
        if tithe.status != "Confirmed":
            logger.info(f"Skip notifications: tithe {tithe_id} not confirmed")
            return "skipped"

        # Send via messenger (respects preferences)
        results = send_tithe_confirmation(tithe)
        
        # Log results
        try:
            TitheConfirmation.objects.create(
                tithe=tithe,
                sent_sms=results.get('sms', False),
                sent_email=results.get('email', False)
            )
        except Exception as e:
            logger.warning(f"Could not log confirmation: {e}")
        
        logger.info(f"✓ Tithe {tithe_id} notifications: {results}")
        return results
        
    except Exception as exc:
        logger.error(f"✗ send_tithe_notifications failed: {exc}", exc_info=True)
        raise self.retry(exc=exc, countdown=10)


@shared_task
def cleanup_expired_tokens():
    """Periodic task to cleanup expired JWT tokens"""
    from rest_framework_simplejwt.token_blacklist.models import OutstandingToken
    from django.utils import timezone
    from datetime import timedelta

    try:
        expired_date = timezone.now() - timedelta(days=7)
        deleted_count = OutstandingToken.objects.filter(
            expires_at__lt=expired_date
        ).delete()[0]

        logger.info(f"✓ Cleaned {deleted_count} expired tokens")
        return f"Deleted {deleted_count} tokens"

    except Exception as e:
        logger.error(f"✗ Token cleanup failed: {e}", exc_info=True)
        return f"Failed: {e}"


@shared_task
def cleanup_old_audit_logs():
    """Delete AuditLog entries older than 2 years (financial retention policy)."""
    from core.models import AuditLog
    from django.utils import timezone
    from datetime import timedelta

    cutoff = timezone.now() - timedelta(days=730)
    deleted, _ = AuditLog.objects.filter(timestamp__lt=cutoff).delete()
    logger.info(f"✓ Deleted {deleted} audit log entries older than 2 years")
    return deleted


# ── Celery task failure signal → Sentry + admin SMS alert ─────────────────────
from celery.signals import task_failure

@task_failure.connect
def on_task_failure(sender=None, task_id=None, exception=None, traceback=None, **kwargs):
    """Alert on Celery task failure: log to Sentry and optionally SMS admin."""
    logger.error(
        f"Celery task FAILED | task_id={task_id} | task={getattr(sender, 'name', sender)} | "
        f"exception={exception}",
        exc_info=(type(exception), exception, traceback) if exception else False,
    )

    # Forward to Sentry if configured
    try:
        import sentry_sdk
        with sentry_sdk.push_scope() as scope:
            scope.set_tag("celery_task_id", task_id)
            scope.set_tag("celery_task_name", getattr(sender, "name", str(sender)))
            sentry_sdk.capture_exception(exception)
    except Exception:
        pass

    # SMS admin on critical task failures
    admin_phone = settings.ADMIN_PHONE if hasattr(settings, "ADMIN_PHONE") else ""
    if admin_phone and not settings.DEBUG:
        try:
            from core.services.messenger import send_sms
            task_name = getattr(sender, "name", str(sender))
            send_sms(admin_phone, f"[PEFA] Task failed: {task_name} | {str(exception)[:100]}")
        except Exception as sms_err:
            logger.error(f"Failed to send admin SMS alert: {sms_err}")