from django.contrib import admin
from django.utils.html import format_html
from django.urls import reverse

from .models import Member, MpesaTransaction, Tithe, Notification, Notice, Message


@admin.action(description="Resend email verification link")
def resend_verification(modeladmin, request, queryset):
    from core.services.messenger import send_verification_email  # adjust path if needed
    count = 0
    for member in queryset.select_related('user'):
        if member.user and not member.user.is_active:
            send_verification_email(member.user)
            count += 1
    modeladmin.message_user(request, f"Verification email sent to {count} member(s).")


@admin.register(Member)
class MemberAdmin(admin.ModelAdmin):
    list_display = (
        'member_number', 'full_name', 'phone', 'email', 'marital_status',
        'joined_at', 'user_status', 'admin_actions', 'email_notifications', 'sms_notifications'
    )
    search_fields = ('first_name', 'middle_name', 'last_name', 'phone', 'email', 'member_number')
    list_filter = ('marital_status', 'joined_at', 'salutation', 'user__is_active', 'email_notifications', 'sms_notifications')
    list_editable = ('email_notifications', 'sms_notifications')
    list_select_related = ('user',)
    readonly_fields = ('member_number','joined_at',)
    actions = [resend_verification]
    fieldsets = (
        ('Personal Info', {
            'fields': ('salutation', 'first_name', 'middle_name', 'last_name', 'user')
        }),
        ('Contact Info', {
            'fields': ('phone', 'email', 'address', 'city', 'postal_code')
        }),
        ('Membership Details', {
            'fields': ('member_number', 'id_number', 'marital_status', 'joined_at')
        }),
    )
    list_per_page = 25

    def full_name(self, obj):
        return obj.full_name()
    full_name.short_description = 'Full Name'

    def user_status(self, obj):
        return obj.user.is_active if obj.user else False
    user_status.boolean = True
    user_status.short_description = 'Active'

    def admin_actions(self, obj):
        return format_html(
            '<a class="button" href="{}">View</a>&nbsp;'
            '<a class="button" href="{}">Edit</a>',
            reverse('admin:core_member_change', args=[obj.pk]),
            reverse('admin:core_member_change', args=[obj.pk]),
        )
    admin_actions.short_description = 'Actions'


@admin.register(Tithe)
class TitheAdmin(admin.ModelAdmin):
    list_display = ('member_display', 'amount_formatted', 'method', 'status_badge', 'sent_at', 'admin_actions', 'status')
    search_fields = ('member__first_name', 'member__last_name', 'reference', 'member__member_number')
    list_filter = ('method', 'status', 'sent_at')
    list_editable = ('status',)
    list_select_related = ('member',)
    date_hierarchy = 'sent_at'
    actions = ['mark_as_confirmed', 'mark_as_pending']
    list_per_page = 50

    def member_display(self, obj):
        url = reverse('admin:core_member_change', args=[obj.member.pk])
        return format_html('<a href="{}">{}</a>', url, f"{obj.member.full_name()} (#{obj.member.member_number})")
    member_display.short_description = 'Member'
    member_display.admin_order_field = 'member__member_number'

    def amount_formatted(self, obj):
        return f"KSh {obj.amount:,.2f}"
    amount_formatted.short_description = 'Amount'
    amount_formatted.admin_order_field = 'amount'

    def status_badge(self, obj):
        color = {'Confirmed': 'green', 'Pending': 'orange', 'Voided': 'red'}.get(obj.status, 'gray')
        return format_html(
            '<span style="color:white;background-color:{};padding:3px 8px;border-radius:10px;">{}</span>',
            color, obj.status
        )
    status_badge.short_description = 'Status'

    def admin_actions(self, obj):
        return format_html('<a class="button" href="{}">View</a>',
                           reverse('admin:core_tithe_change', args=[obj.pk]))
    admin_actions.short_description = ''

    
    def mark_as_confirmed(self, request, queryset):
        updated = 0
        from core.services.messenger import send_tithe_confirmation
        for tithe in queryset.select_related('member'):
            if tithe.status != 'Confirmed':
                tithe.status = 'Confirmed'
                tithe.save(update_fields=['status'])
                # EITHER inline:
                send_tithe_confirmation(tithe)
                # OR async: send_tithe_notifications.delay(tithe.id)
                updated += 1
        self.message_user(request, f"{updated} tithes confirmed and notifications sent (prefs respected).")
    
    def mark_as_pending(self, request, queryset):
        count = queryset.update(status='Pending')
        self.message_user(request, f"{count} tithes set to pending")


@admin.register(Notification)
class NotificationAdmin(admin.ModelAdmin):
    list_display = ('member_display', 'message_preview', 'type_badge', 'sent_at')
    search_fields = ('message', 'member__first_name', 'member__last_name')
    list_filter = ('type', 'sent_at')
    list_select_related = ('member',)
    readonly_fields = ('sent_at',)
    list_per_page = 30

    def member_display(self, obj):
        if obj.member:
            url = reverse('admin:core_member_change', args=[obj.member.pk])
            return format_html('<a href="{}">{}</a>', url, obj.member.full_name())
        return "System Notification"
    member_display.short_description = 'Member'

    def message_preview(self, obj):
        return obj.message[:50] + ('...' if len(obj.message) > 50 else '')
    message_preview.short_description = 'Message'

    def type_badge(self, obj):
        colors = {'email': 'blue', 'sms': 'green', 'system': 'purple'}
        return format_html(
            '<span style="color: white; background-color: {}; padding: 3px 8px; border-radius: 10px;">{}</span>',
            colors.get(obj.type, 'gray'), obj.type.upper()
        )
    type_badge.short_description = 'Type'


@admin.register(Notice)
class NoticeAdmin(admin.ModelAdmin):
    list_display = ('title', 'created_at', 'posted_by_display', 'is_important')
    # If model field is `body`, keep as is. If it’s `message`, change accordingly:
    search_fields = ('title', 'body', 'posted_by__username')
    list_filter = ('created_at', 'is_important')
    list_editable = ('is_important',)
    date_hierarchy = 'created_at'

    def posted_by_display(self, obj):
        return obj.posted_by.get_full_name() or obj.posted_by.username
    posted_by_display.short_description = 'Posted By'


@admin.register(Message)
class MessageAdmin(admin.ModelAdmin):
    list_display = ('sender_display', 'recipient_display', 'body_preview', 'sent_at', 'is_read')
    search_fields = ('subject', 'body', 'sender__username', 'recipient__username')
    list_filter = ('is_read', 'sent_at')
    readonly_fields = ('sent_at',)
    list_editable = ('is_read',)
    list_select_related = ('sender', 'recipient',)

    def sender_display(self, obj):
        return obj.sender.get_full_name() or obj.sender.username
    sender_display.short_description = 'From'

    def recipient_display(self, obj):
        return obj.recipient.get_full_name() or obj.recipient.username
    recipient_display.short_description = 'To'

    def body_preview(self, obj):
        return obj.body[:50] + ('...' if len(obj.body) > 50 else '')
    body_preview.short_description = 'Message'


@admin.register(MpesaTransaction)
class MpesaTransactionAdmin(admin.ModelAdmin):
    list_display = ('merchant_request_id', 'phone_number', 'amount', 'status', 'created_at')
    list_filter = ('status', 'created_at')
    search_fields = ('merchant_request_id', 'checkout_request_id', 'mpesa_receipt_number', 'phone_number')
    readonly_fields = ('created_at', 'updated_at')
    ordering = ('-created_at',)

    def has_add_permission(self, request):
        return False  # Transactions are created automatically
