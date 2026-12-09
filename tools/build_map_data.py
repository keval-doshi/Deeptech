"""Build the Startup Map's data files from public sources.

Outputs (all committed, so the app needs no build step):
  static/data/india-states.json   state shapes for the 3D map (official boundary of India)
  data/india_cities.tsv           Indian cities and towns with coordinates, for placing startups
  data/india_state_points.tsv     a point inside each state, used when only the state is known

Sources:
  State boundaries: DataMeet India community, States/Admin2 (CC BY 4.0)
    https://github.com/datameet/maps  It follows the Survey of India boundary, including
    Jammu and Kashmir and Ladakh in full (checked: the states add up to the
    official india-composite outline within 0.02% of area).
  Cities: GeoNames cities15000 + admin1CodesASCII (CC BY 4.0)  https://download.geonames.org/export/dump/

Steps (mapshaper: `npm install mapshaper`):
  mapshaper Admin2.shp -clean -simplify 1% weighting=0.7 keep-shapes -o simplified.json format=geojson precision=0.001
  mapshaper Admin2.shp -o raw.json format=geojson precision=0.0005
  mapshaper Admin2.shp -clean -points inner -o points.json format=geojson precision=0.001
  python tools/build_map_data.py --simplified simplified.json --raw raw.json --points points.json \
      --cities cities15000.txt --admin1 admin1CodesASCII.txt

mapshaper's simplification drops small islands (all of Lakshadweep but one), so islands
missing from the simplified file are added back from the raw file, each simplified on its own.
"""
import argparse
import csv
import json
import math
import os
import re
import sys
import zipfile

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, ROOT)
from services.geo import STATES, norm, state_name  # noqa: E402

SCALE = 1000            # coordinates stored as integer thousandths of a degree (~110 m)
MIN_ISLAND_KM2 = 0.25   # smaller islands are left out
MAX_ISLANDS = 60        # per state, largest first
ISLAND_TOLERANCE = 0.002  # degrees, Douglas-Peucker for recovered islands
PARENT_KM = 30          # a city "section" (GeoNames PPLX) joins the nearest bigger city within this distance


def area_km2(ring):
    lat0 = math.radians(sum(p[1] for p in ring) / len(ring))
    a = 0.0
    for (x1, y1), (x2, y2) in zip(ring, ring[1:] + ring[:1]):
        a += x1 * y2 - x2 * y1
    return abs(a) / 2 * 111.32 * 111.32 * math.cos(lat0)


def inside(point, ring):
    x, y = point
    hit = False
    for (x1, y1), (x2, y2) in zip(ring, ring[1:] + ring[:1]):
        if (y1 > y) != (y2 > y) and x < (x2 - x1) * (y - y1) / (y2 - y1) + x1:
            hit = not hit
    return hit


def bbox(ring):
    xs, ys = [p[0] for p in ring], [p[1] for p in ring]
    return min(xs), min(ys), max(xs), max(ys)


def centroid(ring):
    xs, ys = [p[0] for p in ring], [p[1] for p in ring]
    return sum(xs) / len(xs), sum(ys) / len(ys)


def covers(kept_ring, raw_ring):
    """True when a simplified polygon stands for this raw polygon (same island or mainland)."""
    a, b = bbox(kept_ring), bbox(raw_ring)
    ix = max(0.0, min(a[2], b[2]) - max(a[0], b[0]))
    iy = max(0.0, min(a[3], b[3]) - max(a[1], b[1]))
    if ix * iy == 0:
        return False
    union = (a[2] - a[0]) * (a[3] - a[1]) + (b[2] - b[0]) * (b[3] - b[1]) - ix * iy
    return ix * iy / union > 0.5 or inside(centroid(raw_ring), kept_ring)


def douglas_peucker(points, tolerance):
    if len(points) < 3:
        return points
    (x1, y1), (x2, y2) = points[0], points[-1]
    dx, dy = x2 - x1, y2 - y1
    length = math.hypot(dx, dy) or 1e-12
    worst, index = 0.0, 0
    for i in range(1, len(points) - 1):
        px, py = points[i]
        d = abs(dy * px - dx * py + x2 * y1 - y2 * x1) / length
        if d > worst:
            worst, index = d, i
    if worst <= tolerance:
        return [points[0], points[-1]]
    return douglas_peucker(points[:index + 1], tolerance)[:-1] + douglas_peucker(points[index:], tolerance)


