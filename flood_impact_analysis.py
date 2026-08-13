#!/usr/bin/env python3
"""
=======================================================================
 FLOOD IMPACT ANALYSIS -- Lemyethna / Hinthada / Kyonpyaw / Yegyi
=======================================================================

Takes the Sentinel-1 flood mask produced by `flood_mapping.py` (same dates,
same orbit, same thresholds -- the detection code is imported, not copied)
and turns it into *impact* statistics:

  * per-village   exposure  -- share of the land within 500 m / 1500 m of each
                              settlement point that is newly inundated
  * per-township  zonal     -- flooded area, % of township, villages by severity
  * per-village-tract       -- same, at the administrative unit relief is
                              actually organised around

Writes `flood_impact_data.json`, which `build_dashboard.py` renders into a
self-contained HTML dashboard.

Run:  python flood_impact_analysis.py
"""

from __future__ import annotations

import json
import os
import time

import ee
import numpy as np

import flood_mapping as fm

# ──────────────────────────────────────────────────────────────────────────────
# CONFIGURATION
# ──────────────────────────────────────────────────────────────────────────────

TOWNSHIP_GEOJSON = "MyanmarTownshipBoundaries.geojson"
VILLAGE_GEOJSON  = "bago_region_villages.geojson"
AOI_GEOJSON      = "AOI.geojson"   # the analysis AOI, supplied as a polygon


OUT_PARTS   = "aoi_townships.geojson"        # the 4 townships separately -- zonal stats + dashboard
OUT_DATA    = "flood_impact_data.json"

# Exposure buffers around each village point.  A village point is a centroid,
# not a footprint, so the flooded share of a disc around it is the closest
# available proxy for "is this settlement in the water".
BUF_NEAR_M  = 500        # settlement + immediate surroundings
BUF_WIDE_M  = 1500       # surrounding farmland / access routes

SCALE_NEAR  = 10         # native S1 resolution for the primary metric
# The 1500 m disc is 9x the area of the 500 m one. Sampling it at 10 m would put
# ~106 M pixels in a single 150-village reduceRegions call, which GEE rejects.
# 20 m here is a sampling density for a context statistic, not the resolution of
# anything shown on a map -- the severity classification uses SCALE_NEAR.
SCALE_WIDE  = 20
SCALE_ZONAL = 10         # township / tract zonal statistics, native resolution

CHUNK       = 150        # villages per reduceRegions request
MAX_RETRY   = 4

# Display raster for the dashboard web map -- native Sentinel-1 spacing.
DISPLAY_SCALE = 10

# Severity thresholds on the 500 m flooded share (% of assessed land).
SEVERITY_BINS = [
    ("Severe",   50.0),
    ("High",     25.0),
    ("Moderate", 10.0),
    ("Low",       2.0),
    ("Minimal",   0.0),
]
SEVERITY_ORDER = ["Severe", "High", "Moderate", "Low", "Minimal"]


def classify(pct: float | None) -> str:
    if pct is None:
        return "No data"
    for name, lo in SEVERITY_BINS:
        if pct >= lo:
            return name
    return "Minimal"


# ──────────────────────────────────────────────────────────────────────────────
# 1. ADMIN DATA -- FILTER TO THE FOUR TOWNSHIPS
# ──────────────────────────────────────────────────────────────────────────────

def load_json(path: str) -> dict:
    with open(path, encoding="utf-8") as fh:
        return json.load(fh)


