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
    from sklearn.metrics import classification_report, f1_score

    k = disc.k
    P, Cf, L, T = training_set(seeds, k, regime=regime, types=types, **kw)
    ok = Cf["p_dev"].notna() | (L != "NORMAL")             # positions with a full confirmation window
    pred = disc.classify(P[ok].reset_index(drop=True), Cf[ok].reset_index(drop=True), explain=False)
    # classify() treats the last k rows of the frame as provisional; score confirmed decisions only
    m = ~pred["provisional"].to_numpy()
    y_true, y_pred = L[ok].to_numpy()[m], pred["label"].to_numpy()[m]
    ft = T[ok].to_numpy()[m]
    per_type = {}
    for t in sorted(set(ft) - {""}):
        sel = ft == t
        per_type[t] = round(float((y_pred[sel] == faults.TYPE_TO_CLASS[t]).mean()), 4)
    return {
        "macro_f1": round(float(f1_score(y_true, y_pred, labels=CLASSES, average="macro", zero_division=0)), 4),
        "per_class": classification_report(y_true, y_pred, labels=CLASSES, output_dict=True, zero_division=0),
        "recall_by_fault_type": per_type,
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
