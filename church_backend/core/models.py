from django.db import models
from django.db.models import Q 
from django.contrib.auth.models import User
from django.core.validators import MinValueValidator

from decimal import Decimal   
from django.db.models.signals import pre_save
from django.dispatch import receiver
from django.core.exceptions import ValidationError

from core.services.messenger import send_tithe_confirmation  # you'll swap impls below


class Member(models.Model):
    ROLE_CHOICES = [
        ('ADMIN', 'Admin'),
        ('MEMBER', 'Member'),
    ]
    SALUTATION_CHOICES = [
        ('Mr', 'Mr'),
        ('Mrs', 'Mrs'),
        ('Miss', 'Miss'),
        ('Dr', 'Dr'),
        ('Rev', 'Rev'),
        ('Prof', 'Prof'),
    ]

    MARITAL_STATUS_CHOICES = [
        ('Single', 'Single'),
        ('Married', 'Married'),
        ('Divorced', 'Divorced'),
        ('Widowed', 'Widowed'),
    ]

    user = models.OneToOneField(User, on_delete=models.CASCADE, related_name='member')
    
    #  fields
    email_notifications = models.BooleanField(default=True)
    sms_notifications = models.BooleanField(default=True)
   
    profile_picture = models.ImageField(upload_to='profile_pics/', blank=True, null=True)
    member_number = models.AutoField(primary_key=True)
    salutation = models.CharField(max_length=5, choices=SALUTATION_CHOICES)
    first_name = models.CharField(max_length=30)
    middle_name = models.CharField(max_length=30, blank=True, null=True)
    last_name = models.CharField(max_length=30)
    phone = models.CharField(max_length=20)
    email = models.EmailField()
    id_number = models.CharField(max_length=20, blank=True, null=True)
    marital_status = models.CharField(max_length=10, choices=MARITAL_STATUS_CHOICES)
    city = models.CharField(max_length=50)
    address = models.CharField(max_length=100)
    postal_code = models.CharField(max_length=10)
    joined_at = models.DateField(auto_now_add=True)
    is_verified = models.BooleanField(default=False)
    role = models.CharField(max_length=20, choices=ROLE_CHOICES, default="MEMBER")
    
    THEME_CHOICES = [('light','Light'), ('dark','Dark'), ('system','System')]
    theme = models.CharField(max_length=10, default='light', choices=THEME_CHOICES)

    LANG_CHOICES = [('en','English'), ('sw','Swahili'), ('fr','French')]
    language = models.CharField(max_length=10, default='en', choices=LANG_CHOICES)
        
    def full_name(self):
        parts = [self.salutation, self.first_name, self.middle_name, self.last_name]
        return " ".join([p for p in parts if p]).strip()

    def __str__(self):
        return self.full_name()


class Tithe(models.Model):
    PAYMENT_METHODS = [
        ('M-Pesa', 'M-Pesa'),
        ('Bank', 'Bank'),
        ('Cash', 'Cash'),
    ]

    STATUS_CHOICES = [
        ('Pending', 'Pending'),
        ('Confirmed', 'Confirmed'),
        ('Voided', 'Voided'),
    ]

    member = models.ForeignKey(Member, on_delete=models.CASCADE, related_name='tithes')
    amount = models.DecimalField(max_digits=10, decimal_places=2, validators=[MinValueValidator(Decimal('1.00'))])
    method = models.CharField(max_length=20, choices=PAYMENT_METHODS)
    reference = models.CharField(max_length=100, blank=True, null=True)
    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default="Pending")
    sent_at = models.DateTimeField(auto_now_add=True)
    mpesa_transaction = models.OneToOneField(
        'MpesaTransaction', 
        on_delete=models.SET_NULL, 
        null=True, 
        blank=True,
        related_name='tithe_payment'
    )
    
    class Meta:
        ordering = ['-sent_at']
        indexes = [
            models.Index(fields=['sent_at']),
            models.Index(fields=['status']),
            models.Index(fields=['method']),
        ]
        constraints = [
            models.UniqueConstraint(
                fields=['method','reference'],
                name='uniq_method_reference_when_present',
                condition=Q(reference__isnull=False) & ~Q(reference='')
            )
        ]

    def __str__(self):
        return f"{self.member.full_name()} - {self.amount} KES via {self.method}"
    
