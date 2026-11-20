"""
URL configuration for bohn_project.

See https://docs.djangoproject.com/en/6.1/topics/http/urls/
"""
from django.conf import settings
from django.conf.urls.static import static
from django.contrib import admin
from django.urls import include, path

admin.site.site_header = 'Beacons of Hope Network Administration'
admin.site.site_title = 'BoHN Admin'
admin.site.index_title = 'Programmes, supporters and applications'

urlpatterns = [
    path('admin/', admin.site.urls),
    path('', include('network.urls')),
]

# Serve uploaded media during local development.
urlpatterns += static(settings.MEDIA_URL, document_root=settings.MEDIA_ROOT)
