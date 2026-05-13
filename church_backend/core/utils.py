# core/utils.py
import ipaddress
from functools import wraps
from django_ratelimit.decorators import ratelimit
from django.conf import settings
from django.http import JsonResponse
from django.core.signing import TimestampSigner, BadSignature, SignatureExpired
from django.utils.http import urlsafe_base64_encode, urlsafe_base64_decode
from django.utils.encoding import force_bytes, force_str
from rest_framework.views import APIView
from django.core.cache import cache
from django.contrib.auth.tokens import PasswordResetTokenGenerator

import logging

logger = logging.getLogger(__name__)


# ── Safaricom IP ranges (production) ─────────────────────────────────────────
_SAFARICOM_NETWORKS = [
    ipaddress.ip_network("196.201.214.200/29"),
    ipaddress.ip_network("196.201.214.206/23"),
    ipaddress.ip_network("196.201.213.100/29"),
    ipaddress.ip_network("196.201.214.0/24"),
]


def _get_client_ip(request):
    forwarded = request.META.get("HTTP_X_FORWARDED_FOR")
    if forwarded:
        return forwarded.split(",")[0].strip()
    return request.META.get("REMOTE_ADDR", "")


def validate_safaricom_ip(request):
    """
    Returns (True, None) if the request is from a Safaricom IP or sandbox mode.
    Returns (False, Response) with a 403 if the IP is not allowed in production.
    """
    if settings.MPESA_ENVIRONMENT == "sandbox" or settings.DEBUG:
        return True, None

    client_ip = _get_client_ip(request)
    try:
        addr = ipaddress.ip_address(client_ip)
        if any(addr in net for net in _SAFARICOM_NETWORKS):
            return True, None
    except ValueError:
        pass

    logger.warning(f"M-Pesa callback blocked from non-Safaricom IP: {client_ip}")
    from rest_framework.response import Response
    return False, Response(status=403)


# -------------------------------
# Token Generator for Email Verification
# -------------------------------
class EmailVerificationTokenGenerator(PasswordResetTokenGenerator):
    """Custom token generator for email verification"""
    def _make_hash_value(self, user, timestamp):
        return f"{user.pk}{timestamp}{user.is_active}"


email_token_generator = EmailVerificationTokenGenerator()


# -------------------------------
# GLOBAL RATE LIMIT EXCEEDED VIEW
# -------------------------------
def ratelimit_exceeded_view(request, exception=None):
    """Custom view for rate limit exceeded responses"""
    return JsonResponse(
        {"detail": "Too many requests. Please try again later."},
        status=429
    )


# -------------------------------
# LOGIN ATTEMPT TRACKING
# -------------------------------
def track_failed_login(ip_address):
    """Increment failed login attempts for an IP address"""
    cache_key = f'login_fails:{ip_address}'
    current_fails = cache.get(cache_key, 0)
    cache.set(cache_key, current_fails + 1, timeout=3600)  # 1 hour
    logger.warning(f"Failed login from {ip_address}. Total: {current_fails + 1}")
    return current_fails + 1


def clear_failed_logins(ip_address):
    """Clear failed login attempts after successful login"""
    cache_key = f'login_fails:{ip_address}'
    cache.delete(cache_key)
    logger.info(f"Cleared failed attempts for {ip_address}")


def get_failed_login_count(ip_address):
    """Get the number of failed login attempts"""
    cache_key = f'login_fails:{ip_address}'
    return cache.get(cache_key, 0)


# -------------------------------
# IMPROVED CONDITIONAL RATE LIMIT
# -------------------------------
def conditional_ratelimit(rate='5/m', key='ip', block=True):
    """
    Smart rate limiting that:
    - Skips staff users entirely
    - Blocks login endpoints after 5 failed attempts
    - Soft-limits other endpoints for non-staff users
    
    Usage:
        @conditional_ratelimit('10/h')
        def my_view(request):
            ...
    """
    def decorator(view_func):
        @wraps(view_func)
        def _wrapped_view(*args, **kwargs):
            # Extract request (works for both FBV and CBV)
            if hasattr(args[0], 'request'):  # CBV
                request = args[0].request
            else:  # FBV
                request = args[0]

            # ✅ Skip all rate limiting for authenticated staff
            if request.user.is_authenticated and request.user.is_staff:
                return view_func(*args, **kwargs)

            # ✅ Check if this is a login endpoint
            is_login_endpoint = (
                request.path in ['/api/auth/login/', '/api/auth/admin-login/'] 
                and request.method == 'POST'
            )

            if is_login_endpoint:
                # ✅ Use separate tracking for login attempts
                ip_address = request.META.get('REMOTE_ADDR', '')
                failed_count = get_failed_login_count(ip_address)
                
                if failed_count >= 5:
                    logger.warning(f"Login blocked for {ip_address} (5+ failures)")
                    return JsonResponse(
                        {"detail": "Too many failed login attempts. Try again in 1 hour."},
                        status=429
                    )
                
                # Allow the attempt but don't apply rate limit
                # (failed_count will be tracked by login view)
                return view_func(*args, **kwargs)

            # ✅ Apply standard rate limiting for non-staff users
            rate_limited_view = ratelimit(
                key=key, 
                rate=rate, 
                block=block
            )(view_func)
            
            return rate_limited_view(*args, **kwargs)

        return _wrapped_view
    return decorator


# -------------------------------
# HELPER: Check if request was rate limited
# -------------------------------
def was_rate_limited(request):
    """
    Check if the current request was rate limited
    Use after applying @ratelimit decorator
    """
    return getattr(request, 'limited', False)