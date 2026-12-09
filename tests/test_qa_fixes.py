"""Regression tests for defects found in the December 2026 QA audit (batch 2)."""
from extensions import db
from models import (BiddingRules, InvestorProfile, Notification, RankingPosition, Startup, StartupInvite,
                    StartupMember, User)
from tests.conftest import login, make_user
from tests.test_journeys import listing_form, verify

RULES = {"opening_bid": "100", "increment": "100", "max_bid": "1000000", "max_positions": "10",
         "checkout_ttl_minutes": "20", "bidding_enabled": "on"}


def _rules():
    db.session.expire_all()
    return db.session.get(BiddingRules, 1)


def _rank(startup_id):
    return db.session.scalar(db.select(RankingPosition.position).where(RankingPosition.startup_id == startup_id))


# ---- Admin bidding rules ---------------------------------------------------

def test_bug03_positions_cannot_drop_below_paying_startups(app, world):
    admin = login(app, world.admin)
    admin.post("/admin/rules", data={**RULES, "max_positions": "2"})  # 3 startups hold paid positions
    assert _rules().max_positions == 10
    assert _rank(world.a.id) == 3
    admin.post("/admin/rules", data={**RULES, "max_positions": "3"})  # exactly the occupied count is fine
    assert _rules().max_positions == 3 and _rank(world.a.id) == 3


def test_bug07_opening_bid_and_increment_must_be_multiples_of_100(app, world):
    admin = login(app, world.admin)
    admin.post("/admin/rules", data={**RULES, "opening_bid": "150"})
    admin.post("/admin/rules", data={**RULES, "increment": "250"})
    rules = _rules()
    assert (rules.opening_bid_paise, rules.increment_paise) == (10_000, 10_000)
    admin.post("/admin/rules", data={**RULES, "opening_bid": "200", "increment": "300"})
    rules = _rules()
    assert (rules.opening_bid_paise, rules.increment_paise) == (20_000, 30_000)


def test_bug08_max_bid_cannot_be_below_opening_bid(app, world):
    admin = login(app, world.admin)
    admin.post("/admin/rules", data={**RULES, "max_bid": "50"})
    assert _rules().max_bid_paise == 1_000_000 * 100


# ---- Admin role changes ----------------------------------------------------

def test_bug04_startup_member_role_cannot_be_changed(app, world):
    admin = login(app, world.admin)
    admin.post(f"/admin/users/{world.owner_a.id}/update", data={"action": "set_role", "role": "investor"})
    db.session.expire_all()
    assert db.session.get(User, world.owner_a.id).role == "startup_owner"


def test_bug04_non_member_becomes_working_investor(app, world):
    loner = make_user("loner@example.com")
    db.session.commit()
    login(app, world.admin).post(f"/admin/users/{loner.id}/update", data={"action": "set_role", "role": "investor"})
    db.session.expire_all()
    assert db.session.get(User, loner.id).role == "investor"
    assert db.session.scalars(db.select(InvestorProfile).where(InvestorProfile.user_id == loner.id)).first()
    assert login(app, loner).get("/api/investors/me").status_code == 200


# ---- Passwords -------------------------------------------------------------

def test_bug14_password_needs_letter_and_number_or_symbol(client, world):
    def register(email, password):
        return client.post("/register", data={"role": "startup_owner", "name": "Pat", "email": email,
                                              "password": password, "confirm_password": password, "terms": "1"})
    assert register("spaces@x.in", " " * 10).status_code == 400
    assert register("words@x.in", "only letters and spaces").status_code == 400
    assert register("digits@x.in", "1234567890").status_code == 400
    assert register("good@x.in", "Correct-horse-9").status_code == 302


# ---- Odd numbers -----------------------------------------------------------

def test_bug15_non_ascii_digits_are_rejected_cleanly(app, world):
    owner = login(app, world.owner_a)
    assert owner.post("/api/bids", json={"position": 2, "amount": "²", "idempotency_key": "a" * 32}).status_code == 400
    assert owner.post("/api/bids", json={"position": "²", "amount": 900, "idempotency_key": "b" * 32}).status_code == 400
    assert owner.post("/api/payments/checkout", json={"bid_id": "²"}).status_code == 404


