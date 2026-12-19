"""Grounded 'Ask NeerSetu' groundwater assistant reusing Supabase PostgreSQL, Forecaster, and RAG."""
from __future__ import annotations

import json
import re
from typing import Any

import pandas as pd

from backend.alerts.engine import validated_daily

_DOMAIN_WORDS = {
    "water", "groundwater", "aquifer", "well", "borewell", "dwlr", "level", "depth", "trend", "forecast",
    "predict", "prediction", "risk", "alert", "alerts", "anomaly", "anomalies", "qc", "sensor", "spike",
    "drift", "flatline", "rain", "rainfall", "weather", "monsoon", "recharge", "extraction", "stage",
    "station", "district", "vidarbha", "nagpur", "amravati", "akola", "wardha", "yavatmal", "chandrapur",
    "bhandara", "gondia", "washim", "gadchiroli", "maharashtra", "atal", "neersetu", "farmer", "irrigation",
    "pani", "bhujal", "barish", "mausam", "kua", "chetar", "summary", "status", "help", "save", "conserve",
}

_OFF_TOPIC_MSG = {
    "en": "I can only answer questions about NeerSetu groundwater levels, stations, districts, forecasts, rainfall/weather availability, anomalies/alerts, and water conservation based on verified NeerSetu records.",
    "hi": "मैं केवल नीरसेतु के वास्तविक डेटा के आधार पर भूजल स्तर, स्टेशन, जिले, पूर्वानुमान, वर्षा/मौसम की उपलब्धता, अलर्ट और जल संरक्षण से जुड़े प्रश्नों का उत्तर दे सकता हूँ।",
    "cg": "मैं सिरिफ नीरसेतु के असली डेटा ले भूजल स्तर, स्टेशन, जिला, आघू के अनुमान, बरसा/मौसम अउ पानी बचाय के उपाय के बारे म ही बता सकत हंव।",
    "mr": "मी फक्त नीरसेतूच्या प्रत्यक्ष नोंदींवर आधारित भूजल पातळी, स्थानके, जिल्हे, अंदाज, पाऊस/हवामान उपलब्धता आणि जलसंधारणाबद्दल प्रश्नांची उत्तरे देऊ शकतो.",
}

_RISK_SIMPLE = {
    "en": {"Critical": "Critical (very high stress)", "High": "High stress", "Moderate": "Moderate stress", "Low": "Low stress (stable)", "Insufficient data": "Insufficient data"},
    "hi": {"Critical": "गंभीर (बहुत अधिक दबाव)", "High": "उच्च दबाव", "Moderate": "मध्यम दबाव", "Low": "कम दबाव (स्थिर)", "Insufficient data": "पर्याप्त डेटा नहीं"},
    "cg": {"Critical": "गंभीर (जादा संकट)", "High": "जादा दबाव", "Moderate": "मध्यम दबाव", "Low": "कम दबाव (ठीक हे)", "Insufficient data": "पूरा डेटा नइ हे"},
}


def _is_in_domain(question: str, matched_station: str | None, matched_district: str | None) -> bool:
    if matched_station or matched_district:
        return True
    toks = set(re.findall(r"[a-z0-9_]+", question.lower()))
    return bool(toks & _DOMAIN_WORDS)


def _find_station_and_district(cn, question: str) -> tuple[str | None, str | None]:
    q_low = question.lower()
    # Match districts first
    dists = [r[0] for r in cn.execute("SELECT DISTINCT district FROM stations WHERE district IS NOT NULL").fetchall()]
    matched_dist = next((d for d in sorted(dists, key=len, reverse=True) if d.lower() in q_low), None)

    # Match station_id or station name (longest first so 'Linga_2 (Nagpur)' beats 'Linga_2')
    st_rows = cn.execute(
        "SELECT station_id, name FROM stations WHERE resolution='timestamp' ORDER BY length(station_id) DESC"
    ).fetchall()
    matched_st = None
    for sid, name in st_rows:
        if sid.lower() in q_low or (name and len(name) > 2 and name.lower() in q_low):
            matched_st = sid
            break
    return matched_st, matched_dist


