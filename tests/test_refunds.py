"""Refunds and payment problems: a person (admin) decides, the platform keeps the record."""
import io
from datetime import timedelta

import pytest
from PIL import Image

from extensions import db
from models import AuditLog, Payment, PaymentIssue, RankingPosition, utcnow
from models.bid import BID_REFUNDED, Bid
from services.payment_service import MockProvider, ProviderEvent
from tests.conftest import login, payments_for
from tests.test_payments import _place_and_checkout, _webhook


@pytest.fixture
def mails(monkeypatch):
    sent = []

    def fake(to, subject, body):
        sent.append((to, subject, body))
        return True
    monkeypatch.setattr("services.notification_service.send_email", fake)
    monkeypatch.setattr("services.refund_service.send_email", fake)
    return sent


def _rank(startup_id):
    return db.session.scalar(db.select(RankingPosition.position).where(RankingPosition.startup_id == startup_id))


def _outbid_while_paying(app, world):
    """A pays for #1 but B's payment for #1 is confirmed first, so A lands at #2."""
    a = login(app, world.owner_a)
    a_bid, _ = _place_and_checkout(a, 1, 1100, "a" * 32)     # A: ₹500 paid, #1 needs ₹1,600
    b = login(app, world.owner_b)
    b_bid, _ = _place_and_checkout(b, 1, 1600, "b" * 32)
    assert _webhook(app, payments_for(b_bid)[0]).status_code == 200
    assert _webhook(app, payments_for(a_bid)[0]).status_code == 200
    bid = db.session.get(Bid, a_bid)
    assert bid.target_position == 1 and bid.achieved_position == 2 and bid.amount_paise == 160_000
    return a, bid, payments_for(a_bid)[0]


def test_refund_request_takes_money_off_the_ranking_and_admin_marks_it_refunded(app, world, mails):
    a, bid, payment = _outbid_while_paying(app, world)
    page = a.get(f"/dashboard/bids/result/{bid.id}").data
    assert b"get the position you paid for?" in page and b"Request a refund" in page
    assert "₹1,600 to ₹500".encode() in page   # the confirm dialog shows the drop

    response = a.post(f"/dashboard/payments/{payment.id}/refund", data={"reason": "Wanted #1 only"})
    assert response.status_code == 302
    db.session.expire_all()
    issue = db.session.scalars(db.select(PaymentIssue)).one()
    assert issue.kind == "refund_request" and issue.status == "open"
    assert (issue.total_before_paise, issue.total_after_paise) == (160_000, 50_000)
    assert db.session.get(Payment, payment.id).needs_refund
    assert db.session.get(Bid, bid.id).amount_paise == 50_000          # only the earlier ₹500 still counts
    assert _rank(world.a.id) == 4                                       # B ₹1,600, C ₹1,500, D ₹800, A ₹500
    assert [to for to, _, _ in mails] == [world.admin.email]           # the admin is emailed
    assert "Paid for: #1, got #2" in mails[0][2]
    assert b"Refund requested" in a.get(f"/dashboard/bids/result/{bid.id}").data

    # Asking twice does nothing.
    a.post(f"/dashboard/payments/{payment.id}/refund")
    assert db.session.scalar(db.select(db.func.count(PaymentIssue.id))) == 1

    admin = login(app, world.admin)
    assert b'id="refunds"' in admin.get("/admin").data
    # A refund request can't be closed without refunding: the money is already off the ranking.
    admin.post(f"/admin/payment-issues/{issue.id}/close", data={"resolution_note": "Not refunding"})
    db.session.expire_all()
    assert db.session.get(PaymentIssue, issue.id).status == "open"

    mails.clear()
    admin.post(f"/admin/payment-issues/{issue.id}/refunded", data={"refund_reference": "rfnd_TEST12345"})
    db.session.expire_all()
    issue = db.session.get(PaymentIssue, issue.id)
    assert issue.status == "refunded" and issue.refund_reference == "rfnd_TEST12345"
    payment = db.session.get(Payment, payment.id)
    assert payment.status == "refunded" and not payment.needs_refund
    assert [to for to, _, _ in mails] == [world.owner_a.email] and "rfnd_TEST12345" in mails[0][2]
    assert b"Payment refunded" in a.get(f"/dashboard/bids/result/{bid.id}").data
    assert a.get(f"/api/bids/{bid.id}").get_json()["bid"]["refunded"] is True
    actions = set(db.session.scalars(db.select(AuditLog.action)))
    assert {"payment.refund_requested", "payment.refunded", "payment_issue.refunded"} <= actions