def build_aoi() -> tuple[dict, list, dict, dict]:
    """
    Return (township FeatureCollection clipped to the AOI, village list, bbox,
    aoi geojson).

    The AOI here is a supplied POLYGON, not a union of whole townships, so both
    the zonal units and the village set are derived by intersecting against it:

      * townships are CLIPPED to the AOI.  The flood mask is clipped to the AOI
        too, so reducing it over a whole township would divide flooded area
        inside the AOI by a total area mostly outside it -- every percentage
        would be wrong, and wrong in a direction that looks reassuring.
      * villages are kept only if the point falls INSIDE the AOI.  Filtering by
        TS_PCODE instead would drag in the rest of each township, most of which
        this run cannot assess.
    """
    from shapely.geometry import shape, mapping, Point
    from shapely.ops import unary_union

    aoi_gj = load_json(AOI_GEOJSON)
    feats = (aoi_gj["features"] if aoi_gj.get("type") == "FeatureCollection"
             else [aoi_gj] if aoi_gj.get("type") == "Feature"
             else [{"type": "Feature", "geometry": aoi_gj, "properties": {}}])
    aoi_shape = unary_union([shape(f["geometry"]) for f in feats])

    ts_fc = load_json(TOWNSHIP_GEOJSON)
    ts_feats = []
    for f in ts_fc["features"]:
        g = shape(f["geometry"])
        if not g.intersects(aoi_shape):
            continue
        clipped = g.intersection(aoi_shape)
        if clipped.is_empty:
            continue
        props = dict(f["properties"])
        props["clipped_to_aoi"] = True
        ts_feats.append({"type": "Feature", "geometry": mapping(clipped),
                         "properties": props})
    if not ts_feats:
        raise SystemExit(f"[STOP] no township in {TOWNSHIP_GEOJSON} intersects "
                         f"{AOI_GEOJSON}.")
    print(f"> Townships intersecting the AOI: {len(ts_feats)} -> "
          f"{sorted(f['properties']['TS'] for f in ts_feats)}")

    vil_fc = load_json(VILLAGE_GEOJSON)
    vil_feats = [f for f in vil_fc["features"]
                 if aoi_shape.contains(Point(f["geometry"]["coordinates"]))]
    print(f"> Villages inside the AOI: {len(vil_feats)} of "
          f"{len(vil_fc['features'])} in the region file")
    if not vil_feats:
        raise SystemExit(f"[STOP] no village point in {VILLAGE_GEOJSON} falls "
                         f"inside {AOI_GEOJSON}.")

    b = aoi_shape.bounds
    bbox = {"west": b[0], "south": b[1], "east": b[2], "north": b[3]}

    aoi_fc = {"type": "FeatureCollection", "features": ts_feats}
    with open(OUT_PARTS, "w", encoding="utf-8") as fh:
        json.dump(aoi_fc, fh)
    print(f"> Wrote {OUT_PARTS}")

    return aoi_fc, vil_feats, bbox, aoi_gj


# ──────────────────────────────────────────────────────────────────────────────
# 2. FLOOD MASK -- reuse flood_mapping's detection, unchanged
# ──────────────────────────────────────────────────────────────────────────────

def build_flood_layers(aoi_geom: ee.Geometry):
    print("\n> Rebuilding Sentinel-1 flood mask "
          f"({fm.PRE_FLOOD_DATE} -> {fm.POST_FLOOD_DATE}) ...")

    # preflight() also decides WHICH collection to read: S1_GRD lags ingestion
    # and may not hold a very recent date, in which case the linear-power
    # S1_GRD_FLOAT is used for both composites and converted to dB.  Passing the
    # choice through is what keeps this analysis on exactly the same pixels as
    # the published inundation map.
    cid, is_linear = fm.preflight(aoi_geom)

    pre  = fm.speckle_filter(fm.load_s1(aoi_geom, fm.PRE_FLOOD_DATE,
                                        fm.DATE_WINDOW,
                                        cid=cid, is_linear=is_linear))
    post = fm.speckle_filter(fm.load_s1(aoi_geom, fm.POST_FLOOD_DATE,
                                        fm.DATE_WINDOW,
                                        cid=cid, is_linear=is_linear))
    flood_mask, perm_water, _ = fm.detect_floods(pre, post, aoi_geom)

    # Two companion bands make every statistic below self-describing:
    #   flood -- 1 where newly inundated, 0 elsewhere (unmasked, so a mean over
    #            a region is a true areal fraction rather than a fraction of
    #            whatever happened to be unmasked)
    #   valid -- 1 where the pixel could be assessed at all (the flood mask
    #            inherits the DEM's sea NoData and the S1 footprint)
    stack = ee.Image.cat([
        flood_mask.unmask(0).rename("flood"),
        flood_mask.mask().rename("valid"),
    ]).toFloat()

    return flood_mask, perm_water, stack, cid


# ──────────────────────────────────────────────────────────────────────────────
# 3. VILLAGE EXPOSURE
# ──────────────────────────────────────────────────────────────────────────────

