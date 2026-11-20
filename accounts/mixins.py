from functools import wraps

from django.contrib import messages
from django.contrib.auth import logout
from django.contrib.auth.mixins import LoginRequiredMixin
from django.core.exceptions import PermissionDenied
from django.shortcuts import redirect

from .models import Profile


def _get_or_ensure_profile(user):
    profile = getattr(user, 'profile', None)
    if profile is None:
        role = Profile.ROLE_SUPER_ADMIN if user.is_superuser else (
            Profile.ROLE_ADMIN if user.is_staff else Profile.ROLE_USER
        )
        status = Profile.STATUS_APPROVED if (user.is_superuser or user.is_staff) else Profile.STATUS_PENDING
        profile, _ = Profile.objects.get_or_create(
            user=user,
            defaults={'role': role, 'status': status},
        )
    return profile


def _check_user_approved(request):
    """Returns None if allowed, or a redirect response if unapproved."""
    if request.user.is_superuser:
        return None
    profile = _get_or_ensure_profile(request.user)
    if profile.status != Profile.STATUS_APPROVED:
        status_val = profile.status
        reason = profile.rejection_reason
        logout(request)
        if status_val == Profile.STATUS_PENDING:
            messages.warning(
                request,
                "Your account is awaiting administrator approval. You will be notified by email once approved.",
            )
        elif status_val == Profile.STATUS_REJECTED:
            msg = "Your account registration was not approved."
            if reason:
                msg += f" Reason: {reason}"
            messages.error(request, msg)
        elif status_val == Profile.STATUS_SUSPENDED:
            messages.error(request, "Your account has been suspended. Please contact an administrator.")
        return redirect(f"/accounts/awaiting-approval/?status={status_val}")
    return None


class ApprovedUserRequiredMixin(LoginRequiredMixin):
    """Require an authenticated user whose Profile status is Approved."""

    def dispatch(self, request, *args, **kwargs):
        if not request.user.is_authenticated:
            return self.handle_no_permission()
        redirect_res = _check_user_approved(request)
        if redirect_res is not None:
            return redirect_res
        return super().dispatch(request, *args, **kwargs)


class AdminRequiredMixin(ApprovedUserRequiredMixin):
    """Server-side guard enforcing Admin (staff) or Super Admin role + Approved status."""

    def dispatch(self, request, *args, **kwargs):
        if not request.user.is_authenticated:
            return self.handle_no_permission()
        redirect_res = _check_user_approved(request)
        if redirect_res is not None:
            return redirect_res
        profile = _get_or_ensure_profile(request.user)
        if not profile.is_admin_role:
            raise PermissionDenied("Administrator privileges are required to access this resource.")
        return super().dispatch(request, *args, **kwargs)


class SuperAdminRequiredMixin(AdminRequiredMixin):
    """Server-side guard requiring Super Admin privileges."""

    def dispatch(self, request, *args, **kwargs):
        res = super().dispatch(request, *args, **kwargs)
        if not request.user.is_authenticated:
            return res
        profile = _get_or_ensure_profile(request.user)
        if not (request.user.is_superuser or profile.role == Profile.ROLE_SUPER_ADMIN):
            raise PermissionDenied("Super Administrator privileges are required.")
        return res


def approved_user_required(view_func):
    @wraps(view_func)
    def _wrapped(request, *args, **kwargs):
        if not request.user.is_authenticated:
            return redirect(f"/accounts/login/?next={request.path}")
        redirect_res = _check_user_approved(request)
        if redirect_res is not None:
            return redirect_res
        return view_func(request, *args, **kwargs)

    return _wrapped


def admin_required(view_func):
    @wraps(view_func)
    def _wrapped(request, *args, **kwargs):
        if not request.user.is_authenticated:
            return redirect(f"/accounts/login/?next={request.path}")
        redirect_res = _check_user_approved(request)
        if redirect_res is not None:
            return redirect_res
        profile = _get_or_ensure_profile(request.user)
        if not profile.is_admin_role:
            raise PermissionDenied("Administrator privileges are required.")
        return view_func(request, *args, **kwargs)

    return _wrapped

