import re
import time
from datetime import datetime

from playwright.sync_api import Page

from models import FlightDeparture
from trip.trip_challenge import handle_trip_challenge
from utils import (
    click_and_verify_focus,
    dedupe_departures,
    duration_to_minutes,
    foreground_lock,
    make_scrape_id,
)

# Card container found by live-inspecting the actual results page (same tab,
# no new-tab handoff like Priceline/CheapOair - confirmed via live run that
# Search navigates in place). The list is virtualized but, unlike a
# window-recycling virtualizer, cards keep their rendered content once
# scrolled past rather than unmounting it - confirmed live by scrolling well
# past the first cards and finding their content still queryable.
_CARD_SELECTOR = '[data-testid^="u-flight-card-"]'

_STOPS_COUNT_RE = re.compile(r"(\d+)\s+stops?", re.IGNORECASE)
# Matches Trip.com's single-connection layover summary, e.g.
# "1h 24m in Washington D.C." or "30m in Charlotte" - captures the duration
# text and the layover CITY NAME. Confirmed live that Trip.com's collapsed
# card view never exposes a 3-letter layover airport code anywhere (only
# this city name), so layover_airport_codes is always left blank here -
# never inferred from the name.
_LAYOVER_RE = re.compile(r"^((?:\d+h\s*)?\d+m|\d+h)\s+in\s+(.+)$")


