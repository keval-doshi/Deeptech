"""Startup Map: published startups pinned on a 3D map of India, one pin per city."""
from flask import Blueprint, jsonify, render_template, request, url_for
from sqlalchemy import select
from sqlalchemy.orm import selectinload

from extensions import db, limiter
from models import Category, FundingProfile, Startup
from models.startup import STATUS_PUBLISHED
from services import geo, ranking_service

bp = Blueprint("startup_map", __name__)


@bp.app_template_global()
def city_suggestions():
    """Known city names for the City field's suggestion list, so new listings land on the map."""
    return geo.city_suggestions()


def _item(startup, rank):
    """Public card fields only: no address, contact details or bid data."""
    funding = startup.funding
    return {
        "name": startup.name,
        "url": url_for("startups.profile", slug=startup.slug),
        "tagline": startup.tagline,
        "city": startup.city,
        "logo_url": startup.logo_url,
        "initials": startup.initials,
        "category": {"name": startup.category.name, "slug": startup.category.slug, "color": startup.category.color},
        "raising": bool(funding and funding.is_raising),
        "stage": funding.stage if funding and funding.is_raising else None,
        "promoted_rank": rank,
    }


def map_places(category=None, raising=False):
    """Published startups grouped into map pins.

    Each pin is a city (or a state's centre when only the state is recognised).
    Places closer than geo.MERGE_KM share the bigger place's pin.
    """
    query = (select(Startup).join(Category, Category.id == Startup.category_id)
             .where(Startup.status == STATUS_PUBLISHED)
             .options(selectinload(Startup.category), selectinload(Startup.funding)))
    if category:
        query = query.where(Category.slug == category)
    if raising:
        query = (query.join(FundingProfile, FundingProfile.startup_id == Startup.id)
                 .where(FundingProfile.is_raising.is_(True)))
    startups = db.session.scalars(query).all()

    by_place, unplaced = {}, 0
    for startup in startups:
        place = geo.locate(startup.city, startup.state)
        if place is None:
            unplaced += 1
        else:
            by_place.setdefault(place, []).append(startup)

    pins = []
    # Biggest places first, so a suburb joins its city rather than the other way round.
    order = sorted(by_place.items(), key=lambda kv: (kv[0].precision != "city", -kv[0].population, kv[0].name))
    for place, members in order:
        for pin in pins:
            other = pin["place"]
            if (place.precision == other.precision == "city"
                    and geo.distance_km(place.lat, place.lng, other.lat, other.lng) <= geo.MERGE_KM):
                pin["startups"].extend(members)
                pin["also"].add(place.name)
                break
        else:
            pins.append({"place": place, "startups": list(members), "also": set()})

    ranking = ranking_service.public_ranking()
    places = []
    for pin in pins:
        place = pin["place"]
        members = sorted(pin["startups"], key=lambda s: (ranking.get(s.id) is None, ranking.get(s.id) or 0,
                                                         s.name.lower()))
        places.append({
            "key": place.key,
            "name": place.name,
            "state": place.state,
            "lat": place.lat,
            "lng": place.lng,
            "precision": place.precision,
            "also": sorted(pin["also"] - {place.name}),
            "count": len(members),
            "raising": sum(1 for s in members if s.funding and s.funding.is_raising),
            "startups": [_item(s, ranking.get(s.id)) for s in members],
        })
    places.sort(key=lambda p: (-p["count"], p["name"]))
    return {"total": len(startups), "placed": len(startups) - unplaced, "unplaced": unplaced, "places": places}


@bp.route("/map")
def index():
    # The city list is rendered here too, so the page works (and can be crawled) without JavaScript;
    # the script replaces it with the interactive list.
    data = map_places()
    cities = sum(1 for p in data["places"] if p["precision"] == "city")
    return render_template("startup_map.html", data=data, city_count=cities)


@bp.get("/api/map")
@limiter.limit("60 per minute")
def api_map():
    category = (request.args.get("category") or "").strip()[:60] or None
    raising = (request.args.get("raising") or "").lower() in ("1", "true", "on", "yes")
    return jsonify({"ok": True, **map_places(category, raising)})
