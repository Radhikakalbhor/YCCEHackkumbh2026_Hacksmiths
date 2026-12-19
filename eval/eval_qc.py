"""QC discriminator evaluation: unseen seeds with train fault types, and held-out fault types + magnitudes."""
from __future__ import annotations

import json

import numpy as np
import pandas as pd

from backend import config
from backend.qc import faults
from backend.qc.faults import CLASSES
from backend.qc.pipeline import get_discriminator
from backend.qc.train import training_set


def evaluate(disc, types, regime, seeds, **kw) -> dict:
    from sklearn.metrics import classification_report, confusion_matrix, f1_score
    from backend.qc.discriminator import C
    from backend.qc.features import CONF_FEATURES, PROV_FEATURES

    k = disc.k
    P, Cf, L, T, J = training_set(seeds, k, regime=regime, types=types, with_inj=True, **kw)
    ok = Cf["p_dev"].notna() | (L != "NORMAL")             # positions with a full confirmation window
    P_ok, Cf_ok = P[ok].reset_index(drop=True), Cf[ok].reset_index(drop=True)
    L_ok, T_ok, J_ok = L[ok].reset_index(drop=True), T[ok].reset_index(drop=True), J[ok].reset_index(drop=True)
    pred = disc.classify(P_ok, Cf_ok, explain=False)
    # classify() treats the last k rows of the frame as provisional; score confirmed decisions only
    m = ~pred["provisional"].to_numpy()
    y_true, y_pred = L_ok.to_numpy()[m], pred["label"].to_numpy()[m]
    ft = T_ok.to_numpy()[m]
    inj = J_ok.to_numpy()[m]
    # Fault-to-depletion audit across stages: (1) prov_raw, (2) conf_raw (after k-confirm, before gates),
    # (3) conf_gated (after k-confirm + corroboration & physical gates)
    fault_classes = ["SENSOR_SPIKE", "SENSOR_FLATLINE", "SENSOR_DRIFT", "GAP"]
    fault_mask = np.isin(y_true, fault_classes)
    n_faults = int(fault_mask.sum())
    td = C["TRUE_DEPLETION"]
    prov_raw = disc.prov_model.predict_proba(P_ok.iloc[np.flatnonzero(m)][PROV_FEATURES]).argmax(1) == td
    conf_raw = disc.conf_model.predict_proba(Cf_ok.iloc[np.flatnonzero(m)][CONF_FEATURES]).argmax(1) == td
    conf_gated = y_pred == "TRUE_DEPLETION"

    def _stage_stats(mask_arr: np.ndarray) -> dict:
        n_bad = int(mask_arr[fault_mask].sum())
        by_cls = {fc: int(mask_arr[y_true == fc].sum()) for fc in fault_classes}
        return {"faults_as_true_depletion": n_bad, "total_faults": n_faults,
                "rate": round(n_bad / max(n_faults, 1), 6), "by_class": by_cls}

    per_type = {}
    for t in sorted(set(ft) - {""}):
        sel = ft == t
        per_type[t] = round(float((y_pred[sel] == faults.TYPE_TO_CLASS[t]).mean()), 4)
    # detectable subset: sensor-fault readings whose injected offset is >= 0.1 m (above sensor noise);
    # gaps, flatlines and depletion are always kept
    det = (np.isin(y_true, ["NORMAL", "GAP", "TRUE_DEPLETION", "SENSOR_FLATLINE"])) | (np.nan_to_num(inj, nan=np.inf) >= 0.1)
    det_recall = {c: round(float((y_pred[det & (y_true == c)] == c).mean()), 4)
                  for c in CLASSES if (det & (y_true == c)).any()}
    return {
        "macro_f1": round(float(f1_score(y_true, y_pred, labels=CLASSES, average="macro", zero_division=0)), 4),
        "per_class": classification_report(y_true, y_pred, labels=CLASSES, output_dict=True, zero_division=0),
        "recall_by_fault_type": per_type,
        "recall_detectable": det_recall,
        "confusion": {"labels": CLASSES, "matrix": confusion_matrix(y_true, y_pred, labels=CLASSES).tolist()},
        "fault_to_depletion_audit": {
            "before_confirmation_and_gates": _stage_stats(prov_raw),
            "after_confirmation_before_gates": _stage_stats(conf_raw),
            "after_confirmation_and_gates": _stage_stats(conf_gated),
        },
        "n": int(m.sum()),
    }


def main() -> dict:
    disc = get_discriminator()
    rep = {
        "seen_types_unseen_series": evaluate(disc, faults.TRAIN_TYPES, "train", [901, 902], n_regions=4, days=300),
        "heldout_types_and_magnitudes": evaluate(disc, faults.HELDOUT_TYPES + ["gap"], "heldout", [903, 904],
                                                 n_regions=4, days=300),
    }
    out = config.ROOT / "eval" / "qc_report.json"
    out.write_text(json.dumps(rep, indent=2))
    for name, r in rep.items():
        print(f"{name}: macro_f1={r['macro_f1']} n={r['n']} by_type={r['recall_by_fault_type']}")
    return rep


if __name__ == "__main__":
    main()
