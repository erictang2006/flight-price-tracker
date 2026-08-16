import random
import re
import time
from datetime import datetime
from typing import Optional

from playwright.sync_api import Page

from expedia.expedia_challenge import handle_challenge
from models import FlightDeparture
from utils import (
    click_and_verify_focus,
    dedupe_departures,
    duration_to_minutes,
    foreground_lock,
    make_scrape_id,
)

# Matches Expedia's accessible summary text for a departure card. Two
# templates seen in practice:
#   "Select American Airlines flight, departing at 7:55am, arriving at
#    12:09pm, priced at $233 Roundtrip per traveler."
#   "Select and show fare information for Southwest Airlines flight,
#    departing at 5:25am from Boston, arriving at 1:10pm in Raleigh,
#    Priced at $387 Roundtrip per traveler, 2 left at this price."
# (the second appears on scarcity-flagged fares, e.g. "X left at this
# price"). ".*?" before the capture skips any prefix noise ("and show fare
# information for ", badge text, etc.) since airline names always start
# with a capital letter; the "from"/"in" city clauses and "Priced" casing
# are both optional/case-insensitive to cover both templates.
_SUMMARY_RE = re.compile(
    r"Select .*?([A-Z][A-Za-z ]+?) flight, "
    r"departing at ([\d:apm]+)(?: from [^,]+)?, "
    r"arriving at ([\d:apm]+)(?: in [^,]+)?, "
    r"[Pp]riced at \$([\d,.]+) Roundtrip per traveler"
)
# Only gives the layover city name (e.g. "New York"), which is ambiguous
# between JFK/LGA/EWR - kept as a secondary human-readable field. The
# optional abbreviation-prefix group avoids truncating "St. Louis" down to
# "St" (its own period otherwise looks like the sentence boundary), while
# staying narrow enough not to swallow real sentence breaks like
# "...in Charlotte. American Airlines operated by...".
_HIDDEN_LAYOVER_CITY_RE = re.compile(
    r"Layover for [^.]* in ((?:(?:St|Ft|Mt|Pt|Mc)\.\s)?[A-Za-z .]+?)\."
)
_TRUNCATED_NAME_BLOCKLIST = {"St", "Ft", "Mt", "Pt", "Mc"}
_OPERATED_BY_RE = re.compile(r"operated by ([^.]*)")

# The tertiary-section block's own text is unambiguous, e.g.
# "4h 14m • 1 stop\n54m in PHL" - the airport code Expedia itself prints,
# not a city name we'd have to guess a code for.
_TERTIARY_DURATION_RE = re.compile(r"^((?:\d+h\s*)?\d+m|\d+h)")
_TERTIARY_STOPS_RE = re.compile(r"(\d+)\s+stops?")
_TERTIARY_LAYOVER_RE = re.compile(r"((?:\d+h\s*)?\d+m|\d+h) in ([A-Z]{3})")


def _parse_summary(text: str) -> Optional[dict]:
    summary_match = _SUMMARY_RE.search(text)
    if not summary_match:
        return None

    airline, departure_time, arrival_time, price_str = summary_match.groups()

    # Expedia's hidden summary text has only ever been confirmed to yield
    # one city name total, regardless of stop count - unlike the
    # tertiary-section codes below, this doesn't reliably enumerate a
    # per-layover list for 2+ stop itineraries.
    layover_airport_names = ""
    city_match = _HIDDEN_LAYOVER_CITY_RE.search(text)
    if city_match:
        candidate = city_match.group(1)
        # Even with the abbreviation fix above, don't save an obviously
        # truncated name - leave it blank rather than guess.
        if candidate not in _TRUNCATED_NAME_BLOCKLIST:
            layover_airport_names = candidate

    operating_airline = ""
    operated_by_match = _OPERATED_BY_RE.search(text)
    if operated_by_match:
        operating_airline = operated_by_match.group(1).strip()

    return {
        "airline": airline,
        "departure_time": departure_time,
        "arrival_time": arrival_time,
        "price": float(price_str.replace(",", "")),
        "layover_airport_names": layover_airport_names,
        "operating_airline": operating_airline,
    }


def _parse_tertiary(text: str) -> dict:
    duration_match = _TERTIARY_DURATION_RE.search(text)
    duration = duration_match.group(1) if duration_match else ""

    if "Nonstop" in text:
        stops = 0
    else:
        stops_match = _TERTIARY_STOPS_RE.search(text)
        stops = int(stops_match.group(1)) if stops_match else 0

    # findall (not search) to preserve every layover on 2+ stop itineraries,
    # not just the first.
    layover_matches = _TERTIARY_LAYOVER_RE.findall(text)
    layover_durations = "|".join(duration for duration, code in layover_matches)
    layover_airport_codes = "|".join(code for duration, code in layover_matches)

    return {
        "duration": duration,
        "stops": stops,
        "layover_durations": layover_durations,
        "layover_airport_codes": layover_airport_codes,
    }


