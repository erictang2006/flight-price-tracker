import threading
import uuid
from concurrent.futures import ThreadPoolExecutor
from typing import Optional

from collector import (
    MAX_CONCURRENT_TRIPS,
    CollectionAlreadyRunningError,
    SOURCE_NAMES,
    TripNotFoundError,
    collect_trip,
)
from trip_store import get_trip

_lock = threading.Lock()
_jobs: dict = {}  # job_id -> job status dict
_active_job_id: Optional[str] = None  # fast in-process check only - see note below


def start_collection_job(trip_ids: list) -> str:
    """Validates every trip_id up front (raises ValueError listing unknown
    ids - caller turns this into a 400), refuses to start a second job
    while one is already running IN THIS PROCESS (raises
    CollectionAlreadyRunningError - caller turns this into a 409), creates
    the job record, launches ONE daemon thread running all selected trips
    SEQUENTIALLY, and returns the new job_id immediately.

    Deduplicates trip_ids (preserving order) so selecting the same trip
    twice can't create duplicate trip-status entries or duplicate
    collection_batch_ids for the same trip within one job.

    NOTE on the two-layer guard: _active_job_id here is only a same-process
    fast-path, purely so a double-click/second-tab gets an immediate 409
    without even spawning a thread (this pass keeps "one API job at a
    time" - it does not add support for multiple concurrent jobs). It does
    NOT bound how many trips run at once, and does NOT see a concurrent
    `python main.py --trip ...` run in a separate process - that's what
    collector.collection_lock() (a real fcntl-based MAX_CONCURRENT_TRIPS
    slot semaphore, acquired inside collect_trip() itself per trip)
    actually guarantees."""
    # Validate item shape BEFORE dict.fromkeys() - an unhashable item
    # (e.g. a list/dict slipped into the JSON body instead of a string)
    # would otherwise raise an uncaught TypeError here, surfacing as a
    # raw 500 instead of a clean 400.
    if not all(isinstance(tid, str) and tid.strip() for tid in trip_ids):
        raise ValueError("trip_ids must be a list of non-empty strings")

    trip_ids = list(dict.fromkeys(trip_ids))  # dedupe, preserve order

    unknown = [tid for tid in trip_ids if get_trip(tid) is None]
    if unknown:
        raise ValueError(f"Unknown trip id(s): {', '.join(unknown)}")

    global _active_job_id
    with _lock:
        if _active_job_id is not None:
            raise CollectionAlreadyRunningError(
                f"A collection is already running (job_id={_active_job_id!r})"
            )
        job_id = uuid.uuid4().hex
        _active_job_id = job_id
        trips_status = [
            {
                "trip_id": tid,
                "trip_name": get_trip(tid)["name"],
                "status": "pending",
                "collection_batch_id": None,
                "error": None,
                "sources": [],
            }
            for tid in trip_ids
        ]
        _jobs[job_id] = {"job_id": job_id, "status": "running", "trips": trips_status}

    threading.Thread(target=_run_job, args=(job_id, trip_ids), daemon=True).start()
    return job_id


def get_job_status(job_id: str) -> Optional[dict]:
    with _lock:
        job = _jobs.get(job_id)
        return None if job is None else _deep_copy_job(job)


def _deep_copy_job(job: dict) -> dict:
    return {
        "job_id": job["job_id"],
        "status": job["status"],
        "trips": [{**t, "sources": [dict(s) for s in t["sources"]]} for t in job["trips"]],
    }


def _find_trip_entry(job: dict, trip_id: str) -> dict:
    return next(t for t in job["trips"] if t["trip_id"] == trip_id)


def _mark_all_unfinished_failed(job_id: str, error_message: str) -> None:
    """Safety-net helper: marks every trip not already in a terminal state
    as "failed" with the given message - used whenever something ends this
    job's run early (lock contention, or a genuinely unexpected crash),
    so a job can never be left stuck at "running" forever with no thread
    left alive to update it."""
    with _lock:
        job = _jobs.get(job_id)
        if job is None:
            return
        for t in job["trips"]:
            if t["status"] in ("pending", "running"):
                t["status"] = "failed"
                t["error"] = error_message
        job["status"] = "failed" if all(t["status"] == "failed" for t in job["trips"]) else "partial"


