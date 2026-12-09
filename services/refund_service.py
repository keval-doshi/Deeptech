"""Refunds and payment problems, with a person in the loop.

Three kinds of case reach the admin's "Refunds" queue:

* **Refund request.** A payment succeeded but didn't get the startup the
  position it paid for (other bids were confirmed first). The owner may keep
  the money in their total (the default) or ask for it back within
  REFUND_WINDOW_DAYS. Asking takes the money off the ranking at once, so a
  startup can't hold a position while being refunded, and can't be undone.
* **Debited but failed.** Razorpay marked the payment failed, but the founder
  says their bank took money. Usually the bank reverses it by itself; the
  admin checks Razorpay and either applies the payment or closes the case.
* **Amount mismatch.** Razorpay captured a different amount from the order.
  Raised automatically.

Money is refunded by the admin from the Razorpay dashboard; this module only
records the decision, the refund reference, and tells the founder.
"""
import re
from datetime import timedelta

from flask import current_app, url_for
from sqlalchemy import func, select
from werkzeug.utils import secure_filename

from extensions import db
from models import Bid, PaymentIssue, RankingEvent, utcnow
from models.bid import BID_ACTIVE, BID_REFUNDED
from models.payment import (ISSUE_AMOUNT_MISMATCH, ISSUE_APPLIED, ISSUE_CLOSED, ISSUE_FAILED_DEBIT, ISSUE_OPEN,
                            ISSUE_REFUND_REQUEST, ISSUE_REFUNDED, PAY_CANCELLED, PAY_EXPIRED,
                            PAY_FAILED, PAY_PAID, PAY_REFUNDED)
from services import ranking_service
from services.audit_service import audit
from services.notification_service import email_admins, notify_admins, notify_startup, send_email
from utils.formatting import ist
from utils.uploads import UploadError, save_proof_document

REFUND_WINDOW_DAYS = 7
REPORT_WINDOW_DAYS = 30
REVIEW_PROMISE = "We review requests within 2 working days."
BANK_TIMELINE = "Once refunded, your bank usually takes 5–7 working days to show the money."
PAY_ID_RE = re.compile(r"^pay_[A-Za-z0-9_]{6,60}$")
REFUND_REF_RE = re.compile(r"^[A-Za-z0-9_\-/.]{4,64}$")


class RefundError(Exception):
    def __init__(self, message, status=400, field=None):
        super().__init__(message)
        self.message = message
        self.status = status
        self.field = field


def _rupees(paise):
    return f"₹{(paise or 0) // 100:,}"


def issue_for(payment, kind=None):
    for issue in reversed(payment.issues):
        if kind is None or issue.kind == kind:
            return issue
    return None


# ---------------------------------------------------------------------------
# Refund requests (case A)
# ---------------------------------------------------------------------------

def refund_deadline(payment):
    return payment.paid_at + timedelta(days=REFUND_WINDOW_DAYS) if payment.paid_at else None


def refund_eligibility(payment, now=None):
    """(True, None) if the owner may ask for this payment back, else (False, reason)."""
    now = now or utcnow()
    bid = payment.bid
    if payment.status != PAY_PAID or payment.needs_refund:
        return False, "Only a confirmed payment that still counts towards your ranking can be refunded."
    if issue_for(payment, ISSUE_REFUND_REQUEST) is not None:
        return False, "A refund has already been requested for this payment."
    if bid.achieved_position is not None and bid.achieved_position <= bid.target_position:
        return False, "This payment got you the position you paid for, so it can't be refunded."
    if refund_deadline(payment) < now:
        return False, f"Refunds can be requested within {REFUND_WINDOW_DAYS} days of the payment."
    return True, None


def refund_preview(payment):
    """What the startup's total bid becomes if this payment is withdrawn (paise)."""
    before = ranking_total(payment.startup_id)
    return before, max(before - payment.amount_paise, 0)


