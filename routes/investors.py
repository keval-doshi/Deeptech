"""Investor directory, investor workspace and introduction requests."""
from flask import Blueprint, abort, current_app, jsonify, render_template, request, url_for
from flask_login import current_user, login_required
from sqlalchemy import or_, select
from sqlalchemy.exc import IntegrityError

from extensions import db, limiter
from models import Category, InvestorProfile, IntroductionRequest, SavedStartup, Startup, User, utcnow
from models.investor import INVESTOR_TYPES
from models.startup import STATUS_PUBLISHED
from models.user import ROLE_INVESTOR
from services import ranking_service
from services.audit_service import audit
from services.notification_service import notify, notify_startup, send_email
from utils.formatting import ist
from utils.security import json_error, roles_required
from utils.validation import ValidationError, Validator, like_escape, to_int

bp = Blueprint("investors", __name__)


@bp.route("/investors")
def workspace():
    categories = db.session.scalars(select(Category).order_by(Category.sort_order)).all()
    profile = None
    if current_user.is_authenticated and current_user.is_investor:
        profile = current_user.investor_profile
    return render_template("investors.html", profile=profile, categories=categories,
                           investor_types=INVESTOR_TYPES)


@bp.get("/api/investors")
@limiter.limit("60 per minute")
def api_list():
    # Deactivated and deleted accounts drop out of the directory.
    query = select(InvestorProfile).join(User, User.id == InvestorProfile.user_id).where(User.active.is_(True))
    term = (request.args.get("q") or "").strip()[:80]
    if term:
        pattern = f"%{like_escape(term)}%"
        query = query.where(or_(InvestorProfile.firm_name.ilike(pattern, escape="\\"),
                                InvestorProfile.thesis.ilike(pattern, escape="\\"),
                                InvestorProfile.city.ilike(pattern, escape="\\")))
    investor_type = request.args.get("type")
    if investor_type in INVESTOR_TYPES:
        query = query.where(InvestorProfile.investor_type == investor_type)
    category = request.args.get("category")
    if category:
        query = query.where(InvestorProfile.categories.any(Category.slug == category))
    items = db.session.scalars(query.order_by(InvestorProfile.is_verified.desc(),
                                              InvestorProfile.firm_name).limit(60)).all()
    return jsonify({"ok": True, "items": [i.to_public() for i in items]})


@bp.get("/api/investors/me")
@login_required
@roles_required(ROLE_INVESTOR)
def api_me():
    profile = current_user.investor_profile
    saved = db.session.scalars(
        select(SavedStartup).join(Startup, Startup.id == SavedStartup.startup_id)
        .where(SavedStartup.user_id == current_user.id, Startup.status == STATUS_PUBLISHED)
        .order_by(SavedStartup.created_at.desc())).all()
    intros = db.session.scalars(
        select(IntroductionRequest).where(IntroductionRequest.investor_id == profile.id)
        .order_by(IntroductionRequest.created_at.desc())).all()
    category_ids = [c.id for c in profile.categories]
    recommended_query = select(Startup).where(Startup.status == STATUS_PUBLISHED)
    if category_ids:
        recommended_query = recommended_query.where(Startup.category_id.in_(category_ids))
    recommended = db.session.scalars(
        recommended_query.order_by(Startup.published_at.desc()).limit(6)).all()
    ranking = ranking_service.public_ranking()
    saved_ids = {s.startup_id for s in saved}
    return jsonify({
        "ok": True,
        "profile": {**profile.to_public(), "category_ids": category_ids,
                    "check_min_inr": profile.check_min_inr, "check_max_inr": profile.check_max_inr},
        "saved": [s.startup.to_card(rank=ranking.get(s.startup_id), saved=True) for s in saved],
        "introductions": [i.to_dict() for i in intros],
        "recommended": [s.to_card(rank=ranking.get(s.id), saved=s.id in saved_ids) for s in recommended],
    })


