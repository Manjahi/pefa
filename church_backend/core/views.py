from datetime import timedelta
import datetime
import logging
import os

import pandas as pd
from io import BytesIO

from django.conf import settings
from django.contrib.auth import authenticate, get_user_model
from django.contrib.auth.models import User
from django.contrib.auth.tokens import default_token_generator, PasswordResetTokenGenerator
from django.core.cache import cache
from django.core.mail import send_mail
from django.db import IntegrityError, transaction
from django.db.models import Sum, Count, F, Value, Q, Avg
from django.db.models.functions import TruncMonth, TruncDate
from django.http import JsonResponse, HttpResponse, Http404
from django.shortcuts import get_object_or_404, render
from django.utils import timezone
from django.utils.dateparse import parse_date
from django.utils.decorators import method_decorator
from django.utils.encoding import force_bytes, smart_str
from django.utils.http import urlsafe_base64_encode, urlsafe_base64_decode
from django.template.loader import render_to_string
from django.utils.html import strip_tags

from rest_framework import viewsets, status, filters, generics, serializers, permissions
from rest_framework.decorators import action, api_view, permission_classes
from rest_framework.exceptions import Throttled, AuthenticationFailed, ValidationError, PermissionDenied
from rest_framework.pagination import PageNumberPagination
from rest_framework.parsers import MultiPartParser, FormParser
from rest_framework.permissions import IsAuthenticated, AllowAny, IsAdminUser, BasePermission
from rest_framework.response import Response
from rest_framework.throttling import UserRateThrottle
from rest_framework.views import APIView

from django_filters.rest_framework import DjangoFilterBackend, FilterSet
from django_filters import DateFilter, CharFilter
from rest_framework.filters import SearchFilter, OrderingFilter

from rest_framework_simplejwt.authentication import JWTAuthentication
from rest_framework_simplejwt.tokens import RefreshToken, AccessToken
from rest_framework_simplejwt.views import TokenObtainPairView
from rest_framework_simplejwt.token_blacklist.models import BlacklistedToken, OutstandingToken

from django_ratelimit.decorators import ratelimit

from .models import (
    AuditLog, Member, MpesaTransaction, Tithe, Notification,
    Notice, NoticeRead, Message, SystemSetting, TitheConfirmation
)
from .serializers import (
    AdminMemberSerializer, AdminProfileSerializer, AdminResponseSerializer, AdminTitheSerializer,
    AuditLogSerializer, EmailVerificationSerializer,
    MemberSerializer, MpesaCallbackSerializer, TitheSerializer, NotificationSerializer,
    NotificationSendSerializer, RegisterSerializer, PasswordChangeSerializer,
    PasswordResetConfirmSerializer, PasswordResetRequestSerializer,
    NoticeSerializer, MemberSettingsSerializer, MessageSerializer,
    TitheExportSerializer, SystemSettingSerializer
)
from .serializers_auth import CustomTokenObtainPairSerializer

from core.services.messenger import can_send_email, can_send_sms, send_email_notification, send_sms, admin_send_email
from core.utils import clear_failed_logins, conditional_ratelimit, get_failed_login_count, track_failed_login, validate_safaricom_ip
from core.constants import SettingTypes

from django.views.decorators.csrf import csrf_exempt

from core.services.mpesa import get_mpesa_gateway
from .serializers import STKPushRequestSerializer, MpesaTransactionSerializer

from core.tasks import send_tithe_notifications

from decimal import Decimal

logger = logging.getLogger(__name__)
UserModel = get_user_model()

# -----------------------------
# Public root
# -----------------------------
def index(request):
    return JsonResponse({"message": "Welcome to the Church API"})

# -----------------------------
# Token verify (lightweight, throttled)
# -----------------------------
# rename & tighten
class TokenPingView(APIView):
    throttle_classes = [UserRateThrottle]
    permission_classes = [IsAuthenticated]
    authentication_classes = [JWTAuthentication]

    def post(self, request):
        return Response({"detail": "OK"}, status=200)

# ---------------------------------
# LOGIN
# ---------------------------------
class BaseLoginView(APIView):
    permission_classes = [AllowAny]
    authentication_classes = []  # Disable all auth for login

    @method_decorator(csrf_exempt)
    def dispatch(self, *args, **kwargs):
        return super().dispatch(*args, **kwargs)

    def post(self, request):
        ip = request.META.get('REMOTE_ADDR', '')
        
        # ✅ FIXED: Use utility function to get failed attempts
        current_fails = get_failed_login_count(ip)

        if current_fails >= 5:
            return Response(
                {"detail": "Too many failed attempts. Please try again later."},
                status=status.HTTP_429_TOO_MANY_REQUESTS
            )

        try:
            username = str(request.data.get('username', ''))
            password = str(request.data.get('password', ''))
        except (TypeError, ValueError):
            return Response({"detail": "Username and password must be strings"}, status=400)

        if not username or not password:
            return Response({"detail": "Username and password required"}, status=400)

        user = authenticate(username=username, password=password)
        if not user:
            # ✅ FIXED: Track failed attempt
            track_failed_login(ip)
            return Response({"detail": "Invalid credentials"}, status=401)
        
        if not user.is_active:
            track_failed_login(ip)
            return Response({"detail": "Please verify your email before logging in."}, status=403)

        # ✅ FIXED: Clear failed attempts on successful login
        clear_failed_logins(ip)

        refresh = RefreshToken.for_user(user)
        response_data = {
            "access": str(refresh.access_token),
            "refresh": str(refresh),
            "user": {
                "id": user.id,
                "username": user.username,
                "email": user.email,
                "is_staff": user.is_staff,
                "role": "admin" if user.is_staff else "member"
            }
        }

        if hasattr(user, 'member'):
            response_data['user'].update({
                "member_number": user.member.member_number,
                "first_name": user.member.first_name,
                "last_name": user.member.last_name
            })

        return Response(response_data)


class CustomTokenObtainPairView(TokenObtainPairView):
    serializer_class = CustomTokenObtainPairSerializer

class AdminLoginView(BaseLoginView):
    @method_decorator(ratelimit(key='ip', rate='3/h', method='POST', block=True))
    def post(self, request):
        # Optional IP whitelist for admin login
        whitelist = getattr(settings, "ADMIN_IP_WHITELIST", [])
        if whitelist:
            from core.utils import _get_client_ip
            client_ip = _get_client_ip(request)
            if client_ip not in whitelist:
                logger.warning(f"Admin login blocked for IP: {client_ip}")
                return Response(status=403)

        response = super().post(request)
        if response.status_code == 200 and not response.data['user']['is_staff']:
            return Response({"detail": "Admin privileges required"}, status=403)
        return response

