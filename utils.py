import csv
import fcntl
import os
import re
import threading
import time
import uuid
from contextlib import contextmanager
from dataclasses import asdict, fields
from datetime import datetime
from pathlib import Path
from typing import Optional

from models import FlightDeparture, FlightOffer

_REPO_ROOT = Path(__file__).resolve().parent
_FOREGROUND_LOCK_PATH = _REPO_ROOT / "data" / ".foreground.lock"

# Same two-layer reasoning as _csv_write_lock/append_rows_to_csv below:
# threading.Lock covers two trips racing inside the SAME process (both the
# CLI's and the API job's worker pools), the fcntl file lock underneath also
# covers a concurrent CLI run and API-triggered job as separate OS processes.
_foreground_thread_lock = threading.Lock()


@contextmanager
def foreground_lock():
    """Every site module calls sb.bring_active_window_to_front() before the
    interactive (typing/clicking) portion of its search flow - that's a
    real CDP Page.bringToFront(), i.e. a genuine OS-level window-raise, not
    scoped per-tab. Under bounded parallelism (MAX_CONCURRENT_TRIPS > 1 in
    collector.py, each trip its own browser), an untracked concurrent
    bring_active_window_to_front() call from a DIFFERENT trip can steal OS
    focus back at any moment, and a click landing on a window that just
    lost foreground focus can silently fail to focus the form element it
    targeted - confirmed live under K=2 (click_and_verify_focus timeouts
    and "element not found" failures on CheapOair/Hotwire/Trip.com while a
    concurrent trip's own bring_active_window_to_front() fired mid-flow).

    Callers must hold this for their ENTIRE focus-dependent interactive
    phase - from their own bring_active_window_to_front() call through
    their last focus-dependent click (typically the search-submit button) -
    not just around the bring_active_window_to_front() call itself, since
    the race is "did another trip claim the foreground before my NEXT
    click," not "did two bring_active_window_to_front() calls overlap."
    Released before the slow, non-interactive results-loading/scraping
    phase, so that part still runs fully in parallel across trips."""
    _FOREGROUND_LOCK_PATH.parent.mkdir(parents=True, exist_ok=True)
    with _foreground_thread_lock:
        with open(_FOREGROUND_LOCK_PATH, "w") as f:
            fcntl.flock(f, fcntl.LOCK_EX)
            try:
                yield
            finally:
                fcntl.flock(f, fcntl.LOCK_UN)


def make_scrape_id(source: str, now: datetime) -> str:
    """Builds a scrape_id for one scrape run - a grouping key downstream
    (comparison/queries.py groups rows by it), so it needs to be genuinely
    unique, not just probably unique. A plain microsecond timestamp is
    unique in principle, but the OS clock backing datetime.now() isn't
    guaranteed to actually resolve that finely, and two trips can now
    scrape the same site at close to the same instant (bounded parallelism,
    see collector.py) - so a same-tick collision is rare but real, and
    would silently merge two different scrapes' rows under one id rather
    than raise anything. The uuid4 suffix removes the ambiguity outright."""
    return f"{source}_{now.strftime('%Y%m%d_%H%M%S_%f')}_{uuid.uuid4().hex[:8]}"


def wait_for_challenge_to_clear(
    is_present,
    *,
    timeout_seconds: float = 120.0,
    poll_interval_seconds: float = 3.0,
    description: str = "challenge",
) -> None:
    """Polls is_present() until it returns False or timeout_seconds
    elapses, instead of blocking forever like the page.pause() this
    replaces. A human can still resolve the challenge live in the browser
    window (these sessions are never headless) - this only bounds the
    wait, so a stuck challenge surfaces as a normal timed-out source
    instead of hanging its thread, its browser, and its scraper_lock()/
    collection_lock() slots forever. Threads can't be killed from outside,
    so the only way to reliably reclaim them is for the thread to return on
    its own within a bound - see collector.py's _run_source(). Raises
    TimeoutError, which the caller's own try/except (one level up, in
    scrape_<site>_departures) turns into a normal
    SourceResult(status="failed")."""
    deadline = time.monotonic() + timeout_seconds
    while time.monotonic() < deadline:
        if not is_present():
            return
        time.sleep(poll_interval_seconds)
    raise TimeoutError(f"{description} was not resolved within {timeout_seconds:.0f}s")