def _extract_departure(
    card,
    result_position: int,
    origin: str,
    destination: str,
    depart_date: str,
    return_date: str,
    scrape_id: str,
    observed_at: str,
) -> tuple:
    """Returns (departure_or_None, raw_text_for_debugging)."""
    summary_el = card.locator(
        '[data-test-id="standard-offer-select-link"] .is-visually-hidden'
    ).first
    if summary_el.count() == 0:
        return None, ""

    raw_text = summary_el.inner_text()
    summary = _parse_summary(raw_text)
    if summary is None:
        return None, raw_text

    tertiary_el = card.locator('[data-stid="tertiary-section"]').first
    tertiary_text = tertiary_el.inner_text() if tertiary_el.count() > 0 else ""
    tertiary = _parse_tertiary(tertiary_text)

    layover_minutes_list = "|".join(
        str(duration_to_minutes(d)) if d else ""
        for d in tertiary["layover_durations"].split("|")
    ) if tertiary["layover_durations"] else ""

    departure = FlightDeparture(
        scrape_id=scrape_id,
        observed_at=observed_at,
        source="Expedia",
        origin=origin,
        destination=destination,
        departure_date=depart_date,
        return_date=return_date,
        result_position=result_position,
        airline=summary["airline"],
        operating_airline=summary["operating_airline"],
        # Not exposed anywhere in the collapsed card view (verified against
        # the full page dump) - would require clicking into flight details.
        flight_numbers="",
        departure_time=summary["departure_time"],
        arrival_time=summary["arrival_time"],
        duration=tertiary["duration"],
        duration_minutes=duration_to_minutes(tertiary["duration"]),
        stops=tertiary["stops"],
        layover_airport_codes=tertiary["layover_airport_codes"],
        layover_airport_names=summary["layover_airport_names"],
        layover_durations=tertiary["layover_durations"],
        layover_minutes_list=layover_minutes_list,
        # No fare-tier breakdown exposed in Expedia's collapsed card view
        fare_brand="",
        displayed_roundtrip_price=summary["price"],
        currency="USD",
    )
    return departure, raw_text


def _slow_scroll_until(page: Page, condition_fn, max_steps: int = 60) -> bool:
    for _ in range(max_steps):
        if condition_fn():
            return True
        page.mouse.wheel(0, 400)
        page.wait_for_timeout(350)
    return condition_fn()


def _is_at_bottom(page: Page) -> bool:
    return page.evaluate(
        "(window.innerHeight + window.scrollY) >= (document.body.scrollHeight - 50)"
    )


def _scroll_for_lazy_load(page: Page, cards) -> None:
    """Scrolls and prints Cards/Height only when either changes, requiring
    several consecutive unchanged polls AND being at/near the bottom before
    considering this phase done - a few short unchanged polls is not enough,
    since lazy-loading can pause and then resume."""
    last_count = cards.count()
    last_height = page.evaluate("document.body.scrollHeight")
    print(f"Cards: {last_count} | Height: {last_height}")

    stable_rounds = 0
    max_steps = 150
    stable_rounds_required = 8

    for _ in range(max_steps):
        page.mouse.wheel(0, 500)
        page.wait_for_timeout(500)

        count = cards.count()
        height = page.evaluate("document.body.scrollHeight")

        if count != last_count or height != last_height:
            print(f"Cards: {count} | Height: {height}")
            stable_rounds = 0
        else:
            stable_rounds += 1

        last_count = count
        last_height = height

        if stable_rounds >= stable_rounds_required and _is_at_bottom(page):
            break


def _final_validation(page: Page, cards) -> tuple:
    """The user's exact validation sequence: record, wait ~5s, recount
    (twice), nudge up and back to bottom, wait ~5s, recount again. Returns
    (is_stable, final_count)."""
    initial_count = cards.count()
    initial_height = page.evaluate("document.body.scrollHeight")

    page.wait_for_timeout(5000)
    check1 = cards.count()
    print(f"Stability check 1: {check1} cards")

    page.wait_for_timeout(5000)
    check2 = cards.count()
    print(f"Stability check 2: {check2} cards")

    print("Scrolling slightly up and back down...")
    page.mouse.wheel(0, -600)
    page.wait_for_timeout(400)
    page.mouse.wheel(0, 10_000)
    page.wait_for_timeout(400)

    page.wait_for_timeout(5000)
    final_count = cards.count()
    final_height = page.evaluate("document.body.scrollHeight")
    print(f"Final stability check: {final_count} cards")

    is_stable = (
        initial_count == check1 == check2 == final_count
        and initial_height == final_height
        and _is_at_bottom(page)
    )
    return is_stable, final_count


