from datetime import date, datetime
from typing import Optional

from fastapi import FastAPI, HTTPException, Query
from fastapi.middleware.cors import CORSMiddleware

from comparison.load_data import load_collection_batches, load_normalized_departures
from comparison.queries import (
    _batch_start_observed_at,
    _build_flights_for_batch,
    _group_scrape_ids_by_batch,
    _is_complete_for_search,
    _matches_search_context,
    filter_flights,
    get_flight_history,
    get_latest_complete_batch_flights,
    get_trip_price_history,
    sort_flights,
)
from collection_jobs import CollectionAlreadyRunningError, get_job_status, start_collection_job
from trip_store import add_trip, find_duplicate, get_trip, load_trips, make_trip_id, remove_trip

app = FastAPI()

app.add_middleware(
    CORSMiddleware,
    allow_origins=["http://localhost:3000", "http://localhost:5173"],
    allow_methods=["GET", "POST", "DELETE"],
    allow_headers=["*"],
)

_SORT_MODES = {"departure", "cheapest", "duration"}


def _require_trip(trip_id: str) -> dict:
    trip = get_trip(trip_id)
    if trip is None:
        raise HTTPException(404, f"No tracked trip with id={trip_id!r}")
    return trip


@app.get("/api/trips")
def get_trips() -> dict:
    return {"trips": load_trips()}


@app.post("/api/trips")
def create_trip(payload: dict) -> dict:
    name = (payload.get("name") or "").strip()
    origin = (payload.get("origin") or "").strip().upper()
    destination = (payload.get("destination") or "").strip().upper()
    departure_date_str = (payload.get("departure_date") or "").strip()
    return_date_str = (payload.get("return_date") or "").strip()

    if not name:
        raise HTTPException(400, "name is required")
    if not origin:
        raise HTTPException(400, "origin is required")
    if not destination:
        raise HTTPException(400, "destination is required")
    if origin == destination:
        raise HTTPException(400, "origin and destination must be different")

    try:
        parsed_departure = datetime.strptime(departure_date_str, "%Y-%m-%d").date()
    except ValueError:
        raise HTTPException(400, "departure_date must be a valid YYYY-MM-DD date")
    try:
        parsed_return = datetime.strptime(return_date_str, "%Y-%m-%d").date()
    except ValueError:
        raise HTTPException(400, "return_date must be a valid YYYY-MM-DD date")

    if parsed_return < parsed_departure:
        raise HTTPException(400, "return_date must not be before departure_date")

    if find_duplicate(origin, destination, departure_date_str, return_date_str) is not None:
        raise HTTPException(409, "This trip is already being tracked.")

    trip = {
        "id": make_trip_id(origin, destination, departure_date_str, return_date_str),
        "name": name,
        "origin": origin,
        "destination": destination,
        "departure_date": departure_date_str,
        "return_date": return_date_str,
    }
    return add_trip(trip)


@app.delete("/api/trips/{trip_id}")
def delete_trip(trip_id: str) -> dict:
    removed = remove_trip(trip_id)
    if removed is None:
        raise HTTPException(404, f"No tracked trip with id={trip_id!r}")
    return {"removed": removed}


@app.post("/api/collections")
def create_collection(payload: dict) -> dict:
    trip_ids = payload.get("trip_ids") or []
    if not isinstance(trip_ids, list) or not trip_ids:
        raise HTTPException(400, "trip_ids must be a non-empty list")
    try:
        job_id = start_collection_job(trip_ids)
    except ValueError as e:
        raise HTTPException(400, str(e))
    except CollectionAlreadyRunningError as e:
        raise HTTPException(409, str(e))
    return {"job_id": job_id}


@app.get("/api/collections/{job_id}")
def get_collection(job_id: str) -> dict:
    job = get_job_status(job_id)
    if job is None:
        raise HTTPException(404, f"No collection job with id={job_id!r}")
    return job


