from django.contrib import messages
from django.contrib.auth import logout
from django.shortcuts import redirect

from .mixins import _get_or_ensure_profile
from .models import Profile


class ApprovalStatusMiddleware:
    """
    Enforces that only Approved users (or superusers) maintain active authenticated sessions.
    If an admin suspends, rejects, or reverts a user to Pending, their session is ended immediately.
    """

    SAFE_PREFIXES = (
        '/accounts/logout/',
        '/accounts/awaiting-approval/',
        '/static/',
        '/media/',
    )

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        if (
            request.user.is_authenticated
            and not request.user.is_superuser
            and not any(request.path.startswith(prefix) for prefix in self.SAFE_PREFIXES)
        ):
            profile = _get_or_ensure_profile(request.user)
            if profile.status != Profile.STATUS_APPROVED:
                status_val = profile.status
                reason = profile.rejection_reason
                logout(request)
                if status_val == Profile.STATUS_PENDING:
                    messages.warning(
                        request,
                        "Your account is awaiting administrator approval before you can sign in.",
                    )
                elif status_val == Profile.STATUS_REJECTED:
                    msg = "Your account registration was rejected."
                    if reason:
                        msg += f" Reason: {reason}"
                    messages.error(request, msg)
                elif status_val == Profile.STATUS_SUSPENDED:
                    messages.error(request, "Your account has been suspended by an administrator.")
                return redirect(f"/accounts/awaiting-approval/?status={status_val}")

        return self.get_response(request)

