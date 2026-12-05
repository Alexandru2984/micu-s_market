from urllib.parse import urlencode

from allauth.account.models import EmailAddress
from allauth.mfa.models import Authenticator
from django.shortcuts import redirect, render
from django.urls import reverse
from django.utils.cache import add_never_cache_headers
from django.utils.deprecation import MiddlewareMixin

from .mfa import has_staff_mfa


class StaffMFAMiddleware(MiddlewareMixin):
    """Gate privileged views and enrolled staff's MFA management, including old sessions."""

    def process_view(self, request, view_func, view_args, view_kwargs):
        match = request.resolver_match
        privileged = (
            match.app_name == "admin" and match.url_name != "logout"
        ) or (match.app_name == "dashboard" and match.url_name != "seller_insights")
        mfa_management = (match.url_name or "").startswith("mfa_") and match.url_name not in {
            "mfa_reauthenticate", "mfa_authenticate",
        }
        request.staff_mfa_private = privileged or mfa_management
        user = request.user
        if not user.is_authenticated or not user.is_active or not user.is_staff:
            return None
        enrolled = Authenticator.objects.filter(user=user).exclude(type=Authenticator.Type.RECOVERY_CODES).exists()
        if not privileged and not (mfa_management and enrolled):
            return None
        if not EmailAddress.objects.filter(user=user, verified=True).exists():
            target = reverse("account_email")
        elif has_staff_mfa(request):
            return None
        else:
            target = reverse("mfa_reauthenticate" if enrolled else "mfa_activate_totp")
        if request.method not in {"GET", "HEAD", "OPTIONS"}:
            return render(request, "mfa/staff_required.html", {"mfa_url": target}, status=403)
        return redirect(target + "?" + urlencode({"next": request.get_full_path()}))

    def process_response(self, request, response):
        match = getattr(request, "resolver_match", None)
        if getattr(request, "staff_mfa_private", False) or (
            match and (match.url_name or "").startswith("mfa_")
        ):
            add_never_cache_headers(response)
        return response
