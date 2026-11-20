import time

from django.conf import settings
from django.contrib import messages
from django.contrib.auth import logout
from django.contrib.auth.models import User
from django.http import JsonResponse
from django.shortcuts import redirect, render
from django.urls import resolve, reverse

from core.models import SiteSetting


def get_effective_idle_timeout_minutes(request=None) -> int:
    """Return active session inactivity timeout in minutes (SiteSetting override or settings.SESSION_IDLE_TIMEOUT_MINUTES)."""
    try:
        settings_obj = getattr(request, '_site_settings_obj', None) if request is not None else None
        if settings_obj is None:
            settings_obj = SiteSetting.get_solo()
            if request is not None:
                request._site_settings_obj = settings_obj
        if settings_obj:
            return settings_obj.get_idle_timeout_minutes()
    except Exception:
        pass
    try:
        return max(1, int(getattr(settings, 'SESSION_IDLE_TIMEOUT_MINUTES', 15)))
    except (TypeError, ValueError):
        return 15


class MaintenanceModeMiddleware:
    """
    Blocks non-staff visitors when maintenance_mode is toggled on in SiteSetting.
    Staff and superusers can still view the site and access the dashboard.
    """

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        # Exclude dashboard, admin, auth, and static endpoints from maintenance lock
        path = request.path_info
        if (
            path.startswith('/admin/')
            or path.startswith('/dashboard/')
            or path.startswith('/accounts/login/')
            or path.startswith('/accounts/logout/')
            or path.startswith('/static/')
            or path.startswith('/media/')
        ):
            return self.get_response(request)

        try:
            settings_obj = getattr(request, '_site_settings_obj', None)
            if settings_obj is None:
                settings_obj = SiteSetting.get_solo()
                request._site_settings_obj = settings_obj
            if settings_obj.maintenance_mode:
                if not (request.user.is_authenticated and (request.user.is_staff or request.user.is_superuser)):
                    return render(request, 'maintenance.html', {
                        'site_settings': settings_obj,
                    }, status=503)
        except Exception:
            pass

        return self.get_response(request)


class ImpersonationMiddleware:
    """
    Allows superusers to seamlessly inspect the platform as another user.
    Maintains a pointer to the original superuser in request.impersonator
    so they can end impersonation at any point via the top floating banner.
    """

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        impersonator_id = request.session.get('impersonator_id')
        if impersonator_id and request.user.is_authenticated:
            try:
                real_admin = User.objects.get(pk=impersonator_id, is_superuser=True)
                request.impersonator = real_admin
            except User.DoesNotExist:
                request.session.pop('impersonator_id', None)
                request.impersonator = None
        else:
            request.impersonator = None

        return self.get_response(request)


class SessionInactivityMiddleware:
    """
    Logs out authenticated users after N minutes of inactivity (default 15 minutes).
    - Tracks `last_activity` epoch timestamp in `request.session`.
    - Passive background polling endpoints (allow-list or `X-Passive-Request: 1` header)
      never reset `last_activity`, so background timers do not keep an idle session alive.
    - Returns HTTP 401 JSON for expired AJAX/fetch calls and redirects browser requests
      to the login page with a clear inactivity message.
    - Excludes M-Pesa callbacks, webhooks, static/media, and anonymous visitors.
    """

    PASSIVE_URL_NAMES = frozenset({
        'donations:poll_status',
    })

    EXCLUDED_PATH_PREFIXES = (
        '/static/',
        '/media/',
        '/donations/mpesa/callback/',
        '/donations/webhooks/',
        '/accounts/login/',
        '/accounts/logout/',
    )

    def __init__(self, get_response):
        self.get_response = get_response

    def _is_excluded_path(self, path: str) -> bool:
        return any(path.startswith(prefix) for prefix in self.EXCLUDED_PATH_PREFIXES)

    def _is_passive_request(self, request) -> bool:
        if request.headers.get('X-Passive-Request') == '1' or request.GET.get('passive') == '1':
            return True
        path = request.path_info or ''
        if path.startswith('/donations/status/') and path.endswith('/poll/'):
            return True
        try:
            match = resolve(path)
            full_name = f'{match.namespace}:{match.url_name}' if match.namespace else match.url_name
            if full_name in self.PASSIVE_URL_NAMES or match.url_name in self.PASSIVE_URL_NAMES:
                return True
        except Exception:
            pass
        return False

    def _wants_json(self, request, is_passive: bool) -> bool:
        if is_passive:
            return True
        if request.headers.get('X-Requested-With') == 'XMLHttpRequest':
            return True
        accept = (request.headers.get('Accept') or '').lower()
        return 'application/json' in accept and 'text/html' not in accept

    def __call__(self, request):
        path = request.path_info or ''
        if self._is_excluded_path(path) or not getattr(request, 'user', None) or not request.user.is_authenticated:
            return self.get_response(request)

        now = time.time()
        timeout_minutes = get_effective_idle_timeout_minutes(request)
        timeout_seconds = timeout_minutes * 60
        is_passive = self._is_passive_request(request)
        last_activity = request.session.get('last_activity')
        elapsed = 0.0

        if last_activity is not None:
            try:
                elapsed = now - float(last_activity)
            except (TypeError, ValueError):
                elapsed = 0.0

            if elapsed > timeout_seconds:
                logout(request)
                request.session.flush()
                msg = f'You were signed out after {timeout_minutes} minutes of inactivity.'
                if self._wants_json(request, is_passive):
                    return JsonResponse(
                        {
                            'authenticated': False,
                            'expired': True,
                            'error': 'session_expired',
                            'message': msg,
                            'login_url': reverse('accounts:login'),
                        },
                        status=401,
                    )
                messages.warning(request, msg)
                return redirect('accounts:login')

        if last_activity is None or (not is_passive and elapsed >= 30.0):
            request.session['last_activity'] = now

        response = self.get_response(request)
        if getattr(request, 'user', None) and request.user.is_authenticated:
            response['Cache-Control'] = 'no-store, no-cache, must-revalidate, max-age=0'
            response['Pragma'] = 'no-cache'
            response['Expires'] = '0'
        return response
