# core/services/mpesa.py
import requests
import base64
import datetime
import logging
from django.utils import timezone
from django.conf import settings
from ..models import MpesaTransaction

logger = logging.getLogger(__name__)


class MpesaGateway:
    """
    M-Pesa STK Push Gateway with automatic token management
    """
    
    def __init__(self):
        self.consumer_key = settings.MPESA_CONSUMER_KEY
        self.consumer_secret = settings.MPESA_CONSUMER_SECRET
        self.business_shortcode = settings.MPESA_BUSINESS_SHORTCODE
        self.passkey = settings.MPESA_PASSKEY
        self.callback_url = settings.MPESA_CALLBACK_URL
        self.base_url = settings.MPESA_BASE_URL
        self.access_token = None
        self.token_expiry = None
        
        # Validate configuration
        if not all([self.consumer_key, self.consumer_secret, self.business_shortcode, self.passkey]):
            logger.error("M-Pesa configuration incomplete!")

    def get_access_token(self):
        """Get or refresh M-Pesa access token"""
        # Return cached token if still valid
        if self.access_token and self.token_expiry and self.token_expiry > timezone.now():
            return self.access_token
        
        url = f"{self.base_url}/oauth/v1/generate?grant_type=client_credentials"
        auth = (self.consumer_key, self.consumer_secret)
        
        try:
            response = requests.get(url, auth=auth, timeout=20)
            response.raise_for_status()
            data = response.json()
            
            self.access_token = data['access_token']
            # Token expires in 3599 seconds, cache for 55 minutes to be safe
            self.token_expiry = timezone.now() + datetime.timedelta(minutes=55)
            
            logger.info("M-Pesa access token obtained successfully")
            return self.access_token
            
        except requests.exceptions.RequestException as e:
            logger.error(f"M-Pesa token request failed: {e}")
            return None
        except Exception as e:
            logger.error(f"M-Pesa token error: {e}")
            return None

    def generate_timestamp(self):
        """Generate timestamp in M-Pesa required format"""
        return datetime.datetime.now().strftime('%Y%m%d%H%M%S')

    def generate_password(self, timestamp=None):
        """Generate M-Pesa password from shortcode, passkey and timestamp"""
        if not timestamp:
            timestamp = self.generate_timestamp()
        data = f"{self.business_shortcode}{self.passkey}{timestamp}"
        return base64.b64encode(data.encode()).decode()

    def stk_push(self, phone_number, amount, account_reference, transaction_desc, member=None):
        """
        Initiate M-Pesa STK Push request
        
        Args:
            phone_number: Customer phone number (format: 254XXXXXXXXX)
            amount: Transaction amount
            account_reference: Reference for the transaction
            transaction_desc: Description of the transaction
            member: Optional Member object to link transaction
            
        Returns:
            dict: API response or None on failure
        """
        access_token = self.get_access_token()
        if not access_token:
            logger.error("Cannot initiate STK push without access token")
            return None

        url = f"{self.base_url}/mpesa/stkpush/v1/processrequest"
        headers = {
            "Authorization": f"Bearer {access_token}",
            "Content-Type": "application/json"
        }
        
        timestamp = self.generate_timestamp()
        password = self.generate_password(timestamp)
        
        payload = {
            "BusinessShortCode": self.business_shortcode,
            "Password": password,
            "Timestamp": timestamp,
            "TransactionType": "CustomerPayBillOnline",
            "Amount": int(amount),
            "PartyA": phone_number,
            "PartyB": self.business_shortcode,
            "PhoneNumber": phone_number,
            "CallBackURL": self.callback_url,
            "AccountReference": account_reference,
            "TransactionDesc": transaction_desc
        }

        try:
            response = requests.post(url, json=payload, headers=headers, timeout=30)
            response.raise_for_status()
            data = response.json()

            # Check if request was successful
            if data.get('ResponseCode') == '0':
                # Create transaction record
                transaction = MpesaTransaction.objects.create(
                    merchant_request_id=data.get('MerchantRequestID'),
                    checkout_request_id=data.get('CheckoutRequestID'),
                    phone_number=phone_number,
                    amount=amount,
                    member=member,
                    status='pending'
                )
                
                logger.info(f"M-Pesa STK initiated: {transaction.checkout_request_id} for {phone_number}")
                return data
            else:
                logger.error(f"M-Pesa STK failed: {data.get('ResponseDescription', 'Unknown error')}")
                return None
                
        except requests.exceptions.RequestException as e:
            logger.error(f"M-Pesa STK request failed: {e}")
            return None
        except Exception as e:
            logger.error(f"STK Push error: {e}")
            return None

    def query_transaction(self, checkout_request_id):
        """
        Query the status of an M-Pesa transaction
        
        Args:
            checkout_request_id: The CheckoutRequestID from STK push
            
        Returns:
            dict: Transaction status or None on failure
        """
        access_token = self.get_access_token()
        if not access_token:
            return None

        url = f"{self.base_url}/mpesa/stkpushquery/v1/query"
        headers = {
            "Authorization": f"Bearer {access_token}",
            "Content-Type": "application/json"
        }
        
        timestamp = self.generate_timestamp()
        password = self.generate_password(timestamp)
        
        payload = {
            "BusinessShortCode": self.business_shortcode,
            "Password": password,
            "Timestamp": timestamp,
            "CheckoutRequestID": checkout_request_id
        }

        try:
            response = requests.post(url, json=payload, headers=headers, timeout=30)
            response.raise_for_status()
            data = response.json()
            
            logger.info(f"Transaction query result: {data.get('ResultCode')} - {data.get('ResultDesc')}")
            return data
            
        except Exception as e:
            logger.error(f"Transaction query error: {e}")
            return None


# Singleton instance
_mpesa_gateway = None

def get_mpesa_gateway():
    """Get singleton M-Pesa gateway instance"""
    global _mpesa_gateway
    if _mpesa_gateway is None:
        _mpesa_gateway = MpesaGateway()
    return _mpesa_gateway