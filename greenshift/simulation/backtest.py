"""Backtest: replay a past period from a historical dataset through our schedulers.

    python -m greenshift.data.lwa                                    # once: build the table
    python -m greenshift.simulation.backtest --day 2020-01-01 --days 366

The data is the Let's Wait Awhile California dataset (see greenshift/data/lwa.py and
docs/LWA_DATASET.md). Please cite the paper wherever these results are shown.

Nothing about scheduling is new here. This command only connects existing parts:

    jobs         workload.jobs.generate_jobs            unchanged
    schedulers   FifoScheduler, CarbonAwareScheduler    unchanged
    running      simulation.runner.run_schedulers       unchanged
    scoring      simulation.emissions.compare           unchanged

FIFO starts every job the moment it arrives, so it is the "immediate execution" baseline.

The dataset has no forecasts in it, so the carbon-aware scheduler is run once for each
signal in greenshift/carbon/historical.py:

    perfect foresight   it sees the actual values: an upper bound, not achievable
    persistence (24 h)  it sees yesterday's value for the same hour: achievable

Every run is scored against the same actual values, whatever the scheduler saw.

Each run gets its own folder under data/processed/runs/ with the settings, the jobs, the
signals the scheduler saw, per-job results, the summary and a month-by-month breakdown.
"""

from __future__ import annotations

import argparse
import json
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Sequence

import pandas as pd

from greenshift.carbon.historical import perfect_foresight, persistence
from greenshift.data.lwa import (
    NATIVE_METRIC,
    SCORING_METRIC,
    intensity_g_per_kwh,
    load_hourly,
    to_t_per_mwh,
)
from greenshift.data.oasis import PACIFIC, pacific_day_range
from greenshift.scheduling import CarbonAwareScheduler, FifoScheduler
from greenshift.simulation.emissions import compare
from greenshift.simulation.runner import run_schedulers
from greenshift.workload.jobs import HOUR, Job, generate_jobs, jobs_to_frame

BASELINE = "fifo"
PERSISTENCE_LAG_HOURS = 24


def longest_lookahead_hours(jobs: Sequence[Job]) -> int:
    """How far ahead the scheduler has to look for any job: from arrival to deadline."""
    return max(int((job.deadline_utc - job.arrival_utc) / HOUR) for job in jobs)


def run_backtest(jobs: Sequence[Job], actual_g_per_kwh: pd.Series, start: datetime,
                 end: datetime) -> tuple[pd.DataFrame, pd.DataFrame, pd.DataFrame]:
    """Schedule ``jobs`` under each signal and score against the actual intensity.

    ``actual_g_per_kwh`` is the full hourly series (not cut to the window), so that the
    first day of the window can be forecast from the day before it.
    Returns (per_job, summary, signals_used), the first two with a ``forecast_signal``
    column saying what the carbon-aware scheduler saw.
    """
    if longest_lookahead_hours(jobs) > PERSISTENCE_LAG_HOURS:
        raise ValueError(
            f"A job looks {longest_lookahead_hours(jobs)} hours ahead, but the persistence "
            f"forecast only reaches {PERSISTENCE_LAG_HOURS} hours. Beyond that it would be "
            "using values nobody could have known yet.")

    actual = to_t_per_mwh(actual_g_per_kwh)  # the unit simulation.emissions expects
    signals = [perfect_foresight(actual_g_per_kwh),
               persistence(actual_g_per_kwh, PERSISTENCE_LAG_HOURS)]

    per_job_parts, summary_parts, signals_used = [], [], {}
    for signal in signals:
        forecast = signal[(signal.index >= start) & (signal.index < end)]
        schedules = run_schedulers(jobs, [FifoScheduler(), CarbonAwareScheduler()], forecast)
        per_job, summary = compare(schedules, actual, baseline=BASELINE)
        per_job.insert(0, "forecast_signal", signal.name)
        summary.insert(0, "forecast_signal", signal.name)
        per_job_parts.append(per_job)
        summary_parts.append(summary)
        signals_used[signal.name] = forecast
    return (pd.concat(per_job_parts, ignore_index=True),
            pd.concat(summary_parts, ignore_index=True),
            pd.DataFrame(signals_used).rename_axis("interval_start_utc"))


