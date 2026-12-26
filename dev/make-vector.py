# -*- coding: utf-8 -*-
"""Make a vector basemap for the map window: Natural Earth -> one small .mcv file.

    python dev/make-vector.py             # the world at 1:110m, one band, ~135 KiB
    python dev/make-vector.py --detail    # plus a 1:10m band for regional zoom, a few MiB

The client draws it under the grid with GDI at any zoom: lines stay one pixel wide and
crisp, because they are re-projected every frame instead of being a picture scaled up.
Cities travel in the same file as points with names, so a wide view says where the towns are.

There are deliberately no country borders and no country names: a political layer is a
statement, and everyone reads those lines differently. Land, water, rivers, cities; the
detail band also carries the Natural Earth 10m roads in two tiers (major highways and
rank<=4 roads bright, the rest of the road network softly as the minor tier; tracks and
ferries left out) so a regional view shows how the towns are connected without gaps. The
rail network (all Natural Earth 10m railroads, railroad ferries left out) ships in the
detail band as class 8 and is drawn by the client as a dim solid 1 px line, quieter than
the minor roads. Natural Earth 10m urban areas ship in the detail band as class 4 and give
the cities a soft built-up fill under the labels and roads. The Kerch Strait road bridge
is added by hand as a major road (Natural Earth still leaves the road cut at the strait;
its railroad layer already crosses there), so the Crimean bridge is not a break.

File layout (little endian), see also the reader in noconnect.c:

    char magic[4] = "MCV1"
    u32  version    (2)
    i32  lat1, lon1, lat2, lon2      corners, 1e-6 degrees, north-west and south-east
    u32  nbands
    u32  flags       bit 0: made from OSM data (attribution required)
    f32  band_min_pxdeg[8]           band b is used when zoom >= thr[b]
    u32  name_count
    u32  name_offset                 from the start of the file
    per band:
        u32 nfeat
        per feature:  u8 cls, u8 rank, u16 name_id, u32 npts,
                      then npts * (i32 lon6, i32 lat6)
    the name table at name_offset:
        u32 count, then per name u32 code units, then "ru\0en\0" in UTF-16LE

Classes: 1 land, 2 water, 3 river, 4 urban area, 5 border, 6 road major, 7 road minor,
8 rail, 9 city (a point), 10 country label (a point). rank is a priority 1..7 for labels:
higher ranks appear only when zoomed in (see vm_label_thr in the client).

Bands are levels of detail: band 0 is used everywhere, band 1 only when the view is close
enough that the coarse geometry would show its corners (around 1,000 km across). --detail
simplifies the 1:10m data to 0.005 degrees, which is a quarter of a pixel at that zoom.
Labels live in band 0 only and are drawn on top of whichever band is active.

Data: Natural Earth (public domain), cached in dev/cache/ and fetched on first run.
"""
import argparse
import json
import math
import os
import struct
import sys
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.abspath(os.path.join(HERE, ".."))
CACHE = os.path.join(HERE, "cache")
BASE = "https://raw.githubusercontent.com/nvkelso/natural-earth-vector/master/geojson/"

CLS_LAND, CLS_WATER, CLS_RIVER, CLS_URBAN, CLS_BORDER, CLS_ROAD_MAJOR, CLS_ROAD_MINOR, \
    CLS_RAIL = 1, 2, 3, 4, 5, 6, 7, 8
CLS_CITY, CLS_COUNTRY = 9, 10

WORLD = {
    "land": "ne_110m_land.geojson",
    "lakes": "ne_110m_lakes.geojson",
}
DETAIL = {
    "land": "ne_10m_land.geojson",
    "lakes": "ne_10m_lakes.geojson",
    "rivers": "ne_10m_rivers_lake_centerlines.geojson",
    "roads": "ne_10m_roads.geojson",
    "railroads": "ne_10m_railroads.geojson",
    "urban": "ne_10m_urban_areas.geojson",
}
PLACES = "ne_10m_populated_places.geojson"

# a city's rank decides when its name appears: 1 = world scale, 6 = only up close
# the tiers are chosen for what the window can hold: on the whole-world view the list
# should be the dozen biggest, not every million-plus town
CITY_RANK = [(8000000, 1), (3000000, 2), (1000000, 3), (300000, 4), (30000, 5)]

