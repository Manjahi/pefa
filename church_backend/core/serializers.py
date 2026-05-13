import json
import re, logging
from django.conf import settings
from rest_framework import serializers
from django.contrib.auth.models import User
from django.contrib.auth.models import Group
from django.db.models import Sum 
from .models import (Member, NoticeRead, Tithe,
    Notification, Notice, Message,
    SystemSetting, MpesaTransaction
    )
from django.contrib.auth.password_validation import validate_password
from django.contrib.auth.tokens import PasswordResetTokenGenerator
from django.utils.encoding import smart_str, force_bytes
from django.utils.http import urlsafe_base64_encode, urlsafe_base64_decode
from django.contrib.auth import get_user_model
from decimal import Decimal

from django.core.mail import send_mail
from django.template.loader import render_to_string
from django.utils.html import strip_tags
from django.utils.http import urlsafe_base64_encode
from django.utils.encoding import force_bytes
from django.contrib.auth.tokens import default_token_generator

logger = logging.getLogger(__name__)

# backend/core/serializers.py
# ✅ FIXED: Remove role parameter entirely from public registration

class RegisterSerializer(serializers.ModelSerializer):
    username = serializers.CharField(write_only=True)
    password = serializers.CharField(
        write_only=True, 
        validators=[validate_password], 
        style={'input_type': 'password'}
    )
    email = serializers.EmailField()
    
    # ✅ REMOVED: role field completely
    
    class Meta:
        model = Member
        fields = (
            'username', 'password', 'salutation', 'first_name', 'middle_name',
            'last_name', 'phone', 'email', 'marital_status', 'city', 'address',
            'postal_code', 'id_number'
        )

    def create(self, validated_data):
        username = validated_data.pop('username')
        password = validated_data.pop('password')
        email = validated_data.get('email', '')

        # Check if user already exists
        if User.objects.filter(username=username).exists():
            raise serializers.ValidationError({"username": "Username already taken."})
        if User.objects.filter(email=email).exists():
            raise serializers.ValidationError({"email": "Email already registered."})

        # ✅ SECURE: Always create as regular user (no is_staff)
        user = User.objects.create_user(
            username=username, 
            email=email,
            password=password,
            is_active=False,  # Requires email verification
            is_staff=False,   # ✅ Explicitly set to False
            is_superuser=False  # ✅ Explicitly set to False
        )
        
        # ✅ SECURE: Always add to Member group
        member_group, _ = Group.objects.get_or_create(name='Member')
        user.groups.add(member_group)

        # ✅ SECURE: Always create as MEMBER role
        validated_data['role'] = 'MEMBER'
        member = Member.objects.create(user=user, **validated_data)
        
        # Send verification email
        self.send_verification_email(user, member)
        
        return member

    def send_verification_email(self, user, member):
        """Send email verification link"""
        try:
            token = default_token_generator.make_token(user)
            uid = urlsafe_base64_encode(force_bytes(user.pk))
            
            verification_url = f"{settings.FRONTEND_URL}/verify-email?uid={uid}&token={token}"
            
            subject = "Verify Your Email Address - Church App"
            html_message = render_to_string('email/verification.html', {
                'user': user,
                'member': member,
                'verification_url': verification_url,
                'support_email': settings.SUPPORT_EMAIL
            })
            text_message = strip_tags(html_message)
            
            send_mail(
                subject,
                text_message,
                settings.DEFAULT_FROM_EMAIL,
                [user.email],
                html_message=html_message,
                fail_silently=False
            )
            
            logger.info(f"Verification email sent to {user.email}")
            
        except Exception as e:
            logger.error(f"Failed to send verification email: {e}")
            # Don't raise error - user is created but not activated
            
class EmailVerificationSerializer(serializers.Serializer):
    """Serializer for email verification"""
    uid = serializers.CharField()
    token = serializers.CharField()

    def validate(self, attrs):
        try:
            uid = smart_str(urlsafe_base64_decode(attrs['uid']))
            self.user = User.objects.get(pk=uid)
        except (User.DoesNotExist, ValueError, TypeError):
            raise serializers.ValidationError({"detail": "Invalid verification link."})

        if not default_token_generator.check_token(self.user, attrs['token']):
            raise serializers.ValidationError({"detail": "Verification link invalid or expired."})

        return attrs

    def activate_user(self):
        """Activate the user after email verification"""
        self.user.is_active = True
        self.user.save()
        return self.user
    
class PasswordResetRequestSerializer(serializers.Serializer):
    email = serializers.EmailField()


class PasswordResetConfirmSerializer(serializers.Serializer):
    uid   = serializers.CharField()
    token = serializers.CharField()
    new_password = serializers.CharField(write_only=True, validators=[validate_password])

    # no validate_* needed – checks happen in the view.