def simplify_island(ring):
    ring = ring[:-1] if ring[0] == ring[-1] else ring
    # Split at the farthest point so the closed ring simplifies as two open paths.
    far = max(range(len(ring)), key=lambda i: (ring[i][0] - ring[0][0]) ** 2 + (ring[i][1] - ring[0][1]) ** 2)
    out = douglas_peucker(ring[:far + 1], ISLAND_TOLERANCE)[:-1] + douglas_peucker(ring[far:] + [ring[0]], ISLAND_TOLERANCE)[:-1]
    if len(out) < 4:  # tiny island: keep its shape roughly with a few evenly spaced points
        step = max(len(ring) // 6, 1)
        out = ring[::step][:8]
    return out


def polygons(geometry):
    if not geometry:
        return []
    return [geometry["coordinates"]] if geometry["type"] == "Polygon" else geometry["coordinates"]


def pack(ring):
    ring = ring[:-1] if len(ring) > 1 and ring[0] == ring[-1] else ring
    flat, last = [], None
    for lon, lat in ring:
        point = (round(lon * SCALE), round(lat * SCALE))
        if point != last:
            flat.extend(point)
            last = point
    return flat


def build_states(simplified_path, raw_path):
    simplified = {state_name(f["properties"]["ST_NM"]): f for f in json.load(open(simplified_path, encoding="utf-8"))["features"]}
    raw = {state_name(f["properties"]["ST_NM"]): f for f in json.load(open(raw_path, encoding="utf-8"))["features"]}
    missing = set(STATES) - set(simplified)
    if missing or None in simplified:
        raise SystemExit(f"State names not recognised or missing: {missing or [None]}")

    states, added_total = [], 0
    for name in STATES:
        kept = [p for p in polygons(simplified[name]["geometry"]) if len(p[0]) >= 4]
        # Raw islands with no simplified polygon around them were dropped by mapshaper.
        candidates = sorted((p for p in polygons(raw[name]["geometry"]) if area_km2(p[0]) >= MIN_ISLAND_KM2),
                            key=lambda p: -area_km2(p[0]))
        added = []
        for poly in candidates:
            if any(covers(k[0], poly[0]) for k in kept + added):
                continue
            ring = simplify_island([tuple(p) for p in poly[0]])
            if len(ring) >= 3:
                added.append([[list(p) for p in ring]])
            if len(added) >= MAX_ISLANDS:
                break
        added_total += len(added)
        packed = [[pack(ring) for ring in poly] for poly in kept + added]
        packed = [poly for poly in packed if len(poly[0]) >= 6]
        if not packed:
            raise SystemExit(f"{name} has no shape left")
        states.append({"name": name, "polygons": packed})
    return states, added_total


def build_points(points_path):
    out = {}
    for feature in json.load(open(points_path, encoding="utf-8"))["features"]:
        name = state_name(feature["properties"]["ST_NM"])
        lon, lat = feature["geometry"]["coordinates"]
        out[name] = (round(lat, 4), round(lon, 4))
    if set(out) != set(STATES):
        raise SystemExit(f"State points missing for {set(STATES) - set(out)}")
    return out


ALT_OK = re.compile(r"^[A-Za-z][A-Za-z .'-]{2,39}$")


def read_lines(path):
    if path.endswith(".zip"):
        with zipfile.ZipFile(path) as archive:
            return archive.read(archive.namelist()[0]).decode("utf-8").splitlines()
    return open(path, encoding="utf-8").read().splitlines()


def build_cities(cities_path, admin1_path):
    admin1 = {}
    for line in read_lines(admin1_path):
        code, name = line.split("\t")[:2]
        if code.startswith("IN."):
            admin1[code[3:]] = state_name(name)
    rows = []
    for line in read_lines(cities_path):
        c = line.split("\t")
        if len(c) < 15 or c[8] != "IN":
            continue
        state = admin1.get(c[10])
        if not state:
            continue
        name = c[1] if c[1].isascii() else c[2]
        own = norm(name)
        alternates, seen = [], {own}
        for alt in c[3].split(","):
            key = norm(alt)
            if ALT_OK.match(alt) and key not in seen and not state_name(alt):
                seen.add(key)
                alternates.append(alt.strip())
        rows.append({"id": int(c[0]), "name": name, "state": state, "lat": round(float(c[4]), 4),
                     "lng": round(float(c[5]), 4), "population": int(c[14] or 0), "code": c[7],
                     "alternates": alternates[:8]})

    # Sections of a city (Andheri, Whitefield...) point at the city itself.
    from services.geo import distance_km
    towns = [r for r in rows if r["code"] != "PPLX"]
    for row in rows:
        row["parent"] = ""
        if row["code"] == "PPLX":
            near = [t for t in towns if t["population"] > row["population"]
                    and distance_km(row["lat"], row["lng"], t["lat"], t["lng"]) <= PARENT_KM]
            if near:
                row["parent"] = min(near, key=lambda t: distance_km(row["lat"], row["lng"], t["lat"], t["lng"]))["id"]
    return sorted(rows, key=lambda r: (r["state"], r["name"]))


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    for arg in ("simplified", "raw", "points", "cities", "admin1"):
        parser.add_argument(f"--{arg}", required=True)
    args = parser.parse_args()

    states, added = build_states(args.simplified, args.raw)
    os.makedirs(os.path.join(ROOT, "static", "data"), exist_ok=True)
    out = {
        "attribution": "State boundaries: DataMeet India community (CC BY 4.0), official boundary of India",
        "scale": SCALE,
        "states": states,
    }
    path = os.path.join(ROOT, "static", "data", "india-states.json")
    with open(path, "w", encoding="utf-8") as handle:
        json.dump(out, handle, separators=(",", ":"))
    vertices = sum(len(r) // 2 for s in states for p in s["polygons"] for r in p)
    print(f"{path}: {len(states)} states, {vertices} points, {added} islands restored, {os.path.getsize(path)} bytes")

    os.makedirs(os.path.join(ROOT, "data"), exist_ok=True)
    points = build_points(args.points)
    with open(os.path.join(ROOT, "data", "india_state_points.tsv"), "w", encoding="utf-8", newline="") as handle:
        writer = csv.writer(handle, delimiter="\t", lineterminator="\n")
        writer.writerow(["state", "lat", "lng"])
        for name in STATES:
            writer.writerow([name, *points[name]])

    cities = build_cities(args.cities, args.admin1)
    path = os.path.join(ROOT, "data", "india_cities.tsv")
    with open(path, "w", encoding="utf-8", newline="") as handle:
        writer = csv.writer(handle, delimiter="\t", lineterminator="\n")
        writer.writerow(["id", "name", "state", "lat", "lng", "population", "parent", "alternates"])
        for r in cities:
            writer.writerow([r["id"], r["name"], r["state"], r["lat"], r["lng"], r["population"], r["parent"],
                             "|".join(r["alternates"])])
    print(f"{path}: {len(cities)} places, {sum(1 for r in cities if r['parent'])} city sections linked to their city")


if __name__ == "__main__":
    main()