def _retry(fn, label: str):
    """GEE occasionally returns transient 429/500s on large reduceRegions."""
    for attempt in range(1, MAX_RETRY + 1):
        try:
            return fn()
        except Exception as exc:                      # noqa: BLE001
            if attempt == MAX_RETRY:
                raise
            wait = 5 * attempt
            print(f"    [!] {label} attempt {attempt} failed ({exc}); "
                  f"retrying in {wait}s")
            time.sleep(wait)


def village_exposure(vil_feats: list, stack: ee.Image, dem: ee.Image) -> list:
    """Flooded share of land within BUF_NEAR_M and BUF_WIDE_M of each village."""
    n = len(vil_feats)
    print(f"\n> Sampling flood exposure for {n} villages "
          f"({BUF_NEAR_M} m @ {SCALE_NEAR} m, {BUF_WIDE_M} m @ {SCALE_WIDE} m) ...")

    near_img = ee.Image.cat([stack, dem.rename("elev").toFloat()])
    results: dict[int, dict] = {}

    for start in range(0, n, CHUNK):
        block = vil_feats[start:start + CHUNK]
        pts = [
            ee.Feature(ee.Geometry.Point(f["geometry"]["coordinates"]),
                       {"idx": start + i})
            for i, f in enumerate(block)
        ]
        fc = ee.FeatureCollection(pts)

        near = fc.map(lambda f: f.buffer(BUF_NEAR_M))
        wide = fc.map(lambda f: f.buffer(BUF_WIDE_M))

        r_near = _retry(
            lambda: near_img.reduceRegions(
                collection=near, reducer=ee.Reducer.mean(), scale=SCALE_NEAR,
            ).getInfo(),
            f"near chunk {start}",
        )
        r_wide = _retry(
            lambda: stack.reduceRegions(
                collection=wide, reducer=ee.Reducer.mean(), scale=SCALE_WIDE,
            ).getInfo(),
            f"wide chunk {start}",
        )

        for feat in r_near["features"]:
            p = feat["properties"]
            results.setdefault(p["idx"], {}).update({
                "flood_near": p.get("flood"),
                "valid_near": p.get("valid"),
                "elev":       p.get("elev"),
            })
        for feat in r_wide["features"]:
            p = feat["properties"]
            results.setdefault(p["idx"], {}).update({
                "flood_wide": p.get("flood"),
                "valid_wide": p.get("valid"),
            })

        done = min(start + CHUNK, n)
        print(f"    {done}/{n} villages")

    # ── Assemble records ──────────────────────────────────────────────────────
    out = []
    for i, f in enumerate(vil_feats):
        p = f["properties"]
        r = results.get(i, {})

        def share(flood, valid):
            """Flooded % of the *assessed* land in the disc.

            Dividing by the valid fraction rather than by the whole disc stops a
            village on the coast or under a data gap from being scored as dry
            simply because part of its disc could not be measured.  Discs that
            are almost entirely unassessed are reported as no-data instead.
            """
            if flood is None or valid is None or valid < 0.30:
                return None
            return round(100.0 * flood / valid, 2)

        pct_near = share(r.get("flood_near"), r.get("valid_near"))
        pct_wide = share(r.get("flood_wide"), r.get("valid_wide"))

        lon, lat = f["geometry"]["coordinates"]
        out.append({
            "id":       i,
            "name":     p.get("VILLAGE") or "(unnamed)",
            "name_mmr": p.get("VLG_MMR") or "",
            "alt":      p.get("ALTVLG_ENG") or "",
            "vt":       p.get("VT") or "",
            "vt_pcode": p.get("VT_PCODE") or "",
            "ts":       p.get("TS") or "",
            "ts_pcode": p.get("TS_PCODE") or "",
            "dt":       p.get("DT") or "",
            "pcode":    p.get("VLG_PCODE"),
            "lon":      round(lon, 6),
            "lat":      round(lat, 6),
            "pct_near": pct_near,
            "pct_wide": pct_wide,
            "elev":     (round(r["elev"], 1) if r.get("elev") is not None else None),
            "valid":    (round(r["valid_near"], 3)
                         if r.get("valid_near") is not None else None),
            "sev":      classify(pct_near),
        })
    return out


# ──────────────────────────────────────────────────────────────────────────────
# 4. ZONAL STATISTICS
# ──────────────────────────────────────────────────────────────────────────────

