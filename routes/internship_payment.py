import json
from flask import current_app, jsonify, redirect, render_template, request, url_for

from models import InternshipExternalPayment
from routes.main import main_bp
from services.cashfree_service import CashfreeService
from services.internship_payment_service import InternshipPaymentService


@main_bp.route('/payment/internship', methods=['GET'])
def internship_payment_checkout():
    """
    Entry point on approved domain (https://antimatrix.co.in/payment/internship)
    for post-completion internship credential payments handed off from intern.antimatrix.co.in.
    """
    token = request.args.get('token', '').strip()
    ref = request.args.get('ref', '').strip()

    res = InternshipPaymentService.fetch_and_prepare_handoff(token=token, ref=ref)
    if not res.get('success'):
        return render_template(
            'pages/internship_payment_result.html',
            outcome='error',
            title='Payment Session Unavailable',
            message=res.get('error', 'Unable to validate your certificate payment session.'),
            record=None,
            portal_documents_url=InternshipPaymentService.get_allowlisted_return_url(),
            allow_retry_pay=False,
            allow_reconcile=False,
        ), res.get('status_code', 400)

    record = res['record']
    if res.get('already_paid'):
        if record.portal_confirm_status == 'CONFIRMED':
            return redirect(InternshipPaymentService.get_allowlisted_return_url())
        return render_template(
            'pages/internship_payment_result.html',
            outcome='sync_pending',
            title='Payment Received — Syncing Credentials',
            message='Your ₹{:.2f} payment is verified with Cashfree. Click below to complete syncing with your Internship Portal account.'.format(float(record.amount)),
            record=record,
            portal_documents_url=InternshipPaymentService.get_allowlisted_return_url(),
            allow_retry_pay=False,
            allow_reconcile=True,
        )

    cfg = InternshipPaymentService.get_cashfree_config()
    creds_ok, creds_err = InternshipPaymentService.validate_cashfree_credentials(cfg)
    if not creds_ok:
        return render_template(
            'pages/internship_payment_result.html',
            outcome='error',
            title='Production Gateway Configuration Required',
            message=creds_err,
            record=record,
            portal_documents_url=InternshipPaymentService.get_allowlisted_return_url(),
            allow_retry_pay=False,
            allow_reconcile=False,
        ), 503

    pricing = InternshipPaymentService.get_authoritative_pricing(record.duration_months)
    return render_template(
        'pages/internship_payment_checkout.html',
        record=record,
        pricing=pricing,
        handoff_token=record.handoff_token,
        cashfree_env='production' if cfg['environment'] == 'production' else 'sandbox',
        is_simulation=(cfg['environment'] == 'test'),
        portal_documents_url=InternshipPaymentService.get_allowlisted_return_url(),
    )


@main_bp.route('/payment/internship/create-order', methods=['POST'])
def internship_payment_create_order():
    """
    Server-side Cashfree order creation endpoint for internship completion checkout.
    Strictly derives fee amount from server configuration & validated handoff record.
    Never accepts fee amounts or student identities from browser input.
    """
    payload = request.get_json(silent=True) or request.form or {}
    token = (payload.get('token') or payload.get('handoff_token') or '').strip()
    ref = (payload.get('ref') or payload.get('reference_id') or '').strip()

    prep = InternshipPaymentService.fetch_and_prepare_handoff(token=token, ref=ref)
    if not prep.get('success'):
        return jsonify({'success': False, 'error': prep.get('error', 'Invalid session')}), prep.get('status_code', 400)

    record = prep['record']
    base_url = InternshipPaymentService.get_canonical_base_url(request.host_url)
    order_res = InternshipPaymentService.create_cashfree_order(record=record, base_url=base_url)
    if not order_res.get('success'):
        return jsonify(order_res), order_res.get('status_code', 400)

    return jsonify(order_res), 200