def click_and_verify_focus(sb, selector: str, timeout=None, retries: int = 1) -> None:
    """click() that guards against sb's simulated mouse click landing on
    stale coordinates and silently missing the element (typing still
    "works" afterward because type()/press_keys() re-select the element
    directly, which is what made the miss hard to notice)."""
    for attempt in range(retries + 1):
        sb.click(selector, timeout=timeout)
        if sb.find_elements(f"{selector}:focus"):
            return
        if attempt < retries:
            time.sleep(0.3)

    raise RuntimeError(f"Click on {selector!r} did not focus the element.")


def dedupe_departures(departures: list[FlightDeparture]) -> list[FlightDeparture]:
    """Drops exact re-observations of the same flight within a SINGLE
    scrape - confirmed live on Priceline, CheapOair, Expedia, and Trip.com,
    where the same flight can render as two separate DOM cards (e.g.
    Priceline's card selector spans both a "recommended" and a "primary"
    results section - see priceline.py's _CARD_SELECTOR comment). This is
    NOT a fuzzy match: two rows count as the same observation only if
    every field that actually identifies the flight+price is identical.
    operating_airline/fare_brand/flight_numbers/layover_airport_names are
    deliberately excluded from the key since those are exactly the fields
    observed to differ between the same flight's two renderings. Always
    scoped to whatever list is passed in (one scrape's own rows) - never
    touches rows across different scrapes, since repeated observations of
    the same flight over time are the point of this app. Keeps the
    first-seen row, in result_position order."""
    seen = set()
    result = []
    for d in departures:
        key = (
            d.origin, d.destination, d.departure_date, d.return_date,
            d.airline, d.departure_time, d.arrival_time,
            d.duration_minutes, d.stops, d.layover_airport_codes,
            d.layover_durations, d.displayed_roundtrip_price,
        )
        if key in seen:
            continue
        seen.add(key)
        result.append(d)
    return result


def duration_to_minutes(text: str) -> Optional[int]:
    """Parses a human-readable duration like '2h 10m', '4h', or '54m' into
    total minutes. Shared across site scrapers rather than owned by any one
    of them."""
    if not text:
        return None
    hours_match = re.search(r"(\d+)h", text)
    minutes_match = re.search(r"(\d+)m", text)
    if not hours_match and not minutes_match:
        return None
    hours = int(hours_match.group(1)) if hours_match else 0
    minutes = int(minutes_match.group(1)) if minutes_match else 0
    return hours * 60 + minutes


def write_offers_to_csv(offers: list[FlightOffer], path: str) -> None:
    fieldnames = [f.name for f in fields(FlightOffer)]

    with open(path, "w", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=fieldnames)
        writer.writeheader()
        for offer in offers:
            writer.writerow(asdict(offer))


# Serializes concurrent appends from multiple threads in THIS process (e.g.
# two trips collecting at once under bounded parallelism). Cheap in-process
# guard, layered under the fcntl lock below which is what protects against a
# SEPARATE process (CLI vs API server) writing at the same time - neither
# alone covers both cases.
_csv_write_lock = threading.Lock()


def append_rows_to_csv(rows: list, path: str) -> None:
    """Appends dataclass rows to a CSV, writing the header only if the file
    is new/empty, so repeated runs build up historical data instead of
    overwriting it.

    Under concurrent writers (multiple trips collecting at once, possibly
    from different processes), the file-is-new check must happen AFTER
    both locks are held, not before - otherwise two writers could both see
    "no header yet" and both write one, corrupting the file. So this
    acquires the in-process lock, opens the file, takes an exclusive fcntl
    lock on that handle (blocks out other processes too), and only then
    checks the file's actual size to decide whether a header is needed."""
    if not rows:
        return

    dirname = os.path.dirname(path)
    if dirname:
        os.makedirs(dirname, exist_ok=True)

    fieldnames = [f.name for f in fields(type(rows[0]))]

    with _csv_write_lock:
        with open(path, "a", newline="") as f:
            fcntl.flock(f, fcntl.LOCK_EX)
            try:
                file_exists = os.fstat(f.fileno()).st_size > 0
                writer = csv.DictWriter(f, fieldnames=fieldnames)
                if not file_exists:
                    writer.writeheader()
                for row in rows:
                    writer.writerow(asdict(row))
            finally:
                fcntl.flock(f, fcntl.LOCK_UN)
