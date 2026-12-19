"""Multilingual alerts (§3.7).

Order of preference for every request:
  1. pre-translated templates (alerts, severities, categories) — no network needed
  2. persistent cache (translation_cache table)
  3. Bhashini (ULCA pipeline API) with a hard 3 s timeout; credentials from env
  4. offline English fallback, flagged `offline_mode=True` so the UI shows an "offline mode" tag
Numbers, station IDs and [doc, page] citations are replaced by placeholders before MT and restored afterwards; if
any placeholder is lost in translation, the result is rejected and the English text is used (offline mode).

Env: BHASHINI_USER_ID, BHASHINI_API_KEY (pipeline config call), BHASHINI_PIPELINE_ID, or directly
BHASHINI_INFERENCE_URL + BHASHINI_INFERENCE_KEY [+ BHASHINI_SERVICE_ID] to skip the config call.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import time

from backend import db

TIMEOUT_S = 3.0
LANGS = {
    "en": "English", "mr": "मराठी", "hi": "हिन्दी",
    "gu": "ગુજરાતી", "ta": "தமிழ்", "te": "తెలుగు", "bn": "বাংলা", "kn": "ಕನ್ನಡ",
}
CONFIG_URL = "https://meity-auth.ulcacontrib.org/ulca/apis/v0/model/getModelsPipeline"
DEFAULT_PIPELINE = "64392f96daac500b55c543cd"

TEMPLATES = {
    "en": {
        "alert.depth": "Station {station_id}: groundwater depth {depth_m} m is beyond the seasonal {severity} threshold.",
        "alert.decline": "Station {station_id}: water level falling {slope_cm_per_day} cm/day over 30 days ({severity}).",
        "alert.forecast": "Station {station_id}: forecast depth {forecast_max_depth_m} m crosses the {severity} threshold.",
        "alert.stage": "Station {station_id}: stage of extraction (proxy) is {stage_category_proxy} ({severity}).",
        "alert.depletion": "Station {station_id}: confirmed groundwater depletion ({severity}). Readings validated by QC.",
        "alert.seasonal_depth": "Station {station_id}: {season} {year} depth {depth_m} m is deeper than its past {season} readings ({severity}).",
        "alert.seasonal_decline": "Station {station_id}: {season} water level deepening {slope_m_per_yr} m/yr over {years} ({severity}).",
        "alert.recharge_failure": "Station {station_id}: no monsoon recovery in {years} ({severity}).",
        "alert.weather_dry_spell": "Station {station_id}: {dry_days} consecutive dry days during the monsoon ({severity}; weather proxy).",
        "alert.weather_rain_deficit": "Station {station_id}: {season} {year} rainfall {anomaly_pct}% vs normal ({severity}; proxy, not an official drought declaration).",
        "alert.weather_heat_decline": "Station {station_id}: {heat_days_7d} heat days in 7 with water level falling {slope_cm_per_day} cm/day ({severity}; proxy).",
        "alert.weather_poor_recovery": "Station {station_id}: no post-monsoon rise in {year} (rainfall {anomaly_pct}% vs normal) ({severity}; proxy).",
        "severity.Watch": "Watch", "severity.Warning": "Warning", "severity.Critical": "Critical",
        "category.Safe": "Safe", "category.Semi-critical": "Semi-critical", "category.Critical": "Critical",
        "category.Over-exploited": "Over-exploited",
        "ui.offline_mode": "offline mode", "ui.no_grounded": "No grounded recommendation found.",
    },
    "mr": {
        "alert.depth": "स्थानक {station_id}: भूजल पातळीची खोली {depth_m} मीटर असून ती हंगामी {severity} मर्यादेपलीकडे आहे.",
        "alert.decline": "स्थानक {station_id}: गेल्या 30 दिवसांत पाणी पातळी दररोज {slope_cm_per_day} सेंमी ने खाली जात आहे ({severity}).",
        "alert.forecast": "स्थानक {station_id}: अंदाजित खोली {forecast_max_depth_m} मीटर {severity} मर्यादा ओलांडेल.",
        "alert.stage": "स्थानक {station_id}: भूजल उपशाचा टप्पा (अंदाजे) {stage_category_proxy} आहे ({severity}).",
        "alert.depletion": "स्थानक {station_id}: भूजल घट निश्चित झाली आहे ({severity}). नोंदी गुणवत्ता तपासणीने प्रमाणित.",
        "alert.seasonal_depth": "स्थानक {station_id}: {year} ({season}) मधील खोली {depth_m} मीटर, पूर्वीच्या नोंदींपेक्षा जास्त ({severity}).",
        "alert.seasonal_decline": "स्थानक {station_id}: {years} दरम्यान पाणी पातळी दरवर्षी {slope_m_per_yr} मीटरने खोल जात आहे ({severity}).",
        "alert.recharge_failure": "स्थानक {station_id}: {years} मध्ये पावसाळ्यानंतर पाणी पातळी वाढली नाही ({severity}).",
        "alert.weather_dry_spell": "स्थानक {station_id}: पावसाळ्यात सलग {dry_days} कोरडे दिवस ({severity}; हवामान निर्देशक).",
        "alert.weather_rain_deficit": "स्थानक {station_id}: {year} मधील पाऊस सरासरीच्या तुलनेत {anomaly_pct}% ({severity}; निर्देशक, अधिकृत दुष्काळ घोषणा नाही).",
        "alert.weather_heat_decline": "स्थानक {station_id}: ७ दिवसांत {heat_days_7d} उष्ण दिवस आणि पाणी पातळी दररोज {slope_cm_per_day} सेमी खाली ({severity}; निर्देशक).",
        "alert.weather_poor_recovery": "स्थानक {station_id}: {year} मध्ये पावसाळ्यानंतर पाणी पातळी वाढली नाही (पाऊस सरासरीच्या {anomaly_pct}%) ({severity}; निर्देशक).",
        "severity.Watch": "दक्षता", "severity.Warning": "इशारा", "severity.Critical": "गंभीर",
        "category.Safe": "सुरक्षित", "category.Semi-critical": "अंशतः गंभीर", "category.Critical": "गंभीर",
        "category.Over-exploited": "अतिशोषित",
        "ui.offline_mode": "ऑफलाइन मोड", "ui.no_grounded": "आधारभूत शिफारस सापडली नाही.",
    },
    "hi": {
        "alert.depth": "स्टेशन {station_id}: भूजल गहराई {depth_m} मीटर है, जो मौसमी {severity} सीमा से अधिक है।",
        "alert.decline": "स्टेशन {station_id}: पिछले 30 दिनों में जल स्तर प्रतिदिन {slope_cm_per_day} सेमी गिर रहा है ({severity})।",
        "alert.forecast": "स्टेशन {station_id}: पूर्वानुमानित गहराई {forecast_max_depth_m} मीटर {severity} सीमा पार करेगी।",
        "alert.stage": "स्टेशन {station_id}: भूजल दोहन का चरण (अनुमानित) {stage_category_proxy} है ({severity})।",
        "alert.depletion": "स्टेशन {station_id}: भूजल में कमी की पुष्टि ({severity})। रीडिंग गुणवत्ता जाँच से प्रमाणित।",
        "alert.seasonal_depth": "स्टेशन {station_id}: {year} ({season}) की गहराई {depth_m} मीटर, पिछले रिकॉर्ड से अधिक ({severity})।",
        "alert.seasonal_decline": "स्टेशन {station_id}: {years} में जल स्तर हर वर्ष {slope_m_per_yr} मीटर नीचे जा रहा है ({severity})।",
        "alert.recharge_failure": "स्टेशन {station_id}: {years} में मानसून के बाद जल स्तर नहीं बढ़ा ({severity})।",
        "alert.weather_dry_spell": "स्टेशन {station_id}: मानसून में लगातार {dry_days} सूखे दिन ({severity}; मौसम संकेतक)।",
        "alert.weather_rain_deficit": "स्टेशन {station_id}: {year} में वर्षा सामान्य की तुलना में {anomaly_pct}% ({severity}; संकेतक, आधिकारिक सूखा घोषणा नहीं)।",
        "alert.weather_heat_decline": "स्टेशन {station_id}: 7 दिनों में {heat_days_7d} गर्म दिन और जल स्तर प्रतिदिन {slope_cm_per_day} सेमी नीचे ({severity}; संकेतक)।",
        "alert.weather_poor_recovery": "स्टेशन {station_id}: {year} में मानसून के बाद जल स्तर नहीं बढ़ा (वर्षा सामान्य की {anomaly_pct}%) ({severity}; संकेतक)।",
        "severity.Watch": "निगरानी", "severity.Warning": "चेतावनी", "severity.Critical": "गंभीर",
        "category.Safe": "सुरक्षित", "category.Semi-critical": "अर्ध-गंभीर", "category.Critical": "गंभीर",
        "category.Over-exploited": "अति-दोहित",
        "ui.offline_mode": "ऑफ़लाइन मोड", "ui.no_grounded": "कोई आधारित सिफ़ारिश नहीं मिली।",
    },
}

CACHE_DDL = """CREATE TABLE IF NOT EXISTS translation_cache (
  key TEXT PRIMARY KEY, lang TEXT NOT NULL, src TEXT NOT NULL, dst TEXT NOT NULL, created_at TEXT NOT NULL)"""

# protected spans: citations, station-like IDs (contain a digit or underscore), numbers with units/decimals
_PROTECT = re.compile(r"\[[A-Za-z0-9_\-]+,\s*p\.?\s*\d+(?:-\d+)?\]"
                      r"|\b(?=[A-Za-z0-9_\-]*[0-9_])[A-Za-z][A-Za-z0-9_\-]{2,}\b"
                      r"|[-+]?\d+(?:[.,]\d+)?\s?(?:%|m|cm|mm|MCM|km)?\b")


def protect(text: str) -> tuple[str, list[str]]:
    spans: list[str] = []

    def sub(m):
        spans.append(m.group(0))
        return f"{{{{{len(spans) - 1}}}}}"

    return _PROTECT.sub(sub, text), spans


def restore(text: str, spans: list[str]) -> str | None:
    """Put protected spans back; None if MT dropped/duplicated any placeholder."""
    for i in range(len(spans)):
        if text.count(f"{{{{{i}}}}}") != 1:
            return None
    for i, s in enumerate(spans):
        text = text.replace(f"{{{{{i}}}}}", s)
    return text


class Translator:
    def __init__(self, conn=None, timeout: float = TIMEOUT_S):
        self.conn, self.timeout = conn, timeout
        if conn is not None:
            conn.execute(CACHE_DDL)
        self._endpoint: tuple | None = None
        self.last_error: str | None = None

    # ------------------------------------------------------------------ templates (no network)
    def render_alert(self, template: str, params: dict, lang: str = "en") -> dict:
        tpl_lang = lang if lang in TEMPLATES else "en"
        tpl = TEMPLATES[tpl_lang].get(template) or TEMPLATES["en"].get(template)
        if tpl is None:
            return {"text": json.dumps(params), "lang": "en", "mode": "raw", "offline_mode": False}
        p = {k: v for k, v in params.items()}
        if "severity" in p:
            p["severity"] = TEMPLATES[tpl_lang].get(f"severity.{p['severity']}", p["severity"])
        if "stage_category_proxy" in p:
            p["stage_category_proxy"] = TEMPLATES[tpl_lang].get(f"category.{p['stage_category_proxy']}",
                                                                p["stage_category_proxy"])
        safe = {k: (v if not isinstance(v, float) else f"{v:g}") for k, v in p.items()}
        try:
            text = tpl.format_map(_Default(safe))
        except (KeyError, ValueError):
            text = TEMPLATES["en"][template].format_map(_Default(safe))
            tpl_lang = "en"
        if lang not in TEMPLATES and lang != "en":
            if lang in LANGS:
                return self.translate(text, lang, src="en")
            return {"text": text, "lang": "en", "mode": "offline", "offline_mode": True,
                    "tag": TEMPLATES["en"]["ui.offline_mode"]}
        return {"text": text, "lang": tpl_lang, "mode": "template", "offline_mode": False}

    # ------------------------------------------------------------------ free text
    def translate(self, text: str, lang: str, src: str = "en") -> dict:
        if lang == src or not text.strip():
            return {"text": text, "lang": lang, "mode": "identity", "offline_mode": False}
        key = hashlib.sha256(f"{src}>{lang}:{text}".encode()).hexdigest()
        if self.conn is not None:
            r = self.conn.execute("SELECT dst FROM translation_cache WHERE key=?", (key,)).fetchone()
            if r:
                return {"text": r[0], "lang": lang, "mode": "cache", "offline_mode": False}
        masked, spans = protect(text)
        t0 = time.perf_counter()
        try:
            out = self._bhashini(masked, src, lang)
            restored = restore(out, spans)
            if restored is None:
                raise ValueError("protected span lost in translation")
            if self.conn is not None:
                self.conn.execute(
                    "INSERT INTO translation_cache(key, lang, src, dst, created_at) VALUES (%s,%s,%s,%s,%s) "
                    "ON CONFLICT(key) DO UPDATE SET lang=EXCLUDED.lang, src=EXCLUDED.src, dst=EXCLUDED.dst, "
                    "created_at=EXCLUDED.created_at",
                    (key, lang, text, restored, db.now_iso()),
                )
            return {"text": restored, "lang": lang, "mode": "bhashini", "offline_mode": False,
                    "latency_ms": round((time.perf_counter() - t0) * 1000)}
        except Exception as e:  # noqa: BLE001  any failure → offline English
            self.last_error = f"{type(e).__name__}: {str(e)[:120]}"
            return {"text": text, "lang": src, "mode": "offline", "offline_mode": True,
                    "tag": TEMPLATES.get(lang, TEMPLATES["en"])["ui.offline_mode"], "error": self.last_error}

    # ------------------------------------------------------------------ Bhashini (ULCA pipeline)
    def _resolve(self, src: str, lang: str) -> tuple[str, str, str | None]:
        url, key = os.environ.get("BHASHINI_INFERENCE_URL"), os.environ.get("BHASHINI_INFERENCE_KEY")
        if url and key:
            return url, key, os.environ.get("BHASHINI_SERVICE_ID")
        uid, api = os.environ.get("BHASHINI_USER_ID"), os.environ.get("BHASHINI_API_KEY")
        if not (uid and api):
            raise RuntimeError("Bhashini credentials not configured")
        import requests

        r = requests.post(CONFIG_URL, timeout=self.timeout, headers={"userID": uid, "ulcaApiKey": api},
                          json={"pipelineTasks": [{"taskType": "translation", "config": {
                              "language": {"sourceLanguage": src, "targetLanguage": lang}}}],
                                "pipelineRequestConfig": {"pipelineId": os.environ.get("BHASHINI_PIPELINE_ID",
                                                                                       DEFAULT_PIPELINE)}})
        r.raise_for_status()
        j = r.json()
        ep = j["pipelineInferenceAPIEndPoint"]
        sid = j["pipelineResponseConfig"][0]["config"][0]["serviceId"]
        return ep["callbackUrl"], ep["inferenceApiKey"]["value"], sid

    def _bhashini(self, text: str, src: str, lang: str) -> str:
        import requests

        url, key, sid = self._resolve(src, lang)
        cfg = {"language": {"sourceLanguage": src, "targetLanguage": lang}}
        if sid:
            cfg["serviceId"] = sid
        r = requests.post(url, timeout=self.timeout, headers={"Authorization": key},
                          json={"pipelineTasks": [{"taskType": "translation", "config": cfg}],
                                "inputData": {"input": [{"source": text}]}})
        r.raise_for_status()
        return r.json()["pipelineResponse"][0]["output"][0]["target"]


class _Default(dict):
    def __missing__(self, k):
        return "{" + k + "}"
