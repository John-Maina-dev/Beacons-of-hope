import json
import re
from datetime import date, timedelta
from decimal import Decimal
from io import BytesIO
from unittest.mock import MagicMock, patch

import openpyxl
from django.contrib.auth.models import User
from django.core import mail
from django.core.cache import cache
from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import Client, TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from accounts.models import Profile
from core.models import AuditLog
from mailer.models import EmailConfiguration, EmailTemplate
from notifications.models import Notification
from programs.models import Program
from .models import (
    Donation,
    MpesaConfiguration,
    MpesaTransaction,
    PaymentIntegrationConfig,
    PaymentWebhookLog,
    RecurringDonationPlan,
    TransparencyDocument,
)
from .mpesa import (
    DarajaConfigurationError,
    FRIENDLY_DONOR_PAYMENT_ERROR,
    MpesaAuthError,
    get_token,
    initiate_stk_push,
    normalize_kenyan_phone,
    query_stk_status,
    validate_callback_url,
    validate_mpesa_kes_amount,
)
from .tasks import poll_pending_mpesa_transactions, send_monthly_recurring_reminders


def _mock_daraja_responses(post_json, get_json=None, post_status=200):
    oauth_resp = MagicMock()
    oauth_resp.status_code = 200
    oauth_resp.json.return_value = get_json or {'access_token': 'oauth_token_live_test', 'expires_in': '3599'}

    stk_resp = MagicMock()
    stk_resp.status_code = post_status
    stk_resp.json.return_value = post_json
    stk_resp.content = json.dumps(post_json).encode('utf-8')
    return oauth_resp, stk_resp


class PhoneAndAmountValidationTest(TestCase):
    def test_kenyan_phone_normalization(self):
        self.assertEqual(normalize_kenyan_phone('0712345678'), '254712345678')
        self.assertEqual(normalize_kenyan_phone('+254712345678'), '254712345678')
        self.assertEqual(normalize_kenyan_phone('0112 345 678'), '254112345678')
        self.assertEqual(normalize_kenyan_phone('254798765432'), '254798765432')

        for bad in ['', '12345', '+14155550100', '254812345678', '07123456']:
            with self.assertRaises(ValueError):
                normalize_kenyan_phone(bad)

    def test_whole_shilling_kes_validation(self):
        self.assertEqual(validate_mpesa_kes_amount('10', min_kes=10), 10)
        self.assertEqual(validate_mpesa_kes_amount('2500.00', min_kes=10), 2500)
        with self.assertRaises(ValueError):
            validate_mpesa_kes_amount('9', min_kes=10)
        with self.assertRaises(ValueError):
            validate_mpesa_kes_amount('150.50', min_kes=10)


@override_settings(EMAIL_BACKEND='django.core.mail.backends.locmem.EmailBackend')
class MpesaStkPushAndCallbackFlowTest(TestCase):
    def setUp(self):
        cache.clear()
        self.client = Client()
        EmailTemplate.seed_default_templates()
        email_cfg = EmailConfiguration.get_solo()
        email_cfg.is_active = False
        email_cfg.save()

        self.program = Program.objects.create(title='Youth Digital Skills', summary='Coding')
        self.cfg = PaymentIntegrationConfig.get_solo()
        self.cfg.mpesa_enabled = True
        self.cfg.mpesa_environment = PaymentIntegrationConfig.ENV_SANDBOX
        self.cfg.mpesa_shortcode = '174379'
        self.cfg.mpesa_callback_base_url = 'https://beaconsofhope.org'
        self.cfg.set_mpesa_consumer_key('test_ckey_secret_value')
        self.cfg.set_mpesa_consumer_secret('test_csecret_value')
        self.cfg.set_mpesa_passkey('test_passkey_value')
        self.cfg.set_mpesa_callback_token('cb_secret_token_999')
        self.cfg.save()

    def test_donate_and_transparency_pages_render(self):
        resp = self.client.get(reverse('donations:donate'))
        self.assertEqual(resp.status_code, 200)
        self.assertNotContains(resp, '400200')
        self.assertNotContains(resp, '0180293847291')

        resp_root = self.client.get(reverse('donate'))
        self.assertEqual(resp_root.status_code, 200)

        t_resp = self.client.get(reverse('donations:transparency'))
        self.assertEqual(t_resp.status_code, 200)

    def test_browser_post_never_auto_completes_and_settles_only_on_verified_callback(self):
        oauth_resp, stk_resp = _mock_daraja_responses({
            'MerchantRequestID': 'MRQ-1001',
            'CheckoutRequestID': 'ws_CO_1001_TEST',
            'ResponseCode': '0',
            'ResponseDescription': 'Success. Request accepted for processing',
            'CustomerMessage': 'Success. Request accepted for processing',
        })

        with patch('donations.mpesa.requests.get', return_value=oauth_resp), \
             patch('donations.mpesa.requests.post', return_value=stk_resp):
            resp = self.client.post(reverse('donations:donate'), {
                'donor_name': 'Mary Atieno',
                'donor_email': 'mary.atieno@test.org',
                'donor_country': 'Kenya',
                'amount': '3000',
                'currency': Donation.KES,
                'frequency': Donation.ONE_TIME,
                'payment_method': Donation.MPESA,
                'mpesa_phone': '0712345678',
                'dedicated_program': self.program.id,
                'donor_message': 'Supporting Kisii youth!',
                'idempotency_key': 'idem-key-1234',
            })

        self.assertEqual(resp.status_code, 302)
        donation = Donation.objects.get(donor_email='mary.atieno@test.org')
        self.assertEqual(donation.status, Donation.STATUS_PENDING)
        self.assertIsNone(donation.receipt_number)
        self.assertEqual(donation.mpesa_phone, '254712345678')
        self.assertEqual(resp.url, reverse('donations:pending_status', kwargs={'reference': donation.transaction_reference}))

        tx = donation.mpesa_transactions.first()
        self.assertIsNotNone(tx)
        self.assertEqual(tx.status, MpesaTransaction.STATUS_PENDING)
        self.assertEqual(tx.checkout_request_id, 'ws_CO_1001_TEST')

        # Duplicate idempotency key does NOT create duplicate donation
        dup_resp = self.client.post(reverse('donations:donate'), {
            'donor_name': 'Mary Atieno',
            'donor_email': 'mary.atieno@test.org',
            'donor_country': 'Kenya',
            'amount': '3000',
            'currency': Donation.KES,
            'frequency': Donation.ONE_TIME,
            'payment_method': Donation.MPESA,
            'mpesa_phone': '0712345678',
            'idempotency_key': 'idem-key-1234',
        })
        self.assertEqual(dup_resp.status_code, 302)
        self.assertEqual(Donation.objects.filter(donor_email='mary.atieno@test.org').count(), 1)

        # Forged callback token must be rejected 403 and keep Donation Pending
        bad_cb = self.client.post(
            reverse('donations:mpesa_callback', kwargs={'token': 'forged_token'}),
            data=json.dumps({'Body': {'stkCallback': {'CheckoutRequestID': 'ws_CO_1001_TEST', 'ResultCode': 0}}}),
            content_type='application/json',
        )
        self.assertEqual(bad_cb.status_code, 403)
        donation.refresh_from_db()
        self.assertEqual(donation.status, Donation.STATUS_PENDING)

        # Valid Safaricom callback ResultCode == 0 completes payment, assigns receipt, emails PDF
        cb_payload = {
            'Body': {
                'stkCallback': {
                    'MerchantRequestID': 'MRQ-1001',
                    'CheckoutRequestID': 'ws_CO_1001_TEST',
                    'ResultCode': 0,
                    'ResultDesc': 'The service request is processed successfully.',
                    'CallbackMetadata': {
                        'Item': [
                            {'Name': 'Amount', 'Value': 3000},
                            {'Name': 'MpesaReceiptNumber', 'Value': 'UAK89XYZ12'},
                            {'Name': 'TransactionDate', 'Value': 20261114193000},
                            {'Name': 'PhoneNumber', 'Value': 254712345678},
                        ]
                    },
                }
            }
        }
        good_cb = self.client.post(
            reverse('donations:mpesa_callback', kwargs={'token': 'cb_secret_token_999'}),
            data=json.dumps(cb_payload),
            content_type='application/json',
        )
        self.assertEqual(good_cb.status_code, 200)
        self.assertEqual(good_cb.json()['ResultCode'], 0)

        donation.refresh_from_db()
        tx.refresh_from_db()
        self.assertEqual(donation.status, Donation.STATUS_COMPLETED)
        self.assertEqual(donation.mpesa_receipt_number, 'UAK89XYZ12')
        self.assertIsNotNone(donation.receipt_number)
        self.assertEqual(tx.status, MpesaTransaction.STATUS_PAID)
        self.assertEqual(len(mail.outbox), 1)
        self.assertTrue(any(att[0].endswith('.pdf') for att in mail.outbox[0].attachments))

        # Replaying same callback is idempotent (no second email or receipt)
        replay_cb = self.client.post(
            reverse('donations:mpesa_callback', kwargs={'token': 'cb_secret_token_999'}),
            data=json.dumps(cb_payload),
            content_type='application/json',
        )
        self.assertEqual(replay_cb.status_code, 200)
        self.assertEqual(len(mail.outbox), 1)

        # Official PDF download works cleanly
        pdf_resp = self.client.get(reverse('donations:receipt_pdf', kwargs={'reference': donation.transaction_reference}))
        self.assertEqual(pdf_resp.status_code, 200)
        self.assertEqual(pdf_resp['Content-Type'], 'application/pdf')
        self.assertTrue(pdf_resp.content.startswith(b'%PDF-'))

    def test_callback_amount_mismatch_rejected_and_alerts_admins(self):
        donation = Donation.objects.create(
            donor_name='John Doe',
            donor_email='john@test.org',
            amount=Decimal('2500.00'),
            currency=Donation.KES,
            payment_method=Donation.MPESA,
            mpesa_phone='254712345678',
            status=Donation.STATUS_PENDING,
        )
        tx = MpesaTransaction.objects.create(
            donation=donation,
            checkout_request_id='ws_CO_MISMATCH',
            phone_number='254712345678',
            amount_kes=2500,
            account_reference='BOHN-1',
            status=MpesaTransaction.STATUS_PENDING,
        )
        payload = {
            'Body': {
                'stkCallback': {
                    'CheckoutRequestID': 'ws_CO_MISMATCH',
                    'ResultCode': 0,
                    'ResultDesc': 'Success',
                    'CallbackMetadata': {
                        'Item': [
                            {'Name': 'Amount', 'Value': 10},
                            {'Name': 'MpesaReceiptNumber', 'Value': 'TAMPER01'},
                        ]
                    },
                }
            }
        }
        self.client.post(
            reverse('donations:mpesa_callback', kwargs={'token': 'cb_secret_token_999'}),
            data=json.dumps(payload),
            content_type='application/json',
        )
        donation.refresh_from_db()
        tx.refresh_from_db()
        self.assertEqual(donation.status, Donation.STATUS_FAILED)
        self.assertIn('mismatch', donation.failure_reason.lower())
        self.assertEqual(tx.status, MpesaTransaction.STATUS_FAILED)
        self.assertTrue(Notification.objects.filter(title__icontains='Amount Mismatch').exists())

    def test_failed_callback_codes_and_retry_flow(self):
        donation = Donation.objects.create(
            donor_name='Jane Wanjiku',
            donor_email='jane@test.org',
            amount=Decimal('500.00'),
            currency=Donation.KES,
            payment_method=Donation.MPESA,
            mpesa_phone='254722000111',
            status=Donation.STATUS_PENDING,
        )
        tx = MpesaTransaction.objects.create(
            donation=donation,
            checkout_request_id='ws_CO_CANCEL_1032',
            phone_number='254722000111',
            amount_kes=500,
            account_reference='BOHN-2',
            status=MpesaTransaction.STATUS_PENDING,
        )
        self.client.post(
            reverse('donations:mpesa_callback', kwargs={'token': 'cb_secret_token_999'}),
            data=json.dumps({'Body': {'stkCallback': {'CheckoutRequestID': 'ws_CO_CANCEL_1032', 'ResultCode': 1032, 'ResultDesc': 'Request cancelled by user'}}}),
            content_type='application/json',
        )
        donation.refresh_from_db()
        tx.refresh_from_db()
        self.assertEqual(tx.status, MpesaTransaction.STATUS_CANCELLED)
        self.assertEqual(donation.status, Donation.STATUS_FAILED)

        # Retry STK Push issues new pending MpesaTransaction
        oauth_resp, stk_resp = _mock_daraja_responses({
            'MerchantRequestID': 'MRQ-RETRY',
            'CheckoutRequestID': 'ws_CO_RETRY_02',
            'ResponseCode': '0',
            'ResponseDescription': 'Accepted',
        })
        with patch('donations.mpesa.requests.get', return_value=oauth_resp), \
             patch('donations.mpesa.requests.post', return_value=stk_resp):
            retry_resp = self.client.post(
                reverse('donations:retry_mpesa', kwargs={'reference': donation.transaction_reference}),
                {'mpesa_phone': '0722000111'},
            )
        self.assertEqual(retry_resp.status_code, 302)
        donation.refresh_from_db()
        self.assertEqual(donation.status, Donation.STATUS_PENDING)
        self.assertEqual(donation.mpesa_transactions.count(), 2)

    def test_celery_poll_and_expiry_fallback_task(self):
        # 1. Active transaction stuck pending > 60s -> queried and settled Paid
        d_old = Donation.objects.create(
            donor_name='Peter Omolo',
            donor_email='peter@test.org',
            amount=Decimal('1000.00'),
            currency=Donation.KES,
            payment_method=Donation.MPESA,
            mpesa_phone='254711223344',
            status=Donation.STATUS_PENDING,
        )
        tx_old = MpesaTransaction.objects.create(
            donation=d_old,
            checkout_request_id='ws_CO_POLL_QUERY',
            phone_number='254711223344',
            amount_kes=1000,
            account_reference='BOHN-3',
            status=MpesaTransaction.STATUS_PENDING,
        )
        MpesaTransaction.objects.filter(pk=tx_old.pk).update(created_at=timezone.now() - timedelta(minutes=3))

        # 2. Stale transaction past 15m timeout -> expired automatically
        d_stale = Donation.objects.create(
            donor_name='Grace Moraa',
            donor_email='grace@test.org',
            amount=Decimal('200.00'),
            currency=Donation.KES,
            payment_method=Donation.MPESA,
            mpesa_phone='254799887766',
            status=Donation.STATUS_PENDING,
        )
        tx_stale = MpesaTransaction.objects.create(
            donation=d_stale,
            checkout_request_id='ws_CO_EXPIRED',
            phone_number='254799887766',
            amount_kes=200,
            account_reference='BOHN-4',
            status=MpesaTransaction.STATUS_PENDING,
        )
        MpesaTransaction.objects.filter(pk=tx_stale.pk).update(created_at=timezone.now() - timedelta(minutes=30))

        oauth_resp, query_resp = _mock_daraja_responses({
            'ResultCode': '0',
            'ResultDesc': 'The service request is processed successfully.',
        })
        with patch('donations.mpesa.requests.get', return_value=oauth_resp), \
             patch('donations.mpesa.requests.post', return_value=query_resp):
            summary = poll_pending_mpesa_transactions()

        self.assertEqual(summary['queried'], 1)
        self.assertEqual(summary['expired'], 1)
        d_old.refresh_from_db()
        d_stale.refresh_from_db()
        self.assertEqual(d_old.status, Donation.STATUS_COMPLETED)
        self.assertEqual(d_stale.status, Donation.STATUS_FAILED)

    def test_callback_ip_allowlist_enforced(self):
        self.cfg.mpesa_callback_allowed_ips = '196.201.214.200'
        self.cfg.save()
        resp = self.client.post(
            reverse('donations:mpesa_callback', kwargs={'token': 'cb_secret_token_999'}),
            data=json.dumps({'Body': {'stkCallback': {'CheckoutRequestID': 'ANY', 'ResultCode': 0}}}),
            content_type='application/json',
            REMOTE_ADDR='198.51.100.55',
        )
        self.assertEqual(resp.status_code, 403)
        self.assertFalse(PaymentWebhookLog.objects.first().verified)

    def test_mpesa_auth_error_token_refresh_whitespace_and_env_mismatch(self):
        import requests as req_lib

        cache.clear()
        # 1. Whitespace and surrounding quotes stripped from keys & successful token fetch
        self.cfg.set_mpesa_consumer_key('  "quoted_ck_value_123" \n')
        self.cfg.set_mpesa_consumer_secret(" 'quoted_cs_value_456'\t ")
        self.cfg.mpesa_shortcode = ' "174379" '
        self.cfg.save()
        self.assertEqual(self.cfg.get_mpesa_consumer_key(), 'quoted_ck_value_123')
        self.assertEqual(self.cfg.get_mpesa_consumer_secret(), 'quoted_cs_value_456')
        self.assertEqual(self.cfg.get_mpesa_shortcode(), '174379')

        good_oauth = MagicMock()
        good_oauth.status_code = 200
        good_oauth.json.return_value = {'access_token': 'fresh_token_abc123', 'expires_in': '3599'}
        with patch('donations.mpesa.requests.get', return_value=good_oauth) as mock_get:
            tok = get_token(self.cfg, force_refresh=True)
            self.assertEqual(tok, 'fresh_token_abc123')
            mock_get.assert_called_once()
            _, kwargs = mock_get.call_args
            self.assertEqual(kwargs['auth'], ('quoted_ck_value_123', 'quoted_cs_value_456'))

        # 2. Failed token raises MpesaAuthError with human message
        bad_oauth = MagicMock()
        bad_oauth.status_code = 401
        bad_oauth.text = '{"errorCode":"400.008.01","errorMessage":"Invalid Access-Token"}'
        bad_oauth.raise_for_status.side_effect = req_lib.HTTPError('401 Client Error')
        with patch('donations.mpesa.requests.get', return_value=bad_oauth):
            with self.assertRaises(MpesaAuthError) as ctx:
                get_token(self.cfg, force_refresh=True)
            self.assertIn('M-Pesa keys rejected: check Consumer Key/Secret and that MPESA_ENV', str(ctx.exception))

        # 3. Environment mismatch / invalid MPESA_ENV raises clear MpesaAuthError
        self.cfg.mpesa_environment = 'staging_invalid'
        with self.assertRaises(MpesaAuthError) as env_ctx:
            get_token(self.cfg, force_refresh=True)
        self.assertIn('MPESA_ENV', str(env_ctx.exception))
        self.cfg.mpesa_environment = PaymentIntegrationConfig.ENV_SANDBOX
        self.cfg.save()

        # 4. Expired/invalid token (404.001.03 Invalid Access Token) on first STK push -> auto-refresh & retry succeeds
        donation = Donation.objects.create(
            donor_name='Auto Retry Donor',
            donor_email='retry@test.org',
            amount=Decimal('500.00'),
            currency=Donation.KES,
            payment_method=Donation.MPESA,
            mpesa_phone='254712345678',
            status=Donation.STATUS_PENDING,
        )
        first_stk = MagicMock()
        first_stk.status_code = 404
        first_stk.json.return_value = {'errorCode': '404.001.03', 'errorMessage': 'Invalid Access Token'}
        first_stk.text = '{"errorCode":"404.001.03","errorMessage":"Invalid Access Token"}'

        second_stk = MagicMock()
        second_stk.status_code = 200
        second_stk.json.return_value = {
            'MerchantRequestID': 'MRQ-REFRESHED-1',
            'CheckoutRequestID': 'ws_CO_REFRESHED_1',
            'ResponseCode': '0',
            'CustomerMessage': 'Success. Request accepted for processing',
        }

        refreshed_oauth = MagicMock()
        refreshed_oauth.status_code = 200
        refreshed_oauth.json.return_value = {'access_token': 'refreshed_token_xyz987', 'expires_in': '3599'}

        with patch('donations.mpesa.requests.get', return_value=refreshed_oauth) as mock_get_refresh, \
             patch('donations.mpesa.requests.post', side_effect=[first_stk, second_stk]) as mock_post_retry:
            tx, ok, msg = initiate_stk_push(donation)
            self.assertTrue(ok)
            self.assertEqual(tx.status, MpesaTransaction.STATUS_PENDING)
            self.assertEqual(tx.checkout_request_id, 'ws_CO_REFRESHED_1')
            self.assertEqual(mock_post_retry.call_count, 2)
            # Second STK call must use the newly refreshed Bearer token
            second_headers = mock_post_retry.call_args_list[1][1]['headers']
            self.assertEqual(second_headers['Authorization'], 'Bearer refreshed_token_xyz987')
            self.assertGreaterEqual(mock_get_refresh.call_count, 1)

        # 5. If STK push still fails after retry, donor sees friendly message (never raw Safaricom error)
        donation2 = Donation.objects.create(
            donor_name='Friendly Error Donor',
            donor_email='friendly@test.org',
            amount=Decimal('300.00'),
            currency=Donation.KES,
            payment_method=Donation.MPESA,
            mpesa_phone='254799112233',
            status=Donation.STATUS_PENDING,
        )
        with patch('donations.mpesa.requests.get', return_value=refreshed_oauth), \
             patch('donations.mpesa.requests.post', side_effect=[first_stk, first_stk]):
            tx2, ok2, donor_msg = initiate_stk_push(donation2)
            self.assertFalse(ok2)
            self.assertEqual(donor_msg, 'We could not start the payment, please try again.')
            self.assertNotIn('404.001.03', donor_msg)
            self.assertIn('404.001.03', tx2.result_desc)


