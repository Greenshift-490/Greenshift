# Let's Wait Awhile dataset in GreenShift

This document explains where the Let's Wait Awhile (LWA) California dataset comes from,
what is in it, how GreenShift uses it, what we changed, and what the first full-year
results look like.

---

## 1. In one paragraph

The MVP scored one day of CAISO data. The LWA dataset gives us a full year (2020) of
California carbon intensity that researchers already prepared and published. We download
their file, convert its timestamps to UTC, average it to hours, and run our **existing**
FIFO and carbon-aware schedulers over it. FIFO starts every job on arrival, so it is the
"immediate execution" baseline. Over all of 2020, the carbon-aware scheduler emitted
about **9% less** than immediate execution with zero missed deadlines (section 7).

```
 LWA repository (pinned commit)
   data/cal_ci.csv   5-minute carbon intensity, g/kWh
          │
          ▼  greenshift/data/lwa.py      time -> UTC, hourly mean, fingerprint check
   hourly ACTUAL intensity (g/kWh)
          │
          ├──► greenshift/carbon/historical.py ──► what the scheduler may see
          │        perfect foresight / 24-hour persistence
          │                    │
          │     jobs ──► FIFO ─┤
          │       └────► carbon-aware ──┐
          │                             ▼
          └────────────────────► emissions calculation ──► comparison + audit folder
               (÷ 1000 to t/MWh)     (existing GS-34 code)
```

## 2. Source and attribution

| | |
|---|---|
| Repository | https://github.com/dos-group/lets-wait-awhile |
| File | `data/cal_ci.csv` |
| Pinned commit | `5e0d1553f5858337ac33ed30f6cf683cc5365116` |
| SHA-256 | `7a9e752dcef7f784fbfa23297ba7402ef58239a6af09552029e9b94def09d332` |
| Size | 4.3 MB, 111,744 rows |
| Underlying data | California ISO (CAISO) generation by source |

**Cite this paper wherever results from this data are shown** (report, slides, dashboard):

> Philipp Wiesner, Ilja Behnke, Dominik Scheinert, Kordian Gontarska, and Lauritz Thamsen.
> "Let's Wait Awhile: How Temporal Workload Shifting Can Reduce Carbon Emissions in the
> Cloud." In *Proceedings of the 22nd International Middleware Conference*, ACM, 2021.
> https://doi.org/10.1145/3464298.3493399 (preprint: https://arxiv.org/abs/2110.13234)

```bibtex
@inproceedings{Wiesner_LetsWaitAwhile_2021,
  author={Wiesner, Philipp and Behnke, Ilja and Scheinert, Dominik and Gontarska, Kordian and Thamsen, Lauritz},
  booktitle={Middleware'21: 22nd International Middleware Conference},
  title={Let's Wait Awhile: How Temporal Workload Shifting Can Reduce Carbon Emissions in the Cloud},
  publisher = {{ACM}},
  year={2021},
  doi={10.1145/3464298.3493399}
}
```

**Licence.** The repository has no licence file and we found no licence terms in the
paper. Its README asks that the paper be referenced when the datasets or code are used.
For that reason, and because GreenShift never commits data, the file is downloaded by
each team member and is **not** copied into our repository. If we ever want to
redistribute the data itself, we should ask the authors first.

We use only the dataset. We do **not** use the paper's scheduling code (`strategy.py`)
or simulator (`simulate.py`); all scheduling is GreenShift's own.

## 3. What is in the file

| Aspect | Value |
|---|---|
| Columns | `Time`, `Carbon Intensity` |
| Rows | One every 5 minutes, 2019-12-20 00:00 to 2021-01-10 23:55 (2020 plus about 10 days either side) |
| Completeness | No missing rows, no repeated times, no empty values |
| Unit | Grams of CO2-equivalent per kWh (g/kWh) |
| Range | 51.7 to 427.0, mean 281.6 (2020 only: 279.7) |
| Region | California (CAISO). The repository also has Germany, Great Britain and France; we ignore those |

**How the authors calculated it.** For every 5 minutes they took CAISO's generation per
source (their `data/cal_production.csv`, in MW), multiplied each source by a fixed
emission factor, and divided by total generation:

| Source | Factor (g/kWh) | | Source | Factor (g/kWh) |
|---|---|---|---|---|
| Solar | 46 | | Coal | 1001 |
| Wind | 12 | | Nuclear | 16 |
| Geothermal | 45 | | Natural gas | 469 |
| Biomass, biogas | 18 | | Imports | 453 |
| Small and large hydro | 4 | | Batteries | left out |

The factors are median life-cycle values from an IPCC literature review (they include
building the plant, not only burning fuel), which is why solar and wind are not zero.
Imports use one flat figure. The "Other" column is always 0 MW in the file.

**We reuse these values and do not recalculate them.** To be sure we understand them, we
rebuilt `cal_ci.csv` from `cal_production.csv` with the factors above once: every one of
the 111,744 values matched to within 0.0000000000001.

**What kind of number this is.** It is a grid **average** intensity, not a marginal one,
and it uses **life-cycle** factors. That makes it a different metric from our two others,
and the three must never be mixed:

