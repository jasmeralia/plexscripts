#!/bin/bash -x
# Usage: mass_process.sh [--no-stash] [--sleep SECONDS]
#   --no-stash       Skip everything that needs Stash: reconcile, backfill-tags (and the second
#                    copy_collections.sh run that picks up its additions), and the Stash scene id
#                    lookup in the inventory snapshot.
#   --sleep SECONDS  How long to wait after the library scan for Plex to analyze new media
#                    (default 300; 0 for no wait). Also accepted as --sleep=SECONDS.
usage() {
  echo "Usage: mass_process.sh [--no-stash] [--sleep SECONDS]" >&2
  exit 2
}
USE_STASH=1
SLEEP_SECONDS=300
while [ "$#" -gt 0 ]; do
  case "$1" in
    --no-stash) USE_STASH=0 ;;
    --sleep | --sleep=*)
      if [ "$1" = --sleep ]; then
        SLEEP_SECONDS=${2-}
        if [ "$#" -gt 1 ]; then shift; fi
      else
        SLEEP_SECONDS=${1#*=}
      fi
      if ! [[ "$SLEEP_SECONDS" =~ ^[0-9]+$ ]]; then
        echo "--sleep needs a whole number of seconds, got '${SLEEP_SECONDS}'" >&2
        usage
      fi
      ;;
    *)
      echo "Unknown argument: '$1'" >&2
      usage
      ;;
  esac
  shift
done
SCRIPT_DIR=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
# shellcheck disable=SC1091
. "${SCRIPT_DIR}/plexadm-env.sh"
REFERENCE_DIR=${PLEXADM_REFERENCE_DIR:-/usr/local/share/plexadm/reference}
START_DATE=$(date)

# Scan Plex's configured library and wait for that scan to complete. Then allow Plex
# time (--sleep, five minutes by default) to analyze any newly discovered media before the
# processing steps.
date; time "$PLEXADM" library scan
case "${PLEXADM_DRY_RUN,,}" in
  1|true|yes|on) ;;
  *) date; time sleep "$SLEEP_SECONDS" ;;
esac

# First, set all the writers from the titles
date; time "$PLEXADM" writers set-and-sync

# Add certain writer-specific collections
date; time "${SCRIPT_DIR}/set_tags_based_on_writers.sh"

# Set certain tags based on the title
date; time "${SCRIPT_DIR}/set_tags_based_on_title.sh"

# Copy certain collections and studios to other collections. This exits non-zero only on bad data
# that must be seen, so stop: no `time` (it times its own steps) and no trace after the failure, which
# leaves its error last in the output.
copy_collections() {
  date
  "${SCRIPT_DIR}/copy_collections.sh" || { { set +x; } 2>/dev/null; exit 1; }
}
copy_collections

# Add short videos to a special collection
date; time "$PLEXADM" collection add-duration '01: Category: Short Videos'

# Add videos with 4+ performers to orgy
date; time "$PLEXADM" collection add-orgy '01: Composition: Orgy'

# Add vertically-oriented videos to a special collection
date; time "$PLEXADM" collection add-vertical '01: Category: Vertical Video'

# Update the contents of the unrated collection
date; time "${SCRIPT_DIR}/set_unrated.sh"

# Update the contents of the PPV collection
date; time "${SCRIPT_DIR}/set_ppv.sh"

date; time "$PLEXADM" collection sync-no-studio "75: NO STUDIO"

if [ "$USE_STASH" -eq 1 ]; then
  # Reconcile Plex metadata into Stash, then backfill Plex taxonomy from the refreshed Stash tags.
  # Reconcile's full scan and Clean require Stash storage to be available.
  date
  time "$PLEXADM" stash reconcile || {
    echo "Stash reconcile failed; stopping mass processing before backfill and review updates." >&2
    exit 1
  }
  date
  time "$PLEXADM" stash backfill-tags \
    --review-output "${REFERENCE_DIR}/stash_backfill_review.json" \
    --report-output "${REFERENCE_DIR}/stash_backfill_report.md" || {
    echo "Stash backfill-tags failed; stopping mass processing before review updates." >&2
    exit 1
  }

  # Copy again so anything the backfill just added (e.g. to FF Only or FFF+) reaches Female Only,
  # and the other derived collections, before the review collections below are populated.
  copy_collections
fi

# Videos with several writers, all listed redheads, and no other hair color. It only ever adds, so
# that hand-added videos stay; it therefore runs after every step that can tag a hair color.
date; time "$PLEXADM" collection add-exclusive-writers '01: Theme: Redhead Exclusive' \
  "${REFERENCE_DIR}/writers_redhead.txt" --hair-color Red

# Flag likely-mistagged '01: Activity: Lesbian' members for review
date; time "$PLEXADM" collection sync-lesbian-single-writer

# Keep missing-composition and missing-hair-color review collections current after taxonomy backfill.
date; time "$PLEXADM" collection sync-no-composition
date; time "$PLEXADM" collection sync-single-writer-no-composition
date; time "$PLEXADM" collection sync-multi-writer-no-composition
date; time "$PLEXADM" collection sync-no-hair-color

# Flag sexual, non-female-only videos with no Cumshot-collection membership for review
date; time "$PLEXADM" collection sync-cumshot-absent

# Collect videos whose compositions contradict each other
date; time "$PLEXADM" collection sync-comp-conflicts

# Flag FFF+ orgies crediting fewer than 4 writers
date; time "$PLEXADM" collection sync-fff-orgy-review

# Flag long indie videos with no Live Stream tag for review - often a livestream recording
# that's missing the tag
date; time "$PLEXADM" collection add-duration "77: Misc Review: Potential Live Streams" \
  --min-duration-ms 5400000 \
  --filters '{"studio": "Independent Content", "collection!": "01: Theme: Live Stream"}'

# Record every video's current full collection membership, so drift from any source (not just
# plexadm's own mutations) can be pinpointed by diffing snapshots later.
SNAPSHOT_ARGS=()
if [ "$USE_STASH" -eq 0 ]; then
  SNAPSHOT_ARGS+=(--no-stash-ids)
fi
date; time "$PLEXADM" inventory snapshot "${SNAPSHOT_ARGS[@]}"

END_DATE=$(date)
echo "Start date: ${START_DATE}"
echo "  End date: ${END_DATE}"
