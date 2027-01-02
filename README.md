# plexscripts

`plexscripts` is a collection of Plex library administration tools consolidated around the `plexadm` CLI. The tool reads Plex connection details from `~/.plexconfig.ini`, connects with `plexapi`, and performs listing, tagging, collection maintenance, studio updates, writer updates, and batch processing for one Plex library.

Most commands mutate Plex immediately. There is no global dry-run mode yet.

### Stash Reconcile

`plexadm stash reconcile` scans Stash (including phash generation), then runs Stash Clean before
matching Plex items to Stash scenes by file path on a full-library reconcile. Scanning first lets
Stash update scene paths when files have moved inside the configured library; Clean then removes
database records for files that are no longer present. The underlying media files are not deleted.
Stash Clean is skipped for partial Plex scopes selected with `--limit`, `--path`, or
`--added-in-last-days`, because Clean affects the entire Stash library. `--skip-scan` skips only
the scan; Clean still runs on a full-library reconcile. Stash storage must be available for the
operations that run.

For each unambiguous path match, reconcile stores the configured Plex server's `ratingKey` in
the Stash scene custom field `plex_rating_key` as a decimal string. The key is a lookup hint;
path matching remains authoritative. A later reconcile replaces a changed key, while a scene
without a current Plex path match keeps its existing value. There is no global stale-key cleanup.
To find a scene from Plex, use Stash's custom-field filter and pass the key as a string:

```graphql
query ScenesByPlexRatingKey($key: Any!, $page: Int!) {
  findScenes(
    scene_filter: {
      custom_fields: [{field: "plex_rating_key", value: [$key], modifier: EQUALS}]
    }
    filter: {page: $page, per_page: 200}
  ) {
    count
    scenes { id custom_fields }
  }
}
```

Page through all results because a key can identify more than one Stash scene. The key belongs to
one Plex server and may become stale if Plex removes an item while its file remains in Stash;
resolve the key on the configured server and verify the path when correctness matters.

Keep the Plex library unchanged until reconcile completes. Reconcile checks the library item
count and unique rating keys, but the APIs do not provide a transactional Plex snapshot. Partial
scopes (`--limit`, `--path`, or `--added-in-last-days`) read the full Plex listing once to detect
shared paths, adding one library-wide read. Items without usable rating keys are skipped, and
their paths block updates to other items. If more than one Plex item can own a matched Stash
scene, all affected items are skipped. A Plex item with no descriptive metadata still updates
the key only. When several Stash scenes match one Plex item, reconcile merges them only if their
non-plexadm custom fields can be combined without conflicting values; on conflict it leaves the
scenes separate and writes the key to each scene.

`scripts/mass_process.sh` first runs `plexadm library scan`, which starts a scan of the
configured Plex section and waits for that scan to finish. It then waits five minutes so Plex
can analyze newly discovered media before continuing with its tagging steps (change the wait with
`--sleep SECONDS`, described below). The script then
runs a full reconcile after its Plex tagging steps, then runs
`plexadm stash backfill-tags` against the refreshed Stash tags before updating review
collections. Stash storage must be available whenever the full mass-processing script runs. If
either Stash command fails, the script stops before subsequent backfill or review updates.

To run without Stash (for example, when it is down or its storage is unavailable), pass
`--no-stash`:

```bash
bash scripts/mass_process.sh --no-stash
```

This skips `stash reconcile`, `stash backfill-tags` and the second `copy_collections.sh` run
(which only picks up backfill additions), and records the inventory snapshot with
`--no-stash-ids`, so that snapshot has no Stash scene ids. All other steps, including the review
collections, still run. The backfill review and report files are left as the last full run wrote
them.

To change the wait after the library scan, pass `--sleep` with a whole number of seconds
(default `300`; `0` for no wait). `--sleep=SECONDS` works too, and it combines with
`--no-stash` in either order:

```bash
bash scripts/mass_process.sh --sleep 60
bash scripts/mass_process.sh --no-stash --sleep 0
```

The wait is skipped entirely when `PLEXADM_DRY_RUN` is on, with or without `--sleep`. A missing
or non-numeric `--sleep` value, or any other argument, is rejected with exit status 2 before
anything runs.
The backfill review JSON and markdown report are written under `PLEXADM_REFERENCE_DIR`. In a
checkout, `scripts/plexadm-env.sh` points it at the checkout's `reference/`; installed scripts
fall back to `/usr/local/share/plexadm/reference`, matching the other helper scripts.
Generated backfill reports and review data are ignored by Git and remain local to that reference
directory.

## Configuration

Create `~/.plexconfig.ini` with a `[default]` section:

```ini
[default]
plexHost = 192.168.1.10
plexPort = 32400
plexToken = your-token
plexSectionName = Your Library Name
plexSection = optional-section-id

[logging]
sink = file

[logging.file]
path = ~/.plexadm/audit.jsonl
max_bytes = 10485760
backup_count = 10
```

