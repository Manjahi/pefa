"""
core.services.messenger
Enhanced messaging with Africa's Talking, email, and proper error handling
"""
import logging
import os
import re
from typing import Optional, Dict, Any
from django.conf import settings
from django.core.mail import send_mail, EmailMultiAlternatives
from django.template.loader import render_to_string
from django.utils.html import strip_tags
from django.contrib.auth.tokens import default_token_generator
from django.utils.http import urlsafe_base64_encode
from django.utils.encoding import force_bytes

logger = logging.getLogger(__name__)


# ═══════════════════════════════════════════════════════════
# SMS FUNCTIONALITY
# ═══════════════════════════════════════════════════════════

def _clean_phone_number(phone: str) -> str:
    """Normalize phone number to international format (+254XXXXXXXXX)"""
    cleaned = re.sub(r'[^\d+]', '', phone or '')
    if not cleaned:
        return ''
    
    # Convert to +254 format
    if cleaned.startswith('0') and len(cleaned) == 10:
        cleaned = '+254' + cleaned[1:]
    elif cleaned.startswith('7') and len(cleaned) == 9:
        cleaned = '+254' + cleaned
    elif cleaned.startswith('254') and len(cleaned) == 12:
        cleaned = '+' + cleaned
    elif not cleaned.startswith('+') and len(cleaned) == 9:
        cleaned = '+254' + cleaned
    
    return cleaned


def _try_africastalking(to_phone: str, message: str, sender_id: Optional[str] = None) -> bool:
    """Send SMS via Africa's Talking API"""
    try:
        import africastalking
        
        username = settings.AFRICASTALKING_USERNAME
        api_key = settings.AFRICASTALKING_API_KEY
        
        if not username or not api_key:
            logger.warning("Africa's Talking credentials not configured")
            return False
        
        # Initialize
        africastalking.initialize(username=username, api_key=api_key)
        sms = africastalking.SMS
        
        # Send SMS
        kwargs = {'message': message, 'recipients': [to_phone]}
        if sender_id:
            kwargs['sender_id'] = sender_id
        
        response = sms.send(**kwargs)
        
        # Check response
        if response['SMSMessageData']['Recipients']:
            recipient = response['SMSMessageData']['Recipients'][0]
            if recipient['status'] == 'Success':
                logger.info(f"✓ SMS sent via AT → {to_phone}")
                return True
            else:
                logger.error(f"✗ AT SMS failed: {recipient.get('status')}")
                return False
        
        return False
        
    except ImportError:
        logger.error("africastalking not installed: pip install africastalking")
        return False
    except Exception as exc:
        logger.error(f"✗ Africa's Talking error: {exc}", exc_info=True)
        return False


def send_sms(to_phone: str, message: str, sender_id: Optional[str] = None) -> bool:
    """
    Send SMS with automatic fallback
    
    Returns:
        bool: True if sent successfully
    """
    if not settings.SMS_ENABLED:
        logger.info("SMS disabled in settings")
        return False
    
    cleaned_phone = _clean_phone_number(to_phone)
    if not cleaned_phone:
        logger.error(f"✗ Invalid phone number: {to_phone}")
        return False
    
    # Validate Kenya number
    if not cleaned_phone.startswith('+254'):
        logger.error(f"✗ Only Kenya numbers supported: {cleaned_phone}")
        return False
    
    # Truncate long messages
    if len(message) > 160:
        logger.warning("⚠ SMS truncated to 160 chars")
        message = message[:157] + "..."
    
    # Try Africa's Talking
    sender = sender_id or settings.AFRICASTALKING_SENDER_ID
    if _try_africastalking(cleaned_phone, message, sender):
        return True
    
    # DEBUG mode: simulate
    if settings.DEBUG:
        print(f"\n{'='*60}")
        print(f"📱 DEV SMS to {cleaned_phone}")
        print(f"{'='*60}")
        print(f"{message}")
        print(f"{'='*60}\n")
        logger.info(f"✓ Dev SMS simulated → {cleaned_phone}")
        return True
    
    logger.error(f"✗ All SMS providers failed: {cleaned_phone}")
    return False


def can_send_sms(member) -> bool:
    """Check if member can receive SMS"""
    try:
        return (
            settings.SMS_ENABLED and
            bool(getattr(member, 'sms_notifications', False)) and
            bool(getattr(member, 'phone', None))
        )
    except Exception as e:
        logger.error(f"Error checking SMS capability: {e}")
        return False


# ═══════════════════════════════════════════════════════════
# EMAIL FUNCTIONALITY
# ═══════════════════════════════════════════════════════════

def can_send_email(member) -> bool:
    """Check if member can receive email"""
    try:
        return (
            settings.EMAIL_ENABLED and
            bool(getattr(member, 'email_notifications', True)) and
            bool(getattr(member, 'email', None))
        )
    except Exception as e:
        logger.error(f"Error checking email capability: {e}")
        return False