| Metric name in our code | Source | Meaning |
|---|---|---|
| `lwa_avg_lifecycle_co2e_g_per_kwh` | This dataset, 2020 | Average, life-cycle factors × generation mix |
| `caiso_avg_co2_t_per_mwh` | CAISO Today's Outlook | Average, CAISO's own direct CO2 ÷ demand |
| MIDAS marginal (planned) | CEC MIDAS | Marginal, from the plant that responds to extra demand |

## 4. What we found when checking the file

### 4.1 The timestamps are on a fixed UTC-8 clock

The times in the file have no time zone, and neither the repository nor the paper says
which one they are in. We worked it out from the data itself, using the sun as a clock.
Solar output is centred on solar noon, which in California is close to 12:00 on a UTC-8
clock and close to 13:00 on summer (daylight saving) clocks.

| Month (2020) | Centre of daily solar output, file time |
|---|---|
| January | 12:01 |
| April | 11:54 |
| July | 12:02 |
| October | 11:43 |

It stays near 12:00 all year (between 11:39 and 12:07 in every month). After allowing
for the normal seasonal drift of solar noon, the daylight-saving months and the other
months differ by 2 minutes, not 60. So the file follows **UTC-8 all year, with no
daylight saving**, and:

```
UTC = file time + 8 hours        (every row, every month)
```

This matters. If we had read the file as ordinary Pacific time, every value from March 8
to November 1 would be one hour off, and jobs would be matched with the wrong hour's
carbon intensity. (pandas actually refuses to do it: `2020-03-08 02:00` exists in the
file but never existed on Pacific clocks.)

Still open: we could not reach caiso.com from the environment where this was built, so
this has not yet been cross-checked row by row against CAISO's own 2020 files.

### 4.2 A few hours of repeated values

Seven short stretches repeat the same values for 30 to 60 minutes. All of them fall on
or right next to the two dates when California's clocks changed, March 8 and November 1
(times below are file time):

| Date | Stretches with repeated values |
|---|---|
| 2020-03-07 | 18:00–19:00 |
| 2020-03-08 | 00:55–01:25, 01:30–02:00 |
| 2020-11-01 | 00:55–01:25, 01:30–02:00, 22:55–23:25, 23:30–24:00 |

That is under 5 hours out of 9,312. We keep these values exactly as published and note
them here, rather than changing the authors' data.

### 4.3 The daily pattern

Averaged over 2020, by California clock time: cleanest around 11:00 (about 197 g/kWh,
solar is high) and dirtiest from 20:00 to 22:00 (about 329 g/kWh). On a typical day the
cleanest hour is 43% below the dirtiest. That gap is what a carbon-aware scheduler can
use.

## 5. What we changed (and nothing else)

| Change | What we do | Why it keeps the data accurate |
|---|---|---|
| Time | Add 8 hours and label as UTC | Fixed offset, so no daylight-saving guesswork. GreenShift uses UTC everywhere inside the code |
| Resolution | Each UTC hour = mean of its twelve 5-minute values. Hours with fewer than twelve stay empty | GreenShift schedules whole hours. For a job drawing constant power over whole hours, power × hourly mean equals the sum of the 5-minute emissions exactly |
| Units | The saved table keeps g/kWh. For scoring only, divide by 1000 to get t/MWh | 1 g/kWh = 1 kg/MWh = 0.001 t/MWh. The existing emissions code (GS-34) expects t/MWh, so it needs no change |

Values are saved at full precision; nothing is rounded.

As a check, we recomputed all 73,200 job results of one full-year run directly from the
raw 5-minute file, without the hourly table and without our emissions module. Every job
matched to within a billionth of a kilogram.

## 6. How it fits the existing architecture

Three new modules. The schedulers, the runner, the emissions calculation and the job
generator are **not modified**.

| New file | Role |
|---|---|
| `greenshift/data/lwa.py` | Data source, like `oasis.py` and `outlook.py`: download, check, convert time, average to hours |
| `greenshift/carbon/historical.py` | Builds what a scheduler may see from historical actual data |
| `greenshift/simulation/backtest.py` | Command that runs the existing schedulers over a past period |

### What the scheduler sees

Our rule is that a scheduler only sees forecasts, and actual data is only for scoring.
This dataset is all actual data. It has no forecasts. So we run the carbon-aware
scheduler twice and report both:

| Signal | What the scheduler sees | How to read the result |
|---|---|---|
| **Perfect foresight** | The actual values, as if the forecast were never wrong | An **upper bound**. No real scheduler can do this |
| **Persistence (24 h)** | For each hour, the actual value from the same hour yesterday | **Achievable**. It only uses values already known when the job arrived |

Both are scored against the same actual values. The backtest refuses jobs that look more
than 24 hours ahead, because the persistence forecast would then need values nobody
could have known yet. Our default jobs look at most 16 hours ahead.

The paper itself models forecast error differently (random noise added to the actual
values). We have not added that; see section 9.

## 7. Results: all of 2020

Settings: Pacific days 2020-01-01 to 2020-12-31, 50 jobs per day (18,300 jobs), default
job mix (60% flexible, 1–4 hours long, 4–12 hours of slack, 10–50 kW), unlimited capacity.