def _extract_trip_departure(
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
    raw_text = card.inner_text() if card.count() > 0 else ""

    airline_el = card.get_by_test_id("flights-name")
    if airline_el.count() == 0:
        # Card hasn't actually rendered its content yet (virtualized list
        # placeholder) - retried by the caller, same as every other site.
        return None, raw_text
    airline = airline_el.first.inner_text().strip()

    # The testid itself embeds the full local ISO datetime, e.g.
    # "flight-time-2026-10-16 06:20:00", but the displayed "6:20 AM" text is
    # used instead (matching the 12h "H:MM AM/PM" format every other source
    # writes into FlightDeparture, so comparison/normalize.py's normalize_time
    # parses it the same way). inner_text() inserts a line break between the
    # "6:20 " text node and its nested "AM" span (flex layout, same quirk
    # documented in cheapoair.py) - collapse to a single space.
    time_els = card.locator('[data-testid^="flight-time-"]')
    if time_els.count() < 2:
        return None, raw_text
    departure_time = " ".join(time_els.first.inner_text().split())
    arrival_time = " ".join(time_els.last.inner_text().split())

    duration_el = card.get_by_test_id("flightInfoDuration").first
    duration = " ".join(duration_el.inner_text().split()) if duration_el.count() > 0 else ""

    stop_text_el = card.get_by_test_id("stopInfoText").first
    if stop_text_el.count() == 0:
        return None, raw_text
    stop_text = stop_text_el.inner_text().strip()

    layover_airport_codes = ""
    layover_airport_names = ""
    layover_durations = ""
    layover_minutes_list = ""

    if stop_text == "Nonstop":
        stops = 0
    else:
        stops_count_match = _STOPS_COUNT_RE.match(stop_text)
        if stops_count_match:
            # 2+ stop cards only ever show a stop count here, no per-layover
            # breakdown - leave the layover_* fields blank rather than guess.
            stops = int(stops_count_match.group(1))
        else:
            # A single-connection card shows a layover summary ("1h 24m in
            # Washington D.C.") instead of a stop count.
            stops = 1
            layover_match = _LAYOVER_RE.match(stop_text)
            if layover_match:
                layover_durations = layover_match.group(1)
                layover_airport_names = layover_match.group(2).strip()
                layover_minutes = duration_to_minutes(layover_durations)
                layover_minutes_list = str(layover_minutes) if layover_minutes is not None else ""

    price_el = card.locator('[data-testid^="flight_price_"]').first
    if price_el.count() == 0:
        return None, raw_text
    price_attr = price_el.get_attribute("data-price")
    if not price_attr:
        return None, raw_text

    departure = FlightDeparture(
        scrape_id=scrape_id,
        observed_at=observed_at,
        source="Trip.com",
        origin=origin,
        destination=destination,
        departure_date=depart_date,
        return_date=return_date,
        result_position=result_position,
        airline=airline,
        # No "Operated by"-style distinction exposed in the collapsed card
        # view (confirmed live) - left blank rather than guessed.
        operating_airline="",
        # Not exposed anywhere in the collapsed card view.
        flight_numbers="",
        departure_time=departure_time,
        arrival_time=arrival_time,
        duration=duration,
        duration_minutes=duration_to_minutes(duration),
        stops=stops,
        layover_airport_codes=layover_airport_codes,
        layover_airport_names=layover_airport_names,
        layover_durations=layover_durations,
        layover_minutes_list=layover_minutes_list,
        # No fare-tier breakdown exposed - only one price shown per card.
        fare_brand="",
        displayed_roundtrip_price=float(price_attr),
        currency="USD",
    )
    return departure, raw_text


_LOAD_MORE_SELECTOR = '[class*="m-load-more-btn"]'

# CSS-module class ("m-load-more-btn_9e1e") is combined with its own text
# rather than trusted alone, since that hash suffix is a build artifact that
# can change between deploys. Confirmed live this is a genuinely different
# element from the sidebar filter panel's "Show More" toggle
# (data-testid="hotFilters_showmore", inside .c-filter-common-item) - that
# one only expands/collapses filter checkbox options and never changes the
# flight-card count no matter how many times it's clicked. This one sits
# below the loaded cards and, confirmed live, took a BOS->YTO search from an
# initial 15 cards to 30, then 45, then 48 (matching the page's own "48
# flights" text) across three clicks before disappearing.
_LOAD_MORE_RE = re.compile(r"show more results", re.IGNORECASE)


def load_all_trip_departures(page: Page) -> tuple:
    """Trip.com-specific loader: an explicit "Show more results" button
    below the loaded cards (confirmed live - NOT the same element as the
    sidebar filter panel's "Show More" toggle, which looks identical by
    accessible name but never changes card count; see _LOAD_MORE_SELECTOR
    comment) that must be clicked to load additional batches, same
    peak-tracking approach as Priceline's "View More Flights" since a click
    can transiently dip the count mid-render. Once the button is exhausted,
    the existing virtualized-but-content-persisting list (see
    _CARD_SELECTOR comment) still needs the scroll/settle pass below to
    make sure every already-counted card actually hydrated.

    Returns (final_card_count, stated_total) - stated_total is always None
    for Trip.com (no reliable "X of Y" total text found live), kept for
    logging symmetry with the other sources."""
    cards = page.locator(_CARD_SELECTOR)
    cards.first.wait_for(state="visible", timeout=30_000)

    # Give the initial batch time to mount before interacting - confirmed
    # live that card count stays at 0 for several seconds after Search
    # before jumping straight to an initial batch.
    page.wait_for_timeout(8000)

    load_more = page.locator(_LOAD_MORE_SELECTOR).filter(has_text=_LOAD_MORE_RE)
    peak_count = cards.count()
    quiet_rounds = 0
    quiet_rounds_required = 3
    max_clicks = 30

    print(f"Initial Trip.com departure cards: {peak_count}")

    for _ in range(max_clicks):
        if load_more.count() == 0 or not load_more.first.is_visible():
            print("Show more results button no longer present/visible.")
            break
        load_more.first.scroll_into_view_if_needed()
        load_more.first.click()
        # Give the batch real time to finish rendering before recounting -
        # mirrors Priceline's same wait, since too short a wait here can
        # catch the list mid-render and misread that as the final state.
        page.wait_for_timeout(2500)

        count = cards.count()
        if count > peak_count:
            peak_count = count
            quiet_rounds = 0
            print(f"Departure cards after click: {count}")
        elif count < peak_count:
            print(f"Departure cards: {count} (below peak {peak_count}, still settling)")
            quiet_rounds = 0
        else:
            quiet_rounds += 1
            if quiet_rounds >= quiet_rounds_required:
                print("Card count stopped growing across repeated clicks, stopping.")
                break

    last_count = cards.count()
    peak_count = last_count
    last_height = page.evaluate("document.body.scrollHeight")
    quiet_rounds = 0
    quiet_rounds_required = 8
    max_rounds = 100

    print(f"Cards after Show More clicks, before hydration scroll: {last_count}")

    for _ in range(max_rounds):
        page.mouse.wheel(0, 1200)
        page.wait_for_timeout(600)

        count = cards.count()
        height = page.evaluate("document.body.scrollHeight")

        if count > peak_count:
            peak_count = count

        if count < peak_count:
            print(f"Departure cards: {count} (below peak {peak_count}, still settling)")
            quiet_rounds = 0
        elif count != last_count or height != last_height:
            print(f"Departure cards: {count}")
            quiet_rounds = 0
        else:
            quiet_rounds += 1

        last_count = count
        last_height = height

        at_bottom = page.evaluate(
            "(window.innerHeight + window.scrollY) >= (document.body.scrollHeight - 50)"
        )
        if quiet_rounds >= quiet_rounds_required and at_bottom:
            break

    # Card count/page-height stability alone isn't proof every card actually
    # hydrated - confirmed live that a card can remain stuck as a
    # "list-placeholder-v2__loading is-shimmer" placeholder indefinitely once
    # scrolled past (true virtualization: it only hydrates while near the
    # viewport, and by the time the loop above reaches "stable end" some
    # slots near the tail have already scrolled out of view without ever
    # rendering). Mirrors Expedia's scroll-up-and-back nudge: scroll to the
    # top, then back down in small, slow steps so every already-counted slot
    # gets a second, unhurried pass through the viewport to hydrate.
    page.evaluate("window.scrollTo(0, 0)")
    page.wait_for_timeout(1000)
    for _ in range(30):
        page.mouse.wheel(0, 700)
        page.wait_for_timeout(900)
        at_bottom = page.evaluate(
            "(window.innerHeight + window.scrollY) >= (document.body.scrollHeight - 50)"
        )
        if at_bottom:
            break

    final_count = cards.count()
    print(f"Final loaded Trip.com cards: {final_count}")
    print("Reached stable end")

    return final_count, None


def scrape_trip_departures(
    page: Page,
    origin: str,
    destination: str,
    depart_date: str,
    return_date: str,
) -> list[FlightDeparture]:
    # One timestamp/id for every row this run produces.
    now = datetime.now().astimezone()
    observed_at = now.isoformat(timespec="seconds")
    # make_scrape_id() appends a uuid suffix on top of the timestamp so two
    # trips' Trip.com scrapes landing on the same clock tick (bounded
    # parallelism, see collector.py) still can't collide - see its own
    # docstring for why the timestamp alone isn't a guarantee.
    scrape_id = make_scrape_id("trip", now)

    final_loaded_count, stated_total = load_all_trip_departures(page)

    cards = page.locator(_CARD_SELECTOR)

    departures_by_position: dict = {}
    failed_positions: list = []
    last_raw_text_by_position: dict = {}

    total = cards.count()
    for i in range(total):
        position = i + 1
        card = cards.nth(i)

        departure, raw_text = _extract_trip_departure(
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
            departure, raw_text = _extract_trip_departure(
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

    print("Trip.com stated total: unavailable")
    print(f"Final loaded cards: {final_loaded_count}")
    print(f"Parsed rows: {len(departures)}")
    print(f"Parse failures: {len(still_failed_positions)}")

    deduped = dedupe_departures(departures)
    if len(deduped) < len(departures):
        print(f"Duplicate cards removed (same flight, seen twice this scrape): {len(departures) - len(deduped)}")

    return deduped


def search_trip(
    sb,
    page: Page,
    origin: str,
    destination: str,
    depart_date: str,
    return_date: str,
) -> list[FlightDeparture]:
    # Redundant defense-in-depth: sb_cdp already suppresses navigator.webdriver,
    # but this covers any navigation path where that patch doesn't apply.
    # Registered on the context (not just this page) - Search stays in the
    # same tab on Trip.com (confirmed live, unlike Priceline/CheapOair), but
    # this is still cheap insurance against a future new-tab flow.
    page.context.add_init_script(
        "Object.defineProperty(navigator, 'webdriver', {get: () => undefined});"
    )

    page.goto(
        "https://us.trip.com/?locale=en-us",
        wait_until="domcontentloaded",
    )
    print("Trip.com loaded.")

    # Held for this whole interactive phase (not just the
    # bring_active_window_to_front() call) - see foreground_lock's own
    # docstring for why: a concurrent trip's OWN bring_active_window_to_front()
    # call can steal OS focus back at any point in between, not just during
    # this call, so every focus-dependent click in between needs the same
    # window to still be foreground.
    with foreground_lock():
        # make sure the real OS window has focus so keystrokes actually land
        sb.bring_active_window_to_front()

        time.sleep(2)

        # The homepage defaults to Hotels, switch to Flights first
        flights_tab = page.locator("#trip_searchBoxTabs").get_by_text("Flights")
        flights_tab.wait_for(state="visible", timeout=10_000)
        flights_tab.click()
        print("Selected Flights tab.")

        time.sleep(2)

        # Clicking the wrapper reveals the actual text input underneath.
        # 25s, not the repo's usual 10s: confirmed live (3/3 runs) that this
        # specific wait can lose its budget when Trip.com is dispatched last
        # under per-source concurrency (see collector.py) and starts while
        # another source's CPU-heavy loading phase (e.g. Expedia's
        # scroll-and-stability-check loop) is still running - the old fully
        # sequential design never had a concurrent CPU competitor here, so
        # 10s was always enough. This is the one wait actually observed to
        # fail; the other timeout=10_000 waits in this file are unchanged.
        origin_wrapper = page.get_by_test_id("search_city_from0_wrapper")
        origin_wrapper.wait_for(state="visible", timeout=25_000)
        sb.click('[data-testid="search_city_from0_wrapper"]')

        origin_selector = '[data-testid="search_city_from0"]'
        click_and_verify_focus(sb, origin_selector)
        sb.press_keys(origin_selector, origin)

        print("Typed origin:", origin)

        # Select the first suggestion from the dropdown
        origin_option = page.get_by_test_id("0")
        origin_option.wait_for(state="visible", timeout=10_000)
        sb.click('[data-testid="0"]')

        print("Selected first origin suggestion.")

        time.sleep(1)

        # Clicking the wrapper reveals the actual text input underneath
        destination_wrapper = page.get_by_test_id("search_city_to0_wrapper")
        destination_wrapper.wait_for(state="visible", timeout=10_000)
        sb.click('[data-testid="search_city_to0_wrapper"]')

        destination_selector = '[data-testid="search_city_to0"]'
        click_and_verify_focus(sb, destination_selector)
        sb.press_keys(destination_selector, destination)

        print("Typed destination:", destination)

        # Select the first suggestion from the dropdown
        destination_option = page.get_by_test_id("0")
        destination_option.wait_for(state="visible", timeout=10_000)
        sb.click('[data-testid="0"]')

        print("Selected first destination suggestion.")

        time.sleep(1)

        # Open the calendar
        depart_field = page.get_by_test_id("search_date_depart0")
        depart_field.wait_for(state="visible", timeout=10_000)
        sb.click('[data-testid="search_date_depart0"]')

        print("Opened calendar.")

        time.sleep(1)

        # The bottom rows of the calendar render below the fold; nudge the page
        # down a bit so those dates are actually clickable
        page.mouse.wheel(0, 200)

        time.sleep(0.5)

        # The calendar opens on the current month; click forward to the target month
        target = datetime.strptime(depart_date, "%Y-%m-%d")
        today = datetime.now()
        months_forward = (target.year - today.year) * 12 + (target.month - today.month)

        next_month_button = page.get_by_role("button", name="Go to next month")
        for _ in range(max(months_forward, 0)):
            next_month_button.click()
            time.sleep(0.3)

        print("Navigated to target month.")

        # Trip.com's accessible name format, e.g. "Thursday, August 20, 2026,"
        day_name = f"{target.strftime('%A, %B')} {target.day}, {target.year},"
        depart_checkbox = page.get_by_role("checkbox", name=day_name)
        depart_checkbox.wait_for(state="visible", timeout=10_000)
        depart_checkbox.click()

        print("Selected depart date:", depart_date)

        time.sleep(1)

        # Same calendar stays open for the return date; navigate forward if needed
        return_target = datetime.strptime(return_date, "%Y-%m-%d")
        return_months_forward = (return_target.year - target.year) * 12 + (
            return_target.month - target.month
        )

        for _ in range(max(return_months_forward, 0)):
            next_month_button.click()
            time.sleep(0.3)

        return_day_name = (
            f"{return_target.strftime('%A, %B')} {return_target.day}, {return_target.year},"
        )
        return_checkbox = page.get_by_role("checkbox", name=return_day_name)
        return_checkbox.wait_for(state="visible", timeout=10_000)
        return_checkbox.click()

        print("Selected return date:", return_date)

        time.sleep(1)

        # Submit the search
        search_button = page.get_by_test_id("search_btn")
        search_button.wait_for(state="visible", timeout=10_000)
        sb.click('[data-testid="search_btn"]')

        print("Clicked search.")

    page.wait_for_timeout(3000)
    handle_trip_challenge(page)

    return scrape_trip_departures(page, origin, destination, depart_date, return_date)