def answer_question(cn, question: str, lang: str = "en", services: Any = None) -> dict:
    lang = lang if lang in ("en", "hi", "cg", "mr") else "en"
    q = (question or "").strip()
    if not q:
        return {"answered": False, "refused": True, "answer": _OFF_TOPIC_MSG[lang], "sources": [], "citations": []}

    sid, district = _find_station_and_district(cn, q)
    if not _is_in_domain(q, sid, district):
        return {
            "answered": False,
            "refused": True,
            "answer": _OFF_TOPIC_MSG[lang],
            "station_id": None,
            "district": None,
            "date_range": None,
            "sources": ["Guardrail: off-topic query rejected"],
            "citations": [],
        }

    q_low = q.lower()
    wants_rain = any(w in q_low for w in ("rain", "weather", "monsoon", "barish", "mausam", "बरसा", "मौसम", "बारिश"))
    wants_fc = any(w in q_low for w in ("forecast", "predict", "next", "7d", "7-day", "1m", "1-month", "6m", "6-month", "future", "अनुमान", "आघू"))
    wants_anom = any(w in q_low for w in ("anomal", "qc", "alert", "spike", "drift", "flatline", "fault", "अलर्ट", "गड़बड़ी"))
    wants_policy = any(w in q_low for w in ("recommend", "advice", "policy", "save", "conserve", "recharge", "what should", "what to do", "उपाय", "सलाह"))

    sources: list[str] = []
    citations: list[dict] = []
    parts: list[str] = []
    date_range: str | None = None

    # 1. Station-specific grounded answer
    if sid:
        st = dict(cn.execute(
            "SELECT station_id, name, district, state, lat, lon, level_kind, resolution FROM stations WHERE station_id=%s",
            (sid,),
        ).fetchone())
        sources.append("PostgreSQL: stations")
        an_row = cn.execute("SELECT risk, payload FROM station_analytics WHERE station_id=%s", (sid,)).fetchone()
        an_payload = json.loads(an_row[1]) if an_row and an_row[1] else {}
        risk_lbl = (an_row[0] if an_row else None) or "Insufficient data"
        if an_row:
            sources.append("PostgreSQL: station_analytics")

        clean = pd.read_sql_query(
            "SELECT ts, value_raw_m, value_clean_m, label, provisional FROM readings_clean WHERE station_id=%s ORDER BY ts",
            cn, params=(sid,),
        )
        sources.append("PostgreSQL: readings_clean")
        if len(clean):
            date_range = f"{str(clean['ts'].iloc[0])[:10]} to {str(clean['ts'].iloc[-1])[:10]}"
            latest_val = clean["value_clean_m"].dropna().iloc[-1] if clean["value_clean_m"].notna().any() else None
            latest_ts = str(clean["ts"].iloc[-1])[:10]
        else:
            latest_val, latest_ts = None, None

        risk_txt = _RISK_SIMPLE.get(lang, _RISK_SIMPLE["en"]).get(risk_lbl, risk_lbl)
        trend_yr = an_payload.get("trend_m_per_year")
        trend_dir = ("falling (water getting deeper)" if trend_yr > 0.05 else "rising (water improving)" if trend_yr < -0.05 else "mostly steady") if trend_yr is not None else "unavailable"

        if lang == "hi":
            parts.append(f"स्टेशन **{sid}** ({st.get('district') or 'अज्ञात जिला'}, {st.get('state') or ''}): स्थिति **{risk_txt}** है।")
            if latest_val is not None:
                parts.append(f"नवीनतम जाँचा गया जल स्तर ({latest_ts}): **{latest_val:.2f} m** (अवधि: {date_range})। दीर्घकालिक रुझान: {trend_yr:+.3f} m/वर्ष।" if trend_yr is not None else f"नवीनतम जाँचा गया जल स्तर ({latest_ts}): **{latest_val:.2f} m** (अवधि: {date_range})।")
            else:
                parts.append("इस स्टेशन के लिए मान्य जल स्तर रीडिंग उपलब्ध नहीं हैं।")
        elif lang == "cg":
            parts.append(f"स्टेशन **{sid}** ({st.get('district') or 'जिला नइ'}): अभी के हाल **{risk_txt}** हे।")
            if latest_val is not None:
                parts.append(f"आखिरी जांचे गे पानी स्तर ({latest_ts}): **{latest_val:.2f} m** (तारीख: {date_range})।")
            else:
                parts.append("ए स्टेशन बर पानी स्तर के रीडिंग नइ मिलिस।")
        else:
            parts.append(f"Station **{sid}** ({st.get('district') or 'Unknown district'}, {st.get('state') or 'Maharashtra'}): current status is **{risk_txt}**.")
            if latest_val is not None:
                t_msg = f" Long-term trend is **{trend_dir}** ({trend_yr:+.3f} m/year)." if trend_yr is not None else ""
                parts.append(f"Latest QC-checked water level ({latest_ts}): **{latest_val:.2f} m** across **{len(clean):,}** readings ({date_range}).{t_msg}")
            else:
                parts.append("No validated water-level readings are available for this station yet.")

        # Forecasts (7d / 1m / 6m)
        if wants_fc or not (wants_rain or wants_anom):
            fc = getattr(services, "forecaster", None) if services else None
            daily = validated_daily(clean, st.get("level_kind") or "depth") if len(clean) else pd.DataFrame()
            if fc is not None and len(daily) >= 30:
                full = pd.date_range(daily.index.min(), daily.index.max(), freq="D")
                panel = pd.DataFrame({"station_id": sid, "date": full, "depth": daily["depth"].reindex(full).to_numpy(), "rainfall_mm": float("nan")})
                best_m = (services.best_models or {}).get("1m", "xgboost")
                pred = fc.predict(panel, sid, model=best_m)["horizons"]
                sources.append(f"Model: {best_m} (7d/1m/6m)")
                if lang == "hi":
                    parts.append(f"अनुमानित गहराई ({best_m}): 7 दिन **{pred['7d']['yhat_depth_m']:.2f} m**, 1 माह **{pred['1m']['yhat_depth_m']:.2f} m**, 6 माह **{pred['6m']['yhat_depth_m']:.2f} m**।")
                elif lang == "cg":
                    parts.append(f"आघू के अनुमान ({best_m}): 7 दिन **{pred['7d']['yhat_depth_m']:.2f} m**, 1 महिना **{pred['1m']['yhat_depth_m']:.2f} m**, 6 महिना **{pred['6m']['yhat_depth_m']:.2f} m**।")
                else:
                    parts.append(
                        f"Forecast depth ({best_m}): 7-day **{pred['7d']['yhat_depth_m']:.2f} m** [{pred['7d']['lo']:.2f}–{pred['7d']['hi']:.2f}], "
                        f"1-month **{pred['1m']['yhat_depth_m']:.2f} m** [{pred['1m']['lo']:.2f}–{pred['1m']['hi']:.2f}], "
                        f"6-month **{pred['6m']['yhat_depth_m']:.2f} m** [{pred['6m']['lo']:.2f}–{pred['6m']['hi']:.2f}]."
                    )
            else:
                parts.append("7-day / 1-month / 6-month forecast is unavailable (needs >= 30 QC-validated days and loaded models).")

        # Anomalies & alerts
        if wants_anom or len(clean):
            vc = clean["label"].value_counts().to_dict() if len(clean) else {}
            bad = sum(v for k, v in vc.items() if k not in ("NORMAL", "TRUE_DEPLETION"))
            n_open = cn.execute("SELECT COUNT(*) FROM alerts WHERE station_id=%s AND status='OPEN'", (sid,)).fetchone()[0]
            sources.append("PostgreSQL: alerts")
            if lang == "hi":
                parts.append(f"डेटा जाँच: {bad} संदिग्ध/त्रुटि रीडिंग मिलीं; वर्तमान में **{n_open}** खुले अलर्ट हैं।")
            elif lang == "cg":
                parts.append(f"डेटा जांच: {bad} गड़बड़ रीडिंग मिलिस अउ अभी **{n_open}** अलर्ट चालू हे।")
            else:
                parts.append(f"Quality & anomaly check: {bad:,} sensor-fault/gap readings flagged; **{n_open}** open alert(s).")

        # Rainfall check
        if wants_rain:
            n_rain = cn.execute("SELECT COUNT(*) FROM readings_raw WHERE station_id=%s AND rainfall_mm IS NOT NULL", (sid,)).fetchone()[0]
            sources.append("PostgreSQL: readings_raw")
            if n_rain == 0:
                if lang == "hi":
                    parts.append("इस स्टेशन के लिए डेटाबेस में वर्षा या मौसम की जानकारी उपलब्ध नहीं है।")
                elif lang == "cg":
                    parts.append("ए स्टेशन बर डेटाबेस म बरसा या मौसम के जानकारी नइ हे।")
                else:
                    parts.append("Rainfall and weather records are **unavailable** in the database for this station (the imported groundwater datasets do not include rainfall columns).")
            else:
                r_sum = cn.execute("SELECT SUM(rainfall_mm) FROM readings_raw WHERE station_id=%s", (sid,)).fetchone()[0]
                parts.append(f"Recorded total rainfall in database: **{r_sum:.1f} mm** across {n_rain} observations.")

    # 2. District or system-wide grounded overview
    else:
        where_dist = " AND s.district=%s" if district else ""
        params = (district,) if district else ()
        rows = cn.execute(
            f"SELECT COALESCE(a.risk, 'Insufficient data') AS risk, COUNT(*) FROM stations s "
            f"LEFT JOIN station_analytics a ON a.station_id=s.station_id "
            f"WHERE s.resolution='timestamp'{where_dist} GROUP BY 1",
            params,
        ).fetchall()
        sources.extend(["PostgreSQL: stations", "PostgreSQL: station_analytics"])
        dist_label = f"{district} district" if district else "all monitored Vidarbha stations"
        summary_str = ", ".join(f"{r[0]}: {r[1]}" for r in rows) if rows else "No analyzed stations found"
        n_open = cn.execute(
            f"SELECT COUNT(*) FROM alerts al JOIN stations s ON s.station_id=al.station_id WHERE al.status='OPEN'{where_dist}",
            params,
        ).fetchone()[0]
        sources.append("PostgreSQL: alerts")

        if lang == "hi":
            parts.append(f"**{dist_label}** का सारांश: {summary_str}। खुले अलर्ट: **{n_open}**।")
        elif lang == "cg":
            parts.append(f"**{dist_label}** के हाल: {summary_str}। चालू अलर्ट: **{n_open}**।")
        else:
            parts.append(f"Groundwater summary for **{dist_label}**: {summary_str}. Open alerts: **{n_open}**.")

        if wants_rain:
            n_rain = cn.execute("SELECT COUNT(*) FROM readings_raw WHERE rainfall_mm IS NOT NULL").fetchone()[0]
            sources.append("PostgreSQL: readings_raw")
            if n_rain == 0:
                if lang == "hi":
                    parts.append("डेटाबेस में अभी वर्षा या मौसम के आँकड़े उपलब्ध नहीं हैं।")
                elif lang == "cg":
                    parts.append("डेटाबेस म अभी बरसा या मौसम के जानकारी नइ हे।")
                else:
                    parts.append("Rainfall and weather observations are **unavailable** in the current Supabase datasets (only groundwater levels and station coordinates were provided).")

    # 3. Grounded policy / conservation recommendations via existing RAG verifier
    if wants_policy and getattr(services, "rag", None) is not None:
        rag_ans = services.rag.answer(query=q, k=4, use_llm=True, llm_timeout=15)
        if rag_ans.recommendations and rag_ans.status != "no_grounded_recommendation":
            sources.append(f"Policy RAG ({rag_ans.generator})")
            for rec in rag_ans.recommendations[:3]:
                parts.append(f"• {rec['text']}")
                citations.extend(rec.get("citations") or [])

    return {
        "answered": True,
        "refused": False,
        "answer": "\n\n".join(parts),
        "station_id": sid,
        "district": district,
        "date_range": date_range,
        "sources": list(dict.fromkeys(sources)),
        "citations": citations,
        "lang": lang,
    }