# ---------------------------------
# MEMBERS (Admin)
# ---------------------------------
class MemberAdminViewSet(viewsets.ModelViewSet):
    permission_classes = [IsAdminUser]
    queryset = Member.objects.select_related('user').all()

    def get_serializer_class(self):
        if self.request.user.is_staff:
            return AdminMemberSerializer
        return MemberSerializer

    def get_queryset(self):
        queryset = super().get_queryset()
        params = self.request.query_params

        if search := params.get('search'):
            queryset = queryset.filter(
                Q(first_name__icontains=search) |
                Q(last_name__icontains=search) |
                Q(email__icontains=search) |
                Q(phone__icontains=search) |
                Q(member_number__icontains=search)
            )

        # Active filter - ✅ Handle 'all'
        active = params.get('active', 'all').lower()
        if active != 'all':
            queryset = queryset.filter(user__is_active=(active == 'true'))
        
        # ✅ ADD: Marital status filter
        marital_status = params.get('marital_status', 'all')
        if marital_status != 'all':
            queryset = queryset.filter(marital_status=marital_status)

        return queryset

    def list(self, request, *args, **kwargs):
        queryset = self.filter_queryset(self.get_queryset())
        page = self.paginate_queryset(queryset)
        if page is not None:
            serializer = self.get_serializer(page, many=True)
            return self.get_paginated_response(serializer.data)

        serializer = self.get_serializer(queryset, many=True)
        return Response({'results': serializer.data, 'count': queryset.count()})

    @action(detail=True, methods=['patch'], url_path='status')
    def status(self, request, pk=None):
        """
        Toggle/Set activation on the related auth.User
        Payload: {"is_active": true|false}
        """
        member = self.get_object()
        is_active = request.data.get('is_active')
        if is_active is None:
            return Response({"detail": "is_active required"}, status=400)

        member.user.is_active = bool(is_active)
        member.user.save(update_fields=['is_active'])
        return Response({"detail": "Status updated", "is_active": member.user.is_active})

    
    @action(detail=False, methods=['post'], url_path='bulk-import')
    def bulk_import(self, request):
        """
        Bulk import members from Excel.
        Fills required model fields with safe defaults where not provided.
        """
        if not request.user.is_staff:
            return Response({"detail": "Not authorized."}, status=403)

        if 'file' not in request.FILES:
            return Response({'detail': 'No file provided'}, status=400)

        try:
            df = pd.read_excel(request.FILES['file'])
            required_columns = ['first_name', 'last_name', 'email', 'phone']

            missing_columns = [col for col in required_columns if col not in df.columns]
            if missing_columns:
                return Response({
                    'detail': f'Missing required columns: {", ".join(missing_columns)}',
                    'required_columns': required_columns
                }, status=400)

            results = {'created': 0, 'skipped': 0, 'errors': [], 'total_rows': len(df)}

            for index, row in df.iterrows():
                try:
                    if User.objects.filter(email=row['email']).exists():
                        results['errors'].append(f"Row {index+1}: Email already exists")
                        results['skipped'] += 1
                        continue

                    base_username = f"{str(row['first_name']).lower()}{str(row['last_name']).lower()[:3]}"
                    username = base_username
                    counter = 1
                    while User.objects.filter(username=username).exists():
                        username = f"{base_username}{counter}"
                        counter += 1

                    password = User.objects.make_random_password()
                    user = User.objects.create_user(username=username, email=row['email'], password=password)

                    # Safe defaults for required Member fields that may be missing in file
                    member_data = {
                        'user': user,
                        'salutation': row.get('salutation', 'Mr') or 'Mr',
                        'first_name': row['first_name'],
                        'middle_name': row.get('middle_name') if pd.notnull(row.get('middle_name', None)) else None,
                        'last_name': row['last_name'],
                        'phone': row['phone'],
                        'email': row['email'],
                        'id_number': row.get('id_number') if pd.notnull(row.get('id_number', None)) else None,
                        'marital_status': row.get('marital_status', 'Single') or 'Single',
                        'city': row.get('city', '-') or '-',
                        'address': row.get('address', '-') or '-',
                        'postal_code': row.get('postal_code', '-') or '-',
                        'role': 'MEMBER',
                    }
                    if 'member_number' in df.columns and pd.notnull(row['member_number']):
                        member_data['member_number'] = int(row['member_number'])

                    Member.objects.create(**member_data)
                    results['created'] += 1

                    # Welcome email
                    admin_send_email(
                        admin_user=request.user,
                        to_email=row['email'],
                        subject="Welcome to Our Church",
                        body=f"Your account has been created. Username: {username}"
                    )

                except IntegrityError as e:
                    results['errors'].append(f"Row {index+1}: Integrity error - {str(e)}")
                    results['skipped'] += 1
                except Exception as e:
                    results['errors'].append(f"Row {index+1}: Error - {str(e)}")
                    results['skipped'] += 1

            return Response({
                'detail': f'Import completed. Created: {results["created"]}, Skipped: {results["skipped"]}',
                'results': results
            }, status=201)

        except Exception as e:
            return Response({'detail': 'Error processing file', 'error': str(e)}, status=400)

    @action(detail=True, methods=['post'], url_path='reset-password')
    def reset_password(self, request, pk=None):
        """
        Reset member's password and send them an email
        """
        member = self.get_object()
        token = PasswordResetTokenGenerator().make_token(member.user)
        uid = urlsafe_base64_encode(force_bytes(member.user.pk))
        reset_url = f"{settings.FRONTEND_URL}/reset-password?uid={uid}&token={token}"

        admin_send_email(
            admin_user=request.user,
            to_email=member.email,
            subject="Password Reset",
            body=f"Click here to reset your password: {reset_url}"
        )

        return Response({'detail': 'Password reset link sent', 'email_sent_to': member.email})

# -----------------------------
# AUTH / Status
# -----------------------------
class UserStatusView(APIView):
    permission_classes = [IsAuthenticated]

    def get(self, request):
        user_data = {
            'id': request.user.id,
            'username': request.user.username,
            'email': request.user.email,
            'is_staff': request.user.is_staff,
            'role': 'admin' if request.user.is_staff else 'member'
        }
        if hasattr(request.user, 'member'):
            try:
                member = request.user.member
                user_data.update({
                    'member_number': member.member_number,
                    'first_name': member.first_name,
                    'last_name': member.last_name,
                })
            except Exception as e:
                logger.warning(f"Error getting member data: {e}")

        return Response({'is_authenticated': True, 'user': user_data})

class IsAdmin(BasePermission):
    def has_permission(self, request, view):
        return request.user.groups.filter(name='Admin').exists()

# -----------------------------
# Member Dashboard
# -----------------------------
class MemberDashboardView(APIView):
    permission_classes = [IsAuthenticated]

    def get(self, request):
        try:
            member = request.user.member
        except Member.DoesNotExist:
            return Response({"detail": "Member profile not found"}, status=404)

        tithes = Tithe.objects.filter(member=member)
        notices = Notice.objects.exclude(noticeread__user=request.user).order_by('-created_at')[:5]
        notifications = Notification.objects.filter(member=member, is_read=False).order_by('-sent_at')[:5]

        return Response({
            'first_name': member.first_name,
            'last_name': member.last_name,
            'member_number': member.member_number,
            'email': request.user.email,
            'phone': member.phone,
            "total_tithes": tithes.aggregate(total=Sum('amount'))['total'] or 0,
            "recent_tithes": TitheSerializer(tithes.order_by('-sent_at')[:5], many=True).data,
            "unread_notices": NoticeSerializer(notices, many=True, context={'request': request}).data,
            "unread_notifications": NotificationSerializer(notifications, many=True).data,
            "last_login": request.user.last_login
        })

# -----------------------------
# Admin Dashboard
# -----------------------------
class AdminDashboard(APIView):
    permission_classes = [IsAdminUser]

    def get_time_range(self, range_param):
        today = timezone.now().date()
        if range_param == 'week':
            return today - timedelta(days=7)
        elif range_param == 'month':
            return today - timedelta(days=30)
        else:  # year
            return today - timedelta(days=365)

    def get(self, request):
        range_param = request.query_params.get('range', 'week')
        cache_key = f'admin_dashboard_{range_param}_stats'
        data = cache.get(cache_key)

        if not data:
            start_date = self.get_time_range(range_param)

            # Tithe statistics
            tithes = Tithe.objects.filter(sent_at__date__gte=start_date)
            tithe_data = {
                'total': tithes.aggregate(total=Sum('amount'))['total'] or 0,
                'count': tithes.count(),
                'pending': tithes.filter(status='Pending').count(),
                'confirmed': tithes.filter(status='Confirmed').count(),
                'voided': tithes.filter(status='Voided').count(),
                'by_method': list(tithes.values('method').annotate(
                    total=Sum('amount'),
                    count=Count('id')
                ))
            }

            # Member statistics
            members = Member.objects.filter(joined_at__gte=start_date)
            member_data = {
                'new_members': members.count(),
                'active_members': Member.objects.filter(user__is_active=True).count(),
                'by_city': list(members.values('city').annotate(count=Count('member_number')))
            }

            # Notification statistics
            notifications = Notification.objects.filter(sent_at__gte=start_date)
            notification_data = {
                'total': notifications.count(),
                'by_type': list(notifications.values('type').annotate(count=Count('id')))
            }

            data = {
                'tithes': tithe_data,
                'members': member_data,
                'notifications': notification_data,
                'last_updated': timezone.now().isoformat()
            }
            cache.set(cache_key, data, timeout=300)

        return Response(data)

# -----------------------------
# Admin Profile
# -----------------------------
class AdminProfileView(APIView):
    parser_classes = [MultiPartParser, FormParser]
    permission_classes = [IsAuthenticated, IsAdminUser]

    def get(self, request):
        try:
            user = request.user
            serializer = AdminProfileSerializer(user)
            return Response(serializer.data)
        except Exception as e:
            return Response({"detail": "Error retrieving profile", "error": str(e)}, status=400)

    def patch(self, request):
        user = request.user
        serializer = AdminProfileSerializer(user, data=request.data, partial=True, context={'request': request})
        if serializer.is_valid():
            serializer.save()
            return Response({'detail': 'Profile updated successfully', **serializer.data})
        return Response(serializer.errors, status=400)

