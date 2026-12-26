from datetime import datetime, timezone
from . import db


class InternshipExternalPayment(db.Model):
    """
    Isolated corporate ledger for post-internship completion payments handed off
    from intern.antimatrix.co.in to antimatrix.co.in for Cashfree checkout.
    Preserves pending/confirmed gateway state and supports server-to-server
    confirmation retry and reconciliation without touching job_applications.
    """
    __tablename__ = 'internship_external_payments'

    id = db.Column(db.Integer, primary_key=True)
    handoff_token = db.Column(db.String(128), nullable=False, index=True)
    reference_id = db.Column(db.String(100), unique=True, nullable=False, index=True)
    student_id = db.Column(db.Integer, nullable=False, index=True)
    internship_id = db.Column(db.Integer, nullable=False, index=True)
    student_uid = db.Column(db.String(60), nullable=True)
    employee_id = db.Column(db.String(60), nullable=True)
    student_name = db.Column(db.String(160), nullable=True)
    student_email = db.Column(db.String(160), nullable=True)
    internship_no = db.Column(db.String(80), nullable=True)
    plan_title = db.Column(db.String(160), nullable=True)
    duration_months = db.Column(db.Integer, default=1, nullable=False)
    purpose = db.Column(db.String(255), nullable=True)

    base_amount = db.Column(db.Float, nullable=True)
    gst_rate = db.Column(db.Float, nullable=True)
    gst_amount = db.Column(db.Float, nullable=True)
    amount = db.Column(db.Float, nullable=False)
    currency = db.Column(db.String(10), default='INR', nullable=False)

    cashfree_order_id = db.Column(db.String(100), unique=True, nullable=True, index=True)
    cashfree_payment_session_id = db.Column(db.String(255), nullable=True)
    cf_payment_id = db.Column(db.String(150), nullable=True)
    cashfree_env = db.Column(db.String(20), default='sandbox', nullable=False, index=True)
    payment_status = db.Column(db.String(30), default='pending', nullable=False, index=True)
    # payment_status values: pending, paid, failed, cancelled, user_dropped

    portal_confirm_status = db.Column(db.String(30), default='PENDING', nullable=False, index=True)
    # portal_confirm_status values: PENDING, CONFIRMED, FAILED
    portal_confirm_attempts = db.Column(db.Integer, default=0, nullable=False)
    portal_confirm_error = db.Column(db.Text, nullable=True)
    portal_confirmed_at = db.Column(db.DateTime, nullable=True)

    gateway_response = db.Column(db.Text, nullable=True)
    handoff_expires_at = db.Column(db.DateTime, nullable=True)
    order_created_at = db.Column(db.DateTime, nullable=True)
    paid_at = db.Column(db.DateTime, nullable=True)
    created_at = db.Column(db.DateTime, default=lambda: datetime.now(timezone.utc), nullable=False)
    updated_at = db.Column(
        db.DateTime,
        default=lambda: datetime.now(timezone.utc),
        onupdate=lambda: datetime.now(timezone.utc),
        nullable=False
    )

    def __repr__(self):
        return (
            f"<InternshipExternalPayment ref='{self.reference_id}' "
            f"order='{self.cashfree_order_id}' status='{self.payment_status}' "
            f"portal='{self.portal_confirm_status}'>"
        )
