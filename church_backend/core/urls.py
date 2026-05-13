from django.urls import path, include
from rest_framework.routers import DefaultRouter
from django.views.decorators.csrf import csrf_exempt, ensure_csrf_cookie

from core.views_c2b import C2BValidationView, C2BConfirmationView
from .views import (
    AdminAuditLogView,
    CustomTokenObtainPairView,
    EmailVerificationView,
    HealthCheckView,
    MemberDashboardView,
    MemberProfileView,
    NotificationTypesView,
    PrivateMediaView,
    ResendVerificationView,
    UserStatusView,
    index,
    RegisterView,
    LogoutView,
    TitheExportView,
    MemberViewSet,
    MemberAdminViewSet,
    PasswordChangeView,
    PasswordResetRequestView,
    PasswordResetConfirmView,
    MemberMessageViewSet,
    MemberNotificationViewSet,
    MemberTitheViewSet,
    MemberTitheExportView,
    MemberSettingsView,
    mark_notice_as_read,
    MemberNoticeViewSet,
    AdminDashboard,
    AdminProfileView,
    AdminMessageViewSet,
    AdminNotificationViewSet,
    AdminTitheViewSet,
    AdminSettingsView,
    AdminNoticeViewSet,
    AdminAnalyticsView,
    AdminResponsesView,
    AdminLoginView,
    BaseLoginView,
    MpesaSTKPushView,
    MpesaTransactionStatusView,
)
from rest_framework_simplejwt.views import TokenRefreshView, TokenVerifyView

router = DefaultRouter()
router.register(r'members', MemberViewSet, basename='member')
router.register(r'admin/notices', AdminNoticeViewSet, basename='admin-notices')
router.register(r'members/notices', MemberNoticeViewSet, basename='member-notices')

