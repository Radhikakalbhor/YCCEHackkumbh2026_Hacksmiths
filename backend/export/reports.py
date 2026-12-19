"""CSV and PDF export (§3.8/§3.9). The PDF brief contains a chart (raw vs clean + forecast band), alert details,
cited recommendations and an explicit 'unverified norms / proxy' notice. Uses ReportLab + Matplotlib when installed;
otherwise falls back to a minimal standards-compliant PDF writer (text only, flagged in the document)."""
from __future__ import annotations

import io
import json
from datetime import datetime, timezone

import pandas as pd

NOTICE = ("Specific-yield and infiltration norms are UNVERIFIED placeholders (GEC-2015 report unavailable); "
          "stage of extraction is a rolling 12-month PROXY, not the official GEC assessment.")


def station_csv(conn, station_id: str) -> bytes:
    seas = pd.read_sql_query("SELECT c.station_id, c.year, c.season, c.period_start AS nominal_period_start, "
                             "c.period_end AS nominal_period_end, c.value_raw_m AS raw_m, c.value_clean_m AS clean_m, "
                             "c.quality_flag, r.status_original, c.label AS qc_label, c.usable, c.reason, c.method "
                             "FROM readings_seasonal_clean c LEFT JOIN readings_seasonal_raw r ON r.id=c.raw_id "
                             "WHERE c.station_id=? ORDER BY c.period_start", conn, params=(station_id,))
    if len(seas):
        return seas.to_csv(index=False).encode()
    raw =pd.read_sql_query("SELECT ts, value_m AS raw_m, rainfall_mm FROM readings_raw WHERE station_id=? ORDER BY ts, id",
                            conn, params=(station_id,)).drop_duplicates("ts")
    clean = pd.read_sql_query("SELECT ts, value_clean_m AS clean_m, label AS qc_label, provisional, confidence, repaired "
                              "FROM readings_clean WHERE station_id=?", conn, params=(station_id,))
    df = raw.merge(clean, on="ts", how="outer").sort_values("ts")
    df.insert(0, "station_id", station_id)
    return df.to_csv(index=False).encode()


def table_csv(conn, sql: str, params=()) -> bytes:
    return pd.read_sql_query(sql, conn, params=params).to_csv(index=False).encode()


def _brief_data(conn, station_id: str) -> dict:
    clean = pd.read_sql_query("SELECT ts, value_raw_m, value_clean_m, label FROM readings_clean WHERE station_id=? "
                              "ORDER BY ts", conn, params=(station_id,))
    if clean.empty:                  # seasonal series: plotted at the NOMINAL period start (not a survey date)
        clean = pd.read_sql_query("SELECT period_start AS ts, value_raw_m, value_clean_m, label FROM "
                                  "readings_seasonal_clean WHERE station_id=? ORDER BY period_start", conn,
                                  params=(station_id,))
    fc = pd.read_sql_query("SELECT horizon, target_ts, yhat, lo, hi, model, issued_at FROM forecasts WHERE station_id=? "
                           "AND issued_at=(SELECT MAX(issued_at) FROM forecasts WHERE station_id=?) ORDER BY id",
                           conn, params=(station_id, station_id))
    alerts = pd.read_sql_query("SELECT id, ts, alert_type, severity, status, message FROM alerts WHERE station_id=? "
                               "ORDER BY id DESC LIMIT 20", conn, params=(station_id,))
    tickets = pd.read_sql_query("SELECT t.id, t.state, t.notes FROM tickets t JOIN alerts a ON a.id=t.alert_id "
                                "WHERE a.station_id=? ORDER BY t.id DESC LIMIT 10", conn, params=(station_id,))
    st_row = conn.execute("SELECT lat, lon FROM stations WHERE station_id=?", (station_id,)).fetchone()
    an_row = conn.execute("SELECT payload FROM station_analytics WHERE station_id=?", (station_id,)).fetchone()
    analytics = json.loads(an_row[0]) if an_row and an_row[0] else {}
    from backend.governance.workflow import resolve_station_location
    loc = resolve_station_location(conn, station_id, st_row[0] if st_row else None, st_row[1] if st_row else None)
    recs = []
    for n in tickets["notes"]:
        d = json.loads(n) if n else {}
        recs += (d.get("decision_support", {}).get("recommendations") or d.get("suggested_recommendations") or [])
        if loc["status"] != "available" and isinstance(d.get("location"), dict) and d["location"].get("status") == "available":
            loc = d["location"]
    seen, uniq = set(), []
    for r in recs:
        if r["text"] not in seen:
            seen.add(r["text"])
            uniq.append(r)
    return {"clean": clean, "forecasts": fc, "alerts": alerts, "tickets": tickets, "recs": uniq[:8],
            "location": loc, "analytics": analytics}