@main_bp.route('/payment/internship/return', methods=['GET', 'POST'])
def internship_payment_return():
    """
    Return landing page after Cashfree Redirect Checkout.
    Independently verifies payment via Cashfree PG API, confirms to intern.antimatrix.co.in,
    and redirects only to the allowlisted Internship Portal documents URL.
    """
    order_id = (request.args.get('order_id') or request.form.get('order_id') or '').strip()
    ref = (request.args.get('ref') or request.form.get('ref') or '').strip()

    if not order_id and not ref:
        return render_template(
            'pages/internship_payment_result.html',
            outcome='error',
            title='Missing Payment Reference',
            message='No payment order reference was returned by the gateway.',
            record=None,
            portal_documents_url=InternshipPaymentService.get_allowlisted_return_url(),
            allow_retry_pay=False,
            allow_reconcile=False,
        ), 400

    res = InternshipPaymentService.handle_return(order_id=order_id, ref=ref)
    record = res.get('record')
    portal_docs = InternshipPaymentService.get_allowlisted_return_url()

    if res.get('success') and res.get('confirmed'):
        return redirect(portal_docs)

    if res.get('success') and not res.get('confirmed'):
        return render_template(
            'pages/internship_payment_result.html',
            outcome='sync_pending',
            title='Payment Verified — Finalizing Portal Sync',
            message=(
                'Your Cashfree payment has been verified, and a confirmation sync with the Internship Portal '
                'is pending retry. Your payment is safely recorded.'
            ),
            record=record,
            portal_documents_url=portal_docs,
            allow_retry_pay=False,
            allow_reconcile=True,
        )

    status_label = str(res.get('status') or 'PENDING').upper()
    outcome = 'pending' if status_label == 'PENDING' else 'failed'
    title = 'Payment Confirmation Pending' if outcome == 'pending' else 'Payment Incomplete or Cancelled'
    return render_template(
        'pages/internship_payment_result.html',
        outcome=outcome,
        title=title,
        message=res.get('error') or 'Your payment has not been completed.',
        record=record,
        portal_documents_url=portal_docs,
        allow_retry_pay=bool(record and record.payment_status != 'paid'),
        allow_reconcile=bool(record and record.cashfree_order_id),
    )


@main_bp.route('/payment/internship/reconcile', methods=['POST'])
def internship_payment_reconcile():
    """Re-checks Cashfree status and/or retries signed confirmation to intern.antimatrix.co.in."""
    payload = request.get_json(silent=True) or request.form or {}
    order_id = (payload.get('order_id') or '').strip()
    ref = (payload.get('ref') or payload.get('reference_id') or '').strip()
    res = InternshipPaymentService.reconcile_order_or_pending(order_id=order_id or None, ref=ref or None)
    status_code = 200 if (res.get('success') or res.get('paid')) else 400
    return jsonify(res), status_code


@main_bp.route('/payment/internship/webhook', methods=['POST'])
def internship_cashfree_webhook():
    """
    Idempotent Cashfree Webhook Endpoint for internship completion orders.
    Verifies Cashfree HMAC-SHA256 raw-body signature before updating state or notifying intern.antimatrix.co.in.
    """
    signature = request.headers.get('x-webhook-signature', '')
    timestamp = request.headers.get('x-webhook-timestamp', '')
    raw_body = request.get_data()

    cfg = InternshipPaymentService.get_cashfree_config()
    is_test_env = (cfg['environment'] == 'test' or current_app.config.get('TESTING', False))

    is_valid = InternshipPaymentService.verify_webhook_signature(signature, timestamp, raw_body)
    if not is_valid and not (is_test_env and not signature):
        return jsonify({'status': 'error', 'message': 'Invalid webhook signature'}), 401

    try:
        data = json.loads(raw_body.decode('utf-8')) if raw_body else {}
    except Exception:
        return jsonify({'status': 'error', 'message': 'Invalid JSON payload'}), 400

    body_dict, status_code = InternshipPaymentService.process_webhook_payload(data, raw_body=raw_body)
    return jsonify(body_dict), status_code
