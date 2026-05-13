# core/views_c2b.py
import datetime
import logging
from decimal import Decimal
from django.conf import settings
from django.utils import timezone
from django.views.decorators.csrf import csrf_exempt
from django.utils.decorators import method_decorator
from rest_framework.views import APIView
from rest_framework.permissions import AllowAny
from rest_framework.response import Response

from core.models import Member, MpesaTransaction, Tithe
from core.tasks import send_tithe_notifications
from core.utils import validate_safaricom_ip

logger = logging.getLogger(__name__)


def _parse_mpesa_timestamp(ts: str):
    """Parse M-Pesa timestamp format YYYYMMDDHHMMSS"""
    try:
        dt = datetime.datetime.strptime(ts, "%Y%m%d%H%M%S")
        return timezone.make_aware(dt, timezone.get_default_timezone()) if timezone.is_naive(dt) else dt
    except Exception:
        return timezone.now()


def _save_payment_from_c2b(payload: dict):
    """
    Maps Daraja C2B payload to models
    Idempotent via unique constraint on mpesa_receipt_number
    
    Returns:
        tuple: (tithe, created_bool)
    """
    trans_id = payload.get("TransID")              # M-Pesa receipt
    trans_time = payload.get("TransTime")          # YYYYMMDDHHMMSS
    amount = payload.get("TransAmount")
    msisdn = payload.get("MSISDN")                 # Customer phone
    ref = payload.get("BillRefNumber") or ""       # Member number or reference
    short_code = payload.get("BusinessShortCode")
    
    # Resolve member
    member = None
    if ref:
        try:
            # Try as member_number first
            member = Member.objects.filter(member_number=ref).first()
            
            # Fallback to phone search
            if not member:
                member = Member.objects.filter(phone__icontains=ref[-9:]).first()
        except Exception as e:
            logger.warning(f"Member resolution error: {e}")
    
    # Create/update transaction
    tx, tx_created = MpesaTransaction.objects.get_or_create(
        mpesa_receipt_number=trans_id,
        defaults={
            "merchant_request_id": None,
            "checkout_request_id": None,
            "phone_number": msisdn or "",
            "amount": Decimal(str(amount or "0")),
            "transaction_date": _parse_mpesa_timestamp(trans_time) if trans_time else timezone.now(),
            "member": member,
            "status": "completed",
            "result_code": 0,
            "result_description": "C2B Confirmation",
            "callback_metadata": payload,
        },
    )
    
    if not tx_created:
        logger.info(f"Transaction {trans_id} already exists")
    
    # Create/update tithe
    tithe, created = Tithe.objects.get_or_create(
        method="M-Pesa",
        reference=trans_id,
        defaults={
            "member": member,
            "amount": Decimal(str(amount or "0")),
            "status": "Confirmed",
            "sent_at": tx.transaction_date or timezone.now(),
            "mpesa_transaction": tx,
        },
    )
    
    # Update if existed but was pending
    if not created and tithe.status != "Confirmed":
        tithe.status = "Confirmed"
        tithe.save(update_fields=["status"])
    
    # Link transaction if missing
    if tithe.mpesa_transaction_id != tx.id:
        tithe.mpesa_transaction = tx
        tithe.save(update_fields=["mpesa_transaction"])
    
    return tithe, created


@method_decorator(csrf_exempt, name="dispatch")
class C2BValidationView(APIView):
    """
    Optional external validation endpoint
    Must respond within ~8 seconds
    """
    permission_classes = [AllowAny]
    authentication_classes = []

    def post(self, request):
        allowed, err = validate_safaricom_ip(request)
        if not allowed:
            return err

        data = request.data or {}
        logger.info(f"C2B Validation received: {data}")

        try:
            # Example: Validate member exists
            bill_ref = data.get("BillRefNumber")
            if bill_ref:
                exists = Member.objects.filter(member_number=bill_ref).exists()
                if not exists:
                    logger.warning(f"Member {bill_ref} not found - rejecting")
                    return Response({
                        "ResultCode": "C2B00012",
                        "ResultDesc": "Invalid Member Number"
                    }, status=200)
            
            # Accept by default
            logger.info("C2B Validation: Accepted")
            return Response({
                "ResultCode": "0",
                "ResultDesc": "Accepted"
            }, status=200)
            
        except Exception as e:
            logger.error(f"C2B Validation error: {e}", exc_info=True)
            # Fail closed (reject)
            return Response({
                "ResultCode": "C2B00016",
                "ResultDesc": "System Error"
            }, status=200)


@method_decorator(csrf_exempt, name="dispatch")
class C2BConfirmationView(APIView):
    """
    Confirmation callback - always sent for successful payments
    Must ACK with ResultCode=0
    """
    permission_classes = [AllowAny]
    authentication_classes = []

    def post(self, request):
        allowed, err = validate_safaricom_ip(request)
        if not allowed:
            return err

        data = request.data or {}
        logger.info(f"C2B Confirmation received: {data}")
        
        try:
            tithe, created = _save_payment_from_c2b(data)
            
            # ✅ FIXED: Queue notifications asynchronously
            if tithe.method in ("M-Pesa", "Bank") and tithe.status == "Confirmed":
                try:
                    # Use .delay() for async execution
                    send_tithe_notifications.delay(tithe.id)
                    logger.info(f"✓ Queued notifications for tithe {tithe.id}")
                except Exception as e:
                    # Don't fail the callback if notification queueing fails
                    logger.error(f"✗ Failed to queue notifications: {e}")
            
            # ✅ Always ACK Safaricom (to avoid retries)
            return Response({
                "ResultCode": 0,
                "ResultDesc": "Success"
            }, status=200)
            
        except Exception as e:
            logger.error(f"✗ C2B Confirmation error: {e}", exc_info=True)
            # ACK anyway to avoid retry storm
            return Response({
                "ResultCode": 0,
                "ResultDesc": "Success"
            }, status=200)