def ranking_total(startup_id):
    current = _current_active_bid(startup_id)
    return current.amount_paise if current else 0


def _current_active_bid(startup_id):
    return db.session.scalars(select(Bid).where(Bid.startup_id == startup_id, Bid.status == BID_ACTIVE)
                              .order_by(Bid.amount_paise.desc())).first()


def request_refund(user, payment, reason=""):
    """Withdraw a payment from the ranking and queue it for the admin to refund."""
    rules = ranking_service.get_rules(lock=True)  # serialise with other ranking changes
    db.session.refresh(payment)
    ok, why = refund_eligibility(payment)
    if not ok:
        db.session.rollback()
        raise RefundError(why, status=409)

    current = _current_active_bid(payment.startup_id)
    before = current.amount_paise if current else 0
    after = max(before - payment.amount_paise, 0)
    if current is not None:
        if after > 0:
            current.amount_paise = after
        else:
            current.status = BID_REFUNDED
    payment.needs_refund = True
    issue = PaymentIssue(kind=ISSUE_REFUND_REQUEST, payment_id=payment.id, startup_id=payment.startup_id,
                         user_id=user.id, amount_paise=payment.amount_paise, total_before_paise=before,
                         total_after_paise=after, note=(reason or "").strip()[:1000])
    db.session.add(issue)
    db.session.flush()
    changes = ranking_service.recompute_rankings(rules)
    old_pos, new_pos = changes.get(payment.startup_id, (None, None))
    db.session.add(RankingEvent(
        startup_id=payment.startup_id, bid_id=payment.bid_id, event_type="refund_requested",
        old_position=old_pos, new_position=new_pos,
        detail=f"{_rupees(payment.amount_paise)} withdrawn for refund; total bid {_rupees(before)} → {_rupees(after)}"))
    audit("payment.refund_requested", "payment", payment.id, actor=user, issue_id=issue.id,
          amount_paise=payment.amount_paise, total_before_paise=before, total_after_paise=after)
    notify_admins("Refund requested", f"{payment.startup.name}: {_rupees(payment.amount_paise)} "
                  f"(receipt {payment.receipt}).", "/admin#refunds", "alert")
    db.session.commit()
    email_admins_about(issue)
    return issue


# ---------------------------------------------------------------------------
# "My bank was debited but the payment failed" reports (case B)
# ---------------------------------------------------------------------------

# A payment still being confirmed (created) is not reportable: the page is still waiting on Razorpay.
REPORTABLE = (PAY_FAILED, PAY_EXPIRED, PAY_CANCELLED)


def report_eligibility(payment, now=None):
    now = now or utcnow()
    if payment.status not in REPORTABLE:
        return False, "Only a payment that didn't go through can be reported."
    if issue_for(payment, ISSUE_FAILED_DEBIT) is not None:
        return False, "You've already reported this payment."
    if payment.created_at < now - timedelta(days=REPORT_WINDOW_DAYS):
        return False, f"Payments can be reported within {REPORT_WINDOW_DAYS} days."
    return True, None


def report_failed_debit(user, payment, provider_payment_id, note, screenshot=None):
    ok, why = report_eligibility(payment)
    if not ok:
        raise RefundError(why, status=409)
    provider_payment_id = (provider_payment_id or "").strip()
    if not PAY_ID_RE.match(provider_payment_id):
        raise RefundError("Enter the Razorpay payment ID from your bank SMS or Razorpay's email. "
                          "It starts with pay_ (for example pay_N8xYz12AbCdEfG).", field="provider_payment_id")
    note = (note or "").strip()
    if len(note) > 1000:
        raise RefundError("Keep the note under 1,000 characters.", field="note")
    issue = PaymentIssue(kind=ISSUE_FAILED_DEBIT, payment_id=payment.id, startup_id=payment.startup_id,
                         user_id=user.id, amount_paise=payment.amount_paise,
                         provider_payment_id=provider_payment_id, note=note)
    db.session.add(issue)
    db.session.flush()
    if screenshot is not None and screenshot.filename:
        try:
            issue.screenshot_path = save_proof_document(screenshot, f"issues/{payment.startup_id}")
        except UploadError as exc:
            db.session.rollback()
            raise RefundError(str(exc), field="screenshot") from exc
        issue.screenshot_name = secure_filename(screenshot.filename)[-120:] or "screenshot"
    audit("payment.debit_reported", "payment", payment.id, actor=user, issue_id=issue.id,
          provider_payment_id=provider_payment_id)
    notify_admins("Payment problem reported", f"{payment.startup.name}: {_rupees(payment.amount_paise)} "
                  f"(receipt {payment.receipt}) shows failed, but the founder says money was taken.",
                  "/admin#refunds", "alert")
    db.session.commit()
    email_admins_about(issue)
    return issue


