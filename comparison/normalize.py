import re
from dataclasses import dataclass
from typing import Optional

# Explicit map of the airline name variants actually seen across the three
# raw CSVs (Expedia/Priceline/CheapOair). Not a fuzzy normalizer - an
# airline not listed here just passes through unchanged (trimmed), so it
# simply won't merge with anything rather than being guessed at.
AIRLINE_NORMALIZATION = {
    "Frontier": "Frontier Airlines",
    "Frontier Airlines": "Frontier Airlines",
    "United": "United Airlines",
    "United Airlines": "United Airlines",
    "Delta": "Delta Air Lines",
    "Delta Air Lines": "Delta Air Lines",
    "JetBlue Airways": "JetBlue Airways",
    "American Airlines": "American Airlines",
    "Southwest Airlines": "Southwest Airlines",
}


def normalize_airline(raw: str) -> str:
    raw = (raw or "").strip()
    return AIRLINE_NORMALIZATION.get(raw, raw)


_TIME_RE = re.compile(r"(\d{1,2}):(\d{2})\s*([APap][Mm])")
_DAY_OFFSET_RE = re.compile(r"\+(\d+)\s*$")


def normalize_time(raw: str) -> tuple:
    """Parses '6:00pm' / '6:00 pm' / '12:12 pm +1' into a 24h 'HH:MM'
    string plus an explicit day-offset if a '+N' suffix was literally
    present in the source text - e.g. ("18:00", None) or ("12:12", 1).
    Returns (None, None) if unparseable rather than guessing.

    The day-offset is ONLY ever the explicit marker a source prints
    (currently CheapOair's "+1"/"+2"). It is deliberately NOT derived from
    departure_time + duration_minutes: that arithmetic only holds when
    origin and destination share a timezone, which isn't true in general
    (departure/arrival times are each local to their own airport).
    """
    if not raw:
        return None, None

    text = raw.strip()
    offset_match = _DAY_OFFSET_RE.search(text)
    explicit_offset = int(offset_match.group(1)) if offset_match else None
    if offset_match:
        text = text[: offset_match.start()].strip()

    time_match = _TIME_RE.search(text)
    if not time_match:
        return None, explicit_offset

    hour_str, minute, meridiem = time_match.groups()
    hour = int(hour_str) % 12
    if meridiem.lower() == "pm":
        hour += 12

    return f"{hour:02d}:{minute}", explicit_offset


@dataclass
class NormalizedDeparture:
    # raw passthrough fields (unchanged from FlightDeparture)
    scrape_id: str
    observed_at: str
    source: str
    origin: str
    destination: str
    departure_date: str
    return_date: str
    result_position: int
    airline: str
    operating_airline: str
    flight_numbers: str
    departure_time: str
    arrival_time: str
    duration: str
    duration_minutes: Optional[int]
    stops: int
    layover_airport_codes: str
    layover_airport_names: str
    layover_durations: str
    layover_minutes_list: str
    fare_brand: str
    displayed_roundtrip_price: float
    currency: str

    # derived fields
    normalized_airline: str
    departure_time_normalized: Optional[str]
    arrival_time_normalized: Optional[str]
    #only ever an explicit marker from the source (e.g. CheapOair's "+1") -
    #never derived from departure_time + duration_minutes, since that math
    #assumes origin/destination share a timezone
    arrival_day_offset: Optional[int]
    flight_match_key: str
    flight_match_id: str