def test_bug05_huge_numbers_are_not_server_errors(app, world):
    owner = login(app, world.owner_a)
    huge = "9" * 25
    assert owner.get(f"/api/startups?page={huge}").status_code == 200
    assert owner.get(f"/api/bids/history?page={huge}").status_code == 200
    assert owner.get(f"/dashboard/bids/result/{huge}").status_code == 404
    assert owner.get(f"/api/bids/{huge}").status_code == 404


# ---- Unverified founders ---------------------------------------------------

def test_bug11_unverified_listing_waits_for_email_verification(app, world):
    newcomer = make_user("newcomer@example.com", verified=False)
    db.session.commit()
    client = login(app, newcomer)
    created = client.post("/api/startups", data=listing_form("Waiting Room"), content_type="multipart/form-data")
    assert created.status_code == 201 and created.get_json()["status"] == "pending"
    names = [s["name"] for s in app.test_client().get("/api/startups?q=Waiting").get_json()["items"]]
    assert "Waiting Room" not in names
    assert "goes live as soon as you verify" in client.get("/dashboard").get_data(as_text=True)

    verify(app, client, newcomer)
    startup = db.session.scalars(db.select(Startup).where(Startup.name == "Waiting Room")).first()
    db.session.refresh(startup)
    assert startup.status == "published" and startup.published_at is not None
    names = [s["name"] for s in app.test_client().get("/api/startups?q=Waiting").get_json()["items"]]
    assert "Waiting Room" in names


def test_bug11_verified_founder_still_publishes_immediately(app, world):
    founder = make_user("ready@example.com")
    db.session.commit()
    created = login(app, founder).post("/api/startups", data=listing_form("Ready Now"), content_type="multipart/form-data")
    assert created.get_json()["status"] == "published"


# ---- Team invitations ------------------------------------------------------

def test_bug20_invite_notification_holds_no_token(app, world):
    invitee = make_user("invitee@example.com")
    db.session.commit()
    owner = login(app, world.owner_a)
    assert owner.post("/api/team/invites", json={"email": invitee.email, "role": "editor"}).status_code == 201
    links = db.session.scalars(db.select(Notification.link).where(Notification.user_id == invitee.id)).all()
    assert links == ["/dashboard/invitations"]
    assert not any("/invite/" in (link or "") for link in db.session.scalars(db.select(Notification.link)))

    client = login(app, invitee)
    page = client.get("/dashboard/invitations").get_data(as_text=True)
    assert world.a.name in page
    invite = db.session.scalars(db.select(StartupInvite).where(StartupInvite.email == invitee.email)).first()
    assert client.post(f"/dashboard/invitations/{invite.id}/accept").status_code == 302
    assert db.session.scalars(db.select(StartupMember).where(StartupMember.user_id == invitee.id,
                                                             StartupMember.startup_id == world.a.id)).first()


def test_bug20_unverified_account_cannot_take_an_invitation(app, world):
    """Anyone can register an unverified account with someone else's address."""
    squatter = make_user("victim@example.com", verified=False)
    db.session.commit()
    login(app, world.owner_a).post("/api/team/invites", json={"email": squatter.email, "role": "owner"})
    client = login(app, squatter)
    assert world.a.name not in client.get("/dashboard/invitations").get_data(as_text=True)
    invite = db.session.scalars(db.select(StartupInvite).where(StartupInvite.email == squatter.email)).first()
    assert client.post(f"/dashboard/invitations/{invite.id}/accept").status_code == 404
    assert not db.session.scalars(db.select(StartupMember).where(StartupMember.user_id == squatter.id)).first()


def test_bug20_cannot_accept_someone_elses_invitation(app, world):
    login(app, world.owner_a).post("/api/team/invites", json={"email": "someone@example.com", "role": "editor"})
    outsider = make_user("outsider@example.com")
    db.session.commit()
    invite = db.session.scalars(db.select(StartupInvite).where(StartupInvite.email == "someone@example.com")).first()
    assert login(app, outsider).post(f"/dashboard/invitations/{invite.id}/accept").status_code == 404


