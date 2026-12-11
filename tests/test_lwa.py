"""Tests for the Let's Wait Awhile (LWA) California dataset loader.

The sample files copy the layout of the real ``data/cal_ci.csv`` (checked at commit
5e0d155): a ``Time,Carbon Intensity`` header, then one row every 5 minutes with times
like ``2020-06-15 00:00:00`` and no time zone. No test needs internet access.
"""

import hashlib
from datetime import timedelta

import pandas as pd
import pytest

from greenshift.data import lwa
from greenshift.data.lwa import (
    NATIVE_METRIC,
    SCORING_METRIC,
    download_lwa_csv,
    hourly_intensity,
    intensity_g_per_kwh,
    load_hourly,
    parse_lwa_csv,
    to_t_per_mwh,
    verify_checksum,
)
from greenshift.scheduling import ScheduledJob
from greenshift.simulation.emissions import job_emissions
from greenshift.workload.jobs import Job

HEADER = "Time,Carbon Intensity"


def lwa_file(tmp_path, start="2020-06-15 00:00:00", rows=36, value=lambda i: 300.0,
             name="cal_ci.csv"):
    """A file in the dataset's format: ``rows`` 5-minute readings from ``start``."""
    times = pd.date_range(start, periods=rows, freq="5min")
    lines = [f"{t},{value(i)}" for i, t in enumerate(times)]
    path = tmp_path / name
    path.write_text("\n".join([HEADER, *lines]) + "\n")
    return path


# --- Time: fixed UTC-8, no daylight saving ----------------------------------------

def test_summer_times_are_fixed_utc_minus_8_not_pacific_daylight_time(tmp_path):
    df = parse_lwa_csv(lwa_file(tmp_path, start="2020-06-15 00:00:00"))
    # Pacific daylight time (UTC-7) would give 07:00Z. The file's clock is UTC-8 all year.
    assert df["timestamp_utc"].iloc[0] == pd.Timestamp("2020-06-15T08:00Z")


def test_winter_times_are_utc_minus_8(tmp_path):
    df = parse_lwa_csv(lwa_file(tmp_path, start="2020-01-15 00:00:00"))
    assert df["timestamp_utc"].iloc[0] == pd.Timestamp("2020-01-15T08:00Z")


def test_spring_forward_hour_exists_in_the_file_and_is_read_normally(tmp_path):
    # 02:00-02:55 on 2020-03-08 never happened on Pacific clocks, but the file has it.
    df = parse_lwa_csv(lwa_file(tmp_path, start="2020-03-08 01:55:00", rows=14))
    assert len(df) == 14
    assert df["timestamp_utc"].iloc[1] == pd.Timestamp("2020-03-08T10:00Z")
    assert (df["timestamp_utc"].diff().dropna() == timedelta(minutes=5)).all()


def test_fall_back_hour_appears_once_and_is_read_normally(tmp_path):
    df = parse_lwa_csv(lwa_file(tmp_path, start="2020-11-01 00:55:00", rows=14))
    assert len(df) == 14
    assert df["timestamp_utc"].iloc[1] == pd.Timestamp("2020-11-01T09:00Z")
    assert (df["timestamp_utc"].diff().dropna() == timedelta(minutes=5)).all()


# --- Values and file checks -------------------------------------------------------

def test_values_are_read_exactly_as_published(tmp_path):
    published = [349.73438156899016, 349.30690817186183, 51.65612345678901]
    df = parse_lwa_csv(lwa_file(tmp_path, rows=3, value=lambda i: published[i]))
    assert df[NATIVE_METRIC].tolist() == published


def test_unexpected_columns_are_rejected(tmp_path):
    path = tmp_path / "wrong.csv"
    path.write_text("Time,Solar,Wind\n2020-06-15 00:00:00,1,2\n")
    with pytest.raises(ValueError, match="expected columns"):
        parse_lwa_csv(path)


def test_repeated_times_are_rejected(tmp_path):
    path = tmp_path / "dup.csv"
    path.write_text(f"{HEADER}\n2020-06-15 00:00:00,300\n2020-06-15 00:00:00,301\n")
    with pytest.raises(ValueError, match="repeated"):
        parse_lwa_csv(path)


def test_times_out_of_order_are_rejected(tmp_path):
    path = tmp_path / "order.csv"
    path.write_text(f"{HEADER}\n2020-06-15 00:05:00,300\n2020-06-15 00:00:00,301\n")
    with pytest.raises(ValueError, match="not in order"):
        parse_lwa_csv(path)