def zonal_stats(aoi_fc: dict, stack: ee.Image) -> dict:
    """Flooded / assessed / total area per township, in km²."""
    print("\n> Township zonal statistics ...")

    feats = [
        ee.Feature(ee.Geometry(f["geometry"]),
                   {"TS": f["properties"]["TS"],
                    "TS_PCODE": f["properties"]["TS_PCODE"],
                    "TS_MMR": f["properties"].get("TS_MMR", "")})
        for f in aoi_fc["features"]
    ]
    fc = ee.FeatureCollection(feats)

    # Pixel area in km² weighted by the flood / valid bands: summing an area
    # image is exact, whereas mean × polygon area double-counts the reprojection.
    area = ee.Image.pixelArea().divide(1e6)
    img = ee.Image.cat([
        area.multiply(stack.select("flood")).rename("flood_km2"),
        area.multiply(stack.select("valid")).rename("valid_km2"),
        area.rename("total_km2"),
    ])

    res = _retry(
        lambda: img.reduceRegions(
            collection=fc, reducer=ee.Reducer.sum(), scale=SCALE_ZONAL,
        ).getInfo(),
        "township zonal",
    )

    out = {}
    for feat in res["features"]:
        p = feat["properties"]
        total = p.get("total_km2") or 0.0
        flood = p.get("flood_km2") or 0.0
        valid = p.get("valid_km2") or 0.0
        out[p["TS"]] = {
            "ts_pcode":  p["TS_PCODE"],
            "ts_mmr":    p.get("TS_MMR", ""),
            "total_km2": round(total, 1),
            "flood_km2": round(flood, 1),
            "valid_km2": round(valid, 1),
            "flood_pct": round(100.0 * flood / valid, 2) if valid else 0.0,
            "assessed_pct": round(100.0 * valid / total, 1) if total else 0.0,
        }
        print(f"    {p['TS']:12s} {flood:7.1f} km² flooded  "
              f"({out[p['TS']]['flood_pct']:5.2f}% of assessed land)")
    return out


# ──────────────────────────────────────────────────────────────────────────────
# 5. DISPLAY RASTERS
# ──────────────────────────────────────────────────────────────────────────────

def display_overlays(flood_mask: ee.Image, perm_water: ee.Image,
                     aoi_geom: ee.Geometry, bbox: dict) -> dict:
    """Web-map rasters, at native resolution and cut into embeddable chunks.

    A 10 m binary mask compresses to about 1 MB, so native resolution costs the
    dashboard almost nothing -- it is the speckly SAR backdrops, which this page
    does not carry, that are expensive.  Chunking keeps any single <img> well
    under the size where mobile browsers refuse to decode it.
    """
    print(f"\n> Display rasters at {DISPLAY_SCALE} m ...")
    flood_path = fm.download_as_geotiff(flood_mask.toByte(), "impact_flood.tif",
                                        aoi_geom, DISPLAY_SCALE, bbox)
    water_path = fm.download_as_geotiff(perm_water.toByte(), "impact_water.tif",
                                        aoi_geom, DISPLAY_SCALE, bbox)

    flood = fm.data_uri_chunks(flood_path, fm._palette_flood())
    water = fm.data_uri_chunks(water_path, fm._palette_water())
    print(f"    flood {len(flood)} chunk(s), water {len(water)} chunk(s)")
    return {"flood": {"chunks": flood}, "water": {"chunks": water}}


# ──────────────────────────────────────────────────────────────────────────────
# 6. AGGREGATION
# ──────────────────────────────────────────────────────────────────────────────

def aggregate(villages: list) -> dict:
    """Village counts by severity, per township and per village tract."""
    def blank():
        return {s: 0 for s in SEVERITY_ORDER} | {"No data": 0, "total": 0}

    by_ts: dict[str, dict] = {}
    by_vt: dict[str, dict] = {}

    for v in villages:
        for key, store, extra in (
            (v["ts"], by_ts, {}),
            (v["vt_pcode"], by_vt, {"vt": v["vt"], "ts": v["ts"]}),
        ):
            if not key:
                continue
            rec = store.setdefault(key, blank() | extra)
            rec[v["sev"]] += 1
            rec["total"] += 1

    # Mean exposure per tract -- ranks tracts for response prioritisation.
    for pcode, rec in by_vt.items():
        vals = [v["pct_near"] for v in villages
                if v["vt_pcode"] == pcode and v["pct_near"] is not None]
        rec["mean_pct"] = round(float(np.mean(vals)), 2) if vals else 0.0
        rec["affected"] = rec["Severe"] + rec["High"] + rec["Moderate"]

    return {"by_township": by_ts, "by_tract": by_vt}


