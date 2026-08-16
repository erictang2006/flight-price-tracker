import hashlib
from collections import defaultdict
from dataclasses import replace
from datetime import datetime
from typing import Optional


def build_match_key(
    origin: str,
    destination: str,
    departure_date: str,
    return_date: str,
    normalized_airline: str,
    departure_time_normalized: Optional[str],
    arrival_time_normalized: Optional[str],
    duration_minutes: Optional[int],
    stops: int,
    layover_airport_codes: str,
    layover_durations: str,
) -> str:
    """Conservative flight-identity key. Includes return_date because
    displayed_roundtrip_price is priced for a specific outbound+return
    combination - the same outbound flight with a different return date
    is a different (non-comparable) itinerary price, so this is really a
    search-itinerary identity rather than a pure physical-flight identity.
    That's intentional for V1, since round-trip price comparison is the
    actual use case; splitting physical_flight_id from search_context_id
    is deferred, not built now.

    layover_durations (the per-leg wait time at each layover airport, e.g.
    "1h 40m|5h 34m") is included alongside layover_airport_codes because
    layover_airport_codes alone isn't enough to identify a multi-stop
    itinerary - confirmed live on a BOS-REK route where 4+ genuinely
    different Priceline/Expedia itineraries (different specific connecting
    flights through the same two layover airports) shared identical
    origin/destination/departure_date/return_date/airline/departure_time/
    arrival_time/duration_minutes/stops/layover_airport_codes, differing
    only in how long each layover actually was - without this field they
    collapsed into one flight_match_id and displayed as if they were
    repeated price observations of a single flight.

    Deliberately excludes result_position, displayed_roundtrip_price,
    source, scrape_id, and observed_at - those describe an observation/
    offer, not the underlying flight. No fuzzy matching: two rows either
    produce the identical key or they don't match at all."""
    return "|".join(
        [
            origin,
            destination,
            departure_date,
            return_date,
            normalized_airline,
            departure_time_normalized or "",
            arrival_time_normalized or "",
            str(duration_minutes) if duration_minutes is not None else "",
            str(stops),
            layover_airport_codes,
            layover_durations,
        ]
    )


def build_match_id(match_key: str) -> str:
    return "fm_" + hashlib.sha1(match_key.encode()).hexdigest()[:12]


def reconcile_layover_gaps(records: list) -> list:
    """Conservative reconciliation on top of the strict build_match_key
    identity: a source that doesn't expose layover_airport_codes for a
    1-stop flight (currently CheapOair, systematically, in observed data)
    otherwise gets its own separate flight_match_id from an
    otherwise-identical row that does expose it (e.g. Expedia/Priceline
    showing "JFK"), splitting one real flight into two groups.

    For each bucket of records sharing everything build_match_key uses
    EXCEPT layover_airport_codes, if there is exactly one distinct
    non-empty layover_airport_codes value present, every blank-layover
    record in that bucket is reassigned to that value's existing
    flight_match_key/flight_match_id. Zero known values (nothing to
    reconcile toward - including every nonstop flight, which is always
    blank for all sources) or two-or-more conflicting known values (can't
    tell which is right) are left untouched - no guessing.

    Only flight_match_key/flight_match_id are ever changed. A reconciled
    record's own layover_airport_codes (and every other field) is left
    exactly as parsed - this asserts "we believe this is the same
    flight," never "this source told us the layover was JFK"."""
    buckets: dict = defaultdict(list)
    for record in records:
        coarse_signature = (
            record.origin,
            record.destination,
            record.departure_date,
            record.return_date,
            record.normalized_airline,
            record.departure_time_normalized,
            record.arrival_time_normalized,
            record.duration_minutes,
            record.stops,
        )
        buckets[coarse_signature].append(record)

    replacement_for_id: dict = {}
    for bucket in buckets.values():
        known_values = {r.layover_airport_codes for r in bucket if r.layover_airport_codes}
        if len(known_values) != 1:
            continue
        canonical_value = next(iter(known_values))
        canonical_record = next(r for r in bucket if r.layover_airport_codes == canonical_value)
        for record in bucket:
            if not record.layover_airport_codes:
                replacement_for_id[id(record)] = canonical_record

    result = []
    for record in records:
        canonical_record = replacement_for_id.get(id(record))
        if canonical_record is None:
            result.append(record)
        else:
            result.append(
                replace(
                    record,
                    flight_match_key=canonical_record.flight_match_key,
                    flight_match_id=canonical_record.flight_match_id,
                )
            )
    return result


def match_flights(records: list) -> dict:
    """Groups NormalizedDeparture records by flight_match_id."""
    groups: dict = {}
    for record in records:
        groups.setdefault(record.flight_match_id, []).append(record)
    return groups


def _parsed_observed_at(record) -> datetime:
    return datetime.fromisoformat(record.observed_at)


def latest_offers(records: list, flight_match_id: str) -> dict:
    """Most recent observation per source for one matched flight."""
    matched = [r for r in records if r.flight_match_id == flight_match_id]
    latest: dict = {}
    for record in matched:
        current = latest.get(record.source)
        if current is None or _parsed_observed_at(record) > _parsed_observed_at(current):
            latest[record.source] = record
    return latest


def price_history(records: list, flight_match_id: str) -> list:
    """Every historical observation for one matched flight, oldest first.
    Never deduplicated beyond what the scrapers themselves already
    guarantee (their own within-run dedup) - repeated observations of the
    same flight/source/price at different times are all kept."""
    matched = [r for r in records if r.flight_match_id == flight_match_id]
    return sorted(matched, key=_parsed_observed_at)


def offers_for_batch(
    records: list,
    batch_records: list,
    flight_match_id: str,
    collection_batch_id: str,
) -> list:
    """Observations for one matched flight, restricted to scrape_ids that
    were part of the given collection_batch_id (per data/collection_batches.csv)."""
    scrape_ids_in_batch = {
        b["scrape_id"]
        for b in batch_records
        if b["collection_batch_id"] == collection_batch_id
    }
    return [
        r
        for r in records
        if r.flight_match_id == flight_match_id and r.scrape_id in scrape_ids_in_batch
    ]