# -----------------------------
# REGISTER / VERIFY
# -----------------------------
class RegisterView(APIView):
    """
    User registration with email verification
    Ratelimited to 5/min per IP
    """
    permission_classes = [AllowAny]
    authentication_classes = []

    @method_decorator(ratelimit(key='ip', rate='5/m', method='POST'))
    def post(self, request):
        serializer = RegisterSerializer(data=request.data)
        if not serializer.is_valid():
            return Response(serializer.errors, status=400)

        try:
            member = serializer.save()
            logger.info(f"New registration: {member.user.username}")
            return Response(
                {'detail': 'Registration successful. Please check your email to verify your account.'},
                status=201
            )
        except IntegrityError:
            logger.warning(f"Duplicate registration attempt: {request.data.get('email')}")
            return Response({'detail': 'User with this email or username already exists.'}, status=409)
        except Exception as e:
            logger.error(f"Registration error: {str(e)}")
            return Response({'detail': 'Registration failed. Please try again.'}, status=500)

@method_decorator(csrf_exempt, name="dispatch")
class EmailVerificationView(APIView):
    permission_classes = [AllowAny]

    def post(self, request):
        serializer = EmailVerificationSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        user = serializer.activate_user()
        return Response({"detail": "Email verified successfully. You can now log in.", "username": user.username})

class ResendVerificationView(APIView):
    """Resend email verification link"""
    permission_classes = [AllowAny]
    authentication_classes = []

    def post(self, request):
        # ✅ Support both 'email' and 'username'
        email = request.data.get('email') or request.data.get('username')
        
        if not email:
            return Response({
                "detail": "Email address required."
            }, status=400)

        try:
            # Try to find user by email
            user = User.objects.filter(email=email).first()
            
            # If not found, try by username
            if not user:
                user = User.objects.filter(username=email).first()
            
            if user and not user.is_active:
                # Send verification email
                try:
                    from core.services.messenger import send_verification_email
                    member = getattr(user, 'member', None)
                    send_verification_email(user, member)
                    logger.info(f"Resent verification to {user.email}")
                except Exception as e:
                    logger.error(f"Failed to resend verification: {e}")
                    return Response({
                        "detail": "Failed to send verification email"
                    }, status=500)
            
            # Always return success (don't leak user existence)
            return Response({
                "detail": "If the account exists and isn't verified, a new link has been sent."
            })
            
        except Exception as e:
            logger.error(f"Resend verification error: {e}")
            return Response({
                "detail": "An error occurred"
            }, status=500)
            
# -----------------------------
# LOGOUT (JWT blacklist)
# -----------------------------
class LogoutView(APIView):
    authentication_classes = [JWTAuthentication]
    permission_classes = [IsAuthenticated]

    def post(self, request):
        try:
            refresh_token = request.data["refresh"]
            token = RefreshToken(refresh_token)
            token.blacklist()
            return Response(status=205)
        except Exception:
            return Response(status=400)

# -----------------------------
# PASSWORD: Reset / Confirm / Change
# -----------------------------
class PasswordResetRequestView(APIView):
    permission_classes = [AllowAny]
    authentication_classes = []
    
    @method_decorator(ratelimit(key='ip', rate='5/h'))
    def post(self, request):
        # Uses the serializer you defined (expects 'email')
        serializer = PasswordResetRequestSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)

        email = serializer.validated_data['email']
        try:
            user = User.objects.get(email=email)
            uid = urlsafe_base64_encode(force_bytes(user.pk))
            token = PasswordResetTokenGenerator().make_token(user)
            reset_url = f"{settings.FRONTEND_URL}/reset-password?uid={uid}&token={token}"

            subject = "Password Reset Request"
            try:
                html_message = render_to_string('email/password_reset.html', {
                    'user': user,
                    'reset_url': reset_url,
                    'support_email': settings.SUPPORT_EMAIL
                })
                text_message = strip_tags(html_message)
            except Exception:
                text_message = f"Reset your password: {reset_url}"
                html_message = None

            send_mail(subject, text_message, settings.DEFAULT_FROM_EMAIL,
                     [user.email], html_message=html_message, fail_silently=False)

            logger.info(f"Password reset sent to {user.email}")
            return Response({"detail": "Reset link sent if account exists."})
        except User.DoesNotExist:
            # Don't leak user existence
            return Response({"detail": "Reset link sent if account exists."})
        except Exception as e:
            logger.error(f"Password reset error: {e}")
            return Response({"detail": "Error sending reset email."}, status=500)
        
@method_decorator(csrf_exempt, name="dispatch")
class PasswordResetConfirmView(APIView):
    permission_classes = [AllowAny]

    def post(self, request):
        serializer = PasswordResetConfirmSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)

        try:
            uid = smart_str(urlsafe_base64_decode(serializer.validated_data["uid"]))
            user = User.objects.get(pk=uid)
        except (User.DoesNotExist, ValueError, TypeError):
            raise ValidationError({"detail": "Invalid reset link."})

        token = serializer.validated_data["token"]
        if not PasswordResetTokenGenerator().check_token(user, token):
            raise ValidationError({"detail": "Token invalid or expired."})

        new_password = serializer.validated_data["new_password"]
        if len(new_password) < 8:
            raise ValidationError({"detail": "Password must be at least 8 characters."})

        user.set_password(new_password)
        user.save()

        # If DRF token auth was ever used, clean those (guarded)
        if hasattr(user, 'auth_token'):
            try:
                user.auth_token.delete()
            except Exception:
                pass
        if hasattr(user, 'auth_token_set'):
            try:
                user.auth_token_set.all().delete()
            except Exception:
                pass

        return Response({"detail": "Password has been reset successfully.", "username": user.username})

class PasswordChangeView(APIView):
    authentication_classes = [JWTAuthentication]
    permission_classes = [IsAuthenticated]

    def post(self, request):
        serializer = PasswordChangeSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)

        if not request.user.check_password(serializer.validated_data["old_password"]):
            return Response({"detail": "Old password wrong."}, status=400)

        request.user.set_password(serializer.validated_data["new_password"])
        request.user.save()
        return Response({"detail": "Password updated."})

# -----------------------------
# MEMBER PROFILE (self-service)
# -----------------------------
class MemberProfileView(APIView):
    permission_classes = [IsAuthenticated]
    parser_classes = [MultiPartParser, FormParser]

    def get(self, request):
        try:
            member = request.user.member
            serializer = MemberSerializer(member, context={'request': request})
            return Response(serializer.data)
        except Member.DoesNotExist:
            return Response({"detail": "Member profile not found"}, status=404)

    def patch(self, request):
        try:
            member = request.user.member
            serializer = MemberSerializer(member, data=request.data, partial=True, context={'request': request})
            if serializer.is_valid():
                serializer.save()

                if 'profile_picture' in request.FILES:
                    if member.profile_picture:
                        member.profile_picture.delete()
                    member.profile_picture = request.FILES['profile_picture']
                    member.save()

                return Response({"detail": "Profile updated successfully", "profile": serializer.data})
            return Response(serializer.errors, status=400)

        except Member.DoesNotExist:
            return Response({"detail": "Member profile not found"}, status=404)
        except Exception as e:
            logger.error(f"Profile update error: {str(e)}")
            return Response({"detail": "Error updating profile"}, status=500)

class MemberViewSet(viewsets.ModelViewSet):
    serializer_class = MemberSerializer
    permission_classes = [IsAuthenticated]
    lookup_field = 'member_number'
    parser_classes = [MultiPartParser, FormParser]

    def get_queryset(self):
        return Member.objects.filter(user=self.request.user)

    @action(detail=False, methods=['get'])
    def me(self, request):
        try:
            member = request.user.member
            serializer = self.get_serializer(member, context={'request': request})
            return Response(serializer.data)
        except Member.DoesNotExist:
            return Response({"detail": "Member profile not found"}, status=404)

    @action(detail=False, methods=['put', 'patch'])
    def profile(self, request):
        try:
            member = request.user.member
            serializer = self.get_serializer(member, data=request.data, partial=True, context={'request': request})
            if serializer.is_valid():
                serializer.save()

                if 'profile_picture' in request.FILES:
                    if member.profile_picture:
                        member.profile_picture.delete()
                    member.profile_picture = request.FILES['profile_picture']
                    member.save()

                return Response({"detail": "Profile updated successfully", "profile": serializer.data})
            return Response(serializer.errors, status=400)
        except Member.DoesNotExist:
            return Response({"detail": "Member profile not found"}, status=404)

