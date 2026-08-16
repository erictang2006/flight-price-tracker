import json
from pathlib import Path
from typing import Optional

# Anchored to this module's own location (not the process working
# directory) - the API can be started with `uvicorn api:app` from outside
# the repo root, and a relative "data/tracked_trips.json" would then
# silently create/read the wrong data/ folder.
_TRIPS_PATH = Path(__file__).resolve().parent / "data" / "tracked_trips.json"

# Single source of truth for the pre-existing trip - written out the first
# time data/tracked_trips.json doesn't exist yet, so it's always recoverable
# even if that file is deleted. This is the only place this trip's data is
# hardcoded now.
_DEFAULT_TRIPS = [
    {
        "id": "bos-rdu-2026-10-16",
        "name": "Raleigh Trip",
        "origin": "BOS",
        "destination": "RDU",
        "departure_date": "2026-10-16",
        "return_date": "2026-10-18",
    },
]


def load_trips() -> list[dict]:
    if not _TRIPS_PATH.exists():
        _write_trips(_DEFAULT_TRIPS)
        return list(_DEFAULT_TRIPS)
    with _TRIPS_PATH.open() as f:
        return json.load(f)


def _write_trips(trips: list[dict]) -> None:
    _TRIPS_PATH.parent.mkdir(parents=True, exist_ok=True)
    with _TRIPS_PATH.open("w") as f:
        json.dump(trips, f, indent=2)


def get_trip(trip_id: str) -> Optional[dict]:
    return next((t for t in load_trips() if t["id"] == trip_id), None)


def find_duplicate(origin: str, destination: str, departure_date: str, return_date: str) -> Optional[dict]:
    return next(
        (
            t for t in load_trips()
            if t["origin"] == origin
            and t["destination"] == destination
            and t["departure_date"] == departure_date
            and t["return_date"] == return_date
        ),
        None,
    )


def make_trip_id(origin: str, destination: str, departure_date: str, return_date: str) -> str:
    return f"{origin}-{destination}-{departure_date}-{return_date}".lower()


def add_trip(trip: dict) -> dict:
    """Appends trip to persistent storage and returns it unchanged. Caller
    is responsible for validation/duplicate-checking before calling this."""
    trips = load_trips()
    trips.append(trip)
    _write_trips(trips)
    return trip


def remove_trip(trip_id: str) -> Optional[dict]:
    """Removes trip_id from persistent storage and returns the removed trip,
    or None if no trip with that id exists (caller is responsible for
    turning that into a 404). Only ever touches tracked_trips.json - never
    any historical scraper data."""
    trips = load_trips()
    remaining = [t for t in trips if t["id"] != trip_id]
    if len(remaining) == len(trips):
        return None
    removed = next(t for t in trips if t["id"] == trip_id)
    _write_trips(remaining)
    return removed
