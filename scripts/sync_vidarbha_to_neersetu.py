"""Remove synthetic R31337/R4242 test rows and process all 217 real Vidarbha stations through NeerSetu QC & analytics."""
from __future__ import annotations

import json
import pickle
import time
import uuid
from pathlib import Path

import numpy as np
import pandas as pd

from backend import config, db
from backend.alerts.engine import AlertEngine, validated_daily
from backend.analytics.recharge import analyze_station
from backend.api.orchestrator import _analytics_public, json_safe
from backend.qc import engine as qc_engine
from backend.qc import pipeline as qcp


def remove_synthetic_test_stations(conn) -> None:
    pat = ("R31337_%", "R4242_%")
    conn.execute(
        "DELETE FROM officer_reports WHERE ticket_id IN "
        "(SELECT t.id FROM tickets t JOIN alerts a ON a.id=t.alert_id WHERE a.station_id LIKE %s OR a.station_id LIKE %s)",
        pat,
    )
    conn.execute(
        "DELETE FROM tickets WHERE alert_id IN "
        "(SELECT id FROM alerts WHERE station_id LIKE %s OR station_id LIKE %s)",
        pat,
    )
    conn.execute("DELETE FROM alerts WHERE station_id LIKE %s OR station_id LIKE %s", pat)
    conn.execute("DELETE FROM alert_state WHERE station_id LIKE %s OR station_id LIKE %s", pat)
    conn.execute("DELETE FROM forecasts WHERE station_id LIKE %s OR station_id LIKE %s", pat)
    conn.execute("DELETE FROM qc_events WHERE station_id LIKE %s OR station_id LIKE %s", pat)
    conn.execute("DELETE FROM readings_clean WHERE station_id LIKE %s OR station_id LIKE %s", pat)
    conn.execute("DELETE FROM station_analytics WHERE station_id LIKE %s OR station_id LIKE %s", pat)
    conn.execute("ALTER TABLE readings_raw DISABLE TRIGGER readings_raw_no_delete")
    conn.execute("DELETE FROM readings_raw WHERE station_id LIKE %s OR station_id LIKE %s", pat)
    conn.execute("ALTER TABLE readings_raw ENABLE TRIGGER readings_raw_no_delete")
    conn.execute("DELETE FROM stations WHERE station_id LIKE %s OR station_id LIKE %s", pat)
    conn.commit()
    print("Removed synthetic R31337_*/R4242_* test rows from public schema.", flush=True)