# -----------------------------
# TITHE VIEWS
# -----------------------------
class BaseTitheViewSet(viewsets.ModelViewSet):
    """Shared tithe functionality"""
    serializer_class = TitheSerializer
    authentication_classes = [JWTAuthentication]
    filter_backends = [filters.SearchFilter, filters.OrderingFilter, DjangoFilterBackend]
    ordering_fields = ['sent_at', 'amount']
    filterset_fields = ['status', 'method']
    search_fields = ['reference', 'member__first_name', 'member__last_name']

    def _send_confirmation(self, tithe):
        try:
            send_tithe_notifications.delay(tithe.id)
            TitheConfirmation.objects.create(tithe=tithe, sent_sms=True, sent_email=True)  # task will handle prefs; record intent
        except Exception as e:
            logger.error(f"Failed to queue confirmation: {e}")
    
    def perform_create(self, serializer):
        # Align with model PAYMENT_METHODS (no 'Airtel Money' in your current enum)
        auto_confirm_methods = ["M-Pesa", "Bank"]
        method = serializer.validated_data.get("method", "")
        status_val = "Confirmed" if method in auto_confirm_methods else "Pending"

        try:
            member = Member.objects.get(user=self.request.user)
            tithe = serializer.save(member=member, status=status_val)
            if status_val == "Confirmed":
                self._send_confirmation(tithe)
        except Member.DoesNotExist:
            raise ValidationError("Member profile not found")

    def update(self, request, *args, **kwargs):
        instance = self.get_object()
        old_status = instance.status
        response = super().update(request, *args, **kwargs)
        instance.refresh_from_db()
        if instance.status == "Confirmed" and old_status != "Confirmed":
            self._send_confirmation(instance)
        return response

class MemberTitheViewSet(BaseTitheViewSet):
    permission_classes = [IsAuthenticated]

    def get_queryset(self):
        if not hasattr(self.request.user, 'member'):
            raise PermissionDenied("Member profile required")
        return Tithe.objects.filter(member__user=self.request.user).select_related('member').order_by('-sent_at')

    @action(detail=False, methods=['get'])
    def summary(self, request):
        try:
            member = request.user.member
            qs = self.get_queryset()

            total_amt = qs.aggregate(total=Sum('amount'))['total'] or 0
            recent_tithes = list(qs[:5])

            if request.query_params.get("send_sms") == "true"and can_send_sms(member):
                last_amt = recent_tithes[0].amount if recent_tithes else 0
                msg = (f"Hello {member.first_name}, your total tithes: Ksh {total_amt}. Last: Ksh {last_amt}"
                       if recent_tithes else "No tithes yet")
                send_sms(member.phone, msg)

            return Response({
                "member": {
                    "first_name": member.first_name,
                    "last_name": member.last_name,
                    "member_number": member.member_number,
                },
                "summary": {
                    "total_tithes": float(total_amt),
                    "total_count": qs.count(),
                    "pending_count": qs.filter(status="Pending").count(),
                    "confirmed_count": qs.filter(status="Confirmed").count(),
                    "voided_count": qs.filter(status="Voided").count(),
                },
                "recent_tithes": TitheSerializer(recent_tithes, many=True).data
            })
        except AttributeError:
            raise PermissionDenied("Member profile not found")

# Filters for Admin tithes
class AdminTitheFilter(FilterSet):
    start_date = DateFilter(field_name='sent_at', lookup_expr='gte')
    end_date = DateFilter(field_name='sent_at', lookup_expr='lte')
    member_name = CharFilter(method='filter_member_name')
    status = CharFilter(method='filter_status')
    method = CharFilter(method='filter_method')
    dateRange = CharFilter(method='filter_date_range')

    class Meta:
        model = Tithe
        fields = ['status', 'method', 'start_date', 'end_date']

    def filter_member_name(self, queryset, name, value):
        return queryset.filter(
            Q(member__first_name__icontains=value) | 
            Q(member__last_name__icontains=value)
        )

    def filter_status(self, queryset, name, value):
        if not value or value.lower() == 'all':
            return queryset
        # ✅ FIXED: Case insensitive
        return queryset.filter(status__iexact=value)

    def filter_method(self, queryset, name, value):
        if not value or value.lower() == 'all':
            return queryset
        # ✅ FIXED: Case insensitive
        return queryset.filter(method__iexact=value)

    def filter_date_range(self, queryset, name, value):
        if not value:
            return queryset
        today = timezone.now().date()
        ranges = {
            'week': today - timedelta(days=7),
            'month': today - timedelta(days=30),
            'year': today - timedelta(days=365),
        }
        start = ranges.get(value.lower())
        if start:
            return queryset.filter(sent_at__date__gte=start)
        return queryset