@override_settings(EMAIL_BACKEND='django.core.mail.backends.locmem.EmailBackend')
class PayPalWebhookAndLegacyCardSafetyTest(TestCase):
    def setUp(self):
        self.client = Client()
        EmailTemplate.seed_default_templates()
        self.cfg = PaymentIntegrationConfig.get_solo()
        self.cfg.paypal_enabled = True
        self.cfg.paypal_client_id = 'pp_client_123'
        self.cfg.set_paypal_client_secret('pp_secret_123')
        self.cfg.paypal_webhook_id = 'WH-123'
        self.cfg.save()

    def test_legacy_card_donation_remains_readable_with_neutral_label_and_working_receipts(self):
        donor = User.objects.create_user(
            username='legacy_card_donor',
            email='legacycard@test.org',
            password='Password123!',
            first_name='Legacy',
            last_name='Donor',
        )
        prof, _ = Profile.objects.get_or_create(user=donor)
        prof.status = Profile.STATUS_APPROVED
        prof.save()

        admin = User.objects.create_superuser(
            username='legacy_card_admin',
            email='lcadmin@test.org',
            password='Password123!',
        )
        aprof, _ = Profile.objects.get_or_create(user=admin)
        aprof.role = Profile.ROLE_SUPER_ADMIN
        aprof.status = Profile.STATUS_APPROVED
        aprof.save()

        d = Donation.objects.create(
            user=donor,
            donor_name='Legacy Card Supporter',
            donor_email='legacycard@test.org',
            amount=Decimal('50.00'),
            currency=Donation.USD,
            payment_method=Donation.CARD,
            status=Donation.STATUS_COMPLETED,
        )
        d.assign_receipt_number(save=True)
        self.assertEqual(d.get_payment_method_display(), 'Card (legacy)')

        # Removed Stripe webhook endpoint returns 404
        self.assertEqual(self.client.post('/donations/webhooks/stripe/', data=b'{}', content_type='application/json').status_code, 404)

        # Readable in My Donations + web receipt + PDF receipt
        self.client.force_login(donor)
        my_resp = self.client.get(reverse('accounts:my_donations'))
        self.assertEqual(my_resp.status_code, 200)
        self.assertContains(my_resp, 'Card (legacy)')
        self.assertContains(my_resp, d.receipt_number)

        web_rcpt = self.client.get(reverse('donations:receipt', kwargs={'reference': d.transaction_reference}))
        self.assertEqual(web_rcpt.status_code, 200)
        self.assertContains(web_rcpt, 'Card (legacy)')

        pdf_rcpt = self.client.get(reverse('donations:receipt_pdf', kwargs={'reference': d.transaction_reference}))
        self.assertEqual(pdf_rcpt.status_code, 200)
        self.assertEqual(pdf_rcpt['Content-Type'], 'application/pdf')
        self.assertTrue(pdf_rcpt.content.startswith(b'%PDF'))

        # Readable and filterable in admin dashboard ledger
        self.client.force_login(admin)
        ledger = self.client.get(reverse('dashboard:donations') + '?method=card')
        self.assertEqual(ledger.status_code, 200)
        self.assertContains(ledger, 'Card (legacy)')
        self.assertContains(ledger, d.transaction_reference)

    def test_donate_page_shows_only_configured_providers_and_card_coming_soon_toggle(self):
        cfg = PaymentIntegrationConfig.get_solo()
        cfg.mpesa_enabled = True
        cfg.bank_enabled = True
        cfg.paypal_enabled = False
        cfg.show_card_coming_soon = False
        cfg.save()

        r_off = self.client.get(reverse('donations:donate'))
        self.assertEqual(r_off.status_code, 200)
        self.assertNotContains(r_off, 'Stripe')
        self.assertNotContains(r_off, 'value="card"')
        self.assertNotContains(r_off, 'Card payments coming soon')
        self.assertContains(r_off, 'value="mpesa"')
        self.assertContains(r_off, 'value="bank"')
        self.assertNotContains(r_off, 'value="paypal"')

        cfg.show_card_coming_soon = True
        cfg.save(update_fields=['show_card_coming_soon'])
        r_on = self.client.get(reverse('donations:donate'))
        self.assertEqual(r_on.status_code, 200)
        self.assertContains(r_on, 'Card payments coming soon')

    def test_paypal_webhook_verification_and_settlement(self):
        d = Donation.objects.create(
            donor_name='PayPal Supporter',
            donor_email='pp@test.org',
            amount=Decimal('75.00'),
            currency=Donation.EUR,
            payment_method=Donation.PAYPAL,
            status=Donation.STATUS_PENDING,
        )
        payload = {
            'event_type': 'PAYMENT.CAPTURE.COMPLETED',
            'resource': {
                'id': 'CAP-100',
                'custom_id': d.transaction_reference,
                'amount': {'currency_code': 'EUR', 'value': '75.00'},
            },
        }
        with patch('donations.gateways.verify_paypal_webhook_signature', return_value=True):
            resp = self.client.post(
                reverse('donations:paypal_webhook'),
                data=json.dumps(payload),
                content_type='application/json',
            )
        self.assertEqual(resp.status_code, 200)
        d.refresh_from_db()
        self.assertEqual(d.status, Donation.STATUS_COMPLETED)