**Seed 42:**

| What the scheduler saw | Scheduler | Emissions (kg CO2e) | Avg delay | Missed deadlines | Reduction |
|---|---|---|---|---|---|
| (nothing) | FIFO, immediate execution | 381,372 | 0 h | 0 | baseline |
| Perfect foresight | Carbon-aware | 345,064 | 2.4 h | 0 | **9.5%** |
| Persistence (24 h) | Carbon-aware | 347,318 | 2.4 h | 0 | **8.9%** |

**Five seeds (42, 1, 2, 3, 7):** perfect foresight 9.5–9.8%, persistence 8.9–9.2%. Zero
missed deadlines and zero unscored jobs in every run.

**What this tells us:**

- A very simple forecast ("same as yesterday") captures most of what perfect knowledge
  would: 8.9% out of a possible 9.5%.
- Only flexible jobs can move. Looking at flexible jobs alone, the reduction is 15.9%
  (perfect foresight) and 14.9% (persistence).
- With persistence, 35% of jobs ended up cleaner than under FIFO, 5.5% ended up dirtier
  (yesterday was a poor guide that day), and the rest were unchanged.
- The average intensity of the energy used fell from 279 g/kWh to 252 (perfect foresight)
  or 254 (persistence).

**By month (seed 42, jobs grouped by arrival month):**

| Month | Perfect foresight | Persistence | | Month | Perfect foresight | Persistence |
|---|---|---|---|---|---|---|
| Jan | 7.3% | 6.7% | | Jul | 8.7% | 8.6% |
| Feb | 12.4% | 11.9% | | Aug | 6.1% | 5.6% |
| Mar | 10.0% | 9.0% | | Sep | 7.4% | 7.0% |
| Apr | 13.3% | 12.2% | | Oct | 8.2% | 7.7% |
| May | 13.3% | 12.4% | | Nov | 11.4% | 10.8% |
| Jun | 10.6% | 9.9% | | Dec | 8.0% | 7.5% |

April and May are the best months and August is the weakest.

**How much flexibility matters (seed 42):**

| Share of flexible jobs | Perfect foresight | Persistence |
|---|---|---|
| 20% | 3.3% | 3.1% |
| 60% (default) | 9.5% | 8.9% |
| 100% | 15.7% | 14.7% |

### Caveats that must accompany these numbers

- **2020 data.** California's grid has changed since (more solar and batteries).
- **Average, life-cycle intensity**, calculated by the paper's authors from fixed factors.
  It is not CAISO's own emissions figure and not a marginal rate.
- **Not comparable with the MVP's 13.2%.** That figure is one day in October 2026, scored
  on CAISO's direct-emissions average, with a different scheduling signal.
- **Simulated jobs**, not real cloud workloads, and **unlimited capacity**.
- **Persistence is one simple forecast.** A real forecast could do better or worse.
- These are our results on the authors' data. They are not a reproduction of the
  paper's experiments, which use different workloads and scheduling strategies.

## 8. Try it yourself

From the repo folder with the virtual environment activated:

```bash
# 1. Download the pinned file, check it, build the hourly table (needs internet once)
python -m greenshift.data.lwa

# 2. Backtest all of 2020
python -m greenshift.simulation.backtest --day 2020-01-01 --days 366
```

Step 1 writes `data/raw/lwa/cal_ci_5e0d155.csv` and `data/processed/lwa_cal_hourly.csv`.
Step 2 takes a few seconds, prints the comparison and saves a folder under
`data/processed/runs/` containing:

| File | Contents |
|---|---|
| `settings.json` | All settings, the data source and the signal names |
| `jobs.csv` | The exact jobs generated |
| `signals_used.csv` | What the carbon-aware scheduler saw, per signal |
| `per_job.csv` | Each job's start time, delay and emissions, per signal and scheduler |
| `summary.csv` | The comparison table |
| `monthly.csv` | The same comparison per month |

Things to try:

```bash
# One summer week
python -m greenshift.simulation.backtest --day 2020-07-06 --days 7

# A different random workload, or all jobs flexible
python -m greenshift.simulation.backtest --day 2020-01-01 --days 366 --seed 7
python -m greenshift.simulation.backtest --day 2020-01-01 --days 366 --flexible-share 1.0
```

If you already have a copy of `cal_ci.csv`, use `python -m greenshift.data.lwa --csv
path/to/cal_ci.csv`. The command checks the file's fingerprint and stops if it is not
the pinned file. (A copy from a git checkout on Windows can fail this check because git
may change line endings; let the command download the file instead.)

## 9. Open items

1. **Cross-check the time zone against CAISO directly** (section 4.1): compare one summer
   day of CAISO's own 2020 data with the same day in this file.
2. **Forecast error as in the paper.** The paper adds random noise to the actual values
   (standard deviation of 5% or 10% of the yearly mean). We could add that as a third
   signal next to perfect foresight and persistence.
3. **Marginal emissions.** This dataset is an average intensity. Results on MIDAS
   marginal data should be reported separately.
