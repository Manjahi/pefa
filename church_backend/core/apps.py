from django.apps import AppConfig
from django.db.models.signals import post_migrate

def create_admin_group(sender, **kwargs):
    from django.contrib.auth.models import Group, Permission
    from django.contrib.contenttypes.models import ContentType
    from core.models import Member
    
    admin_group, created = Group.objects.get_or_create(name="Admin")
    if created:
        ct = ContentType.objects.get_for_model(Member)
        permissions = Permission.objects.filter(content_type=ct)
        admin_group.permissions.set(permissions)
        
        # Add existing staff to Admin group and sync their Member.role
        from django.contrib.auth import get_user_model
        User = get_user_model()
        for user in User.objects.filter(is_staff=True):
            user.groups.add(admin_group)
            if hasattr(user, 'member'):
                user.member.role = "ADMIN"
                user.member.save()

class CoreConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "core"

    def ready(self):
        post_migrate.connect(create_admin_group, sender=self)
