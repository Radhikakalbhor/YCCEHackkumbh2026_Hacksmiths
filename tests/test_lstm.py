"""Unit and API tests for PyTorch multivariate LSTM groundwater forecasting."""
from __future__ import annotations

import numpy as np
import pytest
import torch
from fastapi.testclient import TestClient

import backend.api.main as m
from backend.forecast import lstm as L
from backend.governance import auth


def test_lstm_architecture_forward_shape():
    net = L.GroundwaterLSTM(n_features=len(L.FEATURE_COLUMNS), horizon_days=30, hidden_size=32, num_layers=2, dropout=0.1)
    x = torch.randn(4, 30, len(L.FEATURE_COLUMNS))
    y = net(x)
    assert y.shape == (4, 30)
    assert torch.isfinite(y).all()


def test_train_only_scaling_and_zero_leakage_windows():
    df, meta = L.generate_demo_series(n_days=240, seed=7)
    assert meta["provenance"] == "simulated"
    tr_df = df.iloc[:160]
    va_df = df.iloc[160:200]
    medians, scaler = L._fit_train_preprocessors([tr_df], L.FEATURE_COLUMNS)
    # Scaler mean must match TRAIN mean, NOT full dataframe mean
    assert scaler.mean_[0] == pytest.approx(float(tr_df["depth_m"].mean()), abs=1e-5)
    assert abs(scaler.mean_[0] - float(df["depth_m"].mean())) > 1e-4

    x_tr = L._transform_features(tr_df, L.FEATURE_COLUMNS, medians, scaler)
    x_va = L._transform_features(va_df, L.FEATURE_COLUMNS, medians, scaler)
    assert np.isfinite(x_tr).all() and np.isfinite(x_va).all()


def test_demo_lstm_train_eval_and_predict(tmp_path):
    meta = L.train_lstm(
        conn=None,
        demo_mode=True,
        epochs=4,
        hidden_size=16,
        num_layers=1,
        dropout=0.0,
        seq_len=20,
        horizon_days=14,
        seed=42,
        save_dir=tmp_path,
    )
    assert meta["provenance"] == "simulated"
    assert meta["demo_mode"] is True
    assert meta["n_train_sequences"] > 0
    assert meta["n_val_sequences"] > 0
    assert meta["n_test_sequences"] > 0
    for hz in ("1d", "7d", "14d"):
        assert hz in meta["metrics"]
        m_lstm = meta["metrics"][hz]["lstm"]
        assert m_lstm["mae"] is not None and m_lstm["rmse"] is not None and m_lstm["r2"] is not None
        assert "persistence" in meta["metrics"][hz]


def test_lstm_api_auth_and_demo_endpoints(monkeypatch, tmp_path):
    # Redirect demo save dir to tmp_path so test never pollutes models/forecast/lstm/demo
    monkeypatch.setattr(L, "LSTM_DIR", tmp_path)
    m.preload(with_rag=False, with_forecast=False)
    client = TestClient(m.app)

    # Unauthenticated -> 401
    assert client.get("/forecast/lstm/status").status_code == 401
    assert client.post("/forecast/lstm/train", json={"demo_mode": True}).status_code == 401

    pm_hdr = {"Authorization": f"Bearer {auth.issue_token(99, 'pm_t', 'POLICYMAKER')}"}
    admin_hdr = {"Authorization": f"Bearer {auth.issue_token(1, 'adm_t', 'ADMIN')}"}

    # POLICYMAKER cannot trigger training -> 403
    assert client.post("/forecast/lstm/train", json={"demo_mode": True, "epochs": 3}, headers=pm_hdr).status_code == 403

    # Untrained status reports cleanly
    st0 = client.get("/forecast/lstm/status?demo_mode=true", headers=pm_hdr).json()
    assert st0["trained"] is False

    # ADMIN trains demo model -> returns metrics vs persistence
    tr = client.post("/forecast/lstm/train", json={"demo_mode": True, "epochs": 3, "seq_len": 20, "horizon_days": 14}, headers=admin_hdr)
    assert tr.status_code == 200
    assert tr.json()["ok"] is True

    # Predict + history + metrics work cleanly
    pr = client.get("/forecast/lstm/predict?station_id=DEMO_SYNTH_01&horizon_days=14&demo_mode=true", headers=pm_hdr)
    assert pr.status_code == 200
    pj = pr.json()
    assert pj["available"] is True
    assert pj["provenance"] == "simulated"
    assert len(pj["forecast"]) == 14
    assert "rainwater_context" in pj
    assert "formula-based" in pj["rainwater_context"]["calculator_note"]

    hi = client.get("/forecast/lstm/history?station_id=DEMO_SYNTH_01&demo_mode=true", headers=pm_hdr)
    assert hi.status_code == 200 and hi.json()["available"] is True

    mt = client.get("/forecast/lstm/metrics?demo_mode=true", headers=pm_hdr)
    assert mt.status_code == 200 and mt.json()["available"] is True