class PasswordChangeSerializer(serializers.Serializer):
    old_password = serializers.CharField(write_only=True)
    new_password = serializers.CharField(write_only=True, validators=[validate_password])
    

class UserSerializer(serializers.ModelSerializer):
    class Meta:
        model = User
        fields = ['username', 'email']

class AdminProfileSerializer(serializers.ModelSerializer):
    profile_picture = serializers.SerializerMethodField()
    role = serializers.SerializerMethodField()
    is_superadmin = serializers.SerializerMethodField()
    
    class Meta:
        model = User
        fields = [
            'id', 'username', 'email', 'first_name', 'last_name',
            'role', 'is_staff', 'is_superadmin', 'is_active',
            'date_joined', 'last_login', 'profile_picture'
        ]
        read_only_fields = ['id', 'username', 'is_staff', 'date_joined', 'last_login']
    
    def get_role(self, obj):
        """Return user role"""
        if obj.is_superuser:
            return 'superadmin'
        return 'admin' if obj.is_staff else 'member'
    
    def get_is_superadmin(self, obj):
        """Check if user is superadmin"""
        return obj.is_superuser
    
    def get_profile_picture(self, obj):
        """Get profile picture URL from related Member if exists"""
        try:
            if hasattr(obj, 'member') and obj.member.profile_picture:
                request = self.context.get('request')
                if request:
                    return request.build_absolute_uri(obj.member.profile_picture.url)
                return obj.member.profile_picture.url
        except Exception:
            pass
        return None
    
    def update(self, instance, validated_data):
        """Update user instance"""
        # Update user fields
        for attr, value in validated_data.items():
            setattr(instance, attr, value)
        instance.save()
        
        # Handle profile picture if uploaded
        request = self.context.get('request')
        if request and request.FILES.get('profile_picture'):
            try:
                if hasattr(instance, 'member'):
                    member = instance.member
                    if member.profile_picture:
                        member.profile_picture.delete(save=False)
                    member.profile_picture = request.FILES['profile_picture']
                    member.save()
            except Exception as e:
                logger.warning(f"Could not update profile picture: {e}")
        
        return instance

class MemberSerializer(serializers.ModelSerializer):
    user = UserSerializer(read_only=True)
    profile_picture = serializers.ImageField(required=False)
    is_staff = serializers.BooleanField(source='user.is_staff', read_only=True)
    user_status = serializers.BooleanField(source='user.is_active', read_only=True)
    full_name = serializers.SerializerMethodField()
    def get_full_name(self, obj): return obj.full_name()
    
    class Meta:
        model = Member
        fields = [
            'member_number', 'salutation', 'first_name', 'middle_name', 'last_name',
            'full_name', 'phone', 'email', 'id_number', 'marital_status', 'city',
            'address', 'postal_code', 'joined_at', 'is_verified', 'role',
            'email_notifications', 'sms_notifications', 'theme', 'language',
            'profile_picture', 'user', 'is_staff', 'user_status'
        ]
        read_only_fields = ['member_number', 'joined_at']

    
class TitheSerializer(serializers.ModelSerializer):
    member = MemberSerializer(read_only=True)
    mpesa_receipt = serializers.CharField(source='mpesa_transaction.mpesa_receipt_number', read_only=True)
    
    class Meta:
        model = Tithe
        fields = [
            'id', 'member', 'amount', 'method', 'reference', 'status', 'sent_at',
            'mpesa_transaction', 'mpesa_receipt'
        ]

class TitheExportSerializer(serializers.ModelSerializer):
    name = serializers.SerializerMethodField()
    def get_name(self, obj): return obj.member.full_name()
    
    member_number = serializers.CharField(source='member.member_number', read_only=True)
    date = serializers.DateTimeField(source='sent_at', format='%Y-%m-%d %H:%M')

    class Meta:
        model = Tithe
        fields = ['name', 'member_number', 'amount', 'date', 'method', 'status']

class NotificationSerializer(serializers.ModelSerializer):
    member = MemberSerializer(read_only=True)

    class Meta:
        model = Notification
        fields = '__all__'

class NotificationSendSerializer(serializers.Serializer):
    recipients = serializers.ListField(
        child=serializers.CharField(), required=False,
        help_text='List of member_numbers. Omit or send ["all"] for everyone.'
    )
    type = serializers.ListField(
        child=serializers.ChoiceField(choices=['sms', 'email']),
        help_text='One or both of ["sms", "email"]'
    )
    message = serializers.CharField(max_length=500)
    
User = get_user_model()