# ---------------------------------------------------------------------------
# Amount mismatch (case C): raised by payment_service.confirm_payment
# ---------------------------------------------------------------------------

def open_amount_mismatch(payment, received_paise):
    """Queue a captured payment whose amount didn't match its order. Caller commits."""
    payment.needs_refund = True
    if issue_for(payment, ISSUE_AMOUNT_MISMATCH) is not None:
        return None
    issue = PaymentIssue(kind=ISSUE_AMOUNT_MISMATCH, payment_id=payment.id, startup_id=payment.startup_id,
                         user_id=payment.user_id, amount_paise=received_paise or payment.amount_paise,
                         note=f"Order was for {_rupees(payment.amount_paise)}, Razorpay captured "
                              f"{_rupees(received_paise)}. Not applied to the ranking.")
    db.session.add(issue)
    return issue


# ---------------------------------------------------------------------------
# Admin decisions
# ---------------------------------------------------------------------------

def mark_refunded(admin, issue, refund_reference, note=""):
    refund_reference = (refund_reference or "").strip()
    if not REFUND_REF_RE.match(refund_reference):
        raise RefundError("Enter the refund ID from the Razorpay dashboard (it starts with rfnd_).",
                          field="refund_reference")
    if not issue.is_open:
        raise RefundError("This case is already resolved.", status=409)
    payment = issue.payment
    if payment.status == PAY_PAID and not payment.needs_refund:
        raise RefundError("This payment still counts towards the startup's ranking, so it can't be marked "
                          "refunded. Ask the founder to request a refund first.", status=409)
    payment.status = PAY_REFUNDED
    payment.needs_refund = False
    _resolve(admin, issue, ISSUE_REFUNDED, note, refund_reference=refund_reference)
    audit("payment.refunded", "payment", payment.id, actor=admin, issue_id=issue.id,
          refund_reference=refund_reference, amount_paise=issue.amount_paise)
    _tell_founder(issue, f"{_rupees(issue.amount_paise)} refunded",
                  f"We've refunded {_rupees(issue.amount_paise)} for receipt {payment.receipt} "
                  f"(refund reference {refund_reference}). {BANK_TIMELINE}")
    db.session.commit()
    return issue


def check_with_provider(admin, issue):
    """Ask Razorpay whether the order was actually paid. Returns a message for the admin."""
    from services import payment_service  # imported here: payment_service imports this module

    if not issue.is_open:
        raise RefundError("This case is already resolved.", status=409)
    payment = issue.payment
    if payment.status == PAY_PAID:
        return "Razorpay check: this payment is already confirmed and counts towards the ranking."
    provider = payment_service.get_provider(payment.provider)
    event = provider.fetch_order_payment(payment.provider_order_id)
    if event is None or event.event_type != "payment.captured":
        audit("payment.issue_checked", "payment_issue", issue.id, actor=admin, captured=False)
        db.session.commit()
        return ("Razorpay has no successful payment for this order. If the founder's bank took money, "
                "the bank reverses it by itself: close the case with a note telling them so.")
    outcome = payment_service.confirm_payment(provider.name, event)
    issue = db.session.get(PaymentIssue, issue.id)
    payment = issue.payment
    if payment.status != PAY_PAID:
        db.session.commit()
        return f"Razorpay captured a payment, but it couldn't be applied ({outcome}). See the Payments tab."
    _resolve(admin, issue, ISSUE_APPLIED, "Razorpay confirmed the payment; it now counts towards the ranking.")
    position = payment.bid.achieved_position
    _tell_founder(issue, "Your payment went through after all",
                  f"Razorpay confirmed your {_rupees(payment.amount_paise)} payment (receipt {payment.receipt}). "
                  "It now counts towards your total bid"
                  + (f" and you're ranked #{position}." if position else "."))
    db.session.commit()
    return "Razorpay confirmed the payment. It has been applied to the startup's ranking and the founder was told."