def _collect_one_trip(job_id: str, trip_id: str) -> None:
    """Runs one trip's collect_trip() call and mirrors live progress into
    the job status dict. Pre-seeds this trip's 5 source rows immediately,
    but deliberately leaves the trip's own status at "pending" - this
    worker may still be waiting for a free collection_lock() slot inside
    collect_trip() (e.g. the CLI, or another trip in this job, is holding
    both MAX_CONCURRENT_TRIPS slots), so "running" would be misleading
    until work has actually started. on_source_start flips
    "pending" -> "running" itself the first time it fires for this trip,
    since that callback only ever fires once a slot is acquired and the
    browser is open."""
    with _lock:
        trip_entry = _find_trip_entry(_jobs[job_id], trip_id)
        # Sources shown as "pending" immediately is fine (they genuinely
        # are) - it's only the trip-level status that must wait for real
        # work to start.
        trip_entry["sources"] = [
            {"source": name, "status": "pending", "row_count": None, "error": None}
            for name in SOURCE_NAMES
        ]

    def on_source_start(source_name, _job_id=job_id, _trip_id=trip_id):
        with _lock:
            trip_entry = _find_trip_entry(_jobs[_job_id], _trip_id)
            if trip_entry["status"] == "pending":
                trip_entry["status"] = "running"
            entry = next(s for s in trip_entry["sources"] if s["source"] == source_name)
            entry["status"] = "running"

    def on_source_done(result, _job_id=job_id, _trip_id=trip_id):
        with _lock:
            trip_entry = _find_trip_entry(_jobs[_job_id], _trip_id)
            entry = next(s for s in trip_entry["sources"] if s["source"] == result.source)
            entry["status"] = result.status
            entry["row_count"] = result.row_count
            entry["error"] = result.error

    try:
        result = collect_trip(trip_id, on_source_start=on_source_start, on_source_done=on_source_done)
        with _lock:
            trip_entry = _find_trip_entry(_jobs[job_id], trip_id)
            trip_entry["collection_batch_id"] = result.collection_batch_id
            # success = every source succeeded with real rows; failed = no
            # source produced real rows (all failed and/or empty - trip
            # effectively contributed nothing to this batch); partial = a
            # genuine mix. "empty" (a source that ran without error but
            # returned zero rows) counts the same as "failed" here, NOT as
            # "success" - it wrote no CSV/batch row either, so treating it
            # as success would contradict what comparison/queries.py's
            # REQUIRED_SOURCES check will actually see. The UI must never
            # say "success" while a source visibly failed OR returned
            # nothing.
            statuses = [s.status for s in result.source_results]
            if all(s == "success" for s in statuses):
                trip_entry["status"] = "success"
            elif all(s in ("failed", "empty") for s in statuses):
                trip_entry["status"] = "failed"
            else:
                trip_entry["status"] = "partial"
    except TripNotFoundError as exc:
        with _lock:
            trip_entry = _find_trip_entry(_jobs[job_id], trip_id)
            trip_entry["status"] = "failed"
            trip_entry["error"] = str(exc)
    except Exception as exc:
        # Anything unexpected OUTSIDE collect_trip's own per-source
        # try/except (browser launch failure, CDP connection drop, a bug,
        # etc.) - this trip is marked failed but other trips' own workers
        # are unaffected. Never left "running".
        with _lock:
            trip_entry = _find_trip_entry(_jobs[job_id], trip_id)
            trip_entry["status"] = "failed"
            trip_entry["error"] = str(exc)


def _run_job(job_id: str, trip_ids: list) -> None:
    global _active_job_id
    try:
        # Bounded worker pool: up to MAX_CONCURRENT_TRIPS trips collect at
        # once (each still fully sequential internally, unchanged); extra
        # trips beyond that queue inside the executor. The actual
        # system-wide bound (across this process AND a concurrent CLI run)
        # is enforced by collection_lock() inside each collect_trip() call,
        # not by this pool alone - this pool just avoids spinning up more
        # threads than could ever hold a slot at once.
        with ThreadPoolExecutor(max_workers=MAX_CONCURRENT_TRIPS) as executor:
            futures = [executor.submit(_collect_one_trip, job_id, trip_id) for trip_id in trip_ids]
            for future in futures:
                future.result()  # _collect_one_trip catches its own errors; this just propagates anything that somehow escaped

        with _lock:
            job = _jobs[job_id]
            statuses = [t["status"] for t in job["trips"]]
            if all(s == "success" for s in statuses):
                job["status"] = "success"
            elif all(s == "failed" for s in statuses):
                job["status"] = "failed"
            else:
                job["status"] = "partial"
    except Exception as exc:
        # Absolute last-resort safety net: guarantees this job can never
        # be stuck at "running" forever even if something unexpected
        # happens outside everything above.
        _mark_all_unfinished_failed(job_id, f"Unexpected error: {exc}")
    finally:
        # Always release the same-process fast-path guard, regardless of
        # how the run above ended.
        with _lock:
            _active_job_id = None
