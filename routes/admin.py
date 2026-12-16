"""Admin console. Every state-changing action is audit-logged."""
from flask import Blueprint, abort, flash, redirect, render_template, request, url_for
from flask_login import current_user, login_required
from sqlalchemy import func, select

from extensions import db, limiter
from models import (AuditLog, Bid, InvestorProfile, IntroductionRequest, Payment, PaymentIssue, PlatformSetting,
                    RankingPosition, Startup, User, WebhookEvent, utcnow)
from models.startup import STATUS_DRAFT, STATUS_PUBLISHED
from models.user import ROLE_ADMIN, ROLE_INVESTOR, ROLES
from services import payment_service, ranking_service, refund_service
from services.audit_service import audit
from services.notification_service import notify, notify_startup
from utils.security import roles_required
from utils.validation import ValidationError, Validator

bp = Blueprint("admin", __name__, url_prefix="/admin")

admin_only = roles_required(ROLE_ADMIN)


@bp.route("")
@login_required
@admin_only
def console():
    def count(model, *where):
        return db.session.scalar(select(func.count()).select_from(model).where(*where))

    stats = {
        "users": count(User),
        "startups": count(Startup, Startup.status == STATUS_PUBLISHED),
        "unlisted": count(Startup, Startup.status != STATUS_PUBLISHED),
        "intros": count(IntroductionRequest),
        "revenue": int(db.session.scalar(select(func.coalesce(func.sum(Payment.amount_paise), 0))
                                         .where(Payment.status == "paid"))) // 100,
        "active_bids": count(Bid, Bid.status == "active"),
    }
    startups = db.session.scalars(select(Startup).order_by(Startup.created_at.desc()).limit(200)).all()
    ranking = db.session.scalars(select(RankingPosition).order_by(RankingPosition.position)).all()
    payments = db.session.scalars(select(Payment).order_by(Payment.created_at.desc()).limit(50)).all()
    webhooks = db.session.scalars(select(WebhookEvent).order_by(WebhookEvent.received_at.desc()).limit(30)).all()
    users = db.session.scalars(select(User).order_by(User.created_at.desc()).limit(50)).all()
    logs = db.session.scalars(select(AuditLog).order_by(AuditLog.created_at.desc()).limit(60)).all()
    intros = db.session.scalars(select(IntroductionRequest)
                                .order_by(IntroductionRequest.created_at.desc()).limit(300)).all()
    issues = db.session.scalars(select(PaymentIssue).order_by((PaymentIssue.status == "open").desc(),
                                                               PaymentIssue.created_at.desc()).limit(200)).all()
    stats["open_issues"] = sum(1 for i in issues if i.is_open)
    settings = {key: PlatformSetting.get_bool(key) for key in PlatformSetting.DEFAULTS}
    investors = db.session.scalars(select(InvestorProfile).join(User, User.id == InvestorProfile.user_id)
                                   .where(User.active.is_(True))
                                   .order_by(InvestorProfile.is_verified, InvestorProfile.created_at.desc())).all()
    stats["unverified_investors"] = sum(1 for i in investors if not i.is_verified)
    return render_template("admin.html", stats=stats, startups=startups, ranking=ranking,
                           payments=payments, webhooks=webhooks, users=users, logs=logs,
                           rules=ranking_service.get_rules(), settings=settings, roles=ROLES, investors=investors,
                           intros=intros, issues=issues)