class AdminTitheViewSet(viewsets.ModelViewSet):
    serializer_class = AdminTitheSerializer
    permission_classes = [IsAdminUser]
    queryset = Tithe.objects.select_related('member').all()
    filter_backends = [DjangoFilterBackend, SearchFilter, OrderingFilter]
    filterset_class = AdminTitheFilter
    search_fields = ['member__first_name', 'member__last_name', 'reference', 'method']
    ordering_fields = ['sent_at', 'amount', 'member__first_name']
    ordering = ['-sent_at']
    pagination_class = PageNumberPagination

    # ✅ ADDED: retrieve method for detail view
    def retrieve(self, request, *args, **kwargs):
        instance = self.get_object()
        serializer = self.get_serializer(instance)
        return Response(serializer.data)

    def list(self, request, *args, **kwargs):
        queryset = self.filter_queryset(self.get_queryset())

        summary = {
            'total_amount': queryset.aggregate(total=Sum('amount'))['total'] or 0,
            'count': queryset.count(),
            'by_status': list(queryset.values('status').annotate(count=Count('id'), total=Sum('amount'))),
            'by_method': list(queryset.values('method').annotate(count=Count('id'), total=Sum('amount')))
        }

        page = self.paginate_queryset(queryset)
        serializer = self.get_serializer(page if page is not None else queryset, many=True)
        if page is not None:
            # Put items directly in the pagination's 'results' and summary alongside
            response = self.get_paginated_response(serializer.data)
            response.data['summary'] = summary
            response.data['total_pages'] = self.paginator.page.paginator.num_pages
            return resp

        return Response({'items': serializer.data, 'summary': summary, 'count': queryset.count()})

    @action(detail=False, methods=['get'])
    def summary(self, request):
        qs = self.filter_queryset(self.get_queryset())
        return self._build_summary_response(qs, request.user)

    @action(detail=False, methods=['get'], url_path='analytics')
    def analytics(self, request):
        qs = self.filter_queryset(self.get_queryset())
        return self._build_analytics_response(qs, request.user)

    def _build_summary_response(self, qs, user):
        total_amt = qs.aggregate(total=Sum('amount'))['total'] or 0
        recent = qs.order_by('-sent_at')[:5].values('id', 'amount', 'sent_at', 'method', 'status')

        recent_with_members = []
        for t in recent:
            tithe_obj = Tithe.objects.select_related('member').get(id=t['id'])
            recent_with_members.append({
                **t,
                'member_name': tithe_obj.member.full_name(),
                'member_number': tithe_obj.member.member_number
            })

        summary_stats = {
            'total_amount': float(total_amt),
            'total_count': qs.count(),
            'pending_count': qs.filter(status="Pending").count(),
            'confirmed_count': qs.filter(status="Confirmed").count(),
            'voided_count': qs.filter(status="Voided").count(),
            'by_method': list(qs.values('method').annotate(count=Count('id'), total=Sum('amount')))
        }

        return Response({
            "summary": summary_stats,
            "recent_tithes": recent_with_members,
            "user_info": {"first_name": user.first_name, "last_name": user.last_name, "role": "admin"}
        })

    def _build_analytics_response(self, qs, user):
        year = int(self.request.query_params.get("year", timezone.now().year))
        qs_year = qs.filter(sent_at__year=year)

        monthly_data = qs_year.annotate(month=TruncMonth("sent_at")).values("month").annotate(
            total=Sum('amount'), count=Count('id')
        ).order_by("month")

        monthly = [{"month": d["month"].strftime("%b %Y"), "total": float(d["total"] or 0), "count": d["count"]}
                   for d in monthly_data]

        method_data = qs_year.values('method').annotate(total=Sum('amount'), count=Count('id'))
        methods = {d['method']: {'total': float(d['total'] or 0), 'count': d['count']} for d in method_data}

        status_data = qs_year.values('status').annotate(count=Count('id'))
        statuses = {d['status']: d['count'] for d in status_data}

        top_contributors = qs_year.values(
            'member__first_name', 'member__last_name', 'member__member_number'
        ).annotate(total=Sum('amount')).order_by('-total')[:10]

        return Response({
            "period": {"year": year, "total_months": len(monthly)},
            "monthly_trends": monthly,
            "method_breakdown": methods,
            "status_distribution": statuses,
            "top_contributors": [
                {"name": f"{c['member__first_name']} {c['member__last_name']}",
                 "member_number": c['member__member_number'],
                 "total": float(c['total'] or 0)}
                for c in top_contributors
            ],
            "summary": {
                "total_amount": float(qs_year.aggregate(total=Sum('amount'))['total'] or 0),
                "total_count": qs_year.count(),
                "average_tithe": float(qs_year.aggregate(avg=Avg('amount'))['avg'] or 0)
            }
        })

    # Replace cash_entry action in AdminTitheViewSet

    @action(detail=False, methods=['post'])
    def cash_entry(self, request):
        """
        Admin cash tithe entry
        Accepts: member_number (str or int) OR member_name (str)
        """
        member_identifier = request.data.get("member_number") or request.data.get("member_name")
        amount = request.data.get("amount")
        reference = request.data.get("reference") or f"CASH-{timezone.now().strftime('%Y%m%d%H%M%S')}"

        if not member_identifier or not amount:
            return Response({
                "detail": "Member identifier and amount required."
            }, status=400)

        # Try to find member
        member = None
        try:
            # First try as member_number (exact match)
            if str(member_identifier).isdigit():
                member = Member.objects.get(member_number=int(member_identifier))
            else:
                # Try as name search
                member = Member.objects.filter(
                    Q(first_name__icontains=member_identifier) |
                    Q(last_name__icontains=member_identifier) |
                    Q(member_number__icontains=member_identifier)
                ).first()
        except Member.DoesNotExist:
            pass

        if not member:
            return Response({
                "detail": f"Member not found: {member_identifier}"
            }, status=404)

        # Validate amount
        try:
            amount_decimal = Decimal(str(amount))
            if amount_decimal <= 0:
                return Response({
                    "detail": "Amount must be positive"
                }, status=400)
        except (ValueError, TypeError):
            return Response({
                "detail": "Invalid amount format"
            }, status=400)

        # Create tithe
        try:
            tithe = Tithe.objects.create(
                member=member,
                amount=amount_decimal,
                method="Cash",
                reference=reference,
                status="Confirmed",
                sent_at=timezone.now()
            )
            
            # ✅ Queue notifications (don't block on Redis failure)
            try:
                send_tithe_notifications.delay(tithe.id)
            except Exception as e:
                logger.warning(f"Failed to queue notification (Redis down?): {e}")
                # Continue anyway - tithe was created successfully
            
            # Return serialized data
            serializer = self.get_serializer(tithe)
            return Response(serializer.data, status=201)
            
        except Exception as e:
            logger.error(f"Cash entry error: {e}", exc_info=True)
            return Response({
                "detail": f"Error creating tithe: {str(e)}"
            }, status=400)
            

    @action(detail=False, methods=['post'], url_path='bulk-confirm')
    def bulk_confirm(self, request):
        tithe_ids = request.data.get("ids", [])
        if not tithe_ids:
            return Response({"detail": "No tithe IDs provided"}, status=400)

        tithes = Tithe.objects.filter(id__in=tithe_ids, status="Pending")
        found_ids = list(tithes.values_list('id', flat=True))

        if len(found_ids) != len(tithe_ids):
            missing_ids = set(tithe_ids) - set(found_ids)
            return Response({"detail": "Some tithes not found or already confirmed", "missing_ids": list(missing_ids)}, status=400)

        updated_count = tithes.update(status="Confirmed", sent_at=timezone.now())
        for tithe in tithes:
            try:
                send_tithe_notifications.delay(tithe.id)
            except Exception as e:
                logger.error(f"Notify queue error on bulk confirm: {e}")
                
        return Response({"confirmed": updated_count, "detail": f"Successfully confirmed {updated_count} tithes"})

# -----------------------------
# MPESA CALLBACK
# -----------------------------
@method_decorator(csrf_exempt, name='dispatch')
class MpesaCallbackView(APIView):
    permission_classes = [AllowAny]
    authentication_classes = []

    def post(self, request):
        allowed, err = validate_safaricom_ip(request)
        if not allowed:
            return err

        try:
            callback_data = request.data
            logger.info(f"M-Pesa callback received: {callback_data}")

            serializer = MpesaCallbackSerializer(data=callback_data)
            if not serializer.is_valid():
                logger.error(f"Invalid callback data: {serializer.errors}")
                return Response({"status": "invalid_data"}, status=400)

            stk_callback = callback_data['Body']['stkCallback']
            result_code = stk_callback.get('ResultCode')
            checkout_request_id = stk_callback.get('CheckoutRequestID')

            try:
                transaction = MpesaTransaction.objects.get(checkout_request_id=checkout_request_id)
            except MpesaTransaction.DoesNotExist:
                logger.error(f"Transaction not found: {checkout_request_id}")
                # Safely return 200 to avoid M-Pesa retries storm; but mark as not found
                return Response({"status": "transaction_not_found"}, status=200)

            if result_code == 0:
                self.handle_successful_payment(transaction, stk_callback)
            else:
                self.handle_failed_payment(transaction, stk_callback)

            return Response({"status": "success"}, status=200)

        except Exception as e:
            logger.error(f"M-Pesa callback error: {e}")
            return Response({"status": "error"}, status=400)

    def handle_successful_payment(self, transaction, callback_data):
    
        try:
            from core.services.messenger import send_tithe_confirmation
            from core.models import TitheConfirmation
            
            callback_metadata = callback_data['CallbackMetadata']['Item']
            payment_data = {item['Name']: item.get('Value') for item in callback_metadata}

            # Update transaction
            transaction.mpesa_receipt_number = payment_data.get('MpesaReceiptNumber')
            transaction.transaction_date = self.parse_mpesa_date(payment_data.get('TransactionDate'))
            transaction.result_code = callback_data.get('ResultCode')
            transaction.result_description = callback_data.get('ResultDesc')
            transaction.status = 'completed'
            transaction.callback_metadata = payment_data
            transaction.save()

            # Create or update tithe record
            tithe, created = Tithe.objects.get_or_create(
                mpesa_transaction=transaction,
                defaults={
                    'member': transaction.member,
                    'amount': transaction.amount,
                    'method': 'M-Pesa',
                    'reference': transaction.mpesa_receipt_number,
                    'status': 'Confirmed',
                    'sent_at': transaction.transaction_date or timezone.now()
                }
            )
            
            if not created:
                tithe.status = 'Confirmed'
                tithe.reference = tithe.reference or transaction.mpesa_receipt_number
                tithe.save()

            # Send confirmations via SMS and Email
            notification_results = send_tithe_confirmation(tithe)
            
            # Log notification results
            TitheConfirmation.objects.create(
                tithe=tithe,
                sent_sms=notification_results.get('sms', False),
                sent_email=notification_results.get('email', False)
            )

            logger.info(
                f"✓ Payment processed: {transaction.mpesa_receipt_number} | "
                f"SMS: {notification_results.get('sms')} | "
                f"Email: {notification_results.get('email')}"
            )

        except Exception as e:
            logger.error(f"✗ Error processing successful payment: {e}", exc_info=True)

    def handle_failed_payment(self, transaction, callback_data):
        transaction.result_code = callback_data.get('ResultCode')
        transaction.result_description = callback_data.get('ResultDesc')
        transaction.status = 'failed'
        transaction.save()
        logger.warning(f"Payment failed: {transaction.checkout_request_id}")

    def parse_mpesa_date(self, date_str):
        if date_str:
            try:
                dt = datetime.datetime.strptime(date_str, '%Y%m%d%H%M%S')
                return timezone.make_aware(dt, timezone.get_default_timezone()) if timezone.is_naive(dt) else dt
            except ValueError:
                pass
        return timezone.now()


