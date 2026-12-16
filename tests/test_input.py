"""Hostile input: NUL bytes must be refused with a 400, never reach the database (BUG-30)."""
import pytest

from extensions import db
from models import User
from tests.conftest import PASSWORD, login


@pytest.mark.parametrize("url", [
    "/startups?q=ai%00x",
    "/api/startups?q=%00",
    "/startups/acme%00",
    "/api/startups/acme%00",
])
def test_nul_in_url_is_rejected(client, world, url):
    response = client.get(url)
    assert response.status_code == 400


def test_nul_in_login_form_is_rejected(client, world):
    response = client.post("/login", data={"email": world.owner_a.email + "\x00", "password": PASSWORD})
    assert response.status_code == 400


def test_nul_in_registration_creates_nothing(client, world):
    response = client.post("/register", data={
        "role": "startup_owner", "name": "Nul\x00Name", "email": "nul@example.com",
        "password": "Sup3r-secret!", "confirm_password": "Sup3r-secret!", "terms": "1"})
    assert response.status_code == 400
    assert db.session.scalars(db.select(User).where(User.email == "nul@example.com")).first() is None


def test_nul_in_json_body_is_rejected_with_json(app, world):
    client = login(app, world.owner_a)
    response = client.post("/api/bids", json={"position": 2, "amount": 900, "idempotency_key": "a\x00" * 16})
    assert response.status_code == 400
    assert response.is_json


def test_nul_free_input_still_works(app, world):
    client = login(app, world.owner_a)
    assert client.get("/startups?q=ai").status_code == 200
    response = client.post("/dashboard/settings", data={"action": "profile", "name": "Owner Renamed"})
    assert response.status_code == 302
