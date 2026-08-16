import argparse
import sys
import threading
from concurrent.futures import ThreadPoolExecutor

from collector import MAX_CONCURRENT_TRIPS, TripNotFoundError, collect_trip

_print_lock = threading.Lock()


def parse_args(argv=None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Collect flight prices for one or more tracked trips.")
    parser.add_argument(
        "--trip", action="append", dest="trip_ids", metavar="TRIP_ID",
        help="Tracked trip id to collect (repeatable: --trip a --trip b). Required.",
    )
    args = parser.parse_args(argv)
    if not args.trip_ids:
        parser.error("at least one --trip <trip_id> is required (no default trip is run)")
    return args


def _print(trip_id: str, message: str) -> None:
    # Guards against interleaved/garbled output when MAX_CONCURRENT_TRIPS
    # trips are printing at once.
    with _print_lock:
        print(f"[{trip_id}] {message}")


def _collect_one(trip_id: str) -> bool:
    """Collects one trip and reports its own progress/outcome, prefixed by
    trip_id. Deliberately has no eager "started collecting" banner: this
    may be called while MAX_CONCURRENT_TRIPS slots are already taken (by
    another --trip in this same run, or a concurrent API job), in which
    case collect_trip() blocks inside collection_lock() until a slot frees
    up - the first real output is on_source_start's first firing, once a
    slot is actually held and the browser is open. Returns whether this
    trip's collection counts as fully OK (found, and no source failed)."""
    try:
        result = collect_trip(
            trip_id,
            on_source_start=lambda s: _print(trip_id, f"-> {s}: running..."),
            on_source_done=lambda r: _print(
                trip_id,
                f"-> {r.source}: {r.status}"
                + (f" ({r.row_count} rows)" if r.status == "success" else f" ({r.error})"),
            ),
        )
    except TripNotFoundError as exc:
        _print(trip_id, f"ERROR: {exc}")
        return False

    _print(trip_id, f"batch_id: {result.collection_batch_id}")
    failed = [r for r in result.source_results if r.status == "failed"]
    if failed:
        _print(trip_id, f"{len(failed)}/{len(result.source_results)} sources failed for this trip.")
        return False
    return True


def main(argv=None) -> int:
    args = parse_args(argv)

    # Up to MAX_CONCURRENT_TRIPS of the requested trips collect at once;
    # extras queue. The system-wide bound (shared with any concurrent API
    # job in another process) is enforced by collection_lock() inside
    # collect_trip() itself, not by this pool alone.
    with ThreadPoolExecutor(max_workers=MAX_CONCURRENT_TRIPS) as executor:
        futures = [executor.submit(_collect_one, trip_id) for trip_id in args.trip_ids]
        results = [future.result() for future in futures]

    return 0 if all(results) else 1


if __name__ == "__main__":
    sys.exit(main())
