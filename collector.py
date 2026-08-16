import fcntl
import random
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Optional

from playwright.sync_api import sync_playwright
from seleniumbase import sb_cdp

from cheapoair.cheapoair import search_cheapoair
from expedia.expedia import search_expedia
from hotwire.hotwire import search_hotwire
from models import CollectionBatchRecord, FlightDeparture
from priceline.priceline import search_priceline
from trip.trip import search_trip
from trip_store import get_trip
from utils import append_rows_to_csv


class TripNotFoundError(Exception):
    pass


class CollectionAlreadyRunningError(Exception):
    pass


# Anchored to this module's own location (not the process working
# directory), matching trip_store.py's existing precedent - collect_trip
# can now run inside uvicorn (working directory could be anywhere the
# server was launched from) as well as from the CLI, so every data path
# here must not depend on cwd.
_REPO_ROOT = Path(__file__).resolve().parent

# Bounded, system-wide concurrency limit: at most this many trips may be
# actively collecting at once, across ALL processes combined (CLI runs and
# the API server's job threads share this same bound). Exported so
# collection_jobs.py and main.py both size their own in-process worker
# pools to match, rather than hardcoding a second copy of this number that
# could drift out of sync.
MAX_CONCURRENT_TRIPS = 2

# How many of ONE trip's 5 sources may run at once, each in its own
# browser (see _run_source). A fairness bound, not a resource bound:
# capping each trip's own pool means no single trip can ever hold more
# than PER_TRIP_SITE_CONCURRENCY of MAX_CONCURRENT_SCRAPERS's slots,
# regardless of thread-scheduling luck - see scraper_lock()'s docstring for
# why the global cap alone can't guarantee that. Purely in-process (a plain
# ThreadPoolExecutor's max_workers inside collect_trip()), since one trip's
# own dispatch already lives inside one collect_trip() call, isolated from
# other trips by collection_lock().
#
# Tried bumping this to 5 for an exploratory full-parallelism test
# (2026-08-15) - aborted mid-first-run, judged too unreliable to keep
# (compounds the same CPU-contention failure modes already found at 3, e.g.
# trip.py's timeout race and Hotwire's bimodal card count - see CLAUDE.md).
# Back to 3.
PER_TRIP_SITE_CONCURRENCY = 3

# Bounded, system-wide concurrency limit: at most this many sb_cdp.Chrome()
# browser processes may be open at once, across every trip's every source,
# across ALL processes combined - the actual cap on how many Chromium
# processes exist on the machine at any moment. Deliberately conservative
# to start, alongside MAX_CONCURRENT_TRIPS=2 and PER_TRIP_SITE_CONCURRENCY
# (worst case, two trips both at their per-trip cap want 2x that many
# browsers at once; this cap makes them queue for the rest rather than
# granting all of them): raise only after confirming real RAM/CPU headroom
# and that challenge/CAPTCHA frequency doesn't rise under concurrent
# sessions.
MAX_CONCURRENT_SCRAPERS = 4

# One lock file per available trip slot / scraper slot - see _slot_lock()
# for why file-based locks (not just an in-memory threading.Lock) are
# required here.
_TRIP_LOCK_PATHS = [
    _REPO_ROOT / "data" / f".collection.lock.{i}" for i in range(MAX_CONCURRENT_TRIPS)
]
_SCRAPER_LOCK_PATHS = [
    _REPO_ROOT / "data" / f".scraper.lock.{i}" for i in range(MAX_CONCURRENT_SCRAPERS)
]

# How often _slot_lock() re-scans all its slots while waiting for one to
# free up.
_LOCK_POLL_INTERVAL_SECONDS = 0.5

# When two (or more) trips' slots free up around the same moment - the
# common case, since collection_jobs.py submits every trip to its worker
# pool essentially at once - they'd otherwise open their browsers, and hit
# each site (Priceline's PerimeterX most of all), in near lockstep. Only
# slot 0 starts immediately; each later slot waits slot_index *
# random.uniform(*_STAGGER_DELAY_RANGE_SECONDS) before actually launching
# its browser, so concurrent sessions arrive at Priceline visibly spread
# out in time rather than as a synchronized pair - a correlation signal
# bounded parallelism didn't have before K > 1. (Trip-level only for now;
# left as-is pending real-world results under the new per-source
# concurrency, which may warrant its own same-site stagger - see CLAUDE.md.)
_STAGGER_DELAY_RANGE_SECONDS = (20.0, 60.0)


