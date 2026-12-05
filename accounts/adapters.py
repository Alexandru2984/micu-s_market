# accounts/adapters.py
import re

from allauth.account.adapter import DefaultAccountAdapter
from allauth.mfa.adapter import DefaultMFAAdapter
from allauth.mfa.models import Authenticator
from django.contrib.auth.models import User

from .mfa_crypto import decrypt_secret, encrypt_secret


class CustomAccountAdapter(DefaultAccountAdapter):
    def generate_unique_username(self, txts, regex=None):
        """
        Generate a unique username from the email
        """
        # Extract the local part of the email
        if txts:
            email_part = txts[0].split('@')[0]
            # Strip special characters
            username = re.sub(r'[^a-zA-Z0-9._-]', '', email_part)
            username = username[:30]  # Limit to 30 characters

            # Check whether it already exists
            counter = 1
            original_username = username
            while User.objects.filter(username=username).exists():
                username = f"{original_username}{counter}"
                counter += 1
                if len(username) > 30:
                    username = f"{original_username[:25]}{counter}"
            
            return username
        
        # Fall back to the default method
        return super().generate_unique_username(txts, regex)

    def populate_username(self, request, user):
        """
        Populate the username for a new user
        """
        if hasattr(user, 'email') and user.email:
            username = self.generate_unique_username([user.email])
            user.username = username


class StaffMFAAdapter(DefaultMFAAdapter):
    def encrypt(self, text):
        return encrypt_secret(text)

    def decrypt(self, encrypted_text):
        return decrypt_secret(encrypted_text)

    def can_delete_authenticator(self, authenticator):
        if not super().can_delete_authenticator(authenticator):
            return False
        if authenticator.user.is_staff and authenticator.type != Authenticator.Type.RECOVERY_CODES:
            return Authenticator.objects.filter(
                user_id=authenticator.user_id,
            ).exclude(pk=authenticator.pk).exclude(type=Authenticator.Type.RECOVERY_CODES).exists()
        return True
