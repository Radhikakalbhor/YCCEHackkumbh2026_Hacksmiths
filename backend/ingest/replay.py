"""Replay simulator (§3.1): stream any normalized file in data-time order at `speed` data-seconds per wall-second.

E.g. speed = 6*3600 replays 6 hours of data per second. Works on any frame produced by `mapper.normalize`.
"""
from __future__ import annotations

import asyncio
import time
from typing import AsyncIterator

import pandas as pd


class ReplaySimulator:
    def __init__(self, df: pd.DataFrame, speed: float = 6 * 3600, tick_s: float = 0.1):
        if speed <= 0:
            raise ValueError("speed must be > 0")
        self.df = df.sort_values(["timestamp", "station_id"], kind="stable").reset_index(drop=True)
        self.speed = float(speed)
        self.tick_s = tick_s
        self._stopped = False
        self.emitted = 0

    def stop(self) -> None:
        self._stopped = True

    @property
    def total(self) -> int:
        return len(self.df)

    async def batches(self) -> AsyncIterator[pd.DataFrame]:
        """Yield batches of rows whose data-time has 'arrived' at the current simulated clock."""
        if self.df.empty:
            return
        ts = self.df.timestamp.values.astype("datetime64[ns]").astype("int64")   # unit-agnostic ns clock
        t0_data = ts[0]
        t0_wall = time.monotonic()
        i, n = 0, len(self.df)
        while i < n and not self._stopped:
            sim_now = t0_data + int((time.monotonic() - t0_wall) * self.speed * 1e9)
            j = int(ts.searchsorted(sim_now, side="right"))
            if j > i:
                batch = self.df.iloc[i:j]
                i = j
                self.emitted = i
                yield batch
            else:
                # sleep until the next row is due (bounded by tick)
                due = (ts[i] - sim_now) / 1e9 / self.speed
                await asyncio.sleep(min(max(due, 0.0), self.tick_s))