# -----------------------------
# MPESA STK PUSH
# -----------------------------
class MpesaSTKPushView(APIView):
    """
    Initiate M-Pesa STK Push for tithe payment
    """
    permission_classes = [IsAuthenticated]

    @method_decorator(ratelimit(key='user', rate='10/h', method='POST', block=True))
    def post(self, request):
        serializer = STKPushRequestSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        
        try:
            member = request.user.member
        except Member.DoesNotExist:
            return Response({"detail": "Member profile not found"}, status=404)
        
        amount = serializer.validated_data['amount']
        phone = serializer.validated_data.get('phone', member.phone)
        reference = serializer.validated_data.get('reference', f"TITHE-{member.member_number}")
        
        # Initiate STK push
        mpesa = get_mpesa_gateway()
        result = mpesa.stk_push(
            phone_number=phone,
            amount=amount,
            account_reference=reference,
            transaction_desc=f"Tithe payment for {member.full_name()}",
            member=member
        )
        
        if result:
            return Response({
                "detail": "STK push initiated. Please check your phone.",
                "checkout_request_id": result.get('CheckoutRequestID'),
                "merchant_request_id": result.get('MerchantRequestID')
            }, status=200)
        else:
            return Response({
                "detail": "Failed to initiate M-Pesa payment. Please try again."
            }, status=400)


class MpesaTransactionStatusView(APIView):
    """
    Check M-Pesa transaction status
    """
    permission_classes = [IsAuthenticated]
    
    def get(self, request, checkout_request_id):
        try:
            member = request.user.member
            transaction = MpesaTransaction.objects.get(
                checkout_request_id=checkout_request_id,
                member=member
            )
            
            serializer = MpesaTransactionSerializer(transaction)
            return Response(serializer.data)
            
        except MpesaTransaction.DoesNotExist:
            return Response({"detail": "Transaction not found"}, status=404)
        except Member.DoesNotExist:
            return Response({"detail": "Member profile not found"}, status=404)
        
# -----------------------------
# ADMIN ANALYTICS (combined)
# -----------------------------
class AdminAnalyticsView(APIView):
    permission_classes = [IsAdminUser]

    def get(self, request):
        range_param = request.query_params.get('range', 'month')
        tithes = Tithe.objects.select_related('member')
        tithe_data = self._get_tithe_analytics(tithes, range_param)

        members = Member.objects.all()
        member_data = self._get_member_analytics(members)

        return Response({'tithes': tithe_data, 'members': member_data, 'range': range_param})

    def _get_tithe_analytics(self, queryset, range_param):
        today = timezone.now().date()
        if range_param == 'week':
            start_date = today - timedelta(days=7)
        elif range_param == 'month':
            start_date = today - timedelta(days=30)
        else:
            start_date = today - timedelta(days=365)

        filtered = queryset.filter(sent_at__date__gte=start_date)

        return {
            'total': float(filtered.aggregate(total=Sum('amount'))['total'] or 0),
            'count': filtered.count(),
            'by_method': list(filtered.values('method').annotate(total=Sum('amount'), count=Count('id'))),
            'by_status': list(filtered.values('status').annotate(count=Count('id'), total=Sum('amount'))),
            'daily_trends': list(filtered.annotate(date=TruncDate('sent_at')).values('date').annotate(
                total=Sum('amount'), count=Count('id')
            ).order_by('date'))
        }

    def _get_member_analytics(self, queryset):
        return {
            'total': queryset.count(),
            'active_members': queryset.filter(tithes__isnull=False).distinct().count(),
            'by_city': list(queryset.values('city').annotate(count=Count('member_number')).exclude(city='')),
            'by_marital_status': list(queryset.values('marital_status').annotate(count=Count('member_number'))),
            'new_this_month': queryset.filter(
                joined_at__month=timezone.now().month,
                joined_at__year=timezone.now().year
            ).count(),
            'members_with_tithes': queryset.annotate(tithe_count=Count('tithes')).values('tithe_count').annotate(
                member_count=Count('member_number')
            ).order_by('tithe_count')
        }

# -----------------------------
# NOTIFICATIONS
# -----------------------------
class AdminNotificationViewSet(viewsets.ModelViewSet):
    queryset = Notification.objects.all().order_by('-sent_at')
    serializer_class = NotificationSerializer
    permission_classes = [IsAuthenticated, IsAdminUser]

    @action(detail=False, methods=['post'], url_path='broadcast')
    def broadcast(self, request):
        """
        Send notifications to selected members or all
        Payload: {
            "type": ["email", "sms"],  # channels
            "message": "...",
            "recipients": [1, 2, 3]  # member IDs, empty = all
        }
        """
        serializer = NotificationSendSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data

        # ✅ Get recipients - if empty or ["all"], send to all
        recipient_ids = data.get('recipients', [])
        
        if not recipient_ids or recipient_ids == ["all"] or "all" in recipient_ids:
            members = Member.objects.filter(user__is_active=True)
        else:
            # ✅ Filter by member IDs
            members = Member.objects.filter(
                id__in=recipient_ids,
                user__is_active=True
            )
        
        if not members.exists():
            return Response({
                "detail": "No members found matching criteria"
            }, status=400)

        results = {'success': 0, 'failed': 0, 'details': []}
        channels = data.get('type', ['email'])
        message = data['message']

        for member in members:
            for channel in channels:
                try:
                    sent = False
                    
                    if channel == 'sms':
                        if can_send_sms(member):
                            sent = send_sms(member.phone, message)
                        else:
                            results['details'].append({
                                'member': member.member_number,
                                'channel': channel,
                                'status': 'skipped',
                                'reason': 'SMS disabled or no phone'
                            })
                            continue
                            
                    elif channel == 'email':
                        if can_send_email(member):
                            sent = send_email_notification(
                                member.email,
                                "Church Notification",
                                message
                            )
                        else:
                            results['details'].append({
                                'member': member.member_number,
                                'channel': channel,
                                'status': 'skipped',
                                'reason': 'Email disabled or no email'
                            })
                            continue
                    
                    if sent:
                        # Create notification record
                        Notification.objects.create(
                            member=member,
                            message=message,
                            type=channel
                        )
                        results['success'] += 1
                    else:
                        results['failed'] += 1
                        results['details'].append({
                            'member': member.member_number,
                            'channel': channel,
                            'status': 'failed',
                            'reason': 'Send failed'
                        })
                        
                except Exception as e:
                    logger.error(f"Notification error for {member.member_number}: {e}")
                    results['failed'] += 1
                    results['details'].append({
                        'member': member.member_number,
                        'channel': channel,
                        'status': 'error',
                        'reason': str(e)
                    })

        return Response({
            "detail": f"Notifications sent: {results['success']} success, {results['failed']} failed",
            "results": results
        }, status=200)
        

    def _get_recipients(self, recipient_list):
        if not recipient_list or recipient_list == ["all"]:
            return Member.objects.all()
        return Member.objects.filter(member_number__in=recipient_list)

class MemberNotificationViewSet(viewsets.ReadOnlyModelViewSet):
    serializer_class = NotificationSerializer
    permission_classes = [IsAuthenticated]

    def get_queryset(self):
        return Notification.objects.filter(member__user=self.request.user)

    @action(detail=False, methods=['post'], url_path='member-send', permission_classes=[IsAuthenticated])
    @conditional_ratelimit('2/m')
    def member_send(self, request):
        msg = request.data.get('message')
        if not msg:
            return Response({"detail": "Message is required."}, status=400)

        Notification.objects.create(member=request.user.member, message=msg, type='email')
        return Response({"detail": "Message logged. Admin will review it."}, status=200)

class NotificationTypesView(APIView):
    permission_classes = [IsAdminUser]

    def get(self, request):
        # Align with model choices ('sms', 'email'); remove unsupported 'both', 'app'
        return Response([
            {"value": "sms", "label": "SMS"},
            {"value": "email", "label": "Email"},
        ])

# -----------------------------
# NOTICES
# -----------------------------
class NoticeViewSet(viewsets.ModelViewSet):
    queryset = Notice.objects.all()
    serializer_class = NoticeSerializer

    def get_permissions(self):
        if self.action in ['create', 'update', 'destroy', 'partial_update']:
            return [IsAdminUser()]
        return [IsAuthenticated()]

    def create(self, request, *args, **kwargs):
        serializer = self.get_serializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        serializer.save(posted_by=request.user)
        return Response(serializer.data, status=201)

