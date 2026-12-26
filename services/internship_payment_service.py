import base64
import hashlib
import hmac
import json
import logging
import re
import time
import uuid
from datetime import datetime, timezone
from decimal import Decimal, ROUND_HALF_UP

import requests
from flask import current_app
from sqlalchemy import inspect, text

from models import db, InternshipExternalPayment
from services.cashfree_service import CashfreeService

logger = logging.getLogger('anti_matrix.internship_payment')

_TABLE_INITIALIZED = False


class InternshipPaymentService:
    """
    Handles the Anti-Matrix main-domain (antimatrix.co.in) Cashfree checkout,
    server-side verification, webhook processing, and signed server-to-server
    confirmation back to the Internship Portal (intern.antimatrix.co.in).
    """

    DEFAULT_RETURN_URL = 'https://intern.antimatrix.co.in/documents'
    SANDBOX_BASE_URL = 'https://sandbox.cashfree.com/pg'
    PRODUCTION_BASE_URL = 'https://api.cashfree.com/pg'

    @classmethod
    def ensure_table(cls):
        """Safely ensure internship_external_payments table and additive columns exist."""
        global _TABLE_INITIALIZED
        try:
            InternshipExternalPayment.__table__.create(bind=db.engine, checkfirst=True)
            insp = inspect(db.engine)
            if 'internship_external_payments' in insp.get_table_names():
                cols = {c['name'] for c in insp.get_columns('internship_external_payments')}
                with db.engine.connect() as conn:
                    if 'cashfree_env' not in cols:
                        conn.execute(text("ALTER TABLE internship_external_payments ADD COLUMN cashfree_env VARCHAR(20) DEFAULT 'sandbox' NOT NULL"))
                    float_type = "REAL" if db.engine.dialect.name == 'sqlite' else "DOUBLE PRECISION"
                    if 'base_amount' not in cols:
                        conn.execute(text(f"ALTER TABLE internship_external_payments ADD COLUMN base_amount {float_type}"))
                    if 'gst_rate' not in cols:
                        conn.execute(text(f"ALTER TABLE internship_external_payments ADD COLUMN gst_rate {float_type}"))
                    if 'gst_amount' not in cols:
                        conn.execute(text(f"ALTER TABLE internship_external_payments ADD COLUMN gst_amount {float_type}"))
                    conn.commit()
            _TABLE_INITIALIZED = True
        except Exception as e:
            logger.warning(f"Table ensure notice for internship_external_payments: {e}")

    @classmethod
    def get_cashfree_config(cls) -> dict:
        """
        Resolves Cashfree configuration strictly for the Internship Completion checkout flow.
        Supports isolated INTERNSHIP_CASHFREE_* credentials so corporate application flows stay untouched.
        """
        base_cfg = CashfreeService.get_config()
        raw_env = (current_app.config.get('INTERNSHIP_CASHFREE_ENV') or base_cfg.get('environment') or 'sandbox').strip().lower()
        if raw_env == 'prod':
            env = 'production'
        elif raw_env == 'test':
            env = 'test'
        elif raw_env == 'production':
            env = 'production'
        else:
            env = 'sandbox'

        client_id = (current_app.config.get('INTERNSHIP_CASHFREE_APP_ID') or '').strip()
        client_secret = (current_app.config.get('INTERNSHIP_CASHFREE_SECRET_KEY') or '').strip()
        if not client_id:
            client_id = (base_cfg.get('client_id') or '').strip()
        if not client_secret:
            client_secret = (base_cfg.get('client_secret') or '').strip()
        api_version = (current_app.config.get('INTERNSHIP_CASHFREE_API_VERSION') or base_cfg.get('api_version') or '2025-01-01').strip()

        base_url = cls.PRODUCTION_BASE_URL if env == 'production' else cls.SANDBOX_BASE_URL
        return {
            'environment': env,
            'client_id': client_id,
            'client_secret': client_secret,
            'api_version': api_version,
            'base_url': base_url,
            'is_isolated': (
                env != base_cfg.get('environment')
                or client_id != base_cfg.get('client_id')
                or client_secret != base_cfg.get('client_secret')
            ),
        }

    @classmethod
    def validate_cashfree_credentials(cls, cfg: dict):
        env = cfg.get('environment', 'sandbox')
        cid = (cfg.get('client_id') or '').strip()
        csec = (cfg.get('client_secret') or '').strip()
        if env == 'test':
            return True, None
        if not cid or not csec or cid.startswith('your_') or csec.startswith('your_'):
            return False, f"Cashfree {env} credentials are not configured on antimatrix.co.in."
        if env == 'production':
            if cid.upper().startswith('TEST') or 'cfsk_ma_test' in csec.lower():
                return False, (
                    "Production Cashfree checkout cannot run with Sandbox credentials "
                    "(detected TEST / cfsk_ma_test key). Please configure live production "
                    "INTERNSHIP_CASHFREE_APP_ID and INTERNSHIP_CASHFREE_SECRET_KEY."
                )
        return True, None

    @classmethod
    def get_cashfree_headers(cls, cfg: dict) -> dict:
        return {
            'x-client-id': cfg['client_id'],
            'x-client-secret': cfg['client_secret'],
            'x-api-version': cfg['api_version'],
            'Content-Type': 'application/json',
        }

    @classmethod
    def verify_webhook_signature(cls, signature: str, timestamp: str, raw_body: bytes) -> bool:
        if not signature or not timestamp:
            return False
        cfg = cls.get_cashfree_config()
        client_secret = cfg.get('client_secret') or ''
        if not client_secret:
            return False
        try:
            message = timestamp.encode('utf-8') + raw_body
            digest = hmac.new(client_secret.encode('utf-8'), message, hashlib.sha256).digest()
            computed_sig = base64.b64encode(digest).decode('utf-8')
            return hmac.compare_digest(computed_sig, signature)
        except Exception:
            return False

    @classmethod
    def handles_order(cls, order_id: str) -> bool:
        if not order_id:
            return False
        if str(order_id).startswith('AM_INT_'):
            return True
        cls.ensure_table()
        return InternshipExternalPayment.query.filter_by(cashfree_order_id=order_id).first() is not None

    @classmethod
    def get_portal_base_url(cls) -> str:
        return (current_app.config.get('INTERNSHIP_PORTAL_URL') or 'https://intern.antimatrix.co.in').rstrip('/')

    @classmethod
    def get_allowlisted_return_url(cls, candidate_url=None) -> str:
        portal_docs = f"{cls.get_portal_base_url()}/documents"
        allowlist = set(current_app.config.get('INTERNSHIP_RETURN_ALLOWLIST') or [])
        allowlist.add(portal_docs)
        allowlist.add(f"{cls.get_portal_base_url()}/payment/return")
        if candidate_url and str(candidate_url).strip() in allowlist:
            return str(candidate_url).strip()
        return portal_docs

    @classmethod
    def get_authoritative_pricing(cls, duration_months) -> dict:
        """
        Calculates exact server-side Base Fee + 18% GST + Total Payable using Decimal paise arithmetic.
        1 Month: ₹199.00 + ₹35.82 = ₹234.82 (23482 paise)
        3 Months: ₹499.00 + ₹89.82 = ₹588.82 (58882 paise)
        """
        try:
            months = int(duration_months or 1)
        except Exception:
            months = 1
        if months >= 3:
            months = 3
            raw_base = current_app.config.get('COMPLETION_FEE_3_MONTH', 499.00)
        else:
            months = 1
            raw_base = current_app.config.get('COMPLETION_FEE_1_MONTH', 199.00)

        raw_gst = current_app.config.get('COMPLETION_GST_PERCENT', 18.00)
        base_dec = Decimal(str(raw_base)).quantize(Decimal('0.01'), rounding=ROUND_HALF_UP)
        gst_pct_dec = Decimal(str(raw_gst)).quantize(Decimal('0.01'), rounding=ROUND_HALF_UP)
        gst_dec = (base_dec * gst_pct_dec / Decimal('100')).quantize(Decimal('0.01'), rounding=ROUND_HALF_UP)
        total_dec = (base_dec + gst_dec).quantize(Decimal('0.01'), rounding=ROUND_HALF_UP)
        paise = int((total_dec * Decimal('100')).to_integral_value(rounding=ROUND_HALF_UP))

        return {
            'duration_months': months,
            'base_amount': float(base_dec),
            'gst_rate': float(gst_pct_dec),
            'gst_amount': float(gst_dec),
            'total_amount': float(total_dec),
            'amount_paise': paise,
            'formatted_base': f"₹{base_dec:.2f}",
            'formatted_gst': f"₹{gst_dec:.2f}",
            'formatted_total': f"₹{total_dec:.2f}",
            'document_scope_label': (
                'Internship Completion Certificate & Experience Letter'
                if months >= 3
                else 'Internship Completion Certificate'
            ),
        }

    @classmethod
    def get_authoritative_fee(cls, duration_months) -> float:
        return float(cls.get_authoritative_pricing(duration_months)['total_amount'])

    @classmethod
    def get_canonical_base_url(cls, request_host_url=None) -> str:
        app_url = (current_app.config.get('APP_URL') or '').strip().rstrip('/')
        if app_url and 'localhost' not in app_url.lower() and '127.0.0.1' not in app_url:
            return app_url
        if request_host_url:
            base = str(request_host_url).rstrip('/')
            if 'antimatrix.co.in' in base.lower() and base.startswith('http://'):
                base = base.replace('http://', 'https://', 1)
            return base
        return 'https://antimatrix.co.in'

    @classmethod
    def _sign_payload(cls, payload_dict: dict):
        secret = (current_app.config.get('EXTERNAL_PAYMENT_SECRET') or '').strip()
        timestamp = str(int(time.time()))
        raw_body = json.dumps(payload_dict, separators=(',', ':'))
        to_sign = f"{timestamp}.".encode('utf-8') + raw_body.encode('utf-8')
        sig_bytes = hmac.new(secret.encode('utf-8'), to_sign, hashlib.sha256).digest()
        sig_b64 = base64.b64encode(sig_bytes).decode('utf-8')
        return raw_body, {
            'Content-Type': 'application/json',
            'X-Signature': sig_b64,
            'X-Timestamp': timestamp,
        }

    @classmethod
    def _parse_iso_dt(cls, value):
        if not value:
            return None
        try:
            dt = datetime.fromisoformat(str(value).replace('Z', '+00:00'))
            if dt.tzinfo is not None:
                dt = dt.astimezone(timezone.utc).replace(tzinfo=None)
            return dt
        except Exception:
            return None

    @classmethod
    def fetch_and_prepare_handoff(cls, token: str, ref: str = None):
        """
        Loads handoff details either from an existing local active/paid record
        or by validating the token server-to-server against intern.antimatrix.co.in.
        """
        cls.ensure_table()
        token_clean = (token or '').strip()
        ref_clean = (ref or '').strip()

        if not token_clean and not ref_clean:
            return {'success': False, 'error': 'Missing payment handoff token.', 'status_code': 400}

        # Check existing local record first (handles page refresh, return, or already-paid cases)
        existing = None
        if ref_clean:
            existing = InternshipExternalPayment.query.filter_by(reference_id=ref_clean).first()
        if not existing and token_clean:
            existing = InternshipExternalPayment.query.filter_by(handoff_token=token_clean).first()

        cfg_now = cls.get_cashfree_config()
        if existing and existing.payment_status == 'paid':
            existing_env = (existing.cashfree_env or 'sandbox').lower()
            if cfg_now['environment'] == 'production' and existing_env != 'production':
                logger.warning(
                    f"Ignoring prior non-production ({existing_env}) paid record {existing.reference_id} "
                    "while production payment mode is active."
                )
            else:
                if existing.portal_confirm_status != 'CONFIRMED':
                    cls.confirm_with_portal(existing)
                return {
                    'success': True,
                    'already_paid': True,
                    'record': existing,
                    'redirect_url': cls.get_allowlisted_return_url(),
                }

        # Validate handoff with Internship Portal server-to-server API
        if token_clean:
            portal_url = f"{cls.get_portal_base_url()}/api/external-payment/handoff/{token_clean}"
            try:
                resp = requests.get(portal_url, timeout=10)
                data = resp.json() if resp.content else {}
            except Exception as exc:
                logger.error(f"Error contacting Internship Portal handoff API: {type(exc).__name__}")
                if existing and existing.cashfree_order_id:
                    return {'success': True, 'already_paid': False, 'record': existing}
                return {
                    'success': False,
                    'error': 'Unable to verify your internship claim session with the Internship Portal. Please retry in a moment.',
                    'status_code': 502,
                }

            if resp.status_code != 200 or not data.get('success') or not data.get('valid'):
                # If an order was already created for this local record before expiry, keep record accessible for verification
                if existing and existing.cashfree_order_id:
                    return {'success': True, 'already_paid': False, 'record': existing}
                err_msg = data.get('error') or 'Invalid, expired, or already used certificate claim session.'
                return {
                    'success': False,
                    'error': err_msg,
                    'status_code': resp.status_code if resp.status_code in (400, 404, 410) else 400,
                }

            handoff = data.get('handoff') or {}
            ref_id = (handoff.get('reference_id') or ref_clean).strip()
            duration_months = int(handoff.get('duration_months') or 1)
            pricing = cls.get_authoritative_pricing(duration_months)
            expected_fee = pricing['total_amount']
            handoff_amount = float(handoff.get('amount') or 0.0)
            handoff_currency = str(handoff.get('currency') or 'INR').upper()

            if handoff_currency != 'INR':
                return {'success': False, 'error': 'Unsupported currency for completion payment.', 'status_code': 400}
            if abs(handoff_amount - expected_fee) > 0.01:
                return {
                    'success': False,
                    'error': f'Completion fee verification mismatch (expected ₹{expected_fee:.2f}, got ₹{handoff_amount:.2f}).',
                    'status_code': 400,
                }

            record = InternshipExternalPayment.query.filter_by(reference_id=ref_id).first()
            if not record:
                record = InternshipExternalPayment(
                    handoff_token=token_clean,
                    reference_id=ref_id,
                    student_id=int(handoff['student_id']),
                    internship_id=int(handoff['internship_id']),
                    student_uid=handoff.get('student_uid'),
                    employee_id=handoff.get('employee_id'),
                    student_name=handoff.get('student_name') or 'Anti-Matrix Intern',
                    student_email=handoff.get('student_email') or '',
                    internship_no=handoff.get('internship_no') or '',
                    plan_title=handoff.get('plan_title') or 'Project Internship',
                    duration_months=pricing['duration_months'],
                    purpose=handoff.get('purpose') or 'Internship Completion Credential Verification',
                    base_amount=pricing['base_amount'],
                    gst_rate=pricing['gst_rate'],
                    gst_amount=pricing['gst_amount'],
                    amount=expected_fee,
                    currency='INR',
                    payment_status='pending',
                    portal_confirm_status='PENDING',
                    handoff_expires_at=cls._parse_iso_dt(handoff.get('expires_at')),
                )
                db.session.add(record)
            else:
                record.handoff_token = token_clean
                record.base_amount = pricing['base_amount']
                record.gst_rate = pricing['gst_rate']
                record.gst_amount = pricing['gst_amount']
                record.amount = expected_fee
                record.duration_months = pricing['duration_months']
                record.student_name = handoff.get('student_name') or record.student_name
                record.student_email = handoff.get('student_email') or record.student_email
                record.handoff_expires_at = cls._parse_iso_dt(handoff.get('expires_at')) or record.handoff_expires_at
            db.session.commit()
            return {'success': True, 'already_paid': False, 'record': record}

        if existing:
            return {'success': True, 'already_paid': False, 'record': existing}
        return {'success': False, 'error': 'Payment handoff record not found.', 'status_code': 404}

    @classmethod
    def notify_portal_order_created(cls, record: InternshipExternalPayment):
        """Registers created Cashfree order ID with intern.antimatrix.co.in so late settlement remains reconcilable."""
        if not record or not record.cashfree_order_id:
            return False
        payload = {
            'handoff_token': record.handoff_token,
            'reference_id': record.reference_id,
            'cashfree_order_id': record.cashfree_order_id,
            'payment_session_id': record.cashfree_payment_session_id,
        }
        raw_body, headers = cls._sign_payload(payload)
        url = f"{cls.get_portal_base_url()}/api/external-payment/order-created"
        try:
            resp = requests.post(url, data=raw_body, headers=headers, timeout=8)
            return resp.status_code == 200
        except Exception as exc:
            logger.warning(f"Notice: unable to pre-register order {record.cashfree_order_id} with portal: {type(exc).__name__}")
            return False

    @classmethod
    def create_cashfree_order(cls, record: InternshipExternalPayment, base_url: str):
        """
        Creates a Cashfree PG order server-side for the validated handoff record.
        Never uses browser-submitted amounts or identities.
        """
        cls.ensure_table()
        if not record:
            return {'success': False, 'error': 'Payment session not found.', 'status_code': 404}

        cfg = cls.get_cashfree_config()
        env = cfg['environment']
        creds_ok, creds_err = cls.validate_cashfree_credentials(cfg)
        if not creds_ok:
            logger.error(f"Internship Cashfree credential validation failed: {creds_err}")
            return {'success': False, 'error': creds_err, 'status_code': 503}

        if record.payment_status == 'paid':
            rec_env = (record.cashfree_env or 'sandbox').lower()
            if env == 'production' and rec_env != 'production':
                return {
                    'success': False,
                    'error': 'Previous sandbox payment cannot fulfill a live production payment. Please start a fresh payment claim.',
                    'status_code': 409,
                }
            if record.portal_confirm_status != 'CONFIRMED':
                cls.confirm_with_portal(record)
            return {
                'success': True,
                'already_paid': True,
                'order_id': record.cashfree_order_id,
                'redirect_url': cls.get_allowlisted_return_url(),
            }

        # Reuse active pending order ONLY if created in the same Cashfree environment
        if (
            record.cashfree_order_id
            and record.cashfree_payment_session_id
            and record.payment_status == 'pending'
            and (record.cashfree_env or 'sandbox').lower() == env
        ):
            is_paid, cf_status, pay_info, _ = cls.verify_internship_order_payment(record)
            if is_paid:
                cls._mark_paid_and_confirm(record, pay_info)
                return {
                    'success': True,
                    'already_paid': True,
                    'order_id': record.cashfree_order_id,
                    'redirect_url': cls.get_allowlisted_return_url(),
                }
            if cf_status == 'PENDING':
                return {
                    'success': True,
                    'order_id': record.cashfree_order_id,
                    'payment_session_id': record.cashfree_payment_session_id,
                    'environment': 'production' if env == 'production' else 'sandbox',
                    'is_simulation': env == 'test',
                    'amount': float(record.amount),
                    'currency': 'INR',
                }

        # Re-validate handoff expiry before creating a brand-new Cashfree order
        if record.handoff_expires_at and datetime.now(timezone.utc).replace(tzinfo=None) > record.handoff_expires_at:
            return {
                'success': False,
                'error': 'Your 10-minute payment session expired before checkout started. Please click Claim Certificate on the Internship Portal again.',
                'status_code': 410,
            }

        pricing = cls.get_authoritative_pricing(record.duration_months)
        expected_amount = pricing['total_amount']
        record.base_amount = pricing['base_amount']
        record.gst_rate = pricing['gst_rate']
        record.gst_amount = pricing['gst_amount']
        record.amount = expected_amount

        order_id = f"AM_INT_{record.internship_id}_{int(time.time())}_{uuid.uuid4().hex[:6].upper()}"
        customer_id = re.sub(r'[^a-zA-Z0-9_-]', '_', f"intern_{record.student_id}_{record.internship_id}")[:45]
        cust_name = (record.student_name or 'Anti-Matrix Intern').strip()[:100]
        cust_email = (record.student_email or 'intern@antimatrix.co.in').strip()[:100]
        return_url = f"{base_url}/payment/internship/return?order_id={{order_id}}&ref={record.reference_id}"
        notify_url = f"{base_url}/payment/internship/webhook"

        if env == 'test':
            session_id = f"session_test_{order_id}_{uuid.uuid4().hex[:8]}"
            now_naive = datetime.now(timezone.utc).replace(tzinfo=None)
            record.cashfree_order_id = order_id
            record.cashfree_payment_session_id = session_id
            record.cashfree_env = env
            record.payment_status = 'pending'
            record.order_created_at = now_naive
            db.session.commit()
            cls.notify_portal_order_created(record)
            return {
                'success': True,
                'order_id': order_id,
                'payment_session_id': session_id,
                'environment': 'sandbox',
                'is_simulation': True,
                'amount': expected_amount,
                'currency': 'INR',
            }

        payload = {
            'order_id': order_id,
            'order_amount': expected_amount,
            'order_currency': 'INR',
            'customer_details': {
                'customer_id': customer_id,
                'customer_name': cust_name,
                'customer_email': cust_email,
                'customer_phone': '9876543210',
            },
            'order_meta': {
                'return_url': return_url,
                'notify_url': notify_url,
            },
            'order_note': (record.purpose or f"Internship Completion Verification ({record.reference_id})")[:250],
        }

        endpoint = f"{cfg['base_url']}/orders"
        try:
            response = requests.post(
                endpoint,
                headers=cls.get_cashfree_headers(cfg),
                data=json.dumps(payload),
                timeout=15,
            )
            data = response.json() if response.content else {}
        except Exception as exc:
            logger.error(f"Network error creating Cashfree internship order: {type(exc).__name__}")
            return {'success': False, 'error': 'Unable to connect to Cashfree gateway. Please retry.', 'status_code': 502}

        if response.status_code not in (200, 201) or not data.get('payment_session_id'):
            err_msg = data.get('message') or f"Cashfree gateway returned error ({response.status_code})."
            logger.warning(f"Cashfree order creation failed for {record.reference_id}: {err_msg}")
            return {'success': False, 'error': err_msg, 'status_code': 400}

        now_naive = datetime.now(timezone.utc).replace(tzinfo=None)
        record.cashfree_order_id = data.get('order_id') or order_id
        record.cashfree_payment_session_id = data.get('payment_session_id')
        record.cashfree_env = env
        record.payment_status = 'pending'
        record.order_created_at = now_naive
        record.gateway_response = json.dumps(data)
        db.session.commit()

        cls.notify_portal_order_created(record)

        return {
            'success': True,
            'order_id': record.cashfree_order_id,
            'payment_session_id': record.cashfree_payment_session_id,
            'environment': 'production' if env == 'production' else 'sandbox',
            'is_simulation': False,
            'amount': expected_amount,
            'currency': 'INR',
        }

    @classmethod
    def verify_internship_order_payment(cls, record: InternshipExternalPayment):
        """
        Independently queries Cashfree PG to verify payment status, INR currency, and exact amount.
        Uses isolated INTERNSHIP_CASHFREE_* credentials when configured separately from global CASHFREE_*.
        Returns (is_paid, status_code_str, details_dict, error_message).
        """
        cfg = cls.get_cashfree_config()
        order_id = record.cashfree_order_id
        expected_amount = float(record.amount)

        if cfg['environment'] == 'test':
            return True, 'SUCCESS', {
                'cf_payment_id': record.cf_payment_id or f"cf_sim_{order_id}",
                'payment_status': 'SUCCESS',
                'payment_amount': expected_amount,
                'payment_currency': 'INR',
            }, None

        creds_ok, creds_err = cls.validate_cashfree_credentials(cfg)
        if not creds_ok:
            return False, 'CONFIG_ERROR', None, creds_err

        if not cfg.get('is_isolated'):
            is_paid, status_str, pay_info, err_msg = CashfreeService.verify_order_payment(
                order_id,
                expected_amount=expected_amount,
            )
            if is_paid and isinstance(pay_info, dict):
                curr = str(pay_info.get('payment_currency') or pay_info.get('order_currency') or 'INR').upper()
                if curr != 'INR':
                    return False, 'CURRENCY_MISMATCH', pay_info, f"Expected INR currency, received {curr}."
            return is_paid, status_str, pay_info, err_msg

        headers = cls.get_cashfree_headers(cfg)
        try:
            resp = requests.get(f"{cfg['base_url']}/orders/{order_id}/payments", headers=headers, timeout=15)
            payments_data = resp.json() if resp.content else []
            if resp.status_code == 200 and isinstance(payments_data, list) and payments_data:
                for pay in payments_data:
                    p_status = str(pay.get('payment_status') or '').upper()
                    if p_status == 'SUCCESS':
                        paid_amt = float(pay.get('payment_amount', 0))
                        curr = str(pay.get('payment_currency') or 'INR').upper()
                        if curr != 'INR':
                            return False, 'CURRENCY_MISMATCH', pay, f"Expected INR currency, received {curr}."
                        if abs(paid_amt - expected_amount) > 0.01:
                            return False, 'AMOUNT_MISMATCH', pay, f"Payment amount mismatch: expected ₹{expected_amount:.2f}, got ₹{paid_amt:.2f}"
                        return True, 'SUCCESS', pay, None
                    if p_status in ('FAILED', 'USER_DROPPED', 'CANCELLED'):
                        return False, p_status, pay, None
                    if p_status == 'PENDING':
                        return False, 'PENDING', pay, None
                latest = payments_data[-1]
                return False, str(latest.get('payment_status') or 'FAILED').upper(), latest, None

            ord_resp = requests.get(f"{cfg['base_url']}/orders/{order_id}", headers=headers, timeout=15)
            ord_data = ord_resp.json() if ord_resp.content else {}
            if ord_resp.status_code == 200 and isinstance(ord_data, dict):
                ord_status = str(ord_data.get('order_status') or '').upper()
                if ord_status == 'PAID':
                    paid_amt = float(ord_data.get('order_amount', 0))
                    curr = str(ord_data.get('order_currency') or 'INR').upper()
                    if curr != 'INR':
                        return False, 'CURRENCY_MISMATCH', ord_data, f"Expected INR currency, received {curr}."
                    if abs(paid_amt - expected_amount) > 0.01:
                        return False, 'AMOUNT_MISMATCH', ord_data, f"Order amount mismatch: expected ₹{expected_amount:.2f}, got ₹{paid_amt:.2f}"
                    return True, 'SUCCESS', ord_data, None
                if ord_status == 'ACTIVE':
                    return False, 'PENDING', ord_data, None
                if ord_status in ('EXPIRED', 'TERMINATED'):
                    return False, 'FAILED', ord_data, None
            return False, 'UNKNOWN', None, (ord_data.get('message') if isinstance(ord_data, dict) else None) or 'Unable to verify order with Cashfree'
        except Exception as exc:
            return False, 'UNKNOWN', None, f"Network error verifying Cashfree order: {type(exc).__name__}"

    @classmethod
    def confirm_with_portal(cls, record: InternshipExternalPayment) -> bool:
        """
        Sends HMAC-SHA256 authenticated confirmation to intern.antimatrix.co.in/api/external-payment/confirm.
        Preserves payment_status='paid' in PostgreSQL even if portal confirmation fails temporarily.
        """
        if not record or record.payment_status != 'paid':
            return False

        payload = {
            'handoff_token': record.handoff_token,
            'reference_id': record.reference_id,
            'student_id': record.student_id,
            'internship_id': record.internship_id,
            'cashfree_order_id': record.cashfree_order_id,
            'cf_payment_id': record.cf_payment_id or f"cf_order_{record.cashfree_order_id}",
            'duration_months': int(record.duration_months or 1),
            'base_amount': float(record.base_amount) if record.base_amount is not None else float(record.amount),
            'gst_rate': float(record.gst_rate) if record.gst_rate is not None else 0.0,
            'gst_amount': float(record.gst_amount) if record.gst_amount is not None else 0.0,
            'amount': float(record.amount),
            'currency': 'INR',
            'payment_status': 'SUCCESS',
            'gateway_env': (record.cashfree_env or cls.get_cashfree_config()['environment']),
            'reconcile_existing_order': True,
            'order_created_at': (record.order_created_at or record.created_at or datetime.now(timezone.utc).replace(tzinfo=None)).isoformat(),
        }
        raw_body, headers = cls._sign_payload(payload)
        confirm_url = f"{cls.get_portal_base_url()}/api/external-payment/confirm"

        record.portal_confirm_attempts = (record.portal_confirm_attempts or 0) + 1
        try:
            resp = requests.post(confirm_url, data=raw_body, headers=headers, timeout=12)
            resp_data = resp.json() if resp.content else {}
            if resp.status_code == 200 and resp_data.get('success'):
                record.portal_confirm_status = 'CONFIRMED'
                record.portal_confirmed_at = datetime.now(timezone.utc).replace(tzinfo=None)
                record.portal_confirm_error = None
                db.session.commit()
                return True
            err = resp_data.get('error') or f"Portal confirmation failed (HTTP {resp.status_code})"
            record.portal_confirm_status = 'FAILED'
            record.portal_confirm_error = str(err)[:1000]
            db.session.commit()
            logger.error(f"Internship portal confirmation failed for {record.cashfree_order_id}: {err}")
            return False
        except Exception as exc:
            record.portal_confirm_status = 'FAILED'
            record.portal_confirm_error = f"Portal communication error: {type(exc).__name__}"
            db.session.commit()
            logger.error(f"Internship portal confirmation network error for {record.cashfree_order_id}: {type(exc).__name__}")
            return False

    @classmethod
    def _mark_paid_and_confirm(cls, record: InternshipExternalPayment, pay_info: dict = None, gateway_raw: str = None):
        now_naive = datetime.now(timezone.utc).replace(tzinfo=None)
        record.payment_status = 'paid'
        if pay_info and isinstance(pay_info, dict):
            cf_pid = pay_info.get('cf_payment_id') or pay_info.get('payment_id')
            if cf_pid:
                record.cf_payment_id = str(cf_pid)
        if not record.cf_payment_id and record.cashfree_order_id:
            record.cf_payment_id = f"cf_ord_{record.cashfree_order_id}"
        record.paid_at = record.paid_at or now_naive
        if gateway_raw:
            record.gateway_response = gateway_raw
        elif pay_info is not None:
            record.gateway_response = json.dumps(pay_info)
        db.session.commit()
        confirmed = cls.confirm_with_portal(record)
        return confirmed

    @classmethod
    def handle_return(cls, order_id: str = None, ref: str = None):
        """Processes return redirect after Cashfree checkout using authoritative server-side verification."""
        cls.ensure_table()
        order_clean = (order_id or '').strip()
        ref_clean = (ref or '').strip()

        record = None
        if order_clean:
            record = InternshipExternalPayment.query.filter_by(cashfree_order_id=order_clean).first()
        if not record and ref_clean:
            record = InternshipExternalPayment.query.filter_by(reference_id=ref_clean).first()

        if not record:
            return {'success': False, 'status': 'NOT_FOUND', 'error': 'Payment order record could not be located.'}

        if record.payment_status == 'paid':
            confirmed = record.portal_confirm_status == 'CONFIRMED'
            if not confirmed:
                confirmed = cls.confirm_with_portal(record)
            return {
                'success': True,
                'status': 'SUCCESS',
                'confirmed': confirmed,
                'record': record,
                'redirect_url': cls.get_allowlisted_return_url(),
            }

        is_paid, status_str, pay_info, err_msg = cls.verify_internship_order_payment(record)
        if is_paid:
            confirmed = cls._mark_paid_and_confirm(record, pay_info)
            return {
                'success': True,
                'status': 'SUCCESS',
                'confirmed': confirmed,
                'record': record,
                'redirect_url': cls.get_allowlisted_return_url(),
            }

        norm_status = str(status_str or 'PENDING').upper()
        if norm_status in ('FAILED', 'CANCELLED', 'USER_DROPPED'):
            record.payment_status = 'cancelled' if norm_status in ('CANCELLED', 'USER_DROPPED') else 'failed'
            if pay_info:
                record.gateway_response = json.dumps(pay_info)
            db.session.commit()
        return {
            'success': False,
            'status': norm_status,
            'confirmed': False,
            'record': record,
            'error': err_msg or f"Payment status: {norm_status.title()}. Documents remain locked until verified payment succeeds.",
        }

    @classmethod
    def process_webhook_payload(cls, data: dict, raw_body: bytes = None):
        """
        Processes a Cashfree webhook payload whose signature has ALREADY been verified.
        Handles idempotency, amount/currency validation, DB persistence, and portal sync.
        """
        cls.ensure_table()
        order_info = (data.get('data') or {}).get('order') or {}
        payment_info = (data.get('data') or {}).get('payment') or {}

        order_id = order_info.get('order_id') or data.get('order_id')
        if not order_id:
            return {'status': 'ignored', 'message': 'Missing order_id'}, 200

        record = InternshipExternalPayment.query.filter_by(cashfree_order_id=order_id).first()
        if not record:
            return {'status': 'ignored', 'message': 'Internship payment record not found'}, 200

        # Idempotency: already paid
        if record.payment_status == 'paid':
            if record.portal_confirm_status != 'CONFIRMED':
                cls.confirm_with_portal(record)
            return {'status': 'already_processed', 'order_id': order_id}, 200

        p_status = str(payment_info.get('payment_status') or order_info.get('order_status') or '').upper()
        raw_str = raw_body.decode('utf-8', errors='replace') if raw_body else json.dumps(data)

        if p_status in ('SUCCESS', 'PAID'):
            paid_amt = payment_info.get('payment_amount')
            if paid_amt is None:
                paid_amt = order_info.get('order_amount')
            paid_curr = str(payment_info.get('payment_currency') or order_info.get('order_currency') or 'INR').upper()

            if paid_curr != 'INR':
                logger.warning(f"Webhook currency mismatch for {order_id}: {paid_curr}")
                return {'status': 'currency_mismatch', 'message': 'Invalid currency'}, 400

            if paid_amt is not None and abs(float(paid_amt) - float(record.amount)) > 0.01:
                logger.warning(f"Webhook amount mismatch for {order_id}: expected {record.amount}, got {paid_amt}")
                return {'status': 'amount_mismatch', 'message': 'Payment amount mismatch'}, 400

            # Server-side double-check when non-test Cashfree credentials exist (falls back safely if webhook already authoritative)
            cfg = cls.get_cashfree_config()
            if cfg['environment'] != 'test':
                is_verified, ver_status, ver_info, _ = cls.verify_internship_order_payment(record)
                if not is_verified and ver_status in ('AMOUNT_MISMATCH', 'CURRENCY_MISMATCH', 'FAILED'):
                    logger.warning(f"Webhook vs Cashfree verify mismatch for {order_id}: {ver_status}")
                    return {'status': 'verification_failed', 'message': 'Gateway verification mismatch'}, 400
                if is_verified and ver_info:
                    payment_info = ver_info

            cls._mark_paid_and_confirm(record, payment_info, gateway_raw=raw_str)
            return {'status': 'success', 'order_id': order_id, 'portal_confirmed': record.portal_confirm_status == 'CONFIRMED'}, 200

        if p_status in ('FAILED', 'CANCELLED', 'USER_DROPPED'):
            record.payment_status = 'cancelled' if p_status in ('CANCELLED', 'USER_DROPPED') else 'failed'
            record.gateway_response = raw_str
            db.session.commit()

        return {'status': 'acknowledged', 'order_id': order_id}, 200

    @classmethod
    def reconcile_order_or_pending(cls, order_id: str = None, ref: str = None):
        """
        Reconciles a specific order/reference or all paid-but-unconfirmed internship payments
        against both Cashfree PG and the Internship Portal confirm endpoint.
        """
        cls.ensure_table()
        if order_id or ref:
            res = cls.handle_return(order_id=order_id, ref=ref)
            return {
                'success': bool(res.get('success') and res.get('confirmed')),
                'paid': bool(res.get('success')),
                'confirmed': bool(res.get('confirmed')),
                'status': res.get('status'),
                'error': res.get('error'),
                'redirect_url': res.get('redirect_url') or cls.get_allowlisted_return_url(),
            }

        pending_confirm = InternshipExternalPayment.query.filter(
            InternshipExternalPayment.payment_status == 'paid',
            InternshipExternalPayment.portal_confirm_status != 'CONFIRMED',
        ).all()
        reconciled = 0
        failed = 0
        for rec in pending_confirm:
            if cls.confirm_with_portal(rec):
                reconciled += 1
            else:
                failed += 1
        return {'success': failed == 0, 'reconciled': reconciled, 'failed': failed}