# ===========================================================================
# Batch 3
# ===========================================================================
import io  # noqa: E402
import os  # noqa: E402

from PIL import Image  # noqa: E402

from config import _normalise_db_url  # noqa: E402
from tests.test_journeys import PDF_BYTES, png_bytes  # noqa: E402
from utils.validation import Validator  # noqa: E402


def _image(size, mode="RGB", fmt="PNG"):
    buf = io.BytesIO()
    Image.new(mode, size).save(buf, fmt)
    return buf.getvalue()


def test_bug13_huge_canvas_in_a_tiny_file_is_refused(app, world):
    owner = login(app, world.owner_a)
    bomb = _image((8000, 7700), mode="1")  # 61.6 megapixels, a few KB on disk
    assert len(bomb) < 200_000
    response = owner.put(f"/api/startups/{world.a.id}", data={"logo": (io.BytesIO(bomb), "logo.png")},
                         content_type="multipart/form-data")
    assert response.status_code == 400 and "megapixels" in response.get_json()["error"]


def test_bug06_racing_identical_bids_get_a_conflict_not_a_crash(app, world, monkeypatch):
    from sqlalchemy.exc import IntegrityError

    from services import bidding_service

    def racing(*args, **kwargs):
        raise IntegrityError("INSERT", {}, Exception("UNIQUE constraint failed: bids.idempotency_key"))
    monkeypatch.setattr(bidding_service, "create_bid", racing)
    response = login(app, world.owner_a).post("/api/bids", json={"position": 2, "amount": 900, "idempotency_key": "a" * 32})
    assert response.status_code == 409 and response.is_json


def test_bug16_malformed_emails_rejected():
    for bad in ("a..b@x.com", "x@-x.com", "x@x..com", ".a@x.com", "a.@x.com", "a@b.c"):
        assert Validator({"e": bad}).email("e").errors, bad
    for good in ("asha.rao+deeptech@mail.example.co.in", "ops@orbit-forge.in"):
        assert not Validator({"e": good}).email("e").errors, good


def test_bug17_other_schemes_are_not_turned_into_https_links():
    for bad in ("javascript:alert(1)", "data:text/html,x", "https://javascript:alert(1)", "localhost", "http://x"):
        assert Validator({"u": bad}).url("u", "Website").errors, bad
    v = Validator({"u": "orbitforge.in/about"}).url("u", "Website")
    assert not v.errors and v.clean["u"] == "https://orbitforge.in/about"


def test_bug19_http_linkedin_is_upgraded():
    v = Validator({"u": "http://www.linkedin.com/in/asha"}).url("u", "LinkedIn", linkedin=True)
    assert not v.errors and v.clean["u"] == "https://www.linkedin.com/in/asha"
    assert Validator({"u": "http://evil.example/linkedin.com/"}).url("u", "LinkedIn", linkedin=True).errors


def test_bug18_minimums_cannot_exceed_maximums(app, world):
    owner = login(app, world.owner_a)
    response = owner.put(f"/api/startups/{world.a.id}/funding", json={
        "is_raising": True, "stage": "Seed", "raising_target_inr": 50_000_000, "min_ticket_inr": 200_000_000})
    assert response.status_code == 400 and "min_ticket_inr" in response.get_json()["errors"]
    investor = login(app, world.investor)
    response = investor.put("/api/investors/me", json={"firm_name": "Test Ventures", "investor_type": "VC",
                                                        "check_min_inr": 50_000_000, "check_max_inr": 1_000_000})
    assert response.status_code == 400 and "check_min_inr" in response.get_json()["errors"]


def test_bug28_json_types_are_understood(app, world):
    owner = login(app, world.owner_a)
    assert owner.put(f"/api/startups/{world.a.id}", json={"category_id": world.category.id}).status_code == 200
    response = owner.put(f"/api/startups/{world.a.id}/funding", json={"is_raising": "false"})
    assert response.status_code == 200 and response.get_json()["funding"]["is_raising"] is False