def close_issue(admin, issue, note):
    note = (note or "").strip()
    if len(note) < 5:
        raise RefundError("Write a short note for the founder explaining the outcome.", field="resolution_note")
    if not issue.is_open:
        raise RefundError("This case is already resolved.", status=409)
    if issue.kind == ISSUE_REFUND_REQUEST:
        raise RefundError("A refund request can't be closed without a refund: the money no longer counts "
                          "towards the ranking. Refund it and mark it refunded.", status=409)
    _resolve(admin, issue, ISSUE_CLOSED, note)
    if issue.kind == ISSUE_AMOUNT_MISMATCH:
        issue.payment.needs_refund = False
    _tell_founder(issue, "Update on your payment report", f"Receipt {issue.payment.receipt}: {note}")
    db.session.commit()
    return issue


def _resolve(admin, issue, status, note, refund_reference=None):
    issue.status = status
    issue.resolution_note = (note or "").strip()[:500] or None
    issue.refund_reference = refund_reference
    issue.resolved_by_id = admin.id
    issue.resolved_at = utcnow()
    audit(f"payment_issue.{status}", "payment_issue", issue.id, actor=admin, kind=issue.kind,
          payment_id=issue.payment_id)


def _tell_founder(issue, title, body):
    link = f"/dashboard/bids/result/{issue.payment.bid_id}"
    notify_startup(issue.startup_id, title, body, link, "payment")
    user = issue.user
    if user is not None and user.is_active:
        site = current_app.config["SITE_NAME"]
        send_email(user.email, title,
                   f"Hi {user.name},\n\n{body}\n\nDetails: {url_for('bidding.result', bid_id=issue.payment.bid_id, _external=True)}"
                   f"\n\n— {site}")


def email_admins_about(issue):
    payment = issue.payment
    lines = [f"{issue.kind_label} #{issue.id}",
             f"Startup: {payment.startup.name}",
             f"Amount: {_rupees(issue.amount_paise)}",
             f"Receipt: {payment.receipt}",
             f"Razorpay order: {payment.provider_order_id}",
             f"Razorpay payment: {issue.provider_payment_id or payment.provider_payment_id or '—'}",
             f"Raised: {ist(issue.created_at)} IST"]
    if issue.kind == ISSUE_REFUND_REQUEST:
        bid = payment.bid
        got = f"#{bid.achieved_position}" if bid.achieved_position else "no paid position"
        lines += [f"Paid for: #{bid.target_position}, got {got}",
                  f"Their total bid: {_rupees(issue.total_before_paise)} → {_rupees(issue.total_after_paise)} "
                  "(already taken off the ranking)"]
    if issue.note:
        lines.append(f"Note: {issue.note}")
    body = "\n".join(lines) + (f"\n\nReview it in the admin console: "
                               f"{url_for('admin.console', _external=True, _anchor='refunds')}")
    email_admins(f"{issue.kind_label}: {payment.startup.name}, {_rupees(issue.amount_paise)}", body)


def open_issue_count():
    return db.session.scalar(select(func.count(PaymentIssue.id)).where(PaymentIssue.status == ISSUE_OPEN)) or 0

