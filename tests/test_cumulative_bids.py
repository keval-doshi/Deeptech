"""Cumulative bids: a startup's bid is the total it has paid, and raising it costs only the difference."""
from extensions import db
from models import BiddingRules, Payment, RankingPosition
from models.bid import BID_ACTIVE, Bid
from services import ranking_service
from tests.conftest import login, paid_bid, payments_for


def _rank(startup):
    return db.session.scalar(db.select(RankingPosition.position).where(RankingPosition.startup_id == startup.id))


def _rows(client):
    return {r["position"]: r for r in client.get("/api/dashboard/bids").get_json()["board"]["positions"]}


def _bid(client, position, amount, key):
    response = client.post("/api/bids", json={"position": position, "amount": amount, "idempotency_key": key * 32})
    assert response.status_code == 201, response.get_json()
    return response.get_json()["bid"]


def _pay(client, bid_id):
    checkout = client.post("/api/payments/checkout", json={"bid_id": bid_id}).get_json()["checkout"]
    assert client.post(checkout["redirect_url"], data={"outcome": "success"}).status_code == 302
    return checkout


def _only_alpha_with(world, rupees):
    """Start from an empty board where only Alpha has paid `rupees`."""
    db.session.execute(db.delete(RankingPosition))
    db.session.execute(db.delete(Bid))
    db.session.commit()
    paid_bid(world.a, rupees)


def test_raising_a_bid_costs_only_the_difference(app, world):
    """A pays ₹500 and is #1. B pays ₹600 and takes #1. A gets #1 back by paying
    only ₹200 more, because its ₹500 still counts: ₹700 in total."""
    _only_alpha_with(world, 500)
    a, b = login(app, world.owner_a), login(app, world.owner_b)
    assert _rank(world.a) == 1

    row = _rows(b)[1]
    assert (row["minimum_next_bid"], row["minimum_payment"]) == (600, 600)  # B has paid nothing yet
    _pay(b, _bid(b, 1, 600, "b")["id"])
    assert (_rank(world.b), _rank(world.a)) == (1, 2)

    row = _rows(a)[1]
    assert (row["minimum_next_bid"], row["minimum_payment"]) == (700, 200)
    bid = _bid(a, 1, 200, "a")
    assert (bid["payment_amount"], bid["amount"]) == (200, 700)
    checkout = _pay(a, bid["id"])
    assert checkout["amount"] == 20_000  # only the difference is charged
    assert (_rank(world.a), _rank(world.b)) == (1, 2)
    assert db.session.get(Bid, bid["id"]).amount_paise == 70_000
    assert payments_for(bid["id"])[0].amount_paise == 20_000

    # It works the same way for B: ₹800 in total, so ₹200 on top of its ₹600.
    row = _rows(b)[1]
    assert (row["minimum_next_bid"], row["minimum_payment"]) == (800, 200)
    _pay(b, _bid(b, 1, 200, "c")["id"])
    assert (_rank(world.b), _rank(world.a)) == (1, 2)
    summary = b.get("/api/dashboard/bids").get_json()["summary"]
    assert summary["current_bid"] == 800 and summary["current_position"] == 1


def test_paying_less_than_the_difference_is_rejected(app, world):
    _only_alpha_with(world, 500)
    b = login(app, world.owner_b)
    _pay(b, _bid(b, 1, 600, "b")["id"])
    response = login(app, world.owner_a).post("/api/bids", json={"position": 1, "amount": 100,
                                                                 "idempotency_key": "a" * 32})
    assert response.status_code == 409
    data = response.get_json()
    assert (data["minimum_payment"], data["minimum_next_bid"]) == (200, 700)
    assert "you've paid ₹500" in data["error"]


def test_paying_more_than_the_difference_raises_the_total(app, world):
    client = login(app, world.owner_a)  # A: ₹500 at #3; #1 needs ₹1,600 in total
    bid = _bid(client, 1, 1500, "a")
    _pay(client, bid["id"])
    assert db.session.get(Bid, bid["id"]).amount_paise == 200_000 and _rank(world.a) == 1