def monthly_breakdown(per_job: pd.DataFrame, jobs: Sequence[Job]) -> pd.DataFrame:
    """Emissions per calendar month (Pacific time), for each signal and scheduler.

    Jobs are grouped by the month they ARRIVED in, so every month compares the same jobs
    under each scheduler even when a delayed job runs past midnight on the last day.
    As in ``compare``, only jobs scored under every scheduler are counted.
    """
    month_of = {job.job_id: pd.Timestamp(job.arrival_utc).tz_convert(PACIFIC).strftime("%Y-%m")
                for job in jobs}
    df = per_job.assign(month=per_job["job_id"].map(month_of))
    df = df[df.groupby(["forecast_signal", "job_id"])["scored"].transform("all")]

    monthly = (df.groupby(["forecast_signal", "month", "scheduler"], sort=False)
                 .agg(jobs_compared=("job_id", "count"), emissions_kg=("emissions_kg", "sum"))
                 .reset_index())
    baseline = (monthly[monthly["scheduler"] == BASELINE]
                .set_index(["forecast_signal", "month"])["emissions_kg"])
    keys = pd.MultiIndex.from_frame(monthly[["forecast_signal", "month"]])
    monthly["reduction_vs_baseline_pct"] = (
        1 - monthly["emissions_kg"].to_numpy() / baseline.reindex(keys).to_numpy()) * 100
    return monthly.sort_values(["forecast_signal", "month"], kind="stable", ignore_index=True)


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(
        description="Backtest FIFO vs carbon-aware on the Let's Wait Awhile California data.")
    parser.add_argument("--day", required=True, type=date.fromisoformat,
                        help="first Pacific-time day, YYYY-MM-DD (the data covers 2020)")
    parser.add_argument("--days", type=int, default=1)
    parser.add_argument("--data", default="data/processed/lwa_cal_hourly.csv",
                        help="hourly table written by greenshift.data.lwa")
    parser.add_argument("--jobs-per-day", type=int, default=50)
    parser.add_argument("--seed", type=int, default=42)
    parser.add_argument("--flexible-share", type=float, default=0.6)
    parser.add_argument("--out-dir", default="data/processed/runs")
    args = parser.parse_args(argv)

    hourly = load_hourly(args.data)
    actual_g_per_kwh = intensity_g_per_kwh(hourly)
    start, end = pacific_day_range(args.day, args.days)
    first, last = actual_g_per_kwh.index[0], actual_g_per_kwh.index[-1] + pd.Timedelta(hours=1)
    if start < first or end > last:
        raise SystemExit(f"The data covers {first} to {last}. "
                         f"The requested window {start} to {end} is not fully inside it.")

    jobs = generate_jobs(args.jobs_per_day * args.days, start, end, args.seed,
                         args.flexible_share)
    per_job, summary, signals_used = run_backtest(jobs, actual_g_per_kwh, start, end)
    monthly = monthly_breakdown(per_job, jobs)

    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    run_dir = Path(args.out_dir) / f"{stamp}_backtest_seed{args.seed}"
    run_dir.mkdir(parents=True, exist_ok=False)
    (run_dir / "settings.json").write_text(json.dumps(
        {**vars(args), "day": args.day.isoformat(),
         "data_source": sorted(hourly["source"].unique().tolist()),
         "forecast_signals": list(signals_used.columns),
         "actual_metric": SCORING_METRIC, "baseline": BASELINE}, indent=2))
    jobs_to_frame(jobs).to_csv(run_dir / "jobs.csv", index=False)
    signals_used.to_csv(run_dir / "signals_used.csv")
    per_job.to_csv(run_dir / "per_job.csv", index=False)
    summary.to_csv(run_dir / "summary.csv", index=False)
    monthly.to_csv(run_dir / "monthly.csv", index=False)

    short = summary.assign(  # shorter labels for the terminal; the files keep full names
        forecast_signal=summary["forecast_signal"].str.replace(f"_of_{NATIVE_METRIC}", ""))
    columns = ["forecast_signal", "scheduler", "jobs_compared", "emissions_kg",
               "avg_delay_hours", "deadline_misses", "reduction_vs_baseline_pct"]
    print(f"Backtest from {args.day} for {args.days} day(s): {len(jobs)} jobs, seed {args.seed}\n")
    print(short[columns].round(2).to_string(index=False))
    print(f"\nMetric: {SCORING_METRIC} (grid average, life-cycle factors, actual values).")
    print("fifo = immediate execution. perfect_foresight is an upper bound; "
          "persistence_24h is what a simple real forecast achieves.")
    unscored = int(summary["jobs_unscored"].max())
    if unscored:
        print(f"Warning: up to {unscored} job(s) ran during hours without data and were "
              "left out of the comparison.")
    print("Data: Let's Wait Awhile (Wiesner et al., Middleware '21), "
          "https://doi.org/10.1145/3464298.3493399")
    print(f"Saved run to {run_dir}")


if __name__ == "__main__":
    main()