@contextmanager
def _slot_lock(lock_paths: list):
    """Generic K-lock-file fcntl slot semaphore, shared by collection_lock()
    (MAX_CONCURRENT_TRIPS slots) and scraper_lock() (MAX_CONCURRENT_SCRAPERS
    slots) - both need the exact same blocking-wait, no-timeout,
    guaranteed-release shape, just over different lock files and a
    different K, so the loop itself lives here once. fcntl locks are only
    visible to processes that open the SAME file path, which is exactly
    what's needed here: `python main.py` and the API server's background
    thread are separate OS processes, so an in-memory threading.Lock (used
    elsewhere for the API-only fast-path check) is invisible across that
    boundary.

    If every slot is currently held (by this process or another), this
    BLOCKS - polling all K lock files until one frees up - rather than
    raising immediately. This is deliberate: contention means "queue for a
    turn," not "fail the whole run," since bounded concurrency is the whole
    point. No timeout: release is always guaranteed via the finally blocks
    here and around every caller's own session, so there's no deadlock risk
    in waiting indefinitely.

    Yields the acquired slot's index (0-based)."""
    lock_paths[0].parent.mkdir(parents=True, exist_ok=True)

    while True:
        for slot_index, lock_path in enumerate(lock_paths):
            fd = open(lock_path, "w")
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                fd.close()
                continue
            try:
                yield slot_index
            finally:
                fcntl.flock(fd, fcntl.LOCK_UN)
                fd.close()
            return
        time.sleep(_LOCK_POLL_INTERVAL_SECONDS)


def collection_lock():
    """Acquire ONE of the MAX_CONCURRENT_TRIPS slots, for the duration of
    ONE trip's own collect_trip() call - not once per whole multi-trip run.
    Each trip's own dispatch occupies exactly one slot for its entire
    lifetime (browser-open through every source's completion), so at most
    MAX_CONCURRENT_TRIPS trips are ever collecting system-wide, across
    however many processes. See _slot_lock() for the actual locking
    mechanics, shared with scraper_lock() below.

    Yields the acquired slot's index so callers can stagger their own start
    relative to slot 0 - see _STAGGER_DELAY_RANGE_SECONDS."""
    return _slot_lock(_TRIP_LOCK_PATHS)


def scraper_lock():
    """Acquire ONE of the MAX_CONCURRENT_SCRAPERS slots - the system-wide
    cap on how many sb_cdp.Chrome() browser processes may be open at once,
    across every trip's every source, in any process. This is a separate,
    independently-sized pool from collection_lock()'s trip slots: a global
    cap alone doesn't guarantee any one trip's fair share of it (one trip's
    worker threads could otherwise win every slot before another trip's are
    even scheduled, since fcntl acquisition order gives no fairness
    guarantee across two unrelated ThreadPoolExecutors), so each trip
    additionally bounds its OWN concurrency at PER_TRIP_SITE_CONCURRENCY
    before its threads ever reach this lock - see collect_trip(). Held for
    one source's entire browser session inside _run_source(); see
    _slot_lock() for the locking mechanics."""
    return _slot_lock(_SCRAPER_LOCK_PATHS)


@dataclass
class SourceResult:
    source: str
    status: str  # "success" | "empty" | "failed" - see collect_trip's "empty" note below
    row_count: int = 0
    error: Optional[str] = None


@dataclass
class TripCollectionResult:
    trip_id: str
    collection_batch_id: str
    source_results: list = field(default_factory=list)  # list[SourceResult]