def _chart_png(d: dict, station_id: str) -> bytes | None:
    try:
        import matplotlib
        matplotlib.use("Agg")
        import matplotlib.pyplot as plt
    except ImportError:
        return None
    c = d["clean"].copy()
    if c.empty:
        return None
    c["ts"] = pd.to_datetime(c["ts"], utc=True, format="ISO8601")
    fig, ax = plt.subplots(figsize=(7.5, 3.0), dpi=120)
    ax.plot(c.ts, c.value_raw_m, lw=0.6, color="#9aa0a6", label="raw")
    ax.plot(c.ts, c.value_clean_m, lw=1.0, color="#1a73e8", label="QC-clean")
    flag = c[~c.label.isin(["NORMAL", "TRUE_DEPLETION"])]
    ax.scatter(flag.ts, flag.value_raw_m, s=6, color="#d93025", label="QC flag", zorder=3)
    for f in d["forecasts"].itertuples():
        t = pd.Timestamp(f.target_ts).tz_localize("UTC") if pd.Timestamp(f.target_ts).tzinfo is None else pd.Timestamp(f.target_ts)
        ax.errorbar([t], [f.yhat], yerr=[[f.yhat - f.lo], [f.hi - f.yhat]], fmt="o", color="#e37400", ms=3, capsize=2)
    ax.invert_yaxis()
    ax.set_ylabel("depth to water (m bgl)")
    ax.set_title(f"Station {station_id}")
    ax.legend(fontsize=7, loc="best")
    fig.tight_layout()
    buf = io.BytesIO()
    fig.savefig(buf, format="png")
    plt.close(fig)
    return buf.getvalue()


def station_pdf(conn, station_id: str) -> bytes:
    d = _brief_data(conn, station_id)
    try:
        return _pdf_reportlab(d, station_id)
    except ImportError:
        return _pdf_minimal(d, station_id)


def _loc_text(loc: dict | None) -> str:
    if loc and loc.get("status") == "available":
        return f"{loc['lat']:.5f}, {loc['lon']:.5f}"
    return "location unavailable"


def _stage_lines(d: dict) -> tuple[str, str]:
    an = d.get("analytics") or {}
    pct = an.get("stage_pct_proxy")
    cat = an.get("stage_category_proxy") or "n/a"
    proxy = f"Daily 12-month Stage of Extraction (PROXY): {pct:.0f}% ({cat})" if pct is not None else \
        "Daily 12-month Stage of Extraction (PROXY): n/a"
    cgwb = an.get("cgwb_annual_assessment")
    annual = f"Annual CGWB Block Assessment: {json.dumps(cgwb)}" if cgwb else \
        "Annual CGWB Block Assessment: not loaded (no block assessment file in data/)"
    return proxy, annual


def _lines(d: dict, station_id: str) -> list[str]:
    proxy, annual = _stage_lines(d)
    c = d["clean"]
    qc_counts = c["label"].value_counts().to_dict() if len(c) else {}
    qc_str = ", ".join(f"{k}: {v}" for k, v in qc_counts.items()) or "none"
    out = [f"NeerSetu station brief: {station_id}",
           f"Location: {_loc_text(d.get('location'))}",
           f"Generated {datetime.now(timezone.utc).strftime('%Y-%m-%d %H:%M UTC')}", "", "NOTICE: " + NOTICE,
           proxy, annual, f"QC summary: {qc_str}", "", "Alerts:"]
    for a in d["alerts"].itertuples():
        out.append(f"  #{a.id} {a.ts[:10]} {a.alert_type} {a.severity} [{a.status}]")
    out += ["", "Forecasts (conformal 90% interval):"]
    for f in d["forecasts"].itertuples():
        out.append(f"  {f.horizon}: {f.yhat:.2f} m  [{f.lo:.2f}, {f.hi:.2f}]  ({f.model}) target {f.target_ts}")
    out += ["", "Recommendations (cited):"]
    for r in d["recs"]:
        txt = r["text"]
        if r.get("citations") and "[" not in txt:
            txt += " " + " ".join(f"[{c[0]}, p.{c[1]}]" for c in r["citations"])
        out.append("  - " + txt)
    if not d["recs"]:
        out.append("  (none)")
    return out