@bp.put("/api/investors/me")
@login_required
@roles_required(ROLE_INVESTOR)
def api_update_me():
    profile = current_user.investor_profile
    payload = request.get_json(silent=True) or {}
    v = Validator(payload)
    v.text("firm_name", "Firm name", min_len=2, max_len=120)
    v.choice("investor_type", "Investor type", INVESTOR_TYPES)
    v.text("thesis", "Investment thesis", required=False, max_len=600, multiline=True)
    v.url("website", "Website").text("city", "City", required=False, max_len=80)
    v.integer("check_min_inr", "Minimum cheque", min_value=0, max_value=10**12)
    v.integer("check_max_inr", "Maximum cheque", min_value=0, max_value=10**12)
    v.text("stages", "Stages", required=False, max_len=120)
    low, high = v.clean.get("check_min_inr") or 0, v.clean.get("check_max_inr") or 0
    if high and low > high:
        v.errors.setdefault("check_min_inr", "Minimum cheque can't be more than the maximum cheque.")
    try:
        data = v.check()
    except ValidationError as exc:
        return json_error("Please fix the highlighted fields.", 400, errors=exc.errors)
    for field in ("firm_name", "investor_type", "thesis", "website", "city", "stages"):
        setattr(profile, field, data.get(field) or ("" if field in ("thesis", "city", "stages") else None))
    profile.check_min_inr = data.get("check_min_inr") or 0
    profile.check_max_inr = data.get("check_max_inr") or 0
    raw_ids = payload.get("category_ids") or []
    ids = [n for n in (to_int(i if isinstance(i, int) else str(i)) for i in raw_ids) if n is not None][:20]
    profile.categories = db.session.scalars(select(Category).where(Category.id.in_(ids))).all() if ids else []
    db.session.commit()
    return jsonify({"ok": True, "profile": profile.to_public()})


@bp.post("/api/introduction-requests")
@login_required
@roles_required(ROLE_INVESTOR)
@limiter.limit("20 per hour")
def api_create_intro():
    if not current_user.is_verified:
        return json_error("Verify your email before requesting introductions.", 403)
    payload = request.get_json(silent=True) or {}
    v = Validator(payload).text("message", "Message", min_len=20, max_len=1000, multiline=True)
    v.integer("startup_id", "Startup", required=True, min_value=1)
    try:
        data = v.check()
    except ValidationError as exc:
        return json_error("Please fix the highlighted fields.", 400, errors=exc.errors)
    startup = db.session.get(Startup, data["startup_id"])
    if startup is None or not startup.is_public:
        return json_error("Startup not found.", 404)
    profile = current_user.investor_profile
    intro = db.session.scalars(select(IntroductionRequest).where(
        IntroductionRequest.investor_id == profile.id, IntroductionRequest.startup_id == startup.id)).first()
    again = intro is not None
    if intro is not None and not intro.can_ask_again:
        if intro.status == "declined":
            return json_error(f"{startup.name} declined your earlier request. You can ask again from "
                              f"{ist(intro.ask_again_from, '%d %b %Y')}.", 409)
        return json_error("You've already requested an introduction to this startup.", 409)
    if intro is not None:  # an old decline: the same request row is reopened
        intro.status, intro.message = "pending", data["message"]
        intro.created_at, intro.responded_at = utcnow(), None
    else:
        intro = IntroductionRequest(investor_id=profile.id, startup_id=startup.id, message=data["message"])
        db.session.add(intro)
    try:
        db.session.flush()
    except IntegrityError:
        db.session.rollback()
        return json_error("You've already requested an introduction to this startup.", 409)
    notify_startup(startup.id, "New introduction request",
                   f"{current_user.investor_profile.firm_name} would like to connect.", "/dashboard#introductions",
                   "intro")
    audit("intro.requested", "introduction_request", intro.id, actor=current_user, startup_id=startup.id,
          again=again)
    db.session.commit()
    emailed = _email_new_request(intro)
    audit("intro.request_emailed", "introduction_request", intro.id, actor=current_user, recipients=emailed)
    db.session.commit()
    return jsonify({"ok": True, "introduction": intro.to_dict()}), 201


