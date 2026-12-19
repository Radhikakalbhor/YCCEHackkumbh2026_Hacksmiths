from fastapi.testclient import TestClient

import backend.api.main as m
from backend.governance import auth


def test_assistant_grounded_and_guardrails():
    m.preload(with_rag=False, with_forecast=True)
    client = TestClient(m.app)

    # 1. Auth required
    r_unauth = client.post("/assistant/ask", json={"question": "Status of Achalpur_1"})
    assert r_unauth.status_code == 401

    tok = auth.issue_token(2, "researcher_test", "RESEARCHER")
    hdr = {"Authorization": f"Bearer {tok}"}

    # 2. Off-topic guardrail rejection
    r_off = client.post("/assistant/ask", json={"question": "Who won the cricket world cup?", "lang": "en"}, headers=hdr)
    assert r_off.status_code == 200
    j_off = r_off.json()
    assert j_off["refused"] is True and j_off["answered"] is False

    # 3. Real Supabase station query (Achalpur_1)
    r_st = client.post(
        "/assistant/ask",
        json={"question": "What is the groundwater status and 1-month forecast for Achalpur_1?", "lang": "en"},
        headers=hdr,
    )
    assert r_st.status_code == 200
    j_st = r_st.json()
    assert j_st["answered"] is True and j_st["refused"] is False
    assert j_st["station_id"] == "Achalpur_1"
    assert j_st["date_range"] is not None
    assert "PostgreSQL: stations" in j_st["sources"]
    assert "Forecast depth" in j_st["answer"]

    # 4. Rainfall unavailability disclosure (no fabricated rainfall)
    r_rain = client.post(
        "/assistant/ask",
        json={"question": "Is rainfall or weather data available for AALEGAON?", "lang": "en"},
        headers=hdr,
    )
    assert r_rain.status_code == 200
    assert "unavailable" in r_rain.json()["answer"].lower()

    # 5. Hindi & Chhattisgarhi support
    for lang in ("hi", "cg"):
        r_lang = client.post(
            "/assistant/ask",
            json={"question": "Amravati district groundwater summary", "lang": lang},
            headers=hdr,
        )
        assert r_lang.status_code == 200 and r_lang.json()["answered"] is True
