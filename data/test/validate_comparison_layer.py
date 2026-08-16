"""Throwaway validation script - reads the REAL historical CSVs read-only,
never writes to them. Confirms the JetBlue 6pm nonstop match across all
three sources and that historical observations are preserved distinctly."""
import sys

sys.path.insert(0, "/Users/erictang/flight-price-tracker")

from comparison.load_data import load_normalized_departures
from comparison.matcher import latest_offers, price_history

records = load_normalized_departures()
print(f"Loaded {len(records)} normalized departure records total.")

jetblue_6pm = [
    r
    for r in records
    if r.normalized_airline == "JetBlue Airways"
    and r.stops == 0
    and r.departure_time_normalized == "18:00"
    and r.arrival_time_normalized == "20:28"
]

print(f"\nFound {len(jetblue_6pm)} JetBlue 18:00->20:28 nonstop rows across all sources:")
match_ids = set()
for r in jetblue_6pm:
    print(
        f"  source={r.source:10s} scrape_id={r.scrape_id:28s} "
        f"observed_at={r.observed_at} price=${r.displayed_roundtrip_price} "
        f"match_id={r.flight_match_id}"
    )
    match_ids.add(r.flight_match_id)

print(f"\nDistinct flight_match_id values among these rows: {len(match_ids)}")
print("PASS: all sources share one match id" if len(match_ids) == 1 else "FAIL: mismatch!")

if match_ids:
    match_id = next(iter(match_ids))

    print(f"\n--- latest_offers({match_id}) ---")
    for source, r in latest_offers(records, match_id).items():
        print(f"  {source}: ${r.displayed_roundtrip_price} observed {r.observed_at}")

    print(f"\n--- price_history({match_id}) ---")
    for r in price_history(records, match_id):
        print(f"  {r.observed_at}  {r.source:10s} ${r.displayed_roundtrip_price}")

# Spot-check day offset behavior
print("\n--- arrival_day_offset spot checks ---")
cheapoair_plus1 = next(
    (r for r in records if r.source == "CheapOair" and "+1" in r.arrival_time), None
)
if cheapoair_plus1:
    print(
        f"CheapOair '+1' row: arrival_time={cheapoair_plus1.arrival_time!r} "
        f"-> arrival_time_normalized={cheapoair_plus1.arrival_time_normalized!r} "
        f"arrival_day_offset={cheapoair_plus1.arrival_day_offset!r}"
    )
else:
    print("No CheapOair '+1' row found in current data.")

non_cheapoair = next((r for r in records if r.source != "CheapOair"), None)
if non_cheapoair:
    print(
        f"{non_cheapoair.source} row (no explicit marker): "
        f"arrival_time={non_cheapoair.arrival_time!r} "
        f"arrival_day_offset={non_cheapoair.arrival_day_offset!r} (expect None)"
    )
