# -*- coding: utf-8 -*-
"""Make the optional basemap for the map window: OSM tiles stitched into one BMP.

    python dev/make-basemap.py --lat1 55.95 --lon1 37.30 --lat2 55.55 --lon2 37.95 --zoom 11

Writes meshcore-basemap.bmp next to the exe (or --out) and prints the `mapbox=` line to put
into noconnect.ini. The client then draws that picture under its grid, dimmed, with the
attribution in the corner.

One-off tool: the client itself never touches the network. Tiles are fetched once, at a small
zoom and a small area, which is what the OSM tile policy allows for personal use; the data is
(c) OpenStreetMap contributors, ODbL.

The picture is Web Mercator while the client projects linearly in latitude; over a couple of
degrees the difference is well under one percent, so the dots stay where they belong.
"""
import argparse
import math
import os
import sys
import urllib.request

from PIL import Image

UA = "noconnect/1.0 (personal use; basemap generator)"
TILE = "https://tile.openstreetmap.org/%d/%d/%d.png"
HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.abspath(os.path.join(HERE, ".."))


def deg2num(lat, lon, z):
    n = 2 ** z
    x = int((lon + 180.0) / 360.0 * n)
    y = int((1.0 - math.asinh(math.tan(math.radians(lat))) / math.pi) / 2.0 * n)
    return max(0, min(n - 1, x)), max(0, min(n - 1, y))


def num2deg(x, y, z):
    n = 2 ** z
    lon = x / n * 360.0 - 180.0
    lat = math.degrees(math.atan(math.sinh(math.pi * (1 - 2 * y / n))))
    return lat, lon


def fetch(z, x, y):
    req = urllib.request.Request(TILE % (z, x, y), headers={"User-Agent": UA})
    with urllib.request.urlopen(req, timeout=20) as r:
        data = r.read()
    from io import BytesIO
    return Image.open(BytesIO(data)).convert("RGB")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--lat1", type=float, required=True, help="north edge")
    ap.add_argument("--lon1", type=float, required=True, help="west edge")
    ap.add_argument("--lat2", type=float, required=True, help="south edge")
    ap.add_argument("--lon2", type=float, required=True, help="east edge")
    ap.add_argument("--zoom", type=int, default=11)
    ap.add_argument("--max-tiles", type=int, default=48)
    ap.add_argument("--out", default=os.path.join(REPO, "meshcore-basemap.bmp"))
    a = ap.parse_args()

    if a.lat1 <= a.lat2 or a.lon1 >= a.lon2:
        print("lat1 must be north of lat2, lon1 west of lon2")
        return 1

    x0, y0 = deg2num(a.lat1, a.lon1, a.zoom)
    x1, y1 = deg2num(a.lat2, a.lon2, a.zoom)
    cols, rows = x1 - x0 + 1, y1 - y0 + 1
    total = cols * rows
    print("tiles: %d x %d = %d at z%d" % (cols, rows, total, a.zoom))
    if total > a.max_tiles:
        print("too many tiles (%d > %d): lower the zoom or the area" % (total, a.max_tiles))
        return 1

    canvas = Image.new("RGB", (cols * 256, rows * 256))
    done = 0
    for ty in range(y0, y1 + 1):
        for tx in range(x0, x1 + 1):
            try:
                canvas.paste(fetch(a.zoom, tx, ty), ((tx - x0) * 256, (ty - y0) * 256))
            except Exception as e:                      # noqa: BLE001 - report and stop
                print("tile %d/%d/%d failed: %s" % (a.zoom, tx, ty, e))
                return 1
            done += 1
            if done % 4 == 0 or done == total:
                print("  %d/%d" % (done, total), flush=True)

    canvas.save(a.out)
    nw_lat, nw_lon = num2deg(x0, y0, a.zoom)
    se_lat, se_lon = num2deg(x1 + 1, y1 + 1, a.zoom)
    print("saved %s (%dx%d)" % (a.out, canvas.width, canvas.height))
    print("put this line into noconnect.ini next to the exe:")
    print("mapbox=%.6f,%.6f,%.6f,%.6f" % (nw_lat, nw_lon, se_lat, se_lon))
    print("data (c) OpenStreetMap contributors, ODbL")
    return 0


if __name__ == "__main__":
    sys.exit(main())