You can use another config file with `--config PATH` on Plex-backed subcommands.

Every successful, non-dry-run Plex mutation is appended as a structured audit event. Exactly one audit sink is active. The default `file` sink uses size-based rotation and works without adding a `[logging]` section to an existing config. Available sinks are `file`, `syslog`, `journal`, and `opensearch`:

```ini
[logging]
sink = opensearch

[logging.syslog]
address = /dev/log
facility = user

[logging.journal]
identifier = plexadm

[logging.opensearch]
url = https://opensearch.example.com:9200
index = plexadm-audit
username = plexadm
password = your-password
verify_tls = true
```

For remote syslog, set `address = host:port`; Docker containers generally do not have `/dev/log`. The journal sink is primarily for bare-metal runs and may need the host's `/run/systemd/journal` mounted in a container. It also requires the optional dependency `pip install systemd-python`, which is intentionally not installed by default. Journal, syslog, and OpenSearch retention are managed by those systems; only the file sink handles its own rotation and retention.

Every audit event carries a `level` (`INFO`, `WARNING`, or `ERROR`), which is mapped to the matching native severity on the syslog and journal sinks (e.g. an `ERROR` event reaches syslog at the `err` priority, not `info`). Plex mutations are logged at `INFO`. In addition to mutations, plexadm logs two non-mutation event types to the same sink: any uncaught exception during a command is logged at `ERROR` (`action = "error"`), and a `Ctrl-C` interrupt is logged at `WARNING` (`action = "interrupted"`) — both so a crashed or aborted run leaves a trace instead of only a stderr message.

### Inventory (`plexadm inventory`)

Distinct from audit logging, which only records what plexadm itself did: `plexadm inventory snapshot` records what the library's collection membership actually looks like right now, regardless of what changed it. `plexadm inventory diff` compares two snapshots and reports every video whose collections changed, cross-checking the audit trail (when it's on the `opensearch` sink) for a matching event - a change with none is flagged `UNATTRIBUTED`, meaning something other than plexadm changed it (a stray Plex Web edit, an agent, etc.).

Requires its own `[inventory]` section, independent of the `[logging]` sink choice:

```ini
[inventory]
url = https://opensearch.example.com:9200
index = plexadm-inventory
username = plexadm
password = your-password
verify_tls = true
```

```bash
plexadm inventory snapshot
plexadm inventory diff
```

`scripts/mass_process.sh` records an inventory snapshot at the end of each run, after its
Plex and Stash synchronization steps.

### Library export and suggestions (`plexadm catalog`)

Both commands are read-only: neither changes Plex, a reference file or a script.

```bash
plexadm catalog export     # reference/library_export.json, about 20 seconds
plexadm catalog suggest    # reference/taxonomy_suggestions_<timestamp>.md, no Plex access
```

`export` writes one JSON file for later analysis and changes, so they don't have to requery the
API:

- `videos`: rating key, guid, title, sort title, studio, date added, duration, file paths,
  writers (`id`, `name`) and stored collections (`id`, `rating_key`, `title`)
- `collections`: every collection, with `rating_key`, `tag_id` (the id smart filters use), smart
  flag, item count and, for smart collections, the filter URI. Videos never list smart collections.
- `writers`: `id`, `name` and video count

This differs from `plexadm inventory`, which records names and titles in OpenSearch to detect
drift and holds no ids, smart flags or filter definitions.

`suggest` reads the export plus the writer files in the reference directory and writes a new
report on each run:

| Section | What it suggests |
| --- | --- |
| Trans MTF | Writers on Trans MTF videos missing from `writers_trans_mtf.txt` with no female-only or mixed female/male composition (an empty composition doesn't count) |
| Redheads | Writers missing from `writers_redhead.txt` (a different hair color on solo content rules one out), and an audit of the listed names |
| Redhead Exclusive | Videos whose two or more writers are all listed redheads with no other hair color tagged, those that would join if the suggested names were listed, and those a hair tag leaves out |
| Title patterns | Additions to `set_tags_based_on_title.sh` for regular `01:` collections (`--min-members`, default 50) |
| No composition | Videos with multiple writers, or one writer, and no composition |
| Title checks | Further title terms for `77: Misc Review: No Composition Title Checks` |

`99: LOCKED` videos are left out of every analysis. "Solo content" means the
`01: Composition: Solo` collection, whatever the writer count. The single- and multiple-writer
sections go by writer count. The
reference directory is `--reference-dir`, else `PLEXADM_REFERENCE_DIR`, else `reference/` (in the
current directory or the checkout). Outside a checkout, writer files are read from the installed
`/usr/local/share/plexadm/reference`, while the export and reports go to `./reference`. Both
output files contain real writer names, so keep them out of git (`reference/` is ignored).

#### How Plex matches titles

`collection add-search` and smart-filter `title` terms are not substring searches. Each word of a
pattern must start a word of the title, in order, with gaps allowed: `ass` matches "Asshole",
`tight ass` matches "Tight Little Ass", and `throat` does not match "Deepthroat". Leading spaces
do nothing, and a trailing space only excludes a title that ends in the word, so `" Oil "` still
matches "Oily". This was established against the live server.

## Install

Install local development dependencies into `.venv/`:

```bash
make install
```

Run the CLI from the repository:

```bash
./bin/plexadm --help
```

Install the command, shell helpers, and reference data under `/usr/local`:

```bash
sudo make install-system
```

That installs:

- `/usr/local/bin/plexadm`
- `/usr/local/lib/plexadm/.venv` (isolated runtime dependencies)
- `/usr/local/bin/plexadm-scripts/*.sh`
- `/usr/local/share/plexadm/reference`
- bash, zsh, and fish completion definitions in their system completion directories

## Shell Completion

`plexadm` supports command, subcommand, option, collection, studio, and writer
name completion through `argcomplete`. A system install registers completion for
bash, zsh, and fish automatically. For a development checkout, add the command
for your shell to its startup file:

```bash
# zsh (~/.zshrc) or bash (~/.bashrc)
eval "$(register-python-argcomplete plexadm)"
```

```fish
# fish (~/.config/fish/config.fish)
register-python-argcomplete --shell fish plexadm | source
```

Collection, studio, and writer suggestions come from a local cache so pressing
Tab never waits for Plex or fails when Plex is unavailable. Seed or refresh it
after library changes with:

```bash
plexadm completion refresh-cache
```

This writes `~/.plexadm/completion-cache.json`. Run the refresh command
periodically (manually or with your system scheduler) if you want newly added
names to appear in completion results.

## Docker

Build and run the default mass process:

```bash
docker compose up --build
```

The compose file mounts:

- `~/.plexconfig.ini:/root/.plexconfig.ini:ro`
- `/mnt/myzmirror/plexscripts/audit:/root/.plexadm:rw`
- `./reference:/app/reference:rw`

The audit mount preserves the default file sink's JSONL files when a container is removed. Adjust the host path to suit the deployment.

Override the default command with a shell:

```bash
docker compose run --rm plexadm bash
```

Run one command directly:

```bash
docker compose run --rm plexadm plexadm list collections
docker compose run --rm plexadm bash scripts/set_tags_based_on_title.sh
```

`restart` is set to `"no"`.

## Development

Normal validation flow:

```bash
make lintfix && make lint && make test
```

Targets:

- `make install`: create `.venv/` and install `requirements-dev.txt`
- `make lintfix`: run `ruff format` and `ruff check --fix`
- `make lint`: run ruff, mypy, shell syntax checks, shellcheck if installed, and hadolint. If hadolint is not installed, it runs via Docker.
- `make test`: run pytest with coverage and write `coverage.xml` for Codecov
- `make install-system`: install command and scripts to `/usr/local`

The GitHub Actions Docker workflow builds on pull requests and pushes to GHCR on `main`, version tags, and manual dispatch.

## Command Overview

Top-level command groups:

```bash
plexadm list ...
plexadm collection ...
plexadm studio ...
plexadm writers ...
plexadm smart-collections ...
plexadm tools ...
plexadm top ...
plexadm catalog ...
```

All Plex-backed subcommands support:

```bash
--config PATH
```

## Listing Commands

### Videos

List all videos:

```bash
plexadm list videos
```

Filter videos by title text, prefix, or regex:

```bash
plexadm list videos --title "pattern"
plexadm list videos --startswith "Alice"
plexadm list videos --regex "Scene #[0-9]+"
```

Use Plex search by title:

```bash
plexadm list videos --search-title "pattern"
```

List videos by collection, studio, writer, or missing studio:

```bash
plexadm list videos --collection "76: UNRATED"
plexadm list videos --studio "Studio Name"
plexadm list videos --writer "Writer Name"
plexadm list videos --no-studio
```

Find titles that do not contain the expected ` - ` separator:

```bash
plexadm list videos --no-title-spaces
```

Force reload while listing all videos:

```bash
plexadm list videos --reload
```

### Collections

List collections with item counts:

```bash
plexadm list collections
```

List collection names without loading video counts:

```bash
plexadm list collections --no-count
```

Filter collection titles:

```bash
plexadm list collections "01: Category:"
plexadm list collections "03: Star:"
```

Combine a pattern with `--no-count` to list only matching collection names:

```bash
plexadm list collections --no-count "01: Category:"
```

### Studios

List studios with counts:

```bash
plexadm list studios
```

Filter studios:

```bash
plexadm list studios "Tushy"
```

### Writers

List writers with counts across the library:

```bash
plexadm list writers
```

List writers appearing in a collection:

```bash
plexadm list writers --collection "01: Category: Solo"
```

List writers appearing under a studio:

```bash
plexadm list studio-writers "Studio Name"
```

Mark every video with an exact matching writer tag as watched (case-insensitive):

```bash
plexadm watchall writers "00 Rin" Rolyat
```

Already watched videos are skipped. Add `--dry-run` to preview the videos that would be marked.

Mark every video currently in a regular or smart collection as watched:

```bash
plexadm watchall collection "01: Composition: Solo"
```

Already watched collection members are skipped; `--dry-run` previews the changes.

### Special Lists

Special list kinds:

- `uncategorized`
- `uncollected`
- `merged`
- `potential-indie`
- `multi-f-without-category`
- `no-composition`
- `no-hair`
- `duplicates`

Examples:

```bash
plexadm list special uncategorized
plexadm list special no-hair
plexadm list special uncollected
plexadm list special duplicates
```

`duplicates` prints the title of every video Plex flags `duplicate=true` (multiple file
versions attached to one item), followed by each file's path with the `/data/` prefix
replaced by `--base-dir` (default: `/mnt/myzmirror/plexdata/`). For sizes, durations,
resolutions, and a delete recommendation instead of just paths, use
[`plexadm tools dupes-report`](#tools).

### Renames

List videos whose filename does not match their Plex title:

```bash
plexadm list renames
plexadm list renames "TUSHY"
```

Override the base directory prefix stripped from file paths (default: `/data/NSFW Scenes/`):

```bash
plexadm list renames --base-dir "/other/path/"
```

Message, Post, PPV, and titles containing `?` are excluded automatically.

This command only reports; it never mutates anything. To generate a `mv` script from the same
underlying data, use [`plexadm tools rename-gen-script`](#tools) instead.

## Collection Commands

These commands add or remove collection membership immediately.

### Add By Title Scan

Scan every title locally and add matching videos to a collection:

```bash
plexadm collection add-title "01: Category: Anal" "Anal"
```

Match title prefix instead of substring:

```bash
plexadm collection add-title "02: Independent Content" "Alice" --startswith
```

Skip scene-style titles:

```bash
plexadm collection add-title "02: Independent Content" "Alice" --skip-scenes
```

### Add By Plex Search

Use Plex search filters to add title matches not already in the collection:

```bash
plexadm collection add-search "01: Category: Anal" "Anal"
plexadm collection add-search "01: Theme: Fauxcest" "daddy" "step brother" "step dad"
```

Multiple patterns are OR-combined in one Plex search request, so a video matching one or more patterns is
added once. This is what `scripts/set_tags_based_on_title.sh` uses to combine repeated searches for the same
collection and reduce Plex API calls.

### Add By Writer

Scan titles for a writer pattern, confirm the Plex writer exactly matches, then add to a collection:

```bash
plexadm collection add-writer "01: Composition: Solo" "Writer Name"
```

Add all videos matching any writer in a file:

```bash
plexadm collection add-writers "01: Composition: Solo" reference/writers_solo.txt
```

Writer files are newline-delimited. `--single-writer-only` skips videos with more than one credited
writer. For Solo, use the dedicated command below, which also skips videos already assigned to any
other `01: Composition:` collection or to `01: Activity: Lesbian`:

```bash
plexadm collection add-solo reference/writers_solo.txt
```

Add videos that credit two or more writers who are all in a file:

```bash
plexadm collection add-exclusive-writers "01: Theme: Redhead Exclusive" \
  reference/writers_redhead.txt --hair-color Red
```

`--hair-color Red` also skips videos tagged with any `01: Hair:` collection other than Red,
`Unknown` included. The command creates the regular collection when needed and only ever adds, so
videos added by hand stay, and a member that stops qualifying stays until removed by hand. It
refuses a smart collection, never changes `99: LOCKED` videos, and never counts `TBD` or `Unknown`
as a listed writer. `mass_process.sh` runs it after the Stash backfill, so hair tags are in place
first. As a `01:` collection, `stash reconcile` also pushes it to Stash as the tag
`Theme: Redhead Exclusive`.

### Copy Between Collections

Copy membership from one collection to another:

```bash
plexadm collection copy "01: Category: Deepthroat" "01: Category: Blowjob"
```

Only videos not already in the target collection are added. The source can be a regular or a smart
collection; for a smart one, the videos its filter matches at that moment are copied.

### Smart Collections In Commands

A smart collection is a saved filter: videos cannot be added to or removed from it, and a Plex
`collection` filter that names one matches nothing. So:

- A command that would change the members of a smart collection (`copy` and `copy-studio` targets,
  the `add-*`, `sync-*` and `remove-title` commands, both sides of the writer PPV retarget) fails
  with an error. The exceptions are `sync-no-composition` and `sync-no-hair-color`, which replace a
  smart target with a regular collection, as described under their own sections.
- `add-search --exclude-collection` and `--exclude-collection-prefix` skip the members of smart
  collections too. An `--exclude-collection` name that does not exist is an error.
- `add-duration --filters` and `smart-collections clone --add-filter` refuse a filter naming a smart
  collection.

### Copy Studio To Collection

Add all videos from a studio to a collection:

```bash
plexadm collection copy-studio "Tushy" "01: Category: Anal"
```

### Tag A Studio By Writer Count

For a studio whose writers are the women only, with one man in every scene:

```bash
plexadm collection add-studio-headcount "Angels Love"
```

| Credited writers | Added to |
|---|---|
| 2 | FFM |
| 3 | FFFM, Reverse Gangbang, Orgy |
| 4 or more | Reverse Gangbang, Orgy |

It only adds. A video with fewer than 2 credited writers is bad data: it gets nothing, and after
tagging the rest the command names it and exits non-zero. That stops `copy_collections.sh`, and
`mass_process.sh` with it, leaving the error as the last thing in the output. Fix the writers and run
again. Videos with a `TBD` writer are counted and listed.

### Remove By Title

Remove matching videos from a collection:

```bash
plexadm collection remove-title "01: Category: Example" "pattern"
```

### Add Short Videos

Add videos shorter than 90 seconds by default:

```bash
plexadm collection add-short "01: Category: Short Videos"
```

Set a different duration threshold in milliseconds:

```bash
plexadm collection add-short "01: Category: Short Videos" --max-duration-ms 120000
```

### Add Vertical Videos

Add videos where media height is greater than width:

```bash
plexadm collection add-vertical "01: Category: Vertical Video"
```

### Sync Unrated Collection

Add unrated videos and remove rated videos:

```bash
plexadm collection sync-unrated "76: UNRATED"
```

The default collection is `76: UNRATED`:

```bash
plexadm collection sync-unrated
```

### Sync No-Studio Collection

Add videos with empty studio and remove videos that now have a studio:

```bash
plexadm collection sync-no-studio "75: NO STUDIO"
```

The default collection is `75: NO STUDIO`:

```bash
plexadm collection sync-no-studio
```

### Add PPV Collection

Add videos whose filename matches `*- PPV *`. Plex has no native filter for filename/file path, so
the match happens in Python against each media part's filename rather than as a Plex search
filter. Add-only: a filename no longer matching the pattern (e.g. after a manual rename) doesn't
mean the video stopped being valid PPV content, so existing members are never removed:

```bash
plexadm collection add-ppv "01: Category: PPV"
```

The default collection is `01: Category: PPV`:

```bash
plexadm collection add-ppv
```

### Lock Titles

Lock the title and sort title fields for every item in a collection to their current values, so
agent refresh/matching can't silently overwrite a manually-picked title (e.g. merged-duplicate
items whose title was chosen by hand from among several release names):

```bash
plexadm collection lock-titles "00A: DUPES"
```

Applies even to `99: LOCKED` items: it only locks each field to whatever value it already has,
so it preserves existing metadata rather than altering it, unlike the collection-membership
changes that guard exists to block.

### Rename Categories (one-time taxonomy migration)

Renames existing `01: Category:` collections into the emerging Activity/Composition/Cumshot/
Prop/Theme/Attributes taxonomy, per the hand-classified table in
`plexadm.stash_backfill_tags._EXISTING_CATEGORY_RENAMES` (the same table
`plexadm stash unmapped-tags`'s rename-suggestions section is built from). Only renames
collections that actually exist; anything left unclassified (format tags, a likely studio name,
etc.) is untouched.

Composition collections (Solo, MMF, FFM, Orgy, ...) and Lesbian are skipped by default -
`plexadm stash backfill-tags` matches these against Stash tags by exact name, so renaming them
here without also renaming the matching Stash tags would silently break that matching:

```bash
plexadm collection rename-categories --dry-run
plexadm collection rename-categories
```

Pass `--include-composition` once the corresponding Stash tags have a matching rename in place.
`plexadm stash rename-tags` renames the Stash side (`Category: Solo` → `Composition: Solo`, etc.)
via GraphQL - run it, then update `GROUP_SINGLE_FEMALE`/`GROUP_MULTI_FEMALE_HEADCOUNT`/
`GROUP_MULTI_FEMALE_ACTIVITY` in `stash_backfill_tags.py` to the new names in the same change,
before passing `--include-composition` here:

```bash
plexadm stash rename-tags --dry-run
plexadm stash rename-tags
```

**Status: complete.** All `01: Category:` collections have been migrated except the 4 left
deliberately unclassified (Beautiful Agony, Non-Sexual, Short Videos, Vertical Video) and PPV.
The commands above remain as the documented procedure in case a newly-added collection ever
needs the same treatment.

**This is a one-time migration, not part of `mass_process.sh`.** `scripts/rename_categories.sh`
wraps it with logging (defaults to a dry-run preview; pass `--apply` to actually rename). Every
other script that references a renamed collection by its old name
(`set_tags_based_on_title.sh`, `copy_collections.sh`, `set_tags_based_on_writers.sh`,
`mass_process.sh`) was updated to the new names in the same change that added this command - run
the rename before the next `mass_process.sh` run, or those will fail to find their target
collections.

### Sync Cumshot Absent Review Collection

Add every video with no Cumshot collection (Facial, Bukkake, Cum In Mouth, ...) to a review
collection, and remove anything that no longer matches. Only three things are excluded besides
videos that already have a cumshot: `01: Composition: Solo` and `01: Composition: Female Only` (no
male performer, so no cumshot to have) and `01: Category: Non-Sexual`. FF Only and FFF+ are covered
by Female Only, so copy them into it first (`scripts/copy_collections.sh` does, and
`mass_process.sh` runs it again after the Stash backfill, before this review is populated). Lesbian
is an activity that also happens in scenes with men, so it excludes nothing:

```bash
plexadm collection sync-cumshot-absent "77: Misc Review: Cumshot Absent"
```

The default collection is `77: Misc Review: Cumshot Absent`:

```bash
plexadm collection sync-cumshot-absent
```

### Sync Missing Composition And Hair-Color Reviews

Maintain `77: Misc Review: No Composition` with videos that belong to none of the current
`01: Composition:` collections, excluding `01: Category: Non-Sexual`. Maintain
`77: Misc Review: No Hair Color` with videos that belong to none of the current `01: Hair:`
collections, also excluding `01: Category: Non-Sexual`:

```bash
plexadm collection sync-no-composition
plexadm collection sync-no-hair-color
```

These are regular collections so other smart collections can refine their membership. The
hair-color command also keeps `77: Misc Review: No Hair Color (Indie)` as a smart collection
filtered by membership in the regular No Hair Color collection and the `Independent` studio.
Both commands discover category collections by prefix each time they run, so newly added
composition and hair-color collections are included automatically. `mass_process.sh` runs both
commands after its optional Stash backfill and collection-copy step.

If a target already exists as a smart collection, the command replaces it with a regular
collection. It stops without replacing a target that currently contains any `99: LOCKED` videos,
because deleting the smart collection would change those videos' memberships.

`mass_process.sh` also keeps `70: Single Writer without Composition` holding the videos that credit
exactly one writer, have no `01: Composition:` collection and are not Non-Sexual:

```bash
plexadm collection sync-single-writer-no-composition
```

It adds and removes, and leaves `99: LOCKED` videos alone. Smart filters cannot count writers, so
the target must be a regular collection; unlike the two commands above, this one never replaces a
smart collection of that name. The smart collection that only finds `TBD` writers is
`70: Single Writer without Composition (TBD)`.

Likewise, `70: Multi Writer without Composition` holds the videos that credit two or more writers,
have no `01: Composition:` collection and are not Non-Sexual:

```bash
plexadm collection sync-multi-writer-no-composition
```

It behaves as the single-writer command does. Videos that credit no writer are in neither
collection.

## Composition and Activity Taxonomy

`01: Composition:` collections say who is in a scene. `01: Activity: Lesbian` says there is
girl-girl activity, so it can sit beside FFM, FFFM, Orgy, Reverse Gangbang and so on.
`scripts/copy_collections.sh` copies FF Only and FFF+ into Female Only, then FF Only, FFF+ and
Female Only into Lesbian. It also copies the all-female studios into Lesbian and Female Only.

Rules that only guess from a studio, a title or a Stash tag (`collection copy-studio`,
`collection add-search` and `stash backfill-tags`) can be told to skip a video that already holds
something conflicting with the target (see below), printing a `Not adding ...` line. This guard is
**off by default**. Turn it on for one run with `PLEXADM_COMP_CONFLICT_GUARD=1`, for example
`PLEXADM_COMP_CONFLICT_GUARD=1 scripts/mass_process.sh`, or for good in the config file:

```ini
[rules]
comp_conflict_guard = true
```

The environment variable wins when both are set. With the guard on, removing a membership to resolve
a conflict sticks, as long as the membership you keep is one that conflicts with it. With it off,
use `99: LOCKED` to stop a rule adding something back. `collection copy` is never guarded: it copies
what a video is already tagged as, so a contradiction there is meant to show up for review.

Plex rejects (HTTP 400) every addition to a regular collection that has stayed empty long enough
for Plex to clean up the database tag behind it. plexadm recreates such a collection with the new
items; it has no members to lose, but hand-set artwork or a summary would be.

## Review Collections

Review collections share the `77:` prefix, and every `77:` collection is ordered by title, whether
regular or smart: plexadm applies that when it creates one or renames one onto the prefix.
`77: Misc Review:` holds the one-off reviews, `77: Comp Review:` the composition conflicts below.

## Composition Review Collections

`77: Comp Review:` collections surface videos whose memberships contradict each other. All of them
are sorted by title. The pairs are defined in `plexadm/comp_review.py`: every two compositions
conflict except these:

| Compatible | With |
|---|---|
| Female Only | FF Only, FFF+, Orgy, Twosome |
| Orgy | Gangbang, Reverse Gangbang, FFFM, FFF+, Female Only |
| Reverse Gangbang | FFFM, Orgy |
| Twosome | MF Only, TF Only, FF Only, Female Only |

Lesbian conflicts with Solo, MF Only, TF Only, MMF, TTF and Gangbang. Solo conflicts with Female
Only, so a solo video that is also in Female Only (and therefore Lesbian) shows up for review.

One smart collection exists per conflicting pair, named like `77: Comp Review: Solo/MF Only`.
Create any that are missing (not part of `mass_process.sh`):

```bash
plexadm collection create-comp-reviews --dry-run
plexadm collection create-comp-reviews
```

Two regular collections are kept in sync by `mass_process.sh`, adding and removing:

```bash
# '77: Comp Review: All Conflicts' - every video in any conflicting pair
plexadm collection sync-comp-conflicts

# '77: Comp Review: FFF Only Orgy' - FFF+ and Orgy with fewer than 4 writers and no TBD writer
plexadm collection sync-fff-orgy-review
```

`99: LOCKED` videos are never added to or removed from these two, though the smart collections
still list them.

## Studio Commands

These commands update Plex studio fields immediately.

### Set Studio By Title Pattern

Set a studio on title matches that do not already have a studio:

```bash
plexadm studio set-title "Studio Name" "pattern"
```

Require the pattern to match an exact Plex writer too:

```bash
plexadm studio set-title "Independent Content" "Writer Name" --require-writer
```

Skip scene-style titles:

```bash
plexadm studio set-title "Independent Content" "Writer Name" --skip-scenes
```

### Set Independent Studio

Shortcut for independent content. It requires exact writer match and skips scenes:

```bash
plexadm studio set-independent "Writer Name"
```

### Bulk Set Independent

Use a newline-delimited writer file:

```bash
plexadm studio bulk-independent reference/writers_indie.txt
```

### Rename Studio

Rename studio values across matching videos:

```bash
plexadm studio rename "Old Studio" "New Studio"
```

## Writer Commands

### Set Writers From Titles

Parse writer names from the title prefix before the first ` - ` and add missing Plex writers:

```bash
plexadm writers set-from-titles
```

Example title format:

```text
Alice, Bob - Example Title
```

### Set Writers And Sync Smart Collections

Set missing writers from titles, then create missing smart collections for studios and writers:

```bash
plexadm writers set-and-sync
```

This is an early step in `scripts/mass_process.sh`.

## Smart Collection Commands

### Sync Smart Collections

Normalize studio variants that differ only by case or surrounding whitespace, and create missing smart collections for all discovered studios and writers:

```bash
plexadm smart-collections sync
```

Studio smart collections are named:

```text
02: Studio: Studio Name
```

Writer smart collections are named:

```text
03: Star: Writer Name
```

`Independent Content` is named:

```text
02: Independent Content
```

For a studio whose spelling differs only by capitalization, an existing generated smart
collection's `studio` filter is canonical and matching video metadata is corrected to that
spelling. If no collection exists yet, a unique most-common spelling is used; tied spellings are
reported and skipped rather than choosing an arbitrary case style. If stale collections already
provide conflicting case-only filters, a unique library majority resolves the conflict; a tie is
again skipped. Leading and trailing whitespace is always removed from a studio. A smart collection
already created for a padded spelling is left behind, empty, to delete by hand. These studio edits use the same dry-run, audit logging, and `99: LOCKED`
protections as other `plexadm` metadata changes.

### Rename Collections

Rename collections using a Python regular expression replacement:

```bash
plexadm smart-collections rename "^Old Prefix: " "New Prefix: "
```

### Clone A Smart Collection

Clone an existing smart collection under a new name, AND-combining its filters with an extra one:

```bash
plexadm smart-collections clone "77: Misc Review: No Hair Color (Indie)" \
  "77: Misc Review: No Hair Color (Indie, Rated)" --add-filter '{"userRating>>": 0}'
```

SOURCE must already be a smart collection; TARGET must not already exist.

## Top Reports

Show top category collections:

```bash
plexadm top categories
plexadm top categories --limit 25
```

Show top studios:

```bash
plexadm top studios
```

Show top writers or scenes missing studios:

```bash
plexadm top writers-without-studios
plexadm top scenes-without-studios
```

Show unrated writer or scene counts:

```bash
plexadm top unrated-writers
plexadm top unrated-scenes
```

Override the collection used by top reports where applicable:

```bash
plexadm top unrated-writers --collection "76: UNRATED"
```

## Fix Downloaded Filenames

`plexadm fixnames` renames a single downloaded video in place to the library's
[standard naming scheme](docs/naming-scheme.md). Choose the source explicitly:

```bash
plexadm fixnames dlscenes "Scene 3 From Example Title - 1080p.mp4" --prefix "WRITER NAME"
plexadm fixnames wowgirls "WriterOne_ExampleTitle_1920x1080_30fps.mp4"
plexadm fixnames ultralove "example-title_writer-one_1920x1080.mp4"
```

Or let `auto` distinguish the three source formats from their scene, resolution,
and frame-rate markers:

```bash
plexadm fixnames auto "WriterOne_ExampleTitle_1920x1080_30fps.mp4"
```

`auto` leaves a filename that already resembles `Writer - Title.mp4` unchanged
and exits non-zero when it cannot recognize the source format. Its optional
`--prefix` is used only when the detected format is `dlscenes`.

## Tools

Find which Plex item references a file path:

```bash
plexadm tools find-missing-file "/path/to/file.mp4"
```

Generate `mv` commands for videos whose filename doesn't match their Plex title (the script-
generation counterpart to `plexadm list renames`, which only reports):

```bash
plexadm tools rename-gen-script > rename.sh
plexadm tools rename-gen-script "TUSHY" --base-dir "/other/path/"
```

Videos with multiple file locations are skipped, since it's ambiguous which one to rename;
`plexadm list renames` flags those with a WARNING instead.

Generate a markdown report of Plex `duplicate=true` videos (multiple file versions attached to
one item), with a delete recommendation per group:

```bash
plexadm tools dupes-report
plexadm tools dupes-report --output reference/dupes_report.md --base-dir "/other/mount/plexdata/"
```

For each duplicate-flagged video, the report lists every file's full path (`/data/` replaced by
`--base-dir`, default `/mnt/myzmirror/plexdata/`), duration, size, and resolution, plus whether
the item's title and sort title are locked fields. Recommendations are a starting point for
manual review, never an automatic deletion:

- durations don't match (more than 1 second apart) -> needs manual review
- durations match and a PPV file is the highest resolution -> delete the non-PPV file(s)
- durations match and no file contains PPV -> delete the lowest-resolution/size file(s)
- durations match and a PPV file exists but isn't the highest resolution -> needs manual review

Print OFDL name mappings from JSON:

```bash
plexadm tools ofdl-gen-names --map-file reference/indie_usernames_to_map.json
```

Run rsync:

```bash
plexadm tools ofdl-rsync SOURCE DESTINATION
```

Remove `_23fps`, `_24fps`, `_25fps`, `_30fps`, `_50fps`, or `_60fps` style title suffixes:

```bash
plexadm tools remove-fps-title "Video_60fps.mp4"
```

Upload local `*.mp4` files to a remote host:

```bash
plexadm tools upload-vids
plexadm tools upload-vids --remote-host truenas --upload-path "/mnt/myzmirror/plexdata/NSFW Scenes"
```

## Shell Scripts

The `scripts/` directory contains batch wrappers around `plexadm`.

Important scripts:

- `scripts/mass_process.sh`: full batch process
- `scripts/set_tags_based_on_title.sh`: title-search category tagging
- `scripts/set_tags_based_on_writers.sh`: writer-file tagging and independent content updates
- `scripts/copy_collections.sh`: collection and studio propagation rules
- `scripts/set_unrated.sh`: unrated collection sync with log output
- `scripts/set_ppv.sh`: PPV filename-pattern collection sync with log output
- `scripts/rename_categories.sh`: one-time taxonomy rename migration - NOT part of mass_process.sh
- `scripts/top_*.sh`: convenience reports

Run the full batch:

```bash
bash scripts/mass_process.sh             # everything
bash scripts/mass_process.sh --no-stash  # skip the Stash steps
bash scripts/mass_process.sh --sleep 60  # wait 60 seconds after the library scan, not 300
```

## Reference Data

`reference/` is for local runtime data, writer lists, logs, and notes. Files such as `reference/*.txt`, `reference/*.log`, `reference/*.md`, and `reference/*.json` are ignored by git.

The pre-refactor Python scripts have been removed; batch processing uses the `plexadm` CLI.

## Naming Scheme

See [docs/naming-scheme.md](./docs/naming-scheme.md).

## Using a .env file

Rather than embedding credentials in your `docker-compose.yml`, you can store them in a `.env` file and bind-mount it into the container:

```bash
cp .env.example .env
# edit .env with your values
```

```yaml
services:
  app:
    image: ghcr.io/jasmeralia/plexscripts:latest
    volumes:
      - /path/to/your/.env:/app/.env:ro
```

The app loads `/app/.env` automatically on startup. Any value in `.env` can still be overridden by an explicit `environment:` entry in your Compose file.