def scrape_departures(
    page: Page,
    origin: str,
    destination: str,
    depart_date: str,
    return_date: str,
) -> list[FlightDeparture]:
    # One timestamp/id for every row this run produces, rather than each
    # card getting its own datetime.now() during extraction.
    now = datetime.now().astimezone()
    observed_at = now.isoformat(timespec="seconds")
    # make_scrape_id() appends a uuid suffix on top of the timestamp so two
    # trips' Expedia scrapes landing on the same clock tick (bounded
    # parallelism, see collector.py) still can't collide - see its own
    # docstring for why the timestamp alone isn't a guarantee.
    scrape_id = make_scrape_id("expedia", now)

    cards = page.locator('[data-test-id="offer-listing"]')
    cards.first.wait_for(state="visible", timeout=30_000)

    print("Scrolling through Expedia results...")

    show_more_button = page.get_by_role("button", name="Show More Flights")
    found_show_more = _slow_scroll_until(
        page, lambda: show_more_button.count() > 0 and show_more_button.is_visible()
    )

    print(f"Departure cards loaded: {cards.count()}")

    if found_show_more:
        print("Found Show More")
        pre_click_count = cards.count()

        print("Clicking Show More...")
        show_more_button.click()

        try:
            page.wait_for_function(
                "(prevCount) => document.querySelectorAll("
                '\'[data-test-id="offer-listing"]\''
                ").length > prevCount",
                arg=pre_click_count,
                timeout=15_000,
            )
        except Exception:
            pass

        print(f"Departure cards loaded: {cards.count()}")
    else:
        print("Show More not found; continuing with currently loaded results")

    print("Scrolling for lazy-loaded results...")

    # Don't declare victory just because things looked stable once - cycle
    # through scroll-and-verify a few times if the final validation catches
    # any remaining movement, bounded so this can't run forever.
    final_loaded_count = cards.count()
    for _ in range(3):
        _scroll_for_lazy_load(page, cards)
        print()
        print("Reached bottom")

        is_stable, final_loaded_count = _final_validation(page, cards)
        if is_stable:
            break

    print(f"Final loaded card count: {final_loaded_count}")

    departures_by_position: dict = {}
    failed_positions: list = []
    last_raw_text_by_position: dict = {}

    total = cards.count()
    for i in range(total):
        position = i + 1
        card = cards.nth(i)

        departure, raw_text = _extract_departure(
            card, position, origin, destination, depart_date, return_date, scrape_id, observed_at
        )
        if departure is not None:
            departures_by_position[position] = departure
        else:
            failed_positions.append(position)
            last_raw_text_by_position[position] = raw_text

    max_retries = 3
    still_failed_positions: list = []

    for position in failed_positions:
        print(f"Card {position} incomplete, retrying...")
        i = position - 1
        succeeded = False

        for attempt in range(1, max_retries + 1):
            page.wait_for_timeout(700)
            card = cards.nth(i)
            departure, raw_text = _extract_departure(
                card, position, origin, destination, depart_date, return_date, scrape_id, observed_at
            )
            last_raw_text_by_position[position] = raw_text

            if departure is not None:
                departures_by_position[position] = departure
                print(f"Card {position} parsed successfully on retry {attempt}")
                succeeded = True
                break

        if not succeeded:
            print(f"Card {position} failed after {max_retries} retries")
            print(f"Raw card text: {last_raw_text_by_position[position][:300]}")
            still_failed_positions.append(position)

    departures = [departures_by_position[p] for p in sorted(departures_by_position)]

    print(f"Final loaded cards: {final_loaded_count}")
    print(f"Parsed rows: {len(departures)}")
    print(f"Parse failures: {len(still_failed_positions)}")

    deduped = dedupe_departures(departures)
    if len(deduped) < len(departures):
        print(f"Duplicate cards removed (same flight, seen twice this scrape): {len(departures) - len(deduped)}")

    return deduped


