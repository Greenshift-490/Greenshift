"""Tests for the historical backtest command.

They use a small made-up hourly table in the format ``greenshift.data.lwa`` writes, so
no test needs the real dataset or internet access.
"""

import json
from datetime import date, timedelta

import pandas as pd
import pytest

from greenshift.data.lwa import (
    NATIVE_METRIC,
    SCORING_METRIC,
    intensity_g_per_kwh,
    load_hourly,
)
from greenshift.data.oasis import pacific_day_range
from greenshift.simulation import backtest
from greenshift.simulation.backtest import (
    longest_lookahead_hours,
    monthly_breakdown,
    run_backtest,
)
from greenshift.workload.jobs import Job, generate_jobs

FORESIGHT = f"perfect_foresight_of_{NATIVE_METRIC}"
PERSISTENCE = f"persistence_24h_of_{NATIVE_METRIC}"
H = timedelta(hours=1)


def clean_at_midday(local_time):
    """A repeating day: 200 g/kWh from 10:00 to 14:59 Pacific time, 330 otherwise."""
    return 200.0 if 10 <= local_time.hour <= 14 else 330.0


def hourly_table(tmp_path, first_day=date(2020, 6, 13), days=6, value=clean_at_midday):
    """An hourly table like ``greenshift.data.lwa`` writes, covering whole Pacific days."""
    start, end = pacific_day_range(first_day, days)
    hours = pd.date_range(start, end, freq="h", inclusive="left")
    table = pd.DataFrame({
        "interval_start_utc": hours,
        "interval_end_utc": hours + pd.Timedelta(hours=1),
        NATIVE_METRIC: [value(t) for t in hours.tz_convert("America/Los_Angeles")],
        "samples": 12,
        "source": "test-data",
    })
    path = tmp_path / "lwa_cal_hourly.csv"
    table.to_csv(path, index=False)
    return path


def run_main(tmp_path, data, *extra):
    out_dir = tmp_path / "runs"
    backtest.main(["--data", str(data), "--out-dir", str(out_dir), *extra])
    [run_dir] = out_dir.iterdir()
    return run_dir


# --- The command ------------------------------------------------------------------

def test_main_saves_everything_needed_to_audit_the_run(tmp_path):
    run_dir = run_main(tmp_path, hourly_table(tmp_path),
                       "--day", "2020-06-15", "--days", "2", "--jobs-per-day", "20")
    assert run_dir.name.endswith("_backtest_seed42")
    assert sorted(p.name for p in run_dir.iterdir()) == [
        "jobs.csv", "monthly.csv", "per_job.csv", "settings.json", "signals_used.csv",
        "summary.csv"]

    settings = json.loads((run_dir / "settings.json").read_text())
    assert settings["day"] == "2020-06-15"
    assert settings["forecast_signals"] == [FORESIGHT, PERSISTENCE]
    assert settings["actual_metric"] == SCORING_METRIC
    assert settings["data_source"] == ["test-data"]
    assert len(pd.read_csv(run_dir / "jobs.csv")) == 40


def test_summary_compares_immediate_execution_with_carbon_aware_for_each_signal(tmp_path):
    run_dir = run_main(tmp_path, hourly_table(tmp_path),
                       "--day", "2020-06-15", "--days", "2", "--jobs-per-day", "30")
    summary = pd.read_csv(run_dir / "summary.csv")
    assert summary[["forecast_signal", "scheduler"]].values.tolist() == [
        [FORESIGHT, "fifo"], [FORESIGHT, "carbon_aware"],
        [PERSISTENCE, "fifo"], [PERSISTENCE, "carbon_aware"]]
    assert (summary["metric"] == SCORING_METRIC).all()
    assert (summary["deadline_misses"] == 0).all()
    assert (summary["jobs_unscored"] == 0).all()

    fifo = summary[summary["scheduler"] == "fifo"]
    aware = summary[summary["scheduler"] == "carbon_aware"]
    assert (fifo["avg_delay_hours"] == 0).all()               # immediate execution
    assert fifo["emissions_kg"].nunique() == 1                # same baseline both times
    assert (aware["reduction_vs_baseline_pct"] > 0).all()     # midday is cleaner


def test_when_every_day_is_the_same_persistence_matches_perfect_foresight(tmp_path):
    run_dir = run_main(tmp_path, hourly_table(tmp_path),
                       "--day", "2020-06-15", "--days", "3", "--jobs-per-day", "30")
    aware = pd.read_csv(run_dir / "summary.csv").query("scheduler == 'carbon_aware'")
    by_signal = aware.set_index("forecast_signal")["emissions_kg"]
    assert by_signal[PERSISTENCE] == pytest.approx(by_signal[FORESIGHT])


def test_first_day_of_the_window_is_forecast_from_the_day_before_it(tmp_path):
    # The table starts on June 13; the window starts on June 15.
    run_dir = run_main(tmp_path, hourly_table(tmp_path), "--day", "2020-06-15")
    signals = pd.read_csv(run_dir / "signals_used.csv")
    assert len(signals) == 24
    assert signals[PERSISTENCE].notna().all()