def test_times_off_the_five_minute_grid_are_rejected(tmp_path):
    path = tmp_path / "grid.csv"
    path.write_text(f"{HEADER}\n2020-06-15 00:00:00,300\n2020-06-15 00:07:00,301\n")
    with pytest.raises(ValueError, match="5-minute grid"):
        parse_lwa_csv(path)


# --- Hourly averaging -------------------------------------------------------------

def test_hourly_value_is_the_mean_of_twelve_readings(tmp_path):
    # Hour 1 holds 0..11 (mean 5.5), hour 2 holds 12..23 (mean 17.5).
    hourly = hourly_intensity(parse_lwa_csv(lwa_file(tmp_path, rows=24, value=float)))
    assert hourly["interval_start_utc"].tolist() == [pd.Timestamp("2020-06-15T08:00Z"),
                                                     pd.Timestamp("2020-06-15T09:00Z")]
    assert hourly["interval_end_utc"].iloc[0] == pd.Timestamp("2020-06-15T09:00Z")
    assert hourly[NATIVE_METRIC].tolist() == [5.5, 17.5]
    assert hourly["samples"].tolist() == [12, 12]
    assert (hourly["source"] == lwa.SOURCE_LABEL).all()


def test_incomplete_hour_is_a_gap_not_a_partial_average(tmp_path):
    hourly = hourly_intensity(parse_lwa_csv(lwa_file(tmp_path, rows=20)))  # 12 + 8
    assert hourly["samples"].tolist() == [12, 8]
    assert hourly[NATIVE_METRIC].iloc[0] == 300.0
    assert pd.isna(hourly[NATIVE_METRIC].iloc[1])


def test_unreadable_value_makes_its_hour_a_gap(tmp_path):
    path = lwa_file(tmp_path, rows=12, value=lambda i: "n/a" if i == 3 else 300.0)
    hourly = hourly_intensity(parse_lwa_csv(path))
    assert hourly["samples"].tolist() == [11]
    assert pd.isna(hourly[NATIVE_METRIC].iloc[0])


def test_hour_missing_from_the_file_is_listed_as_a_gap(tmp_path):
    first = parse_lwa_csv(lwa_file(tmp_path, start="2020-06-15 00:00:00", rows=12, name="a.csv"))
    third = parse_lwa_csv(lwa_file(tmp_path, start="2020-06-15 02:00:00", rows=12, name="b.csv"))
    hourly = hourly_intensity(pd.concat([first, third]))
    assert hourly["samples"].tolist() == [12, 0, 12]
    assert pd.isna(hourly[NATIVE_METRIC].iloc[1])


# --- Units ------------------------------------------------------------------------

def test_conversion_to_tonnes_per_mwh_is_an_exact_rescale():
    native = pd.Series([349.73438156899016, 51.5], name=NATIVE_METRIC)
    scoring = to_t_per_mwh(native)
    assert scoring.name == SCORING_METRIC
    assert scoring.tolist() == [349.73438156899016 / 1000, 51.5 / 1000]
    assert native.tolist() == [349.73438156899016, 51.5]  # original untouched


def test_a_series_cannot_be_converted_twice():
    already_converted = to_t_per_mwh(pd.Series([300.0], name=NATIVE_METRIC))
    with pytest.raises(ValueError, match=NATIVE_METRIC):
        to_t_per_mwh(already_converted)


def test_hourly_mean_gives_the_same_emissions_as_adding_up_five_minute_values(tmp_path):
    # A 10 kW job running 08:00-09:00 UTC while the intensity climbs from 200 to 310 g/kWh.
    readings = parse_lwa_csv(lwa_file(tmp_path, rows=12, value=lambda i: 200.0 + 10 * i))
    power_kw = 10.0
    # By hand, 5 minutes at a time: kW * (5/60 h) = kWh, times g/kWh = grams, / 1000 = kg.
    by_five_minutes_kg = sum(power_kw * (5 / 60) * g for g in readings[NATIVE_METRIC]) / 1000

    hourly = hourly_intensity(readings)
    start = pd.Timestamp("2020-06-15T08:00Z").to_pydatetime()
    job = Job("j", start, 1, start + timedelta(hours=1), power_kw, False)
    scored = job_emissions([ScheduledJob(job, start)],
                           to_t_per_mwh(intensity_g_per_kwh(hourly)), "fifo")
    assert scored["emissions_kg"].iloc[0] == pytest.approx(by_five_minutes_kg)
    assert scored["emissions_kg"].iloc[0] == pytest.approx(2.55)  # 10 kWh at a mean of 255 g/kWh
    assert scored["metric"].iloc[0] == SCORING_METRIC