# Road connectors missing from Natural Earth 10m roads. The Kerch Strait road bridge (2018)
# is left as a gap between the Kerch approach (36.477, 45.356) and the Taman road
# (36.665, 45.346) in the source; the railroad layer already has a line across the strait.
EXTRA_ROAD_MAJOR = [
    [(36.477, 45.356), (36.510, 45.352), (36.545, 45.345), (36.580, 45.338),
     (36.615, 45.336), (36.645, 45.340), (36.665, 45.346)],
]


def load(name):
    path = os.path.join(CACHE, name)
    if not os.path.exists(path) or os.path.getsize(path) < 1024:
        os.makedirs(CACHE, exist_ok=True)
        print("fetching %s ..." % name)
        try:
            req = urllib.request.Request(BASE + name, headers={"User-Agent": "noconnect/1.0"})
            with urllib.request.urlopen(req, timeout=300) as r, open(path, "wb") as f:
                while True:
                    b = r.read(1024 * 1024)
                    if not b:
                        break
                    f.write(b)
        except Exception as e:
            print("cannot fetch %s: %s" % (name, e))
            sys.exit(1)
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def outer_rings(geom):
    """Polygon / MultiPolygon -> outer rings; LineString / MultiLineString -> lines."""
    t = geom.get("type")
    if t == "Polygon":
        return [geom["coordinates"][0]] if geom["coordinates"] else []
    if t == "MultiPolygon":
        return [p[0] for p in geom["coordinates"] if p]
    if t == "LineString":
        return [geom["coordinates"]]
    if t == "MultiLineString":
        return geom["coordinates"]
    return []


def simplify(pts, eps):
    """Ramer-Douglas-Peucker, iterative, on a list of (lon, lat). Keeps the endpoints."""
    n = len(pts)
    if n < 3:
        return pts
    keep = [False] * n
    keep[0] = keep[n - 1] = True
    stack = [(0, n - 1)]
    while stack:
        a, b = stack.pop()
        if b <= a + 1:
            continue
        x1, y1 = pts[a]
        x2, y2 = pts[b]
        dx, dy = x2 - x1, y2 - y1
        norm = math.hypot(dx, dy)
        best, idx = -1.0, -1
        for i in range(a + 1, b):
            px, py = pts[i]
            if norm == 0.0:
                d = math.hypot(px - x1, py - y1)
            else:
                d = abs(dy * px - dx * py + x2 * y1 - y2 * x1) / norm
            if d > best:
                best, idx = d, i
        if best > eps:
            keep[idx] = True
            stack.append((a, idx))
            stack.append((idx, b))
    return [p for p, k in zip(pts, keep) if k]


def name_id(names, ru, en):
    """Every label carries both languages: the client picks by its ui language."""
    if not ru and not en:
        return 0
    key = (ru, en)
    try:
        return names.index(key)
    except ValueError:
        names.append(key)
        return len(names) - 1


def collect(files, eps, labels, names):
    """(cls, rank, name_id, points) for one level of detail."""
    out = []
    for f in files.get("land", []):
        for ring in outer_rings(f["geometry"]):
            if len(ring) >= 3:
                out.append((CLS_LAND, 0, 0, simplify(ring, eps)))
    # Urban areas: all Natural Earth 10m built-up polygons, drawn as a soft fill under
    # the water, rivers, roads and labels. Their own polygons are outer rings only.
    for f in files.get("urban", []):
        for ring in outer_rings(f["geometry"]):
            if len(ring) >= 3:
                out.append((CLS_URBAN, 0, 0, simplify(ring, eps)))
    for f in files.get("lakes", []):
        for ring in outer_rings(f["geometry"]):
            if len(ring) >= 3:
                out.append((CLS_WATER, 0, 0, simplify(ring, eps)))
    for f in files.get("rivers", []):
        for ln in outer_rings(f["geometry"]):
            if len(ln) >= 2:
                out.append((CLS_RIVER, 0, 0, simplify(ln, eps)))
    # Roads: two tiers. Major: highways, beltways and rank<=4 roads. Minor: every other
    # road except tracks and ferries - dropping the rank 5-10 pieces left dead-end stubs,
    # because Natural Earth splits one route into segments of different ranks/types; the
    # full network is drawn softly (class 7) under the bright major lines.
    for f in files.get("roads", []):
        pr = f.get("properties") or {}
        typ = pr.get("type")
        rank = pr.get("scalerank") or 0
        if typ in ("Track", "Ferry Route", "Ferry, seasonal"):
            continue
        if typ in ("Major Highway", "Beltway", "Bypass") or \
           (typ in ("Road", "Unknown") and rank <= 4):
            cls = CLS_ROAD_MAJOR
        else:
            cls = CLS_ROAD_MINOR
        for ln in outer_rings(f["geometry"]):
            if len(ln) >= 2:
                out.append((cls, 0, 0, simplify(ln, eps)))
    if "roads" in files:          # detail band only: the world band has no roads
        for pts in EXTRA_ROAD_MAJOR:
            out.append((CLS_ROAD_MAJOR, 0, 0, list(pts)))
    # Railroads: every main and branch line, but not the train ferries (those are water
    # crossings, not track). They go into class 8 and the client draws them as a dim line.
    for f in files.get("railroads", []):
        pr = f.get("properties") or {}
        if pr.get("featurecla") != "Railroad":
            continue
        for ln in outer_rings(f["geometry"]):
            if len(ln) >= 2:
                out.append((CLS_RAIL, 0, 0, simplify(ln, eps)))
    return out


