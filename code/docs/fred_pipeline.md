# Local FRED and ALFRED data

Add your own [FRED API key](https://fred.stlouisfed.org/docs/api/api_key.html) to
`code/.env` (or export it in your shell). One key covers both FRED and ALFRED.
From `code/` with your existing research environment activated:

```bash
shiny-alpha fred-pipeline
shiny-alpha fred-pipeline --keep-snapshots  # Refresh without deleting older inputs
```

The pipeline requests four monthly series from January 1980:

| Series | Raw value |
| --- | --- |
| `FEDFUNDS` | Monthly effective federal funds rate, in percent |
| `CPIAUCNS` | Monthly headline CPI-U index, not seasonally adjusted |
| `GS10` | Monthly 10-year constant-maturity Treasury yield, in percent |
| `GS3M` | Monthly 3-month constant-maturity Treasury yield, in percent |

It requests the complete [ALFRED real-time history](https://fred.stlouisfed.org/docs/api/fred/realtime_period.html)
through the download's cutoff date, including older and corrected values.
It preserves missing readings and never substitutes today's revised series for
a past vintage. The first check reconstructs both series as available on
January 30, 2000, before the first planned month-end decision, and checks that
there are 120 prior monthly readings for each percentile. Later missing source
months are preserved as gaps. The pipeline also checks recent coverage and verifies a
matched Treasury observation at the initial and latest cutoffs. Previous snapshots
can still serve the sector filter. Refresh to add the two Treasury series before
running the yield-curve cash policy.

| Path under `data/` | Contents |
| --- | --- |
| `raw/fred/snapshots/<id>/` | Original API JSON pages and their manifest/hashes |
| `normalized/fred/<id>/observations.parquet` | Typed observations and vintage validity intervals |
| `normalized/fred/<id>/manifest.json` | Coverage, source and Parquet hashes |
| `catalog/fred_current.json` | Pointer to the validated snapshot and manifest hash |

For a historical decision, use the **previous calendar day** when release time
of day is not verified. For example:

```python
from datetime import date
import json

import duckdb
from shiny_alpha.core.paths import ProjectPaths
from shiny_alpha.data.fred_pipeline import macro_observations

paths = ProjectPaths.discover()
pointer = json.loads((paths.data / "catalog/fred_current.json").read_text())
parquet = (paths.root / pointer["normalized_manifest"]).with_name("observations.parquet")
with duckdb.connect() as connection:
    rows = macro_observations(connection, parquet, as_of=date(2000, 1, 30))
print(rows[-3:])  # month, federal funds %, CPI index, CPI year-over-year %
```

Inflation compares a month's CPI index with the index exactly 12 months
earlier, using the versions available on the query date. It stays missing
if either index value is missing. The data command
does not fit forecasts or run a strategy.

The Sharadar and FRED publication pointers are separate. Each successful
refresh removes superseded, unused snapshots for its own provider by default.
Use `--keep-snapshots` to skip cleanup for that refresh. A failed refresh leaves
the prior pointer and its data intact. Failed downloads are retained for review
and can be retried by starting a fresh `fred-pipeline` run.
