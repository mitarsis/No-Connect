# -*- coding: utf-8 -*-
"""Render a rough world map for the map window: Natural Earth 110m -> one BMP.

    python dev/render-world.py            # 4096x2048 into meshcore-world.bmp

The client draws `meshcore-world.bmp` under its regional basemap (if any) with the corners
from `mapboxw=` in the ini; this script prints that line. Data is Natural Earth 1:110m
(public domain), fetched once as GeoJSON; the client never touches the network.

Equirectangular (plate carree) on purpose: the client projects linearly in latitude, so the
picture lands exactly where it should. At a 700 km view it is a coarse backdrop - continents
and borders, no cities - which is what a world map can honestly be at that scale.
"""
import argparse
import json
import os
import sys
import urllib.request

from PIL import Image, ImageDraw

BASE = ("https://raw.githubusercontent.com/nvkelso/natural-earth-vector/master/geojson/")
FILES = {
    "land": "ne_110m_land.geojson",
    "countries": "ne_110m_admin_0_countries.geojson",
    "lakes": "ne_110m_lakes.geojson",
}
HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.abspath(os.path.join(HERE, ".."))
CACHE = os.path.join(HERE, "cache")

SEA = (14, 28, 42)
LAND = (64, 88, 84)
BORDER = (88, 106, 94)
LAKE = (24, 46, 66)


def fetch(name):
    os.makedirs(CACHE, exist_ok=True)
    path = os.path.join(CACHE, name)
    if os.path.exists(path) and os.path.getsize(path) > 1024:
        return path
    print("fetching %s" % name)
    req = urllib.request.Request(BASE + name, headers={"User-Agent": "noconnect/1.0"})
    with urllib.request.urlopen(req, timeout=60) as r:
        data = r.read()
    with open(path, "wb") as f:
        f.write(data)
    return path


def rings(geom):
    """Polygon / MultiPolygon -> list of rings (each a list of (lon, lat))."""
    t = geom.get("type")
    out = []
    if t == "Polygon":
        out = geom["coordinates"]
    elif t == "MultiPolygon":
        for poly in geom["coordinates"]:
            out.extend(poly)
    return out


def lines(geom):
    t = geom.get("type")
    if t == "LineString":
        return [geom["coordinates"]]
    if t == "MultiLineString":
        return geom["coordinates"]
    if t == "Polygon":
        return [geom["coordinates"][0]]
    if t == "MultiPolygon":
        return [p[0] for p in geom["coordinates"]]
    return []


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--width", type=int, default=4096)
    ap.add_argument("--height", type=int, default=2048)
    ap.add_argument("--out", default=os.path.join(REPO, "meshcore-world.bmp"))
    a = ap.parse_args()
    w, h = a.width, a.height

    def xy(lon, lat):
        return ((lon + 180.0) / 360.0 * w, (90.0 - lat) / 180.0 * h)

    img = Image.new("RGB", (w, h), SEA)
    d = ImageDraw.Draw(img)

    land = json.load(open(fetch(FILES["land"]), encoding="utf-8"))
    for f in land["features"]:
        for ring in rings(f["geometry"]):
            if len(ring) < 3:
                continue
            d.polygon([xy(p[0], p[1]) for p in ring], fill=LAND)

    lakes = json.load(open(fetch(FILES["lakes"]), encoding="utf-8"))
    for f in lakes["features"]:
        for ring in rings(f["geometry"]):
            if len(ring) < 3:
                continue
            d.polygon([xy(p[0], p[1]) for p in ring], fill=LAKE)

    countries = json.load(open(fetch(FILES["countries"]), encoding="utf-8"))
    for f in countries["features"]:
        for ln in lines(f["geometry"]):
            if len(ln) < 2:
                continue
            d.line([xy(p[0], p[1]) for p in ln], fill=BORDER, width=1)

    img.save(a.out)
    print("saved %s (%dx%d)" % (a.out, w, h))
    print("put this line into noconnect.ini next to the exe:")
    print("mapboxw=90.000000,-180.000000,-90.000000,180.000000")
    print("data: Natural Earth 1:110m (public domain)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
