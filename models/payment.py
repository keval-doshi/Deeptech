"""Payment transactions and provider webhook events.

Only provider references and statuses are stored. Card or bank details never
touch this application: checkout is hosted by the payment provider.
"""
from extensions import db
from models.base import TimestampMixin, utcnow

PAY_CREATED = "created"
PAY_PAID = "paid"
PAY_FAILED = "failed"
PAY_CANCELLED = "cancelled"
PAY_EXPIRED = "expired"
PAY_REFUNDED = "refunded"
PAYMENT_STATUSES = (PAY_CREATED, PAY_PAID, PAY_FAILED, PAY_CANCELLED, PAY_EXPIRED, PAY_REFUNDED)


class Payment(TimestampMixin, db.Model):
    __tablename__ = "payments"
    __table_args__ = (
        db.CheckConstraint(f"status IN {PAYMENT_STATUSES}", name="status_valid"),
        db.CheckConstraint("amount_paise > 0", name="amount_positive"),
        db.UniqueConstraint("provider", "provider_order_id", name="uq_payments_provider_order"),
        db.UniqueConstraint("provider", "provider_payment_id", name="uq_payments_provider_payment"),
    )

    id = db.Column(db.Integer, primary_key=True)
    bid_id = db.Column(db.Integer, db.ForeignKey("bids.id", ondelete="RESTRICT"), nullable=False, index=True)
    user_id = db.Column(db.Integer, db.ForeignKey("users.id", ondelete="SET NULL"), index=True)
    startup_id = db.Column(db.Integer, db.ForeignKey("startups.id", ondelete="RESTRICT"), nullable=False, index=True)
    provider = db.Column(db.String(20), nullable=False)
    provider_order_id = db.Column(db.String(64), nullable=False)
    provider_payment_id = db.Column(db.String(64))
    receipt = db.Column(db.String(40), nullable=False, unique=True)
    amount_paise = db.Column(db.BigInteger, nullable=False)
    currency = db.Column(db.String(3), nullable=False, default="INR")
    status = db.Column(db.String(20), nullable=False, default=PAY_CREATED, index=True)
    method = db.Column(db.String(30))
    failure_reason = db.Column(db.String(255))
    paid_at = db.Column(db.DateTime)
    # Money was captured but no longer counts towards the ranking (the owner asked
    # for a refund, or the amount didn't match the order): an admin must refund it.
    needs_refund = db.Column(db.Boolean, nullable=False, default=False, server_default=db.false())

    bid = db.relationship("Bid", back_populates="payments")
    startup = db.relationship("Startup")

    def to_dict(self):
        return {
            "id": self.id,
            "receipt": self.receipt,
            "provider": self.provider,
            "order_id": self.provider_order_id,
            "payment_id": self.provider_payment_id,
            "amount": self.amount_paise // 100,
            "currency": self.currency,
            "status": self.status,
            "method": self.method,
            "failure_reason": self.failure_reason,
            "created_at": self.created_at.isoformat(),
            "paid_at": self.paid_at.isoformat() if self.paid_at else None,
            "needs_refund": self.needs_refund,
            "bid_id": self.bid_id,
            "target_position": self.bid.target_position,
        }


class WebhookEvent(db.Model):
    __tablename__ = "webhook_events"
    __table_args__ = (
        db.UniqueConstraint("provider", "event_id", name="uq_webhook_events_provider_event"),
    )

    id = db.Column(db.Integer, primary_key=True)
    provider = db.Column(db.String(20), nullable=False)
    event_id = db.Column(db.String(100), nullable=False)
    event_type = db.Column(db.String(60), nullable=False)
    signature_valid = db.Column(db.Boolean, nullable=False, default=False)
    payload = db.Column(db.Text, nullable=False)
    status = db.Column(db.String(20), nullable=False, default="received")  # received/processed/ignored/error
    error = db.Column(db.String(255))
    received_at = db.Column(db.DateTime, nullable=False, default=utcnow, index=True)
    processed_at = db.Column(db.DateTime)


# ---------------------------------------------------------------------------
# Refunds and payment problems: handled by a person (admin), never automatically.
# ---------------------------------------------------------------------------

ISSUE_REFUND_REQUEST = "refund_request"   # paid, but didn't get the position paid for
ISSUE_FAILED_DEBIT = "failed_debit"       # marked failed, but the bank took money
ISSUE_AMOUNT_MISMATCH = "amount_mismatch"  # captured amount differs from the order
ISSUE_KINDS = (ISSUE_REFUND_REQUEST, ISSUE_FAILED_DEBIT, ISSUE_AMOUNT_MISMATCH)
ISSUE_KIND_LABELS = {ISSUE_REFUND_REQUEST: "Refund request", ISSUE_FAILED_DEBIT: "Debited but failed",
                     ISSUE_AMOUNT_MISMATCH: "Amount mismatch"}

ISSUE_OPEN = "open"
ISSUE_REFUNDED = "refunded"
ISSUE_APPLIED = "applied"   # Razorpay did receive the money; it now counts towards the ranking
ISSUE_CLOSED = "closed"     # nothing to refund (for example the bank reverses the debit itself)
ISSUE_STATUSES = (ISSUE_OPEN, ISSUE_REFUNDED, ISSUE_APPLIED, ISSUE_CLOSED)


class PaymentIssue(db.Model):
    __tablename__ = "payment_issues"
    __table_args__ = (
        db.CheckConstraint(f"kind IN {ISSUE_KINDS}", name="kind_valid"),
        db.CheckConstraint(f"status IN {ISSUE_STATUSES}", name="status_valid"),
        db.UniqueConstraint("payment_id", "kind", name="uq_payment_issues_payment_kind"),
    )

    id = db.Column(db.Integer, primary_key=True)
    kind = db.Column(db.String(20), nullable=False)
    status = db.Column(db.String(20), nullable=False, default=ISSUE_OPEN, index=True)
    payment_id = db.Column(db.Integer, db.ForeignKey("payments.id", ondelete="RESTRICT"), nullable=False, index=True)
    startup_id = db.Column(db.Integer, db.ForeignKey("startups.id", ondelete="RESTRICT"), nullable=False, index=True)
    user_id = db.Column(db.Integer, db.ForeignKey("users.id", ondelete="SET NULL"))
    amount_paise = db.Column(db.BigInteger, nullable=False)
    # Refund requests: the startup's total bid before and after the money was withdrawn.
    total_before_paise = db.Column(db.BigInteger)
    total_after_paise = db.Column(db.BigInteger)
    # Debit reports: what the founder gives us to find the payment in Razorpay.
    provider_payment_id = db.Column(db.String(64))
    note = db.Column(db.String(1000), nullable=False, default="")
    screenshot_path = db.Column(db.String(255))  # private, under PROOF_FOLDER
    screenshot_name = db.Column(db.String(120))
    # Resolution
    refund_reference = db.Column(db.String(64))
    resolution_note = db.Column(db.String(500))
    resolved_by_id = db.Column(db.Integer, db.ForeignKey("users.id", ondelete="SET NULL"))
    resolved_at = db.Column(db.DateTime)
    created_at = db.Column(db.DateTime, nullable=False, default=utcnow, index=True)

    payment = db.relationship("Payment", backref=db.backref("issues", order_by="PaymentIssue.created_at"))
    startup = db.relationship("Startup")
    user = db.relationship("User", foreign_keys=[user_id])
    resolved_by = db.relationship("User", foreign_keys=[resolved_by_id])

    @property
    def kind_label(self):
        return ISSUE_KIND_LABELS.get(self.kind, self.kind)

    @property
    def is_open(self):
        return self.status == ISSUE_OPEN
