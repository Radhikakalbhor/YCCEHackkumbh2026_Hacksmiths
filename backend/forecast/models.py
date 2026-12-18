"""The six forecast models (§3.4). All predict the change Δ = depth(t+h) - depth(t) for each horizon.

Scalers / imputers are sklearn objects fit inside fit() on the TRAIN rows passed in — never on dev/test.
"""
from __future__ import annotations

import numpy as np
import pandas as pd
from sklearn.impute import SimpleImputer
from sklearn.pipeline import make_pipeline
from sklearn.preprocessing import StandardScaler


# --------------------------------------------------------------------------- baselines
class Persistence:
    name = "persistence"

    def __init__(self, horizons):
        self.horizons = horizons

    def fit(self, X, Y, **_):
        return self

    def predict(self, X, **_):
        return pd.DataFrame(0.0, index=X.index, columns=list(self.horizons))


class SeasonalMean:
    """Climatology: depth(t+h) = station day-of-year climatology (fit on train)."""
    name = "seasonal_mean"

    def __init__(self, horizons):
        self.horizons = horizons

    def fit(self, X, Y, **_):
        return self

    def predict(self, X, **_):
        out = {}
        for name in self.horizons:
            # clim(t+h) - depth(t) = clim_change - clim_anom ; NaN (unseen station) → persistence
            d = X[f"clim_change_{name}"] - X["clim_anom"]
            out[name] = d.fillna(0.0)
        return pd.DataFrame(out, index=X.index)


# --------------------------------------------------------------------------- tabular ML
class _Tabular:
    def __init__(self, horizons, feats, seed):
        self.horizons, self.feats, self.seed = horizons, feats, seed
        self.models = {}

    def _prep(self):
        return make_pipeline(SimpleImputer(strategy="median", keep_empty_features=True))

    def fit(self, X, Y, **_):
        for name in self.horizons:
            m = Y[name].notna().to_numpy()
            pre = self._prep().fit(X.loc[m, self.feats])                       # TRAIN-only imputer
            est = self._est().fit(pre.transform(X.loc[m, self.feats]), Y.loc[m, name].to_numpy())
            self.models[name] = (pre, est)
        return self

    def predict(self, X, **_):
        return pd.DataFrame({n: est.predict(pre.transform(X[self.feats])) for n, (pre, est) in self.models.items()},
                            index=X.index)


class XGB(_Tabular):
    name = "xgboost"

    def _est(self):
        from xgboost import XGBRegressor
        return XGBRegressor(n_estimators=500, max_depth=6, learning_rate=0.05, subsample=0.8, colsample_bytree=0.8,
                            min_child_weight=5, tree_method="hist", random_state=self.seed, n_jobs=0)


class RF(_Tabular):
    name = "random_forest"

    def _est(self):
        from sklearn.ensemble import RandomForestRegressor
        return RandomForestRegressor(n_estimators=200, min_samples_leaf=5, max_features=0.5, n_jobs=-1,
                                     random_state=self.seed)


# --------------------------------------------------------------------------- GRU (multi-horizon)
import torch


def _torch():
    return torch


class GRUNet(torch.nn.Module):
    """90-day encoder → direct multi-horizon head (one output per horizon)."""

    def __init__(self, n_ch: int, n_static: int, n_out: int, hidden: int = 64):
        super().__init__()
        self.gru = torch.nn.GRU(n_ch, hidden, batch_first=True, num_layers=1)
        self.head = torch.nn.Sequential(torch.nn.Linear(hidden + n_static, 64), torch.nn.ReLU(),
                                        torch.nn.Linear(64, n_out))

    def forward(self, seq, static):
        _, h = self.gru(seq)
        return self.head(torch.cat([h[-1], static], dim=1))


def make_net(n_ch: int, n_static: int, n_out: int, hidden: int = 64):
    return GRUNet(n_ch, n_static, n_out, hidden)


