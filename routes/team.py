"""Startup team management: invite co-founders/colleagues by email.

Roles: owner (everything, incl. bids, payments and team) and editor (company
profile and introductions). A startup always keeps at least one owner.
"""
import hashlib
import secrets
from datetime import timedelta

from flask import Blueprint, abort, current_app, flash, jsonify, redirect, render_template, request, url_for
from flask_login import current_user, login_required
from sqlalchemy import func, select

from extensions import db, limiter
from models import StartupInvite, StartupMember, User, utcnow
from models.startup import INVITE_ROLES
from models.user import ROLE_STARTUP_OWNER
from services.audit_service import audit
from services.notification_service import notify, send_email
from utils.security import json_error, require_owned_startup, roles_required
from utils.validation import ValidationError, Validator

bp = Blueprint("team", __name__)

INVITE_DAYS = 7


def _hash(token):
    return hashlib.sha256(token.encode()).hexdigest()


def _invite_by_token(token):
    if not token or len(token) > 100:
        return None
    return db.session.scalars(select(StartupInvite).where(StartupInvite.token_hash == _hash(token))).first()


def _owner_count(startup):
    return sum(1 for m in startup.members if m.role == "owner")


def _member_dict(member, me):
    return {"id": member.id, "name": member.user.name, "email": member.user.email, "role": member.role,
            "joined_at": member.created_at.isoformat(), "is_me": member.user_id == me.id}


# ---- Pages ----------------------------------------------------------------

@bp.route("/dashboard/team")
@login_required
@roles_required(ROLE_STARTUP_OWNER)
def team_page():
    startup = require_owned_startup()
    membership = current_user.primary_membership
    invites = db.session.scalars(select(StartupInvite).where(StartupInvite.startup_id == startup.id)
                                 .order_by(StartupInvite.created_at.desc())).all()
    return render_template("team.html", startup=startup, membership=membership,
                           members=sorted(startup.members, key=lambda m: (m.role != "owner", m.created_at)),
                           invites=[i for i in invites if i.is_open], active="team",
                           is_owner=membership.role == "owner")


@bp.route("/invite/<token>", methods=["GET", "POST"])
@limiter.limit("30 per hour", methods=["POST"])
def accept(token):
    invite = _invite_by_token(token)
    if invite is None or not invite.is_open:
        reason = "expired" if invite and invite.accepted_at is None and invite.revoked_at is None else "invalid"
        return render_template("invite.html", invite=None, reason=reason), 410 if invite else 404
    problem = _acceptance_problem(invite, current_user) if current_user.is_authenticated else None
    if request.method == "POST" and current_user.is_authenticated and not problem:
        if not current_user.is_verified:
            current_user.email_verified_at = utcnow()  # they followed a link sent to this address
        return _join(invite)
    return render_template("invite.html", invite=invite, problem=problem, token=token)


def _acceptance_problem(invite, user):
    if user.email.lower() != invite.email.lower():
        return f"This invitation was sent to {invite.email}, but you're signed in as {user.email}."
    if user.role != ROLE_STARTUP_OWNER:
        return "Invitations are for startup accounts. This email is registered as an investor or admin account."
    if user.primary_startup and user.primary_startup.id != invite.startup_id:
        return f"Your account already manages {user.primary_startup.name}. Each account can manage one startup."
    if user.can_manage(invite.startup):
        return "You're already on this team."
    return None


def _join(invite):
    db.session.add(StartupMember(startup_id=invite.startup_id, user_id=current_user.id, role=invite.role))
    invite.accepted_at = utcnow()
    if invite.invited_by_id:
        notify(invite.invited_by_id, f"{current_user.name} joined {invite.startup.name}",
               f"They joined as {invite.role}.", "/dashboard/team", "team")
    audit("team.invite_accepted", "startup", invite.startup_id, actor=current_user, role=invite.role)
    db.session.commit()
    flash(f"Welcome to the {invite.startup.name} team!", "success")
    return redirect(url_for("dashboard.overview"))


@bp.route("/dashboard/invitations")
@login_required
@roles_required(ROLE_STARTUP_OWNER)
def invitations():
    """Open invitations addressed to the signed-in account's email.

    Shown only once the email is verified: anyone can register with an
    unverified address, and must not see or take another person's invitation.
    """
    invites = []
    if current_user.is_verified:
        invites = [i for i in db.session.scalars(
            select(StartupInvite).where(func.lower(StartupInvite.email) == current_user.email.lower())
            .order_by(StartupInvite.created_at.desc())) if i.is_open]
    return render_template("invitations.html", invites=[(i, _acceptance_problem(i, current_user)) for i in invites],
                           active="invitations", startup=current_user.primary_startup)


@bp.post("/dashboard/invitations/<int:invite_id>/accept")
@login_required
@roles_required(ROLE_STARTUP_OWNER)
@limiter.limit("30 per hour")
def accept_by_id(invite_id):
    invite = db.session.get(StartupInvite, invite_id)
    if (invite is None or not invite.is_open or not current_user.is_verified
            or invite.email.lower() != current_user.email.lower()):
        abort(404)
    problem = _acceptance_problem(invite, current_user)
    if problem:
        flash(problem, "error")
        return redirect(url_for("team.invitations"))
    return _join(invite)


# ---- API --------------------------------------------------------------------