def test_refunding_a_first_bid_removes_it_from_the_ranking(app, world, mails):
    b = login(app, world.owner_b)
    first, _ = _place_and_checkout(b, 1, 1600, "c" * 32)
    # While B pays, D's ₹1,700 total is confirmed first, so B lands at #2.
    d_bid = Bid(startup_id=world.d.id, target_position=1, amount_paise=170_000, charge_paise=90_000,
                status="active", idempotency_key="d" * 32, paid_at=utcnow())
    db.session.add(d_bid)
    db.session.commit()
    assert _webhook(app, payments_for(first)[0]).status_code == 200
    bid = db.session.get(Bid, first)
    assert bid.achieved_position == 2

    b.post(f"/dashboard/payments/{payments_for(first)[0].id}/refund")
    db.session.expire_all()
    assert db.session.get(Bid, first).status == BID_REFUNDED and _rank(world.b.id) is None


def test_no_refund_when_the_position_was_reached_or_the_window_passed(app, world, mails):
    a = login(app, world.owner_a)
    bid_id, _ = _place_and_checkout(a, 2, 400, "e" * 32)
    payment = payments_for(bid_id)[0]
    _webhook(app, payment)
    assert db.session.get(Bid, bid_id).achieved_position == 2
    assert b"Request a refund" not in a.get(f"/dashboard/bids/result/{bid_id}").data
    a.post(f"/dashboard/payments/{payment.id}/refund")
    assert db.session.scalar(db.select(db.func.count(PaymentIssue.id))) == 0

    a2, bid, late = _outbid_while_paying_after(app, world)
    late.paid_at = utcnow() - timedelta(days=8)
    db.session.commit()
    a2.post(f"/dashboard/payments/{late.id}/refund")
    assert db.session.scalar(db.select(db.func.count(PaymentIssue.id))) == 0


def _outbid_while_paying_after(app, world):
    """Same race as _outbid_while_paying, run after A already holds #2."""
    a = login(app, world.owner_a)
    a_bid, _ = _place_and_checkout(a, 1, 700, "f" * 32)       # A: ₹900 paid, #1 needs ₹1,600
    b = login(app, world.owner_b)
    b_bid, _ = _place_and_checkout(b, 1, 1600, "g" * 32)
    _webhook(app, payments_for(b_bid)[0])
    _webhook(app, payments_for(a_bid)[0])
    bid = db.session.get(Bid, a_bid)
    assert bid.achieved_position == 2
    return a, bid, payments_for(a_bid)[0]


def _png():
    buf = io.BytesIO()
    Image.new("RGB", (40, 40), "white").save(buf, "PNG")
    buf.seek(0)
    return buf