def _pdf_reportlab(d: dict, station_id: str) -> bytes:
    from reportlab.lib import colors
    from reportlab.lib.pagesizes import A4
    from reportlab.lib.styles import getSampleStyleSheet
    from reportlab.lib.units import cm
    from reportlab.platypus import Image, Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

    buf = io.BytesIO()
    doc = SimpleDocTemplate(buf, pagesize=A4, title=f"NeerSetu brief {station_id}")
    ss = getSampleStyleSheet()
    proxy, annual = _stage_lines(d)
    c = d["clean"]
    qc_counts = c["label"].value_counts().to_dict() if len(c) else {}
    qc_str = ", ".join(f"{k}: {v}" for k, v in qc_counts.items()) or "none"
    els = [Paragraph(f"NeerSetu station brief: {station_id}", ss["Title"]),
           Paragraph(f"Location: {_loc_text(d.get('location'))} · "
                     + datetime.now(timezone.utc).strftime("Generated %Y-%m-%d %H:%M UTC"), ss["Normal"]),
           Spacer(1, 6), Paragraph(f"<b>Notice:</b> {NOTICE}", ss["Normal"]),
           Paragraph(proxy, ss["Normal"]), Paragraph(annual, ss["Normal"]),
           Paragraph(f"<b>QC summary:</b> {qc_str}", ss["Normal"]), Spacer(1, 8)]
    png = _chart_png(d, station_id)
    if png:
        els += [Image(io.BytesIO(png), width=17 * cm, height=6.8 * cm), Spacer(1, 8)]
    els.append(Paragraph("Alerts", ss["Heading2"]))
    rows = [["#", "date", "trigger", "severity", "status"]] + [[a.id, a.ts[:10], a.alert_type, a.severity, a.status]
                                                             for a in d["alerts"].itertuples()]
    t = Table(rows if len(rows) > 1 else [["no alerts"]])
    t.setStyle(TableStyle([("GRID", (0, 0), (-1, -1), 0.3, colors.grey), ("FONTSIZE", (0, 0), (-1, -1), 8)]))
    els += [t, Paragraph("Forecasts (conformal 90% interval)", ss["Heading2"])]
    for f in d["forecasts"].itertuples():
        els.append(Paragraph(f"{f.horizon}: {f.yhat:.2f} m [{f.lo:.2f}, {f.hi:.2f}] ({f.model}), target {f.target_ts}",
                             ss["Normal"]))
    els.append(Paragraph("Recommendations with citations", ss["Heading2"]))
    for r in d["recs"] or [{"text": "none"}]:
        txt = r["text"]
        if r.get("citations") and "[" not in txt:
            txt += " " + " ".join(f"[{c[0]}, p.{c[1]}]" for c in r["citations"])
        els.append(Paragraph("• " + txt.replace("&", "&amp;").replace("<", "&lt;"), ss["Normal"]))
    doc.build(els)
    return buf.getvalue()


def _pdf_minimal(d: dict, station_id: str) -> bytes:
    """Dependency-free single-font PDF (text only) used when ReportLab is unavailable."""
    lines = _lines(d, station_id) + ["", "(chart omitted: reportlab/matplotlib not installed)"]

    def esc(s):
        return s.encode("latin-1", "replace").decode("latin-1").replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")
    pages, per = [], 60
    for i in range(0, len(lines), per):
        body = ["BT /F1 9 Tf 40 800 Td 12 TL"] + [f"({esc(l[:110])}) '" for l in lines[i:i + per]] + ["ET"]
        pages.append("\n".join(body).encode())
    objs = [b"<< /Type /Catalog /Pages 2 0 R >>", None, b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>"]
    kids = []
    for p in pages:
        objs.append(b"<< /Length %d >>\nstream\n" % len(p) + p + b"\nendstream")
        objs.append(b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 595 842] /Resources << /Font << /F1 3 0 R >> >> "
                    b"/Contents %d 0 R >>" % (len(objs)))
        kids.append(len(objs))
    objs[1] = b"<< /Type /Pages /Kids [%s] /Count %d >>" % (b" ".join(b"%d 0 R" % k for k in kids), len(kids))
    out, offs = io.BytesIO(), []
    out.write(b"%PDF-1.4\n")
    for i, o in enumerate(objs, 1):
        offs.append(out.tell())
        out.write(b"%d 0 obj\n" % i + o + b"\nendobj\n")
    x = out.tell()
    out.write(b"xref\n0 %d\n0000000000 65535 f \n" % (len(objs) + 1))
    for o in offs:
        out.write(b"%010d 00000 n \n" % o)
    out.write(b"trailer\n<< /Size %d /Root 1 0 R >>\nstartxref\n%d\n%%%%EOF\n" % (len(objs) + 1, x))
    return out.getvalue()
