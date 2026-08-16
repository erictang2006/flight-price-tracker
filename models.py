from dataclasses import dataclass
from datetime import datetime
from typing import Optional


@dataclass
class FlightOffer:
    #the time when the flight offer was observed
    observed_at: datetime
    #the source of the flight offer, e.g. "expedia" or "priceline"
    source: str

    airline: str

    depart_date: str
    depart_time: str
    arrival_time: str

    return_date: str
    return_depart_time: str
    return_arrival_time: str

    stops: int
    price: float


@dataclass
class FlightDeparture:
    #groups every row produced by one scrape run, e.g. "expedia_20260809_160300"
    scrape_id: str
    #ISO 8601 with timezone, e.g. "2026-08-09T16:03:00-04:00" - one shared
    #value per run, not per row
    observed_at: str
    #always "Expedia"
    source: str

    origin: str
    destination: str
    departure_date: str
    return_date: str

    #Expedia's own display order for this result within the run, 1-indexed
    result_position: int

    airline: str
    operating_airline: str
    #blank unless Expedia exposes it in the collapsed card view
    flight_numbers: str

    departure_time: str
    arrival_time: str
    duration: str
    duration_minutes: Optional[int]

    stops: int
    #pipe-delimited to preserve every layover on 2+ stop itineraries, e.g.
    #"PHL|FLL" / "4h 8m|2h 21m" / "248|141" - single value (no delimiter)
    #for 1-stop, all blank for nonstop. Only populated when a source's own
    #card text exposes the code - never guessed from the layover city name.
    layover_airport_codes: str
    layover_airport_names: str
    layover_durations: str
    layover_minutes_list: str

    #e.g. "Basic Economy" - blank if the source doesn't expose a fare tier
    #breakdown in its collapsed card view
    fare_brand: str

    #the source's displayed round-trip price for this departure selection,
    #not the final confirmed price after a return flight is chosen
    displayed_roundtrip_price: float
    currency: str


@dataclass
class CollectionBatchRecord:
    #groups every source's scrape_id run as part of one main.py cycle,
    #e.g. "batch_20260811_090000_482913"
    collection_batch_id: str
    source: str
    scrape_id: str
    observed_at: str