@bp.post("/api/team/invites")
@login_required
@roles_required(ROLE_STARTUP_OWNER)
@limiter.limit("20 per hour")
def api_invite():
    startup = require_owned_startup(owner=True)
    v = Validator(request.get_json(silent=True) or {})
    v.email("email").choice("role", "Role", INVITE_ROLES)
    try:
        data = v.check()
    except ValidationError as exc:
        return json_error("Please fix the highlighted fields.", 400, errors=exc.errors)
    email = data["email"]
    if any(m.user.email.lower() == email for m in startup.members):
        return json_error("That person is already on your team.", 409, errors={"email": "Already a team member."})
    existing = db.session.scalars(select(User).where(User.email == email)).first()
    if existing is not None:
        if existing.role != ROLE_STARTUP_OWNER:
            return json_error("That email belongs to an investor or admin account, which can't join a startup team.", 409,
                              errors={"email": "Not a startup account."})
        if existing.primary_startup is not None:
            return json_error("That person already manages another startup on DeeptechIndia.", 409,
                              errors={"email": "Already manages another startup."})

    # One open invitation per email: re-inviting refreshes the link.
    for old in db.session.scalars(select(StartupInvite).where(StartupInvite.startup_id == startup.id,
                                                              StartupInvite.email == email)):
        if old.is_open:
            old.revoked_at = utcnow()
    token = secrets.token_urlsafe(32)
    invite = StartupInvite(startup_id=startup.id, email=email, role=data["role"], token_hash=_hash(token),
                           invited_by_id=current_user.id, expires_at=utcnow() + timedelta(days=INVITE_DAYS))
    db.session.add(invite)
    db.session.flush()
    link = url_for("team.accept", token=token, _external=True)
    if existing is not None:
        # Link to the invitations page, never the token: notifications are
        # stored in plain text and the token alone grants access.
        notify(existing.id, f"You're invited to join {startup.name}", f"{current_user.name} invited you as {data['role']}.",
               url_for("team.invitations"), "team")
    audit("team.invited", "startup", startup.id, actor=current_user, role=data["role"], email_domain=email.split("@")[-1])
    db.session.commit()
    site = current_app.config["SITE_NAME"]
    sent = send_email(email, f"Join {startup.name} on {site}",
                      f"{current_user.name} invited you to help manage {startup.name} on {site} as {data['role']}.\n\n"
                      f"Accept the invitation (valid for {INVITE_DAYS} days):\n{link}\n\n— {site}")
    payload = {"ok": True, "invite": invite.to_dict(), "emailed": sent}
    if not sent and current_app.debug:
        payload["dev_link"] = link  # development convenience when SMTP isn't configured
    return jsonify(payload), 201


@bp.delete("/api/team/invites/<int:invite_id>")
@login_required
@roles_required(ROLE_STARTUP_OWNER)
def api_revoke(invite_id):
    startup = require_owned_startup(owner=True)
    invite = db.session.get(StartupInvite, invite_id)
    if invite is None or invite.startup_id != startup.id:
        abort(404)
    invite.revoked_at = utcnow()
    audit("team.invite_revoked", "startup", startup.id, actor=current_user)
    db.session.commit()
    return jsonify({"ok": True})


@bp.put("/api/team/members/<int:member_id>")
@login_required
@roles_required(ROLE_STARTUP_OWNER)
def api_change_role(member_id):
    startup = require_owned_startup(owner=True)
    member = db.session.get(StartupMember, member_id)
    if member is None or member.startup_id != startup.id:
        abort(404)
    role = (request.get_json(silent=True) or {}).get("role")
    if role not in INVITE_ROLES:
        return json_error("Choose owner or editor.", 400)
    if member.role == "owner" and role != "owner" and _owner_count(startup) <= 1:
        return json_error("A startup needs at least one owner. Make someone else an owner first.", 409)
    member.role = role
    notify(member.user_id, f"Your role at {startup.name} is now {role}", "", "/dashboard/team", "team")
    audit("team.role_changed", "startup", startup.id, actor=current_user, member_user_id=member.user_id, role=role)
    db.session.commit()
    return jsonify({"ok": True, "member": _member_dict(member, current_user)})


@bp.delete("/api/team/members/<int:member_id>")
@login_required
@roles_required(ROLE_STARTUP_OWNER)
def api_remove(member_id):
    membership = current_user.primary_membership
    if membership is None:
        abort(404)
    startup = membership.startup
    member = db.session.get(StartupMember, member_id)
    if member is None or member.startup_id != startup.id:
        abort(404)
    leaving_self = member.user_id == current_user.id
    if not leaving_self and membership.role != "owner":
        abort(403)
    if member.role == "owner" and _owner_count(startup) <= 1:
        msg = ("You're the only owner. Make someone else an owner before leaving."
               if leaving_self and len(startup.members) > 1 else
               "A startup needs at least one owner." if not leaving_self else
               "You're the only member. To remove the startup, delete your account from Settings.")
        return json_error(msg, 409)
    db.session.delete(member)
    if not leaving_self:
        notify(member.user_id, f"You were removed from {startup.name}", "", "/", "team")
    audit("team.member_left" if leaving_self else "team.member_removed", "startup", startup.id,
          actor=current_user, member_user_id=member.user_id)
    db.session.commit()
    return jsonify({"ok": True, "left": leaving_self, "redirect": url_for("startups.new_startup") if leaving_self else None})
