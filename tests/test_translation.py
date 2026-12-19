"""§3.7: templates work offline, Bhashini failure → offline English with tag, protected spans, cache, 3 s timeout."""
import time

import pytest

from backend import db
from backend.i18n import translate as T


@pytest.fixture
def tr(tmp_path, monkeypatch):
    for k in ("BHASHINI_USER_ID", "BHASHINI_API_KEY", "BHASHINI_INFERENCE_URL", "BHASHINI_INFERENCE_KEY"):
        monkeypatch.delenv(k, raising=False)
    c = db.connect(tmp_path / "t.db")
    return T.Translator(c)


def test_templates_need_no_network(tr):
    p = {"station_id": "NGP_014", "severity": "Critical", "depth_m": 23.4}
    for lang in ("mr", "hi", "en"):
        r = tr.render_alert("alert.depth", p, lang)
        assert r["mode"] == "template" and "NGP_014" in r["text"] and "23.4" in r["text"]
    assert "गंभीर" in tr.render_alert("alert.depth", p, "mr")["text"]
    assert all(set(T.TEMPLATES["en"]) == set(T.TEMPLATES[l]) for l in ("mr", "hi"))


def test_offline_fallback_when_bhashini_unavailable(tr):
    r = tr.translate("Construct check dams near NGP_014 [nagpur_naquim_2021, p.57].", "mr")
    assert r["offline_mode"] and r["mode"] == "offline" and r["lang"] == "en" and r["tag"] == "ऑफलाइन मोड"


def test_network_down_respects_timeout(tr, monkeypatch):
    import requests

    monkeypatch.setenv("BHASHINI_INFERENCE_URL", "http://10.255.255.1:9/never")   # unroutable
    monkeypatch.setenv("BHASHINI_INFERENCE_KEY", "x")

    def slow_post(*a, timeout=None, **k):
        assert timeout <= T.TIMEOUT_S
        raise requests.exceptions.ConnectTimeout("network off")

    monkeypatch.setattr(requests, "post", slow_post)
    t0 = time.perf_counter()
    r = tr.translate("Water level falling at station NGP_014.", "hi")
    assert r["offline_mode"] and time.perf_counter() - t0 < T.TIMEOUT_S + 0.5


def test_protected_spans_and_cache(tr, monkeypatch):
    text = "Station NGP_014 fell 1.25 m; see [gec2015_guidelines, p.12]."
    masked, spans = T.protect(text)
    assert "NGP_014" not in masked and "1.25" not in masked and "gec2015_guidelines" not in masked
    assert T.restore(masked, spans) == text
    calls = []

    def fake(self, s, src, lang):
        calls.append(s)
        return "अनुवाद " + s                                   # keeps placeholders
    monkeypatch.setattr(T.Translator, "_bhashini", fake)
    r1 = tr.translate(text, "hi")
    r2 = tr.translate(text, "hi")
    assert r1["mode"] == "bhashini" and r2["mode"] == "cache" and len(calls) == 1
    assert "NGP_014" in r1["text"] and "[gec2015_guidelines, p.12]" in r1["text"]
    monkeypatch.setattr(T.Translator, "_bhashini", lambda self, s, src, lang: "बिना प्लेसहोल्डर")
    assert tr.translate("Other text at NGP_015", "mr")["offline_mode"]        # lost span → reject


def test_additional_bhashini_languages_and_offline_fallback(tr, monkeypatch):
    assert set(["en", "mr", "hi", "gu", "ta", "te", "bn", "kn"]) <= set(T.LANGS)
    p = {"station_id": "NGP_014", "severity": "Critical", "depth_m": 23.4}
    # Without Bhashini credentials, additional languages fall back cleanly to English with offline_mode=True
    for lang in ("gu", "ta", "te", "bn", "kn"):
        r = tr.render_alert("alert.depth", p, lang)
        assert r["offline_mode"] and r["lang"] == "en" and r["tag"] == "offline mode"
        assert "NGP_014" in r["text"] and "23.4" in r["text"]
    # With Bhashini mocked, additional languages translate while protecting station IDs, numbers, and citations
    monkeypatch.setattr(T.Translator, "_bhashini", lambda self, s, src, lang: f"[{lang}] " + s)
    for lang in ("gu", "ta", "te", "bn", "kn"):
        res = tr.translate("Station NGP_014 fell 1.25 m [atal_bhujal_guidelines, p.10].", lang)
        assert not res["offline_mode"] and res["mode"] == "bhashini" and res["lang"] == lang
        assert "NGP_014" in res["text"] and "1.25 m" in res["text"] and "[atal_bhujal_guidelines, p.10]" in res["text"]
