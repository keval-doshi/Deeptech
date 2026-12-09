"""Private bidding rules: what a startup must bid to reach a position.

Bids are cumulative. A startup's bid is the total it has paid, and the ranking
compares those totals. To move up, an owner pays only the difference between
the total the position needs and what the startup has already paid: with ₹500
paid and ₹600 holding #1, #1 needs ₹700 in total, so the owner pays ₹200.

Every amount shown to an owner or accepted from one is computed here, on the
server, from the current database state. Client-side calculations are only a
convenience for the UI.
"""
import re
from datetime import timedelta

from sqlalchemy import func, select

from extensions import db
from models import Bid, RankingEvent, RankingPosition, utcnow
from models.bid import BID_ACTIVE, BID_CANCELLED, BID_EXPIRED, BID_PENDING
from models.payment import PAY_CANCELLED, PAY_CREATED, PAY_EXPIRED
from models.startup import STATUS_PUBLISHED
from services import ranking_service
from services.audit_service import audit

IDEMPOTENCY_KEY_RE = re.compile(r"^[A-Za-z0-9_-]{16,64}$")


class BidError(Exception):
    def __init__(self, message, status=400, field=None, data=None):
        super().__init__(message)
        self.message = message
        self.status = status
        self.field = field
        self.data = data or {}


def expire_stale_checkouts(startup_id=None, now=None):
    now = now or utcnow()
    query = select(Bid).where(Bid.status == BID_PENDING, Bid.checkout_expires_at <= now)
    if startup_id is not None:
        query = query.where(Bid.startup_id == startup_id)
    expired = db.session.scalars(query).all()
    for bid in expired:
        _close_pending(bid, BID_EXPIRED, PAY_EXPIRED, "Checkout window elapsed")
    return expired


def _close_pending(bid, bid_status, payment_status, detail):
    bid.status = bid_status
    for payment in bid.payments:
        if payment.status == PAY_CREATED:
            payment.status = payment_status
    db.session.add(RankingEvent(startup_id=bid.startup_id, bid_id=bid.id, event_type=f"bid_{bid_status}",
                                detail=detail))


def _others_amounts(startup_id):
    """Amounts of every live bid except this startup's own, best first."""
    return [b.amount_paise for b in ranking_service.active_bids() if b.startup_id != startup_id]


def current_total(startup_id):
    """The startup's bid: the total it has paid that counts (paise, 0 if none)."""
    return db.session.scalar(
        select(func.max(Bid.amount_paise)).where(Bid.startup_id == startup_id, Bid.status == BID_ACTIVE)
    ) or 0


def current_position(startup_id):
    row = db.session.execute(
        select(RankingPosition.position, Bid.amount_paise)
        .join(Bid, Bid.id == RankingPosition.bid_id)
        .where(RankingPosition.startup_id == startup_id)
    ).first()
    return (row.position, row.amount_paise) if row else (None, None)


BID_UNIT_PAISE = 10_000  # every payment is a whole multiple of ₹100: ₹100, ₹200, ₹300...


