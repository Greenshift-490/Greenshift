"""Tests for scheduler signals built from historical actual data."""

from datetime import timedelta

import pandas as pd
import pytest

from greenshift.carbon.historical import perfect_foresight, persistence
from greenshift.scheduling import CarbonAwareScheduler
from greenshift.workload.jobs import Job

START = pd.Timestamp("2020-06-15T08:00Z")
HOURS = pd.date_range(START, periods=72, freq="h")  # three days
H = timedelta(hours=1)
NAME = "lwa_avg_lifecycle_co2e_g_per_kwh"


def actual(values=None):
    values = list(range(72)) if values is None else values
    return pd.Series([float(v) for v in values], index=HOURS, name=NAME)


# --- Perfect foresight ------------------------------------------------------------

def test_perfect_foresight_is_the_actual_values_under_an_honest_name():
    signal = perfect_foresight(actual())
    assert signal.tolist() == actual().tolist()
    assert signal.index.equals(HOURS)
    assert signal.name == f"perfect_foresight_of_{NAME}"


# --- Persistence ------------------------------------------------------------------

def test_persistence_forecasts_each_hour_with_the_same_hour_yesterday():
    signal = persistence(actual())
    assert signal.name == f"persistence_24h_of_{NAME}"
    assert signal.index.equals(HOURS)
    assert signal.iloc[24] == 0.0    # day 2, first hour <- day 1, first hour
    assert signal.iloc[71] == 47.0   # last hour <- 24 hours before it


def test_first_day_has_no_forecast_instead_of_a_guess():
    signal = persistence(actual())
    assert signal.iloc[:24].isna().all()
    assert signal.iloc[24:].notna().all()


def test_persistence_cannot_see_today():
    # Change everything from day 2 onwards. The forecast for day 2 must not move,
    # because it is built from day 1 only.
    before = persistence(actual())
    changed = actual([v if i < 24 else 999 for i, v in enumerate(range(72))])
    after = persistence(changed)
    assert after.iloc[24:48].tolist() == before.iloc[24:48].tolist()


def test_a_gap_in_the_data_becomes_a_gap_in_the_forecast_a_day_later():
    values = actual()
    values.iloc[5] = float("nan")
    signal = persistence(values)
    assert pd.isna(signal.iloc[29])
    assert signal.iloc[28] == 4.0 and signal.iloc[30] == 6.0


def test_other_lags_are_named_for_what_they_are():
    signal = persistence(actual(), lag_hours=48)
    assert signal.name == f"persistence_48h_of_{NAME}"
    assert signal.iloc[48] == 0.0
    assert signal.iloc[:48].isna().all()


def test_lag_must_be_positive():
    with pytest.raises(ValueError, match="lag_hours"):
        persistence(actual(), lag_hours=0)


# --- Input checks -----------------------------------------------------------------

def test_unnamed_series_is_rejected():
    with pytest.raises(ValueError, match="named"):
        perfect_foresight(pd.Series([1.0], index=HOURS[:1]))


def test_series_without_a_time_zone_is_rejected():
    naive = pd.Series([1.0, 2.0], index=pd.date_range("2020-06-15", periods=2, freq="h"),
                      name=NAME)
    with pytest.raises(ValueError, match="timezone-aware"):
        persistence(naive)


def test_series_that_is_not_hourly_is_rejected():
    five_minute = pd.Series([1.0, 2.0], index=pd.date_range(START, periods=2, freq="5min"),
                            name=NAME)
    with pytest.raises(ValueError, match="whole hours"):
        perfect_foresight(five_minute)


# --- With the existing scheduler --------------------------------------------------

def test_scheduler_given_persistence_follows_yesterday_not_today():
    # Day 1: hour 3 is the clean one. Day 2: hour 5 is the clean one.
    values = [100.0] * 72
    values[3], values[24 + 5] = 10.0, 10.0
    data = actual(values)
    arrival = (START + 24 * H).to_pydatetime()            # start of day 2
    job = Job("j", arrival, 1, arrival + 9 * H, 10.0, True)  # 1 hour long, 8 hours of slack

    [with_foresight] = CarbonAwareScheduler().schedule([job], perfect_foresight(data))
    [with_persistence] = CarbonAwareScheduler().schedule([job], persistence(data))
    assert with_foresight.start_utc == arrival + 5 * H    # today's truly clean hour
    assert with_persistence.start_utc == arrival + 3 * H  # yesterday's clean hour
