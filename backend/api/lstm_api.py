"""FastAPI router for AI Groundwater Prediction (LSTM) under /forecast/lstm/*.

Reuses NeerSetu JWT auth/RBAC dependencies and existing database tables.
"""
from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from backend.forecast import lstm as L
from backend.governance import auth


class LstmTrainRequest(BaseModel):
    demo_mode: bool = False
    epochs: int = Field(default=20, ge=3, le=100)
    hidden_size: int = Field(default=48, ge=16, le=256)
    num_layers: int = Field(default=2, ge=1, le=3)
    dropout: float = Field(default=0.2, ge=0.0, le=0.5)
    seq_len: int = Field(default=30, ge=7, le=120)
    horizon_days: int = Field(default=30, ge=7, le=90)
    station_ids: list[str] | None = None


def _require_train_perm(c: dict) -> None:
    role = c.get("role", "")
    if role == "ADMIN" or auth.can(role, "run_pipeline") or auth.can(role, "view_metrics"):
        return
    raise HTTPException(403, f"role {role} cannot trigger LSTM training")


def build(need, claims, _db, _records) -> APIRouter:
    r = APIRouter(prefix="/forecast/lstm", tags=["lstm"])

    @r.get("/status")
    async def status(demo_mode: bool = False, c: dict = Depends(need("view_map"))):
        return L.get_lstm_status(demo_mode=demo_mode)

    @r.get("/stations")
    async def stations(min_days: int = 120, c: dict = Depends(need("view_map"))):
        rows = await _db(L.list_eligible_stations, min_days)
        districts = sorted({x["district"] for x in rows if x["eligible"]})
        return {"min_days": min_days, "eligible_count": sum(1 for x in rows if x["eligible"]), "districts": districts, "stations": rows}

    @r.get("/metrics")
    async def metrics(demo_mode: bool = False, c: dict = Depends(need("view_map"))):
        st = L.get_lstm_status(demo_mode=demo_mode)
        if not st.get("trained"):
            return {"available": False, "demo_mode": demo_mode, "reason": st.get("message")}
        loaded = L.load_lstm_bundle(demo_mode=demo_mode)
        meta = loaded[1]["meta"] if loaded else {}
        return {
            "available": True,
            "demo_mode": demo_mode,
            "provenance": meta.get("provenance"),
            "trained_at": meta.get("trained_at"),
            "architecture": meta.get("architecture"),
            "n_train_sequences": meta.get("n_train_sequences"),
            "n_val_sequences": meta.get("n_val_sequences"),
            "n_test_sequences": meta.get("n_test_sequences"),
            "best_val_rmse_m": meta.get("best_val_rmse_m"),
            "conformal_90_halfwidth_m": meta.get("conformal_90_halfwidth_m"),
            "metrics": meta.get("metrics"),
            "training_curve": meta.get("training_curve"),
        }

    @r.post("/train")
    async def train(req: LstmTrainRequest, c: dict = Depends(claims)):
        _require_train_perm(c)
        try:
            if req.demo_mode:
                meta = L.train_lstm(
                    conn=None,
                    demo_mode=True,
                    epochs=req.epochs,
                    hidden_size=req.hidden_size,
                    num_layers=req.num_layers,
                    dropout=req.dropout,
                    seq_len=req.seq_len,
                    horizon_days=req.horizon_days,
                )
            else:
                meta = await _db(
                    lambda cn: L.train_lstm(
                        cn,
                        station_ids=req.station_ids,
                        demo_mode=False,
                        epochs=req.epochs,
                        hidden_size=req.hidden_size,
                        num_layers=req.num_layers,
                        dropout=req.dropout,
                        seq_len=req.seq_len,
                        horizon_days=req.horizon_days,
                    )
                )
            return {"ok": True, "meta": meta}
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc

    @r.get("/predict")
    async def predict(
        station_id: str,
        horizon_days: int = 30,
        demo_mode: bool = False,
        c: dict = Depends(need("view_map")),
    ):
        if horizon_days < 1 or horizon_days > 90:
            raise HTTPException(422, "horizon_days must be in [1, 90]")
        if demo_mode:
            return L.predict_station_lstm(None, "DEMO_SYNTH_01", horizon_days=horizon_days, demo_mode=True)
        return await _db(lambda cn: L.predict_station_lstm(cn, station_id, horizon_days=horizon_days, demo_mode=False))

    @r.get("/history")
    async def history(
        station_id: str,
        demo_mode: bool = False,
        c: dict = Depends(need("view_map")),
    ):
        loaded = L.load_lstm_bundle(demo_mode=demo_mode)
        if loaded is None:
            return {"available": False, "station_id": station_id, "rows": []}
        _, bundle = loaded
        key = "DEMO_SYNTH_01" if demo_mode else station_id
        rows = bundle.get("test_comparison", {}).get(key, [])
        return {
            "available": len(rows) > 0,
            "station_id": key,
            "demo_mode": demo_mode,
            "provenance": "simulated" if demo_mode else "measured",
            "rows": rows,
        }

    return r