class TitheConfirmation(models.Model):
    tithe = models.ForeignKey(Tithe, on_delete=models.CASCADE)
    sent_sms = models.BooleanField(default=False)
    sent_email = models.BooleanField(default=False)
    created_at = models.DateTimeField(auto_now_add=True)

class Notification(models.Model):
    NOTIFICATION_TYPE = [
        ('sms', 'SMS'),
        ('email', 'Email'),
    ]

    member = models.ForeignKey(Member, on_delete=models.CASCADE)
    message = models.TextField()
    type = models.CharField(max_length=10, choices=NOTIFICATION_TYPE)
    sent_at = models.DateTimeField(auto_now_add=True)
    is_read = models.BooleanField(default=False)
    
    def __str__(self):
        return f"{self.type.upper()} to {self.member.member_number} at {self.sent_at}"

class Notice(models.Model):
    TARGET_CHOICES = [
        ('ALL', 'All Members'),
        ('STAFF', 'Staff Only'),
        ('NON_STAFF', 'Members Only')
    ]
    FORMAT_CHOICES = [
        ('PLAIN', 'Plain Text'),
        ('HTML', 'HTML'),
        ('MARKDOWN', 'Markdown'),
    ]
    format = models.CharField(max_length=10, choices=FORMAT_CHOICES, default='PLAIN')
    attachments = models.FileField(upload_to='notice_attachments/', blank=True, null=True)
    target = models.CharField(max_length=10, choices=TARGET_CHOICES, default='ALL')
    expires_at = models.DateTimeField(null=True, blank=True)
    title = models.CharField(max_length=255)
    body = models.TextField()
    poster = models.ImageField(upload_to='notices/', blank=True, null=True)
    event_date = models.DateTimeField(blank=True, null=True)
    posted_by = models.ForeignKey(User, on_delete=models.CASCADE, related_name='posted_notices')
    created_at = models.DateTimeField(auto_now_add=True)
    is_important = models.BooleanField(default=False)
     
    def __str__(self):
        return f"{self.title} ({self.created_at.strftime('%Y-%m-%d')})"
    
    
class NoticeRead(models.Model):
    notice = models.ForeignKey('Notice', on_delete=models.CASCADE)
    user = models.ForeignKey(User, on_delete=models.CASCADE)
    read_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=['notice','user'], name='unique_notice_user')
        ]
        ordering = ['-read_at']

    def __str__(self):
        return f"{self.user.username} read {self.notice.title}"

class Message(models.Model):
    parent = models.ForeignKey('self', null=True, blank=True, on_delete=models.CASCADE)
    is_response = models.BooleanField(default=False)
    sender = models.ForeignKey(User, related_name="sent_messages", on_delete=models.CASCADE)
    recipient = models.ForeignKey(User, related_name="received_messages", on_delete=models.CASCADE)
    subject = models.CharField(max_length=255)
    body = models.TextField()
    sent_at = models.DateTimeField(auto_now_add=True)
    is_read = models.BooleanField(default=False)

    def __str__(self):
        return f"{self.subject} — from {self.sender.username} to {self.recipient.username}"
    
    class Meta:
        ordering = ['-sent_at']
        indexes = [
            models.Index(fields=['recipient','is_read','sent_at']),
            models.Index(fields=['sender','sent_at']),
        ]
    
class SystemSetting(models.Model):
    key = models.CharField(max_length=100, unique=True)
    value = models.JSONField()
    
    @classmethod
    def get(cls, key, default=None):
        try:
            return cls.objects.get(key=key).value
        except cls.DoesNotExist:
            return default
            
    @classmethod
    def set(cls, key, value):
        setting, created = cls.objects.get_or_create(key=key)
        setting.value = value
        setting.save()
        return setting        
    