class NoticeSerializer(serializers.ModelSerializer):
    posted_by_name = serializers.CharField(source='posted_by.username', read_only=True)
    read_count = serializers.SerializerMethodField()
    total_members = serializers.SerializerMethodField()
    format = serializers.ChoiceField(choices=Notice.FORMAT_CHOICES)
    target = serializers.ChoiceField(choices=Notice.TARGET_CHOICES)
    is_read = serializers.SerializerMethodField()
    
    class Meta:
        model = Notice
        fields = [
            'id', 'title', 'body', 'created_at', 'posted_by_name',
            'is_important', 'read_count', 'total_members','is_read',
            'format','target','poster','attachments','event_date'
            ,'expires_at'
        ]
        read_only_fields = ['created_at', 'posted_by_name']

    def get_is_read(self, obj):
        """Check if current user has read this notice"""
        request = self.context.get('request')
        if request and request.user.is_authenticated:
            return NoticeRead.objects.filter(
                notice=obj,
                user=request.user
            ).exists()
        return False
    
    def get_read_count(self, obj):
        """Total number of members who have read this notice"""
        return obj.noticeread_set.count()

    def get_total_members(self, obj):
        """Total number of active members"""
        from .models import Member
        return Member.objects.filter(user__is_active=True).count()
        
class MessageSerializer(serializers.ModelSerializer):
    sender_name = serializers.SerializerMethodField()
    recipient_name = serializers.SerializerMethodField()
    sender_is_user = serializers.SerializerMethodField()
    
    class Meta:
        model = Message
        fields = [
            'id', 'sender', 'recipient', 'sender_name', 'recipient_name',
            'subject', 'body', 'sent_at', 'is_read', 'sender_is_user',
            'parent', 'is_response'  # ✅ ADDED: Missing fields
        ]
        read_only_fields = ['sender', 'sent_at', 'is_read', 'sender_name', 'recipient_name']
        
    def get_sender_name(self, obj):
        return obj.sender.get_full_name() or obj.sender.username

    def get_recipient_name(self, obj):
        return obj.recipient.get_full_name() or obj.recipient.username
    
    def get_sender_is_user(self, obj):
        request = self.context.get('request')
        if request and request.user:
            return obj.sender.id == request.user.id
        return False
    
class SystemSettingSerializer(serializers.ModelSerializer):
    class Meta:
        model = SystemSetting
        fields = ['key', 'value']
        read_only_fields = ['key']

    def validate_value(self, value):
        """
        Validate that the value is JSON serializable
        """
        try:
            json.dumps(value)
        except (TypeError, ValueError) as e:
            raise serializers.ValidationError(
                f"Value must be JSON serializable. Error: {str(e)}"
            )
        return value

    def to_representation(self, instance):
        """
        Custom representation to handle JSON value
        """
        ret = super().to_representation(instance)
        try:
            # If value is stored as string, try to parse it
            if isinstance(ret['value'], str):
                ret['value'] = json.loads(ret['value'])
        except json.JSONDecodeError:
            pass
        return ret

    def to_internal_value(self, data):
        """
        Handle incoming JSON data
        """
        try:
            if isinstance(data.get('value'), str):
                # Try to parse string as JSON
                data['value'] = json.loads(data['value'])
        except json.JSONDecodeError as e:
            raise serializers.ValidationError({
                'value': f"Invalid JSON string: {str(e)}"
            })
        
        return super().to_internal_value(data)
    
class MemberSettingsSerializer(serializers.ModelSerializer):
    class Meta:
        model = Member
        fields = [
            'email_notifications',
            'sms_notifications',
            'theme',
            'language',
            'profile_picture'
        ]
        extra_kwargs = {
            'profile_picture': {'required': False}
        }

    def validate_theme(self, value):
        valid = [c[0] for c in Member._meta.get_field('theme').choices]
        if value not in valid:
            raise serializers.ValidationError("Invalid theme choice")
        return value

    def validate_language(self, value):
        valid = [c[0] for c in Member._meta.get_field('language').choices]
        if value not in valid:
            raise serializers.ValidationError("Invalid language choice")
        return value
    
    
    # Add new serializers
    
class AdminMemberSerializer(MemberSerializer):
    tithe_count = serializers.SerializerMethodField()
    last_tithe_date = serializers.SerializerMethodField()
    total_contributions = serializers.SerializerMethodField()
    
    class Meta(MemberSerializer.Meta):
        fields = MemberSerializer.Meta.fields + [
            'tithe_count', 'last_tithe_date', 'total_contributions'
        ]
    
    def get_tithe_count(self, obj):
        return obj.tithes.count()
    
    def get_last_tithe_date(self, obj):
        last_tithe = obj.tithes.order_by('-sent_at').first()
        return last_tithe.sent_at if last_tithe else None
    
    def get_total_contributions(self, obj):
        return obj.tithes.aggregate(total=Sum('amount'))['total'] or 0