def test_bug29_owner_replaces_proof_document_and_editor_cannot(app, world):
    from utils.uploads import proof_document_abspath
    owner = login(app, world.owner_a)
    first = owner.put(f"/api/startups/{world.a.id}", data={"proof_document": (io.BytesIO(PDF_BYTES), "Incorporation 2021.pdf")},
                      content_type="multipart/form-data")
    assert first.status_code == 200
    startup = db.session.get(Startup, world.a.id)
    db.session.refresh(startup)
    old_path = startup.proof_document_path
    assert startup.proof_document_name == "Incorporation_2021.pdf" and proof_document_abspath(old_path)

    second = owner.put(f"/api/startups/{world.a.id}", data={"proof_document": (io.BytesIO(PDF_BYTES), "GST certificate.pdf")},
                       content_type="multipart/form-data")
    assert second.status_code == 200
    db.session.refresh(startup)
    assert startup.proof_document_name == "GST_certificate.pdf"
    assert proof_document_abspath(old_path) is None  # the replaced file is gone

    editor = make_user("editor@example.com")
    db.session.add(StartupMember(startup_id=world.a.id, user_id=editor.id, role="editor"))
    db.session.commit()
    response = login(app, editor).put(f"/api/startups/{world.a.id}", content_type="multipart/form-data",
                                      data={"proof_document": (io.BytesIO(PDF_BYTES), "fake.pdf")})
    assert response.status_code == 403
    db.session.refresh(startup)
    assert startup.proof_document_name == "GST_certificate.pdf"


def test_bug29_bad_replacement_keeps_the_current_document(app, world):
    owner = login(app, world.owner_a)
    owner.put(f"/api/startups/{world.a.id}", data={"proof_document": (io.BytesIO(PDF_BYTES), "good.pdf")},
              content_type="multipart/form-data")
    response = owner.put(f"/api/startups/{world.a.id}", data={"proof_document": (io.BytesIO(b"not a pdf"), "bad.pdf")},
                         content_type="multipart/form-data")
    assert response.status_code == 400 and "proof_document" in response.get_json()["errors"]
    startup = db.session.get(Startup, world.a.id)
    db.session.refresh(startup)
    assert startup.proof_document_name == "good.pdf"


def test_bug25_cards_use_a_small_copy_of_uploaded_covers(app, world):
    owner = login(app, world.owner_a)
    response = owner.put(f"/api/startups/{world.a.id}", content_type="multipart/form-data",
                         data={"cover": (io.BytesIO(png_bytes(size=(1600, 900))), "cover.png")})
    assert response.status_code == 200
    card = next(i for i in app.test_client().get("/api/startups?q=Alpha").get_json()["items"] if i["id"] == world.a.id)
    assert card["cover_url"].endswith(".sm.jpg")
    startup = db.session.get(Startup, world.a.id)
    db.session.refresh(startup)
    small_file = os.path.join(app.config["UPLOAD_FOLDER"], startup.cover_path[len("uploads/"):].replace(".jpg", ".sm.jpg"))
    with Image.open(small_file) as im:
        assert im.width == 640
    # The profile banner keeps the full-size cover.
    assert startup.cover_path in app.test_client().get(f"/startups/{startup.slug}").get_data(as_text=True)


def test_bug24_profile_without_gallery_has_no_empty_image(app, world):
    page = app.test_client().get(f"/startups/{world.a.slug}").get_data(as_text=True)
    assert 'src=""' not in page and 'id="lightbox"' not in page


def test_doc01_postgres_urls_use_the_installed_driver():
    assert _normalise_db_url("postgresql://u:p@h/db") == "postgresql+psycopg2://u:p@h/db"
    assert _normalise_db_url("postgres://u:p@h/db") == "postgresql+psycopg2://u:p@h/db"
    assert _normalise_db_url("postgresql+psycopg2://u:p@h/db") == "postgresql+psycopg2://u:p@h/db"
    assert _normalise_db_url("sqlite://") == "sqlite://"
