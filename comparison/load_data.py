import csv
import os

from comparison.matcher import build_match_id, build_match_key, reconcile_layover_gaps
from comparison.normalize import NormalizedDeparture, normalize_airline, normalize_time

DEFAULT_CSV_PATHS = {
    "Expedia": "data/expedia_departures.csv",
    "Priceline": "data/priceline_departures.csv",
    "CheapOair": "data/cheapoair_departures.csv",
    "Trip.com": "data/trip_departures.csv",
    "Hotwire": "data/hotwire_departures.csv",
}


def _normalize_row(row: dict) -> NormalizedDeparture:
    normalized_airline = normalize_airline(row["airline"])
    departure_time_normalized, _ = normalize_time(row["departure_time"])
    arrival_time_normalized, arrival_day_offset = normalize_time(row["arrival_time"])
    duration_minutes = int(row["duration_minutes"]) if row["duration_minutes"] else None

    match_key = build_match_key(
        origin=row["origin"],
        destination=row["destination"],
        departure_date=row["departure_date"],
        return_date=row["return_date"],
        normalized_airline=normalized_airline,
        departure_time_normalized=departure_time_normalized,
        arrival_time_normalized=arrival_time_normalized,
        duration_minutes=duration_minutes,
        stops=int(row["stops"]),
        layover_airport_codes=row["layover_airport_codes"],
        layover_durations=row["layover_durations"],
    )
    match_id = build_match_id(match_key)

    return NormalizedDeparture(
        scrape_id=row["scrape_id"],
        observed_at=row["observed_at"],
        source=row["source"],
        origin=row["origin"],
        destination=row["destination"],
        departure_date=row["departure_date"],
        return_date=row["return_date"],
        result_position=int(row["result_position"]),
        airline=row["airline"],
        operating_airline=row["operating_airline"],
        flight_numbers=row["flight_numbers"],
        departure_time=row["departure_time"],
        arrival_time=row["arrival_time"],
        duration=row["duration"],
        duration_minutes=duration_minutes,
        stops=int(row["stops"]),
        layover_airport_codes=row["layover_airport_codes"],
        layover_airport_names=row["layover_airport_names"],
        layover_durations=row["layover_durations"],
        layover_minutes_list=row["layover_minutes_list"],
        fare_brand=row["fare_brand"],
        displayed_roundtrip_price=float(row["displayed_roundtrip_price"]),
        currency=row["currency"],
        normalized_airline=normalized_airline,
        departure_time_normalized=departure_time_normalized,
        arrival_time_normalized=arrival_time_normalized,
        arrival_day_offset=arrival_day_offset,
        flight_match_key=match_key,
        flight_match_id=match_id,
    )


def load_normalized_departures(paths: dict = None) -> list:
    """Reads all raw departure CSVs (read-only) and returns one
    NormalizedDeparture per row. Missing files are skipped rather than
    erroring, so this works even before every source has been scraped.

    Applies reconcile_layover_gaps() once, globally, before returning -
    this corrects flight_match_id for records whose source didn't expose
    layover_airport_codes (currently CheapOair) when exactly one other
    source's value is available to reconcile toward. Doing it here means
    every consumer (get_latest_complete_batch_flights, offers_for_batch,
    latest_offers, price_history) sees the corrected identity without
    needing individual changes."""
    paths = paths if paths is not None else DEFAULT_CSV_PATHS

    records = []
    for path in paths.values():
        if not os.path.exists(path):
            continue
        with open(path, newline="") as f:
            for row in csv.DictReader(f):
                records.append(_normalize_row(row))
    return reconcile_layover_gaps(records)


def load_collection_batches(path: str = "data/collection_batches.csv") -> list:
    if not os.path.exists(path):
        return []
    with open(path, newline="") as f:
        return list(csv.DictReader(f))