# (source label, search fn, csv path) - each source now runs in its own
# browser (see _run_source below), so this list's order has no correctness
# implications anymore; the old positional tab-resync hack this comment
# used to warn about is gone. Kept as Expedia, Priceline, CheapOair,
# Hotwire, Trip.com purely for consistent display/status ordering (matches
# SOURCE_ORDER in comparison/queries.py).
_SOURCES = [
    ("Expedia", search_expedia, _REPO_ROOT / "data" / "expedia_departures.csv"),
    ("Priceline", search_priceline, _REPO_ROOT / "data" / "priceline_departures.csv"),
    ("CheapOair", search_cheapoair, _REPO_ROOT / "data" / "cheapoair_departures.csv"),
    ("Hotwire", search_hotwire, _REPO_ROOT / "data" / "hotwire_departures.csv"),
    ("Trip.com", search_trip, _REPO_ROOT / "data" / "trip_departures.csv"),
]
_COLLECTION_BATCHES_PATH = _REPO_ROOT / "data" / "collection_batches.csv"

# Public, so collection_jobs.py can pre-seed a trip's source list with all
# 5 names (as "pending") without importing collector's private _SOURCES or
# hardcoding a second copy of this list that could drift out of sync.
SOURCE_NAMES = tuple(name for name, _, _ in _SOURCES)


def _random_window_args() -> list:
    """Randomizes this session's window size/position via raw Chrome flags.
    Two concurrent trips (K=2) otherwise launch byte-identical windows -
    same size, same screen position - which is an easy thing to correlate
    as "the same automated setup" when both sessions land on a
    PerimeterX-protected site like Priceline close together. Real users
    naturally differ here, so this costs nothing and adds plausible
    per-session variation."""
    width = random.randint(1280, 1600)
    height = random.randint(800, 1000)
    x = random.randint(0, 200)
    y = random.randint(0, 150)
    return [f"--window-size={width},{height}", f"--window-position={x},{y}"]


def _record_batch(departures: list, collection_batch_id: str) -> None:
    if not departures:
        return
    append_rows_to_csv(
        [CollectionBatchRecord(
            collection_batch_id=collection_batch_id,
            source=departures[0].source,
            scrape_id=departures[0].scrape_id,
            observed_at=departures[0].observed_at,
        )],
        str(_COLLECTION_BATCHES_PATH),
    )


def _run_source(
    source_name: str,
    search_fn,
    csv_path: Path,
    origin: str,
    destination: str,
    depart_date: str,
    return_date: str,
    collection_batch_id: str,
    on_source_start,
    on_source_done,
) -> SourceResult:
    """Runs ONE source end to end, in its own sb_cdp.Chrome() browser - the
    unit of work each of collect_trip()'s worker threads runs. Holds a
    scraper_lock() slot for its entire browser session (open through
    quit()), the same shape collection_lock() uses at the trip level.
    Never raises: a browser launch failure, a CDP connect failure, the
    search itself failing, or a challenge that times out instead of
    resolving (see the *_challenge.py modules and utils.
    wait_for_challenge_to_clear) are all caught here and turned into
    SourceResult(status="failed") - so a bare future.result() back in
    collect_trip() can never block on, or be crashed by, one stuck source."""
    with scraper_lock():
        if on_source_start:
            on_source_start(source_name)

        sb = None
        try:
            sb = sb_cdp.Chrome(locale="en", browser_args=_random_window_args())
            endpoint_url = sb.get_endpoint_url()
            with sync_playwright() as playwright:
                browser = playwright.chromium.connect_over_cdp(endpoint_url)
                context = browser.contexts[0]
                page = context.pages[0] if context.pages else context.new_page()

                departures: list[FlightDeparture] = search_fn(
                    sb=sb, page=page,
                    origin=origin, destination=destination,
                    depart_date=depart_date, return_date=return_date,
                )
                append_rows_to_csv(departures, str(csv_path))
                _record_batch(departures, collection_batch_id)
                if departures:
                    source_result = SourceResult(source_name, "success", row_count=len(departures))
                else:
                    # departures == [] without an exception means the
                    # search ran but found nothing - NOT the same as
                    # success. append_rows_to_csv/_record_batch are both
                    # no-ops on an empty list, so this source contributes
                    # NOTHING to this batch. Marking it "success" with
                    # row_count=0 would let the UI claim every source
                    # succeeded while the comparison layer's
                    # REQUIRED_SOURCES check correctly considers the batch
                    # incomplete - a status/completeness contradiction.
                    # "empty" makes that visible instead of hiding it.
                    source_result = SourceResult(
                        source_name, "empty", row_count=0, error="No flights returned"
                    )
        except Exception as exc:
            source_result = SourceResult(source_name, "failed", error=str(exc))
        finally:
            if sb is not None:
                sb.quit()

    if on_source_done:
        on_source_done(source_result)
    return source_result


