from django.urls import path
from . import views

app_name = 'notifications'

urlpatterns = [
    path('', views.notification_list_view, name='list'),
    path('unread-count/', views.unread_count_ajax, name='unread_count_ajax'),
    path('latest/', views.latest_notifications_ajax, name='latest_ajax'),
    path('mark-read/<int:notif_id>/', views.mark_notification_read_ajax, name='mark_read_ajax'),
    path('mark-all-read/', views.mark_all_read_ajax, name='mark_all_read_ajax'),
]

