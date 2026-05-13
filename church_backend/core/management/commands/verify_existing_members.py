# Create: core/management/commands/verify_existing_members.py

from django.core.management.base import BaseCommand
from django.contrib.auth import get_user_model

User = get_user_model()

class Command(BaseCommand):
    help = 'Verify all existing members (activate users created before email verification)'

    def add_arguments(self, parser):
        parser.add_argument(
            '--dry-run',
            action='store_true',
            help='Show what would be verified without making changes',
        )

    def handle(self, *args, **options):
        dry_run = options['dry_run']
        
        # Find all inactive users
        inactive_users = User.objects.filter(is_active=False)
        count = inactive_users.count()
        
        if count == 0:
            self.stdout.write(self.style.SUCCESS('No inactive users found'))
            return
        
        self.stdout.write(f'Found {count} inactive user(s)')
        
        if dry_run:
            self.stdout.write(self.style.WARNING('DRY RUN - No changes will be made'))
            for user in inactive_users:
                self.stdout.write(f'  Would verify: {user.username} ({user.email})')
            return
        
        # Activate all inactive users
        updated = inactive_users.update(is_active=True)
        
        self.stdout.write(
            self.style.SUCCESS(f'Successfully verified {updated} user(s)')
        )
        
        # List verified users
        for user in User.objects.filter(id__in=inactive_users.values_list('id', flat=True)):
            self.stdout.write(f'  ✓ {user.username} ({user.email})')