class MemberNoticeViewSet(viewsets.ReadOnlyModelViewSet):
    queryset = Notice.objects.all().order_by('-created_at')
    serializer_class = NoticeSerializer
    authentication_classes = [JWTAuthentication]
    permission_classes = [IsAuthenticated]

    def get_serializer_context(self):
        return {"request": self.request}
    
    def get_queryset(self):
        """Filter notices based on target"""
        queryset = super().get_queryset()
        user = self.request.user
        
        if user.is_staff:
            # Show all notices to staff
            return queryset
        else:
            # Show only ALL and NON_STAFF notices to regular members
            return queryset.filter(
                target__in=['ALL', 'NON_STAFF']
            )
    
class AdminNoticeViewSet(viewsets.ModelViewSet):
    queryset = Notice.objects.all().order_by('-created_at')
    serializer_class = NoticeSerializer
    authentication_classes = [JWTAuthentication]
    permission_classes = [IsAdminUser]

    def perform_create(self, serializer):
        serializer.save(posted_by=self.request.user)

@api_view(['POST'])
@permission_classes([IsAuthenticated])
def mark_notice_as_read(request, notice_id):
    """
    Mark a notice as read for the current member.
    
    POST /api/members/notices/{notice_id}/read/
    """
    try:
        notice = get_object_or_404(Notice, id=notice_id)
        
        # Get member profile
        if not hasattr(request.user, 'member'):
            return Response({
                'error': 'User does not have a member profile'
            }, status=400)
        
        member = request.user.member
        
        # Create or get the read record
        notice_read, created = NoticeRead.objects.get_or_create(
            notice=notice,
            user=request.user  # ✅ Using user, not member
        )
        
        return Response({
            'message': 'Notice marked as read',
            'notice_id': notice_id,
            'was_already_read': not created
        }, status=200)
        
    except Exception as e:
        logger.error(f"Notice read error: {e}")
        return Response({
            'error': str(e)
        }, status=500)

# -----------------------------
# MESSAGES
# -----------------------------
class MemberMessageViewSet(viewsets.ModelViewSet):
    serializer_class = MessageSerializer
    permission_classes = [IsAuthenticated]

    def get_queryset(self):
        return Message.objects.filter(sender=self.request.user).order_by("-sent_at")

    def perform_create(self, serializer):
        admin = User.objects.filter(is_staff=True).first()
        if not admin:
            raise ValidationError("No admin available")
        serializer.save(sender=self.request.user, recipient=admin)

class AdminMessageViewSet(viewsets.ModelViewSet):
    serializer_class = MessageSerializer
    permission_classes = [IsAdminUser]
    parser_classes = [MultiPartParser, FormParser]

    def get_queryset(self):
        return Message.objects.filter(Q(recipient=self.request.user) | Q(sender=self.request.user)).order_by("-sent_at")

    @action(detail=True, methods=['post'])
    def mark_read(self, request, pk=None):
        message = self.get_object()
        message.is_read = True
        message.save()
        return Response({"status": "marked as read"})

    @action(detail=True, methods=['post'])
    def reply(self, request, pk=None):
        original_message = self.get_object()

        # Expect {"body": "..."} in payload
        body = request.data.get('body')
        if not body:
            raise ValidationError({"detail": "Body required"})

        reply = Message.objects.create(
            sender=request.user,
            recipient=original_message.sender,
            subject=f"Re: {original_message.subject}",
            body=body,
            parent=original_message,
            is_response=True
        )

        # Create a notification record (email channel) for the original sender if they are a member
        if hasattr(original_message.sender, 'member'):
            Notification.objects.create(
                member=original_message.sender.member,
                message=f"You have a new reply to your message: {original_message.subject}",
                type='email'
            )

        return Response(MessageSerializer(reply).data, status=201)

    def perform_create(self, serializer):
        serializer.save(sender=self.request.user)

# -----------------------------
# TITHE EXPORTS
# -----------------------------
class TitheExportView(APIView):
    permission_classes = [IsAdminUser]

    def get(self, request):
        queryset = Tithe.objects.all().select_related('member')

        params = request.query_params.dict()
        if 'start_date' in params:
            queryset = queryset.filter(sent_at__date__gte=parse_date(params['start_date']))
        if 'end_date' in params:
            queryset = queryset.filter(sent_at__date__lte=parse_date(params['end_date']))
        if 'method' in params:
            queryset = queryset.filter(method__iexact=params['method'])
        if 'status' in params:
            queryset = queryset.filter(status__iexact=params['status'])

        serializer = TitheExportSerializer(queryset, many=True)
        return self._generate_excel_response(serializer.data, "tithes_export")

    def _generate_excel_response(self, data, filename_prefix):
        # TitheExportSerializer fields: ['name','member_number','amount','date','method','status']
        df = pd.DataFrame(data)

        if 'date' in df.columns:
            df['date'] = pd.to_datetime(df['date']).dt.tz_localize(None)

        df.rename(columns={
            'name': 'Name',
            'member_number': 'Member Number',
            'amount': 'Amount',
            'method': 'Payment Method',
            'status': 'Status',
            'date': 'Date'
        }, inplace=True)

        buffer = BytesIO()
        with pd.ExcelWriter(buffer, engine='openpyxl') as writer:
            df.to_excel(writer, index=False, sheet_name='Tithes')

        buffer.seek(0)
        filename = f"{filename_prefix}_{timezone.now():%Y%m%d_%H%M}.xlsx"
        return HttpResponse(
            buffer,
            content_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
            headers={"Content-Disposition": f'attachment; filename="{filename}"'},
        )

class MemberTitheExportView(APIView):
    permission_classes = [IsAuthenticated]

    def get(self, request):
        queryset = Tithe.objects.filter(member__user=request.user).select_related('member')

        if 'start_date' in request.query_params:
            queryset = queryset.filter(sent_at__date__gte=parse_date(request.query_params['start_date']))
        if 'end_date' in request.query_params:
            queryset = queryset.filter(sent_at__date__lte=parse_date(request.query_params['end_date']))

        serializer = TitheExportSerializer(queryset, many=True)
        return self._generate_excel_response(serializer.data, "my_tithes")

    def _generate_excel_response(self, data, filename_prefix):
        df = pd.DataFrame(data)

        if 'date' in df.columns:
            df['date'] = pd.to_datetime(df['date']).dt.tz_localize(None)

        df.rename(columns={
            'name': 'Name',
            'member_number': 'Member Number',
            'amount': 'Amount',
            'method': 'Payment Method',
            'status': 'Status',
            'date': 'Date'
        }, inplace=True)

        buffer = BytesIO()
        with pd.ExcelWriter(buffer, engine='openpyxl') as writer:
            df.to_excel(writer, index=False, sheet_name='My Tithes')

        buffer.seek(0)
        filename = f"{filename_prefix}_{timezone.now():%Y%m%d_%H%M}.xlsx"
        return HttpResponse(
            buffer,
            content_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
            headers={"Content-Disposition": f'attachment; filename="{filename}"'},
        )

# -----------------------------
# SYSTEM SETTINGS
# -----------------------------
class AdminSettingsView(APIView):
    permission_classes = [IsAdminUser]

    def get(self, request):
        """Get all system settings"""
        from core.constants import SettingTypes
        
        settings_qs = SystemSetting.objects.filter(
            key__in=SettingTypes.SYSTEM_SETTINGS.keys()
        )
        result = {s.key: s.value for s in settings_qs}
        
        # Fill in defaults for missing settings
        for key, config in SettingTypes.SYSTEM_SETTINGS.items():
            if key not in result:
                result[key] = config['default']
        
        return Response(result)

    def put(self, request):
        """Update system settings"""
        from core.constants import SettingTypes
        
        if not isinstance(request.data, dict):
            return Response({"detail": "Expected dictionary"}, status=400)

        updated = []
        errors = {}

        for key, value in request.data.items():
            # Skip unknown keys
            if key not in SettingTypes.SYSTEM_SETTINGS:
                logger.warning(f"Unknown setting key: {key}")
                continue

            config = SettingTypes.SYSTEM_SETTINGS[key]
            expected_type = config['type']
            
            try:
                # ✅ Type conversion
                if expected_type == bool:
                    # Handle string booleans from frontend
                    if isinstance(value, str):
                        value = value.lower() in ('true', '1', 'yes', 'on')
                    else:
                        value = bool(value)
                        
                elif expected_type == int:
                    value = int(float(value))  # Handle "1.0" strings
                    
                elif expected_type == float:
                    value = float(value)
                    
                elif expected_type == str:
                    value = str(value)
                
                # ✅ Validate constraints
                if 'min' in config:
                    if value < config['min']:
                        errors[key] = f"Must be >= {config['min']}"
                        continue
                        
                if 'max' in config:
                    if value > config['max']:
                        errors[key] = f"Must be <= {config['max']}"
                        continue

                # ✅ Save setting
                setting, created = SystemSetting.objects.get_or_create(
                    key=key,
                    defaults={'value': value}
                )
                if not created:
                    setting.value = value
                    setting.save()
                
                updated.append(key)
                logger.info(f"Updated setting {key} = {value}")
                
            except (ValueError, TypeError) as e:
                errors[key] = f"Invalid type: expected {expected_type.__name__}"
                logger.error(f"Setting validation error for {key}: {e}")
            except Exception as e:
                errors[key] = str(e)
                logger.error(f"Setting update error for {key}: {e}")

        # Return appropriate response
        if errors and not updated:
            return Response({
                "detail": "All settings failed to update",
                "errors": errors
            }, status=400)
        
        if errors:
            return Response({
                "detail": f"Updated {len(updated)} settings, {len(errors)} failed",
                "updated": updated,
                "errors": errors
            }, status=200)  # ✅ Partial success = 200
        
        return Response({
            "detail": "All settings updated successfully",
            "updated": updated
        })