@override_settings(EMAIL_BACKEND='django.core.mail.backends.locmem.EmailBackend')
class RecurringPlanTest(TestCase):
    def setUp(self):
        self.client = Client()
        EmailTemplate.seed_default_templates()

    def test_monthly_reminder_and_self_service_pause_cancel(self):
        plan = RecurringDonationPlan.objects.create(
            donor_name='Monthly Ally',
            donor_email='monthly@test.org',
            mpesa_phone='254712345678',
            payment_method=Donation.MPESA,
            amount=Decimal('1000.00'),
            currency=Donation.KES,
            next_due_date=timezone.localdate(),
            status=RecurringDonationPlan.STATUS_ACTIVE,
        )
        res = send_monthly_recurring_reminders()
        self.assertEqual(res['reminders_sent'], 1)
        self.assertEqual(len(mail.outbox), 1)
        self.assertIn(plan.management_token, mail.outbox[0].body)

        # Pause
        self.client.post(plan.get_manage_url(), {'action': 'pause'})
        plan.refresh_from_db()
        self.assertEqual(plan.status, RecurringDonationPlan.STATUS_PAUSED)

        # Resume & Cancel
        self.client.post(plan.get_manage_url(), {'action': 'resume'})
        plan.refresh_from_db()
        self.assertEqual(plan.status, RecurringDonationPlan.STATUS_ACTIVE)
        self.client.post(plan.get_manage_url(), {'action': 'cancel'})
        plan.refresh_from_db()
        self.assertEqual(plan.status, RecurringDonationPlan.STATUS_CANCELLED)


class DashboardReconciliationAndIntegrationsTest(TestCase):
    def setUp(self):
        self.client = Client()
        self.admin = User.objects.create_user(username='admin_fin', email='fin@test.org', password='Password123!', is_staff=True)
        prof, _ = Profile.objects.get_or_create(user=self.admin)
        prof.role = Profile.ROLE_ADMIN
        prof.status = Profile.STATUS_APPROVED
        prof.save()

        self.regular = User.objects.create_user(username='member_user', email='mem@test.org', password='Password123!')
        rprof, _ = Profile.objects.get_or_create(user=self.regular)
        rprof.role = Profile.ROLE_USER
        rprof.status = Profile.STATUS_APPROVED
        rprof.save()

        self.bank_donation = Donation.objects.create(
            donor_name='James Omari',
            donor_email='james@test.org',
            amount=Decimal('4500.00'),
            currency=Donation.KES,
            payment_method=Donation.BANK,
            status=Donation.STATUS_PENDING,
        )

    def test_manual_reconciliation_requires_reason_and_writes_audit_log(self):
        self.client.force_login(self.admin)
        url = reverse('dashboard:donation_status_update', kwargs={'donation_id': self.bank_donation.id})

        # Missing reason must be rejected
        self.client.post(url, {'status': 'completed'})
        self.bank_donation.refresh_from_db()
        self.assertEqual(self.bank_donation.status, Donation.STATUS_PENDING)

        # Valid reason settles cleanly and creates AuditLog + sequential receipt number
        self.client.post(url, {
            'status': 'completed',
            'mpesa_receipt_number': 'EQB998877',
            'reason': 'Verified cleared Equity statement entry #9988',
        })
        self.bank_donation.refresh_from_db()
        self.assertEqual(self.bank_donation.status, Donation.STATUS_COMPLETED)
        self.assertEqual(self.bank_donation.reconciled_by, self.admin)
        self.assertIsNotNone(self.bank_donation.receipt_number)
        self.assertTrue(AuditLog.objects.filter(action='DONATION_RECONCILED', target_id=str(self.bank_donation.id)).exists())

    def test_excel_reconciliation_export_contains_receipt_number(self):
        self.bank_donation.status = Donation.STATUS_COMPLETED
        self.bank_donation.assign_receipt_number(save=True)
        self.client.force_login(self.admin)
        resp = self.client.get(reverse('dashboard:donations_export_xlsx'))
        self.assertEqual(resp.status_code, 200)
        wb = openpyxl.load_workbook(BytesIO(resp.content))
        ws = wb.active
        values = [cell.value for row in ws.iter_rows(min_row=2) for cell in row]
        self.assertIn(self.bank_donation.receipt_number, values)
        self.assertIn(self.bank_donation.transaction_reference, values)

    def test_integrations_dashboard_encrypts_and_masks_secrets(self):
        # Access control
        self.client.force_login(self.regular)
        self.assertEqual(self.client.get(reverse('dashboard:integrations')).status_code, 403)

        # Admin saves encrypted secrets
        self.client.force_login(self.admin)
        raw_secret = 'super_live_daraja_secret_ABCD'
        resp = self.client.post(reverse('dashboard:integrations'), {
            'mpesa_enabled': 'on',
            'mpesa_environment': 'production',
            'mpesa_transaction_type': 'CustomerPayBillOnline',
            'mpesa_shortcode': '445566',
            'mpesa_consumer_secret': raw_secret,
            'organization_legal_name': 'Beacons of Hope Network',
            'receipt_sequence_prefix': 'RCT',
        })
        self.assertEqual(resp.status_code, 302)
        cfg = PaymentIntegrationConfig.get_solo()
        self.assertNotIn(raw_secret, cfg.mpesa_consumer_secret_encrypted)
        self.assertEqual(cfg.get_mpesa_consumer_secret(), raw_secret)

        # Masking check on GET & LIVE MODE banner
        get_resp = self.client.get(reverse('dashboard:mpesa_integrations'))
        self.assertNotContains(get_resp, raw_secret)
        self.assertContains(get_resp, '••••••••ABCD')
        self.assertContains(get_resp, 'LIVE MODE')

        # Test connection button endpoint is superuser-only
        oauth_resp, probe_resp = _mock_daraja_responses({'ResultCode': 0}, post_status=400)
        cfg.set_mpesa_consumer_key('ck_test_1234')
        cfg.set_mpesa_passkey('pk_test_1234')
        cfg.save()

        non_super_resp = self.client.post(
            reverse('dashboard:test_mpesa_connection'),
            HTTP_X_REQUESTED_WITH='XMLHttpRequest',
        )
        self.assertEqual(non_super_resp.status_code, 403)

        self.admin.is_superuser = True
        self.admin.save(update_fields=['is_superuser'])
        with patch('donations.mpesa.requests.get', return_value=oauth_resp), \
             patch('donations.mpesa.requests.post', return_value=probe_resp):
            test_conn_resp = self.client.post(
                reverse('dashboard:test_mpesa_connection'),
                HTTP_X_REQUESTED_WITH='XMLHttpRequest',
            )
        self.assertEqual(test_conn_resp.status_code, 200)
        self.assertTrue(test_conn_resp.json()['ok'])

    def test_mpesa_check_command_passes_when_configured(self):
        from io import StringIO

        cfg = MpesaConfiguration.get_solo()
        cfg.mpesa_enabled = True
        cfg.mpesa_environment = MpesaConfiguration.ENV_SANDBOX
        cfg.mpesa_shortcode = '174379'
        cfg.mpesa_callback_base_url = 'https://tunnel.example.org'
        cfg.set_mpesa_consumer_key('sandbox_key_123456')
        cfg.set_mpesa_consumer_secret('sandbox_secret_123456')
        cfg.set_mpesa_passkey('sandbox_passkey_123456')
        cfg.set_mpesa_callback_token('sandbox_cb_secret_123')
        cfg.save()

        oauth_resp, probe_resp = _mock_daraja_responses({'ResultCode': 0}, post_status=400)
        stk_probe_resp = MagicMock()
        stk_probe_resp.status_code = 200
        stk_probe_resp.content = b'{"ResponseCode":"0"}'
        stk_probe_resp.json.return_value = {
            'MerchantRequestID': 'MRQ-CHK-1',
            'CheckoutRequestID': 'ws_CO_CHK_1',
            'ResponseCode': '0',
            'ResponseDescription': 'Success. Request accepted for processing',
            'CustomerMessage': 'Success. Request accepted for processing',
        }
        out = StringIO()
        def _route_post_pass(url, **kwargs):
            if 'stkpushquery' in url:
                return probe_resp
            if 'processrequest' in url:
                return stk_probe_resp
            return probe_resp

        with patch('donations.mpesa.requests.get', return_value=oauth_resp), \
             patch('requests.post', side_effect=_route_post_pass):
            call_command('mpesa_check', stdout=out)
        text = out.getvalue()
        self.assertIn('[PASS] MPESA_ENV: SANDBOX -> https://sandbox.safaricom.co.ke', text)
        self.assertIn('[PASS] DARAJA_OAUTH_TOKEN:', text)
        self.assertIn('[PASS] DARAJA_STK_PRODUCT:', text)
        self.assertIn('[PASS] CALLBACK_REACHABLE:', text)
        self.assertIn('[PASS] SANDBOX_LIVE_STK:', text)

    def test_seed_demo_disabled_in_production_and_seed_initial_works(self):
        with override_settings(DEBUG=False):
            with self.assertRaises(CommandError):
                call_command('seed_demo')
            with self.assertRaises(CommandError):
                call_command('seed_defaults')
            with self.assertRaises(CommandError):
                call_command('seed_data')

        # seed_initial is safe regardless of DEBUG and creates templates + empty singletons
        call_command('seed_initial', noinput=True)
        self.assertTrue(EmailTemplate.objects.filter(template_key='donation_receipt').exists())


