"""Scheduler signals built from a HISTORICAL record of actual carbon intensity.

A historical dataset such as Let's Wait Awhile (``greenshift/data/lwa.py``) only contains
what actually happened. It has no forecasts in it. GreenShift's rule is that a scheduler
may only see forecasts, so this module makes the choice explicit. Each function turns the
actual series into something a scheduler is allowed to see, and names it for what it is:

* ``perfect_foresight``: the scheduler sees the actual values, as if its forecast were
  never wrong. No real scheduler can do that. Use it as an UPPER BOUND: the most this
  scheduling algorithm could save on this data.
* ``persistence``: "this hour will look like the same hour yesterday". The forecast for
  an hour is the actual value from 24 hours earlier, which was already known when the
  job arrived. Simple, but honest: nothing from the future is used.

Whichever signal the scheduler saw, schedules are still scored against the actual series
(GS-34). Comparing the two results shows how much the savings depend on forecast quality.
"""

from __future__ import annotations

import pandas as pd


def perfect_foresight(actual: pd.Series) -> pd.Series:
    """The actual values, relabelled so results can't hide that the future was known."""
    _require_named_hourly_utc(actual)
    return actual.rename(f"perfect_foresight_of_{actual.name}")


def persistence(actual: pd.Series, lag_hours: int = 24) -> pd.Series:
    """Forecast each hour with the actual value from ``lag_hours`` earlier.

    Hours with no value ``lag_hours`` earlier (the first day of the data, or the day
    after a gap) stay NaN. The scheduler treats NaN as unknown and won't choose it.

    The forecast is only honest for jobs that are decided less than ``lag_hours`` before
    they finish; ``simulation.backtest`` checks that.
    """
    _require_named_hourly_utc(actual)
    if lag_hours < 1:
        raise ValueError("lag_hours must be at least 1")
    # After the shift, the value measured at 09:00 yesterday sits at 09:00 today.
    yesterday = actual.shift(freq=pd.Timedelta(hours=lag_hours))
    return yesterday.reindex(actual.index).rename(f"persistence_{lag_hours}h_of_{actual.name}")


def _require_named_hourly_utc(series: pd.Series) -> None:
    if not series.name:
        raise ValueError("series must be named, e.g. 'lwa_avg_lifecycle_co2e_g_per_kwh'")
    index = series.index
    if not isinstance(index, pd.DatetimeIndex) or index.tz is None:
        raise ValueError("series must be indexed by timezone-aware hourly timestamps")
    if not index.is_unique:
        raise ValueError("series has repeated hours")
    if ((index.minute != 0) | (index.second != 0)).any():
        raise ValueError("series must be on whole hours")
