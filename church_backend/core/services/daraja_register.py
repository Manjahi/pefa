# core/services/daraja_register.py
import requests, logging
from django.conf import settings
from .mpesa import MpesaGateway  # uses your token helper

logger = logging.getLogger(__name__)

def register_c2b_urls():
    """
    Registers Validation & Confirmation URLs for your C2B shortcode.
    Run this in sandbox as often as you like; prod is typically one-time.
    """
    gateway = MpesaGateway()
    access_token = gateway.get_access_token()
    if not access_token:
        logger.error("No access token — cannot register C2B URLs")
        return None

    url = f"{gateway.base_url}/mpesa/c2b/v1/registerurl"
    payload = {
        "ShortCode": str(getattr(settings, "MPESA_C2B_SHORTCODE")),
        "ResponseType": getattr(settings, "MPESA_C2B_RESPONSE_TYPE", "Completed"),
        "ConfirmationURL": getattr(settings, "MPESA_C2B_CONFIRMATION_URL"),
        "ValidationURL": getattr(settings, "MPESA_C2B_VALIDATION_URL"),
    }
    headers = {"Authorization": f"Bearer {access_token}", "Content-Type": "application/json"}

    resp = requests.post(url, json=payload, headers=headers, timeout=20)
    try:
        resp.raise_for_status()
        logger.info("C2B URLs registered: %s", resp.json())
        return resp.json()
    except Exception as e:
        logger.error("Register C2B URLs failed: %s | body=%s", e, getattr(resp, "text", ""))
        return None