@override_settings(EMAIL_BACKEND='django.core.mail.backends.locmem.EmailBackend')
class MpesaHardeningAndErrorScenariosTest(TestCase):
    """Comprehensive mocked-HTTP coverage of Daraja error codes, security, logging, and admin visibility."""

    def setUp(self):
        cache.clear()
        self.client = Client()
        EmailTemplate.seed_default_templates()
        self.admin = User.objects.create_user(username='fin_admin_test', password='Password123!')
        self.admin.profile.role = Profile.ROLE_ADMIN
        self.admin.profile.status = Profile.STATUS_APPROVED
        self.admin.profile.save()

        self.cfg = MpesaConfiguration.get_solo()
        self.cfg.mpesa_enabled = True
        self.cfg.mpesa_environment = MpesaConfiguration.ENV_SANDBOX
        self.cfg.mpesa_shortcode = '174379'
        self.cfg.mpesa_transaction_type = MpesaConfiguration.TX_PAYBILL
        self.cfg.mpesa_callback_base_url = 'https://beaconsofhope.org'
        self.cfg.set_mpesa_consumer_key('ck_secret_never_leak_999')
        self.cfg.set_mpesa_consumer_secret('cs_secret_never_leak_888')
        self.cfg.set_mpesa_passkey('pk_secret_never_leak_777')
        self.cfg.set_mpesa_callback_token('cb_secret_hardened_123')
        self.cfg.save()

    def _create_pending_donation(self, ref_email='donor@test.org', amount='1500.00'):
        return Donation.objects.create(
            donor_name='Amina Kwamboka',
            donor_email=ref_email,
            donor_country='Kenya',
            amount=Decimal(amount),
            currency=Donation.KES,
            payment_method=Donation.MPESA,
            mpesa_phone='254712345678',
            status=Donation.STATUS_PENDING,
        )

    def test_callback_url_contains_no_banned_words_and_rejects_non_post(self):
        cb_path = reverse('donations:mpesa_callback', kwargs={'token': 'cb_secret_hardened_123'})
        self.assertNotIn('mpesa', cb_path.lower())
        self.assertNotIn('safaricom', cb_path.lower())
        self.assertTrue(cb_path.startswith('/donations/webhooks/daraja/'))

        get_resp = self.client.get(cb_path)
        self.assertEqual(get_resp.status_code, 405)

        valid_mpesa_word, errors, _ = validate_callback_url('https://example.org/mpesa/callback/abc/', 'sandbox')
        self.assertFalse(valid_mpesa_word)
        self.assertTrue(any('mpesa' in err.lower() for err in errors))

    def test_error_code_400_002_02_logs_redacted_and_surfaces_in_admin_ledger(self):
        oauth_resp, err_resp = _mock_daraja_responses(
            {
                'requestId': 'req-400-002',
                'errorCode': '400.002.02',
                'errorMessage': 'Bad Request - Invalid CallBackURL',
            },
            post_status=400,
        )
        with patch('donations.mpesa.requests.get', return_value=oauth_resp), \
             patch('donations.mpesa.requests.post', return_value=err_resp), \
             self.assertLogs('donations.mpesa', level='ERROR') as cm:
            resp = self.client.post(reverse('donations:donate'), {
                'donor_name': 'David Otieno',
                'donor_email': 'david.otieno@test.org',
                'donor_country': 'Kenya',
                'amount': '1000',
                'currency': Donation.KES,
                'frequency': Donation.ONE_TIME,
                'payment_method': Donation.MPESA,
                'mpesa_phone': '0712345678',
            }, follow=True)

        self.assertContains(resp, FRIENDLY_DONOR_PAYMENT_ERROR)
        self.assertNotContains(resp, '400.002.02')
        self.assertNotContains(resp, 'Invalid CallBackURL')

        donation = Donation.objects.get(donor_email='david.otieno@test.org')
        self.assertEqual(donation.status, Donation.STATUS_FAILED)
        self.assertEqual(donation.failure_reason, FRIENDLY_DONOR_PAYMENT_ERROR)

        tx = donation.mpesa_transactions.first()
        self.assertEqual(tx.status, MpesaTransaction.STATUS_FAILED)
        self.assertIn('400.002.02', tx.result_desc)
        self.assertIn('Invalid CallBackURL', tx.result_desc)

        # Logs show technical details + token prefix, never secret/passkey/full token
        joined_logs = '\n'.join(cm.output)
        self.assertIn('400.002.02', joined_logs)
        self.assertIn('oauth_', joined_logs)
        self.assertNotIn('oauth_token_live_test', joined_logs)
        self.assertNotIn('cs_secret_never_leak_888', joined_logs)
        self.assertNotIn('pk_secret_never_leak_777', joined_logs)

        # Admin financial ledger visibly renders Daraja error inline
        self.client.force_login(self.admin)
        ledger = self.client.get(reverse('dashboard:donations'))
        self.assertContains(ledger, '400.002.02')
        self.assertTrue(Notification.objects.filter(title__icontains='M-Pesa STK').exists())

    def test_error_code_404_001_03_escalates_repeated_failures_to_admins(self):
        oauth_resp, err_404 = _mock_daraja_responses(
            {'errorCode': '404.001.03', 'errorMessage': 'Invalid Access Token'},
            post_status=404,
        )
        d1 = self._create_pending_donation('fail1@test.org')
        d2 = self._create_pending_donation('fail2@test.org')
        with patch('donations.mpesa.requests.get', return_value=oauth_resp), \
             patch('donations.mpesa.requests.post', return_value=err_404):
            tx1, ok1, msg1 = initiate_stk_push(d1)
            tx2, ok2, msg2 = initiate_stk_push(d2)

        self.assertFalse(ok1)
        self.assertFalse(ok2)
        self.assertEqual(msg1, FRIENDLY_DONOR_PAYMENT_ERROR)
        self.assertIn('404.001.03', tx2.result_desc)
        self.assertTrue(Notification.objects.filter(title__icontains='Repeated M-Pesa STK Initiation Failures').exists())

    def test_error_code_500_001_1001_on_stk_push_and_pending_query(self):
        oauth_resp, err_500 = _mock_daraja_responses(
            {'errorCode': '500.001.1001', 'errorMessage': 'Unable to lock subscriber, transaction already in process'},
            post_status=500,
        )
        d1 = self._create_pending_donation('lock500@test.org')
        with patch('donations.mpesa.requests.get', return_value=oauth_resp), \
             patch('donations.mpesa.requests.post', return_value=err_500):
            tx, ok, msg = initiate_stk_push(d1)
        self.assertFalse(ok)
        self.assertIn('already active', msg.lower())
        self.assertIn('500.001.1001', tx.result_desc)

        # During STK status query, 500.001.1001 keeps transaction Pending while PIN entry is awaited
        d2 = self._create_pending_donation('query500@test.org')
        tx_pending = MpesaTransaction.objects.create(
            donation=d2,
            checkout_request_id='ws_CO_500_PENDING',
            phone_number='254712345678',
            amount_kes=1500,
            account_reference='BOHN-500',
            status=MpesaTransaction.STATUS_PENDING,
        )
        with patch('donations.mpesa.requests.get', return_value=oauth_resp), \
             patch('donations.mpesa.requests.post', return_value=err_500):
            new_status, qmsg = query_stk_status(tx_pending)
        self.assertEqual(new_status, MpesaTransaction.STATUS_PENDING)
        self.assertIn('being processed', qmsg.lower())

    def test_timeout_and_bad_json_from_daraja_and_callback_endpoint(self):
        import requests as req_lib

        oauth_resp = MagicMock()
        oauth_resp.status_code = 200
        oauth_resp.json.return_value = {'access_token': 'tok_timeout_test', 'expires_in': '3599'}

        # 1. Timeout on STK push is handled safely with traceback log & specific friendly donor message
        d1 = self._create_pending_donation('timeout@test.org')
        with patch('donations.mpesa.requests.get', return_value=oauth_resp), \
             patch('donations.mpesa.requests.post', side_effect=req_lib.ReadTimeout('Daraja timed out')):
            tx1, ok1, msg1 = initiate_stk_push(d1)
        self.assertFalse(ok1)
        self.assertIn('no response from safaricom', msg1.lower())
        self.assertIn('ReadTimeout', tx1.result_desc)
        d1.refresh_from_db()
        self.assertEqual(d1.status, Donation.STATUS_FAILED)

        # 2. Bad non-JSON HTML error page from Daraja gateway during STK push
        bad_html_resp = MagicMock()
        bad_html_resp.status_code = 502
        bad_html_resp.text = '<html><body>502 Bad Gateway</body></html>'
        bad_html_resp.json.side_effect = ValueError('No JSON')
        d2 = self._create_pending_donation('badjson_gw@test.org')
        with patch('donations.mpesa.requests.get', return_value=oauth_resp), \
             patch('donations.mpesa.requests.post', return_value=bad_html_resp):
            tx2, ok2, msg2 = initiate_stk_push(d2)
        self.assertFalse(ok2)
        self.assertEqual(msg2, FRIENDLY_DONOR_PAYMENT_ERROR)
        self.assertTrue(tx2.raw_response.get('invalid_json'))
        self.assertIn('Invalid non-JSON response', tx2.result_desc)

        # 3. Missing CheckoutRequestID on HTTP 200 ResponseCode=0 is rejected safely
        missing_cid_oauth, missing_cid_resp = _mock_daraja_responses({
            'MerchantRequestID': 'MRQ-NO-CID',
            'ResponseCode': '0',
            'ResponseDescription': 'Accepted',
        })
        d3 = self._create_pending_donation('nocid@test.org')
        with patch('donations.mpesa.requests.get', return_value=missing_cid_oauth), \
             patch('donations.mpesa.requests.post', return_value=missing_cid_resp):
            tx3, ok3, msg3 = initiate_stk_push(d3)
        self.assertFalse(ok3)
        self.assertEqual(msg3, FRIENDLY_DONOR_PAYMENT_ERROR)
        self.assertIn('CheckoutRequestID', tx3.result_desc)

        # 4. Malformed JSON sent to authorized callback URL returns 400 and logs audit record
        cb_bad = self.client.post(
            reverse('donations:mpesa_callback', kwargs={'token': 'cb_secret_hardened_123'}),
            data='{invalid-json-payload',
            content_type='application/json',
        )
        self.assertEqual(cb_bad.status_code, 400)
        self.assertTrue(PaymentWebhookLog.objects.filter(status_note__icontains='malformed JSON').exists())

        # 5. Transient OAuth timeout retries once and succeeds
        cache.clear()
        with patch('donations.mpesa.requests.get', side_effect=[req_lib.ConnectTimeout('glitch'), oauth_resp]) as m_get:
            tok = get_token(self.cfg, force_refresh=True)
        self.assertEqual(tok, 'tok_timeout_test')
        self.assertEqual(m_get.call_count, 2)

    def test_mpesa_check_command_reports_404_001_03_failure(self):
        from io import StringIO

        oauth_resp, err_404 = _mock_daraja_responses(
            {'errorCode': '404.001.03', 'errorMessage': 'Invalid Access Token'},
            post_status=404,
        )
        cb_ok = MagicMock()
        cb_ok.status_code = 400

        out = StringIO()
        def _route_post_404(url, **kwargs):
            if 'stkpushquery' in url or 'processrequest' in url:
                return err_404
            return cb_ok

        with patch('donations.mpesa.requests.get', return_value=oauth_resp), \
             patch('requests.post', side_effect=_route_post_404):
            with self.assertRaises(CommandError):
                call_command('mpesa_check', stdout=out)
        output_text = out.getvalue()
        self.assertIn('[FAIL] DARAJA_STK_PRODUCT:', output_text)
        self.assertIn('[FAIL] SANDBOX_LIVE_STK:', output_text)
        self.assertIn('404.001.03', output_text)

    def test_frontend_post_without_csrf_rejected_403_before_stk_push(self):
        csrf_client = Client(enforce_csrf_checks=True)
        resp = csrf_client.post(reverse('donations:donate'), {
            'donor_name': 'CSRF Probe',
            'donor_email': 'csrf@test.org',
            'donor_country': 'Kenya',
            'amount': '100',
            'currency': Donation.KES,
            'frequency': Donation.ONE_TIME,
            'payment_method': Donation.MPESA,
            'mpesa_phone': '254708374149',
        })
        self.assertEqual(resp.status_code, 403)
        self.assertFalse(Donation.objects.filter(donor_email='csrf@test.org').exists())
        self.assertEqual(MpesaTransaction.objects.count(), 0)

    def test_specific_friendly_donor_messages_and_polling_fallback(self):
        # 1. Callback failure codes map cleanly to specific donor messages
        for code, cid, expected_fragment in [
            (1032, 'ws_CO_1032_X', 'cancelled'),
            (2001, 'ws_CO_2001_X', 'wrong pin'),
            (1037, 'ws_CO_1037_X', 'no response from your phone'),
        ]:
            d = self._create_pending_donation(f'msg_{code}@test.org')
            tx = MpesaTransaction.objects.create(
                donation=d,
                checkout_request_id=cid,
                phone_number='254712345678',
                amount_kes=1500,
                account_reference=f'BOHN-{code}',
                status=MpesaTransaction.STATUS_PENDING,
            )
            cb = self.client.post(
                reverse('donations:mpesa_callback', kwargs={'token': 'cb_secret_hardened_123'}),
                data=json.dumps({'Body': {'stkCallback': {'CheckoutRequestID': cid, 'ResultCode': code, 'ResultDesc': 'Raw Safaricom'}}}),
                content_type='application/json',
            )
            self.assertEqual(cb.status_code, 200)
            d.refresh_from_db()
            self.assertIn(expected_fragment, d.failure_reason.lower())

        # 2. Pending page renders "Waiting for your phone...", 60s query fallback, and 90s timeout message
        d_pend = self._create_pending_donation('polling@test.org')
        tx_pend = MpesaTransaction.objects.create(
            donation=d_pend,
            checkout_request_id='ws_CO_POLL_60S',
            phone_number='254708374149',
            amount_kes=1500,
            account_reference='BOHN-POLL',
            status=MpesaTransaction.STATUS_PENDING,
        )
        pending_html = self.client.get(reverse('donations:pending_status', kwargs={'reference': d_pend.transaction_reference}))
        self.assertContains(pending_html, 'Waiting for your phone...')
        self.assertContains(pending_html, 'Check your M-Pesa messages or try again')
        self.assertContains(pending_html, 'elapsed >= 60')
        self.assertContains(pending_html, 'elapsed >= 90')

        # 3. Poll endpoint automatically invokes STK Query fallback when pending >= 60 seconds
        MpesaTransaction.objects.filter(pk=tx_pend.pk).update(created_at=timezone.now() - timedelta(seconds=65))
        oauth_resp, query_ok = _mock_daraja_responses({'ResultCode': '0', 'ResultDesc': 'Processed'})
        with patch('donations.mpesa.requests.get', return_value=oauth_resp), \
             patch('donations.mpesa.requests.post', return_value=query_ok):
            poll_resp = self.client.get(reverse('donations:poll_status', kwargs={'reference': d_pend.transaction_reference}))
        self.assertEqual(poll_resp.status_code, 200)
        self.assertEqual(poll_resp.json()['status'], Donation.STATUS_COMPLETED)

    def test_admin_last_payment_errors_panel_masks_phone_and_limits_20(self):
        d = self._create_pending_donation('errors_panel@test.org')
        for idx in range(25):
            MpesaTransaction.objects.create(
                donation=d,
                phone_number='254746919468',
                amount_kes=100 + idx,
                account_reference=f'BOHN-{idx}',
                status=MpesaTransaction.STATUS_FAILED,
                result_desc=f'ERROR_TOKEN_{idx:02d}',
            )

        self.client.force_login(self.admin)
        resp = self.client.get(reverse('dashboard:donations'))
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, 'Recent Payment Errors (Latest 20)')
        self.assertContains(resp, '254746***468')
        self.assertNotContains(resp, '254746919468')
        self.assertContains(resp, 'ERROR_TOKEN_24')
        self.assertNotContains(resp, 'ERROR_TOKEN_00')

        # Non-admin user cannot view admin payments errors panel
        regular = User.objects.create_user(username='regular_user_err', password='Password123!')
        regular.profile.role = Profile.ROLE_USER
        regular.profile.status = Profile.STATUS_APPROVED
        regular.profile.save()
        self.client.force_login(regular)
        self.assertEqual(self.client.get(reverse('dashboard:donations')).status_code, 403)

    def test_structured_json_one_source_of_truth_and_no_duplicate_messages(self):
        ajax_headers = {'HTTP_ACCEPT': 'application/json', 'HTTP_X_REQUESTED_WITH': 'XMLHttpRequest'}

        # 1. Invalid phone returns structured JSON with code='invalid_phone' and empty public detail
        bad_phone = self.client.post(
            reverse('donations:donate'),
            {
                'donor_name': 'Bad Phone Donor',
                'donor_email': 'badphone@test.org',
                'donor_country': 'Kenya',
                'amount': '500',
                'currency': Donation.KES,
                'frequency': Donation.ONE_TIME,
                'payment_method': Donation.MPESA,
                'mpesa_phone': '12345',
            },
            **ajax_headers,
        )
        self.assertEqual(bad_phone.status_code, 400)
        bp_json = bad_phone.json()
        self.assertFalse(bp_json['ok'])
        self.assertEqual(bp_json['code'], 'invalid_phone')
        self.assertIn('safaricom', bp_json['message'].lower())
        self.assertEqual(bp_json['detail'], '')

        # 2. Amount below minimum returns structured JSON with code='amount_too_low'
        low_amt = self.client.post(
            reverse('donations:donate'),
            {
                'donor_name': 'Low Amt Donor',
                'donor_email': 'lowamt@test.org',
                'donor_country': 'Kenya',
                'amount': '1',
                'currency': Donation.KES,
                'frequency': Donation.ONE_TIME,
                'payment_method': Donation.MPESA,
                'mpesa_phone': '0708374149',
            },
            **ajax_headers,
        )
        self.assertEqual(low_amt.status_code, 400)
        la_json = low_amt.json()
        self.assertFalse(la_json['ok'])
        self.assertEqual(la_json['code'], 'amount_too_low')
        self.assertIn('minimum', la_json['message'].lower())

        # 3. Daraja failure via AJAX returns structured JSON once; public detail is blank, admin detail has technical code
        oauth_resp, err_404 = _mock_daraja_responses(
            {'errorCode': '404.001.03', 'errorMessage': 'Invalid Access Token'},
            post_status=404,
        )
        with patch('donations.mpesa.requests.get', return_value=oauth_resp), \
             patch('donations.mpesa.requests.post', return_value=err_404):
            pub_fail = self.client.post(
                reverse('donations:donate'),
                {
                    'donor_name': 'Public AJAX Fail',
                    'donor_email': 'pubfail@test.org',
                    'donor_country': 'Kenya',
                    'amount': '500',
                    'currency': Donation.KES,
                    'frequency': Donation.ONE_TIME,
                    'payment_method': Donation.MPESA,
                    'mpesa_phone': '0708374149',
                },
                **ajax_headers,
            )
        self.assertEqual(pub_fail.status_code, 502)
        pf_json = pub_fail.json()
        self.assertFalse(pf_json['ok'])
        self.assertEqual(pf_json['code'], '404.001.03')
        self.assertEqual(pf_json['message'], FRIENDLY_DONOR_PAYMENT_ERROR)
        self.assertEqual(pf_json['detail'], '')

        self.client.force_login(self.admin)
        with patch('donations.mpesa.requests.get', return_value=oauth_resp), \
             patch('donations.mpesa.requests.post', return_value=err_404):
            adm_fail = self.client.post(
                reverse('donations:donate'),
                {
                    'donor_name': 'Admin AJAX Fail',
                    'donor_email': 'admfail@test.org',
                    'donor_country': 'Kenya',
                    'amount': '600',
                    'currency': Donation.KES,
                    'frequency': Donation.ONE_TIME,
                    'payment_method': Donation.MPESA,
                    'mpesa_phone': '0708374149',
                },
                **ajax_headers,
            )
        af_json = adm_fail.json()
        self.assertFalse(af_json['ok'])
        self.assertIn('404.001.03', af_json['detail'])
        self.client.logout()

        # 4. Standard redirect flow renders the server error ONCE with zero "Transaction did not complete." prefix
        with patch('donations.mpesa.requests.get', return_value=oauth_resp), \
             patch('donations.mpesa.requests.post', return_value=err_404):
            html_fail = self.client.post(
                reverse('donations:donate'),
                {
                    'donor_name': 'HTML Once Donor',
                    'donor_email': 'htmlonce@test.org',
                    'donor_country': 'Kenya',
                    'amount': '700',
                    'currency': Donation.KES,
                    'frequency': Donation.ONE_TIME,
                    'payment_method': Donation.MPESA,
                    'mpesa_phone': '0708374149',
                },
                follow=True,
            )
        html_body = html_fail.content.decode('utf-8')
        visible_html = re.sub(r'<script\b.*?</script>', '', html_body, flags=re.S | re.I)
        self.assertEqual(visible_html.count(FRIENDLY_DONOR_PAYMENT_ERROR), 1)
        self.assertNotIn('Transaction did not complete', visible_html)

        # 5. AJAX poll & retry expose structured JSON keys (ok, code, message, detail)
        d_html = Donation.objects.get(donor_email='htmlonce@test.org')
        poll_json = self.client.get(reverse('donations:poll_status', kwargs={'reference': d_html.transaction_reference})).json()
        self.assertEqual(set(['ok', 'code', 'message', 'detail']).issubset(poll_json.keys()), True)
        self.assertFalse(poll_json['ok'])
        self.assertEqual(poll_json['message'], FRIENDLY_DONOR_PAYMENT_ERROR)
        self.assertEqual(poll_json['detail'], '')

        with patch('donations.mpesa.requests.get', return_value=oauth_resp), \
             patch('donations.mpesa.requests.post', return_value=err_404):
            retry_json_resp = self.client.post(
                reverse('donations:retry_mpesa', kwargs={'reference': d_html.transaction_reference}),
                {'mpesa_phone': '0708374149'},
                **ajax_headers,
            )
        self.assertEqual(retry_json_resp.status_code, 502)
        rj = retry_json_resp.json()
        self.assertFalse(rj['ok'])
        self.assertEqual(rj['message'], FRIENDLY_DONOR_PAYMENT_ERROR)
        self.assertEqual(rj['detail'], '')

        # 6. Pending & donate pages include non-JSON console error logging and respect DEBUG switch for detail
        donate_html = self.client.get(reverse('donations:donate')).content.decode('utf-8')
        self.assertIn('console.error', donate_html)
        self.assertNotIn('id="paymentDetailText"', donate_html)
        pending_html = self.client.get(reverse('donations:pending_status', kwargs={'reference': d_html.transaction_reference})).content.decode('utf-8')
        self.assertIn('console.error', pending_html)

        with override_settings(DEBUG=True):
            dbg_page = self.client.get(reverse('donations:donate')).content.decode('utf-8')
            self.assertIn('id="paymentDetailText"', dbg_page)
            with patch('donations.mpesa.requests.get', return_value=oauth_resp), \
                 patch('donations.mpesa.requests.post', return_value=err_404):
                dbg_fail = self.client.post(
                    reverse('donations:donate'),
                    {
                        'donor_name': 'Debug Switch Donor',
                        'donor_email': 'dbg@test.org',
                        'donor_country': 'Kenya',
                        'amount': '800',
                        'currency': Donation.KES,
                        'frequency': Donation.ONE_TIME,
                        'payment_method': Donation.MPESA,
                        'mpesa_phone': '0708374149',
                    },
                    **ajax_headers,
                ).json()
            self.assertFalse(dbg_fail['ok'])
            self.assertIn('404.001.03', dbg_fail['detail'])