class GRU:
    name = "gru"

    def __init__(self, horizons, static_feats, seed, epochs=12, batch=256, lr=2e-3):
        self.horizons, self.static_feats, self.seed = horizons, static_feats, seed
        self.epochs, self.batch, self.lr = epochs, batch, lr
        self.net = None

    def _static(self, X, extra=None):
        s = X[self.static_feats].to_numpy(dtype=np.float64)
        if extra is not None:
            s = np.column_stack([s, extra])
        return s

    def fit(self, X, Y, seq=None, extra=None, **_):
        torch = _torch()
        torch.manual_seed(self.seed)
        np.random.seed(self.seed)
        names = list(self.horizons)
        tgt = Y[names].to_numpy(dtype=np.float64)
        m = np.isfinite(tgt).all(axis=1)
        S = self._static(X, extra)[m]
        self.static_pre = make_pipeline(SimpleImputer(strategy="median", keep_empty_features=True),
                                        StandardScaler()).fit(S)                    # TRAIN-only
        seq_m = seq[m].astype(np.float64)
        self.seq_mu = seq_m.reshape(-1, seq_m.shape[2]).mean(0)
        self.seq_sd = seq_m.reshape(-1, seq_m.shape[2]).std(0) + 1e-6
        self.y_mu, self.y_sd = tgt[m].mean(0), tgt[m].std(0) + 1e-6
        xs = torch.tensor((seq_m - self.seq_mu) / self.seq_sd, dtype=torch.float32)
        xt = torch.tensor(self.static_pre.transform(S), dtype=torch.float32)
        yt = torch.tensor((tgt[m] - self.y_mu) / self.y_sd, dtype=torch.float32)
        self.net = make_net(xs.shape[2], xt.shape[1], len(names))
        opt = torch.optim.Adam(self.net.parameters(), lr=self.lr)
        g = torch.Generator().manual_seed(self.seed)
        n = len(xs)
        self.net.train()
        for _ in range(self.epochs):
            perm = torch.randperm(n, generator=g)        # minibatch order only; samples are already time-split
            for i in range(0, n, self.batch):
                b = perm[i:i + self.batch]
                opt.zero_grad()
                loss = torch.nn.functional.smooth_l1_loss(self.net(xs[b], xt[b]), yt[b])
                loss.backward()
                opt.step()
        self.net.eval()
        return self

    def tensors(self, X, seq, extra=None):
        torch = _torch()
        xs = torch.tensor((seq.astype(np.float64) - self.seq_mu) / self.seq_sd, dtype=torch.float32)
        xt = torch.tensor(self.static_pre.transform(self._static(X, extra)), dtype=torch.float32)
        return xs, xt

    def predict(self, X, seq=None, extra=None, **_):
        torch = _torch()
        xs, xt = self.tensors(X, seq, extra)
        with torch.no_grad():
            out = self.net(xs, xt).numpy() * self.y_sd + self.y_mu
        return pd.DataFrame(out, index=X.index, columns=list(self.horizons))


# --------------------------------------------------------------------------- hybrid
class Hybrid:
    """XGBoost + GRU residual corrector.

    Train block is split in time: XGB_A fit on the early part, its residuals on the late part (after an embargo
    ≥ the longest horizon) train the GRU corrector — so the corrector learns out-of-sample residuals.
    Final XGB is refit on the whole train block.
    """
    name = "hybrid_xgb_gru"

    def __init__(self, horizons, feats, static_feats, seed, epochs=10):
        self.horizons, self.feats, self.static_feats, self.seed, self.epochs = horizons, feats, static_feats, seed, epochs

    def fit(self, X, Y, seq=None, **_):
        dates = X["date"]
        emb = pd.Timedelta(days=max(self.horizons.values()))
        cut = dates.quantile(0.7)
        a = (dates + emb <= cut).to_numpy()                        # targets of block A end before the cut
        b = (dates >= cut + emb).to_numpy()
        if a.sum() < 200 or b.sum() < 200:
            a = b = np.ones(len(X), dtype=bool)
        xa = XGB(self.horizons, self.feats, self.seed).fit(X[a], Y[a])
        res = Y[b].to_numpy() - xa.predict(X[b]).to_numpy()
        self.corrector = GRU(self.horizons, self.static_feats, self.seed, epochs=self.epochs)
        self.corrector.fit(X[b], pd.DataFrame(res, columns=list(self.horizons), index=X[b].index), seq=seq[b],
                           extra=xa.predict(X[b]).to_numpy())
        self.xgb = XGB(self.horizons, self.feats, self.seed).fit(X, Y)
        return self

    def predict(self, X, seq=None, **_):
        base = self.xgb.predict(X)
        return base + self.corrector.predict(X, seq=seq, extra=base.to_numpy()).to_numpy()
