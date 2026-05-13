# core/management/commands/register_daraja_urls.py
import requests
from django.core.management.base import BaseCommand, CommandError
from django.conf import settings
from requests.auth import HTTPBasicAuth

class Command(BaseCommand):
    help = "Register M-Pesa C2B Confirmation and Validation URLs (Daraja API)."

    def add_arguments(self, parser):
        parser.add_argument(
            "--force",
            action="store_true",
            help="Skip confirmation prompt (use carefully in production).",
        )

    def handle(self, *args, **options):
        env = getattr(settings, "MPESA_ENVIRONMENT", "sandbox")
        shortcode = getattr(settings, "MPESA_C2B_SHORTCODE", None)
        confirmation_url = getattr(settings, "MPESA_C2B_CONFIRMATION_URL", None)
        validation_url = getattr(settings, "MPESA_C2B_VALIDATION_URL", None)
        response_type = getattr(settings, "MPESA_C2B_RESPONSE_TYPE", "Completed")
        consumer_key = getattr(settings, "MPESA_CONSUMER_KEY", None)
        consumer_secret = getattr(settings, "MPESA_CONSUMER_SECRET", None)

        if not all([shortcode, confirmation_url, consumer_key, consumer_secret]):
            raise CommandError("Missing required M-Pesa configuration in settings or .env")

        # Select base URL depending on environment
        base_url = (
            "https://sandbox.safaricom.co.ke"
            if env.lower() == "sandbox"
            else "https://api.safaricom.co.ke"
        )

        self.stdout.write(self.style.NOTICE(f"\nRegistering Daraja URLs for environment: {env.upper()}"))
        self.stdout.write(f"Shortcode        : {shortcode}")
        self.stdout.write(f"Confirmation URL : {confirmation_url}")
        self.stdout.write(f"Validation URL   : {validation_url or '(none)'}")
        self.stdout.write(f"Response Type    : {response_type}\n")

        # Safety confirmation for production
        if env.lower() == "production" and not options["force"]:
            confirm = input(
                "⚠️  You are about to register PRODUCTION URLs. Type 'REGISTER' to continue: "
            ).strip()
            if confirm != "REGISTER":
                raise CommandError("Aborted by user")

        # Step 1: Get access token
        token_url = f"{base_url}/oauth/v1/generate?grant_type=client_credentials"
        token_response = requests.get(token_url, auth=HTTPBasicAuth(consumer_key, consumer_secret))
        if token_response.status_code != 200:
            raise CommandError(f"Token request failed: {token_response.text}")

        access_token = token_response.json().get("access_token")
        if not access_token:
            raise CommandError("Failed to get access token")

        # Step 2: Register URLs
        register_url = f"{base_url}/mpesa/c2b/v1/registerurl"
        headers = {"Authorization": f"Bearer {access_token}", "Content-Type": "application/json"}
        payload = {
            "ShortCode": shortcode,
            "ResponseType": response_type,
            "ConfirmationURL": confirmation_url,
            "ValidationURL": validation_url or confirmation_url,
        }

        self.stdout.write("→ Sending registration request to Safaricom...")
        response = requests.post(register_url, json=payload, headers=headers)

        if response.status_code != 200:
            raise CommandError(f"Registration failed ({response.status_code}): {response.text}")

        data = response.json()
        code = data.get("ResponseCode")
        desc = data.get("ResponseDescription")
        ocid = data.get("OriginatorCoversationID") or data.get("OriginatorConversationID")

        self.stdout.write(self.style.SUCCESS(f"\n✓ Registration successful!"))
        self.stdout.write(f"  ResponseCode           : {code}")
        self.stdout.write(f"  ResponseDescription     : {desc}")
        self.stdout.write(f"  OriginatorConversationID: {ocid}\n")
        self.stdout.write(self.style.SUCCESS("Daraja URLs have been registered successfully."))
