"""Let's Wait Awhile (LWA): a research dataset of California carbon intensity for 2020.

Source
    https://github.com/dos-group/lets-wait-awhile, file ``data/cal_ci.csv``, from:
    Wiesner, Behnke, Scheinert, Gontarska and Thamsen. "Let's Wait Awhile: How Temporal
    Workload Shifting Can Reduce Carbon Emissions in the Cloud." Middleware '21.
    https://doi.org/10.1145/3464298.3493399
    Cite the paper wherever results from this data are shown. See docs/LWA_DATASET.md.

What the file contains
    Two columns, ``Time`` and ``Carbon Intensity``, one row every 5 minutes from
    2019-12-20 00:00 to 2021-01-10 23:55 (the year 2020 plus about 10 days either side).
    The authors calculated each value from CAISO's generation mix, multiplied by IPCC
    life-cycle emission factors. It is a grid AVERAGE intensity (not marginal) in grams
    of CO2-equivalent per kWh. We reuse their values as they are; nothing is recalculated.

The only changes this module makes
    1. Time. The file's timestamps carry no time zone. Checking them against solar output
       shows they follow a FIXED UTC-8 clock all year: Pacific Standard Time, with no
       daylight saving. So UTC = file time + 8 hours on every row. Reading them as
       ordinary Pacific time (which switches to UTC-7 in summer) would move March to
       November by one hour.
    2. Resolution. GreenShift schedules in whole hours, so each UTC hour gets the mean of
       its twelve 5-minute values. For a job drawing constant power over whole hours this
       gives exactly the same emissions as adding up the 5-minute values. An hour only
       gets a value if all twelve readings are present; otherwise it stays empty.
    3. Units. The saved table keeps the original g/kWh. ``to_t_per_mwh`` divides by 1000
       for the emissions calculation (GS-34), which expects tonnes per MWh:
       1 g/kWh = 1 kg/MWh = 0.001 t/MWh.

This is ACTUAL data for a past year. It contains no forecasts, so what a scheduler may
see is decided separately in ``greenshift/carbon/historical.py``.
"""

from __future__ import annotations

import argparse
import hashlib
from pathlib import Path

import pandas as pd
import requests

# --- Where the data comes from ----------------------------------------------------
# Pinned to one commit and checked against a SHA-256 fingerprint, so everyone on the
# team works with byte-for-byte the same file.
SOURCE_REPO = "dos-group/lets-wait-awhile"
SOURCE_COMMIT = "5e0d1553f5858337ac33ed30f6cf683cc5365116"
SOURCE_FILE = "data/cal_ci.csv"
SOURCE_SHA256 = "7a9e752dcef7f784fbfa23297ba7402ef58239a6af09552029e9b94def09d332"
SOURCE_URL = f"https://raw.githubusercontent.com/{SOURCE_REPO}/{SOURCE_COMMIT}/{SOURCE_FILE}"
SOURCE_LABEL = f"{SOURCE_REPO}@{SOURCE_COMMIT[:7]}:{SOURCE_FILE}"

# --- What the numbers are ---------------------------------------------------------
NATIVE_METRIC = "lwa_avg_lifecycle_co2e_g_per_kwh"    # as published
SCORING_METRIC = "lwa_avg_lifecycle_co2e_t_per_mwh"   # same values / 1000, for GS-34
G_PER_KWH_IN_ONE_T_PER_MWH = 1000

FILE_COLUMNS = ["Time", "Carbon Intensity"]
FILE_CLOCK_BEHIND_UTC = pd.Timedelta(hours=8)  # fixed all year; see the module docstring
SAMPLES_PER_HOUR = 12                          # 5-minute data


# --- Download ---------------------------------------------------------------------

def sha256_of(path: Path | str) -> str:
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def verify_checksum(path: Path | str) -> None:
    """Raise if ``path`` is not exactly the pinned ``cal_ci.csv``."""
    actual = sha256_of(path)
    if actual != SOURCE_SHA256:
        raise ValueError(
            f"{path} is not the pinned Let's Wait Awhile file.\n"
            f"  expected SHA-256 {SOURCE_SHA256}\n"
            f"  got              {actual}\n"
            "If this copy came from a git checkout on Windows, git may have changed its "
            "line endings. Run this command without --csv to download the original.")


def download_lwa_csv(out_dir: Path | str = "data/raw/lwa",
                     session: requests.Session | None = None,
                     timeout: float = 60) -> Path:
    """Download the pinned ``cal_ci.csv`` (about 4 MB) and check its fingerprint.

    The pinned file never changes, so a copy that is already there and passes the check
    is reused instead of downloaded again.
    """
    path = Path(out_dir) / f"cal_ci_{SOURCE_COMMIT[:7]}.csv"
    if path.exists() and sha256_of(path) == SOURCE_SHA256:
        return path

    session = session or requests.Session()
    response = session.get(SOURCE_URL, timeout=timeout)
    if response.status_code != 200:
        raise RuntimeError(f"HTTP {response.status_code} for {SOURCE_URL}")
    # Bytes, not text: saving text on Windows would rewrite line endings and change
    # the fingerprint.
    content = response.content
    actual = hashlib.sha256(content).hexdigest()
    if actual != SOURCE_SHA256:
        raise RuntimeError(f"Downloaded file does not match the pinned fingerprint "
                           f"(got {actual}). Nothing was saved.")

    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(content)
    return path


