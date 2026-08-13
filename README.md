# Flood Impact — Phyu · Kyauktaga · Kyaukkyi · Shwegyin, 31 Jul → 12 Aug 2026

Sentinel-1 SAR flood inundation mapping and **settlement impact analysis** over a
1,485 km² AOI in the Sittaung corridor, **Bago (East) Region, Myanmar**.

**Live dashboard:** https://geonet-myanmar.github.io/phyu-flood-20260813/

| Output | Built by | What it answers |
|---|---|---|
| **[Impact dashboard](https://geonet-myanmar.github.io/phyu-flood-20260813/)** (`index.html`) | `flood_impact_analysis.py` → `build_dashboard.py` | *Who is in it?* — exposure of 316 villages, filters, charts, register |
| **[Inundation map](https://geonet-myanmar.github.io/phyu-flood-20260813/inundation-map.html)** (`inundation-map.html`) | `flood_mapping.py` | *Where is the water?* — flood extent with SAR backdrops, at 10 m |

## Result

| | |
|---|---|
| Pre-flood image | 2026-07-31 |
| Post-flood image | 2026-08-12 |
| Orbit | Sentinel-1 **descending, relative orbit (track) 33** |
| Scene coverage | 100 % of AOI on both dates |
| Source collection | `COPERNICUS/S1_GRD` |
| AOI area | 1,485 km² |
| **Newly inundated** | **76.8 km² (5.2 % of assessed land)** |
| Area assessed | 100.0 % |
| Resolution | 10 m native — every layer |

### Settlement exposure

| Class | Flooded land within 500 m | Villages |
|---|---|---|
| Severe | ≥ 50 % | **0** |
| High | 25–50 % | 5 |
| Moderate | 10–25 % | 38 |
| Low | 2–10 % | 143 |
| Minimal | < 2 % | 130 |

**43 of 316 villages (14 %) at moderate exposure or worse.** No village reaches
Severe — the highest single value is 35.5 % (Thin Gan Pin, Phyu). The dashboard
does not offer an empty class as a filter, and the legend shows only classes
something is actually in.

### Flooding is concentrated in Phyu

| Township | Flooded | Share of its AOI land | Villages |
|---|---|---|---|
| Phyu | 48.7 km² | **12.1 %** | 109 |
| Kyauktaga | 15.8 km² | 4.8 % | 86 |
| Kyaukkyi | 11.1 km² | 1.6 % | 114 |
| Shwegyin | 1.2 km² | 2.6 % | 7 |

Phyu holds under a third of the AOI's land but nearly two thirds of the flooding,
and all five High-exposure villages sit in Phyu or Kyauktaga. Kyaukkyi has the
most villages and the least flooding.

## The AOI is a polygon, not an administrative boundary

This changes two things in the analysis, and both matter:

- **Townships are clipped to the AOI.** The flood mask is clipped to the AOI, so
  reducing it over a whole township would divide flooded area inside the AOI by a
  total area mostly outside it. Every percentage would be wrong, and wrong in a
  direction that looks reassuring.
- **Villages are those whose point falls inside the AOI** — 316 of the 5,832 in
  `bago_region_villages.geojson`. Filtering by township P-code instead would drag
  in the rest of each township, most of which this run cannot assess.

## Orbit and track

Four tracks image this AOI on a 12-day repeat. 2026-07-31 and 2026-08-12 are
consecutive passes of **descending track 33** — identical viewing geometry,
exactly 12 days apart, 100 % coverage on both dates. Mixing ascending and
descending geometry introduces a backscatter bias that destroys the flood signal,
so a pair is never split across tracks.

Worth recording: the same date pair does **not** exist over an AOI ~100 km south
in Mon/Kayin — Sentinel-1 did not image that footprint on 08-12. Acquisition is
frame-specific along a track, so availability must be re-checked whenever the
AOI moves, not just when the dates change. `preflight()` does this and refuses to
run otherwise.

## The dashboard UI

Two-column application layout: a left rail carrying the headline figure, KPIs,
filters and the exposure distribution, beside a tall map. Township comparison and
the village register run full width beneath.

Colour is assigned by the job each encoding does, not by taste:

- **Water is one hue in two shades** — flood takes the vivid blue step,
  pre-existing water the deep step. Both are water; one hue says so.
- **Exposure is an ordinal ramp in a different hue** (orange), so a settlement
  mark can never be mistaken for a water pixel. Its five steps were run through a
  palette validator in both light and dark modes — one hue, monotone lightness,
  ≥0.06 lightness gaps, light end clear of the surface — rather than eyeballed.
  The light-mode candidate failed the surface-contrast floor on the first pass at
  1.51:1 and was re-stepped to 2.08:1.
- **Severity also drives marker size**, so the ordering survives colour-vision
  deficiency and greyscale printing.
- **Township area and township share are two charts, never one plot** — two
  measures on different scales never share an axis.

Both themes are selected, not flipped: the dark ramp is its own set of steps
validated against the dark surface, and on dark the most severe class is the
*brightest* step so it stays the most prominent mark. The pre-existing-water
raster ships a second colour variant and swaps chunk-for-chunk on theme change,
because a deep navy that reads well on the light basemap disappears on the dark
one.

Every figure, chart, marker and table row responds to the filter row. The
register doubles as the table view required for accessibility, and exports CSV.

## Reproducing

```bash
pip install earthengine-api geemap folium rasterio numpy Pillow shapely
earthengine authenticate            # first time only

python flood_mapping.py             # -> inundation-map.html + assets/
python flood_impact_analysis.py     # -> flood_impact_data.json
python build_dashboard.py           # -> index.html
```

Set `GEE_PROJECT` in `flood_mapping.py` to your own Earth Engine Cloud project.
Dates, orbit and thresholds live in that file's config block and
`flood_impact_analysis.py` imports them, so the two pages cannot drift apart.

`flood_mapping.py` deletes `_gee_tmp/` when it finishes, and that is where
`flood_impact_analysis.py` leaves the rasters `build_dashboard.py` re-colours —
so run them in the order above.

## Caveats

- **Blank ≠ flood-free.** 100 % of this AOI was assessed, but exposure is scored
  only where the mask is valid.
- Exposure ranks villages for triage. A high score means *the land around this
  settlement is under water*, not that the settlement itself was inundated.
- A village point is a centroid, not a footprint; the 500 m disc is a proxy.
- SAR change detection cannot reliably separate open floodwater from flooded
  paddy or wet soil — check the flood layer against the pre/post VV backdrops on
  the inundation map before treating figures as definitive.
- The −3.0 dB threshold is a widely used default, not locally calibrated.
- The post-flood image is a 12-day-cycle snapshot, not necessarily the peak.
- The register carries **no population data** — this analysis counts villages and
  km², never people.

## Files

| Path | Purpose |
|---|---|
| `index.html` | Impact dashboard (generated — do not edit) |
| `inundation-map.html` | Flood extent map (generated — do not edit) |
| `assets/*.png` | Native-resolution SAR backdrops (generated) |
| `flood_impact_data.json` | Analysis output consumed by the dashboard |
| `flood_mapping.py` | GEE → GeoTIFF → palette PNG → folium map |
| `flood_impact_analysis.py` | Village exposure + zonal stats |
| `build_dashboard.py` | Analysis data + template → dashboard |
| `dashboard_template.html` | Dashboard markup, CSS and JS |
| `AOI.geojson` | The AOI polygon (input) |
| `bago_region_villages.geojson` | MIMU settlement points, Bago (East) (input) |
| `MyanmarTownshipBoundaries.geojson` | MIMU township boundaries (input) |
| `aoi_townships.geojson` | Townships clipped to the AOI (generated) |

## Licence / attribution

Contains modified Copernicus Sentinel data (2026), processed via Google Earth
Engine. JRC Global Surface Water and WWF HydroSHEDS used under their respective
terms. Settlement and boundary data from the Myanmar Information Management Unit
(MIMU).