def _round_up(paise):
    return -(-paise // BID_UNIT_PAISE) * BID_UNIT_PAISE


def minimum_for_position(position, others, rules):
    """Smallest total (paise) that secures `position` against `others`, rounded up to the next ₹100."""
    if position <= len(others):
        minimum = others[position - 1] + rules.increment_paise
    else:
        minimum = rules.opening_bid_paise
    return _round_up(max(minimum, rules.opening_bid_paise))


def minimum_payment(minimum_total, paid_total):
    """What a startup that has paid `paid_total` must pay now to reach `minimum_total`."""
    return max(_round_up(minimum_total - paid_total), BID_UNIT_PAISE)


BLOCK_MESSAGES = {
    "unpublished": "Your listing is not public right now, so it can't hold a ranking. Contact support.",
    "paused": "Bidding is temporarily paused by the platform. Please check back soon.",
    "unverified": "Verify your email address to place bids.",
}


def bidding_block_reason(startup, rules, user=None):
    """Why this startup/user can't bid right now, or None if they can."""
    if startup.status != STATUS_PUBLISHED:
        return "unpublished"
    if not rules.bidding_enabled:
        return "paused"
    if user is not None and not user.is_verified:
        return "unverified"
    return None


def position_board(startup, rules=None, user=None):
    """Owner-only view of the positions. Contains amounts but never identities."""
    rules = rules or ranking_service.get_rules()
    blocked = bidding_block_reason(startup, rules, user)
    now = utcnow()
    my_position, _ = current_position(startup.id)
    my_total = current_total(startup.id)
    ranking = {
        row.position: row.amount_paise
        for row in db.session.execute(
            select(RankingPosition.position, Bid.amount_paise).join(Bid, Bid.id == RankingPosition.bid_id)
        )
    }
    others = _others_amounts(startup.id)
    occupied = len(ranking)
    visible = min(rules.max_positions, max(occupied + (0 if my_position else 1), 1))

    rows = []
    for position in range(1, visible + 1):
        is_mine = position == my_position
        qualifying = ranking.get(position)
        higher = (not is_mine) and (my_position is None or position < my_position)
        minimum = minimum_for_position(position, others, rules) if higher else None
        rows.append({
            "position": position,
            "is_mine": is_mine,
            "is_open": qualifying is None,
            "qualifying_bid": qualifying // 100 if qualifying else None,
            "minimum_next_bid": minimum // 100 if minimum else None,  # the total the position needs
            "minimum_payment": minimum_payment(minimum, my_total) // 100 if minimum else None,  # what to pay now
            "higher": higher,
            "eligible": higher and blocked is None,
        })

    pending = db.session.scalars(
        select(Bid).where(Bid.startup_id == startup.id, Bid.status == BID_PENDING,
                          Bid.checkout_expires_at > now)
    ).first()
    return {
        "rules": rules.to_dict(),
        "blocked_reason": blocked,
        "blocked_message": BLOCK_MESSAGES.get(blocked),
        "current_position": my_position,
        "current_bid": my_total // 100 or None,  # the total paid so far, ranked or not
        "positions": rows,
        "pending_bid": serialize_bid(pending) if pending else None,
        "updated_at": now.isoformat(),
    }


def parse_amount_rupees(raw):
    """Accept whole rupees as int or digit string; reject anything else."""
    if isinstance(raw, bool):
        raise BidError("Enter a whole rupee amount.", field="amount")
    if isinstance(raw, int):
        value = raw
    elif isinstance(raw, str) and raw.strip().isascii() and raw.strip().isdigit():
        value = int(raw.strip())
    else:
        raise BidError("Enter a whole rupee amount.", field="amount")
    if value <= 0:
        raise BidError("Amount must be positive.", field="amount")
    return value


def validate_bid(startup, position, payment_paise, rules):
    """Raise BidError unless paying `payment_paise` now can win `position`.

    Returns the quote: what the position needs in total, the least the owner
    can pay for it, what the startup has paid so far and its new total.
    """
    blocked = bidding_block_reason(startup, rules)
    if blocked:
        raise BidError(BLOCK_MESSAGES[blocked], status=409 if blocked == "paused" else 403)
    if not isinstance(position, int) or not 1 <= position <= rules.max_positions:
        raise BidError("Choose a valid position.", field="position")

    my_position, _ = current_position(startup.id)
    if my_position is not None and position >= my_position:
        raise BidError("You can only bid for a position above your current one.", field="position")

    others = _others_amounts(startup.id)
    if position > len(others) + 1:
        raise BidError("That position is not available yet.", field="position")

    paid = current_total(startup.id)
    minimum_total = minimum_for_position(position, others, rules)
    least = minimum_payment(minimum_total, paid)
    if payment_paise < least:
        needs = f"₹{least // 100:,}"
        if paid:
            needs += (f" (you've paid ₹{paid // 100:,}, and #{position} needs "
                      f"₹{minimum_total // 100:,} in total)")
        raise BidError(f"The minimum for #{position} is now {needs}.", status=409, field="amount",
                       data={"minimum_next_bid": minimum_total // 100, "minimum_payment": least // 100})
    if payment_paise % BID_UNIT_PAISE:
        raise BidError(f"Payments must be in multiples of ₹{BID_UNIT_PAISE // 100}, for example "
                       f"₹{least // 100:,} or ₹{(least + BID_UNIT_PAISE) // 100:,}.", field="amount")
    if payment_paise > rules.max_bid_paise:
        raise BidError(f"A single payment above ₹{rules.max_bid_paise // 100:,} needs manual approval.",
                       field="amount")
    return {"minimum_total": minimum_total, "minimum_payment": least, "paid_total": paid,
            "new_total": paid + payment_paise}


def create_bid(user, startup, position, amount_rupees, idempotency_key):
    """Create a pending bid. Payment happens separately via payment_service.

    `amount_rupees` is what the owner pays now; it is added to what the startup
    has already paid.
    """
    if not user.is_verified:
        raise BidError("Verify your email address before placing a bid.", status=403)
    if not isinstance(idempotency_key, str) or not IDEMPOTENCY_KEY_RE.match(idempotency_key):
        raise BidError("Missing or invalid request key. Reload the page and try again.")
    charge_paise = parse_amount_rupees(amount_rupees) * 100

    rules = ranking_service.get_rules(lock=True)  # serialise with other ranking changes

    replay = db.session.scalars(
        select(Bid).where(Bid.startup_id == startup.id, Bid.idempotency_key == idempotency_key)
    ).first()
    if replay is not None:
        if replay.target_position != position or replay.charge_paise != charge_paise:
            raise BidError("This request was already used for a different bid.", status=409)
        db.session.rollback()
        return replay, False

    now = utcnow()
    expire_stale_checkouts(startup.id, now)
    quote = validate_bid(startup, position, charge_paise, rules)

    # Only one open checkout per startup: a fresh bid replaces an abandoned one.
    open_bid = db.session.scalars(
        select(Bid).where(Bid.startup_id == startup.id, Bid.status == BID_PENDING)
    ).first()
    if open_bid is not None:
        _close_pending(open_bid, BID_CANCELLED, PAY_CANCELLED, "Replaced by a newer bid")
        db.session.flush()

    bid = Bid(
        startup_id=startup.id,
        user_id=user.id,
        target_position=position,
        amount_paise=quote["new_total"],
        charge_paise=charge_paise,
        idempotency_key=idempotency_key,
        checkout_expires_at=now + timedelta(minutes=rules.checkout_ttl_minutes),
    )
    db.session.add(bid)
    db.session.flush()
    db.session.add(RankingEvent(startup_id=startup.id, bid_id=bid.id, event_type="bid_created",
                                new_position=position, detail=_pending_detail(bid)))
    audit("bid.created", "bid", bid.id, actor=user, startup_id=startup.id,
          position=position, amount_paise=bid.amount_paise, charge_paise=charge_paise)
    db.session.commit()
    return bid, True


def _pending_detail(bid):
    detail = f"Pending payment of ₹{bid.charge_rupees:,}"
    return detail + (f" (total ₹{bid.amount_rupees:,})" if bid.is_top_up else "")


def cancel_bid(user, bid):
    if bid.status != BID_PENDING:
        raise BidError("Only bids awaiting payment can be cancelled.", status=409)
    ranking_service.get_rules(lock=True)
    _close_pending(bid, BID_CANCELLED, PAY_CANCELLED, "Cancelled by owner")
    audit("bid.cancelled", "bid", bid.id, actor=user, startup_id=bid.startup_id)
    db.session.commit()
    return bid


def display_status(bid, ranked_position=None):
    """Human status for history tables (adds the derived 'outbid' state)."""
    if bid.status == BID_ACTIVE:
        return "active" if ranked_position else "outbid"
    return bid.status


def serialize_bid(bid, ranked_position=None):
    payment = bid.latest_payment
    return {
        "id": bid.id,
        "target_position": bid.target_position,
        "achieved_position": bid.achieved_position,
        "current_position": ranked_position,
        "amount": bid.amount_rupees,  # the startup's total bid once this bid is paid
        "payment_amount": bid.charge_rupees,  # what this bid costs (the top-up)
        "status": bid.status,
        "display_status": display_status(bid, ranked_position),
        "created_at": bid.created_at.isoformat(),
        "paid_at": bid.paid_at.isoformat() if bid.paid_at else None,
        "checkout_expires_at": bid.checkout_expires_at.isoformat() if bid.checkout_expires_at else None,
        "payment_status": payment.status if payment else None,
        "needs_refund": bool(payment and payment.needs_refund),
        "refunded": bool(payment and payment.status == "refunded"),
        "receipt": payment.receipt if payment else None,
    }
