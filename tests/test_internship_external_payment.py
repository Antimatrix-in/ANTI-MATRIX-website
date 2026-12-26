import base64
import hashlib
import hmac
import json
import unittest
from datetime import datetime, timedelta, timezone
from unittest.mock import MagicMock, patch

from app import create_app
from models import InternshipExternalPayment, db
from services.cashfree_service import CashfreeService


class InternshipExternalPaymentTestCase(unittest.TestCase):
    """
    Tests for https://antimatrix.co.in/payment/internship Cashfree checkout,
    server-side verification, signed webhook handling, portal confirmation, and reconciliation.
    """

    def setUp(self):
        self.app = create_app('testing')
        self.app.config.update({
            'TESTING': True,
            'WTF_CSRF_ENABLED': False,
            'CASHFREE_ENV': 'sandbox',
            'CASHFREE_ENVIRONMENT': 'sandbox',
            'CASHFREE_APP_ID': 'TEST_CF_APP_ID',
            'CASHFREE_SECRET_KEY': 'TEST_CF_SECRET_KEY',
            'INTERNSHIP_CASHFREE_ENV': 'sandbox',
            'INTERNSHIP_CASHFREE_APP_ID': 'TEST_CF_APP_ID',
            'INTERNSHIP_CASHFREE_SECRET_KEY': 'TEST_CF_SECRET_KEY',
            'INTERNSHIP_PORTAL_URL': 'https://intern.antimatrix.co.in',
            'EXTERNAL_PAYMENT_SECRET': 'SHARED_EXT_SECRET_TEST_123',
            'COMPLETION_FEE_1_MONTH': 1.0,
            'COMPLETION_FEE_3_MONTH': 1.0,
            'APP_URL': 'https://antimatrix.co.in',
        })
        self.client = self.app.test_client()
        self.ctx = self.app.app_context()
        self.ctx.push()
        db.create_all()
        InternshipExternalPayment.query.delete()
        db.session.commit()

    def tearDown(self):
        db.session.remove()
        self.ctx.pop()

    def _valid_handoff_response(self, token='tok_abc_123', ref='AM-HO-0001-TEST', duration=1):
        exp = (datetime.now(timezone.utc) + timedelta(minutes=10)).replace(tzinfo=None).isoformat()
        mock_resp = MagicMock()
        mock_resp.status_code = 200
        mock_resp.content = b'{"success":true}'
        mock_resp.json.return_value = {
            'success': True,
            'valid': True,
            'handoff': {
                'handoff_token': token,
                'reference_id': ref,
                'student_id': 77,
                'internship_id': 88,
                'student_uid': 'AM-TEST-001',
                'employee_id': 'AM-INT-TEST-001',
                'student_name': 'Test Intern',
                'student_email': 'test.completion@antimatrix.co.in',
                'internship_no': 'INT-2026-TEST',
                'plan_title': '1-Month Project Track',
                'duration_months': duration,
                'amount': 1.0,
                'currency': 'INR',
                'purpose': 'Anti-Matrix Completion Credential Verification',
                'expires_at': exp,
            }
        }
        return mock_resp

    def _sign_cf_webhook(self, ts: str, raw_body: bytes) -> str:
        secret = self.app.config['CASHFREE_SECRET_KEY']
        mac = hmac.new(secret.encode('utf-8'), ts.encode('utf-8') + raw_body, hashlib.sha256).digest()
        return base64.b64encode(mac).decode('utf-8')

    @patch('services.internship_payment_service.requests.get')
    def test_01_checkout_page_rejects_expired_or_invalid_handoff(self, mock_get):
        bad_resp = MagicMock()
        bad_resp.status_code = 410
        bad_resp.content = b'{"success":false,"error":"Payment handoff has expired."}'
        bad_resp.json.return_value = {'success': False, 'valid': False, 'error': 'Payment handoff has expired.'}
        mock_get.return_value = bad_resp

        resp = self.client.get('/payment/internship?token=expired_tok&ref=AM-HO-EXP')
        self.assertEqual(resp.status_code, 410)
        self.assertIn(b'Payment handoff has expired', resp.data)

    @patch('services.internship_payment_service.requests.post')
    @patch('services.internship_payment_service.requests.get')
    def test_02_create_order_uses_server_fee_and_notifies_portal(self, mock_get, mock_post):
        mock_get.return_value = self._valid_handoff_response()

        cf_order_resp = MagicMock()
        cf_order_resp.status_code = 200
        cf_order_resp.content = b'{"order_id":"AM_INT_88_123","payment_session_id":"session_live_xyz"}'
        cf_order_resp.json.return_value = {
            'order_id': 'AM_INT_88_123',
            'payment_session_id': 'session_live_xyz',
            'order_status': 'ACTIVE',
        }

        portal_reg_resp = MagicMock()
        portal_reg_resp.status_code = 200
        portal_reg_resp.content = b'{"success":true}'

        mock_post.side_effect = [cf_order_resp, portal_reg_resp]

        # Even if attacker sends bogus amount & student_id in body, server uses 1.00 & handoff student
        resp = self.client.post('/payment/internship/create-order', json={
            'token': 'tok_abc_123',
            'ref': 'AM-HO-0001-TEST',
            'amount': 9999,
            'student_id': 1,
        })
        self.assertEqual(resp.status_code, 200)
        data = resp.get_json()
        self.assertTrue(data['success'])
        self.assertEqual(data['amount'], 1.0)
        self.assertEqual(data['payment_session_id'], 'session_live_xyz')

        # Confirm Cashfree request payload had ₹1.00 INR
        cf_call_payload = json.loads(mock_post.call_args_list[0].kwargs['data'])
        self.assertEqual(cf_call_payload['order_amount'], 1.0)
        self.assertEqual(cf_call_payload['order_currency'], 'INR')
        self.assertIn('/payment/internship/return?order_id={order_id}', cf_call_payload['order_meta']['return_url'])

        # Confirm record persisted in local DB
        rec = InternshipExternalPayment.query.filter_by(reference_id='AM-HO-0001-TEST').first()
        self.assertIsNotNone(rec)
        self.assertEqual(rec.cashfree_order_id, 'AM_INT_88_123')
        self.assertEqual(rec.payment_status, 'pending')

    @patch('services.internship_payment_service.requests.post')
    @patch('services.cashfree_service.CashfreeService.verify_order_payment')
    def test_03_return_verifies_cashfree_confirms_portal_and_redirects_to_documents(self, mock_verify, mock_post):
        rec = InternshipExternalPayment(
            handoff_token='tok_ret_1',
            reference_id='AM-HO-RET-1',
            student_id=77,
            internship_id=88,
            student_name='Test Intern',
            student_email='test.completion@antimatrix.co.in',
            duration_months=1,
            amount=1.0,
            currency='INR',
            cashfree_order_id='AM_INT_RET_001',
            cashfree_payment_session_id='sess_1',
            payment_status='pending',
            portal_confirm_status='PENDING',
            order_created_at=datetime.now(timezone.utc).replace(tzinfo=None),
        )
        db.session.add(rec)
        db.session.commit()

        mock_verify.return_value = (True, 'SUCCESS', {
            'cf_payment_id': 'cf_tx_1001',
            'payment_status': 'SUCCESS',
            'payment_amount': 1.0,
            'payment_currency': 'INR',
        }, None)

        confirm_resp = MagicMock()
        confirm_resp.status_code = 200
        confirm_resp.content = b'{"success":true,"documents_unlocked":true}'
        confirm_resp.json.return_value = {'success': True, 'documents_unlocked': True}
        mock_post.return_value = confirm_resp

        resp = self.client.get('/payment/internship/return?order_id=AM_INT_RET_001&ref=AM-HO-RET-1')
        self.assertEqual(resp.status_code, 302)
        self.assertEqual(resp.location, 'https://intern.antimatrix.co.in/documents')

        # Verify HMAC signature attached to portal confirmation POST
        post_kwargs = mock_post.call_args.kwargs
        sig = post_kwargs['headers']['X-Signature']
        ts = post_kwargs['headers']['X-Timestamp']
        expected = base64.b64encode(
            hmac.new(b'SHARED_EXT_SECRET_TEST_123', f"{ts}.{post_kwargs['data']}".encode('utf-8'), hashlib.sha256).digest()
        ).decode('utf-8')
        self.assertEqual(sig, expected)

        refreshed = db.session.get(InternshipExternalPayment, rec.id)
        self.assertEqual(refreshed.payment_status, 'paid')
        self.assertEqual(refreshed.portal_confirm_status, 'CONFIRMED')

    @patch('services.internship_payment_service.requests.post')
    @patch('services.cashfree_service.CashfreeService.verify_order_payment')
    def test_04_failed_or_wrong_amount_does_not_confirm_portal(self, mock_verify, mock_post):
        rec = InternshipExternalPayment(
            handoff_token='tok_fail_1',
            reference_id='AM-HO-FAIL-1',
            student_id=77,
            internship_id=88,
            duration_months=1,
            amount=1.0,
            currency='INR',
            cashfree_order_id='AM_INT_FAIL_001',
            payment_status='pending',
        )
        db.session.add(rec)
        db.session.commit()

        mock_verify.return_value = (False, 'FAILED', {'payment_status': 'FAILED'}, 'Transaction failed by user')
        resp = self.client.get('/payment/internship/return?order_id=AM_INT_FAIL_001&ref=AM-HO-FAIL-1')
        self.assertEqual(resp.status_code, 200)
        self.assertIn(b'Payment Incomplete', resp.data)
        mock_post.assert_not_called()

        refreshed = db.session.get(InternshipExternalPayment, rec.id)
        self.assertEqual(refreshed.payment_status, 'failed')
        self.assertEqual(refreshed.portal_confirm_status, 'PENDING')

    @patch('services.internship_payment_service.requests.post')
    @patch('services.cashfree_service.CashfreeService.verify_order_payment')
    def test_05_webhook_signature_idempotency_and_reconciliation(self, mock_verify, mock_post):
        rec = InternshipExternalPayment(
            handoff_token='tok_wh_1',
            reference_id='AM-HO-WH-1',
            student_id=77,
            internship_id=88,
            duration_months=1,
            amount=1.0,
            currency='INR',
            cashfree_order_id='AM_INT_WH_001',
            payment_status='pending',
            portal_confirm_status='PENDING',
            order_created_at=datetime.now(timezone.utc).replace(tzinfo=None),
        )
        db.session.add(rec)
        db.session.commit()

        payload = {
            'data': {
                'order': {'order_id': 'AM_INT_WH_001', 'order_amount': 1.0, 'order_currency': 'INR'},
                'payment': {'cf_payment_id': 'cf_wh_555', 'payment_status': 'SUCCESS', 'payment_amount': 1.0, 'payment_currency': 'INR'},
            }
        }
        raw = json.dumps(payload).encode('utf-8')
        ts = '1760000000'

        # Invalid signature must be rejected 401
        bad = self.client.post('/payment/internship/webhook', data=raw, headers={
            'Content-Type': 'application/json',
            'x-webhook-timestamp': ts,
            'x-webhook-signature': 'invalid_sig',
        })
        self.assertEqual(bad.status_code, 401)

        # Valid signature, portal temporarily failing (503) -> payment MUST STILL be saved as paid!
        mock_verify.return_value = (True, 'SUCCESS', payload['data']['payment'], None)
        fail_confirm = MagicMock()
        fail_confirm.status_code = 503
        fail_confirm.content = b'{"error":"temporary outage"}'
        fail_confirm.json.return_value = {'error': 'temporary outage'}
        mock_post.return_value = fail_confirm

        valid_sig = self._sign_cf_webhook(ts, raw)
        ok1 = self.client.post('/payment/internship/webhook', data=raw, headers={
            'Content-Type': 'application/json',
            'x-webhook-timestamp': ts,
            'x-webhook-signature': valid_sig,
        })
        self.assertEqual(ok1.status_code, 200)

        mid_state = db.session.get(InternshipExternalPayment, rec.id)
        self.assertEqual(mid_state.payment_status, 'paid')
        self.assertEqual(mid_state.portal_confirm_status, 'FAILED')

        # Portal recovers -> reconcile endpoint confirms & succeeds idempotently
        ok_confirm = MagicMock()
        ok_confirm.status_code = 200
        ok_confirm.content = b'{"success":true}'
        ok_confirm.json.return_value = {'success': True}
        mock_post.return_value = ok_confirm

        recon = self.client.post('/payment/internship/reconcile', json={'order_id': 'AM_INT_WH_001'})
        self.assertEqual(recon.status_code, 200)
        self.assertTrue(recon.get_json()['confirmed'])

        final_state = db.session.get(InternshipExternalPayment, rec.id)
        self.assertEqual(final_state.portal_confirm_status, 'CONFIRMED')

        # Duplicate webhook returns already_processed
        dup = self.client.post('/payment/internship/webhook', data=raw, headers={
            'Content-Type': 'application/json',
            'x-webhook-timestamp': ts,
            'x-webhook-signature': valid_sig,
        })
        self.assertEqual(dup.status_code, 200)
        self.assertEqual(dup.get_json()['status'], 'already_processed')

    @patch('services.internship_payment_service.requests.get')
    def test_06_production_mode_rejects_sandbox_keys_and_ignores_sandbox_paid(self, mock_get):
        mock_get.return_value = self._valid_handoff_response(token='tok_prod_chk', ref='AM-HO-PROD-CHK')

        # 1. Production mode with TEST / cfsk_ma_test keys must fail closed (503)
        self.app.config.update({
            'INTERNSHIP_CASHFREE_ENV': 'production',
            'INTERNSHIP_CASHFREE_APP_ID': 'TEST11215325',
            'INTERNSHIP_CASHFREE_SECRET_KEY': 'cfsk_ma_test_dummy_key',
        })
        bad_page = self.client.get('/payment/internship?token=tok_prod_chk&ref=AM-HO-PROD-CHK')
        self.assertEqual(bad_page.status_code, 503)
        self.assertIn(b'Production Cashfree checkout cannot run with Sandbox credentials', bad_page.data)

        # 2. Configure valid production keys while keeping global corporate CASHFREE_ENV=sandbox untouched
        self.app.config.update({
            'INTERNSHIP_CASHFREE_ENV': 'production',
            'INTERNSHIP_CASHFREE_APP_ID': '1234567890abcdef',
            'INTERNSHIP_CASHFREE_SECRET_KEY': 'cfsk_ma_prod_live_secret_dummy',
        })
        # Prior sandbox paid record MUST NOT count as already paid in production
        sandbox_paid = InternshipExternalPayment.query.filter_by(reference_id='AM-HO-PROD-CHK').first()
        sandbox_paid.cashfree_order_id = 'AM_INT_SBX_OLD'
        sandbox_paid.cashfree_env = 'sandbox'
        sandbox_paid.payment_status = 'paid'
        sandbox_paid.portal_confirm_status = 'CONFIRMED'
        db.session.commit()

        page = self.client.get('/payment/internship?token=tok_prod_chk&ref=AM-HO-PROD-CHK')
        self.assertEqual(page.status_code, 200)
        self.assertIn(b'Pay ', page.data)
        self.assertNotIn(b'Cashfree Sandbox Mode Active', page.data)
        self.assertEqual(CashfreeService.get_config()['environment'], 'sandbox')