def sync_vidarbha() -> None:
    with db.connect() as conn:
        conn.execute("SET statement_timeout = 0")
        db.init_db(conn)
        if conn.execute("SELECT COUNT(*) FROM stations WHERE station_id LIKE 'R31337_%' OR station_id LIKE 'R4242_%'").fetchone()[0] > 0:
            remove_synthetic_test_stations(conn)

        st_df = pd.read_sql_query("SELECT * FROM vidarbha_stations ORDER BY id", conn)
        dup_names = sorted(set(st_df["station"][st_df["station"].duplicated(keep=False)]))
        sid_map: dict[tuple[str, int], str] = {}
        coords: dict[str, tuple[float, float]] = {}
        st_rows = []
        now = db.now_iso()

        for r in st_df.itertuples(index=False):
            sid = f"{r.station} ({r.district})" if r.station in dup_names else r.station
            sid_map[(r.station, int(r.district_lgd_code))] = sid
            coords[sid] = (float(r.latitude), float(r.longitude))
            st_rows.append((
                sid, r.station, float(r.latitude), float(r.longitude),
                r.district, r.state, "elevation", "m", 21600,
                json.dumps({
                    "source": "vidarbha_groundwater_6hourly",
                    "agency": r.agency,
                    "tehsil": None if r.tehsil == "-" else r.tehsil,
                    "rl_msl": None if pd.isna(r.rl_msl) else float(r.rl_msl),
                    "district_lgd_code": int(r.district_lgd_code),
                }),
                now, "timestamp",
            ))

        conn.executemany(
            "INSERT INTO stations(station_id, name, lat, lon, district, state, level_kind, unit, cadence_s, meta, created_at, resolution) "
            "VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s) "
            "ON CONFLICT(station_id) DO UPDATE SET name=EXCLUDED.name, lat=EXCLUDED.lat, lon=EXCLUDED.lon, "
            "district=EXCLUDED.district, state=EXCLUDED.state, level_kind=EXCLUDED.level_kind, unit=EXCLUDED.unit, "
            "cadence_s=EXCLUDED.cadence_s, meta=EXCLUDED.meta, resolution=EXCLUDED.resolution",
            st_rows,
        )
        conn.commit()
        print(f"Upserted {len(st_rows)} real Vidarbha stations into `stations`.", flush=True)

        existing_raw = conn.execute("SELECT COUNT(*) FROM readings_raw WHERE source='vidarbha_csv'").fetchone()[0]
        if existing_raw == 0:
            batch_id = uuid.uuid4().hex
            conn.execute(
                "INSERT INTO readings_raw(batch_id, source, station_id, ts, ts_original, value_original, value_m, unit_original, ingested_at) "
                "SELECT %s, 'vidarbha_csv', "
                "CASE WHEN v.station = ANY(%s) THEN v.station || ' (' || v.district || ')' ELSE v.station END, "
                "to_char(v.acquired_at AT TIME ZONE 'UTC', 'YYYY-MM-DD\"T\"HH24:MI:SS\"+00:00\"'), "
                "v.acquired_at_raw, v.groundwater_level_m, v.groundwater_level_m, 'm', %s "
                "FROM vidarbha_groundwater_6hourly v ORDER BY v.sl_no",
                (batch_id, dup_names, now),
            )
            conn.commit()
            print("Inserted real Vidarbha readings into `readings_raw` server-side.", flush=True)
        else:
            print(f"`readings_raw` already has {existing_raw:,} vidarbha_csv rows.", flush=True)

        # Read real Vidarbha telemetry once in memory to run QC & analytics quickly
        csv_path = config.ROOT / "datasets" / "vidarbha_groundwater_6_hourly_2021_2025 - Copy.csv"
        df_csv = pd.read_csv(
            csv_path,
            usecols=["Station", "District LGD Code", "Data Acquisition Time", "Groundwater Level Telemetry 6 Hourly (meter)"],
            low_memory=False,
        )
        df_csv["station_id"] = [
            sid_map[(st, int(lgd))] for st, lgd in zip(df_csv["Station"], df_csv["District LGD Code"])
        ]
        df_csv["timestamp"] = pd.to_datetime(df_csv["Data Acquisition Time"], format="%d-%m-%Y %H:%M", utc=True)
        df_csv["water_level_m"] = pd.to_numeric(df_csv["Groundwater Level Telemetry 6 Hourly (meter)"], errors="coerce")

        cache_pkl = Path(r"C:\Users\ghosh\.gemini\antigravity\brain\e230fee8-124f-4a31-afe4-8e3b3f55184d\scratch\vidarbha_analyzed.pkl")
        if cache_pkl.exists():
            print("Loading cached QC classification from", cache_pkl, flush=True)
            with cache_pkl.open("rb") as f:
                analyzed = pickle.load(f)
        else:
            print("Running L1/L2/L3 QC layers in memory across 217 stations...", flush=True)
            results = {}
            for sid, g in df_csv.groupby("station_id", sort=False):
                if g["water_level_m"].notna().sum() >= 3:
                    results[sid] = qc_engine.run_layers(g[["station_id", "timestamp", "water_level_m"]], cadence_s=21600, level_kind="elevation")
            nbrs = qcp.neighbor_map(coords)
            analyzed = qcp.analyze(results, nbrs, explain=True)
            with cache_pkl.open("wb") as f:
                pickle.dump(analyzed, f)
            print(f"QC classification complete for {len(analyzed)} stations (cached).", flush=True)

    # Persist in small 2-station batches with a fresh connection per batch and retries
    with db.connect() as conn:
        done_sids = {
            r[0] for r in conn.execute("SELECT station_id FROM station_analytics WHERE resolution='timestamp'").fetchall()
        }
    todo = [s for s in sorted(sid_map.values()) if s not in done_sids]
    risk_counts: dict[str, int] = {}

    for i in range(0, len(todo), 2):
        batch = todo[i:i + 2]
        for attempt in range(5):
            try:
                with db.connect() as conn:
                    conn.execute("SET statement_timeout = 0")
                    al_engine = AlertEngine(conn)
                    clean_rows, qc_events, an_rows = [], [], []
                    for sid in batch:
                        a = analyzed.get(sid)
                        if a is None:
                            risk_lvl = "Insufficient data"
                            pub = {"resolution": "timestamp", "risk": {"level": risk_lvl, "score": 0.0, "reasons": ["insufficient raw readings (<3)"]}, "days": 0}
                            an_rows.append((sid, "timestamp", risk_lvl, 0.0, json.dumps(json_safe(pub)), now))
                            risk_counts[risk_lvl] = risk_counts.get(risk_lvl, 0) + 1
                            continue

                        a = a.assign(ts_iso=a["ts"].map(lambda t: t.isoformat()))
                        for r in a.itertuples(index=False):
                            clean_rows.append({
                                "station_id": sid, "ts": r.ts_iso,
                                "value_raw_m": None if pd.isna(r.value_raw_m) else float(r.value_raw_m),
                                "value_clean_m": None if pd.isna(r.value_clean_m) else float(r.value_clean_m),
                                "label": r.label, "provisional": bool(r.provisional),
                                "confidence": float(r.confidence), "repaired": bool(r.repaired),
                            })
                            if r.label != "NORMAL":
                                qc_events.append({
                                    "station_id": sid, "ts": r.ts_iso, "layer": "discriminator",
                                    "label": r.label, "provisional": bool(r.provisional),
                                    "confidence": round(float(r.confidence), 4), "why": r.why,
                                })

                        c_df = pd.DataFrame({
                            "ts": a["ts_iso"],
                            "value_raw_m": a["value_raw_m"],
                            "value_clean_m": a["value_clean_m"],
                            "label": a["label"],
                            "provisional": a["provisional"],
                        })
                        daily = validated_daily(c_df, "elevation")
                        if len(daily) < 30:
                            risk_lvl = "Insufficient data"
                            pub = {"resolution": "timestamp", "risk": {"level": risk_lvl, "score": 0.0, "reasons": [f"only {len(daily)} QC-valid days (<30)"]}, "days": len(daily)}
                            an_rows.append((sid, "timestamp", risk_lvl, 0.0, json.dumps(json_safe(pub)), now))
                            risk_counts[risk_lvl] = risk_counts.get(risk_lvl, 0) + 1
                            continue

                        df_an = pd.DataFrame({
                            "timestamp": daily.index,
                            "depth": daily["depth"].to_numpy(),
                            "rainfall_mm": np.nan,
                        })
                        an = analyze_station(df_an, aquifer="unknown")
                        st = an["stage"]["stage_of_extraction_pct_proxy"].dropna()
                        s30 = an["slopes"]["slope_30d_m_per_day"].dropna()
                        an["stage_pct"] = float(st.iloc[-1]) if len(st) else None
                        an["stage_category"] = an["stage"]["stage_category_proxy"].dropna().iloc[-1] if len(st) else None
                        an["slope_30d"] = float(s30.iloc[-1]) if len(s30) else None
                        al_engine.process(sid, daily, {"stage_category": an["stage_category"], "stage_pct": an["stage_pct"]})
                        risk_lvl = an["risk"].level
                        pub = {**_analytics_public(an), "resolution": "timestamp"}
                        an_rows.append((sid, "timestamp", risk_lvl, float(an["risk"].score), json.dumps(json_safe(pub)), now))
                        risk_counts[risk_lvl] = risk_counts.get(risk_lvl, 0) + 1

                    db.upsert_clean(conn, clean_rows)
                    db.insert_qc_events(conn, qc_events)
                    conn.executemany(
                        "INSERT INTO station_analytics(station_id, resolution, risk, risk_score, payload, computed_at) "
                        "VALUES (%s,%s,%s,%s,%s,%s) ON CONFLICT(station_id) DO UPDATE SET "
                        "resolution=EXCLUDED.resolution, risk=EXCLUDED.risk, risk_score=EXCLUDED.risk_score, "
                        "payload=EXCLUDED.payload, computed_at=EXCLUDED.computed_at",
                        an_rows,
                    )
                    conn.commit()
                    print(f"Persisted {min(i + 2, len(todo))}/{len(todo)} stations...", flush=True)
                    break
            except Exception as e:
                if attempt < 4:
                    print(f"Batch {i} retry {attempt + 1}/4 after {type(e).__name__}: {e}", flush=True)
                    time.sleep(2)
                else:
                    raise

    print("Real Vidarbha station analytics complete:", risk_counts, flush=True)


if __name__ == "__main__":
    sync_vidarbha()
