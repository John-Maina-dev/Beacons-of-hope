from django.urls import path
from . import views

app_name = 'donations'

urlpatterns = [
    path('donate/', views.DonateView.as_view(), name='donate'),
    path('paypal/orders/create/', views.PayPalCreateOrderView.as_view(), name='paypal_create_order'),
    path('paypal/orders/capture/', views.PayPalCaptureOrderView.as_view(), name='paypal_capture_order'),
    path('paypal/orders/cancel/', views.PayPalCancelOrderView.as_view(), name='paypal_cancel_order'),
    path('paypal/subscriptions/create/', views.PayPalCreateSubscriptionView.as_view(), name='paypal_create_subscription'),
    path('paypal/subscriptions/activate/', views.PayPalActivateSubscriptionView.as_view(), name='paypal_activate_subscription'),
    path('my/', views.my_donations_view, name='my_donations'),
    path('my/claim/', views.claim_my_donations_view, name='claim_my_donations'),
    path('my/<int:donation_id>/receipt/pdf/', views.my_donation_receipt_pdf_view, name='my_donation_receipt_pdf'),
    path('my/<int:donation_id>/resend-receipt/', views.my_donation_resend_receipt_view, name='my_donation_resend_receipt'),
    path('my/statement/pdf/', views.my_annual_statement_pdf_view, name='my_annual_statement_pdf'),
    path('my/statement/<int:year>/pdf/', views.my_annual_statement_pdf_view, name='my_annual_statement_year_pdf'),
    path('my/recurring/<int:plan_id>/action/', views.my_recurring_plan_action_view, name='my_recurring_plan_action'),
    path('pending/<str:reference>/', views.PendingStatusView.as_view(), name='pending_status'),
    path('status/<str:reference>/poll/', views.PollDonationStatusView.as_view(), name='poll_status'),
    path('retry/<str:reference>/', views.RetryMpesaStkView.as_view(), name='retry_mpesa'),
    path('receipt/<str:reference>/', views.DonationReceiptView.as_view(), name='receipt'),
    path('receipt/<str:reference>/pdf/', views.DonationReceiptPDFView.as_view(), name='receipt_pdf'),
    path('recurring/<str:token>/', views.RecurringManageView.as_view(), name='recurring_manage'),
    path('webhooks/daraja/<str:token>/', views.MpesaCallbackView.as_view(), name='mpesa_callback'),
    path('mpesa/callback/<str:token>/', views.MpesaCallbackView.as_view(), name='mpesa_callback_legacy'),
    path('webhooks/paypal/', views.PayPalWebhookView.as_view(), name='paypal_webhook'),
    path('transparency/', views.FinancialTransparencyView.as_view(), name='transparency'),
    path('transparency/download/<int:doc_id>/', views.TransparencyDownloadView.as_view(), name='transparency_download'),
]
