"""Private bidding dashboard (startup owners only).

Bid amounts never leave these owner-scoped endpoints. Competitor identities
are never included in any response.
"""

from flask import Blueprint, abort, flash, jsonify, redirect, render_template, request, send_file, url_for
from flask_login import current_user, login_required
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError

from extensions import db, limiter
from models import Bid, Payment, PaymentIssue, RankingPosition, utcnow
from models.bid import BID_PENDING
from models.payment import PAY_CREATED, PAY_PAID
from models.user import ROLE_STARTUP_OWNER
from routes.dashboard import view_stats
from services import bidding_service, payment_service, ranking_service, refund_service
from services.bidding_service import BidError
from utils.security import json_error, require_owned_startup, roles_required
from utils.uploads import proof_document_abspath
from utils.validation import to_int

bp = Blueprint("bidding", __name__)

owner_only = roles_required(ROLE_STARTUP_OWNER)


def _own_bid_or_404(bid_id, startup):
    bid = db.session.get(Bid, bid_id)
    if bid is None or bid.startup_id != startup.id:
        abort(404)
    return bid


def _my_rank():
    startup = current_user.primary_startup
    if startup is None:
        return None
    return db.session.scalar(select(RankingPosition.position).where(RankingPosition.startup_id == startup.id))


# ---- Pages ----------------------------------------------------------------

@bp.route("/dashboard/bids")
@login_required
@owner_only
def manage():
    startup = require_owned_startup(owner=True)
    return render_template("bidding.html", startup=startup, active="bids")


@bp.route("/dashboard/bids/review")
@login_required
@owner_only
def review():
    startup = require_owned_startup(owner=True)
    rules = ranking_service.get_rules()
    try:
        position = to_int(request.args.get("position", ""))
        if position is None:
            raise ValueError("position")
        amount = bidding_service.parse_amount_rupees(request.args.get("amount", ""))  # what to pay now
        quote = bidding_service.validate_bid(startup, position, amount * 100, rules)
    except (ValueError, BidError) as exc:
        flash(getattr(exc, "message", "Choose a position and enter a valid amount."), "error")
        return redirect(url_for("bidding.manage"))
    current_position, _ = bidding_service.current_position(startup.id)
    return render_template("bid_review.html", startup=startup, position=position, amount=amount,
                           minimum_total=quote["minimum_total"] // 100, paid_total=quote["paid_total"] // 100,
                           new_total=quote["new_total"] // 100, rules=rules, current_position=current_position,
                           active="bids")


@bp.route("/dashboard/bids/history")
@login_required
@owner_only
def history():
    startup = require_owned_startup(owner=True)
    return render_template("bid_history.html", startup=startup, active="history")


@bp.route("/dashboard/bids/result/<int:bid_id>")
@login_required
@owner_only
def result(bid_id):
    startup = require_owned_startup(owner=True)
    bid = _own_bid_or_404(bid_id, startup)
    outcome = request.args.get("outcome")
    payment = bid.latest_payment
    help_ctx = {}
    if payment is not None:
        refund_ok, _ = refund_service.refund_eligibility(payment)
        report_ok, _ = refund_service.report_eligibility(payment)
        before, after = refund_service.refund_preview(payment) if refund_ok else (None, None)
        help_ctx = {"refund_ok": refund_ok, "report_ok": report_ok and payment.provider != "mock",
                    "refund_deadline": refund_service.refund_deadline(payment),
                    "total_before": before, "total_after": after, "issue": refund_service.issue_for(payment)}
    return render_template("bid_result.html", startup=startup, bid=bid, outcome=outcome, active="bids",
                           payment=payment, refund_window=refund_service.REFUND_WINDOW_DAYS,
                           review_promise=refund_service.REVIEW_PROMISE, bank_timeline=refund_service.BANK_TIMELINE,
                           **help_ctx)


def _own_payment_or_404(payment_id, startup):
    payment = db.session.get(Payment, payment_id)
    if payment is None or payment.startup_id != startup.id:
        abort(404)
    return payment


@bp.post("/dashboard/payments/<int:payment_id>/refund")
@login_required
@owner_only
@limiter.limit("10 per hour")
def request_refund(payment_id):
    startup = require_owned_startup(owner=True)
    payment = _own_payment_or_404(payment_id, startup)
    try:
        refund_service.request_refund(current_user, payment, request.form.get("reason", ""))
    except refund_service.RefundError as exc:
        flash(exc.message, "error")
    else:
        flash(f"Refund requested. {refund_service.REVIEW_PROMISE}", "success")
    return redirect(url_for("bidding.result", bid_id=payment.bid_id))


@bp.post("/dashboard/payments/<int:payment_id>/report")
@login_required
@owner_only
@limiter.limit("10 per hour")
def report_debit(payment_id):
    startup = require_owned_startup(owner=True)
    payment = _own_payment_or_404(payment_id, startup)
    try:
        refund_service.report_failed_debit(current_user, payment, request.form.get("provider_payment_id"),
                                           request.form.get("note"), request.files.get("screenshot"))
    except refund_service.RefundError as exc:
        db.session.rollback()
        flash(exc.message, "error")
    else:
        flash(f"Thanks, we've received your report. {refund_service.REVIEW_PROMISE}", "success")
    return redirect(url_for("bidding.result", bid_id=payment.bid_id))