def search_expedia(
    sb,
    page: Page,
    origin: str,
    destination: str,
    depart_date: str,
    return_date: str,
) -> list[FlightDeparture]:

    #thi actually opens up the expedia page
    page.goto(
        "https://www.expedia.com/",
        wait_until="domcontentloaded",
    )
    print("Expedia loaded.")

    handle_challenge(page)

    # Held for this whole interactive phase (not just each individual
    # bring_active_window_to_front() call) - see foreground_lock's own
    # docstring: a concurrent trip's OWN bring_active_window_to_front() call
    # can steal OS focus back at any point in between, not just during this
    # call, so every focus-dependent click below needs the same window to
    # still be foreground.
    with foreground_lock():
        # make sure the real OS window has focus so keystrokes actually land
        sb.bring_active_window_to_front()

        # Let the first load settle, then reload once - the Flights widget has
        # been observed not finishing its render on the very first load (races
        # with client-side hydration), and a plain fast reload reads as
        # robotic, so jitter the pre/post delays to human scale.
        time.sleep(random.uniform(2.0, 4.0))
        page.reload(wait_until="domcontentloaded")
        print("Reloaded Expedia.")

        handle_challenge(page)

        sb.bring_active_window_to_front()

        time.sleep(random.uniform(2.5, 4.5))

        # the homepage defaults to the Stays widget, so switch to Flights first
        page.get_by_role("tab", name="Flights").click()
        print("Selected Flights tab.")

        handle_challenge(page)

        sb.bring_active_window_to_front()

        # this tells playwright to find a button with the text "Leaving from" and
        # click it. The exact=False means that it will match any button that
        # contains the text "Leaving from", not just an exact match.
        origin_input = page.get_by_role(
            "textbox",
            name="Leaving from.",
        )

        # Wait for the Flights widget to finish rendering before interacting
        origin_input.wait_for(state="visible", timeout=10_000)

        # Use sb's own CDP session to type, since it actually owns the window's
        # input focus (a second, independent Playwright CDP session can dispatch
        # keys that never get repainted until real OS focus forces a sync)
        click_and_verify_focus(sb, 'input[aria-label*="Leaving from"]')
        sb.press_keys('input[aria-label*="Leaving from"]', origin)

        print("Typed origin:", origin)

        origin_suggestion = page.get_by_role(
            "button",
            name=re.compile(rf"\({re.escape(origin)}\s*-", re.IGNORECASE),
        ).first

        origin_suggestion.wait_for(state="visible", timeout=10_000)
        origin_suggestion.click()

        print("Selected origin:", origin)

        # =========================
         #repeats the same process but for destinations, such as RDU
            # if you typed RDU, it would fill in RDU
        click_and_verify_focus(sb, 'input[aria-label*="Going to"]')
        sb.press_keys('input[aria-label*="Going to"]', destination)

        print("Typed destination:", destination)

        # Find the suggestion whose accessible name contains the airport code
        destination_suggestion = page.get_by_role(
            "button",
            name=re.compile(
                rf"\({re.escape(destination)}\s*-",
                re.IGNORECASE,
            ),
        ).first

        destination_suggestion.wait_for(
            state="visible",
            timeout=10_000,
        )

        destination_suggestion.click()

        print("Selected destination:", destination)

        # =========================

        print("Airports entered successfully.")

        # calls select_dates function to select the departure and return dates
        # on the Expedia website
        select_dates(
            page=page,
            depart_date=depart_date,
            return_date=return_date,
        )

        # clicks the "Search" button to initiate the flight search on Expedia
        page.get_by_role(
            "button",
            name="Search",
            exact=True,
        ).click()

    page.wait_for_load_state("domcontentloaded")
    print("Results URL:", page.url)

    return scrape_departures(page, origin, destination, depart_date, return_date)


def to_expedia_date_name(date_str: str) -> str:
    dt = datetime.strptime(date_str, "%Y-%m-%d")
    return dt.strftime("%A, %B %-d, %Y")


def click_calendar_date(page: Page, date_name: str, max_clicks: int = 24) -> None:
    date_pattern = re.compile(rf"^{re.escape(date_name)}\s*,?\s*$")
    date_button = page.get_by_role("button", name=date_pattern)
    next_month_button = page.get_by_role("button", name="Next month")

    for i in range(max_clicks):
        if date_button.count() > 0 and date_button.first.is_visible():
            print(f"Found {date_name} after {i} clicks")
            break
        print(f"Click {i + 1}: {date_name} not visible yet, clicking next month")
        next_month_button.click()
        page.wait_for_timeout(500)
    else:
        raise RuntimeError(f"Could not find calendar date: {date_name}")

    time.sleep(0.5)
    date_button.first.click()


def select_dates(
    page: Page,
    depart_date: str,
    return_date: str,
) -> None:
    depart_name = to_expedia_date_name(depart_date)
    click_calendar_date(page, depart_name)
    print("Selected depart date:", depart_name)

    time.sleep(1)

    return_name = to_expedia_date_name(return_date)
    click_calendar_date(page, return_name)
    print("Selected return date:", return_name)

    time.sleep(0.5)

    done_button = page.get_by_role("button", name="Done", exact=True)
    if done_button.count() > 0 and done_button.first.is_visible():
        done_button.first.click()
        print("Closed calendar.")
