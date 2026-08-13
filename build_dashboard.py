#!/usr/bin/env python3
"""
=======================================================================
 BUILD FLOOD IMPACT DASHBOARD
=======================================================================

Renders `dashboard_template.html` + `flood_impact_data.json` into a single
self-contained page: Leaflet is inlined, every raster is a base64 data URI and
the village register is embedded JSON.  Nothing on the page expires and nothing
but the optional basemap tiles is fetched at view time.

Presentation lives here, not in the analysis: the raster palettes belong to the
dashboard and are re-rendered from the cached GeoTIFFs, so recolouring never
means re-running Earth Engine.

Colour assignment follows the data-viz method:

  * water is ONE hue in TWO shades -- flood is the vivid step, pre-existing
    water the deep step.  Both are water; one hue says so.
  * settlement exposure is an ORDINAL ramp in a DIFFERENT hue (orange), so a
    settlement mark can never be mistaken for a water pixel.  Its steps were
    put through the palette validator in both modes rather than eyeballed.

The deep navy used for pre-existing water on the light surface disappears
against the near-black dark basemap, so a muted steel step ships alongside it
and the page swaps them on theme change -- chunk for chunk.

Run:  python build_dashboard.py        (after flood_impact_analysis.py)
"""

from __future__ import annotations

import json
import os
import urllib.request

import rasterio

import flood_mapping as fm

TEMPLATE = "dashboard_template.html"
DATA     = "flood_impact_data.json"
OUTPUT   = "index.html"          # the GitHub Pages landing page
TMP      = "_gee_tmp"
VENDOR   = "_vendor"

LEAFLET = {
    "css": "https://unpkg.com/leaflet@1.9.4/dist/leaflet.css",
    "js":  "https://unpkg.com/leaflet@1.9.4/dist/leaflet.js",
}

# Water: one hue, two shades. Flood takes the vivid categorical step; standing
# water takes a deep step of the same ramp so it reads as "background water".
FLOOD_RGB      = (0x2A, 0x78, 0xD6)   # blue 450 -- newly inundated
WATER_RGB      = (0x0D, 0x36, 0x6B)   # blue 700 -- pre-existing, light theme
WATER_RGB_DARK = (0x8F, 0xA9, 0xC4)   # muted steel -- pre-existing, dark theme


def vendor(name: str, url: str) -> str:
    """Fetch once into _vendor/, reuse thereafter, so rebuilds work offline."""
    os.makedirs(VENDOR, exist_ok=True)
    path = os.path.join(VENDOR, name)
    if not os.path.exists(path):
        print(f"  Fetching {url} ...")
        with urllib.request.urlopen(url, timeout=60) as r:
            data = r.read()
        with open(path, "wb") as fh:
            fh.write(data)
    with open(path, encoding="utf-8") as fh:
        return fh.read()


def overlay(tif: str, rgb: tuple) -> dict | None:
    """uint8 GeoTIFF -> single-colour palette PNG chunks as data URIs.

    Chunking is shared with flood_mapping so the dashboard and the inundation
    map cut the raster identically; only the palette differs between the pages.
    """
    path = os.path.join(TMP, tif)
    if not os.path.exists(path):
        return None

    pal = [0, 0, 0, *rgb] + [0, 0, 0] * 254             # index 0 -> transparent
    chunks = fm.data_uri_chunks(path, pal)
    mb = sum(len(c["uri"]) for c in chunks) * 0.75 / 1e6   # base64 -> bytes
    with rasterio.open(path) as src:
        w, h = src.width, src.height
    print(f"  {tif:20s} {w}x{h} px -> {len(chunks)} chunk(s), {mb:.2f} MB PNG")
    return {"chunks": chunks}


def main() -> None:
    if not os.path.exists(DATA):
        raise SystemExit(f"[STOP] {DATA} not found — run flood_impact_analysis.py first.")

    print("> Loading analysis output ...")
    with open(DATA, encoding="utf-8") as fh:
        data = json.load(fh)

    print("> Re-rendering rasters in the dashboard palette ...")
    flood = overlay("impact_flood.tif", FLOOD_RGB)
    water = overlay("impact_water.tif", WATER_RGB)
    water_dark = overlay("impact_water.tif", WATER_RGB_DARK)
    if flood and water and water_dark:
        # Same raster, same chunking, so the dark variant lines up chunk for
        # chunk with the light one and can ride along on each.
        for light, dark in zip(water["chunks"], water_dark["chunks"]):
            light["uri_dark"] = dark["uri"]
        data["overlays"] = {"flood": flood, "water": water}
    else:
        print("  [!] cached GeoTIFFs missing — keeping the analysis-run overlays.\n"
              "      Re-run flood_impact_analysis.py to restore the page palette.")

    print("> Inlining Leaflet ...")
    css = vendor("leaflet.css", LEAFLET["css"])
    js  = vendor("leaflet.js",  LEAFLET["js"])
    # Leaflet's stylesheet points at sprite PNGs we never use (default markers);
    # the page draws canvas circle markers instead, so drop the dead references
    # rather than ship broken relative URLs in a standalone file.
    css = css.replace("url(images/", "url(data:,#")

    with open(TEMPLATE, encoding="utf-8") as fh:
        html = fh.read()

    payload = json.dumps(data, ensure_ascii=False, separators=(",", ":"))
    # The payload rides in a <script type="application/json"> block, so the only
    # sequence that can break out of it is a literal "</script".
    payload = payload.replace("</", "<\\/")

    html = (html
            .replace("__LEAFLET_CSS__", css)
            .replace("__LEAFLET_JS__", js)
            .replace("__DATA__", payload))

    with open(OUTPUT, "w", encoding="utf-8") as fh:
        fh.write(html)

    mb = os.path.getsize(OUTPUT) / 1e6
    t = data["totals"]
    print("\n" + "-" * 62)
    print(f"  {OUTPUT}  ({mb:.1f} MB)")
    print(f"  {t['flood_km2']:.1f} km² newly inundated · "
          f"{t['affected']} of {t['villages']} villages moderate+ exposure")
    print(f"  Open it in any browser — no server required.")
    print("-" * 62)


if __name__ == "__main__":
    main()