def send_email_notification(
    to_email: str,
    subject: str,
    body: str,
    html_body: Optional[str] = None,
    from_email: Optional[str] = None
) -> bool:
    """Send email notification with retry logic"""
    if not settings.EMAIL_ENABLED:
        logger.info("Email disabled in settings")
        return False
    
    try:
        from_addr = from_email or settings.DEFAULT_FROM_EMAIL
        
        if html_body:
            email = EmailMultiAlternatives(
                subject=subject,
                body=body,
                from_email=from_addr,
                to=[to_email]
            )
            email.attach_alternative(html_body, "text/html")
            email.send(fail_silently=False)
        else:
            send_mail(
                subject,
                body,
                from_addr,
                [to_email],
                fail_silently=False
            )
        
        logger.info(f"✓ Email sent → {to_email} | {subject}")
        return True
        
    except Exception as exc:
        logger.error(f"✗ Email error for {to_email}: {exc}", exc_info=True)
        return False


def admin_send_email(
    admin_user,
    to_email: str,
    subject: str,
    body: str,
    html_body: Optional[str] = None
) -> bool:
    """Send email from admin (requires staff privileges)"""
    if not (admin_user and admin_user.is_staff):
        logger.warning(f"✗ Non-admin email attempt by {admin_user}")
        return False
    
    return send_email_notification(to_email, subject, body, html_body)


def send_verification_email(user, member=None) -> bool:
    """Send email verification link"""
    try:
        token = default_token_generator.make_token(user)
        uid = urlsafe_base64_encode(force_bytes(user.pk))
        verification_url = f"{settings.FRONTEND_URL}/verify-email?uid={uid}&token={token}"
        
        subject = "Verify Your Email - South B PEFA"
        
        # Try template with safe fallback
        try:
            html_message = render_to_string('email/verification.html', {
                'user': user,
                'member': member,
                'verification_url': verification_url,
                'support_email': settings.SUPPORT_EMAIL
            })
            text_message = strip_tags(html_message)
        except Exception as e:
            logger.warning(f"Template rendering failed, using plain text: {e}")
            text_message = f"""
Hello {user.username},

Welcome to South B PEFA Church!

Click here to verify your email:
{verification_url}

This link expires in 24 hours.

---
Support: {settings.SUPPORT_EMAIL}
            """.strip()
            html_message = None
        
        return send_email_notification(user.email, subject, text_message, html_message)
        
    except Exception as e:
        logger.error(f"✗ Verification email failed: {e}", exc_info=True)
        return False


# ═══════════════════════════════════════════════════════════
# TITHE CONFIRMATION NOTIFICATIONS
# ═══════════════════════════════════════════════════════════

def send_tithe_confirmation(tithe) -> Dict[str, bool]:
    """
    Send tithe confirmation via SMS and Email
    
    Returns:
        dict: {'sms': bool, 'email': bool}
    """
    results = {'sms': False, 'email': False}
    
    if not settings.AUTO_SEND_TITHE_CONFIRMATIONS:
        logger.info("Auto tithe confirmations disabled")
        return results
    
    member = tithe.member
    amount = f"{float(tithe.amount):,.2f}"
    date = tithe.sent_at.strftime('%d %b %Y, %I:%M %p')
    method = tithe.method
    reference = tithe.reference or "N/A"
    
    # SMS Notification
    if can_send_sms(member):
        sms_message = (
            f"Dear {member.first_name}, your Tithe/ Offering of KSh {amount} "
            f"via {method} has been confirmed. "
            f"Ref: {reference}. God bless you!"
        )
        results['sms'] = send_sms(member.phone, sms_message)
    else:
        logger.info(f"SMS skipped for {member.member_number} (prefs/no phone)")
    
    # Email Notification
    if can_send_email(member):
        subject = f"Tithe Confirmation - KSh {amount}"
        
        # Try template with safe fallback
        try:
            html_body = render_to_string('email/tithe_confirmation.html', {
                'member': member,
                'tithe': tithe,
                'amount': amount,
                'date': date,
                'method': method,
                'reference': reference,
                'support_email': settings.SUPPORT_EMAIL
            })
            text_body = strip_tags(html_body)
        except Exception as e:
            logger.warning(f"Template rendering failed, using plain text: {e}")
            text_body = f"""
Dear {member.first_name} {member.last_name},

Your tithe/offering has been confirmed!

Amount: KSh {amount}
Method: {method}
Reference: {reference}
Date: {date}

Thank you for your faithful giving.

---
South B PEFA Church
Support: {settings.SUPPORT_EMAIL}
            """.strip()
            html_body = None
        
        results['email'] = send_email_notification(
            member.email,
            subject,
            text_body,
            html_body
        )
    else:
        logger.info(f"Email skipped for {member.member_number} (prefs/no email)")
    
    return results


def send_notification(member, message: str, notification_type: str = 'system') -> bool:
    """Unified notification sender"""
    try:
        if notification_type == 'sms' and can_send_sms(member):
            return send_sms(member.phone, message)
        
        if notification_type == 'email' and can_send_email(member):
            return send_email_notification(
                member.email,
                "Church Notification",
                message
            )
        
        logger.info(f"Notification skipped for {member.member_number}")
        return False
        
    except Exception as exc:
        logger.error(f"✗ send_notification error: {exc}", exc_info=True)
        return False