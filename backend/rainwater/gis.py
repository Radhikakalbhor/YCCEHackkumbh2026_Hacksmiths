"""GIS GeoJSON layers and spatial proximity helpers for Rainwater Harvesting.

Strictly uses verified coordinates from the database:
- Stations, assessments, or interventions without coordinates are never plotted.
- When rainfall distribution or soil data is absent, returns ``available: False``
  with an explicit reason instead of fabricating grid points.
- Screening-level candidate & structure markers always state
  ``"Screening-level suitability, not field-validated"`` unless linked to a
  field-verified observation or geo-tagged officer completion report.
"""
from __future__ import annotations

import json
from typing import Any

from backend.rainwater import store as S

SUITABILITY_COLORS = {
    "High": "#15803d",
    "Medium": "#0369a1",
    "Low": "#b45309",
    "Not recommended": "#b91c1c",
}
SUITABILITY_ORDER = ("High", "Medium", "Low", "Not recommended")
SCREENING_MARKER_NOTE = "Screening-level suitability, not field-validated"


def _feature_collection(
    features: list[dict[str, Any]],
    *,
    source: str,
    provenance: str,
    unavailable_reason: str | None = None,
    legend: dict[str, Any] | None = None,
) -> dict[str, Any]:
    available = len(features) > 0
    return {
        "type": "FeatureCollection",
        "available": available,
        "status": "available" if available else "unavailable",
        "reason": None if available else (unavailable_reason or "No features with valid coordinates available."),
        "source": source,
        "provenance": provenance if available else "unavailable",
        "count": len(features),
        "legend": legend or {},
        "features": features,
    }


def _validated_assessment_ids(conn) -> set[int]:
    """Fetch all assessment IDs that have linked field observations or GPS progress in one query."""
    rows = S._fetch_rows(
        conn,
        "SELECT DISTINCT i.assessment_id FROM rainwater_interventions i "
        "WHERE i.assessment_id IS NOT NULL AND ("
        "EXISTS (SELECT 1 FROM rainwater_intervention_observations o WHERE o.intervention_id=i.id) "
        "OR EXISTS (SELECT 1 FROM rainwater_intervention_progress p WHERE p.intervention_id=i.id AND p.lat IS NOT NULL AND p.lon IS NOT NULL)"
        ")",
    )
    return {int(r["assessment_id"]) for r in rows}