def collect_trip(trip_id: str, on_source_start=None, on_source_done=None) -> TripCollectionResult:
    """Runs all 5 sources for ONE trip, each in its own sb_cdp.Chrome()
    browser, up to PER_TRIP_SITE_CONCURRENCY at a time (see _run_source).
    Raises TripNotFoundError if trip_id doesn't exist - never silently
    no-ops. Never raises for an individual source's own failure; that's
    captured as a SourceResult(status="failed"|"empty") instead, so one
    source failing (or legitimately returning zero rows) never prevents
    this trip's remaining sources from running, and never rolls back rows
    already written by earlier sources in this same batch.

    on_source_start(source_name) / on_source_done(SourceResult) are
    optional callbacks purely for collection_jobs.py to mirror live
    progress into the in-memory job dict - collect_trip itself knows
    nothing about jobs/threads/HTTP. They may now fire from any of this
    trip's concurrent source-worker threads rather than always the
    caller's own thread, which is safe because collection_jobs.py's
    callbacks are already lock-protected (see collection_jobs.py's
    on_source_start/on_source_done closures). CLI usage omits them and just
    prints from the returned TripCollectionResult.

    Acquires ONE of collection_lock()'s MAX_CONCURRENT_TRIPS slots for the
    duration of this trip's own dispatch (see collection_lock's own
    docstring) - callers do NOT need to (and should not) wrap this call in
    collection_lock() themselves; a slot is exactly "one trip's worth of
    browsers," so this call is self-contained. If every trip slot is
    currently taken, this call blocks until one frees up before doing
    anything else - in particular, collection_batch_id is only generated
    AFTER a slot is acquired AND after this trip's own stagger delay (see
    _STAGGER_DELAY_RANGE_SECONDS) has elapsed, not before, so its timestamp
    reflects when this trip actually started collecting rather than when it
    was merely requested/queued or granted a slot.

    Within that trip slot, each source additionally acquires its own
    scraper_lock() slot (MAX_CONCURRENT_SCRAPERS, system-wide across every
    trip and source) before opening its browser, and each trip's own
    dispatch is further capped at PER_TRIP_SITE_CONCURRENCY so one trip's
    threads can't win every scraper_lock() slot before another trip's are
    even scheduled - see scraper_lock()'s docstring."""
    trip = get_trip(trip_id)
    if trip is None:
        raise TripNotFoundError(f"No tracked trip with id={trip_id!r}")

    origin = trip["origin"]
    destination = trip["destination"]
    depart_date = trip["departure_date"]
    return_date = trip["return_date"]

    with collection_lock() as slot_index:
        if slot_index > 0:
            # Slot 0 never waits; each later slot spreads out further so
            # concurrent trips don't visit every site in lockstep.
            stagger_seconds = slot_index * random.uniform(*_STAGGER_DELAY_RANGE_SECONDS)
            print(f"Slot {slot_index}: staggering start by {stagger_seconds:.1f}s.")
            time.sleep(stagger_seconds)

        # ONE new batch id for THIS trip, THIS call - generated only now
        # that a slot is actually held (and this trip's stagger, if any,
        # has elapsed), never shared across trips, never reused. Same
        # generation scheme main.py used before.
        collection_batch_id = f"batch_{datetime.now().astimezone():%Y%m%d_%H%M%S_%f}"
        result = TripCollectionResult(trip_id=trip_id, collection_batch_id=collection_batch_id)

        with ThreadPoolExecutor(max_workers=PER_TRIP_SITE_CONCURRENCY) as executor:
            futures = [
                executor.submit(
                    _run_source, source_name, search_fn, csv_path,
                    origin, destination, depart_date, return_date,
                    collection_batch_id, on_source_start, on_source_done,
                )
                for source_name, search_fn, csv_path in _SOURCES
            ]
            # _run_source() never raises (see its own docstring), so this
            # never blocks on or propagates from a stuck/crashed source -
            # it only waits for each one's own bounded work to finish.
            result.source_results = [future.result() for future in futures]

    return result
