# Greenshift

A carbon-aware scheduler that runs flexible cloud workloads during cleaner-energy periods
while still meeting their deadlines, and compares the results against a FIFO baseline.

**New to the project? Start with the [MVP walkthrough](docs/MVP_WALKTHROUGH.md).** It
explains what we built, the logic behind each step, the results so far, and how to run
the full pipeline yourself.

## Setup

Requires Python 3.11 or newer.

```bash
python -m venv .venv
source .venv/bin/activate        # Windows: .venv\Scripts\activate
pip install -e ".[dev]"
pytest
```

`pip install -e` installs the `greenshift` package in "editable" mode, so code changes take
effect without reinstalling.

## Downloading CAISO data

```bash
python -m greenshift.data.oasis --query SLD_FCST --market DAM --day 2026-10-01
python -m greenshift.data.oasis --query SLD_REN_FCST --market DAM --day 2026-10-01
```

Actual CO2 emissions (for scoring schedules only, never given to a scheduler):

```bash
python -m greenshift.data.outlook --day 2026-10-01
```

Files are saved to `data/raw/` (ignored by git). Each download gets its own file with
the retrieval time in its name, so earlier forecasts are never overwritten.

## Backtesting on a full year (Let's Wait Awhile dataset)

A research dataset of California carbon intensity for all of 2020 lets us compare the
carbon-aware scheduler with immediate execution (FIFO) over a whole year:

```bash
python -m greenshift.data.lwa                                          # download + prepare, once
python -m greenshift.simulation.backtest --day 2020-01-01 --days 366   # run the comparison
```

See [docs/LWA_DATASET.md](docs/LWA_DATASET.md) for the data source, what we changed, the
results and their caveats.

The data comes from the paper below. Cite it wherever these results are shown:

> Philipp Wiesner, Ilja Behnke, Dominik Scheinert, Kordian Gontarska, and Lauritz Thamsen.
> "Let's Wait Awhile: How Temporal Workload Shifting Can Reduce Carbon Emissions in the
> Cloud." Middleware '21, ACM, 2021. https://doi.org/10.1145/3464298.3493399

## Project layout

```
greenshift/     the Python package (all source code lives here)
tests/          pytest tests, one file per module
docs/           project documentation
```

## Contributing

- One branch per Jira story, named `feature/GS-<number>-<short-description>`.
- Start commit messages with the story key, e.g. `GS-16: Add CAISO downloader`.
- Open a pull request into `main`; at least one teammate reviews before merging.