def test_outbid_startup_out_of_the_list_keeps_its_total(app, world):
    """Dropping out of the paid positions doesn't reset what a startup has paid."""
    rules = db.session.get(BiddingRules, 1)
    rules.max_positions = 2
    ranking_service.recompute_rankings(rules)
    db.session.commit()
    client = login(app, world.owner_a)
    assert _rank(world.a) is None
    board = client.get("/api/dashboard/bids").get_json()["board"]
    assert board["current_position"] is None and board["current_bid"] == 500
    row = {r["position"]: r for r in board["positions"]}[2]
    assert (row["minimum_next_bid"], row["minimum_payment"]) == (900, 400)
    _pay(client, _bid(client, 2, 400, "a")["id"])
    assert _rank(world.a) == 2 and _rank(world.d) is None


def test_review_and_history_show_payment_and_total(app, world):
    client = login(app, world.owner_a)
    page = client.get("/dashboard/bids/review?position=2&amount=400").get_data(as_text=True)
    for text in ("₹900", "Already paid", "₹500", "You pay now", "Pay ₹400 securely"):
        assert text in page, text
    bid = _bid(client, 2, 400, "a")
    _pay(client, bid["id"])
    result = client.get(f"/dashboard/bids/result/{bid['id']}").get_data(as_text=True)
    assert "Total bid after this payment" in result and "₹900" in result
    history = client.get("/api/bids/history").get_json()
    latest = history["items"][0]
    assert (latest["payment_amount"], latest["amount"]) == (400, 900)
    # "Total paid" adds up real payments (the fixture's ₹500 was seeded without one).
    assert history["paid_total"] == 400
    notes = client.get("/api/notifications").get_json()["items"]
    assert any("total bid is now ₹900" in n["body"] for n in notes)


def test_first_bid_is_paid_in_full(app, world):
    client = login(app, world.owner_b)  # B has paid nothing
    bid = _bid(client, 3, 600, "b")
    assert (bid["payment_amount"], bid["amount"]) == (600, 600)
    page = client.get("/dashboard/bids/review?position=3&amount=600").get_data(as_text=True)
    assert "Already paid" not in page and "Amount payable" in page


def test_checkout_charges_what_the_owner_confirmed_even_if_the_total_moved(app, world):
    """A late payment for an older checkout lands between placing a bid and paying it:
    the owner is still charged what they confirmed, and the new total includes both."""
    client = login(app, world.owner_a)
    older = _bid(client, 2, 400, "o")
    checkout = client.post("/api/payments/checkout", json={"bid_id": older["id"]}).get_json()["checkout"]
    newer = _bid(client, 1, 1100, "n")  # replaces the open checkout; ₹500 + ₹1,100 = ₹1,600
    # The older checkout is captured anyway (the sandbox sends the provider's signed webhook).
    assert client.post(checkout["redirect_url"], data={"outcome": "success"}).status_code == 302
    assert payments_for(older["id"])[0].status == "paid"
    assert _rank(world.a) == 2  # A's total is now ₹900

    final = _pay(client, newer["id"])
    assert final["amount"] == 110_000
    bid = db.session.get(Bid, newer["id"])
    assert bid.status == BID_ACTIVE and bid.amount_paise == 200_000 and _rank(world.a) == 1
    paid = db.session.scalars(db.select(Payment.amount_paise).where(Payment.startup_id == world.a.id,
                                                                    Payment.status == "paid")).all()
    assert sorted(paid) == [40_000, 110_000]


def test_single_payment_cap_applies_to_the_payment_not_the_total(app, world):
    rules = db.session.get(BiddingRules, 1)
    rules.max_bid_paise = 1_000 * 100
    db.session.commit()
    client = login(app, world.owner_a)  # #2 needs ₹900 in total: ₹400 more
    assert client.post("/api/bids", json={"position": 2, "amount": 400, "idempotency_key": "a" * 32}).status_code == 201
    response = client.post("/api/bids", json={"position": 1, "amount": 1100, "idempotency_key": "b" * 32})
    assert response.status_code == 400 and "single payment" in response.get_json()["error"]