api_patterns = [
    # Public root
    path('', index, name='api-root'),

    # Authentication - ✅ FIXED: Remove CSRF decorators causing 403
    path('auth/', include([
        path('register/', RegisterView.as_view(), name='register'),
        path('verify-email/', EmailVerificationView.as_view(), name='verify-email'),
        path('resend-verification/', ResendVerificationView.as_view(), name='resend-verification'),
        path('login/', BaseLoginView.as_view(), name='login'),  # ✅ Use base class
        path('admin-login/', AdminLoginView.as_view(), name='admin-login'),
        path('logout/', LogoutView.as_view(), name='logout'),
        path('user/status/', UserStatusView.as_view(), name='user-status'),
        path('token/', include([
            path('', CustomTokenObtainPairView.as_view(), name='token_obtain_pair'),
            path('refresh/', TokenRefreshView.as_view(), name='token_refresh'),
            path('verify/', TokenVerifyView.as_view(), name='token_verify'),
        ])),
        path('password/', include([
            path('change/', PasswordChangeView.as_view(), name='password-change'),
            path('reset/', PasswordResetRequestView.as_view(), name='password-reset'),  # ✅ Remove csrf_exempt
            path('reset/confirm/', PasswordResetConfirmView.as_view(), name='password-reset-confirm'),
        ])),
    ])),

    # Member endpoints
    path('members/', include([
        path('dashboard/', MemberDashboardView.as_view(), name='member-dashboard'),
        path('profile/', MemberProfileView.as_view(), name='member-profile'),
        path('me/', MemberViewSet.as_view({'get': 'me'}), name='member-me'),
        path('tithes/', include([
            path('', MemberTitheViewSet.as_view({'get': 'list', 'post': 'create'}), name='member-tithes'),
            path('summary/', MemberTitheViewSet.as_view({'get': 'summary'}), name='member-tithes-summary'),
            path('export/', MemberTitheExportView.as_view(), name='member-tithe-export'),
        ])),
        path('notices/', MemberNoticeViewSet.as_view({'get': 'list'}), name='member-notices'),
        path('notices/<int:notice_id>/read/', mark_notice_as_read, name='mark-notice-read'),
        path('settings/', MemberSettingsView.as_view(), name='member-settings'),
        path('messages/', MemberMessageViewSet.as_view({'get': 'list', 'post': 'create'}), name='member-messages'),
        path('notifications/', MemberNotificationViewSet.as_view({'get': 'list'}), name='member-notifications'),
    ])),

    # Admin endpoints
    path('admin/', include([
        path('dashboard/', AdminDashboard.as_view(), name='admin-dashboard'),
        path('profile/', AdminProfileView.as_view(), name='admin-profile'),

        path('members/', include([
            path('', MemberAdminViewSet.as_view({'get': 'list', 'post': 'create'}), name='admin-members-list'),
            path('bulk-import/', MemberAdminViewSet.as_view({'post': 'bulk_import'}), name='member-bulk-import'),
            path('<int:pk>/', MemberAdminViewSet.as_view({'get': 'retrieve', 'patch': 'partial_update'}), name='admin-member-detail'),  # ✅ ADDED
            path('<int:pk>/status/', MemberAdminViewSet.as_view({'patch': 'status'}), name='member-status'),  # ✅ ADDED
            path('<int:pk>/reset-password/', MemberAdminViewSet.as_view({'post': 'reset_password'}), name='member-reset-password'),
        ])),

        path('tithes/', include([
            path('', AdminTitheViewSet.as_view({'get': 'list', 'post': 'create'}), name='admin-tithes'),  # ✅ Added POST
            path('<int:pk>/', AdminTitheViewSet.as_view({'get': 'retrieve', 'patch': 'partial_update', 'delete': 'destroy'}), name='admin-tithe-detail'),  # ✅ ADDED
            path('export/', TitheExportView.as_view(), name='admin-tithe-export'),
            path('cash-entry/', AdminTitheViewSet.as_view({'post': 'cash_entry'}), name='admin-tithe-cash-entry'),
            path('bulk-confirm/', AdminTitheViewSet.as_view({'post': 'bulk_confirm'}), name='admin-tithe-bulk-confirm'),
            path('analytics/', AdminTitheViewSet.as_view({'get': 'analytics'}), name='admin-tithe-analytics'),
            path('summary/', AdminTitheViewSet.as_view({'get': 'summary'}), name='admin-tithe-summary'),
        ])),

        path('notifications/', include([
            path('', AdminNotificationViewSet.as_view({'get': 'list'}), name='admin-notifications'),
            path('broadcast/', AdminNotificationViewSet.as_view({'post': 'broadcast'}), name='admin-notification-broadcast'),
            path('types/', NotificationTypesView.as_view(), name='admin-notification-types'),
        ])),

        path('messages/', include([
            path('', AdminMessageViewSet.as_view({'get': 'list'}), name='admin-messages'),
            path('<int:pk>/reply/', AdminMessageViewSet.as_view({'post': 'reply'}), name='message-reply'),
            path('<int:pk>/mark-read/', AdminMessageViewSet.as_view({'post': 'mark_read'}), name='message-mark-read'),
        ])),

        path('responses/', AdminResponsesView.as_view(), name='admin-responses'),
        path('settings/', AdminSettingsView.as_view(), name='admin-settings'),
        path('analytics/', AdminAnalyticsView.as_view(), name='admin-analytics'),
        path('audit-log/', AdminAuditLogView.as_view(), name='admin-audit-log'),
    ])),

    # M-Pesa endpoints
    path('mpesa/', include([
        path('stk-push/', MpesaSTKPushView.as_view(), name='mpesa-stk-push'),
        path('status/<str:checkout_request_id>/', MpesaTransactionStatusView.as_view(), name='mpesa-status'),
        path('c2b/validation/', C2BValidationView.as_view(), name='mpesa-c2b-validation'),
        path('c2b/confirmation/', C2BConfirmationView.as_view(), name='mpesa-c2b-confirmation'),
    ])),

    # Shared notices
    path('notices/', include([
        path('', MemberNoticeViewSet.as_view({'get': 'list'}), name='notices'),
        path('<int:notice_id>/read/', mark_notice_as_read, name='mark-notice-read'),
    ])),
    
    # Router catch-all
    path('', include(router.urls)),

    # Infrastructure
    path('health/', HealthCheckView.as_view(), name='health-check'),
    path('media/private/<path:path>', PrivateMediaView.as_view(), name='private-media'),
]

urlpatterns = api_patterns