@bp.get("/dashboard/payment-issues/<int:issue_id>/screenshot")
@login_required
def issue_screenshot(issue_id):
    """The screenshot attached to a payment report: the startup's owners and admins only."""
    issue = db.session.get(PaymentIssue, issue_id)
    if issue is None:
        abort(404)
    if not current_user.is_admin:
        membership = current_user.primary_membership
        if membership is None or membership.startup_id != issue.startup_id or membership.role != "owner":
            abort(404)
    path = proof_document_abspath(issue.screenshot_path)
    if path is None:
        abort(404)
    response = send_file(path, as_attachment=True, download_name=issue.screenshot_name or "screenshot", max_age=0)
    response.headers["Cache-Control"] = "private, no-store"
    return response


# ---- API --------------------------------------------------------------------

@bp.get("/api/dashboard/bids")
@login_required
@owner_only
def api_board():
    startup = require_owned_startup(owner=True)
    if bidding_service.expire_stale_checkouts(startup.id):
        db.session.commit()
    board = bidding_service.position_board(startup, user=current_user)
    recent = db.session.scalars(select(Bid).where(Bid.startup_id == startup.id)
                                .order_by(Bid.created_at.desc()).limit(5)).all()
    rank = board["current_position"]
    stats = view_stats(startup.id)
    return jsonify({
        "ok": True,
        "startup": {"id": startup.id, "name": startup.name, "status": startup.status},
        "board": board,
        "summary": {"current_position": rank, "current_bid": board["current_bid"],
                    "views": stats["views"], "views_change_pct": stats["change_pct"]},
        "recent": [bidding_service.serialize_bid(b, rank if b.status == "active" else None) for b in recent],
        "email_verified": current_user.is_verified,
    })


@bp.post("/api/bids")
@login_required
@owner_only
@limiter.limit("10 per minute; 60 per hour")
def api_create():
    startup = require_owned_startup(owner=True)
    payload = request.get_json(silent=True) or {}
    position = payload.get("position")
    if isinstance(position, str):
        position = to_int(position, default=position)  # left as text, it fails validation cleanly
    try:
        bid, created = bidding_service.create_bid(current_user, startup, position, payload.get("amount"),
                                                  payload.get("idempotency_key"))
    except BidError as exc:
        db.session.rollback()
        return json_error(exc.message, exc.status, field=exc.field, **exc.data)
    except IntegrityError:
        # Two identical requests raced (double click, retry): the unique
        # idempotency key let only one through. SQLite reports this instead
        # of waiting on the rules lock as PostgreSQL does.
        db.session.rollback()
        return json_error("Another request for this bid was being processed. Reload the page to see your bid.", 409)
    return jsonify({"ok": True, "created": created, "bid": bidding_service.serialize_bid(bid)}), (201 if created else 200)


@bp.get("/api/bids/history")
@login_required
@owner_only
def api_history():
    startup = require_owned_startup(owner=True)
    page = max(to_int(request.args.get("page", "1"), default=1, max_value=100_000), 1)
    per_page = 10
    status = request.args.get("status")
    query = select(Bid).where(Bid.startup_id == startup.id)
    if status in ("active", "pending_payment", "superseded", "expired", "cancelled", "failed", "refunded"):
        query = query.where(Bid.status == status)
    total = db.session.scalar(select(func.count()).select_from(query.subquery()))
    bids = db.session.scalars(query.order_by(Bid.created_at.desc())
                              .limit(per_page).offset((page - 1) * per_page)).all()
    rank = _my_rank()
    paid_total = db.session.scalar(
        select(func.coalesce(func.sum(Payment.amount_paise), 0))
        .where(Payment.startup_id == startup.id, Payment.status == PAY_PAID))
    return jsonify({
        "ok": True,
        "items": [bidding_service.serialize_bid(b, rank if b.status == "active" else None) for b in bids],
        "page": page, "pages": max((total + per_page - 1) // per_page, 1), "total": total,
        "paid_total": int(paid_total) // 100,
    })


@bp.get("/api/bids/<int:bid_id>")
@login_required
@owner_only
@limiter.limit("40 per minute")
def api_bid(bid_id):
    startup = require_owned_startup(owner=True)
    bid = _own_bid_or_404(bid_id, startup)
    payment = bid.latest_payment
    # Webhook not here yet? Ask the provider directly (server-to-server).
    if (payment and payment.status == PAY_CREATED and payment.provider != "mock"
            and (utcnow() - payment.created_at).total_seconds() > 20):
        payment_service.reconcile(payment)
        db.session.refresh(bid)
    rank = _my_rank()
    return jsonify({"ok": True, "bid": bidding_service.serialize_bid(bid, rank if bid.status == "active" else None)})


@bp.post("/api/bids/<int:bid_id>/cancel")
@login_required
@owner_only
def api_cancel(bid_id):
    startup = require_owned_startup(owner=True)
    bid = _own_bid_or_404(bid_id, startup)
    if bid.status != BID_PENDING:
        return jsonify({"ok": True, "bid": bidding_service.serialize_bid(bid)})
    try:
        bidding_service.cancel_bid(current_user, bid)
    except BidError as exc:
        db.session.rollback()
        return json_error(exc.message, exc.status)
    return jsonify({"ok": True, "bid": bidding_service.serialize_bid(bid)})