class AdminTitheSerializer(TitheSerializer):
    member_email = serializers.EmailField(source='member.email', read_only=True)
    member_phone = serializers.CharField(source='member.phone', read_only=True)
    amount_formatted = serializers.SerializerMethodField()
    
    class Meta(TitheSerializer.Meta):
        fields = TitheSerializer.Meta.fields + [
            'member_email', 'member_phone', 'amount_formatted'
        ]
    
    def get_amount_formatted(self, obj):
        return f"KSh {obj.amount:,.2f}"
    
class AdminResponseSerializer(serializers.Serializer):
    id = serializers.IntegerField()
    type = serializers.SerializerMethodField()
    content = serializers.CharField(source="body")
    created_at = serializers.DateTimeField(source="sent_at")
    member = serializers.SerializerMethodField()

    def get_member(self, obj):
        # Prefer the *member* profile if present, otherwise fall back to User
        user = obj.sender if not obj.sender.is_staff else obj.recipient
        full_name = None
        if hasattr(user, "member"):
            try:
                full_name = user.member.full_name()
            except Exception:
                pass
        if not full_name:
            full_name = (user.get_full_name() or user.username or "Anonymous").strip()
        return {"full_name": full_name}

    def get_type(self, obj):
        # Infer a simple type from subject (fallback: "feedback")
        subj = (obj.subject or "").lower()
        if "prayer" in subj:
            return "prayer_request"
        if "event" in subj:
            return "event_response"
        if "feedback" in subj:
            return "feedback"
        return "feedback"    

class MpesaTransactionSerializer(serializers.ModelSerializer):
    member_number = serializers.CharField(source='member.member_number', read_only=True)
    formatted_amount = serializers.SerializerMethodField()
    formatted_date = serializers.DateTimeField(source='transaction_date', format='%Y-%m-%d %H:%M', read_only=True)
    member_name = serializers.SerializerMethodField()
    tithe_id = serializers.SerializerMethodField()
    def get_member_name(self, obj): return obj.member.full_name() if obj.member else None
    def get_tithe_id(self, obj):
        return getattr(getattr(obj, 'tithe_payment', None), 'id', None)

    
    class Meta:
        model = MpesaTransaction
        fields = [
            'id', 'merchant_request_id', 'checkout_request_id', 'mpesa_receipt_number',
            'phone_number', 'amount', 'formatted_amount', 'transaction_date', 'formatted_date',
            'member', 'member_name', 'member_number', 'tithe_id','status', 'result_code',
            'result_description', 'created_at', 'updated_at'
        ]
        read_only_fields = ['created_at', 'updated_at']

    def get_formatted_amount(self, obj):
        return f"KSh {obj.amount:,.2f}"

from decimal import Decimal
class STKPushRequestSerializer(serializers.Serializer):
    """
    Serializer for initiating STK Push requests
    """
    amount = serializers.DecimalField(max_digits=10, decimal_places=2, min_value=Decimal('1.00'))
    phone = serializers.CharField(max_length=15, required=False)
    reference = serializers.CharField(max_length=100, required=False)
    
    def validate_phone(self, value):
        """Clean and validate phone number"""
        if value:
            # Remove any non-digit characters except +
            cleaned = re.sub(r'[^\d+]', '', value)
            
            # Convert to international format
            if cleaned.startswith('0') and len(cleaned) == 10:
                cleaned = '+254' + cleaned[1:]
            elif cleaned.startswith('7') and len(cleaned) == 9:
                cleaned = '+254' + cleaned
            elif not cleaned.startswith('+') and len(cleaned) == 9:
                cleaned = '+254' + cleaned
                
            return cleaned
        return value

class MpesaCallbackSerializer(serializers.Serializer):
    """
    Serializer for M-Pesa callback data
    """
    Body = serializers.DictField()

    def validate(self, data):
        body = data.get('Body', {})
        stk_callback = body.get('stkCallback', {})

        if not stk_callback:
            raise serializers.ValidationError("Invalid callback format")

        return data


class AuditLogSerializer(serializers.ModelSerializer):
    actor_username = serializers.CharField(source="actor.username", read_only=True, default=None)

    class Meta:
        from core.models import AuditLog
        model = AuditLog
        fields = [
            "id", "actor", "actor_username", "action", "target_model",
            "target_id", "old_value", "new_value", "ip_address",
            "user_agent", "timestamp",
        ]
        read_only_fields = fields
    
