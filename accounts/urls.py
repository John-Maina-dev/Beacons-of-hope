from django.urls import path
from donations import views as donations_views
from . import views

app_name = 'accounts'

urlpatterns = [
    path('login/', views.LoginView.as_view(), name='login'),
    path('logout/', views.LogoutView.as_view(), name='logout'),
    path('keep-alive/', views.KeepAliveView.as_view(), name='keep_alive'),
    path('register/', views.RegisterView.as_view(), name='register'),
    path('invite/request-new/', views.RequestNewInviteLinkView.as_view(), name='request_new_invite'),
    path('invite/<str:token>/', views.VolunteerInviteSignupView.as_view(), name='volunteer_invite_signup'),
    path('awaiting-approval/', views.AwaitingApprovalView.as_view(), name='awaiting_approval'),
    path('portal/', views.UserPortalView.as_view(), name='portal'),
    path('portal/announcements/<int:ann_id>/read/', views.mark_announcement_read_view, name='mark_announcement_read'),
    path('portal/announcements/read-all/', views.mark_all_announcements_read_view, name='mark_all_announcements_read'),
    path('portal/events/<int:event_id>/rsvp/', views.member_event_rsvp_view, name='member_event_rsvp'),
    path('portal/resources/<int:resource_id>/download/', views.member_resource_download_view, name='member_resource_download'),
    path('portal/contact/', views.portal_contact_submit_view, name='portal_contact_submit'),
    path('portal/preferences/', views.portal_update_preferences_view, name='portal_update_preferences'),
    path('portal/change-password/', views.portal_change_password_view, name='portal_change_password'),
    path('portal/donations/', donations_views.my_donations_view, name='my_donations'),
    path('portal/donations/claim/', donations_views.claim_my_donations_view, name='claim_my_donations'),
    path('portal/donations/<int:donation_id>/receipt/pdf/', donations_views.my_donation_receipt_pdf_view, name='my_donation_receipt_pdf'),
    path('portal/donations/<int:donation_id>/resend-receipt/', donations_views.my_donation_resend_receipt_view, name='my_donation_resend_receipt'),
    path('portal/donations/statement/pdf/', donations_views.my_annual_statement_pdf_view, name='my_annual_statement_pdf'),
    path('portal/donations/statement/<int:year>/pdf/', donations_views.my_annual_statement_pdf_view, name='my_annual_statement_year_pdf'),
    path('portal/donations/recurring/<int:plan_id>/action/', donations_views.my_recurring_plan_action_view, name='my_recurring_plan_action'),
    path('export-data/', views.DataExportView.as_view(), name='export_data'),
    path('delete-account/', views.AccountDeleteView.as_view(), name='delete_account'),
    path('password-reset/', views.PasswordResetView.as_view(), name='password_reset'),
    path('password-reset/done/', views.PasswordResetDoneView.as_view(), name='password_reset_done'),
    path('reset/<uidb64>/<token>/', views.PasswordResetConfirmView.as_view(), name='password_reset_confirm'),
    path('reset/done/', views.PasswordResetCompleteView.as_view(), name='password_reset_complete'),
]