class MemberSettingsView(generics.RetrieveUpdateAPIView):
    permission_classes = [IsAuthenticated]
    serializer_class = MemberSettingsSerializer
    parser_classes = [MultiPartParser, FormParser]

    def get_object(self):
        try:
            return self.request.user.member
        except Member.DoesNotExist:
            raise Http404("Member profile not found")

    def perform_update(self, serializer):
        try:
            instance = serializer.save()

            profile_picture = self.request.FILES.get('profile_picture')
            if profile_picture:
                if instance.profile_picture:
                    instance.profile_picture.delete()
                instance.profile_picture = profile_picture
                instance.save()

            changed_fields = set(serializer.validated_data.keys())
            notification_fields = {'email_notifications', 'sms_notifications'}

            if changed_fields & notification_fields:
                send_mail(
                    subject="Notification Preferences Updated",
                    message="Your notification preferences have been updated",
                    from_email=settings.DEFAULT_FROM_EMAIL,
                    recipient_list=[instance.user.email],
                    fail_silently=False,
                )

        except Exception as e:
            logger.error(f"Failed to update member settings: {str(e)}")
            raise serializers.ValidationError({'detail': 'Failed to update settings', 'error': str(e)})

# -----------------------------
# RESPONSES
# -----------------------------
class AdminResponsesPagination(PageNumberPagination):
    page_size = 10
    page_size_query_param = "page_size"
    max_page_size = 100

    def get_paginated_response(self, data):
        resp = super().get_paginated_response(data)
        # Inject total_pages to match your React expectation
        resp.data["total_pages"] = self.page.paginator.num_pages
        return resp

class AdminResponsesView(APIView):
    permission_classes = [IsAdminUser]

    def get(self, request):
        """
        Lists member->admin message threads as 'responses' with:
        - pagination: page, page_size
        - filters: type in [all|feedback|prayer_request|event_response], search (subject/body/member name)
        Response: { count, next, previous, results: [...], total_pages }
        """
        q = Message.objects.filter(
            Q(sender__is_staff=False) | Q(recipient__is_staff=True)
        ).select_related(
            "sender", "recipient", "sender__member", "recipient__member"
        ).order_by("-sent_at")

        # Filter: type
        type_param = (request.query_params.get("type") or "all").lower()
        if type_param != "all":
            if type_param == "prayer_request":
                q = q.filter(Q(subject__icontains="prayer"))
            elif type_param == "event_response":
                q = q.filter(Q(subject__icontains="event"))
            elif type_param == "feedback":
                q = q.filter(Q(subject__icontains="feedback") | Q(subject__isnull=True))
            # else: leave as-is for unknown value

        # Filter: search (subject/body/sender/recipient names)
        search = (request.query_params.get("search") or "").strip()
        if search:
            q = q.filter(
                Q(subject__icontains=search) |
                Q(body__icontains=search) |
                Q(sender__first_name__icontains=search) |
                Q(sender__last_name__icontains=search) |
                Q(sender__member__first_name__icontains=search) |
                Q(sender__member__last_name__icontains=search) |
                Q(recipient__first_name__icontains=search) |
                Q(recipient__last_name__icontains=search) |
                Q(recipient__member__first_name__icontains=search) |
                Q(recipient__member__last_name__icontains=search)
            )

        paginator = AdminResponsesPagination()
        page = paginator.paginate_queryset(q, request)
        ser = AdminResponseSerializer(page, many=True)
        return paginator.get_paginated_response(ser.data)


# -----------------------------
# AUDIT LOG
# -----------------------------
class AdminAuditLogView(APIView):
    """Admin-only read endpoint for the audit log with date + actor filtering."""
    permission_classes = [IsAdminUser]

    def get(self, request):
        qs = AuditLog.objects.select_related("actor").all()

        if actor_id := request.query_params.get("actor"):
            qs = qs.filter(actor_id=actor_id)
        if action := request.query_params.get("action"):
            qs = qs.filter(action__icontains=action)
        if target_model := request.query_params.get("model"):
            qs = qs.filter(target_model__iexact=target_model)
        if date_from := request.query_params.get("from"):
            qs = qs.filter(timestamp__date__gte=date_from)
        if date_to := request.query_params.get("to"):
            qs = qs.filter(timestamp__date__lte=date_to)

        paginator = PageNumberPagination()
        paginator.page_size = 50
        page = paginator.paginate_queryset(qs, request)
        serializer = AuditLogSerializer(page, many=True)
        return paginator.get_paginated_response(serializer.data)


# -----------------------------
# PRIVATE MEDIA (S3 pre-signed)
# -----------------------------
class PrivateMediaView(APIView):
    """
    Serve private S3/R2 files via pre-signed URL redirect.
    Authenticated users only. Path: /api/media/private/<path>
    """
    permission_classes = [IsAuthenticated]

    def get(self, request, path):
        if not getattr(settings, "AWS_STORAGE_BUCKET_NAME", None):
            # Local dev: serve from MEDIA_ROOT directly
            from django.conf import settings as conf
            import os
            file_path = os.path.join(conf.MEDIA_ROOT, path)
            if not os.path.exists(file_path):
                raise Http404
            from django.http import FileResponse
            return FileResponse(open(file_path, "rb"))

        import boto3
        from botocore.exceptions import ClientError

        s3 = boto3.client(
            "s3",
            region_name=settings.AWS_S3_REGION_NAME,
            endpoint_url=getattr(settings, "AWS_S3_ENDPOINT_URL", None),
            aws_access_key_id=settings.AWS_ACCESS_KEY_ID,
            aws_secret_access_key=settings.AWS_SECRET_ACCESS_KEY,
        )
        try:
            url = s3.generate_presigned_url(
                "get_object",
                Params={"Bucket": settings.AWS_STORAGE_BUCKET_NAME, "Key": path},
                ExpiresIn=3600,
            )
            from django.http import HttpResponseRedirect
            return HttpResponseRedirect(url)
        except ClientError as e:
            logger.error(f"S3 pre-signed URL error: {e}")
            raise Http404


# -----------------------------
# HEALTH CHECK
# -----------------------------
class HealthCheckView(APIView):
    permission_classes = [AllowAny]
    authentication_classes = []

    def get(self, request):
        health = {"status": "ok", "db": False, "redis": False, "celery": False}
        http_status = 200

        # DB check
        try:
            from django.db import connection
            with connection.cursor() as cursor:
                cursor.execute("SELECT 1")
            health["db"] = True
        except Exception as e:
            logger.error(f"Health check DB failed: {e}")
            http_status = 503

        # Redis check
        try:
            from django.core.cache import cache
            cache.set("_health_ping", "1", timeout=5)
            health["redis"] = cache.get("_health_ping") == "1"
            if not health["redis"]:
                http_status = 503
        except Exception as e:
            logger.error(f"Health check Redis failed: {e}")
            http_status = 503

        # Celery check
        try:
            from celery.app.control import Inspect
            from church_backend.celery import app as celery_app
            inspector = Inspect(app=celery_app, timeout=2)
            pong = inspector.ping()
            health["celery"] = bool(pong)
            if not health["celery"]:
                http_status = 503
        except Exception:
            health["celery"] = False
            http_status = 503

        if http_status != 200:
            health["status"] = "degraded"

        return JsonResponse(health, status=http_status)