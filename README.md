# netex-nl-validator

Fast validator for Dutch NeTEx deliveries against the **NeTEx-NL 9.4.0.2** profile
(`specs/`: dienstregeling, flex, voertuigen), built for bulk-checking everything published on
<https://data.ndovloket.nl/netex/>.

**Live report: <https://netex.waarisdetrein.nl>** — regenerated every night at 03:00, scoring each
data owner, linking every finding back to the file it came from and every rule to the paragraph
of the BISON specification that states it, for the profile version that delivery declares.

It validates in three layers:

1. **XML Schema**: the **official CEN NeTEx schema, version 2.0**, structure and its own
   key/keyref constraints (`--xsd-kind constraints`, the default). Deliveries declare
   `PublicationDelivery/@version="ntx:1.1"` but follow 2.0 — `privateCodes` and `FuelType` exist
   only from 2.0 on, and validating against 1.1 reports thousands of deviations per file that say
   nothing about the data. The NL profile XSD is *not* used: BISON publishes it as DEPRECATED and
   states the profile's restrictions as Schematron rules instead, which is layer 2. See
   `netex_nl_validator/schemas/SOURCES.txt`.
2. **Profile rules**: all 151 numbered `q <Profile>.<Frame>.<Element>.<Letter>` rule ids across the
   DRG, FLEX and VEH specs (many are shared between profiles), plus the "… is verplicht"
   cardinalities from the bundled Schematron. That comes to 145 check functions, implemented
   natively in Python rather than by running the Schematron (see
   [Why not run the Schematron?](#why-not-run-the-schematron)).
3. **Deprecations in the NeTEx schema** (`Netex.Verouderd.*`, 95 rules). The schema of layer 1 says
   of a number of its own elements, attributes and enumeration values that they are on the way out
   -- "DEPRECATED - use privateCodes. -v2.0" -- but says it in its documentation, so layer 1
   accepts them without a word. These rules say it, as warnings, which keeps them out of the
   score: a delivery using one is valid today and will need changing. See [What the NeTEx schema
   deprecates](#what-the-netex-schema-deprecates).

Violations are **aggregated per rule per file**: you get a count and a list of example locations
(line number and element id) instead of a million-line log. The counts are always complete;
`--samples` says how many locations are kept per rule per file, and the report gives every one of
them its own row on that finding class's page — see [Reading all of one
finding](#reading-all-of-one-finding).

## Usage

```bash
uv sync
uv run netex-nl-validate --fetch                  # mirror data.ndovloket.nl/netex/ to ./data and validate all
uv run netex-nl-validate data --latest            # newest delivery per operator/partition only
uv run netex-nl-validate data/qbuzz               # a directory
uv run netex-nl-validate some-file.xml.gz --samples 10
uv run netex-nl-validate data --include '^data/(?!test/)' -o report.txt --json report.json
```

Useful options:

| option | |
|---|---|
| `--fetch [--include REGEX]` | download/refresh the NDOV directory tree first (`If-Modified-Since`, parallel) |
| `--global-ids` | check that an id names the same object in every document (off by default, see below) |
| `--latest` | validate only the newest file per operator/partition (158 NDOV files → 52) |
| `-j N` | worker processes. The default is one per CPU, capped at 8 and at 2.5 GB of *available* memory per worker |
| `--rule PREFIX` / `--skip PREFIX` | run only, or skip, rules by id prefix, e.g. `--rule DRG.TimetableFrame` or `--skip DRG.GML --skip XSD` |
| `--xsd netex\|none` | validate against the official CEN NeTEx schema (default), or skip the schema |
| `--netex-version 2.0`, `--netex-xsd PATH` | bundled official schema, or an external one |
| `--xsd-max-mb MB` | validate documents larger than this against the rules only, skipping the schema |
| `--max-size MB` | skip documents larger than this (uncompressed) |
| `--xsd-kind plain\|constraints` | `constraints` (default) adds the schema's key/keyref checks, resolved against the central lists; `plain` checks structure only |
| `--reference PATH` / `--no-reference` | central lists used to resolve references (default: `enum/` and `epiap/` next to the data) |
| `--stop-register PATH` / `--no-stop-register` | the TMI8 `ExportCHB` read for quay and stop place statuses (default: `data-reference/haltes` beside the data) |
| `--format text\|json\|jsonl`, `-o`, `--json PATH` | output format and destination |
| `--samples N` | example violations kept per rule per file, with line number and element id (default 3; the nightly keeps 50) |
| `--list-rules` | print every implemented rule (profile-scoped id, severity, title) and exit |
| `--low-memory` | ~1/3 less memory per document, at the cost of line numbers beyond 65535 (see Performance) |

The exit code is 1 if any document has errors, otherwise 0.

## Reading all of one finding

The report has a page per finding class — every file the class fires in, worst first — and that
page now carries the findings themselves, not just a count per file: one group per delivery,
anchored on that delivery, listing every example the run kept with its line number, element id and
message. The filter at the top of the page works on it, by file, by organisation, or by element
id, and filtering on a file keeps that file's whole group. A document page prints the first three
examples of each class it fires and links to the rest (*alle N voorbeelden*), which lands on that
document's group on the class page.

What "all" means is `--samples`: the counts are complete, the locations are the first N per rule
per file. The nightly keeps **50** (`SAMPLES`, or `netex-nl-nightly --samples`), which is enough
to work from and keeps `findings.json` in the tens of megabytes; the busiest class page is then
about a megabyte of very repetitive rows, some 5% of that over gzip, which the nginx config
switches on. For a single class in a single delivery there is no bound worth keeping:

```bash
uv run netex-nl-validate data/qbuzz --rule DRG.Algemeen.Referenties --samples 100000 --html report
```

## Performance

Throughput comes from lxml/libxml2 (C parser, gzip decompression and XSD validation) plus rules
that each make a single indexed pass over the tree:

* each CompositeFrame is indexed once, in a single C-level `iter(*tags)` pass
* operating-day sets are Python ints used as bitmasks, so the duplicate-journey, overlap and
  dayType-consistency checks over 200k+ journeys are cheap AND/OR operations
* the pipeline avoids libxml2 XPath `//`, which is quadratic on large node sets
* files are processed in parallel, largest first

`--low-memory` additionally drops indentation-only text nodes, which saves about a third of the tree.
It is off by default because it makes libxml2 fall back to a 16-bit line counter: every element past
line 65535 is then reported as being on line 65535.

On an M-series Mac the 613 MB national ARR export validates against the CEN schema in 27 s, and
takes about a minute end to end with the profile rules. The complete NDOV mirror — around 170
documents, 35 GB of XML — takes under an hour on 8 workers.

Schema validation is fast on conforming documents and slow on broken ones, because libxml2
backtracks through its content models for every error: the same file that takes seconds against
NeTEx 2.0 took half an hour against 1.1, which rejects constructs the profile uses. If a pass
crawls, suspect the schema before the data.

### The mirror is exactly what NDOV publishes

`data.ndovloket.nl` is a rolling window, not an archive: an operator publishes a new export and
the previous one disappears from the listing within days. A mirror that only ever downloads keeps
scoring deliveries nobody publishes any more -- on one run 100 of the 177 mirrored files were
withdrawn, 90 of them historical test material and 10 superseded operator exports that still
counted towards the corpus.

So `--fetch --prune on` removes what the listing no longer mentions, which is what the nightly
does: the corpus is exactly the live set. `--prune dry` reports the same files without deleting
anything, and pruning is refused alongside `--include`, since a filtered listing says nothing
about the files it filtered out. Keeping history means keeping a mirror of your own.

### Which file is "latest"?

`--latest` groups files by the operator/partition part of the NDOV filename — date, sequence-number
and profile-version tokens are dropped, so `NeTEx_CXX_AML_20260918_…_9.3.0.xml.gz` and
`NeTEx_CXX_AML_20260922_…` group together, while `NeTEx_CXX_vehicles_…` and `NeTEx_CXX_ANF_…` stay
separate. The directory is part of the key, so `arr/` and `test/arr/` each keep their own newest
file. Within a group the newest file wins, by modification time (the mirror preserves the server's
`Last-Modified`), falling back to the filename.

## Global id uniqueness (off by default)

A NeTEx id is meant to identify one object, not one object per partition. `Algemeen.Uniekheid.Globaal`
checks this across documents: each id gets a fingerprint of its object's type and immediate content,
and an id whose fingerprint differs between two deliveries names two different objects.

**It is not part of the nightly report.** The fingerprint reads two levels of an object, so whether
two deliveries carry the same object or two different ones is a judgement the check makes
approximately -- it separates objects that differ only in which partition's objects they point at,
but a difference it cannot see still reads as a clash. Until that is solid enough to score people
on, run it yourself with `--global-ids`.

Comparison is between deliveries (operator/partition, per `--latest`'s grouping), using the newest
file of each, so an operator editing a notice's text in a later publication of the same partition is
versioning rather than a clash. Re-publishing the same object verbatim is likewise fine.

EBS, for example, numbers notices per partition: `NL:EBS:Notice:3` is a reservation notice in IJV,
"Deze rit rijdt niet op 31 december" in ZW, and a Spijkhopper notice in VPR -- 161 such ids within
EBS alone. The check runs in the parent process and keeps its ids in an on-disk SQLite database, so
a corpus with millions of ids costs disk rather than memory.

## Profile versions

A delivery declares its profile version in `TypeOfFrameRef/@version`, and version-dependent rules
follow that declaration instead of assuming 9.4.0:

* **Coordinates.** The profile used Rijksdriehoek (RD, EPSG:28992) until 9.4.0, whose changelog
  reads *"Gebruik van coordinaten gewijzigd naar WGS-84"*. So RD is correct for 9.3.x and earlier
  and wrong from 9.4.0 on. `CompositeFrame.FrameDefaults.E` judges the declared system against the
  declared version, and `GML.pos.A` / `GML.posList.A` check coordinates against whichever system
  the delivery declares (WGS-84 ranges, or the EPSG:28992 area of use). Geometry distances are
  haversine metres for WGS-84 and plain metres for a projected system.
* **The version itself** is reported once, by `Levering.Profielversie` (a warning), instead of once
  per frame. Each frame's `TypeOfFrameRef/@version` is then checked for *consistency* with the
  delivery, not for equality with 9.4.0.
* **The validity of a delivery** is judged as of its publication date, not today: a file that took
  effect last November was correct when NDOV published it.
* **The filename.** Hoofdstuk 9.1 gives a delivery the name
  `NeTEx_<domein>_<partitie>_<pubdatum>_<ingangsdatum>_<eigen info>.xml.gz`, and asks that what it
  says match the document. `Levering.Bestandsnaam` reads it and `Levering.Bestandsdatums` compares
  `<pubdatum>` with `PublicationTimestamp` and `<ingangsdatum>` with `ValidBetween/FromDate`. The
  vehicles export is the one place the two profile versions lay the name out differently, so either
  layout is accepted; central BISON/DOVA exports are left out, having no settled convention. This is
  what catches `NeTEx_WPD_WPD_20261130_20261131.xml.gz` — there is no 31 November, and the same
  impossible date is stamped through that document as the version of every object in it.

Everything published on NDOV today declares 9.3.0.

## Profiles

Each top-level frame is classified by its `TypeOfFrameRef`:

| profile | detected by | rules |
|---|---|---|
| `DRG` | `NL_TT_BASELINE` | dienstregeling |
| `FLEX` | `NL_TT_BASELINE` with a `NL_TT_SITE` SiteFrame or FlexibleLine | flex |
| `VEH` | `NL_VEHICLES` | voertuigen |
| `REF` | anything else (BISON enumerations, DOVA lists, CHB) | generic rules only (ids, GML, references) |

## Interpretation choices

The specs call the 9.4.0 Schematron rules "input for the validation process, not yet definitive",
and several are ambiguous. These are the choices made here:

* **References** (`Algemeen.Referenties`, not a numbered spec rule). A schema's `xsd:keyref`
  constraints can only see objects present *in the same file*, while spec §12.1 makes bundling
  central data (BISON enumerations, DOVA lists, CHB quays) optional -- so under `--xsd-kind
  constraints` every `TypeOfServiceRef`, `QuayRef` and so on would be a false positive. Both the
  schema's keyrefs and this rule therefore resolve against the document plus the central lists
  NDOV publishes (`enum/`, `epiap/`); only what stays unresolved is reported. Refs into a central codespace whose list isn't
  loaded are skipped, and `External*Ref` is never resolved. `nameOfRefClass` must match the type of
  the referenced object. For stops the register is EPIAP, DOVA's NeTEx export of the CHB; the TMI8
  `ExportCHB` published beside it holds some 8 000 quays, stop places and GroupOfStopPlaces that
  EPIAP does not, and resolving against both would hide a reference to a stop the NeTEx register
  never published. The TMI8 export is read for one thing of its own: the stop statuses
  (`Algemeen.Haltestatus`, below), which EPIAP does not carry.
* **Stops not in service** (`Algemeen.Haltestatus.A/B/C`, not numbered spec rules). §6.1 makes a
  passenger stop a point "waarvoor een QuayCode bekend is in het CHB", coupled in a
  `PassengerStopAssignment`, but says nothing about that code still being in use. The register
  does: a quay is `available`, `plan`, `outofuse` or `expired`, a stop place `available`,
  `adapted` or `expired`. A delivery pointing at an `expired` stop is an **error** (`.A`) -- it is
  not coming back -- and at an `outofuse` one a **warning** (`.B`), because the register does not
  say for how long: that covers a stop closed for roadworks as well as one abandoned years ago.
  A `plan` quay -- built or planned, not in use yet -- is an **error** (`.C`) only when the
  delivery calls there *before* the day the register opens it, which takes the days the journeys
  calling at that stop actually run: all 500 planned quays carry their opening date, 213 of them
  still ahead and nearly all on the December timetable change, and a delivery that spans that
  change legitimately carries them. ARR's national export is valid from 27 November and points at
  107 of them; judged by its `ValidBetween` all 107 would be reported, judged by the days service
  calls there exactly 2 are -- quays that open on 13 December under an `AvailabilityCondition` that
  runs 27 November to 12 December. So `.C` walks `QuayRef` -> `ScheduledStopPoint` ->
  `StopPointInJourneyPattern` -> pattern -> `ServiceJourney` and unions the day bits, skipping the
  walk entirely unless the delivery points at a planned quay. A stop no journey calls at, or whose
  journeys have no operating day, is left to the calendar rules. The statuses exist only in the
  TMI8 `ExportCHB`, so the rules say nothing unless it is mirrored (`--fetch-reference`, or
  `--stop-register`). An expired stop is also absent from
  EPIAP, so `Algemeen.Referenties` reports the same reference as an unknown id; that is left as it
  is, since "the stop was withdrawn, and when" is what an operator can act on. A status counts
  only over the period the delivery is for: the register must have recorded it no later than
  publication -- it says what a status is *now*, and a delivery published before the status last
  changed was right when it was published -- and it must take effect no later than the last day
  the delivery is valid, since a stop that goes out of use after that is in service throughout it
  (for `.C`, that the register did not move the opening date after publication).
  Three quays in the register go out of use on 13 December 2026 and 12 April 2027. The register's
  dates are read in Amsterdam time: it writes instants in UTC, so local midnight on 13 December
  is `2026-12-12T23:00:00Z`, and the date part alone is a day early.
* **ForBoarding/ForAlighting** both default to `true`, as in NeTEx. The spec table (§16.14.3) gives
  `false` for ForAlighting; read literally, that would make almost every real journey pattern
  "without alighting stops".
* **StopPointInJourneyPattern.C/D** are checked as "no alight-only stop before the first boarding
  stop" and "no board-only stop after the last alighting stop". A literal "strictly before" reading
  fails every pattern whose terminals allow both boarding and alighting.
* **Elementidentificatie.A** (`NL:[Codespace]:[ObjectType]:[UniqueValue]` ids, numeric `version`) is
  a *warning*: it is a long-standing convention rather than a hard rule, and no schema
  constrains the id format. `FrameDefaults.A` therefore accepts `BISON:Codespace:X` as well as
  `NL:BISON:Codespace:X`; the missing prefix is left to this one convention warning.
* **ValidBetween.A** (FromDate must be in the future) is a *warning*. It depends on when you run the
  check, and published files are always "in the past".
* **ServiceJourney.C** (dayTypes consistent with ValidDayBits) is a *warning*. The spec itself says
  ValidDayBits take precedence.
* **ServiceJourney.E** (duplicate journeys): the key is LinePlanningNumber (via
  pattern → route → line), JourneyNumber and DataOwnerCode (the id's codespace). Days are taken
  from `IsAvailable=true` conditions minus `IsAvailable=false` ones, clipped to the CompositeFrame's
  ValidBetween.
* **Line.A/B** in the spec repeat the OperationalContext text. They are applied to the Line's own
  `TransportMode`/`TransportSubmode`.
* **Geometry rules** (RouteLink.A/B, passingThrough.A) work in the delivery's CRS: haversine for
  EPSG:4326, Euclidean metres for projected systems such as RD (EPSG:28992). The tolerance is 1 m.
* The `DisplayTextLength` reference accepts both `NL:BISON:` and the older `BISON:` form, because
  the spec's own examples use both.

## What the NeTEx schema deprecates

The NeTEx 2.0 schema has no machine-readable flag for a deprecation: it writes it in the
documentation of an element, attribute, type or enumeration value — `DEPRECATED - use privateCodes
-v2.0` — or only with `-v2.0`, which is how every `order` attribute is marked.
`tools/netex_deprecated.py` reads those notes out of the bundled schema into
`netex_nl_validator/netexdeprecated.json`, and `rules/deprecated.py` turns that into one rule per
item, so each gets its own page in the report and `--rule` can single it out:

| rule | what it reports |
|---|---|
| `Netex.Verouderd.<Element>` | an element the schema deprecates, in the places it deprecates it |
| `Netex.Verouderd.Waarde.<Element>` | an element holding an enumeration value the schema deprecates |
| `Netex.Verouderd.order` | the `order` attribute, which goes in NeTEx 2.0 |

Together they cover 71 elements, 39 deprecated values across 23 elements, and the attribute. The
message quotes the schema's own note, in English, as the schema wrote it; there is no judgement of
our own in this layer, which is why the list is generated rather than maintained.

Three things follow from how the schema states it, and they are choices:

* **Warnings, and so outside the score.** Using a deprecated element breaks nothing today, and the
  NL profile itself still prescribes several of them: `FuelType` is among the children the profile
  makes mandatory on a `VehicleType` (`ResourceFrame.VehicleType` cardinalities), and `order` is
  what a journey pattern's points are read in order by. A score that punished a delivery for
  following the profile would be measuring the wrong thing.
* **Where the schema deprecates it, not everywhere.** The same element name occurs in many places
  in the schema and only some of them carry the note, so each rule also knows the parent elements
  it applies under: `BookingArrangements` is deprecated under a `Call`, not under a
  `FlexibleLine`. For 21 elements the schema deprecates the type itself, and those are reported
  wherever they stand.
* **Against every delivery, whatever version it declares.** The upstream Schematron scopes these
  rules to profile 9.4.1, which is the version that moves to NeTEx 2.0. This validator checks every
  delivery against NeTEx 2.0 already, for the reasons in layer 1 above, so the schema in force is
  the same one whatever the delivery declares — and a producer on 9.3.0 has more use for the
  warning than one who has already migrated, not less.

The rules do not link to a BISON paragraph, and the report labels them **NeTEx-regel** rather than
*profielregel* or *OpenOV-regel*: no BISON specification states them, and they are not ours either.
That is the same standard the **NeTEx 2.0** layer validates against — its notes rather than its
constraints.

Regenerate the list after bundling a different NeTEx schema:

```bash
uv run python tools/netex_deprecated.py 2.0
```

The rule list is ported from `cen_verouderd.py` in
[Reizen-door-Zeeland/netex-validator](https://github.com/Reizen-door-Zeeland/netex-validator),
which generates the equivalent Schematron; the element, parent and value sets match it exactly.

## Why not run the Schematron?

`specs/netex-nl-schematron-v9.4.0RC.zip` is a release candidate, and running it literally gives
wrong answers:

* absolute paths such as `/ntx:VehicleMode` that never match
* frame refs compared against `BISON:…` instead of `NL:BISON:…`
* regex character classes used as alternations (`[petrol|diesel]`)
* a malformed posList regex
* `<assert>` elements outside the Schematron namespace
* roughly half the rules exist only as `TODO` comments

It also needs an XSLT2 engine (Saxon), which is far slower than lxml on 300 MB files. The Python
rules keep the Schematron rule ids and messages (Dutch) so results can be traced back to the spec.

## Nightly run in Docker

```bash
docker compose up -d --build        # validates every night at 03:00 Europe/Amsterdam
docker compose logs -f              # one line per stage, plus the summary of each run
open reports/latest/site/index.html
```

The container mirrors data.ndovloket.nl (including the TMI8 CHB stop register, which is read for
the stop statuses rather than for resolving references), runs both validation
passes and writes `reports/<date>/site/`, with `latest` pointing at the newest run and older runs
pruned after `KEEP_RUNS`. It is one process with no cron daemon: it sleeps until `RUN_AT`, runs,
and sleeps again, so the logs show exactly what happened and a failed run does not stop the
schedule.

| environment variable | | |
|---|---|---|
| `RUN_AT` | `03:00` | local time of the nightly run |
| `TZ` | `Europe/Amsterdam` | timezone that `RUN_AT` is read in |
| `RUN_ON_START` | `0` | `1` also validates immediately when the container starts |
| `NETEX_MAX_MB` | `60` | documents above this skip the official NeTEx schema (see Performance) |
| `KEEP_RUNS` | `14` | dated report folders to keep |
| `SAMPLES` | `50` | example findings kept per rule per file, listed in full per finding class |
| `JOBS` | from CPU and free memory | worker processes |

`docker run --rm -v netex-data:/data -v ./reports:/reports netex-nl-validator once` does a single
run and exits, for Kubernetes CronJob or the host's own scheduler. Give it ~8 GB: a 330 MB export
needs about 2 GB per worker while it is in memory.

Outside Docker the same pipeline is `uv run netex-nl-nightly --data-dir data --out-dir reports`.

## Layout

```
netex_nl_validator/
  cli.py            command line, parallel execution, text/JSON reports
  fetch.py          NDOV directory mirroring
  loader.py         .xml / .xml.gz / .zip handling, parser settings, filenames (hoofdstuk 9.1)
  xsd.py            both schema layers + message normalisation for aggregation
  reference.py      central reference data (BISON/DOVA lists, EPIAP stop register, CHB statuses)
  context.py        per-CompositeFrame index, geometry, date/duration helpers
  validate.py       profile detection, per-document orchestration
  pipeline.py       the nightly run: fetch, two validation passes, HTML report
  globalids.py      cross-file id uniqueness (on-disk SQLite)
  specindex.py      rule -> specification paragraph, per profile version
  specindex.json    that index, built from specs/ by tools/spec_index.py
  netexdeprecated.json  what the NeTEx schema marks as deprecated, built from schemas/netex/
                    by tools/netex_deprecated.py
  htmlreport.py     the report site: scores per data owner, one page per document and
                    one per finding class, listing the files it affects and every
                    finding of that class the run kept
  rules/            profile rules, one module per frame group
  rules/deprecated.py  one rule per item the NeTEx schema deprecates, from netexdeprecated.json
  schemas/netex/    official CEN NeTEx schema (1.1, 1.2) -- the default XSD layer
tools/spec_index.py builds specindex.json from the PDFs in specs/ (needs pdftotext)
tools/netex_deprecated.py  builds netexdeprecated.json from the bundled NeTEx schema
tests/              a conformant sample delivery + mutation tests that must trigger specific rules
Dockerfile          nightly container (python:3.13-slim, no build toolchain needed)
docker/entrypoint.sh  "schedule" (waits for RUN_AT) or "once"
docker-compose.yml  volumes for the mirror, the CHB reference data and the reports
```

Run the tests with `uv run pytest`.

## Licence

The code is MIT (see `LICENSE`). The bundled CEN NeTEx schemas are GPL-3.0 and the NeTEx-NL
profile schemas and specifications belong to Platform BISON / DOVA; `NOTICE` records the terms of
each and why they are included.
