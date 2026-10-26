# ESO archive object-type enrichment prototype

This prototype labels ESO reduced spectra with the catalogued astronomical
objects that lie in their footprints. For each spectrum it takes the archive
metadata, searches SIMBAD around the target position, keeps every object it
finds, and selects one **best object** with a broad type (such as `Star`,
`Galaxy` or `Supernova`) and a **confidence grade** (`high`, `medium`, `low` or
`none`). Results are stored in SQLite and exported as CSV files.

The workflow uses metadata only. It does not download spectral FITS files. A
match means that a catalogue position falls inside the search region. It does
not establish that the object was detected in the spectrum (see
[Interpreting results](#interpreting-results)).

**Contents:**
[Pipeline at a glance](#pipeline-at-a-glance) ·
[Quick start](#quick-start) ·
[How a spectrum gets its object](#how-a-spectrum-gets-its-object) ·
[Grades and labels](#grades-and-labels) ·
[Interpreting results](#interpreting-results) ·
[Command reference](#command-reference) ·
[Output reference](#output-reference) ·
[Testing](#testing) ·
[Further documentation](#further-documentation)

## Pipeline at a glance

```mermaid
flowchart TD
    A["ESO ObsCore TAP<br/>reduced spectra, calib_level ≥ 2"] --> B{"TELTARG J2000 position<br/>for this dp_id?"}
    B -- yes --> C["Centre = TELTARG<br/>position_source = teltarg"]
    B -- "no, or --tap-only" --> D["Centre = ObsCore s_ra, s_dec<br/>position_source = tap"]
    C --> E["Radius = max(s_fov / 2, min radius)"]
    D --> E
    E --> F["Merge identical positions<br/>batched SIMBAD cone search<br/>+ alternate identifiers"]
    F --> G{"SIMBAD objects<br/>in the cone?"}
    G -- no --> H["Look up target_name, OBJECT,<br/>TARG.NAME as SIMBAD identifiers"]
    H -- found --> L1["target_name_fallback<br/>confidence low"]
    H -- "not found" --> S{"Solar-system<br/>tracking?"}
    S -- yes --> SS["Solar-system object<br/>confidence medium"]
    S -- no --> U["Unknown<br/>confidence none"]
    G -- yes --> R["Rank candidates:<br/>1. exact name match<br/>2. base-name match<br/>3. separation / radius<br/>4. type specificity"]
    R --> T{"Best candidate has no name match<br/>and solar-system tracking?"}
    T -- yes --> SS
    T -- no --> GR["Best object + broad category<br/>confidence high / medium / low"]
```

Every positional match is kept in `observation_objects`; the best object is an
additional, per-run summary in `observation_best_objects`.

There are two separate workflows in this checkout:

| Workflow | Input | Output |
| --- | --- | --- |
| `eso-object-types run` | Live ESO ObsCore metadata, using `--limit` | SIMBAD enrichment database, CSVs and logs. |
| `input/prepare_target_database.py` | Local target-keyword CSV | Independent database of raw fields and derived FK5/J2000 target coordinates. |

By default the enrichment run reads the prepared target database in `input/`
for its search centres and target keywords. See
[input/README.md](input/README.md) for that standalone workflow.

## Quick start

From the repository root, create an environment and install the package:

```bash
conda create -n eso-object-types python=3.12 pip -y
conda activate eso-object-types
python -m pip install -e '.[test,notebook]'
```

Alternatively, use a Python virtual environment. Without activation, invoke
commands as `.venv/bin/python -m eso_object_types ...`.

```bash
python3 -m venv .venv
.venv/bin/python -m pip install -e '.[test,notebook]'
```

Run the default 50-spectrum test:

```bash
eso-object-types run
```

The command prints a `run_id` and a summary. Start with
`output/<run_id>/run_summary.csv`, then `observation_best_objects.csv` for one
result per spectrum. To browse the results, start the local dashboard
([details](#dashboard)) or open the interpretation notebook:

```bash
eso-object-types dashboard
```

```bash
jupyter lab notebooks/interpret_outputs.ipynb
```

For the two-million-spectrum proof of concept, follow the
[launch and recovery guide](docs/first_2m_run.md). It has exact commands,
read-only diagnostics, known scaling limits and the latest verified local
inventory. Use a fresh database for a new large trial.

## How a spectrum gets its object

### 1. Select spectra from the ESO archive

The pipeline sends an ADQL query to the public ESO ObsCore TAP service. It
searches the `ivoa.ObsCore` table for rows that satisfy:

```sql
dataproduct_type = 'spectrum'
AND calib_level >= 2
AND s_ra IS NOT NULL
AND s_dec IS NOT NULL
```

The query selects the first `--limit` rows ordered by `dp_id`, so repeated runs
with the same archive contents are deterministic. It retrieves metadata such
as the product identifier, target name, sky position, field of view, spatial
region, instrument, and access URL. It does not retrieve the data products.

### 2. Choose the search centre and radius

**Centre.** The pipeline looks up each `dp_id` in the prepared TELTARG
database. When that row has corrected coordinates (`ra_j2000_deg`,
`dec_j2000_deg`), the cone is centred there (`position_source = teltarg`);
otherwise it falls back to ObsCore `s_ra`/`s_dec` (`position_source = tap`).
`--tap-only` always uses ObsCore. A missing TELTARG database stops the run
rather than silently using ObsCore. TELTARG positions are FK5, equinox and
epoch J2000, and are used directly as ICRS (the frames differ by well under
0.1 arcsec).

**Radius.** The radius does not depend on the centre:

```text
radius_deg = max(s_fov / 2, min_radius_arcsec / 3600)
```

If `s_fov` is missing or invalid, the minimum radius is used.

Each observation records the searched `search_ra_deg`/`search_dec_deg`, the
TELTARG `teltarg_status`, and `teltarg_offset_arcsec`, the angular distance
from the ObsCore position.

**TELTARG keywords.** The same lookup copies these keywords onto each
observation, including rows without usable coordinates. They come from the
observation set-up and are not checked against SIMBAD.

| Column | Source and meaning |
| --- | --- |
| `teltarg_targtrak` | `TEL.TARG.TRAK` tracking mode. |
| `solar_system_tracking` | 1 for `DIFFERENTIAL` or `OFF` tracking (Moon, planets, comets, asteroids, the Sun), 0 for other values, NULL when the keyword is missing. |
| `teltarg_targname` | `TARG.NAME`. |
| `teltarg_targname_usable` | 1 when `TARG.NAME` may name the individual target. 0 for multi-object instruments (GIRAFFE, FLAMES, VIMOS, KMOS) and for any `TARG.NAME` used with more than one `OBJECT` in the prepared table (field, mask or programme labels). Finding those names needs one extra scan of the prepared table (about 2 s). |
| `teltarg_object` | `OBJECT`. |
| `teltarg_obj_sptype`, `teltarg_obj_mv` | Spectral type and V magnitude, stored only as a cross-check. They do not affect the ranking. |

**Consolidation.** Observations with identical search right ascension,
declination and radius (formatted to 12 decimal places for the consolidation
key) are merged into one search position before SIMBAD is queried. Any matches
are linked back to every ESO product at that position.

### 3. Search SIMBAD

SIMBAD supports a TAP uploaded table. The pipeline uploads a table containing
the search key, right ascension, declination and cone radius for many ESO
positions at once. One ADQL query then:

- joins `TAP_UPLOAD.targets` to SIMBAD's `basic` table using `CONTAINS`;
- retrieves the stable object identifier, preferred name, coordinates,
  primary object-type code, stellar spectral type and galaxy morphology; and
- joins `otypedef` to retrieve the readable type label, description,
  classification path and candidate flag.

For example, 5,000 positions are rows in one uploaded table, rather than 5,000
separate cone queries. The default is 50,000 positions per batch, and the
maximum accepted is 200,000. A batch can still return many more object rows,
particularly in crowded fields, so the largest batch is not always the most
practical one.

After the positional query, the pipeline retrieves alternate identifiers for
newly encountered SIMBAD objects, in batches, and caches them in the database.
They allow names such as `M 31` and `NGC 224` to be recognised as the same
object without one query per spectrum.

### 4. Fall back to a name lookup

After the positional searches succeed, observations with no SIMBAD candidate
receive one final lookup of their target names against SIMBAD identifiers:
the ObsCore `target_name`, then the TELTARG `OBJECT` and, when usable,
`TARG.NAME` if they are distinct. Blank and generic names such as `sky` are
skipped. Matches are labelled `target_name_fallback` and always receive `low`
confidence, including when the named object lies outside the search region;
their actual separation is retained. Name lookups are batched and cached for
resume, and never replace positional candidates.

### 5. Rank candidates and choose one best object

Each SIMBAD object is a separate candidate. The names compared with SIMBAD
preferred names and alternate identifiers are the ObsCore `target_name`, the
TELTARG `OBJECT` and, when usable, `TARG.NAME`. Recognised trailing
annotations such as `_offset` are removed to create an additional *base name*
variant; the original name is preserved. Candidates are ranked by:

1. an exact match to one of the names (the ObsCore target name has priority);
2. a match to a base name;
3. normalised separation (distance from the search centre divided by the
   radius); and
4. classification specificity, with a deterministic object-key tie-break.

**Solar-system targets.** When `solar_system_tracking` is 1 and no candidate
is matched by name, the cone results are background objects. The row is
reported as `Solar-system object` with `medium` confidence,
`match_method = solar_system_tracking`, no best object, and the tracking value
in `classification_detail`. A name match, for example a pulsar observed with
differential tracking, is kept. FEROS and HARPS `Sky` exposures may also use
`OFF` tracking, so they receive the same label.

The selected object is then classified and graded as described in
[Grades and labels](#grades-and-labels). This stage uses the ESO and SIMBAD
table results only. It does not fetch FITS headers or make a separate SSA
query.

### 6. Store objects and links

The same object may fall inside several ESO spectra, and each spectrum may
contain several objects. The database therefore stores each ESO observation
once, each catalogue object once, and a many-to-many link for every
object–spectrum pairing. The best-object tables keep the selected SIMBAD record
for provenance.

Completed batches are recorded using deterministic hashes. Rerunning an
unfinished run skips completed work, retries failed service calls, and avoids
duplicate database records.

## Grades and labels

### Confidence

| Grade | When it is assigned |
| --- | --- |
| `high` | The best candidate matches a target name (exact or base form), and no other candidate matches at the same level. |
| `medium` | The cone contains exactly one candidate; or the best candidate lies within 0.5 × radius of the centre and the next candidate is at least 0.25 × radius further out; or the target used solar-system tracking. |
| `low` | Any other row with a best object. Also forced when the SIMBAD alias lists were incomplete, or the match came from the name fallback. |
| `none` | No candidate at all; reported as `Unknown`. |

A `low` row is still the highest-ranked candidate. `medium` from a lone
candidate does not imply a name match: in a wide cone the only object may be
unrelated to the target. Check `match_method` alongside the grade.

### Match method

`match_method` in `observation_best_objects.csv` records why the best object
was chosen:

| Value | Meaning |
| --- | --- |
| `target_name` / `target_name_base` | SIMBAD name matches the ObsCore target name, exactly or after removing an annotation. |
| `teltarg_object` / `teltarg_object_base` | Matches the TELTARG `OBJECT`. |
| `teltarg_targname` / `teltarg_targname_base` | Matches a usable TELTARG `TARG.NAME`. |
| `position` | No name match; chosen by position. |
| `target_name_fallback` | Found only by the name lookup, not in the cone. |
| `solar_system_tracking` | Non-sidereal target; cone results treated as background. |
| `no_catalog_match` | No candidate. |

### Categories

Each best object receives a broad category and a subcategory. The broad
categories are `Star`, `Galaxy`, `Supernova`, `Other transient`,
`Nebula or ISM`, `Star cluster or association`, `Galaxy group or cluster`,
`Compact object`, `Solar-system object`, `Other` and `Unknown`.

The subcategory is a more descriptive SIMBAD type when one exists; otherwise it
repeats the broad category (for example, `Supernova` for SIMBAD `SN*`).
Stellar spectral type and galaxy morphology go in `classification_detail`.
Candidate types keep their status, for example `Candidate supernova`.

## Interpreting results

An object-to-spectrum link means that the catalogue position falls inside the
circular search region used for that ESO spectrum. It does not establish that:

- the object was detected in the spectrum;
- the object was the observer's intended target;
- the object contributes significant flux;
- the catalogue classification is complete or current; or
- nearby SIMBAD entries are different physical sources.

The `max(s_fov / 2, minimum radius)` cone is a simplified prototype
footprint. A production system should validate `s_fov` by instrument and
product type and use the full ESO `s_region` geometry where appropriate.

A spectrum with no SIMBAD match is a valid result. It may reflect a small
footprint, catalogue scope or coverage, or coordinate differences.

The best object is a reproducible ranking of catalogue metadata, not proof of
detection. The complete raw match list remains available for checking and
later reprocessing.

## Command reference

### `run`

A run with every option shown is:

```bash
eso-object-types run \
  --limit 50 \
  --min-radius-arcsec 1 \
  --simbad-batch-size 50000 \
  --simbad-alias-batch-size 10000 \
  --retries 5 \
  --database output/eso_object_types.sqlite \
  --output-dir output \
  --eso-endpoint https://archive.eso.org/tap_obs \
  --simbad-endpoint https://simbad.cds.unistra.fr/simbad/sim-tap
```

| Parameter | Default | Meaning |
|---|---:|---|
| `--limit` | `50` | Number of reduced-spectrum rows requested from ESO ObsCore. This controls the input sample, not the number of catalogue matches, and does not select from `input/`. |
| `--min-radius-arcsec` | `1` | Minimum cone radius in arcseconds. The actual radius is the larger of this value and half of ESO's `s_fov`. |
| `--simbad-batch-size` | `50000` | Maximum number of consolidated search positions uploaded in one SIMBAD request. Valid values are 1 to 200,000. |
| `--simbad-alias-batch-size` | `10000` | Maximum number of uncached SIMBAD object identifiers uploaded in one alias request. |
| `--retries` | `5` | Maximum attempts for each ESO or SIMBAD service call. Retries use `Retry-After` when supplied, otherwise exponential backoff with jitter. |
| `--database` | `output/eso_object_types.sqlite` | Enrichment output database (not an input catalogue). It retains all runs and is the source of truth for reports. |
| `--output-dir` | `output` | Parent directory for run-specific CSV exports and JSONL logs. |
| `--target-keywords-db` | `input/targetkeywords_allp3spectra_20261014T162800Z.sqlite` in this checkout | Prepared TELTARG SQLite, opened read-only. Its corrected J2000 positions become the primary search centres; ObsCore positions are the fallback. Stored with the run, so resumes reuse it. |
| `--tap-only` | off | Ignore TELTARG and search at ObsCore `s_ra`/`s_dec` only (every row `position_source = tap`). Cannot be combined with `--target-keywords-db`. |
| `--resume-run RUN_ID` | none | Resume the named run using its stored configuration. Completed batches are skipped and unfinished or failed batches are attempted again. |
| `--eso-endpoint` | ESO public TAP URL | ESO ObsCore TAP endpoint. |
| `--simbad-endpoint` | SIMBAD TAP URL | SIMBAD TAP endpoint. The current Astroquery adapter requires an HTTPS URL ending in `/simbad/sim-tap`. |

For example, process 5,000 ESO spectra with:

```bash
eso-object-types run --limit 5000
```

Larger runs may take substantial time, especially in crowded fields. Increase
batch sizes cautiously and in accordance with the remote services' usage
policies. Use a fresh database for this SIMBAD-only version; databases from
earlier two-catalogue runs are not supported.

**Progress.** Messages show elapsed time for the current invocation. SIMBAD
batch updates also show the percentage processed, stage elapsed time,
estimated time remaining, and estimated stage finish in your local timezone.
Estimates start after the first new batch and include retry delays; cached
batches on resume do not contribute. Each stage is estimated separately
because later stages depend on the query results.

### Resume a partial run

A fully completed run exits with status `0`. A partial run, where one or more
services or batches failed, exits with status `2`. Copy the printed `run_id`
and resume only the unfinished work:

```bash
eso-object-types run --resume-run 'RUN_ID'
```

The stored configuration is authoritative when resuming; other run options on
the resume command do not replace it. For a custom database, always include
`--database /path/to/enrichment.sqlite`. The saved configuration includes
`output_dir`; use the original launch directory if its paths are relative. A
crash or interruption can leave the status `running`, and completed batches
can still be reused. See the
[recovery guide](docs/first_2m_run.md#diagnose-and-recover) before changing
batch sizes or retrying a large run.

### `report`

Export the CSV files again for the latest database run:

```bash
eso-object-types report
```

This command rebuilds stored best-object results before exporting, so it
writes to the database. It makes no ESO/SIMBAD queries. Stop the pipeline
writer before using it for recovery. Run status is saved before CSV export; if
export fails, the database can already say `completed`. Check the files and
the `run_finish` log event as well as the status.

| Parameter | Default | Meaning |
|---|---:|---|
| `--database` | `output/eso_object_types.sqlite` | Database from which to read the stored results. |
| `--run-id RUN_ID` | latest run | Run to export. |
| `--output-dir` | `output` | Parent directory for the recreated `output/<run_id>/` CSV directory. |

### `dashboard`

Start the read-only spectrum monitor from the repository root and open
<http://127.0.0.1:8765>:

```bash
eso-object-types dashboard
```

| Parameter | Default | Meaning |
|---|---:|---|
| `--database` | `output/eso_object_types.sqlite` | Database to read. An absolute path works from any launch directory. |
| `--port` | `8765` | Local port. |
| `--expected-interval-hours` | none | Enable overdue warnings when no successful run has completed within this interval plus a two-hour grace period. Without it, the dashboard shows data age only. |

The single page shows the latest run's health, results and classifications, an
Aladin sky viewer, searchable spectrum results, filtered CSV downloads, and
run/batch diagnostics, in light or dark themes. Aladin imagery requires
internet access and WebGL; the rest remains usable without the sky viewer.

- **Table.** SQL filters and pagination, 10 rows by default. Choose 50, 100 or
  1,000 rows, or browse All in bounded batches of 1,000; CSV exports stream all
  matching rows. Unchanged summaries, counts and sky layers are cached and
  invalidated when the database or WAL changes. Substring searches and deep
  pages can still be slow on large databases.
- **Sky viewer.** Mellinger colour imagery in stereographic projection,
  querying a padded region around the viewport as you pan or zoom. Coverage
  uses lightly filled, category-coloured HEALPix cells, refining from order 5
  to order 10 as you zoom. Auto and Coverage switch to clickable markers when a
  narrow region contains at most 2,000 distinct positions; dense regions stay
  as coverage until you zoom further. Explicit Points mode is capped at 5,000
  markers. Coverage responses are capped at 12,000 occupied category cells by
  reducing resolution. Cells contain spectrum centres, not footprints.
  Individual source details appear below the viewer.
- **Refresh and runs.** The view refreshes every 30 seconds and follows new
  manual runs, but never runs the pipeline or queries ESO/SIMBAD. Historical
  runs are selectable; the health strip always reports the latest run. Raw
  catalogue metadata and candidate links reflect the current database; best
  classifications are stored per run. Plots show the selected run, and
  cumulative database totals are labelled separately.
- **Limits.** `--expected-interval-hours` monitors freshness only; it does not
  schedule ingestion. Service health reflects recorded calls, not live
  availability or worker liveness. A future incremental pipeline will need a
  cumulative results view. The dashboard never creates or migrates the
  database. Stop the server with Ctrl+C.

## Output reference

```text
output/
├── eso_object_types.sqlite
├── logs/<run_id>.jsonl
└── <run_id>/
    ├── run_summary.csv
    ├── observation_best_objects.csv
    ├── observation_best_object_members.csv
    ├── observations.csv
    ├── observation_objects.csv
    ├── catalog_objects.csv
    ├── catalog_object_aliases.csv
    └── object_types.csv
```

### Services queried

| Service | Role in this pipeline | Tables searched | Query method | Default input batch |
|---|---|---|---|---:|
| ESO | Supplies the reduced-spectrum sample and footprint metadata | `ivoa.ObsCore` | One synchronous ADQL query using `SELECT TOP <limit>` | `--limit`, default 50 |
| SIMBAD | Supplies catalogue object names, alternate identifiers and object types | `basic`, `otypedef`, `ident` and uploaded tables | One spatial join, cached alias batches, and a name fallback | 50,000 positions; 10,000 alias objects |

### `eso_object_types.sqlite`

The complete relational database and source of truth:

| Table | Contents |
|---|---|
| `pipeline_runs` | Run configuration, start and finish times, status, and summary |
| `observations` | One row per ESO data product |
| `run_observations` | ESO products included in each run |
| `object_types` | Normalised type codes and labels, kept separate by catalogue |
| `catalog_objects` | Unique SIMBAD objects |
| `catalog_object_aliases` | Cached alternate identifiers for SIMBAD objects |
| `observation_objects` | Many-to-many object-to-spectrum links and separations |
| `observation_best_objects` | One selected object and canonical classification per spectrum and run |
| `observation_best_object_members` | SIMBAD records supporting each selected object |
| `service_calls` | Batch inputs, attempts, timings, status, and failures |

### `run_summary.csv`

A two-column summary of observation counts, unique search positions, matched
and unmatched observations, catalogue objects, links, service calls, timings,
counts by raw and best-object type, confidence counts, search-position source
(`position_source.teltarg`, `position_source.tap`), alias-cache metrics, and an
extrapolation to two million spectra.

### `observation_best_objects.csv`

One final result per ESO spectrum: the selected object name and key,
`broad_category`, `subcategory`, `classification_detail`, `confidence`,
`match_method`, `target_name_variant`, `separation_arcsec`,
`normalized_separation`, candidate count, runner-up margin, supporting
catalogues and raw catalogue types (see
[Grades and labels](#grades-and-labels)). The final columns repeat the
search-position provenance and TELTARG keywords from `observations.csv`.

### `observation_best_object_members.csv`

The SIMBAD records supporting the selected object. Join to
`catalog_objects.csv` to inspect the original names, positions and types.

### `observations.csv`

One row per ESO spectrum in the run:

- `eso_dp_id`: ESO data-product identifier;
- `target_name`: target name recorded on the ESO product;
- `ra_deg`, `dec_deg`: ESO ObsCore position (`s_ra`, `s_dec`);
- `search_ra_deg`, `search_dec_deg`: cone centre actually searched;
- `position_source`: `teltarg` or `tap`;
- `teltarg_status`, `teltarg_offset_arcsec`: TELTARG `coordinate_status` and
  distance from the ObsCore position, when TELTARG was used;
- TELTARG keywords and flags (see [step 2](#2-choose-the-search-centre-and-radius));
  NULL when there is no TELTARG row or with `--tap-only`;
- `s_fov_deg`, `s_region`: spatial metadata returned by ESO;
- `search_radius_deg`: circular radius actually used;
- `instrument_name`: ESO instrument;
- `access_url`: product access URL; and
- `healpix_order10`: order-10 nested HEALPix index stored for scaling.

### `observation_objects.csv`

The bridge between ESO spectra and catalogue objects: `eso_dp_id`, `catalog`,
`catalog_object_id`, angular `separation_arcsec`, and the runs that first
created and most recently confirmed the link. For a readable joined result,
join `observations.csv` on `eso_dp_id` and `catalog_objects.csv` on both
`catalog` and `catalog_object_id`.

### `catalog_objects.csv`

One row per unique catalogue object linked to an observation in this run:
`catalog`, `catalog_object_id`, `preferred_name`, coordinates,
`primary_type_code`, and spectral type and galaxy morphology when available.

### `catalog_object_aliases.csv`

The cached alternate SIMBAD identifiers used for name matching, so that
conversions such as Messier-to-NGC matches are auditable.

### `object_types.csv`

One row per distinct primary type used by the matched objects: SIMBAD type
code, readable label and description. Use it to decode `catalog_objects.csv`.

### `logs/<run_id>.jsonl`

A structured audit log with the run configuration, batch identifiers,
attempts, timings, row counts, retries, failures and final status. Use it for
troubleshooting and resume checks.

## Testing

The notebook `notebooks/interpret_outputs.ipynb` selects the latest run and
shows service summaries, best-object results, category and confidence counts,
matched names and raw types, archive-style filtering, unmatched spectra,
integrity checks, and the two-million-spectrum estimate.

Run the offline test suite, which uses mock services:

```bash
python -m pytest -q -m 'not live'
```

Run the optional two-spectrum live test against ESO and SIMBAD:

```bash
RUN_LIVE_TESTS=1 python -m pytest -m live -v
```

## Further documentation

- [docs/first_2m_run.md](docs/first_2m_run.md): launch, diagnosis and recovery
  for the two-million-spectrum trial.
- [docs/scaling.md](docs/scaling.md): limitations of the current large trial.
- [docs/eso_archive_feature_plan.md](docs/eso_archive_feature_plan.md):
  proposed production architecture, archive interface, operations, scientific
  validation and open decisions.
- [input/README.md](input/README.md): the prepared TELTARG target database.
- [AGENTS.md](AGENTS.md): instructions for developers and coding agents;
  [CLAUDE.md](CLAUDE.md) points Claude to the same file.
