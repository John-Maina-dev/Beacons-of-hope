"""
URL configuration for beacons_project project.
"""
from django.conf import settings
from django.conf.urls.static import static
from django.contrib import admin
from django.shortcuts import render
from django.urls import include, path, re_path
from django.views.static import serve


def custom_404(request, exception=None):
    return render(request, '404.html', status=404)


def custom_500(request):
    return render(request, '500.html', status=500)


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