def test_failed_payment_debit_report_checked_with_razorpay(app, world, mails, monkeypatch):
    a = login(app, world.owner_a)
    bid_id, _ = _place_and_checkout(a, 2, 400, "h" * 32)
    payment = payments_for(bid_id)[0]
    _webhook(app, payment, outcome="failed")
    page = a.get(f"/dashboard/bids/result/{bid_id}").data
    assert b"Payment failed" in page and b"no money was taken" in page

    a.post(f"/dashboard/payments/{payment.id}/report", data={"provider_payment_id": "12345"})
    assert db.session.scalar(db.select(db.func.count(PaymentIssue.id))) == 0   # needs a pay_ ID
    a.post(f"/dashboard/payments/{payment.id}/report", content_type="multipart/form-data",
           data={"provider_payment_id": "pay_ABC123xyz", "note": "₹400 left my account",
                 "screenshot": (_png(), "debit.png")})
    issue = db.session.scalars(db.select(PaymentIssue)).one()
    assert issue.kind == "failed_debit" and issue.screenshot_path and issue.provider_payment_id == "pay_ABC123xyz"
    assert [to for to, _, _ in mails] == [world.admin.email]

    # The screenshot is private: the startup's owners and admins only.
    shot = f"/dashboard/payment-issues/{issue.id}/screenshot"
    assert login(app, world.owner_b).get(shot).status_code == 404
    admin = login(app, world.admin)
    assert admin.get(shot).status_code == 200

    # Razorpay did capture it after all: "Check with Razorpay" applies it to the ranking.
    def captured(self, order_id):
        return ProviderEvent("reconcile:pay_ABC123xyz", "payment.captured", order_id, "pay_ABC123xyz",
                             40_000, "INR", "upi", None)
    monkeypatch.setattr(MockProvider, "fetch_order_payment", captured)
    mails.clear()
    admin.post(f"/admin/payment-issues/{issue.id}/check")
    db.session.expire_all()
    assert db.session.get(PaymentIssue, issue.id).status == "applied"
    assert db.session.get(Payment, payment.id).status == "paid" and _rank(world.a.id) == 2
    assert world.owner_a.email in [to for to, _, _ in mails]


def test_debit_report_closed_when_razorpay_has_nothing(app, world, mails):
    a = login(app, world.owner_a)
    bid_id, _ = _place_and_checkout(a, 2, 400, "i" * 32)
    payment = payments_for(bid_id)[0]
    _webhook(app, payment, outcome="failed")
    a.post(f"/dashboard/payments/{payment.id}/report", data={"provider_payment_id": "pay_NOPE12345"})
    issue = db.session.scalars(db.select(PaymentIssue)).one()

    admin = login(app, world.admin)
    admin.post(f"/admin/payment-issues/{issue.id}/check")   # the mock provider has no captured payment
    db.session.expire_all()
    assert db.session.get(PaymentIssue, issue.id).status == "open"
    mails.clear()
    admin.post(f"/admin/payment-issues/{issue.id}/close",
               data={"resolution_note": "Razorpay shows no payment; your bank will reverse the debit."})
    db.session.expire_all()
    assert db.session.get(PaymentIssue, issue.id).status == "closed"
    assert mails and "bank will reverse" in mails[0][2]
    assert b"bank will reverse" in a.get(f"/dashboard/bids/result/{bid_id}").data


def test_amount_mismatch_goes_to_the_refund_queue(app, world, mails):
    a = login(app, world.owner_a)
    bid_id, _ = _place_and_checkout(a, 2, 400, "j" * 32)
    payment = payments_for(bid_id)[0]
    _webhook(app, payment, amount=39_900)
    issue = db.session.scalars(db.select(PaymentIssue)).one()
    assert issue.kind == "amount_mismatch" and issue.amount_paise == 39_900
    assert db.session.get(Payment, payment.id).needs_refund and _rank(world.a.id) == 3
    assert mails and mails[0][0] == world.admin.email


def test_payment_still_confirming_cannot_be_reported(app, world, mails):
    a = login(app, world.owner_a)
    bid_id, _ = _place_and_checkout(a, 2, 400, "k" * 32)
    payment = payments_for(bid_id)[0]
    assert payment.status == "created"
    assert b"Money taken from your bank anyway?" not in a.get(f"/dashboard/bids/result/{bid_id}").data
    a.post(f"/dashboard/payments/{payment.id}/report", data={"provider_payment_id": "pay_ABC123xyz"})
    assert db.session.scalar(db.select(db.func.count(PaymentIssue.id))) == 0