@app.get("/api/flights")
def get_flights(
    origin: str = Query(..., min_length=1),
    destination: str = Query(..., min_length=1),
    departure_date: date = Query(...),
    return_date: date = Query(...),
    depart_after: Optional[str] = None,
    depart_before: Optional[str] = None,
    max_stops: Optional[int] = None,
    sort_by: str = "departure",
) -> dict:
    if return_date < departure_date:
        raise HTTPException(400, "return_date must not be before departure_date")
    if max_stops is not None and max_stops < 0:
        raise HTTPException(400, "max_stops must be >= 0")
    if sort_by not in _SORT_MODES:
        raise HTTPException(400, f"sort_by must be one of {sorted(_SORT_MODES)}")

    records = load_normalized_departures()
    batch_records = load_collection_batches()

    result = get_latest_complete_batch_flights(
        records,
        batch_records,
        origin.strip().upper(),
        destination.strip().upper(),
        departure_date.isoformat(),
        return_date.isoformat(),
    )

    try:
        flights = filter_flights(
            result["flights"],
            depart_after=depart_after,
            depart_before=depart_before,
            max_stops=max_stops,
        )
    except ValueError as e:
        raise HTTPException(400, str(e))

    flights = sort_flights(flights, sort_by)

    return {
        "collection_batch_id": result["collection_batch_id"],
        "count": len(flights),
        "flights": flights,
    }


@app.get("/api/flights/{flight_match_id}/history")
def get_flight_history_endpoint(flight_match_id: str) -> dict:
    records = load_normalized_departures()
    result = get_flight_history(records, flight_match_id)
    if result is None:
        raise HTTPException(404, f"No flight found with flight_match_id={flight_match_id!r}")
    return result


@app.get("/api/trips/{trip_id}/price-history")
def get_trip_price_history_endpoint(
    trip_id: str,
    depart_after: Optional[str] = None,
    depart_before: Optional[str] = None,
    max_stops: Optional[int] = None,
) -> dict:
    trip = _require_trip(trip_id)
    if max_stops is not None and max_stops < 0:
        raise HTTPException(400, "max_stops must be >= 0")

    records = load_normalized_departures()
    batch_records = load_collection_batches()
    try:
        history = get_trip_price_history(
            records,
            batch_records,
            trip["origin"],
            trip["destination"],
            trip["departure_date"],
            trip["return_date"],
            depart_after=depart_after,
            depart_before=depart_before,
            max_stops=max_stops,
        )
    except ValueError as e:
        raise HTTPException(400, str(e))

    return {
        "trip_id": trip_id,
        "origin": trip["origin"],
        "destination": trip["destination"],
        "departure_date": trip["departure_date"],
        "return_date": trip["return_date"],
        "history": history,
    }


@app.get("/api/trips/{trip_id}/batches/{collection_batch_id}/flights")
def get_trip_batch_flights_endpoint(
    trip_id: str,
    collection_batch_id: str,
    depart_after: Optional[str] = None,
    depart_before: Optional[str] = None,
    max_stops: Optional[int] = None,
    sort_by: str = "departure",
) -> dict:
    trip = _require_trip(trip_id)
    if max_stops is not None and max_stops < 0:
        raise HTTPException(400, "max_stops must be >= 0")
    if sort_by not in _SORT_MODES:
        raise HTTPException(400, f"sort_by must be one of {sorted(_SORT_MODES)}")

    records = load_normalized_departures()
    batch_records = load_collection_batches()

    scrape_ids_by_batch = _group_scrape_ids_by_batch(batch_records)
    scrape_ids = scrape_ids_by_batch.get(collection_batch_id)
    if scrape_ids is None or not _is_complete_for_search(
        records,
        scrape_ids,
        trip["origin"],
        trip["destination"],
        trip["departure_date"],
        trip["return_date"],
    ):
        raise HTTPException(
            404, f"No complete batch {collection_batch_id!r} for trip {trip_id!r}"
        )

    flights = _build_flights_for_batch(
        records,
        scrape_ids,
        trip["origin"],
        trip["destination"],
        trip["departure_date"],
        trip["return_date"],
    )
    try:
        flights = filter_flights(
            flights, depart_after=depart_after, depart_before=depart_before, max_stops=max_stops
        )
    except ValueError as e:
        raise HTTPException(400, str(e))
    flights = sort_flights(flights, sort_by)

    matching_records = [
        r
        for r in records
        if r.scrape_id in scrape_ids
        and _matches_search_context(
            r, trip["origin"], trip["destination"], trip["departure_date"], trip["return_date"]
        )
    ]
    observed_at = _batch_start_observed_at(collection_batch_id, matching_records)

    return {
        "trip_id": trip_id,
        "collection_batch_id": collection_batch_id,
        "observed_at": observed_at,
        "count": len(flights),
        "flights": flights,
    }