def collect_cities(features, names):
    """City points, biggest first, so the painter's 160 label slots go to the big ones."""
    out = []
    for f in features:
        pr = f["properties"]
        nm = pr.get("NAME_RU") or pr.get("NAME") or ""
        pop = int(pr.get("POP_MAX") or 0)
        lon, lat = f["geometry"]["coordinates"][:2]
        if not nm:
            continue
        rank = 6
        for limit, r in CITY_RANK:
            if pop >= limit:
                rank = r
                break
        out.append((pop, (CLS_CITY, rank,
                          name_id(names, pr.get("NAME_RU") or "", pr.get("NAME") or ""),
                          [(lon, lat)])))
    out.sort(key=lambda x: -x[0])
    return [f for _, f in out]


def band_bytes(feats):
    body = bytearray(struct.pack("<I", len(feats)))
    for cls, rank, nid, pts in feats:
        body += struct.pack("<BBHI", cls, rank, nid, len(pts))
        for lon, lat in pts:
            body += struct.pack("<ii", int(round(lon * 1e6)), int(round(lat * 1e6)))
    return body


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default=os.path.join(REPO, "noconnect-vector.mcv"))
    ap.add_argument("--detail", action="store_true",
                    help="add a 1:10m band for regional zoom (a few MiB)")
    ap.add_argument("--eps", type=float, default=0.005,
                    help="simplification of the 1:10m band, degrees (default 0.005)")
    ap.add_argument("--thr", type=float, default=80.0,
                    help="px per degree where the 1:10m band takes over (default 80, "
                         "a view about 1,000 km across)")
    ap.add_argument("--no-cities", action="store_true", help="skip the city points")
    a = ap.parse_args()

    names = [("", "")]               # id 0 is "no name"
    thr = [0.0] * 8
    band0 = collect({k: load(v)["features"] for k, v in WORLD.items()}, 0.0, False, names)
    if not a.no_cities:
        cities = collect_cities(load(PLACES)["features"], names)
        print("cities: %d" % len(cities))
        band0 += cities
    bands = [band0]
    if a.detail:
        bands.append(collect({k: load(v)["features"] for k, v in DETAIL.items()}, a.eps,
                             False, names))
        thr[1] = a.thr

    body = bytearray()
    for feats in bands:
        body += band_bytes(feats)

    table = bytearray(struct.pack("<I", len(names)))
    for ru, en in names:
        body2 = ru.encode("utf-16-le") + b"\x00\x00" + en.encode("utf-16-le") + b"\x00\x00"
        table += struct.pack("<I", len(body2) // 2)
        table += body2

    name_off = 72 + len(body)
    head = struct.pack("<4sIiiiiII8fII", b"MCV1", 3,
                       90 * 1000000, -180 * 1000000, -90 * 1000000, 180 * 1000000,
                       len(bands), 0, *thr, len(names), name_off)

    with open(a.out, "wb") as f:
        f.write(head)
        f.write(body)
        f.write(table)

    total = len(head) + len(body) + len(table)
    print("saved %s (%d KiB, %d bands, %d names)" % (a.out, total // 1024, len(bands), len(names)))
    for i, feats in enumerate(bands):
        n = sum(len(p) for _, _, _, p in feats)
        cities = sum(1 for c, _, _, _ in feats if c == CLS_CITY)
        print("  band %d: %6d features %7d points %5d cities, from pxdeg >= %.1f"
              % (i, len(feats), n, cities, thr[i]))
    print("data: Natural Earth (public domain)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
