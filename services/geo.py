"""Place startups on the India map by the city (and state) their founders typed.

Founders type free text, so "Bangalore", "bengaluru " and "HSR Layout, Bengaluru"
must all land on Bengaluru. The lookup uses data/india_cities.tsv (GeoNames,
CC BY 4.0, built by tools/build_map_data.py) and needs no outside service.
Only city-level points are used: an office's exact address is never plotted.
"""
import csv
import math
import os
import re
import unicodedata
from dataclasses import dataclass
from functools import lru_cache

DATA_FILE = os.path.join(os.path.dirname(__file__), "..", "data", "india_cities.tsv")

# The 36 states and union territories (names as shown on the map), each with the
# spellings, old names and vehicle-registration codes founders actually type.
STATES = {
    "Andaman and Nicobar Islands": ["andaman and nicobar", "andaman & nicobar", "andaman", "an"],
    "Andhra Pradesh": ["ap"],
    "Arunachal Pradesh": ["ar"],
    "Assam": ["as"],
    "Bihar": ["br"],
    "Chandigarh": ["ch"],
    "Chhattisgarh": ["chattisgarh", "cg", "ct"],
    "Dadra and Nagar Haveli and Daman and Diu": ["dadra and nagar haveli", "daman and diu", "dnh", "dd", "dn"],
    "Delhi": ["new delhi", "nct of delhi", "national capital territory of delhi", "nct", "dl"],
    "Goa": ["ga"],
    "Gujarat": ["gj"],
    "Haryana": ["hr"],
    "Himachal Pradesh": ["hp"],
    "Jammu and Kashmir": ["jammu & kashmir", "j&k", "j & k", "jk"],
    "Jharkhand": ["jh"],
    "Karnataka": ["ka"],
    "Kerala": ["kl"],
    "Ladakh": ["la"],
    "Lakshadweep": ["ld"],
    "Madhya Pradesh": ["mp"],
    "Maharashtra": ["mh"],
    "Manipur": ["mn"],
    "Meghalaya": ["ml"],
    "Mizoram": ["mz"],
    "Nagaland": ["nl"],
    "Odisha": ["orissa", "od", "or"],
    "Puducherry": ["pondicherry", "py"],
    "Punjab": ["pb"],
    "Rajasthan": ["rj"],
    "Sikkim": ["sk"],
    "Tamil Nadu": ["tamilnadu", "tn"],
    "Telangana": ["ts", "tg"],
    "Tripura": ["tr"],
    "Uttar Pradesh": ["up"],
    "Uttarakhand": ["uttaranchal", "uk", "ua"],
    "West Bengal": ["wb"],
}

# Old or English city names GeoNames may not list as alternates.
CITY_ALIASES = {
    "bangalore": "bengaluru", "bombay": "mumbai", "madras": "chennai", "calcutta": "kolkata",
    "gurgaon": "gurugram", "trivandrum": "thiruvananthapuram", "cochin": "kochi", "ernakulam": "kochi",
    "mysore": "mysuru", "mangalore": "mangaluru", "pondicherry": "puducherry", "baroda": "vadodara",
    "poona": "pune", "benares": "varanasi", "banaras": "varanasi", "allahabad": "prayagraj",
    "belgaum": "belagavi", "hubli": "hubballi", "gulbarga": "kalaburagi", "vizag": "visakhapatnam",
    "vishakhapatnam": "visakhapatnam", "calicut": "kozhikode", "trichy": "tiruchirappalli",
    "tiruchirapalli": "tiruchirappalli", "secunderabad": "hyderabad", "cyberabad": "hyderabad",
    "bhubaneshwar": "bhubaneswar", "kanpur nagar": "kanpur",
    # Startup neighbourhoods too small for the city list, pinned on their city.
    "koramangala": "bengaluru", "indiranagar": "bengaluru", "hsr layout": "bengaluru", "whitefield": "bengaluru",
    "electronic city": "bengaluru", "jayanagar": "bengaluru", "marathahalli": "bengaluru", "bellandur": "bengaluru",
    "jp nagar": "bengaluru", "btm layout": "bengaluru", "yelahanka": "bengaluru", "hebbal": "bengaluru",
    "andheri": "mumbai", "powai": "mumbai", "bandra": "mumbai", "bkc": "mumbai", "bandra kurla complex": "mumbai",
    "lower parel": "mumbai", "worli": "mumbai", "goregaon": "mumbai", "malad": "mumbai", "vikhroli": "mumbai",
    "hinjewadi": "pune", "kharadi": "pune", "baner": "pune", "viman nagar": "pune", "magarpatta": "pune",
    "hitec city": "hyderabad", "hitech city": "hyderabad", "gachibowli": "hyderabad", "madhapur": "hyderabad",
    "kondapur": "hyderabad", "okhla": "delhi", "saket": "delhi", "nehru place": "delhi", "connaught place": "delhi",
    "guindy": "chennai", "taramani": "chennai", "omr": "chennai", "sholinganallur": "chennai", "technopark": "thiruvananthapuram",
    "infopark": "kochi", "kakkanad": "kochi", "salt lake": "kolkata", "sector v": "kolkata", "new town": "kolkata",
    "gift city": "gandhinagar",
}