def test_flat_intensity_means_nothing_to_gain_and_emissions_are_energy_times_intensity(tmp_path):
    data = hourly_table(tmp_path, value=lambda local_time: 300.0)
    run_dir = run_main(tmp_path, data, "--day", "2020-06-15", "--jobs-per-day", "25")
    summary = pd.read_csv(run_dir / "summary.csv")
    # 300 g/kWh = 0.3 kg/kWh
    assert summary["emissions_kg"].tolist() == pytest.approx((summary["energy_kwh"] * 0.3).tolist())
    assert summary["reduction_vs_baseline_pct"].tolist() == pytest.approx([0, 0, 0, 0])
    assert (summary["avg_delay_hours"] == 0).all()  # ties keep the earliest start


def test_window_outside_the_data_is_rejected(tmp_path):
    with pytest.raises(SystemExit, match="not fully inside"):
        backtest.main(["--data", str(hourly_table(tmp_path)), "--day", "2026-10-01",
                       "--out-dir", str(tmp_path / "runs")])


# --- Honest forecasts -------------------------------------------------------------

def test_jobs_that_look_further_ahead_than_the_forecast_reaches_are_rejected(tmp_path):
    actual = intensity_g_per_kwh(load_hourly(hourly_table(tmp_path)))
    start, end = pacific_day_range(date(2020, 6, 15), 3)
    far_sighted = Job("j", start, 2, start + 32 * H, 10.0, True)  # 30 hours of slack
    assert longest_lookahead_hours([far_sighted]) == 32
    with pytest.raises(ValueError, match="persistence"):
        run_backtest([far_sighted], actual, start, end)


def test_default_jobs_stay_within_reach_of_the_forecast():
    start, end = pacific_day_range(date(2020, 6, 15), 30)
    jobs = generate_jobs(2000, start, end, seed=3, flexible_share=1.0)
    assert longest_lookahead_hours(jobs) <= backtest.PERSISTENCE_LAG_HOURS


def test_a_wrong_persistence_forecast_is_measured_honestly(tmp_path):
    # Noon is the cleanest hour up to June 15, then the dirtiest hour on June 16.
    # A scheduler trusting "same as yesterday" on June 16 moves the job INTO the dirty
    # hour, and the result has to show that as worse than immediate execution.
    def value(local_time):
        if local_time.hour != 12:
            return 300.0
        return 100.0 if local_time.day <= 15 else 500.0

    actual = intensity_g_per_kwh(load_hourly(hourly_table(tmp_path, value=value)))
    start, end = pacific_day_range(date(2020, 6, 16), 1)
    job = Job("j", start + 6 * H, 1, start + 14 * H, 10.0, True)  # arrives 06:00, 7 h slack
    _, summary, _ = run_backtest([job], actual, start, end)
    aware = summary[summary["scheduler"] == "carbon_aware"].set_index("forecast_signal")

    assert aware.loc[FORESIGHT, "avg_delay_hours"] == 0    # knows noon is dirty: runs now
    assert aware.loc[FORESIGHT, "reduction_vs_baseline_pct"] == pytest.approx(0)
    assert aware.loc[PERSISTENCE, "avg_delay_hours"] == 6  # waited for yesterday's clean noon
    # Immediate: 10 kW at 300 g/kWh = 3 kg. Delayed: 10 kW at 500 g/kWh = 5 kg.
    assert aware.loc[PERSISTENCE, "emissions_kg"] == pytest.approx(5.0)
    assert aware.loc[PERSISTENCE, "reduction_vs_baseline_pct"] == pytest.approx(-66.67, abs=0.01)


# --- Monthly breakdown ------------------------------------------------------------

def test_monthly_breakdown_adds_up_to_the_summary(tmp_path):
    data = hourly_table(tmp_path, first_day=date(2020, 6, 27), days=8)  # June 27 to July 4
    run_dir = run_main(tmp_path, data, "--day", "2020-06-29", "--days", "4",
                       "--jobs-per-day", "30")
    monthly = pd.read_csv(run_dir / "monthly.csv")
    summary = pd.read_csv(run_dir / "summary.csv")

    assert sorted(monthly["month"].unique()) == ["2020-06", "2020-07"]
    keys = ["forecast_signal", "scheduler"]
    totals = monthly.groupby(keys)[["emissions_kg", "jobs_compared"]].sum()
    expected = summary.set_index(keys)[["emissions_kg", "jobs_compared"]]
    pd.testing.assert_frame_equal(totals.sort_index(), expected.sort_index(),
                                  check_dtype=False)
    assert (monthly[monthly["scheduler"] == "fifo"]["reduction_vs_baseline_pct"] == 0).all()


def test_monthly_breakdown_groups_jobs_by_arrival_month_in_pacific_time(tmp_path):
    actual = intensity_g_per_kwh(load_hourly(hourly_table(tmp_path, date(2020, 6, 27), 8)))
    start, end = pacific_day_range(date(2020, 6, 30), 2)
    # Arrives 23:00 Pacific on June 30, which is already July 1 in UTC.
    late_june = Job("j", start + 23 * H, 1, start + 24 * H, 10.0, False)
    per_job, _, _ = run_backtest([late_june], actual, start, end)
    assert monthly_breakdown(per_job, [late_june])["month"].unique().tolist() == ["2020-06"]
