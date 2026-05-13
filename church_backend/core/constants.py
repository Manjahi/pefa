# core/constants.py
"""
Application constants and configuration
"""

class SettingTypes:
    """System settings with validation"""
    
    SYSTEM_SETTINGS = {
        'site_name': {
            'type': str,
            'default': 'South B PEFA Church',
            'label': 'Church Name'
        },
        'enable_sms_notifications': {
            'type': bool,
            'default': True,
            'label': 'Enable SMS Notifications'
        },
        'enable_email_notifications': {
            'type': bool,
            'default': True,
            'label': 'Enable Email Notifications'
        },
        'max_tithe_amount': {
            'type': int,
            'default': 1000000,
            'min': 1000,
            'max': 10000000,
            'label': 'Maximum Tithe Amount (KSh)'
        },
        'min_tithe_amount': {
            'type': int,
            'default': 1,
            'min': 1,
            'max': 10000,
            'label': 'Minimum Tithe Amount (KSh)'
        },
        'require_member_verification': {
            'type': bool,
            'default': True,
            'label': 'Require Email Verification'
        },
        'auto_confirm_mpesa_tithes': {
            'type': bool,
            'default': True,
            'label': 'Auto-confirm M-Pesa Tithes'
        },
    }


class PaymentMethods:
    """Payment method constants"""
    MPESA = 'M-Pesa'
    BANK = 'Bank'
    CASH = 'Cash'
    
    CHOICES = [
        (MPESA, 'M-Pesa'),
        (BANK, 'Bank Transfer'),
        (CASH, 'Cash'),
    ]


class TitheStatus:
    """Tithe status constants"""
    PENDING = 'Pending'
    CONFIRMED = 'Confirmed'
    VOIDED = 'Voided'
    
    CHOICES = [
        (PENDING, 'Pending'),
        (CONFIRMED, 'Confirmed'),
        (VOIDED, 'Voided'),
    ]


class NotificationType:
    """Notification type constants"""
    EMAIL = 'email'
    SMS = 'sms'
    SYSTEM = 'system'
    
    CHOICES = [
        (EMAIL, 'Email'),
        (SMS, 'SMS'),
        (SYSTEM, 'System'),
    ]