class PaymentErrorsManagementAndSafeguardsTest(TestCase):
    def setUp(self):
        cache.clear()
        self.client = Client()
        self.super_admin = User.objects.create_superuser(
            username='super_admin',
            email='super@beaconsofhope.org',
            password='AdminPassword123!',
        )
        self.super_admin.profile.status = Profile.STATUS_APPROVED
        self.super_admin.profile.role = Profile.ROLE_SUPER_ADMIN
        self.super_admin.profile.save()

        self.staff_user = User.objects.create_user(
            username='staff_member',
            email='staff@beaconsofhope.org',
            password='StaffPassword123!',
            is_staff=True,
        )
        self.staff_user.profile.status = Profile.STATUS_APPROVED
        self.staff_user.profile.role = Profile.ROLE_ADMIN
        self.staff_user.profile.save()

        self.normal_user = User.objects.create_user(
            username='regular_member',
            email='regular@example.com',
            password='UserPassword123!',
        )
        self.normal_user.profile.status = Profile.STATUS_APPROVED
        self.normal_user.profile.role = Profile.ROLE_USER
        self.normal_user.profile.save()

        # 1. Deletable failed transaction
        self.failed_donation = Donation.objects.create(
            donor_name='Failed Donor',
            donor_email='fail@test.org',
            amount=Decimal('500.00'),
            currency=Donation.KES,
            payment_method=Donation.MPESA,
            status=Donation.STATUS_FAILED,
        )
        self.failed_tx = MpesaTransaction.objects.create(
            donation=self.failed_donation,
            checkout_request_id='ws_CO_FAIL_TEST_1',
            phone_number='254712345678',
            amount_kes=500,
            account_reference='BOHN-ERR-1',
            status=MpesaTransaction.STATUS_FAILED,
            result_code=1032,
            result_desc='Request cancelled by user',
        )

        # 2. Protected completed/paid transaction (NEVER DELETABLE)
        self.paid_donation = Donation.objects.create(
            donor_name='Paid Donor',
            donor_email='paid@test.org',
            amount=Decimal('1000.00'),
            currency=Donation.KES,
            payment_method=Donation.MPESA,
            status=Donation.STATUS_COMPLETED,
            receipt_number='RCP-TEST-PAID-01',
        )
        self.paid_tx = MpesaTransaction.objects.create(
            donation=self.paid_donation,
            checkout_request_id='ws_CO_PAID_TEST_1',
            phone_number='254712345679',
            amount_kes=1000,
            account_reference='BOHN-PAID-1',
            status=MpesaTransaction.STATUS_PAID,
            result_code=0,
            result_desc='Success',
            mpesa_receipt_number='NLJ7RT61SV',
        )

        # 3. Protected pending transaction (NEVER DELETABLE)
        self.pending_donation = Donation.objects.create(
            donor_name='Pending Donor',
            donor_email='pending@test.org',
            amount=Decimal('200.00'),
            currency=Donation.KES,
            payment_method=Donation.MPESA,
            status=Donation.STATUS_PENDING,
        )
        self.pending_tx = MpesaTransaction.objects.create(
            donation=self.pending_donation,
            checkout_request_id='ws_CO_PENDING_TEST_1',
            phone_number='254712345680',
            amount_kes=200,
            account_reference='BOHN-PEND-1',
            status=MpesaTransaction.STATUS_PENDING,
        )

    def test_non_superuser_gets_403_on_error_deletion(self):
        # Staff user gets HTTP 403 Forbidden
        self.client.force_login(self.staff_user)
        res = self.client.post(reverse('dashboard:payment_errors_delete'), {
            'action': 'delete_single',
            'transaction_id': self.failed_tx.id,
        })
        self.assertEqual(res.status_code, 403)
        self.assertTrue(MpesaTransaction.objects.filter(id=self.failed_tx.id).exists())

        # Regular user gets HTTP 403 Forbidden
        self.client.force_login(self.normal_user)
        res2 = self.client.post(reverse('dashboard:payment_errors_delete'), {
            'action': 'delete_single',
            'transaction_id': self.failed_tx.id,
        })
        self.assertEqual(res2.status_code, 403)

    def test_superuser_can_delete_single_failed_error_and_generates_audit_log(self):
        self.client.force_login(self.super_admin)

        # Accidental deletion without confirm_delete fails safely
        accidental_res = self.client.post(reverse('dashboard:payment_errors_delete'), {
            'action': 'delete_single',
            'transaction_id': self.failed_tx.id,
        })
        self.assertEqual(accidental_res.status_code, 302)
        self.assertTrue(MpesaTransaction.objects.filter(id=self.failed_tx.id).exists())

        # Explicit confirmed delete succeeds
        res = self.client.post(reverse('dashboard:payment_errors_delete'), {
            'action': 'delete_single',
            'transaction_id': self.failed_tx.id,
            'confirm_delete': 'yes',
        })
        self.assertEqual(res.status_code, 302)
        self.assertFalse(MpesaTransaction.objects.filter(id=self.failed_tx.id).exists())

        # Undeletable audit log entry created
        audit_entry = AuditLog.objects.filter(action='PAYMENT_ERRORS_DELETED').first()
        self.assertIsNotNone(audit_entry)
        self.assertEqual(audit_entry.actor, self.super_admin)

        # Confirm audit log cannot be deleted
        with self.assertRaises(ValueError):
            audit_entry.delete()

    def test_financial_records_safeguard_cannot_delete_paid_or_pending(self):
        self.client.force_login(self.super_admin)

        # Attempt to delete paid transaction even with confirm_delete
        res_paid = self.client.post(reverse('dashboard:payment_errors_delete'), {
            'action': 'delete_single',
            'transaction_id': self.paid_tx.id,
            'confirm_delete': 'yes',
        })
        # Paid transaction MUST still exist
        self.assertTrue(MpesaTransaction.objects.filter(id=self.paid_tx.id).exists())
        self.assertTrue(Donation.objects.filter(id=self.paid_donation.id).exists())

        # Attempt to delete pending transaction even with confirm_delete
        res_pending = self.client.post(reverse('dashboard:payment_errors_delete'), {
            'action': 'delete_single',
            'transaction_id': self.pending_tx.id,
            'confirm_delete': 'yes',
        })
        # Pending transaction MUST still exist
        self.assertTrue(MpesaTransaction.objects.filter(id=self.pending_tx.id).exists())

    def test_superuser_clear_all_only_deletes_failed_errors(self):
        self.client.force_login(self.super_admin)
        res = self.client.post(reverse('dashboard:payment_errors_delete'), {
            'action': 'clear_all',
            'confirm_delete': 'yes',
        })
        self.assertEqual(res.status_code, 302)
        # Failed record deleted
        self.assertFalse(MpesaTransaction.objects.filter(id=self.failed_tx.id).exists())
        # Paid and pending remain untouched
        self.assertTrue(MpesaTransaction.objects.filter(id=self.paid_tx.id).exists())
        self.assertTrue(MpesaTransaction.objects.filter(id=self.pending_tx.id).exists())

    def test_payment_errors_page_and_csv_export(self):
        self.client.force_login(self.super_admin)
        res = self.client.get(reverse('dashboard:payment_errors'))
        self.assertEqual(res.status_code, 200)
        self.assertContains(res, 'Payment Errors Diagnostic Log')

        csv_res = self.client.get(reverse('dashboard:payment_errors_export_csv'))
        self.assertEqual(csv_res.status_code, 200)
        self.assertEqual(csv_res['Content-Type'], 'text/csv')
        self.assertIn('Request cancelled by user', csv_res.content.decode('utf-8'))