@bp.post("/startups/<int:startup_id>/action")
@login_required
@admin_only
@limiter.limit("120 per hour")
def startup_action(startup_id):
    startup = db.session.get(Startup, startup_id) or abort(404)
    action = request.form.get("action")
    affects_ranking = False
    if action == "publish":
        startup.status = STATUS_PUBLISHED
        startup.published_at = startup.published_at or utcnow()
        startup.rejection_reason = None
        notify_startup(startup.id, "Your startup is live again", f"{startup.name} is listed publicly.",
                       f"/startups/{startup.slug}", "review")
        affects_ranking = True
    elif action == "unpublish":
        startup.status = STATUS_DRAFT
        notify_startup(startup.id, "Your listing was taken down",
                       "An administrator removed your startup from the directory. Contact support for details.",
                       "/dashboard", "review")
        affects_ranking = True
    elif action in ("pick", "unpick"):
        startup.investor_pick = action == "pick"
    else:
        abort(400)
    audit(f"admin.startup.{action}", "startup", startup.id, actor=current_user)
    if affects_ranking:
        ranking_service.recompute_rankings(ranking_service.get_rules(lock=True))
    db.session.commit()
    flash(f"{startup.name}: {action} done.", "success")
    return redirect(request.referrer or url_for("admin.console"))


@bp.post("/investors/<int:investor_id>/action")
@login_required
@admin_only
@limiter.limit("120 per hour")
def investor_action(investor_id):
    profile = db.session.get(InvestorProfile, investor_id) or abort(404)
    action = request.form.get("action")
    if action not in ("verify", "unverify"):
        abort(400)
    profile.is_verified = action == "verify"
    if profile.is_verified:
        notify(profile.user_id, "Your investor profile is verified",
               "Founders now see a Verified investor badge on your introduction requests.", "/investors", "review")
    audit(f"admin.investor.{action}", "investor_profile", profile.id, actor=current_user, firm=profile.firm_name)
    db.session.commit()
    flash(f"{profile.firm_name}: {'verified' if profile.is_verified else 'verification removed'}.", "success")
    return redirect(url_for("admin.console") + "#investors")


@bp.post("/rules")
@login_required
@admin_only
def update_rules():
    v = Validator(request.form)
    v.integer("opening_bid", "Opening bid", required=True, min_value=1, max_value=10_00_000)
    v.integer("increment", "Increment", required=True, min_value=1, max_value=10_00_000)
    v.integer("max_bid", "Maximum single payment", required=True, min_value=1, max_value=1_00_00_000)
    v.integer("max_positions", "Paid positions", required=True, min_value=1, max_value=50)
    v.integer("checkout_ttl_minutes", "Checkout window", required=True, min_value=5, max_value=120)
    v.boolean("bidding_enabled")
    try:
        data = v.check()
    except ValidationError as exc:
        flash("Rules not saved: " + "; ".join(exc.errors.values()), "error")
        return redirect(url_for("admin.console") + "#rules")
    rules = ranking_service.get_rules(lock=True)
    # Bids are placed in ₹100 steps, so the opening bid and the increment must
    # be multiples of ₹100 (₹150 would silently become ₹200 on the board).
    problems = [f"{label} must be a multiple of ₹100." for field, label in
                (("opening_bid", "Opening bid"), ("increment", "Increment")) if data[field] % 100]
    if data["max_bid"] < data["opening_bid"]:
        problems.append("Maximum single payment can't be lower than the opening bid.")
    # Shrinking the board must never push out startups that already paid.
    occupied = db.session.scalar(select(func.count()).select_from(RankingPosition)) or 0
    if data["max_positions"] < occupied:
        problems.append(f"Paid positions can't be fewer than the {occupied} currently held by paying startups.")
    if problems:
        db.session.rollback()
        flash("Rules not saved: " + "; ".join(problems), "error")
        return redirect(url_for("admin.console") + "#rules")
    before = rules.to_dict()
    rules.opening_bid_paise = data["opening_bid"] * 100
    rules.increment_paise = data["increment"] * 100
    rules.max_bid_paise = data["max_bid"] * 100
    rules.max_positions = data["max_positions"]
    rules.checkout_ttl_minutes = data["checkout_ttl_minutes"]
    rules.bidding_enabled = data["bidding_enabled"]
    rules.updated_by_id = current_user.id
    ranking_service.recompute_rankings(rules)
    audit("admin.bidding_rules.updated", "bidding_rules", 1, actor=current_user, before=before, after=rules.to_dict())
    db.session.commit()
    flash("Bidding rules updated.", "success")
    return redirect(url_for("admin.console") + "#rules")