class MpesaTransaction(models.Model):
    """
    Tracks all M-Pesa transactions for audit and reconciliation
    """
    TRANSACTION_STATUS = [
        ('pending', 'Pending'),
        ('completed', 'Completed'),
        ('failed', 'Failed'),
        ('cancelled', 'Cancelled'),
    ]
    
    # M-Pesa provided fields
    merchant_request_id = models.CharField(max_length=50, unique=True, blank=True, null=True)
    checkout_request_id = models.CharField(max_length=50, unique=True, blank=True, null=True)
    mpesa_receipt_number = models.CharField(max_length=20, blank=True, null=True)
    phone_number = models.CharField(max_length=15)
    amount = models.DecimalField(max_digits=10, decimal_places=2, validators=[MinValueValidator(Decimal('1.00'))])
    transaction_date = models.DateTimeField(blank=True, null=True)
    
    # Internal tracking
    member = models.ForeignKey(Member, on_delete=models.SET_NULL, null=True, blank=True)
    
    # Status and timestamps
    status = models.CharField(max_length=10, choices=TRANSACTION_STATUS, default='pending')
    result_code = models.IntegerField(blank=True, null=True)
    result_description = models.TextField(blank=True)
    
    # M-Pesa callback data (for debugging)
    callback_metadata = models.JSONField(default=dict, blank=True)
    
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['-created_at']
        indexes = [
            models.Index(fields=['merchant_request_id']),
            models.Index(fields=['checkout_request_id']),
            models.Index(fields=['mpesa_receipt_number']),
            models.Index(fields=['phone_number']),
            models.Index(fields=['status']),
        ]
        constraints = [
            models.UniqueConstraint(
                fields=['mpesa_receipt_number'],
                name='uniq_mpesa_receipt_when_present',
                condition=Q(mpesa_receipt_number__isnull=False) & ~Q(mpesa_receipt_number='')
            )
        ]
    def __str__(self):
        return f"MPesa {self.merchant_request_id} - {self.amount}"

class PaymentConfiguration(models.Model):
    """
    Stores M-Pesa configuration settings
    """
    key = models.CharField(max_length=50, unique=True)
    value = models.TextField()
    description = models.TextField(blank=True)
    is_active = models.BooleanField(default=True)
    
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    def __str__(self):
        return self.key
    

class AuditLog(models.Model):
    """Immutable record of admin actions on financial and sensitive data."""
    actor = models.ForeignKey(
        User, null=True, on_delete=models.SET_NULL, related_name="audit_logs"
    )
    action = models.CharField(max_length=100)
    target_model = models.CharField(max_length=50)
    target_id = models.CharField(max_length=50, blank=True)
    old_value = models.JSONField(null=True, blank=True)
    new_value = models.JSONField(null=True, blank=True)
    ip_address = models.GenericIPAddressField(null=True, blank=True)
    user_agent = models.CharField(max_length=300, blank=True)
    timestamp = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-timestamp"]
        indexes = [
            models.Index(fields=["actor", "timestamp"]),
            models.Index(fields=["target_model", "target_id"]),
            models.Index(fields=["action"]),
        ]

    def __str__(self):
        return f"{self.actor} | {self.action} | {self.target_model}:{self.target_id}"

    @classmethod
    def log(cls, request, action, target_model, target_id="", old_value=None, new_value=None):
        """Convenience method for logging from views."""
        from core.utils import _get_client_ip
        try:
            cls.objects.create(
                actor=request.user if request.user.is_authenticated else None,
                action=action,
                target_model=target_model,
                target_id=str(target_id),
                old_value=old_value,
                new_value=new_value,
                ip_address=_get_client_ip(request),
                user_agent=request.META.get("HTTP_USER_AGENT", "")[:300],
            )
        except Exception as e:
            import logging
            logging.getLogger(__name__).error(f"AuditLog.log failed: {e}")


@receiver(pre_save, sender=Tithe)
def tithe_status_guard_and_confirm(sender, instance: Tithe, **kwargs):
    """
    - If a tithe transitions to Confirmed -> send confirmation (SMS/email) once.
    - Prevent reverting from Confirmed -> anything else (business rule).
    """
    if not instance.pk:
        return  # new record, nothing to compare yet

    try:
        old = Tithe.objects.get(pk=instance.pk)
    except Tithe.DoesNotExist:
        return

    old_status = old.status
    new_status = instance.status

    # 1) Prevent reverting a confirmed tithe (optional but recommended)
    if old_status == "Confirmed" and new_status != "Confirmed":
        raise ValidationError("A confirmed tithe cannot be reverted.")

    # 2) Fire confirmation only on first transition to Confirmed
    if old_status != "Confirmed" and new_status == "Confirmed":
        # ensure sent_at exists
        if not instance.sent_at:
            from django.utils import timezone
            instance.sent_at = timezone.now()

        # send confirmations (SMS + email). Make this method idempotent if needed.
        try:
            send_tithe_confirmation(instance)
        except Exception as e:
            import logging
            logging.getLogger(__name__).error(f"Tithe confirm notify failed (id={instance.pk}): {e}")
            
            
