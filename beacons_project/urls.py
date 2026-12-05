"""
URL configuration for beacons_project project.
"""
from django.conf import settings
from django.conf.urls.static import static
from django.contrib import admin
from django.http import HttpResponse
from django.shortcuts import render
from django.urls import include, path, re_path
from django.views.static import serve


def custom_400(request, exception=None):
    return HttpResponse(
        '<!doctype html><html><head><title>Bad Request (400)</title></head>'
        '<body style="font-family:sans-serif;text-align:center;padding:3rem;">'
        '<h1>400 Bad Request</h1><p>The request could not be processed.</p></body></html>',
        status=400,
    )


def custom_403(request, exception=None):
    return HttpResponse(
        '<!doctype html><html><head><title>Access Denied (403)</title></head>'
        '<body style="font-family:sans-serif;text-align:center;padding:3rem;">'
        '<h1>403 Forbidden</h1><p>You do not have permission to access this resource.</p></body></html>',
        status=403,
    )


def custom_404(request, exception=None):
    try:
        return render(request, '404.html', status=404)
    except Exception:
        return HttpResponse(
            '<!doctype html><html><head><title>Page Not Found (404)</title></head>'
            '<body style="font-family:sans-serif;text-align:center;padding:3rem;">'
            '<h1>404 Page Not Found</h1><p>The requested page could not be found.</p></body></html>',
            status=404,
        )


def custom_500(request):
    try:
        return render(request, '500.html', status=500)
    except Exception:
        return HttpResponse(
            '<!doctype html><html><head><title>Server Error (500)</title></head>'
            '<body style="font-family:sans-serif;text-align:center;padding:3rem;">'
            '<h1>500 Server Error</h1><p>An unexpected error occurred. Please try again later.</p></body></html>',
            status=500,
        )


handler400 = custom_400
handler403 = custom_403
handler404 = custom_404
handler500 = custom_500

urlpatterns = [
    path('admin/', admin.site.urls),
    path('accounts/', include('accounts.urls', namespace='accounts')),
    path('dashboard/', include('dashboard.urls', namespace='dashboard')),
    path('gallery/', include('gallery.urls', namespace='gallery')),
    path('programs/', include('programs.urls', namespace='programs')),
    path('admissions/', include('admissions.urls', namespace='admissions')),
    path('volunteers/', include('volunteers.urls', namespace='volunteers')),
    path('donations/', include('donations.urls', namespace='donations')),
    path('partnerships/', include('partnerships.urls', namespace='partnerships')),
    path('notifications/', include('notifications.urls', namespace='notifications')),
    path('', include('core.urls')),
]

def cached_media_serve(request, path, document_root=None, show_indexes=False):
    """Serve local media with browser caching headers so images aren't re-fetched on every navigation."""
    response = serve(request, path, document_root=document_root, show_indexes=show_indexes)
    if response.status_code in (200, 304) and 'Cache-Control' not in response:
        response['Cache-Control'] = 'public, max-age=86400'
    return response


# Serve user-uploaded media files with local cache headers
if settings.DEBUG:
    urlpatterns += [
        re_path(r'^media/(?P<path>.*)$', cached_media_serve, {'document_root': settings.MEDIA_ROOT}),
    ]
else:
    urlpatterns += [
        re_path(r'^media/(?P<path>.*)$', cached_media_serve, {'document_root': settings.MEDIA_ROOT}),
    ]
    urlpatterns += static(settings.STATIC_URL, document_root=settings.STATICFILES_DIRS[0])