def build_layers_payload(
    conn,
    *,
    lat: float | None = None,
    lon: float | None = None,
    radius_km: float = 25.0,
) -> dict[str, Any]:
    """Build all toggleable GIS layers + legends + nearby stations from real DB rows."""
    # 1. Existing DWLR stations (real coordinates only)
    st_rows = S._fetch_rows(
        conn,
        "SELECT s.station_id, s.name, s.lat, s.lon, s.district, s.state, s.resolution, a.risk "
        "FROM stations s LEFT JOIN station_analytics a ON a.station_id=s.station_id "
        "WHERE s.lat IS NOT NULL AND s.lon IS NOT NULL",
    )
    dwlr_features = [
        {
            "type": "Feature",
            "geometry": {"type": "Point", "coordinates": [float(r["lon"]), float(r["lat"])]},
            "properties": {
                **r,
                "risk": r.get("risk") or "Insufficient data",
                "provenance": "measured",
                "validation_note": "Observed monitoring station",
            },
        }
        for r in st_rows
    ]
    dwlr_layer = _feature_collection(
        dwlr_features,
        source="NeerSetu stations & station_analytics (QC-validated)",
        provenance="measured",
        unavailable_reason="No monitoring stations with valid coordinates loaded.",
        legend={"label": "DWLR / Monitoring Stations", "provenance": "measured"},
    )

    # 2. Rainfall distribution layer (station gauges and/or cached climatology_normals; never fabricated)
    has_gauge_rain = conn.execute(
        "SELECT 1 FROM readings_raw WHERE rainfall_mm IS NOT NULL LIMIT 1"
    ).fetchone() is not None
    rain_rows = (
        S._fetch_rows(
            conn,
            "SELECT s.station_id, s.name, s.lat, s.lon, s.district, "
            "SUM(r.rainfall_mm) AS total_rainfall_mm, COUNT(r.rainfall_mm) AS obs_count, MAX(r.ts) AS latest_ts "
            "FROM stations s JOIN readings_raw r ON r.station_id=s.station_id "
            "WHERE s.lat IS NOT NULL AND s.lon IS NOT NULL AND r.rainfall_mm IS NOT NULL "
            "GROUP BY s.station_id, s.name, s.lat, s.lon, s.district",
        )
        if has_gauge_rain
        else []
    )
    rain_features = [
        {
            "type": "Feature",
            "geometry": {"type": "Point", "coordinates": [float(r["lon"]), float(r["lat"])]},
            "properties": {
                "station_id": r["station_id"],
                "name": r["name"],
                "district": r["district"],
                "total_rainfall_mm": round(float(r["total_rainfall_mm"]), 2),
                "obs_count": int(r["obs_count"]),
                "latest_ts": r["latest_ts"],
                "provenance": "measured",
                "source": "readings_raw.rainfall_mm",
            },
        }
        for r in rain_rows
    ]
    # Also include gridded weather_station_cell + climatology_normals rainfall if gauge rows are empty
    rain_source = "readings_raw.rainfall_mm (station rain gauge series)"
    rain_prov = "measured"
    if not rain_features:
        w_rows = S._fetch_rows(
            conn,
            "SELECT w.station_id, s.name, s.lat, s.lon, s.district, SUM(n.value) AS normal_rain_mm "
            "FROM weather_station_cell w "
            "JOIN stations s ON s.station_id=w.station_id "
            "JOIN climatology_normals n ON n.cell_id=w.cell_id AND n.variable='rain_mm' AND n.stat='interval_sum' "
            "WHERE s.lat IS NOT NULL AND s.lon IS NOT NULL "
            "GROUP BY w.station_id, s.name, s.lat, s.lon, s.district",
        )
        if w_rows:
            rain_source = "IMD / Open-Meteo gridded 1991-2020 climatology normals (weather_station_cell)"
            rain_prov = "reference"
            rain_features = [
                {
                    "type": "Feature",
                    "geometry": {"type": "Point", "coordinates": [float(r["lon"]), float(r["lat"])]},
                    "properties": {
                        "station_id": r["station_id"],
                        "name": r["name"],
                        "district": r["district"],
                        "total_rainfall_mm": round(float(r["normal_rain_mm"]), 1),
                        "provenance": "reference",
                        "source": rain_source,
                    },
                }
                for r in w_rows
            ]

    rainfall_layer = _feature_collection(
        rain_features,
        source=rain_source,
        provenance=rain_prov,
        unavailable_reason="Data unavailable: no measured gauge rainfall or cached IMD/weather-cell normals loaded.",
        legend={"label": "Rainfall Distribution (mm)", "provenance": rain_prov if rain_features else "unavailable"},
    )

    # 3. Candidate harvesting locations + 4. Recommended structures + 5. Suitability levels
    assess_rows = S._fetch_rows(
        conn,
        "SELECT id, state, district, location_name, lat, lon, roof_area_m2, roof_type, annual_rainfall_mm, calculation_json "
        "FROM rainwater_assessments WHERE lat IS NOT NULL AND lon IS NOT NULL ORDER BY id DESC",
    )
    validated_ids = _validated_assessment_ids(conn)
    recs_by_assess: dict[int, list[dict[str, Any]]] = {}
    if assess_rows:
        all_recs = S._fetch_rows(
            conn,
            "SELECT id, assessment_id, structure, label, suitability, confidence, disclaimer, provenance "
            "FROM rainwater_recommendations ORDER BY assessment_id, id",
        )
        for r in all_recs:
            recs_by_assess.setdefault(int(r["assessment_id"]), []).append(r)

    candidate_features: list[dict[str, Any]] = []
    structure_features: list[dict[str, Any]] = []
    suitability_features: list[dict[str, Any]] = []

    for a in assess_rows:
        aid = int(a["id"])
        validated = aid in validated_ids
        note = "Field observation/completion report linked" if validated else SCREENING_MARKER_NOTE
        calc = json.loads(a["calculation_json"]) if a.get("calculation_json") else {}
        gross_m3 = (calc.get("annual_harvestable") or {}).get("volume_m3")
        recs = recs_by_assess.get(aid, [])
        top_rec = recs[0] if recs else None

        candidate_features.append({
            "type": "Feature",
            "geometry": {"type": "Point", "coordinates": [float(a["lon"]), float(a["lat"])]},
            "properties": {
                "assessment_id": aid,
                "state": a["state"],
                "district": a["district"],
                "location_name": a["location_name"] or f"Assessment #{aid}",
                "roof_area_m2": a["roof_area_m2"],
                "annual_rainfall_mm": a["annual_rainfall_mm"],
                "gross_harvestable_m3": gross_m3,
                "top_structure": top_rec["structure"] if top_rec else None,
                "top_suitability": top_rec["suitability"] if top_rec else None,
                "field_validated": validated,
                "validation_note": note,
                "provenance": "estimated",
            },
        })

        for r in recs:
            if r["suitability"] == "Not recommended":
                continue
            structure_features.append({
                "type": "Feature",
                "geometry": {"type": "Point", "coordinates": [float(a["lon"]), float(a["lat"])]},
                "properties": {
                    "assessment_id": aid,
                    "recommendation_id": r["id"],
                    "location_name": a["location_name"] or f"Assessment #{aid}",
                    "structure": r["structure"],
                    "label": r["label"],
                    "suitability": r["suitability"],
                    "confidence": r["confidence"],
                    "field_validated": validated,
                    "validation_note": note,
                    "provenance": r["provenance"],
                },
            })

        if top_rec:
            suit = top_rec["suitability"]
            suitability_features.append({
                "type": "Feature",
                "geometry": {"type": "Point", "coordinates": [float(a["lon"]), float(a["lat"])]},
                "properties": {
                    "assessment_id": aid,
                    "location_name": a["location_name"] or f"Assessment #{aid}",
                    "top_structure": top_rec["structure"],
                    "suitability": suit,
                    "color": SUITABILITY_COLORS.get(suit, "#64748b"),
                    "confidence": top_rec["confidence"],
                    "field_validated": validated,
                    "validation_note": note,
                    "provenance": "estimated",
                },
            })

    candidate_layer = _feature_collection(
        candidate_features,
        source="Saved rainwater_assessments (user GPS coordinates)",
        provenance="estimated",
        unavailable_reason="No saved rainwater assessments with GPS coordinates yet.",
        legend={"label": "Candidate Harvesting Locations", "provenance": "estimated", "note": SCREENING_MARKER_NOTE},
    )
    structures_layer = _feature_collection(
        structure_features,
        source="Rule-based screening recommendations (CGWB / BIS)",
        provenance="estimated",
        unavailable_reason="No geo-tagged recommended structures available yet.",
        legend={"label": "Recommended Structures", "provenance": "estimated", "note": SCREENING_MARKER_NOTE},
    )
    suitability_layer = _feature_collection(
        suitability_features,
        source="Rule-based suitability classification (top structure per site)",
        provenance="estimated",
        unavailable_reason="No geo-tagged site suitability ratings available yet.",
        legend={
            "label": "Suitability Levels",
            "provenance": "estimated",
            "classes": SUITABILITY_COLORS,
            "note": SCREENING_MARKER_NOTE,
        },
    )

    # 6. Implemented interventions layer
    iv_rows = S._fetch_rows(
        conn,
        "SELECT id, assessment_id, structure_type, title, state, district, lat, lon, status, install_date "
        "FROM rainwater_interventions WHERE lat IS NOT NULL AND lon IS NOT NULL ORDER BY id DESC",
    )
    iv_features = [
        {
            "type": "Feature",
            "geometry": {"type": "Point", "coordinates": [float(r["lon"]), float(r["lat"])]},
            "properties": {**r, "provenance": "measured", "validation_note": "Recorded intervention location"},
        }
        for r in iv_rows
    ]
    interventions_layer = _feature_collection(
        iv_features,
        source="Recorded rainwater_interventions",
        provenance="measured",
        unavailable_reason="No geo-tagged rainwater interventions recorded yet.",
        legend={"label": "Implemented / Planned Interventions", "provenance": "measured"},
    )

    # Soil permeability GIS layer: explicitly unavailable (never invented)
    soil_layer = _feature_collection(
        [],
        source="NBSS & LUP Soil Map",
        provenance="unavailable",
        unavailable_reason="Data unavailable: NBSS soil permeability GIS layer is not loaded in this repository.",
        legend={"label": "Soil Permeability", "provenance": "unavailable"},
    )

    nearby = (
        S.find_nearby_stations(conn, lat, lon, radius_km=radius_km)
        if (lat is not None and lon is not None)
        else []
    )

    return {
        "disclaimer": SCREENING_MARKER_NOTE,
        "search_radius_km": radius_km,
        "query_coords": {"lat": lat, "lon": lon} if (lat is not None and lon is not None) else None,
        "nearby_stations": nearby,
        "layers": {
            "dwlr_stations": dwlr_layer,
            "rainfall_distribution": rainfall_layer,
            "candidate_locations": candidate_layer,
            "recommended_structures": structures_layer,
            "suitability_levels": suitability_layer,
            "interventions": interventions_layer,
            "soil_permeability": soil_layer,
        },
        # Direct backward-compatible aliases expected by M3 callers
        "dwlr_stations": dwlr_layer,
        "candidate_assessments": candidate_layer,
        "interventions": interventions_layer,
    }
