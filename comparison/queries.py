import re
from datetime import datetime
from typing import Optional

from comparison.matcher import match_flights, price_history

REQUIRED_SOURCES = {"Expedia", "Priceline", "CheapOair"}
SOURCE_ORDER = ("Expedia", "Priceline", "CheapOair", "Trip.com", "Hotwire")
_HHMM_RE = re.compile(r"^(\d{2}):(\d{2})$")
_BATCH_ID_FORMAT = "batch_%Y%m%d_%H%M%S_%f"


def _batch_start_observed_at(batch_id: str, matching_records: list) -> str:
    """The collection cycle's start time - when this batch's ID was
    generated in main.py, before any source was scraped - rather than
    max(observed_at), which is when the *last* source in the batch
    finished (a few minutes later). batch_id encodes a naive local
    timestamp (no UTC offset), so the offset is taken from one of this
    same batch's own real observed_at values - never assumed/hardcoded,
    since all of a batch's records come from the same run/machine/clock.
    Falls back to max(observed_at) if batch_id doesn't match the one
    format main.py has ever generated (defensive only)."""
    try:
        batch_start = datetime.strptime(batch_id, _BATCH_ID_FORMAT)
    except ValueError:
        return max(r.observed_at for r in matching_records)

    reference_offset = datetime.fromisoformat(matching_records[0].observed_at).tzinfo
    return batch_start.replace(tzinfo=reference_offset).isoformat()


def _matches_search_context(
    record, origin: str, destination: str, departure_date: str, return_date: str
) -> bool:
    return (
        record.origin == origin
        and record.destination == destination
        and record.departure_date == departure_date
        and record.return_date == return_date
    )


def _is_complete_for_search(
    records: list,
    scrape_ids: set,
    origin: str,
    destination: str,
    departure_date: str,
    return_date: str,
) -> bool:
    """A batch is complete for a given search context only if each required
    source has at least one observation, within this batch's scrape_ids,
    matching that exact origin/destination/departure_date/return_date -
    not merely "ran during this batch" for some other route."""
    sources_present = {
        r.source
        for r in records
        if r.scrape_id in scrape_ids
        and _matches_search_context(r, origin, destination, departure_date, return_date)
    }
    return REQUIRED_SOURCES.issubset(sources_present)


def _group_scrape_ids_by_batch(batch_records: list) -> dict:
    scrape_ids_by_batch: dict = {}
    for b in batch_records:
        scrape_ids_by_batch.setdefault(b["collection_batch_id"], set()).add(b["scrape_id"])
    return scrape_ids_by_batch


def _build_flights_for_batch(
    records: list,
    scrape_ids: set,
    origin: str,
    destination: str,
    departure_date: str,
    return_date: str,
) -> list:
    """Matched flights (grouped by flight_match_id, offers grouped by
    source) for one batch's scrape_ids and one search context. Shared by
    get_latest_complete_batch_flights (latest batch only) and
    get_trip_price_history (every complete historical batch)."""
    matching_records = [
        r
        for r in records
        if r.scrape_id in scrape_ids
        and _matches_search_context(r, origin, destination, departure_date, return_date)
    ]

    flights = []
    for flight_match_id, group in match_flights(matching_records).items():
        canonical = group[0]

        offers: dict = {}
        for r in group:
            offers.setdefault(r.source, []).append(
                {
                    "price": r.displayed_roundtrip_price,
                    "fare_brand": r.fare_brand,
                    "observed_at": r.observed_at,
                    "scrape_id": r.scrape_id,
                }
            )

        flights.append(
            {
                "flight_match_id": flight_match_id,
                "airline": canonical.normalized_airline,
                "departure_time": canonical.departure_time_normalized,
                "arrival_time": canonical.arrival_time_normalized,
                "duration_minutes": canonical.duration_minutes,
                "stops": canonical.stops,
                "layover_airport_codes": canonical.layover_airport_codes,
                "arrival_day_offset": canonical.arrival_day_offset,
                "offers": offers,
            }
        )

    flights.sort(
        key=lambda f: (
            f["departure_time"] is None,
            f["departure_time"],
            f["duration_minutes"] is None,
            f["duration_minutes"],
        )
    )
    return flights