class MyDonationsAndReceiptsTest(TestCase):
    def setUp(self):
        cache.clear()
        self.client = Client()
        self.program = Program.objects.create(title='Vocational Tailoring', summary='Empowerment')
        self.user = User.objects.create_user(
            username='grace_donor',
            email='grace@beaconsofhope.org',
            password='DonorPassword123!',
        )
        self.user.profile.status = Profile.STATUS_APPROVED
        self.user.profile.phone = '254712345678'
        self.user.profile.save()

        self.other_user = User.objects.create_user(
            username='other_donor',
            email='other@beaconsofhope.org',
            password='OtherPassword123!',
        )
        self.other_user.profile.status = Profile.STATUS_APPROVED
        self.other_user.profile.save()

        # User's paid donation
        self.my_donation = Donation.objects.create(
            user=self.user,
            donor_name='Grace Donor',
            donor_email='grace@beaconsofhope.org',
            amount=Decimal('1500.00'),
            currency=Donation.KES,
            payment_method=Donation.MPESA,
            status=Donation.STATUS_COMPLETED,
            dedicated_program=self.program,
            receipt_number='RCP-GRACE-2026-001',
            mpesa_receipt_number='QWE9876543',
        )

        # Unlinked earlier donation matching grace's email
        self.unlinked_matching_donation = Donation.objects.create(
            user=None,
            donor_name='Grace Anonymous',
            donor_email='grace@beaconsofhope.org',
            amount=Decimal('500.00'),
            currency=Donation.KES,
            payment_method=Donation.MPESA,
            status=Donation.STATUS_COMPLETED,
            receipt_number='RCP-UNLINKED-001',
        )

        # Unlinked donation with different email (should not be claimable)
        self.unlinked_stranger_donation = Donation.objects.create(
            user=None,
            donor_name='Stranger Donor',
            donor_email='stranger@example.com',
            amount=Decimal('2000.00'),
            currency=Donation.KES,
            payment_method=Donation.MPESA,
            status=Donation.STATUS_COMPLETED,
            receipt_number='RCP-STRANGER-001',
        )

    def test_my_donations_view_renders_user_data(self):
        self.client.force_login(self.user)
        res = self.client.get(reverse('accounts:my_donations'))
        self.assertEqual(res.status_code, 200)
        self.assertContains(res, 'My Giving')
        self.assertContains(res, 'KES 1500.00')
        self.assertContains(res, 'QWE9876543')
        # Notice of claimable donation appears
        self.assertContains(res, 'We found 1 earlier donation')

    def test_claim_my_donations_attaches_only_matching_records(self):
        self.client.force_login(self.user)
        res = self.client.post(reverse('accounts:claim_my_donations'))
        self.assertEqual(res.status_code, 302)

        self.unlinked_matching_donation.refresh_from_db()
        self.assertEqual(self.unlinked_matching_donation.user, self.user)

        self.unlinked_stranger_donation.refresh_from_db()
        self.assertIsNone(self.unlinked_stranger_donation.user)

    def test_pdf_receipt_download_ownership_safeguards(self):
        # Owner can download
        self.client.force_login(self.user)
        res_owner = self.client.get(reverse('accounts:my_donation_receipt_pdf', kwargs={'donation_id': self.my_donation.id}))
        self.assertEqual(res_owner.status_code, 200)
        self.assertEqual(res_owner['Content-Type'], 'application/pdf')

        # Other user gets HTTP 403 Forbidden
        self.client.force_login(self.other_user)
        res_other = self.client.get(reverse('accounts:my_donation_receipt_pdf', kwargs={'donation_id': self.my_donation.id}))
        self.assertEqual(res_other.status_code, 403)

    def test_annual_statement_pdf_generation(self):
        self.client.force_login(self.user)
        res = self.client.get(reverse('accounts:my_annual_statement_pdf'))
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res['Content-Type'], 'application/pdf')
        self.assertGreater(len(res.content), 500)

    def test_resend_receipt_to_email(self):
        self.client.force_login(self.user)
        mail.outbox.clear()
        res = self.client.post(reverse('accounts:my_donation_resend_receipt', kwargs={'donation_id': self.my_donation.id}))
        self.assertEqual(res.status_code, 302)
        self.my_donation.refresh_from_db()
        self.assertIsNotNone(self.my_donation.receipt_email_sent_at)
        self.assertGreater(len(mail.outbox), 0)
        self.assertIn('grace@beaconsofhope.org', mail.outbox[0].to)

    def test_recurring_plan_self_service_controls(self):
        plan = RecurringDonationPlan.objects.create(
            user=self.user,
            donor_name='Grace Donor',
            donor_email='grace@beaconsofhope.org',
            amount=Decimal('1000.00'),
            currency=Donation.KES,
            payment_method=Donation.MPESA,
            status=RecurringDonationPlan.STATUS_ACTIVE,
            next_due_date=date.today() + timedelta(days=30),
        )

        self.client.force_login(self.user)
        # Pause plan
        res_pause = self.client.post(reverse('accounts:my_recurring_plan_action', kwargs={'plan_id': plan.id}), {
            'action': 'pause',
        })
        self.assertEqual(res_pause.status_code, 302)
        plan.refresh_from_db()
        self.assertEqual(plan.status, RecurringDonationPlan.STATUS_PAUSED)

        # Resume plan
        res_resume = self.client.post(reverse('accounts:my_recurring_plan_action', kwargs={'plan_id': plan.id}), {
            'action': 'resume',
        })
        self.assertEqual(res_resume.status_code, 302)
        plan.refresh_from_db()
        self.assertEqual(plan.status, RecurringDonationPlan.STATUS_ACTIVE)

        # Other user cannot modify plan (HTTP 403)
        self.client.force_login(self.other_user)
        res_other = self.client.post(reverse('accounts:my_recurring_plan_action', kwargs={'plan_id': plan.id}), {
            'action': 'cancel',
        })
        self.assertEqual(res_other.status_code, 403)


def _mock_http_response(status_code=200, json_data=None, text=''):
    resp = MagicMock()
    resp.status_code = status_code
    payload = json_data if json_data is not None else {}
    resp.json.return_value = payload
    resp.content = json.dumps(payload).encode('utf-8') if json_data is not None else text.encode('utf-8')
    resp.text = text or json.dumps(payload)
    return resp