# --- Fingerprint and download -----------------------------------------------------

class FakeResponse:
    def __init__(self, status_code, content=b""):
        self.status_code, self.content = status_code, content


class FakeSession:
    def __init__(self, response):
        self.response, self.urls = response, []

    def get(self, url, timeout=None):
        self.urls.append(url)
        return self.response


class NoNetwork:
    def get(self, url, timeout=None):
        raise AssertionError("the network should not be used here")


SAMPLE = f"{HEADER}\n2020-06-15 00:00:00,300.0\n".encode()


@pytest.fixture
def pinned_to_sample(monkeypatch):
    """Pretend the pinned file is our small sample, so tests don't need the real 4 MB."""
    monkeypatch.setattr(lwa, "SOURCE_SHA256", hashlib.sha256(SAMPLE).hexdigest())


def test_pinned_url_points_at_one_exact_commit():
    assert lwa.SOURCE_URL == ("https://raw.githubusercontent.com/dos-group/lets-wait-awhile/"
                              "5e0d1553f5858337ac33ed30f6cf683cc5365116/data/cal_ci.csv")


def test_download_saves_the_file_when_the_fingerprint_matches(tmp_path, pinned_to_sample):
    session = FakeSession(FakeResponse(200, SAMPLE))
    path = download_lwa_csv(tmp_path, session=session)
    assert session.urls == [lwa.SOURCE_URL]
    assert path.name == "cal_ci_5e0d155.csv"
    assert path.read_bytes() == SAMPLE


def test_download_refuses_a_file_with_the_wrong_fingerprint(tmp_path, pinned_to_sample):
    session = FakeSession(FakeResponse(200, SAMPLE + b"2020-06-15 00:05:00,999\n"))
    with pytest.raises(RuntimeError, match="fingerprint"):
        download_lwa_csv(tmp_path, session=session)
    assert list(tmp_path.iterdir()) == []  # nothing saved


def test_download_rejects_http_error(tmp_path):
    with pytest.raises(RuntimeError, match="HTTP 404"):
        download_lwa_csv(tmp_path, session=FakeSession(FakeResponse(404)))


def test_download_reuses_a_good_copy_without_the_network(tmp_path, pinned_to_sample):
    first = download_lwa_csv(tmp_path, session=FakeSession(FakeResponse(200, SAMPLE)))
    assert download_lwa_csv(tmp_path, session=NoNetwork()) == first


def test_verify_checksum_rejects_a_changed_file(tmp_path, pinned_to_sample):
    good, changed = tmp_path / "good.csv", tmp_path / "changed.csv"
    good.write_bytes(SAMPLE)
    changed.write_bytes(SAMPLE.replace(b"\n", b"\r\n"))  # what git on Windows can do
    verify_checksum(good)
    with pytest.raises(ValueError, match="not the pinned"):
        verify_checksum(changed)


# --- Command line and round trip --------------------------------------------------

def test_main_builds_the_hourly_table_and_it_reads_back_unchanged(tmp_path, monkeypatch):
    source = lwa_file(tmp_path, rows=24, value=lambda i: 349.73438156899016 + i / 7)
    monkeypatch.setattr(lwa, "SOURCE_SHA256", lwa.sha256_of(source))
    out = tmp_path / "processed" / "lwa_cal_hourly.csv"
    lwa.main(["--csv", str(source), "--out", str(out)])

    expected = hourly_intensity(parse_lwa_csv(source))
    saved = load_hourly(out)
    assert saved["interval_start_utc"].tolist() == expected["interval_start_utc"].tolist()
    assert saved[NATIVE_METRIC].tolist() == expected[NATIVE_METRIC].tolist()  # no rounding

    series = intensity_g_per_kwh(saved)
    assert series.name == NATIVE_METRIC
    assert str(series.index.tz) == "UTC"
    assert series.index[0] == pd.Timestamp("2020-06-15T08:00Z")


def test_main_refuses_a_local_copy_that_is_not_the_pinned_file(tmp_path):
    with pytest.raises(ValueError, match="not the pinned"):
        lwa.main(["--csv", str(lwa_file(tmp_path)), "--out", str(tmp_path / "out.csv")])