def get_latest_complete_batch_flights(
    records: list,
    batch_records: list,
    origin: str,
    destination: str,
    departure_date: str,
    return_date: str,
) -> dict:
    """Latest collection batch that is complete (Expedia + Priceline +
    CheapOair all present) *for this specific search context*, with its
    matched flights grouped by flight_match_id and offers grouped by
    source. A batch where all three sources ran, but not for this route/
    date, does not count - completeness is evaluated relative to the
    requested search, not globally."""
    scrape_ids_by_batch = _group_scrape_ids_by_batch(batch_records)

    chosen_batch_id = None
    for batch_id in sorted(scrape_ids_by_batch, reverse=True):
        scrape_ids = scrape_ids_by_batch[batch_id]
        if _is_complete_for_search(
            records, scrape_ids, origin, destination, departure_date, return_date
        ):
            chosen_batch_id = batch_id
            break

    if chosen_batch_id is None:
        return {"collection_batch_id": None, "flights": []}

    flights = _build_flights_for_batch(
        records, scrape_ids_by_batch[chosen_batch_id], origin, destination, departure_date, return_date
    )
    return {"collection_batch_id": chosen_batch_id, "flights": flights}


def _is_usable_price(price) -> bool:
    return isinstance(price, (int, float)) and not isinstance(price, bool)


def get_cheapest_offer(flight: dict) -> Optional[dict]:
    """Lowest-priced offer across all sources/observations for one matched
    flight. Offers with a missing/unusable price are ignored entirely -
    never treated as "cheapest" and never compared against a real price.
    Returns None if no offer has a usable price. Ties (identical price)
    are broken deterministically by source name, then original offer
    order within that source, so repeated calls always return the same
    offer regardless of dict iteration order."""
    candidates = []
    for source, offers in flight["offers"].items():
        for index, offer in enumerate(offers):
            if _is_usable_price(offer.get("price")):
                candidates.append((offer["price"], source, index, offer))

    if not candidates:
        return None

    price, source, _index, offer = min(candidates, key=lambda c: (c[0], c[1], c[2]))
    return {
        "source": source,
        "price": price,
        "fare_brand": offer["fare_brand"],
        "observed_at": offer["observed_at"],
        "scrape_id": offer["scrape_id"],
    }


def _validate_hhmm(value: str, param_name: str) -> None:
    match = _HHMM_RE.match(value)
    if not match:
        raise ValueError(
            f"{param_name}={value!r} must be a zero-padded 24-hour \"HH:MM\" string"
        )
    hour, minute = int(match.group(1)), int(match.group(2))
    if not (0 <= hour <= 23 and 0 <= minute <= 59):
        raise ValueError(
            f"{param_name}={value!r} is not a valid 24-hour time"
        )


def filter_flights(
    flights: list,
    depart_after: Optional[str] = None,
    depart_before: Optional[str] = None,
    max_stops: Optional[int] = None,
) -> list:
    """Returns a new filtered list; never mutates the input list/dicts.

    depart_after/depart_before are inclusive "HH:MM" (24h, zero-padded)
    bounds compared lexicographically against each flight's normalized
    departure_time - valid because both sides are always zero-padded
    24h strings. Malformed bounds raise ValueError rather than silently
    producing wrong results. A flight with no parseable departure_time is
    excluded whenever a time bound is active, rather than guessed at.

    max_stops keeps flights with stops <= max_stops (0 = nonstop only);
    None means no stop filtering. Uses the existing numeric stops field,
    never layover_airport_codes."""
    if depart_after is not None:
        _validate_hhmm(depart_after, "depart_after")
    if depart_before is not None:
        _validate_hhmm(depart_before, "depart_before")

    result = []
    for flight in flights:
        if depart_after is not None or depart_before is not None:
            departure_time = flight["departure_time"]
            if departure_time is None:
                continue
            if depart_after is not None and departure_time < depart_after:
                continue
            if depart_before is not None and departure_time > depart_before:
                continue

        if max_stops is not None and flight["stops"] > max_stops:
            continue

        result.append(flight)

    return result


_SORT_MODES = {"departure", "cheapest", "duration"}


def sort_flights(flights: list, sort_by: str) -> list:
    """Returns a new sorted list; never mutates the input list.

    sort_by in {"departure", "cheapest", "duration"}. Missing/unparseable
    values (no departure_time, no duration_minutes, no priced offer) sort
    last rather than crashing. Ties broken by departure_time, then
    duration_minutes, then flight_match_id (skipping whichever of those
    is already the primary key) so results are fully deterministic."""
    if sort_by not in _SORT_MODES:
        raise ValueError(f"sort_by={sort_by!r} must be one of {sorted(_SORT_MODES)}")

    def departure_key(f):
        return (f["departure_time"] is None, f["departure_time"])

    def duration_key(f):
        return (f["duration_minutes"] is None, f["duration_minutes"])

    def cheapest_key(f):
        cheapest = get_cheapest_offer(f)
        price = cheapest["price"] if cheapest is not None else None
        return (price is None, price)

    if sort_by == "departure":
        key = lambda f: (departure_key(f), duration_key(f), f["flight_match_id"])
    elif sort_by == "duration":
        key = lambda f: (duration_key(f), departure_key(f), f["flight_match_id"])
    else:
        key = lambda f: (cheapest_key(f), departure_key(f), f["flight_match_id"])

    return sorted(flights, key=key)