# Two places closer than this are drawn as one pin (Delhi and New Delhi, for example).
MERGE_KM = 10


def norm(text):
    """Lower-case ASCII with single spaces: 'Bengaluru (Bangalore)' -> 'bengaluru bangalore'."""
    text = unicodedata.normalize("NFKD", text or "").encode("ascii", "ignore").decode()
    text = text.lower().replace("&", " and ")
    text = re.sub(r"[^a-z0-9]+", " ", text)
    return " ".join(text.split())


def _state_index():
    index = {}
    for name, aliases in STATES.items():
        for alias in [name, *aliases]:
            index[norm(alias)] = name
    return index


_STATE_INDEX = _state_index()


def state_name(text):
    """The canonical state/UT name for what a founder typed, or None."""
    return _STATE_INDEX.get(norm(text)) if text else None


@dataclass(frozen=True)
class City:
    id: int
    name: str
    state: str
    lat: float
    lng: float
    population: int
    parent: int = 0   # a section of a bigger city (Andheri -> Mumbai) is pinned on that city


@dataclass(frozen=True)
class Place:
    key: str          # stable id for the pin: "c<geonameid>" or "s<state>"
    name: str
    state: str
    lat: float
    lng: float
    precision: str    # "city" or "state"
    population: int = 0


@lru_cache(maxsize=1)
def _cities():
    """(cities by id, name -> [(match rank, City)]). Rank 0 is the official name, 1 an alternate."""
    by_id, by_name = {}, {}
    if not os.path.exists(DATA_FILE):
        return by_id, by_name
    with open(DATA_FILE, encoding="utf-8", newline="") as handle:
        for row in csv.DictReader(handle, delimiter="\t"):
            city = City(int(row["id"]), row["name"], row["state"], float(row["lat"]), float(row["lng"]),
                        int(row["population"] or 0), int(row["parent"] or 0))
            by_id[city.id] = city
            names = [(0, city.name)] + [(1, alt) for alt in row["alternates"].split("|") if alt]
            for rank, name in names:
                key = norm(name)
                if key:
                    by_name.setdefault(key, []).append((rank, city))
    return by_id, by_name


@lru_cache(maxsize=1)
def _state_points():
    """Label point of each state, written by tools/build_map_data.py into the cities file's sibling."""
    path = os.path.join(os.path.dirname(DATA_FILE), "india_state_points.tsv")
    points = {}
    if os.path.exists(path):
        with open(path, encoding="utf-8", newline="") as handle:
            for row in csv.DictReader(handle, delimiter="\t"):
                points[row["state"]] = (float(row["lat"]), float(row["lng"]))
    return points


def _best(candidates, state):
    """Prefer a match in the founder's state, then the official name, then the bigger place."""
    return min(candidates, key=lambda rc: (state is not None and rc[1].state != state, rc[0], -rc[1].population))[1]


# "Andheri East", "North Goa district": the compass word or "district" is not part of the place's name.
_QUALIFIERS = re.compile(r"\b(east|west|north|south|district|dist)\b")


def _lookup(text, state):
    by_id, by_name = _cities()
    key = norm(text)
    if not key:
        return None
    # An alias wins over a same-named entry: Secunderabad and Whitefield are pinned on their city.
    found = by_name.get(CITY_ALIASES.get(key, "")) or by_name.get(key)
    if not found:
        bare = " ".join(_QUALIFIERS.sub(" ", key).split())
        if bare and bare != key:
            found = by_name.get(CITY_ALIASES.get(bare, "")) or by_name.get(bare)
    if not found:
        return None
    city = _best(found, state)
    return by_id.get(city.parent, city)


@lru_cache(maxsize=4096)
def locate(city, state=None):
    """Where to pin a startup, or None when neither the city nor the state is recognised."""
    state = state_name(state)
    parts = [city or ""] + [p for p in re.split(r"[,/()-]", city or "") if p.strip()]
    for part in parts:
        match = _lookup(part, state)
        if match:
            return Place(f"c{match.id}", match.name, match.state, match.lat, match.lng, "city", match.population)
    for part in [state or ""] + parts:
        name = state_name(part) if part else None
        point = _state_points().get(name) if name else None
        if point:
            return Place(f"s{norm(name).replace(' ', '-')}", name, name, point[0], point[1], "state")
    return None


def distance_km(a_lat, a_lng, b_lat, b_lng):
    rad = math.radians
    dlat, dlng = rad(b_lat - a_lat), rad(b_lng - a_lng)
    h = math.sin(dlat / 2) ** 2 + math.cos(rad(a_lat)) * math.cos(rad(b_lat)) * math.sin(dlng / 2) ** 2
    return 6371 * 2 * math.asin(math.sqrt(h))


def city_suggestions(limit=500):
    """The biggest cities, for the City field's suggestion list: [(name, state)]."""
    by_id, _ = _cities()
    seen, out = set(), []
    for city in sorted(by_id.values(), key=lambda c: -c.population):
        if city.parent:          # a part of a bigger city: suggest the city itself
            continue
        if city.name not in seen:
            seen.add(city.name)
            out.append((city.name, city.state))
        if len(out) >= limit:
            break
    return sorted(out)