@bp.post("/settings")
@login_required
@admin_only
def update_settings():
    changes = {}
    for key in PlatformSetting.DEFAULTS:
        value = "true" if request.form.get(key) else "false"
        PlatformSetting.set(key, value)
        changes[key] = value
    audit("admin.settings.updated", "platform_settings", None, actor=current_user, **changes)
    db.session.commit()
    flash("Platform settings saved.", "success")
    return redirect(url_for("admin.console") + "#settings")


@bp.post("/users/<int:user_id>/update")
@login_required
@admin_only
def update_user(user_id):
    user = db.session.get(User, user_id) or abort(404)
    if user.id == current_user.id:
        flash("You can't change your own account here.", "error")
        return redirect(url_for("admin.console") + "#users")
    action = request.form.get("action")
    if action == "toggle_active":
        user.active = not user.active
    elif action == "set_role" and request.form.get("role") in ROLES:
        role = request.form["role"]
        if role != user.role and user.memberships:
            # A startup member's pages and permissions depend on their role;
            # switching it left them half founder, half investor.
            flash(f"{user.email} is on a startup team. Remove them from the team before changing their role.", "error")
            return redirect(url_for("admin.console") + "#users")
        user.role = role
        if role == ROLE_INVESTOR and user.investor_profile is None:
            # Investor pages need a profile; start one the investor can complete.
            db.session.add(InvestorProfile(user_id=user.id, firm_name=user.name[:120]))
    else:
        abort(400)
    audit(f"admin.user.{action}", "user", user.id, actor=current_user, active=user.active, role=user.role)
    db.session.commit()
    flash(f"Updated {user.email}.", "success")
    return redirect(url_for("admin.console") + "#users")


@bp.post("/rankings/recompute")
@login_required
@admin_only
def recompute():
    changes = ranking_service.recompute_rankings(ranking_service.get_rules(lock=True))
    audit("admin.rankings.recomputed", "ranking", None, actor=current_user, changes=len(changes))
    db.session.commit()
    flash(f"Rankings rebuilt ({len(changes)} changes).", "success")
    return redirect(url_for("admin.console") + "#ranking")


@bp.post("/payments/<int:payment_id>/reconcile")
@login_required
@admin_only
def reconcile(payment_id):
    payment = db.session.get(Payment, payment_id) or abort(404)
    status = payment_service.reconcile(payment)
    audit("admin.payment.reconciled", "payment", payment.id, actor=current_user, status=status)
    db.session.commit()
    flash(f"Payment {payment.receipt}: {status}.", "info")
    return redirect(url_for("admin.console") + "#payments")


# ---- Refunds & payment problems (a person decides; money moves in Razorpay) ----

def _issue_action(issue_id, action):
    issue = db.session.get(PaymentIssue, issue_id) or abort(404)
    try:
        message = action(issue)
    except refund_service.RefundError as exc:
        db.session.rollback()
        flash(exc.message, "error")
    else:
        flash(message, "success")
    return redirect(url_for("admin.console") + "#refunds")


@bp.post("/payment-issues/<int:issue_id>/refunded")
@login_required
@admin_only
def issue_refunded(issue_id):
    def act(issue):
        refund_service.mark_refunded(current_user, issue, request.form.get("refund_reference"),
                                     request.form.get("resolution_note", ""))
        return f"Marked refunded. {issue.startup.name} has been told."
    return _issue_action(issue_id, act)


@bp.post("/payment-issues/<int:issue_id>/check")
@login_required
@admin_only
def issue_check(issue_id):
    return _issue_action(issue_id, lambda issue: refund_service.check_with_provider(current_user, issue))


@bp.post("/payment-issues/<int:issue_id>/close")
@login_required
@admin_only
def issue_close(issue_id):
    def act(issue):
        refund_service.close_issue(current_user, issue, request.form.get("resolution_note"))
        return "Case closed. The founder has been told."
    return _issue_action(issue_id, act)
