from django.urls import path
from . import views

app_name = 'gallery'

urlpatterns = [
    path('', views.GalleryListView.as_view(), name='index'),
    path('album/<slug:slug>/', views.AlbumDetailView.as_view(), name='album_detail'),
    path('media/<int:pk>/download/', views.download_media, name='download'),
]