@override_settings(
    EMAIL_BACKEND='django.core.mail.backends.locmem.EmailBackend',
    PAYPAL_ENV='sandbox',
    PAYPAL_CLIENT_ID='  sb_client_id_12345678  ',
    PAYPAL_CLIENT_SECRET='  "sb_secret_value_998877" \n ',
    PAYPAL_WEBHOOK_ID='  WH-TEST-9900  ',
    PAYPAL_CURRENCY=' usd ',
)
class PayPalDonationsIntegrationTest(TestCase):
    """Comprehensive automated test suite for PayPal Orders v2, Subscriptions, Webhooks & Security."""

    def setUp(self):
        cache.clear()
        mail.outbox.clear()
        self.client = Client()
        EmailTemplate.seed_default_templates()

        self.config = PaymentIntegrationConfig.get_solo()
        self.config.paypal_enabled = True
        self.config.paypal_environment = PaymentIntegrationConfig.PAYPAL_SANDBOX
        self.config.paypal_currency = 'USD'
        self.config.paypal_client_id = ''
        self.config.paypal_client_secret_encrypted = ''
        self.config.paypal_webhook_id = ''
        self.config.save()

        self.superuser = User.objects.create_user(
            username='pp_super', email='super@beaconsofhope.org', password='Password123!',
            is_staff=True, is_superuser=True,
        )
        sprof, _ = Profile.objects.get_or_create(user=self.superuser)
        sprof.role = Profile.ROLE_ADMIN
        sprof.status = Profile.STATUS_APPROVED
        sprof.save()

        self.staff_admin = User.objects.create_user(
            username='pp_admin', email='admin@beaconsofhope.org', password='Password123!',
            is_staff=True, is_superuser=False,
        )
        aprof, _ = Profile.objects.get_or_create(user=self.staff_admin)
        aprof.role = Profile.ROLE_ADMIN
        aprof.status = Profile.STATUS_APPROVED
        aprof.save()

        self.donor_user = User.objects.create_user(
            username='pp_donor', email='donor@beaconsofhope.org', password='Password123!',
            first_name='Alice', last_name='Wanjiku',
        )
        dprof, _ = Profile.objects.get_or_create(user=self.donor_user)
        dprof.role = Profile.ROLE_USER
        dprof.status = Profile.STATUS_APPROVED
        dprof.save()
        mail.outbox.clear()

    def _valid_pp_headers(self, cert_url='https://api.sandbox.paypal.com/v1/notifications/certs/CERT-1'):
        return {
            'HTTP_PAYPAL_AUTH_ALGO': 'SHA256withRSA',
            'HTTP_PAYPAL_CERT_URL': cert_url,
            'HTTP_PAYPAL_TRANSMISSION_ID': 'tx-id-001',
            'HTTP_PAYPAL_TRANSMISSION_SIG': 'sig-abc-123',
            'HTTP_PAYPAL_TRANSMISSION_TIME': '2026-11-19T10:00:00Z',
        }

    def test_env_whitespace_stripping_and_sandbox_vs_live_base_url(self):
        cfg = PaymentIntegrationConfig.get_solo()
        self.assertEqual(cfg.get_paypal_client_id(), 'sb_client_id_12345678')
        self.assertEqual(cfg.get_paypal_client_secret(), 'sb_secret_value_998877')
        self.assertEqual(cfg.get_paypal_webhook_id(), 'WH-TEST-9900')
        self.assertEqual(cfg.get_paypal_currency(), 'USD')
        self.assertEqual(cfg.get_paypal_environment(), 'sandbox')
        self.assertEqual(cfg.get_paypal_base_url(), 'https://api-m.sandbox.paypal.com')

        with override_settings(PAYPAL_ENV='  LIVE  ', PAYPAL_CURRENCY=' eur '):
            cfg.paypal_environment = PaymentIntegrationConfig.PAYPAL_LIVE
            cfg.paypal_currency = 'EUR'
            cfg.save()
            self.assertEqual(cfg.get_paypal_environment(), 'live')
            self.assertEqual(cfg.get_paypal_base_url(), 'https://api-m.paypal.com')
            self.assertEqual(cfg.get_paypal_currency(), 'EUR')

    def test_superuser_only_paypal_panel_and_test_connection_masks_secrets(self):
        # Non-superuser staff admin must get HTTP 403 on PayPal panel & Test Connection
        self.client.force_login(self.staff_admin)
        self.assertEqual(self.client.get(reverse('dashboard:paypal_integrations')).status_code, 403)
        self.assertEqual(
            self.client.post(
                reverse('dashboard:test_paypal_connection'),
                HTTP_X_REQUESTED_WITH='XMLHttpRequest',
            ).status_code,
            403,
        )
        # Main integrations page must NOT leak PayPal secrets to non-superusers
        gen_resp = self.client.get(reverse('dashboard:integrations'))
        self.assertEqual(gen_resp.status_code, 200)
        self.assertNotContains(gen_resp, 'sb_secret_value_998877')
        self.assertNotContains(gen_resp, 'sb_client_id_12345678')
        self.assertContains(gen_resp, 'Super Admin Only')

        # Superuser can view panel, secrets are masked, and Test Connection works
        self.client.force_login(self.superuser)
        panel_resp = self.client.get(reverse('dashboard:paypal_integrations'))
        self.assertEqual(panel_resp.status_code, 200)
        self.assertNotContains(panel_resp, 'sb_secret_value_998877')
        self.assertNotContains(panel_resp, 'sb_client_id_12345678')
        self.assertContains(panel_resp, '8877')
        self.assertContains(panel_resp, 'https://api-m.sandbox.paypal.com')

        oauth_resp = _mock_http_response(200, {'access_token': 'TOK_SECRET_DO_NOT_EXPOSE', 'expires_in': 32000})
        wh_resp = _mock_http_response(200, {'id': 'WH-TEST-9900', 'url': 'https://example.org/donations/webhooks/paypal/'})
        with patch('donations.paypal.requests.post', return_value=oauth_resp), \
             patch('donations.paypal.requests.get', return_value=wh_resp):
            test_resp = self.client.post(
                reverse('dashboard:test_paypal_connection'),
                HTTP_X_REQUESTED_WITH='XMLHttpRequest',
            )
        self.assertEqual(test_resp.status_code, 200)
        body = test_resp.json()
        self.assertTrue(body['ok'])
        self.assertNotIn('sb_secret_value_998877', test_resp.content.decode('utf-8'))
        self.assertNotIn('TOK_SECRET_DO_NOT_EXPOSE', test_resp.content.decode('utf-8'))
        self.assertTrue(AuditLog.objects.filter(action='PAYPAL_CONNECTION_TESTED').exists())

    def test_paypal_rejects_kes_and_never_stores_card_fields(self):
        # Verify Donation model contains zero card PAN/CVV/expiry fields
        field_names = {f.name for f in Donation._meta.get_fields()}
        for forbidden in ('card_number', 'card_cvv', 'cvv', 'pan', 'card_expiry'):
            self.assertNotIn(forbidden, field_names)

        resp = self.client.post(
            reverse('donations:paypal_create_order'),
            data=json.dumps({
                'donor_name': 'KES Donor',
                'donor_email': 'kes@test.org',
                'donor_country': 'Kenya',
                'amount': '500',
                'currency': 'KES',
                'frequency': 'one_time',
            }),
            content_type='application/json',
        )
        self.assertEqual(resp.status_code, 400)
        data = resp.json()
        self.assertFalse(data['ok'])
        self.assertIn('KES', data['message'])

    def test_paypal_orders_v2_success_usd_and_eur_receipt_email_my_donations(self):
        self.client.force_login(self.donor_user)

        oauth_resp = _mock_http_response(200, {'access_token': 'tok_live_1', 'expires_in': 32000})
        create_resp = _mock_http_response(201, {
            'id': 'PP-ORDER-EUR-001',
            'status': 'CREATED',
            'links': [{'rel': 'approve', 'href': 'https://www.sandbox.paypal.com/checkoutnow?token=PP-ORDER-EUR-001'}],
        })

        with patch('donations.paypal.requests.post', side_effect=[oauth_resp, create_resp]):
            c_res = self.client.post(
                reverse('donations:paypal_create_order'),
                data=json.dumps({
                    'donor_name': 'Alice Wanjiku',
                    'donor_email': 'donor@beaconsofhope.org',
                    'donor_country': 'Germany',
                    'amount': '50.00',
                    'currency': 'EUR',
                    'frequency': 'one_time',
                }),
                content_type='application/json',
            )
        self.assertEqual(c_res.status_code, 200)
        c_data = c_res.json()
        self.assertTrue(c_data['ok'])
        self.assertEqual(c_data['order_id'], 'PP-ORDER-EUR-001')

        donation = Donation.objects.get(transaction_reference=c_data['reference'])
        self.assertEqual(donation.status, Donation.STATUS_PENDING)
        self.assertEqual(donation.paypal_order_id, 'PP-ORDER-EUR-001')

        # Server captures order (browser sends spoofed status/amount which MUST be ignored)
        capture_resp = _mock_http_response(201, {
            'id': 'PP-ORDER-EUR-001',
            'status': 'COMPLETED',
            'payer': {'email_address': 'payer@example.de'},
            'purchase_units': [{
                'payments': {
                    'captures': [{
                        'id': 'CAP-EUR-9001',
                        'status': 'COMPLETED',
                        'amount': {'currency_code': 'EUR', 'value': '50.00'},
                    }]
                }
            }],
        })
        with patch('donations.paypal.requests.post', return_value=capture_resp):
            cap_res = self.client.post(
                reverse('donations:paypal_capture_order'),
                data=json.dumps({
                    'order_id': 'PP-ORDER-EUR-001',
                    'reference': donation.transaction_reference,
                    'status': 'COMPLETED',
                    'amount': '1.00',
                }),
                content_type='application/json',
            )

        self.assertEqual(cap_res.status_code, 200)
        cap_data = cap_res.json()
        self.assertTrue(cap_data['ok'])
        self.assertEqual(cap_data['code'], 'paid')
        self.assertEqual(cap_data['paypal_capture_id'], 'CAP-EUR-9001')

        donation.refresh_from_db()
        self.assertEqual(donation.status, Donation.STATUS_COMPLETED)
        self.assertEqual(donation.paypal_capture_id, 'CAP-EUR-9001')
        self.assertEqual(donation.paypal_payer_email, 'payer@example.de')
        self.assertTrue(donation.receipt_number.startswith('RCT-'))
        self.assertTrue(AuditLog.objects.filter(action='PAYPAL_PAYMENT_COMPLETED', target_id=donation.transaction_reference).exists())

        # Email receipt dispatched with PDF attachment
        donor_emails = [m for m in mail.outbox if 'donor@beaconsofhope.org' in m.to]
        self.assertGreaterEqual(len(donor_emails), 1)
        self.assertTrue(
            any(att[2] == 'application/pdf' for m in donor_emails for att in (m.attachments or [])),
            'Expected PDF receipt attachment on donor receipt email',
        )

        # Branded PDF receipt downloads cleanly
        pdf_resp = self.client.get(reverse('donations:receipt_pdf', kwargs={'reference': donation.transaction_reference}))
        self.assertEqual(pdf_resp.status_code, 200)
        self.assertEqual(pdf_resp['Content-Type'], 'application/pdf')
        self.assertTrue(pdf_resp.content.startswith(b'%PDF'))

        # Visible in My Donations with EUR total and PayPal Capture ID
        my_resp = self.client.get(reverse('accounts:my_donations'))
        self.assertEqual(my_resp.status_code, 200)
        self.assertContains(my_resp, 'EUR 50.00')
        self.assertContains(my_resp, 'CAP-EUR-9001')

    def test_paypal_cancel_flow_marks_failed_and_never_paid(self):
        donation = Donation.objects.create(
            donor_name='Cancel Tester',
            donor_email='cancel@test.org',
            amount=Decimal('25.00'),
            currency=Donation.USD,
            payment_method=Donation.PAYPAL,
            status=Donation.STATUS_PENDING,
            paypal_order_id='PP-ORD-CANCEL-1',
            gateway_session_id='PP-ORD-CANCEL-1',
        )
        res = self.client.post(
            reverse('donations:paypal_cancel_order'),
            data=json.dumps({'order_id': 'PP-ORD-CANCEL-1', 'reference': donation.transaction_reference}),
            content_type='application/json',
        )
        self.assertEqual(res.status_code, 200)
        donation.refresh_from_db()
        self.assertEqual(donation.status, Donation.STATUS_FAILED)
        self.assertIsNone(donation.receipt_number)
        self.assertIn('cancelled', donation.failure_reason.lower())
        self.assertTrue(AuditLog.objects.filter(action='PAYPAL_ORDER_CANCELLED', target_id=donation.transaction_reference).exists())

    @override_settings(DEBUG=True)
    def test_paypal_denied_capture_hides_technical_detail_from_donors_but_shows_admins(self):
        donation = Donation.objects.create(
            donor_name='Declined Donor',
            donor_email='declined@test.org',
            amount=Decimal('40.00'),
            currency=Donation.USD,
            payment_method=Donation.PAYPAL,
            status=Donation.STATUS_PENDING,
            paypal_order_id='PP-ORD-DENIED-1',
            gateway_session_id='PP-ORD-DENIED-1',
        )
        oauth_resp = _mock_http_response(200, {'access_token': 'tok_1', 'expires_in': 32000})
        denied_resp = _mock_http_response(422, {
            'name': 'UNPROCESSABLE_ENTITY',
            'details': [{'issue': 'INSTRUMENT_DECLINED', 'description': 'Internal bank decline 51'}],
        })

        # Public donor call: detail MUST be empty string even with DEBUG=True
        with patch('donations.paypal.requests.post', side_effect=[oauth_resp, denied_resp]):
            res_public = self.client.post(
                reverse('donations:paypal_capture_order'),
                data=json.dumps({'order_id': 'PP-ORD-DENIED-1'}),
                content_type='application/json',
            )
        self.assertEqual(res_public.status_code, 400)
        pub_data = res_public.json()
        self.assertFalse(pub_data['ok'])
        self.assertEqual(pub_data['detail'], '')
        self.assertNotIn('Internal bank decline', pub_data['message'])

        donation.refresh_from_db()
        self.assertEqual(donation.status, Donation.STATUS_FAILED)
        self.assertIsNone(donation.receipt_number)

        # Admin call on a fresh declined order: technical detail IS included for admins
        d2 = Donation.objects.create(
            donor_name='Declined Donor 2',
            donor_email='declined2@test.org',
            amount=Decimal('40.00'),
            currency=Donation.USD,
            payment_method=Donation.PAYPAL,
            status=Donation.STATUS_PENDING,
            paypal_order_id='PP-ORD-DENIED-2',
            gateway_session_id='PP-ORD-DENIED-2',
        )
        self.client.force_login(self.staff_admin)
        with patch('donations.paypal.requests.post', return_value=denied_resp):
            res_admin = self.client.post(
                reverse('donations:paypal_capture_order'),
                data=json.dumps({'order_id': 'PP-ORD-DENIED-2'}),
                content_type='application/json',
            )
        self.assertEqual(res_admin.status_code, 400)
        self.assertIn('INSTRUMENT_DECLINED', res_admin.json()['detail'])

    def test_paypal_wrong_amount_and_wrong_currency_rejected_on_capture_and_webhook(self):
        # 1. Wrong amount on capture
        d_amt = Donation.objects.create(
            donor_name='Tamper Amount',
            donor_email='tamper1@test.org',
            amount=Decimal('100.00'),
            currency=Donation.USD,
            payment_method=Donation.PAYPAL,
            status=Donation.STATUS_PENDING,
            paypal_order_id='PP-ORD-BADAMT',
            gateway_session_id='PP-ORD-BADAMT',
        )
        oauth_resp = _mock_http_response(200, {'access_token': 'tok_1', 'expires_in': 32000})
        bad_amt_resp = _mock_http_response(201, {
            'id': 'PP-ORD-BADAMT',
            'status': 'COMPLETED',
            'purchase_units': [{'payments': {'captures': [{
                'id': 'CAP-BADAMT', 'status': 'COMPLETED',
                'amount': {'currency_code': 'USD', 'value': '1.00'},
            }]}}],
        })
        with patch('donations.paypal.requests.post', side_effect=[oauth_resp, bad_amt_resp]):
            r1 = self.client.post(
                reverse('donations:paypal_capture_order'),
                data=json.dumps({'order_id': 'PP-ORD-BADAMT'}),
                content_type='application/json',
            )
        self.assertEqual(r1.status_code, 400)
        self.assertEqual(r1.json()['code'], 'amount_mismatch')
        d_amt.refresh_from_db()
        self.assertEqual(d_amt.status, Donation.STATUS_FAILED)
        self.assertIsNone(d_amt.receipt_number)
        self.assertTrue(AuditLog.objects.filter(action='PAYPAL_AMOUNT_MISMATCH', target_id=d_amt.transaction_reference).exists())

        # 2. Wrong currency on verified webhook
        d_curr = Donation.objects.create(
            donor_name='Tamper Currency',
            donor_email='tamper2@test.org',
            amount=Decimal('50.00'),
            currency=Donation.USD,
            payment_method=Donation.PAYPAL,
            status=Donation.STATUS_PENDING,
            paypal_order_id='PP-ORD-BADCURR',
        )
        wh_payload = {
            'id': 'WH-EVT-BADCURR-1',
            'event_type': 'PAYMENT.CAPTURE.COMPLETED',
            'resource': {
                'id': 'CAP-BADCURR',
                'status': 'COMPLETED',
                'custom_id': d_curr.transaction_reference,
                'amount': {'currency_code': 'EUR', 'value': '50.00'},
            },
        }
        with patch('donations.gateways.verify_paypal_webhook_signature', return_value=True):
            r2 = self.client.post(
                reverse('donations:paypal_webhook'),
                data=json.dumps(wh_payload),
                content_type='application/json',
            )
        self.assertEqual(r2.status_code, 400)
        d_curr.refresh_from_db()
        self.assertEqual(d_curr.status, Donation.STATUS_FAILED)
        self.assertIsNone(d_curr.receipt_number)

    def test_paypal_duplicate_webhook_is_idempotent(self):
        d = Donation.objects.create(
            donor_name='Idempotent Donor',
            donor_email='idem@test.org',
            amount=Decimal('30.00'),
            currency=Donation.USD,
            payment_method=Donation.PAYPAL,
            status=Donation.STATUS_PENDING,
            paypal_order_id='PP-ORD-IDEM-1',
        )
        payload = {
            'id': 'WH-EVT-DUP-001',
            'event_type': 'PAYMENT.CAPTURE.COMPLETED',
            'resource': {
                'id': 'CAP-IDEM-001',
                'status': 'COMPLETED',
                'custom_id': d.transaction_reference,
                'amount': {'currency_code': 'USD', 'value': '30.00'},
            },
        }
        with patch('donations.gateways.verify_paypal_webhook_signature', return_value=True):
            first = self.client.post(reverse('donations:paypal_webhook'), data=json.dumps(payload), content_type='application/json')
            self.assertEqual(first.status_code, 200)
            d.refresh_from_db()
            first_receipt = d.receipt_number
            emails_after_first = len(mail.outbox)

            second = self.client.post(reverse('donations:paypal_webhook'), data=json.dumps(payload), content_type='application/json')
            self.assertEqual(second.status_code, 200)
            self.assertIn('idempotent', second.json()['detail'].lower())

        d.refresh_from_db()
        self.assertEqual(d.status, Donation.STATUS_COMPLETED)
        self.assertEqual(d.receipt_number, first_receipt)
        self.assertEqual(len(mail.outbox), emails_after_first)

    def test_paypal_forged_webhook_rejected_with_403_and_logged(self):
        d = Donation.objects.create(
            donor_name='Victim Donor',
            donor_email='victim@test.org',
            amount=Decimal('60.00'),
            currency=Donation.USD,
            payment_method=Donation.PAYPAL,
            status=Donation.STATUS_PENDING,
            paypal_order_id='PP-ORD-FORGE-1',
        )
        payload = {
            'id': 'WH-EVT-FORGED-1',
            'event_type': 'PAYMENT.CAPTURE.COMPLETED',
            'resource': {
                'id': 'CAP-FAKE',
                'custom_id': d.transaction_reference,
                'amount': {'currency_code': 'USD', 'value': '60.00'},
            },
        }

        # 1. Missing headers -> 403
        r_missing = self.client.post(
            reverse('donations:paypal_webhook'),
            data=json.dumps(payload),
            content_type='application/json',
        )
        self.assertEqual(r_missing.status_code, 403)

        # 2. Untrusted cert_url host -> 403 without trusting attacker cert
        r_evil_cert = self.client.post(
            reverse('donations:paypal_webhook'),
            data=json.dumps(payload),
            content_type='application/json',
            **self._valid_pp_headers(cert_url='https://evil.attacker.com/fake-cert.pem'),
        )
        self.assertEqual(r_evil_cert.status_code, 403)

        # 3. PayPal verify API returns FAILURE -> 403
        oauth_resp = _mock_http_response(200, {'access_token': 'tok_1', 'expires_in': 32000})
        verify_fail = _mock_http_response(200, {'verification_status': 'FAILURE'})
        with patch('donations.paypal.requests.post', side_effect=[oauth_resp, verify_fail]):
            r_fail = self.client.post(
                reverse('donations:paypal_webhook'),
                data=json.dumps(payload),
                content_type='application/json',
                **self._valid_pp_headers(),
            )
        self.assertEqual(r_fail.status_code, 403)

        d.refresh_from_db()
        self.assertEqual(d.status, Donation.STATUS_PENDING)
        self.assertIsNone(d.receipt_number)
        self.assertTrue(PaymentWebhookLog.objects.filter(provider='paypal', verified=False).exists())
        self.assertTrue(AuditLog.objects.filter(action='PAYPAL_WEBHOOK_FORGED').exists())

    def test_paypal_webhook_denied_and_refunded_events(self):
        # Denied webhook
        d_pend = Donation.objects.create(
            donor_name='Denied Webhook Donor',
            donor_email='dw@test.org',
            amount=Decimal('20.00'),
            currency=Donation.USD,
            payment_method=Donation.PAYPAL,
            status=Donation.STATUS_PENDING,
            paypal_order_id='PP-ORD-WHDENIED',
        )
        with patch('donations.gateways.verify_paypal_webhook_signature', return_value=True):
            r_den = self.client.post(
                reverse('donations:paypal_webhook'),
                data=json.dumps({
                    'id': 'WH-EVT-DEN-1',
                    'event_type': 'PAYMENT.CAPTURE.DENIED',
                    'resource': {'id': 'CAP-DEN-1', 'custom_id': d_pend.transaction_reference},
                }),
                content_type='application/json',
            )
        self.assertEqual(r_den.status_code, 200)
        d_pend.refresh_from_db()
        self.assertEqual(d_pend.status, Donation.STATUS_FAILED)

        # Refunded webhook
        d_paid = Donation.objects.create(
            user=self.donor_user,
            donor_name='Refunded Donor',
            donor_email='donor@beaconsofhope.org',
            amount=Decimal('45.00'),
            currency=Donation.USD,
            payment_method=Donation.PAYPAL,
            status=Donation.STATUS_COMPLETED,
            paypal_order_id='PP-ORD-REF-1',
            paypal_capture_id='CAP-REF-1',
        )
        with patch('donations.gateways.verify_paypal_webhook_signature', return_value=True):
            r_ref = self.client.post(
                reverse('donations:paypal_webhook'),
                data=json.dumps({
                    'id': 'WH-EVT-REF-1',
                    'event_type': 'PAYMENT.CAPTURE.REFUNDED',
                    'resource': {
                        'id': 'REFUND-123',
                        'links': [{'rel': 'up', 'href': 'https://api-m.sandbox.paypal.com/v2/payments/captures/CAP-REF-1'}],
                    },
                }),
                content_type='application/json',
            )
        self.assertEqual(r_ref.status_code, 200)
        d_paid.refresh_from_db()
        self.assertEqual(d_paid.status, Donation.STATUS_REFUNDED)
        self.assertTrue(AuditLog.objects.filter(action='PAYPAL_PAYMENT_REFUNDED', target_id=d_paid.transaction_reference).exists())

        self.client.force_login(self.donor_user)
        my_resp = self.client.get(reverse('accounts:my_donations') + '?status=refunded')
        self.assertEqual(my_resp.status_code, 200)
        self.assertContains(my_resp, 'Refunded')

    def test_pending_order_fallback_recheck_auto_captures_approved_order(self):
        from donations.tasks import poll_pending_paypal_orders

        d = Donation.objects.create(
            donor_name='Fallback Donor',
            donor_email='fallback@test.org',
            amount=Decimal('35.00'),
            currency=Donation.USD,
            payment_method=Donation.PAYPAL,
            status=Donation.STATUS_PENDING,
            paypal_order_id='PP-ORD-FALLBACK-1',
            gateway_session_id='PP-ORD-FALLBACK-1',
        )
        # Age order > 60s so periodic task picks it up
        Donation.objects.filter(pk=d.pk).update(created_at=timezone.now() - timedelta(minutes=3))

        oauth_resp = _mock_http_response(200, {'access_token': 'tok_fb', 'expires_in': 32000})
        order_get_resp = _mock_http_response(200, {'id': 'PP-ORD-FALLBACK-1', 'status': 'APPROVED'})
        capture_post_resp = _mock_http_response(201, {
            'id': 'PP-ORD-FALLBACK-1',
            'status': 'COMPLETED',
            'purchase_units': [{'payments': {'captures': [{
                'id': 'CAP-FALLBACK-1', 'status': 'COMPLETED',
                'amount': {'currency_code': 'USD', 'value': '35.00'},
            }]}}],
        })

        with patch('donations.paypal.requests.post', side_effect=[oauth_resp, capture_post_resp]), \
             patch('donations.paypal.requests.get', return_value=order_get_resp):
            result = poll_pending_paypal_orders()

        self.assertEqual(result['checked'], 1)
        self.assertEqual(result['completed'], 1)
        d.refresh_from_db()
        self.assertEqual(d.status, Donation.STATUS_COMPLETED)
        self.assertEqual(d.paypal_capture_id, 'CAP-FALLBACK-1')
        self.assertTrue(d.receipt_number.startswith('RCT-'))

    def test_monthly_paypal_subscription_lifecycle_and_my_donations_cancel_sync(self):
        self.client.force_login(self.donor_user)

        oauth_resp = _mock_http_response(200, {'access_token': 'tok_sub', 'expires_in': 32000})
        prod_resp = _mock_http_response(201, {'id': 'PROD-BOHN-1'})
        plan_resp = _mock_http_response(201, {'id': 'P-BOHN-USD-25'})
        sub_resp = _mock_http_response(201, {
            'id': 'I-SUB-BOHN-001',
            'status': 'APPROVAL_PENDING',
            'links': [{'rel': 'approve', 'href': 'https://www.sandbox.paypal.com/webapps/billing/subscriptions?ba_token=BA-1'}],
        })

        with patch('donations.paypal.requests.post', side_effect=[oauth_resp, prod_resp, plan_resp, sub_resp]):
            s_res = self.client.post(
                reverse('donations:paypal_create_subscription'),
                data=json.dumps({
                    'donor_name': 'Alice Wanjiku',
                    'donor_email': 'donor@beaconsofhope.org',
                    'donor_country': 'United States',
                    'amount': '25.00',
                    'currency': 'USD',
                    'frequency': 'monthly',
                }),
                content_type='application/json',
            )
        self.assertEqual(s_res.status_code, 200)
        s_data = s_res.json()
        self.assertTrue(s_data['ok'])
        self.assertEqual(s_data['subscription_id'], 'I-SUB-BOHN-001')

        plan = RecurringDonationPlan.objects.get(paypal_subscription_id='I-SUB-BOHN-001')
        self.assertEqual(plan.paypal_plan_id, 'P-BOHN-USD-25')

        # Activate subscription via server-side lookup
        sub_get_resp = _mock_http_response(200, {
            'id': 'I-SUB-BOHN-001',
            'status': 'ACTIVE',
            'billing_info': {
                'last_payment': {'amount': {'currency_code': 'USD', 'value': '25.00'}},
            },
        })
        with patch('donations.paypal.requests.get', return_value=sub_get_resp):
            act_res = self.client.post(
                reverse('donations:paypal_activate_subscription'),
                data=json.dumps({'subscription_id': 'I-SUB-BOHN-001'}),
                content_type='application/json',
            )
        self.assertEqual(act_res.status_code, 200)
        self.assertEqual(act_res.json()['code'], 'paid')
        plan.refresh_from_db()
        self.assertEqual(plan.status, RecurringDonationPlan.STATUS_ACTIVE)

        # Monthly renewal via PAYMENT.SALE.COMPLETED webhook creates next completed Donation
        sale_wh = {
            'id': 'WH-SALE-RENEWAL-1',
            'event_type': 'PAYMENT.SALE.COMPLETED',
            'resource': {
                'id': 'SALE-MONTH-2',
                'billing_agreement_id': 'I-SUB-BOHN-001',
                'amount': {'total': '25.00', 'currency': 'USD'},
            },
        }
        with patch('donations.gateways.verify_paypal_webhook_signature', return_value=True):
            wh_res = self.client.post(
                reverse('donations:paypal_webhook'),
                data=json.dumps(sale_wh),
                content_type='application/json',
            )
        self.assertEqual(wh_res.status_code, 200)
        self.assertTrue(Donation.objects.filter(paypal_capture_id='SALE-MONTH-2', status=Donation.STATUS_COMPLETED).exists())

        # Donor cancels subscription in My Donations -> synced to PayPal /cancel endpoint
        cancel_api_resp = _mock_http_response(204, text='')
        with patch('donations.paypal.requests.post', return_value=cancel_api_resp) as mock_cancel:
            c_res = self.client.post(
                reverse('accounts:my_recurring_plan_action', kwargs={'plan_id': plan.id}),
                {'action': 'cancel'},
            )
        self.assertEqual(c_res.status_code, 302)
        plan.refresh_from_db()
        self.assertEqual(plan.status, RecurringDonationPlan.STATUS_CANCELLED)
        self.assertTrue(any('/v1/billing/subscriptions/I-SUB-BOHN-001/cancel' in str(c) for c in mock_cancel.call_args_list))

