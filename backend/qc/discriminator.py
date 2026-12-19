"""Fault vs depletion discriminator (§3.2): gradient-boosted classifier on evidence features + hard rule gates +
k-reading confirmation window. Output per reading: label, confidence, provisional, escalate, why.
"""
from __future__ import annotations

from dataclasses import dataclass, field

import numpy as np
import pandas as pd

from backend import config
from backend.qc.faults import CLASSES
from backend.qc.features import CONF_FEATURES, PROV_FEATURES

C = {c: i for i, c in enumerate(CLASSES)}
FAULTS = ["SENSOR_SPIKE", "SENSOR_FLATLINE", "SENSOR_DRIFT"]


def _xgb(seed: int):
    from xgboost import XGBClassifier

    return XGBClassifier(n_estimators=350, max_depth=6, learning_rate=0.08, subsample=0.8, colsample_bytree=0.8,
                         tree_method="hist", objective="multi:softprob", num_class=len(CLASSES),
                         random_state=seed, n_jobs=0)


@dataclass
class Discriminator:
    k: int = config.CONFIRM_K
    prov_model: object = None
    conf_model: object = None
    meta: dict = field(default_factory=dict)

    # ---------------- training ----------------
    def fit(self, prov_X: pd.DataFrame, conf_X: pd.DataFrame, labels: pd.Series, seed: int = 0) -> "Discriminator":
        y = labels.map(C).to_numpy()
        freq = np.bincount(y, minlength=len(CLASSES)).astype(float)
        w = (len(y) / (len(CLASSES) * np.maximum(freq, 1)))[y]
        self.prov_model = _xgb(seed).fit(prov_X[PROV_FEATURES], y, sample_weight=w)
        ok = conf_X["p_dev"].notna() | (labels != "NORMAL").to_numpy()
        self.conf_model = _xgb(seed).fit(conf_X.loc[ok, CONF_FEATURES], y[ok.to_numpy()], sample_weight=w[ok.to_numpy()])
        self.meta["class_counts"] = dict(zip(CLASSES, freq.astype(int).tolist()))
        return self

    def save(self, path=None) -> None:
        import joblib

        path = path or config.MODELS_DIR / "discriminator.joblib"
        path.parent.mkdir(parents=True, exist_ok=True)
        joblib.dump(self, path)

    @staticmethod
    def load(path=None) -> "Discriminator":
        import joblib

        return joblib.load(path or config.MODELS_DIR / "discriminator.joblib")

    # ---------------- inference ----------------
    @staticmethod
    def gates(P: np.ndarray, X: pd.DataFrame, confirmed: bool) -> tuple[np.ndarray, list[list[str]]]:
        """Hard physical/rule gates on top of model probabilities. Returns adjusted probs + gate reasons."""
        P = P.copy()
        reasons: list[list[str]] = [[] for _ in range(len(P))]

        def force(mask, cls, why):
            for i in np.flatnonzero(mask):
                P[i] = 0.0
                P[i, C[cls]] = 1.0
                reasons[i].append(why)

        def forbid(mask, cls, why):
            for i in np.flatnonzero(mask):
                if P[i].argmax() == C[cls]:
                    reasons[i].append(why)
                P[i, C[cls]] = 0.0
                s = P[i].sum()
                P[i] = P[i] / s if s > 0 else np.eye(len(CLASSES))[C["SENSOR_DRIFT"]]

        obs = X["observed"].to_numpy() > 0
        rate = X["rate_ratio"].fillna(0).to_numpy()
        flat = X["flat_days"].fillna(0).to_numpy()
        hard = (X["l1_range"].to_numpy() > 0) | (X["l1_unit_jump"].to_numpy() > 0)
        force(~obs, "GAP", "missing reading at cadence slot")
        # a missing slot is the only valid reason for GAP
        forbid(obs, "GAP", "reading present")
        # implausible physics can never be a real aquifer response
        forbid(obs & ((rate > 1) | hard), "TRUE_DEPLETION", "rate/range implausible for aquifer")
        forbid(obs & ((rate > 1) | hard), "NORMAL", "L1 physical rule violated")
        force(obs & (flat >= 1.0) & (X["log_var_ratio"].fillna(0).to_numpy() < -1), "SENSOR_FLATLINE",
              "zero variance for >= 1 day")
        force(obs & (X["near_flat_days"].fillna(0).to_numpy() >= 1.0)
              & (X["log_var_ratio"].fillna(0).to_numpy() < -1), "SENSOR_FLATLINE",
              "changes <= 4.5 mm (quantisation only) for >= 1 day")
        forbid(obs & (X["near_flat_days"].fillna(0).to_numpy() >= 1.0), "TRUE_DEPLETION",
               "near-flat quantised signal cannot be depletion")
        if confirmed:
            # i..i+k all near-flat and the run already spans >= 1 day by i+k
            run = X["p_near_flat_run"].fillna(0).to_numpy()
            run_days = X["p_near_flat_days"].fillna(0).to_numpy()
            force(obs & (run >= config.CONFIRM_K + 1) & (run_days >= 1.0)
                  & (X["log_var_ratio"].fillna(0).to_numpy() < -0.7),
                  "SENSOR_FLATLINE", "near-flat run covering this reading and the confirmation window")
        # a fault must never become TRUE_DEPLETION without corroboration: neighbors deepening too (when neighbors
        # exist, they must corroborate rather than letting dry-season rain_ok override them), or rainfall deficit
        # when no neighbors are available. Rising slopes and abrupt held steps are also forbidden as depletion.
        s7 = X["slope7"].to_numpy()
        has_nb = X["has_nb"].to_numpy() > 0
        nbs = X["nb_slope7_med"].to_numpy()
        nb_div30 = np.nan_to_num(X["nb_div30"].to_numpy(), nan=0.0)
        nb_ok = has_nb & np.isfinite(nbs) & (np.nan_to_num(nbs) > 0.002) & \
            (np.nan_to_num(nbs) >= 0.25 * np.maximum(np.nan_to_num(s7), 0.002)) & (nb_div30 <= 1.0)
        ra = X["rain_anom"].to_numpy()
        rain_ok = (~has_nb) & (X["has_rain"].to_numpy() > 0) & np.isfinite(ra) & (np.nan_to_num(ra) < -0.2)
        forbid(obs & ~(nb_ok | rain_ok), "TRUE_DEPLETION", "no neighbor or rainfall-deficit corroboration")
        forbid(obs & (np.nan_to_num(s7) <= 0), "TRUE_DEPLETION", "non-deepening 7d slope cannot be depletion")
        # step offset: an abrupt jump that is still held, not reproduced by neighbors -> sensor offset
        hold = X["jump_hold"].to_numpy()
        since = X["since_jump_days"].to_numpy()
        nb_off = np.where(np.nan_to_num(since) <= 7, X["nb_offset7"].to_numpy(), X["nb_offset30"].to_numpy())
        jsz = X["jump_size_m"].to_numpy()
        held = np.isfinite(hold) & (hold >= 0.6) & (hold <= 1.5) & (np.abs(np.nan_to_num(jsz)) >= 0.25)
        forbid(obs & held & (X["step_ratio7"].fillna(0).to_numpy() >= 0.7), "TRUE_DEPLETION",
               "abrupt step jump held (sensor offset, not gradual drawdown)")
        # the station's offset from its neighbors ≈ the jump itself: neighbors did not move with it
        rel = X["rel_level_dev"].to_numpy()
        # level relative to neighbors is displaced in the jump's direction by >= half the jump, and the jump
        # moved the station AWAY from its long-run neighbor relationship (a recovery moves it back)
        j_ = np.nan_to_num(jsz)
        rj, ra = X["rel_jump"].to_numpy(), X["rel_away"].to_numpy()
        uncorroborated = (X["has_nb"].to_numpy() > 0) & np.isfinite(rj) & np.isfinite(ra) & \
            (np.nan_to_num(rj) * np.sign(j_) >= 0.5 * np.abs(j_)) & (np.nan_to_num(ra) >= 0.5 * np.abs(j_))
        step = obs & held & uncorroborated & np.isin(P.argmax(1), [C["NORMAL"], C["TRUE_DEPLETION"]])
        force(step, "SENSOR_DRIFT", "abrupt level shift held without neighbor corroboration (step offset)")
        if confirmed:
            slope = X["p_slope_plaus"].to_numpy()
            revert = X["p_revert"].to_numpy()
            # depletion must persist (not revert) and stay within plausible deepening drawdown rates
            forbid(obs & (np.nan_to_num(revert) > 0.75) & (np.nan_to_num(np.abs(X["dev"].to_numpy())) > 6),
                   "TRUE_DEPLETION", "excursion reverted within k readings")
            forbid(obs & ((np.nan_to_num(slope) < 0) | (np.abs(np.nan_to_num(slope)) > 4)),
                   "TRUE_DEPLETION", "confirmed slope is negative or exceeds plausible drawdown")
        return P, reasons

    def _why(self, model, X: pd.DataFrame, feats: list[str], rows: np.ndarray, cls: np.ndarray) -> list[dict]:
        if len(rows) == 0:
            return []
        import xgboost as xgb

        contrib = model.get_booster().predict(xgb.DMatrix(X.iloc[rows][feats], feature_names=feats),
                                              pred_contribs=True)
        out = []
        for r, (row, c) in enumerate(zip(rows, cls)):
            v = contrib[r, c, :-1]
            top = np.argsort(-np.abs(v))[:6]
            out.append({feats[t]: {"value": None if not np.isfinite(X.iat[row, X.columns.get_loc(feats[t])])
                                   else round(float(X.iat[row, X.columns.get_loc(feats[t])]), 4),
                                   "contribution": round(float(v[t]), 4)} for t in top})
        return out

    def classify(self, prov_X: pd.DataFrame, conf_X: pd.DataFrame, explain: bool = True) -> pd.DataFrame:
        """Rows < n-k get confirmed labels; the last k rows get provisional labels (causal features only)."""
        n = len(prov_X)
        n_conf = max(0, n - self.k)
        out = pd.DataFrame(index=prov_X.index)
        labels = np.empty(n, dtype=object)
        conf = np.zeros(n)
        provisional = np.ones(n, dtype=bool)
        why: list[dict] = [{} for _ in range(n)]
        for part, model, X, feats, confirmed in (
            (slice(0, n_conf), self.conf_model, conf_X, CONF_FEATURES, True),
            (slice(n_conf, n), self.prov_model, prov_X, PROV_FEATURES, False),
        ):
            Xp = X.iloc[part]
            if len(Xp) == 0:
                continue
            P = model.predict_proba(Xp[feats])
            P, reasons = self.gates(P, Xp, confirmed)
            lab = P.argmax(1)
            idx = np.arange(n)[part]
            labels[idx] = np.array(CLASSES, dtype=object)[lab]
            conf[idx] = P.max(1)
            provisional[idx] = not confirmed
            if explain:
                rows = np.flatnonzero(lab != C["NORMAL"])
                ex = self._why(model, Xp, feats, rows, lab[rows])
                for r, e in zip(rows, ex):
                    why[idx[r]] = {"features": e}
                for r, rs in enumerate(reasons):
                    if rs:
                        why[idx[r]].setdefault("gates", rs)
        out["label"] = labels
        out["confidence"] = conf
        out["provisional"] = provisional
        dep = (labels == "TRUE_DEPLETION") & ~provisional
        run = pd.Series(dep).groupby((~pd.Series(dep)).cumsum()).cumsum().to_numpy()
        out["escalate"] = run >= self.k                    # crisis only after k confirmed depletion readings
        out["why"] = why
        return out
