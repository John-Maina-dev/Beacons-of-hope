from django.urls import path

from . import views

urlpatterns = [
    # Public Pages
    path('', views.HomeView.as_view(), name='home'),
    path('who-we-are/', views.AboutView.as_view(), name='about'),
    path('programs/', views.ProgramListView.as_view(), name='program_list'),
    path('programs/<slug:slug>/', views.ProgramDetailView.as_view(), name='program_detail'),
    path('sessions/', views.SessionMediaListView.as_view(), name='session_media'),
    path('enrol/', views.EnrolCreateView.as_view(), name='enrol'),
    path('get-involved/', views.GetInvolvedView.as_view(), name='get_involved'),
    path('donate/', views.DonationPortalView.as_view(), name='donate'),
    path('donate/receipt/<str:ref>/', views.DonationReceiptView.as_view(), name='donation_receipt'),
    path('impact/', views.ImpactAndStoriesView.as_view(), name='impact'),
    path('transparency/', views.TransparencyHubView.as_view(), name='transparency'),
    path('contact/', views.ContactView.as_view(), name='contact'),
    path('subscribe/', views.newsletter_subscribe, name='subscribe'),

    # User Authentication & Approval Flow
    path('accounts/register/', views.user_register, name='register'),
    path('accounts/login/', views.user_login, name='login'),
    path('accounts/logout/', views.user_logout, name='logout'),
    path('accounts/pending/', views.pending_approval_view, name='pending_approval'),

    # User Portal
    path('portal/', views.portal_dashboard, name='portal'),
    path('portal/notifications/<int:pk>/read/', views.mark_notification_read, name='mark_notification_read'),
    path('portal/notifications/mark-all-read/', views.mark_all_notifications_read, name='mark_all_notifications_read'),

    # Custom Frontend Admin Command Center
    path('dashboard/admin/', views.admin_dashboard_overview, name='admin_dashboard'),
    path('dashboard/admin/users/', views.admin_users_list, name='admin_users_list'),
    path('dashboard/admin/users/<int:user_id>/approve/', views.admin_user_approve, name='admin_user_approve'),
    path('dashboard/admin/users/<int:user_id>/reset-link/', views.admin_user_reset_password, name='admin_user_reset_password'),
    path('dashboard/admin/users/<int:user_id>/update-status/', views.admin_user_update_status, name='admin_user_update_status'),
    path('dashboard/admin/homepage/', views.admin_homepage_manager, name='admin_homepage_manager'),
    path('dashboard/admin/homepage/slide/<int:pk>/delete/', views.admin_hero_slide_delete, name='admin_hero_slide_delete'),
    path('dashboard/admin/homepage/slide/<int:pk>/toggle/', views.admin_hero_slide_toggle, name='admin_hero_slide_toggle'),
    path('dashboard/admin/media/', views.admin_media_manager, name='admin_media_manager'),
    path('dashboard/admin/media/<int:pk>/delete/', views.admin_media_delete, name='admin_media_delete'),
    path('dashboard/admin/communications/', views.admin_communications_manager, name='admin_communications_manager'),
    path('dashboard/admin/communications/resend/<int:log_id>/', views.admin_resend_email, name='admin_resend_email'),
    path('dashboard/admin/communications/test-smtp/', views.admin_test_smtp, name='admin_test_smtp'),
    path('dashboard/admin/content/', views.admin_content_manager, name='admin_content_manager'),
    path('dashboard/admin/content/trainee/<int:pk>/status/', views.admin_update_application_status, name='admin_update_application_status'),
]
