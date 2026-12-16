"""Startup Map: placing startups by city, the map data API, the page and its data files."""
import json
import os

import pytest

from extensions import db
from models import Category, FundingProfile
from services import geo
from tests.conftest import login, make_startup

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))


# ---------- placing a startup ----------

@pytest.mark.parametrize("city, state, name, in_state", [
    ("Bengaluru", "Karnataka", "Bengaluru", "Karnataka"),
    ("Bangalore", None, "Bengaluru", "Karnataka"),                 # old name
    ("HSR Layout, Bengaluru", "KA", "Bengaluru", "Karnataka"),     # neighbourhood + city
    ("Whitefield", None, "Bengaluru", "Karnataka"),                # neighbourhood alone
    ("Gurgaon", "HR", "Gurugram", "Haryana"),
    ("Andheri East", "Maharashtra", "Mumbai", "Maharashtra"),      # compass word ignored
    ("Secunderabad", "Telangana", "Hyderabad", "Telangana"),
    ("Pondicherry", None, "Puducherry", "Puducherry"),
    ("Aurangabad", "Bihar", "Aurangabad", "Bihar"),                # same name, two states
    ("Aurangabad", "Maharashtra", "Aurangabad", "Maharashtra"),
    ("  chennai ", "tamil nadu", "Chennai", "Tamil Nadu"),
])
def test_locate_finds_the_city(city, state, name, in_state):
    place = geo.locate(city, state)
    assert place is not None
    assert (place.name, place.state, place.precision) == (name, in_state, "city")
    assert place.key.startswith("c")


def test_locate_falls_back_to_the_state_or_gives_up():
    kerala = geo.locate("Some Small Village", "Kerala")
    assert (kerala.name, kerala.precision, kerala.key) == ("Kerala", "state", "skerala")
    assert geo.locate("Unknown place", "Orissa").name == "Odisha"          # old state name
    assert geo.locate("Unknown place", "J&K").name == "Jammu and Kashmir"
    assert geo.locate("Atlantis", "") is None
    assert geo.locate("", None) is None


def test_major_cities_are_known():
    for city in ("Mumbai", "Delhi", "Bengaluru", "Hyderabad", "Chennai", "Kolkata", "Pune", "Ahmedabad",
                 "Jaipur", "Kochi", "Guwahati", "Bhubaneswar", "Chandigarh", "Leh", "Port Blair"):
        place = geo.locate(city)
        assert place and place.precision == "city", city


def test_city_suggestions_are_unique_city_names():
    names = [name for name, _ in geo.city_suggestions()]
    assert len(names) == len(set(names)) == 500
    assert "Bengaluru" in names and "Mumbai" in names


# ---------- data files ----------

def test_state_shapes_cover_all_of_india():
    with open(os.path.join(ROOT, "static", "data", "india-states.json"), encoding="utf-8") as f:
        data = json.load(f)
    states = {s["name"]: s for s in data["states"]}
    assert set(states) == set(geo.STATES)           # 28 states + 8 union territories
    assert len(states) == 36
    assert len(states["Lakshadweep"]["polygons"]) >= 10
    assert len(states["Andaman and Nicobar Islands"]["polygons"]) >= 20
    assert "Ladakh" in states and "Jammu and Kashmir" in states
    for state in data["states"]:
        for polygon in state["polygons"]:
            for ring in polygon:
                assert len(ring) >= 6 and len(ring) % 2 == 0, state["name"]
    assert "DataMeet" in data["attribution"]


def test_every_state_has_a_centre_point():
    points = geo._state_points()
    assert set(points) == set(geo.STATES)


# ---------- /api/map ----------