# --- Parsing ----------------------------------------------------------------------

def parse_lwa_csv(path: Path | str) -> pd.DataFrame:
    """Read ``cal_ci.csv`` and attach UTC timestamps. Values are not changed.

    Returns one row per 5-minute reading: ``timestamp_utc`` and the intensity in g/kWh.
    """
    df = pd.read_csv(path)
    if list(df.columns) != FILE_COLUMNS:
        raise ValueError(f"{path}: expected columns {FILE_COLUMNS}, got {list(df.columns)}")

    file_time = pd.to_datetime(df["Time"], format="%Y-%m-%d %H:%M:%S")
    if file_time.duplicated().any():
        raise ValueError(f"{path}: repeated times "
                         f"{file_time[file_time.duplicated()].astype(str).tolist()[:3]}")
    if not file_time.is_monotonic_increasing:
        raise ValueError(f"{path}: times are not in order")
    off_grid = file_time[(file_time.dt.minute % 5 != 0) | (file_time.dt.second != 0)]
    if not off_grid.empty:
        raise ValueError(f"{path}: times not on the 5-minute grid, e.g. {off_grid.iloc[0]}")

    # Fixed offset on purpose. Do NOT localize these as "America/Los_Angeles": the file
    # does not follow daylight saving (and pandas would stop at 2020-03-08 02:00, a time
    # that never existed on Pacific clocks but does exist in this file).
    timestamp_utc = (file_time + FILE_CLOCK_BEHIND_UTC).dt.tz_localize("UTC")
    return pd.DataFrame({
        "timestamp_utc": timestamp_utc,
        NATIVE_METRIC: pd.to_numeric(df["Carbon Intensity"], errors="coerce"),
    })


def hourly_intensity(readings: pd.DataFrame,
                     min_samples: int = SAMPLES_PER_HOUR) -> pd.DataFrame:
    """Average the 5-minute readings into one row per UTC hour.

    An hour gets a value only if it has at least ``min_samples`` readings; otherwise it
    is NaN and shows up as a gap. Hours missing from the file entirely are added as gaps
    too, so they can't go unnoticed.
    """
    hour = readings["timestamp_utc"].dt.floor("h")
    by_hour = readings[NATIVE_METRIC].groupby(hour).agg(["mean", "count"])

    full_range = pd.date_range(by_hour.index.min(), by_hour.index.max(), freq="h")
    by_hour = by_hour.reindex(full_range)
    complete = by_hour["count"] >= min_samples
    return pd.DataFrame({
        "interval_start_utc": full_range,
        "interval_end_utc": full_range + pd.Timedelta(hours=1),
        NATIVE_METRIC: by_hour["mean"].where(complete).to_numpy(),
        "samples": by_hour["count"].fillna(0).astype(int).to_numpy(),
        "source": SOURCE_LABEL,
    })


# --- Using the hourly table -------------------------------------------------------

def load_hourly(path: Path | str) -> pd.DataFrame:
    """Read the table written by ``main``, restoring UTC timestamps."""
    df = pd.read_csv(path)
    for column in ("interval_start_utc", "interval_end_utc"):
        df[column] = pd.to_datetime(df[column], utc=True)
    return df


def intensity_g_per_kwh(hourly: pd.DataFrame) -> pd.Series:
    """The hourly intensity as published (g/kWh), indexed by hour start (UTC)."""
    series = hourly.set_index("interval_start_utc")[NATIVE_METRIC]
    return series.rename(NATIVE_METRIC).rename_axis(None).sort_index()


def to_t_per_mwh(native: pd.Series) -> pd.Series:
    """Rescale g/kWh to the tonnes per MWh that ``simulation.emissions`` expects.

    The name is checked so a series can't be converted twice by accident.
    """
    if native.name != NATIVE_METRIC:
        raise ValueError(f"expected a series named '{NATIVE_METRIC}', got '{native.name}'")
    return (native / G_PER_KWH_IN_ONE_T_PER_MWH).rename(SCORING_METRIC)


# --- Command line -----------------------------------------------------------------

def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(
        description="Build the hourly Let's Wait Awhile California carbon intensity table.")
    parser.add_argument("--csv", help="a copy of cal_ci.csv you already have "
                                      "(default: download the pinned file)")
    parser.add_argument("--raw", default="data/raw/lwa")
    parser.add_argument("--out", default="data/processed/lwa_cal_hourly.csv")
    args = parser.parse_args(argv)

    if args.csv:
        source = Path(args.csv)
        verify_checksum(source)
    else:
        source = download_lwa_csv(args.raw)
    print(f"Using {source} (fingerprint matches {SOURCE_LABEL})")

    hourly = hourly_intensity(parse_lwa_csv(source))
    gaps = int(hourly[NATIVE_METRIC].isna().sum())
    if gaps:
        print(f"Warning: {gaps} hour(s) without complete data")
    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    hourly.to_csv(out, index=False)
    print(f"Saved {len(hourly)} hourly rows to {out}: "
          f"{hourly['interval_start_utc'].iloc[0]} to {hourly['interval_end_utc'].iloc[-1]}")
    print("Please cite: Wiesner et al., Let's Wait Awhile, Middleware '21, "
          "https://doi.org/10.1145/3464298.3493399")


if __name__ == "__main__":
    main()