def _email_new_request(intro):
    """Tell the startup's team by email (not only the in-app bell), so a request isn't missed.
    The investor's email stays private until the request is accepted."""
    site = current_app.config["SITE_NAME"]
    investor, startup = intro.investor, intro.startup
    link = url_for("dashboard.overview", _external=True, _anchor="introductions")
    badge = "Verified investor" if investor.is_verified else "Not yet verified by our team"
    sent = 0
    for member in startup.members:
        user = member.user
        if not user.is_active:
            continue
        delivered = send_email(
            user.email, f"{investor.firm_name} wants an introduction to {startup.name}",
            f"Hi {user.name},\n\n"
            f"{investor.firm_name} ({investor.investor_type}, {badge}) asked to connect with {startup.name}.\n\n"
            f"Their message: {intro.message}\n\n"
            f"Accept or decline here: {link}\n\n"
            f"Your contact details are shared only if you accept, and then we email both of you.\n\n— {site}")
        sent += 1 if delivered else 0
    return sent


@bp.put("/api/introduction-requests/<int:intro_id>")
@login_required
def api_respond_intro(intro_id):
    intro = db.session.get(IntroductionRequest, intro_id)
    if intro is None or not current_user.can_manage(intro.startup):
        abort(404)
    status = (request.get_json(silent=True) or {}).get("status")
    if status not in ("accepted", "declined"):
        return json_error("Choose accept or decline.", 400)
    if intro.status != "pending":
        return json_error("This request has already been answered.", 409)
    if status == "accepted" and not intro.investor.user.is_active:
        return json_error("This investor's account is no longer active.", 410)
    intro.status = status
    intro.responded_at = utcnow()
    notify(intro.investor.user_id, f"{intro.startup.name} {status} your introduction request",
           "Contact details are now visible in your workspace." if status == "accepted" else "",
           "/investors", "intro")
    audit(f"intro.{status}", "introduction_request", intro.id, actor=current_user)
    db.session.commit()
    if status == "accepted":
        sent = _email_introduction(intro, current_user)
        audit("intro.emailed", "introduction_request", intro.id, actor=current_user, **sent)
        db.session.commit()
    return jsonify({"ok": True, "introduction": intro.to_dict(for_startup=True)})


def _email_introduction(intro, founder):
    """Introduce both sides by email. The platform, not either party, hands over the contact
    details, and both messages carry the introduction's reference and date."""
    site = current_app.config["SITE_NAME"]
    startup, investor = intro.startup, intro.investor
    startup_email = startup.contact_email or founder.email
    when = ist(intro.responded_at)
    reference = f"Introduction #{intro.id}, made through {site} on {when} IST."
    profile = url_for("startups.profile", slug=startup.slug, _external=True)
    to_investor = send_email(
        investor.user.email, f"Introduction: {startup.name} and {investor.firm_name}",
        f"Hi {investor.user.name},\n\n"
        f"{founder.name} accepted your introduction request for {startup.name}. "
        f"You can now contact the team directly.\n\n"
        f"Startup: {startup.name}\nEmail: {startup_email}\n"
        f"Accepted by: {founder.name} ({founder.email})\nProfile: {profile}\n\n"
        f"{reference}\n\n— {site}")
    to_founder = send_email(
        founder.email, f"Introduction: {investor.firm_name} and {startup.name}",
        f"Hi {founder.name},\n\n"
        f"You accepted the introduction request from {investor.firm_name}. "
        f"We've sent them your startup's contact email ({startup_email}).\n\n"
        f"Investor: {investor.user.name}, {investor.firm_name} ({investor.investor_type})\n"
        f"Email: {investor.user.email}\nWebsite: {investor.website or '—'}\n"
        f"Their message: {intro.message}\n\n"
        f"{reference}\n\n— {site}")
    return {"emailed_investor": to_investor, "emailed_founder": to_founder}