def test_map_api_groups_public_startups_by_city(client, world):
    data = client.get("/api/map").get_json()
    assert data["ok"] is True
    assert (data["total"], data["placed"], data["unplaced"]) == (5, 5, 0)    # the pending startup is left out
    [place] = data["places"]
    assert (place["name"], place["state"], place["precision"], place["count"]) == ("Bengaluru", "Karnataka", "city", 5)
    assert place["raising"] == 5
    names = [s["name"] for s in place["startups"]]
    assert names[:3] == ["Gamma Labs", "Delta Rockets", "Alpha Space"]        # promoted ranking first
    assert names[3:] == ["Beta Orbit", "Fresh Co"]
    assert place["startups"][0]["url"] == "/startups/gamma-labs"
    assert place["startups"][0]["promoted_rank"] == 1


def test_map_api_shares_only_public_fields(client, world):
    world.a.address = "42 Secret Lane, Indiranagar"
    db.session.commit()
    body = client.get("/api/map").get_data(as_text=True)
    assert "Hidden Co" not in body
    assert "Secret Lane" not in body
    assert "hello@" not in body                    # contact emails
    assert "amount" not in body and "bid" not in body.lower()
    startup = json.loads(body)["places"][0]["startups"][0]
    assert set(startup) == {"name", "url", "tagline", "city", "logo_url", "initials", "category", "raising",
                            "stage", "promoted_rank"}


def test_map_api_merges_neighbours_and_reports_unplaced(client, world):
    world.a.city, world.a.state = "Chandigarh", "Chandigarh"
    world.b.city, world.b.state = "Mohali", "Punjab"            # ~8 km away: shares Chandigarh's pin
    world.c.city, world.c.state = "Some Small Village", "Kerala"
    world.d.city, world.d.state = "Atlantis", ""
    db.session.commit()
    data = client.get("/api/map").get_json()
    assert (data["total"], data["placed"], data["unplaced"]) == (5, 4, 1)
    places = {p["name"]: p for p in data["places"]}
    assert places["Chandigarh"]["count"] == 2
    assert places["Chandigarh"]["also"] == ["Mohali"]
    assert places["Kerala"]["precision"] == "state"
    assert places["Bengaluru"]["count"] == 1
    assert [p["name"] for p in data["places"]][0] == "Chandigarh"          # biggest pin first


def test_map_api_filters(client, world):
    agri = Category(name="AgriTech", slug="agritech", icon="leaf", color="#3d9b5b")
    db.session.add(agri)
    db.session.flush()
    farm = make_startup("Farm Sense", agri)
    farm.city, farm.state = "Pune", "Maharashtra"
    db.session.get(FundingProfile, farm.funding.id).is_raising = False
    db.session.commit()

    data = client.get("/api/map?category=agritech").get_json()
    assert data["total"] == 1 and data["places"][0]["name"] == "Pune"
    assert data["places"][0]["raising"] == 0
    assert client.get("/api/map?category=agritech&raising=1").get_json()["total"] == 0
    assert client.get("/api/map?raising=1").get_json()["total"] == 5
    assert client.get("/api/map?category=no-such-sector").get_json()["total"] == 0


# ---------- pages ----------

def test_map_page_lists_startups_without_javascript(client, world):
    response = client.get("/map")
    assert response.status_code == 200
    html = response.get_data(as_text=True)
    assert 'aria-current="page">Startup Map</a>' in html
    assert "data-startup-map" in html and "js/startup-map.js" in html
    assert "Bengaluru" in html and "Gamma Labs" in html
    assert "Hidden Co" not in html
    assert "DataMeet" in html and "GeoNames" in html


def test_map_is_linked_from_the_site(client, world):
    home = client.get("/").get_data(as_text=True)
    assert 'href="/map"' in home
    assert "/map</loc>" in client.get("/sitemap.xml").get_data(as_text=True)
    credits = client.get("/credits").get_data(as_text=True)
    assert "DataMeet" in credits and "three.js" in credits


def test_profile_form_suggests_cities(app, world):
    client = login(app, world.owner_a)
    html = client.get("/dashboard/profile").get_data(as_text=True)
    assert 'list="city-options"' in html
    assert '<option value="Bengaluru" label="Karnataka">' in html