def get_trip_price_history(
    records: list,
    batch_records: list,
    origin: str,
    destination: str,
    departure_date: str,
    return_date: str,
    depart_after: Optional[str] = None,
    depart_before: Optional[str] = None,
    max_stops: Optional[int] = None,
) -> list:
    """One point per historical collection batch that is complete for this
    search context, each representing the cheapest usable offer among
    flights matching the given filters at that snapshot. Batches with no
    qualifying flight after filtering are skipped entirely - never a
    fabricated/null point. Batch order is oldest-first (collection_batch_id
    strings are chronologically sortable, per main.py's batch_id format).

    Built entirely from existing pieces: _is_complete_for_search,
    _build_flights_for_batch, filter_flights, and get_cheapest_offer - no
    new matching/selection logic. filter_flights's ValueError (malformed
    depart_after/depart_before) propagates to the caller unchanged."""
    scrape_ids_by_batch = _group_scrape_ids_by_batch(batch_records)

    history = []
    for batch_id in sorted(scrape_ids_by_batch):
        scrape_ids = scrape_ids_by_batch[batch_id]
        if not _is_complete_for_search(
            records, scrape_ids, origin, destination, departure_date, return_date
        ):
            continue

        matching_records = [
            r
            for r in records
            if r.scrape_id in scrape_ids
            and _matches_search_context(r, origin, destination, departure_date, return_date)
        ]
        if not matching_records:
            continue
        batch_observed_at = _batch_start_observed_at(batch_id, matching_records)

        flights = _build_flights_for_batch(
            records, scrape_ids, origin, destination, departure_date, return_date
        )
        flights = filter_flights(
            flights, depart_after=depart_after, depart_before=depart_before, max_stops=max_stops
        )
        if not flights:
            continue

        candidates = []
        for flight in flights:
            cheapest = get_cheapest_offer(flight)
            if cheapest is not None:
                candidates.append((cheapest["price"], flight["flight_match_id"], cheapest["source"], flight, cheapest))
        if not candidates:
            continue

        _, _, _, flight, cheapest = min(candidates, key=lambda c: (c[0], c[1], c[2]))

        history.append(
            {
                "collection_batch_id": batch_id,
                "observed_at": batch_observed_at,
                "price": cheapest["price"],
                "source": cheapest["source"],
                "flight_match_id": flight["flight_match_id"],
                "airline": flight["airline"],
                "departure_time": flight["departure_time"],
                "arrival_time": flight["arrival_time"],
            }
        )

    return history


def get_flight_history(records: list, flight_match_id: str) -> Optional[dict]:
    """UI-friendly price history across ALL scrape runs (not batch-scoped)
    for one matched flight - reuses matcher.price_history() rather than
    reimplementing chronological selection. Returns None if flight_match_id
    doesn't exist in records at all (caller maps this to 404)."""
    matched = price_history(records, flight_match_id)
    if not matched:
        return None

    # Prefer a record with a known layover_airport_codes over the plain
    # "any one record" pattern used elsewhere - a reconciled flight can
    # mix a blank-layover CheapOair observation with a non-blank Expedia/
    # Priceline one under the same flight_match_id, and matched[0] being
    # chronologically oldest doesn't mean it's the most informative. This
    # only picks among values ALREADY observed - never fabricates one.
    canonical = next((r for r in matched if r.layover_airport_codes), matched[0])

    history: dict = {source: [] for source in SOURCE_ORDER}
    for r in matched:
        history[r.source].append(
            {
                "price": r.displayed_roundtrip_price,
                "fare_brand": r.fare_brand,
                "observed_at": r.observed_at,
                "scrape_id": r.scrape_id,
            }
        )

    return {
        "flight_match_id": flight_match_id,
        "flight": {
            "airline": canonical.normalized_airline,
            "origin": canonical.origin,
            "destination": canonical.destination,
            "departure_date": canonical.departure_date,
            "return_date": canonical.return_date,
            "departure_time": canonical.departure_time_normalized,
            "arrival_time": canonical.arrival_time_normalized,
            "duration_minutes": canonical.duration_minutes,
            "stops": canonical.stops,
            "layover_airport_codes": canonical.layover_airport_codes,
        },
        "history": history,
    }