# ──────────────────────────────────────────────────────────────────────────────
# MAIN
# ──────────────────────────────────────────────────────────────────────────────

def main() -> None:
    print("=" * 70)
    print(" FLOOD IMPACT ANALYSIS -- 4 townships, Ayeyarwady Region")
    print("=" * 70)

    aoi_fc, vil_feats, bbox, aoi_gj = build_aoi()

    fm.init_gee()
    # Take the analysis geometry from flood_mapping's own loader rather than
    # unioning the clipped townships: that is the exact geometry the inundation
    # map was clipped to, so the two products cannot disagree about where the
    # AOI ends. Township slivers along the border would also survive a union.
    aoi_geom = fm.load_aoi(AOI_GEOJSON)["ee_geom"]

    flood_mask, perm_water, stack, cid = build_flood_layers(aoi_geom)
    dem = ee.Image("WWF/HydroSHEDS/03VFDEM").clip(aoi_geom)

    villages  = village_exposure(vil_feats, stack, dem)
    townships = zonal_stats(aoi_fc, stack)
    agg       = aggregate(villages)
    overlays  = display_overlays(flood_mask, perm_water, aoi_geom, bbox)

    aoi_total = sum(t["total_km2"] for t in townships.values())
    aoi_flood = sum(t["flood_km2"] for t in townships.values())
    aoi_valid = sum(t["valid_km2"] for t in townships.values())

    sev_counts = {s: sum(1 for v in villages if v["sev"] == s)
                  for s in SEVERITY_ORDER + ["No data"]}

    data = {
        "meta": {
            "generated":   time.strftime("%Y-%m-%d %H:%M"),
            "pre_date":    fm.PRE_FLOOD_DATE,
            "post_date":   fm.POST_FLOOD_DATE,
            "orbit":       f"{fm.ORBIT_PASS} track {fm.REL_ORBIT}",
            "collection":  cid.split("/")[-1],
            "scale_m":     SCALE_NEAR,
            "threshold_db": fm.FLOOD_DB_THRESH,
            "buf_near_m":  BUF_NEAR_M,
            "buf_wide_m":  BUF_WIDE_M,
            "townships":   sorted(f["properties"]["TS"] for f in aoi_fc["features"]),
            "aoi_note":    ("AOI is a supplied polygon; townships are clipped "
                            "to it and villages are those inside it"),
            "aoi":         aoi_gj,
            "bbox":        bbox,
            "severity_order": SEVERITY_ORDER,
            "severity_bins":  {n: lo for n, lo in SEVERITY_BINS},
        },
        "totals": {
            "aoi_km2":      round(aoi_total, 1),
            "flood_km2":    round(aoi_flood, 1),
            "valid_km2":    round(aoi_valid, 1),
            "flood_pct":    round(100.0 * aoi_flood / aoi_valid, 2) if aoi_valid else 0,
            "assessed_pct": round(100.0 * aoi_valid / aoi_total, 1) if aoi_total else 0,
            "villages":     len(villages),
            "by_severity":  sev_counts,
            "affected":     sev_counts["Severe"] + sev_counts["High"]
                            + sev_counts["Moderate"],
        },
        "townships": townships,
        "villages":  villages,
        "by_tract":  agg["by_tract"],
        "by_township_sev": agg["by_township"],
        "boundaries": aoi_fc,
        "overlays":  overlays,
    }

    with open(OUT_DATA, "w", encoding="utf-8") as fh:
        json.dump(data, fh, ensure_ascii=False)

    mb = os.path.getsize(OUT_DATA) / 1e6
    print("\n" + "-" * 70)
    print(f"  AOI            {aoi_total:8.1f} km²  ({data['totals']['assessed_pct']}% assessed)")
    print(f"  Newly flooded  {aoi_flood:8.1f} km²  ({data['totals']['flood_pct']}% of assessed)")
    print(f"  Villages       {len(villages):8d}")
    for s in SEVERITY_ORDER + ["No data"]:
        print(f"      {s:9s} {sev_counts[s]:5d}")
    print(f"\n  Wrote {OUT_DATA} ({mb:.1f} MB)")
    print("-" * 70)


if __name__ == "__main__":
    main()
