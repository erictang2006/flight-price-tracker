import random
import re
import time
from datetime import datetime
from typing import Optional

from playwright.sync_api import Page

from models import FlightDeparture
from priceline.priceline_challenge import handle_priceline_challenge
from utils import (
    click_and_verify_focus,
    dedupe_departures,
    duration_to_minutes,
    foreground_lock,
    make_scrape_id,
)

# Priceline's per-card testids, found by live-inspecting the actual results
# page (a separate browser tab - see search_priceline). Card container:
# sequential "retail-new-sliceId-1-index-N", shared by the "recommended"
# and "primary" listing sections.
_CARD_SELECTOR = '[data-testid^="retail-new-sliceId-1-index-"]'

# The layover line, e.g. "PHL (3h 46m)", is the sibling text right after
# stops-count - no testid of its own, so it's read together with the stop
# count and regex-parsed. Priceline only ever prints the airport code here,
# never a city name.
_STOPS_RE = re.compile(r"(\d+)\s+Stops?")
_LAYOVER_RE = re.compile(r"([A-Z]{3}) \(((?:\d+h\s*)?\d+m|\d+h)\)")
_PRICE_RE = re.compile(r"\$([\d,.]+)\s*round-trip", re.IGNORECASE)
_TOTAL_RESULTS_RE = re.compile(r"out of (\d+) results")


def _human_pause(seconds: float, spread: float = 0.4) -> None:
    """Sleeps a randomized duration around `seconds` instead of a fixed
    constant. Every wait in this file used to be a hardcoded number
    (time.sleep(2), wait_for_timeout(700), etc.) - a real user never
    pauses for exactly the same length twice, and identical repeated
    timing is itself a behavioral-analytics signal (Priceline's
    PerimeterX protection does timing-entropy checks, per
    priceline_challenge.py)."""
    low = max(0.05, seconds * (1 - spread))
    high = seconds * (1 + spread)
    time.sleep(random.uniform(low, high))


def _human_wait(page: Page, ms: float, spread: float = 0.4) -> None:
    """page.wait_for_timeout() equivalent of _human_pause, for waits that
    are conceptually "give the page a moment" rather than "pause before an
    action" - kept on Playwright's own clock instead of the OS thread."""
    low = max(50, ms * (1 - spread))
    high = ms * (1 + spread)
    page.wait_for_timeout(random.uniform(low, high))


def _human_move_to(page: Page, locator) -> None:
    """Walks the mouse to `locator` across several interpolated points
    instead of jumping straight there. Verified against SeleniumBase's own
    source (element.py's mouse_move_async): both sb.click()'s underlying
    CDP click and Playwright's default click dispatch exactly ONE
    mouseMoved event straight at the target - a "teleport" that's a cheap,
    known bot-detection fingerprint. page.mouse.move(x, y, steps=N)
    instead walks N discrete points from wherever the mouse last was,
    dispatching a real mouseMoved CDP event at each one - a lightweight,
    concurrency-safe (per-tab, not real OS input) stand-in for genuine
    human mouse movement. Silently no-ops if the element can't be located
    yet - callers still do their own wait_for()/click() right after, so
    this is a best-effort nicety, never a hard dependency."""
    try:
        box = locator.bounding_box()
    except Exception:
        return
    if box is None:
        return
    target_x = box["x"] + box["width"] / 2 + random.uniform(-4, 4)
    target_y = box["y"] + box["height"] / 2 + random.uniform(-4, 4)
    page.mouse.move(target_x, target_y, steps=random.randint(12, 24))
    _human_pause(0.12, spread=0.6)


def dismiss_marketing_popup(page: Page) -> None:
    # The "Text-Ready Savings" / "Claim 10% off" modal shows up
    # unpredictably (not on every load), so this is a no-op when it's
    # not there rather than something we wait on.
    no_thanks = page.get_by_text(re.compile(r"No Thanks", re.IGNORECASE))

    if no_thanks.count() > 0 and no_thanks.first.is_visible():
        print("Marketing popup detected, dismissing.")
        _human_move_to(page, no_thanks.first)
        no_thanks.first.click()
        _human_pause(0.5)
    else:
        print("No marketing popup detected.")


def dismiss_cookie_banner(page: Page) -> None:
    # The OneTrust cookie-consent bar docks to the bottom of the page and
    # can overlap the date-picker's bottom rows - confirmed live, a date
    # click was timing out because Playwright reported the banner's
    # "Cookie Policy" link intercepting pointer events on the button
    # underneath it. #onetrust-accept-btn-handler is OneTrust's standard
    # accept-button id (confirmed live on this page). Same as the
    # marketing popup, presence isn't guaranteed on every load.
    accept_button = page.locator("#onetrust-accept-btn-handler")

    if accept_button.count() > 0 and accept_button.first.is_visible():
        print("Cookie consent banner detected, accepting.")
        _human_move_to(page, accept_button.first)
        accept_button.first.click()
        _human_pause(0.5)
    else:
        print("No cookie consent banner detected.")


def _parse_carrier(text: str) -> tuple:
    if ", operated by" in text:
        airline, operating = text.split(", operated by", 1)
        # Priceline prefixes each operator with a stray "/" in multi-operator
        # strings - strip it per comma-separated component, not just once.
        operators = [part.strip().lstrip("/").strip() for part in operating.split(",")]
        return airline.strip(), ", ".join(operators)
    return text.strip(), ""


def _parse_stops_and_layover(text: str) -> dict:
    if "Nonstop" in text:
        stops = 0
    else:
        stops_match = _STOPS_RE.search(text)
        stops = int(stops_match.group(1)) if stops_match else 0

    # findall (not search) to preserve every layover on 2+ stop itineraries,
    # not just the first.
    layover_matches = _LAYOVER_RE.findall(text)
    layover_airport_codes = "|".join(code for code, duration in layover_matches)
    layover_durations = "|".join(duration for code, duration in layover_matches)

    return {
        "stops": stops,
        "layover_airport_codes": layover_airport_codes,
        "layover_durations": layover_durations,
    }


def _extract_priceline_departure(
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

    departure_time_el = card.locator('[data-testid="departure-time"]').first
    arrival_time_el = card.locator('[data-testid="arrival-time"]').first
    if departure_time_el.count() == 0 or arrival_time_el.count() == 0:
        return None, raw_text

    stops_el = card.locator('[data-testid="stops-count"]').first
    if stops_el.count() == 0:
        return None, raw_text
    # The layover code+duration line has no testid of its own - it's the
    # sibling right after stops-count, so read the shared parent's text.
    stops_container_text = stops_el.locator("xpath=..").inner_text()
    stops_info = _parse_stops_and_layover(stops_container_text)

    carrier_el = card.locator('[data-testid^="carrier-text-"]').first
    if carrier_el.count() == 0:
        return None, raw_text
    airline, operating_airline = _parse_carrier(carrier_el.inner_text())

    price_match = _PRICE_RE.search(raw_text)
    if price_match is None:
        return None, raw_text

    duration_el = card.locator('[data-testid="slice-duration"]').first
    duration = duration_el.inner_text().strip("()") if duration_el.count() > 0 else ""

    # fare-brand-name-0 is the lower of the two fare tiers Priceline shows
    # per card - the same tier the first (cheapest) "$X round-trip" price
    # belongs to.
    fare_brand_el = card.locator('[data-testid="fare-brand-name-0"]').first
    fare_brand = fare_brand_el.inner_text().strip() if fare_brand_el.count() > 0 else ""

    layover_minutes_list = "|".join(
        str(duration_to_minutes(d)) if d else ""
        for d in stops_info["layover_durations"].split("|")
    ) if stops_info["layover_durations"] else ""

    departure = FlightDeparture(
        scrape_id=scrape_id,
        observed_at=observed_at,
        source="Priceline",
        origin=origin,
        destination=destination,
        departure_date=depart_date,
        return_date=return_date,
        result_position=result_position,
        airline=airline,
        operating_airline=operating_airline,
        # Not exposed anywhere in the collapsed card view (verified against
        # the full results dump) - would require clicking into fare details.
        flight_numbers="",
        departure_time=departure_time_el.inner_text(),
        arrival_time=arrival_time_el.inner_text(),
        duration=duration,
        duration_minutes=duration_to_minutes(duration),
        stops=stops_info["stops"],
        layover_airport_codes=stops_info["layover_airport_codes"],
        # Priceline only ever exposes the code here, never a city name -
        # left blank rather than inferred from the code.
        layover_airport_names="",
        layover_durations=stops_info["layover_durations"],
        layover_minutes_list=layover_minutes_list,
        fare_brand=fare_brand,
        displayed_roundtrip_price=float(price_match.group(1).replace(",", "")),
        currency="USD",
    )
    return departure, raw_text


def load_all_departures(page: Page) -> tuple:
    """Priceline-specific loader: not infinite scroll (confirmed live -
    scrolling alone never added cards). There's an explicit "View More
    Flights" button that can need multiple clicks, and can transiently
    disappear mid-batch-render before reappearing if more remain - so
    "button not visible" alone isn't a stop signal, only several quiet
    polls in a row is. Priceline also exposes its own total result count
    once, early ("Showing 1 to 26 out of 78 results") - captured and used
    as the primary stop condition when available.

    Returns (final_loaded_count, stated_total)."""
    cards = page.locator(_CARD_SELECTOR)
    cards.first.wait_for(state="visible", timeout=30_000)

    initial_count = cards.count()
    print(f"Initial Priceline departure cards: {initial_count}")

    stated_total = None
    showing_text = page.get_by_text(re.compile(r"Showing \d+ to \d+ out of \d+ results"))
    if showing_text.count() > 0:
        total_match = _TOTAL_RESULTS_RE.search(showing_text.first.inner_text())
        if total_match:
            stated_total = int(total_match.group(1))
            print(f"Priceline reports {stated_total} total results")

    view_more = page.get_by_text("View More Flights", exact=True)

    last_count = initial_count
    # A click can trigger the list clearing and rebuilding, so the count
    # can transiently dip below what was already loaded - track the peak
    # separately and never treat a dip as "stable" or as progress toward
    # stated_total.
    peak_count = initial_count
    quiet_rounds = 0
    quiet_rounds_required = 8
    # Independent escape hatch from quiet_rounds: the quiet_rounds/
    # not-still-visible break below can only ever fire once the "Load
    # More" button itself goes away - confirmed live, Priceline can leave
    # that button visible/clickable well past the point where clicking it
    # adds any new cards, so without a check that's independent of
    # visibility, the loop just burns through every remaining round doing
    # nothing. Only ever consulted when stated_total is unknown (see the
    # check below) - when we DO know a real target count, trust that and
    # keep trying instead of bailing early. Confirmed live under K=2
    # concurrent collection that a lower threshold here (6) fires on
    # legitimate-but-slow loading, not just genuine exhaustion - two
    # trips' browsers rendering at once measurably slows down how many
    # consecutive clicks it can take before new cards actually land, so
    # this needs real headroom rather than being tuned for a single
    # uncontended browser.
    stuck_click_rounds = 0
    stuck_click_rounds_required = 15
    max_rounds = 100
    was_scrolling = False

    for _ in range(max_rounds):
        if stated_total is not None and peak_count >= stated_total:
            # Give the live count a moment to actually catch up to the
            # peak before trusting it's really done.
            _human_wait(page, 500)
            if cards.count() >= stated_total:
                break

        view_more_visible = view_more.count() > 0 and view_more.first.is_visible()

        if view_more_visible:
            print("Found Load More")
            print("Clicking Load More...")
            view_more.first.scroll_into_view_if_needed()
            _human_wait(page, 300)
            _human_move_to(page, view_more.first)
            view_more.first.click()
            # Give the batch real time to finish rendering before the
            # first recount - too short a wait here can catch the list
            # mid-clear/rebuild and misread that as the final state.
            _human_wait(page, 2500)
            was_scrolling = False
        else:
            if not was_scrolling:
                print("Scrolling...")
                was_scrolling = True
            # Priceline isn't infinite-scroll (see this function's own
            # docstring - confirmed live, scrolling alone never adds
            # cards), and the click branch above already does its own
            # scroll_into_view_if_needed() right before clicking. So once
            # the page is already at its max scroll position, another
            # wheel event is a guaranteed no-op - confirmed live via CDP
            # inspection (scrollY pinned exactly at docHeight-viewport
            # while "stuck"). Skip the pointless motion and just poll with
            # a shorter wait instead of paying the full human-cadence
            # wait for an action that couldn't have done anything.
            at_bottom = page.evaluate(
                "() => window.scrollY + window.innerHeight >= document.body.scrollHeight - 2"
            )
            if at_bottom:
                _human_wait(page, 350)
            else:
                page.mouse.wheel(0, 800)
                _human_wait(page, 700)

        count = cards.count()

        if count > peak_count:
            peak_count = count

        # quiet_rounds/stuck_click_rounds reset only on REAL progress (the
        # count actually changing) - not merely because a click happened,
        # so a click that produces nothing can't keep resetting its own
        # stuck counter back to zero every round.
        if count < peak_count:
            print(f"Departure cards: {count} (below peak {peak_count}, still settling)")
            quiet_rounds = 0
            stuck_click_rounds = 0
        elif count != last_count:
            print(f"Departure cards: {count}")
            quiet_rounds = 0
            stuck_click_rounds = 0
        else:
            quiet_rounds += 1
            if view_more_visible:
                stuck_click_rounds += 1
        last_count = count

        if stated_total is not None and count >= stated_total:
            break

        # Only a fallback for when there's no stated_total to trust - if we
        # DO know the real target count, keep trying toward it rather than
        # bailing out on a fixed round count that can't tell "genuinely
        # exhausted" apart from "just slow right now."
        if stated_total is None and stuck_click_rounds >= stuck_click_rounds_required:
            print(f"Load More clicked {stuck_click_rounds} times in a row with no new cards - treating as done.")
            break

        still_visible = view_more.count() > 0 and view_more.first.is_visible()
        if quiet_rounds >= quiet_rounds_required and not still_visible:
            break

    final_count = cards.count()
    print("Reached stable bottom")
    return final_count, stated_total


def scrape_priceline_departures(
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
    # trips' Priceline scrapes landing on the same clock tick (bounded
    # parallelism, see collector.py) still can't collide - see its own
    # docstring for why the timestamp alone isn't a guarantee.
    scrape_id = make_scrape_id("priceline", now)

    final_loaded_count, stated_total = load_all_departures(page)

    cards = page.locator(_CARD_SELECTOR)

    departures_by_position: dict = {}
    failed_positions: list = []
    last_raw_text_by_position: dict = {}

    total = cards.count()
    for i in range(total):
        position = i + 1
        card = cards.nth(i)

        departure, raw_text = _extract_priceline_departure(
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
            departure, raw_text = _extract_priceline_departure(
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

    if stated_total is not None:
        print(f"Priceline stated total: {stated_total}")
    else:
        print("Priceline stated total: unavailable")

    print(f"Final loaded cards: {final_loaded_count}")
    print(f"Parsed rows: {len(departures)}")
    print(f"Parse failures: {len(still_failed_positions)}")

    if stated_total is not None and final_loaded_count < stated_total:
        print(
            f"WARNING: Priceline stated {stated_total} results but only "
            f"{final_loaded_count} cards were loaded."
        )

    deduped = dedupe_departures(departures)
    if len(deduped) < len(departures):
        print(f"Duplicate cards removed (same flight, seen twice this scrape): {len(departures) - len(deduped)}")

    return deduped


def search_priceline(
    sb,
    page: Page,
    origin: str,
    destination: str,
    depart_date: str,
    return_date: str,
) -> list[FlightDeparture]:
    # Redundant defense-in-depth: sb_cdp already suppresses navigator.webdriver,
    # but this covers any navigation path where that patch doesn't apply.
    page.add_init_script(
        "Object.defineProperty(navigator, 'webdriver', {get: () => undefined});"
    )

    page.goto(
        "https://www.priceline.com/",
        wait_until="domcontentloaded",
    )
    print("Priceline loaded.")

    handle_priceline_challenge(page)
    dismiss_cookie_banner(page)
    dismiss_marketing_popup(page)

    # Held for this whole interactive phase (not just the
    # bring_active_window_to_front() call) - see foreground_lock's own
    # docstring for why: a concurrent trip's OWN bring_active_window_to_front()
    # call can steal OS focus back at any point in between, not just during
    # this call, so every focus-dependent click in between needs the same
    # window to still be foreground.
    with foreground_lock():
        sb.bring_active_window_to_front()

        _human_pause(2)
        # click the Flights tab via sb's own CDP session instead of Playwright's
        # synthetic click - keeps the interaction on the same input path the
        # browser was launched with, avoiding a second, distinguishable CDP client
        flights_tab = page.get_by_test_id("DASH_TAB_FLIGHTS")
        flights_tab.wait_for(state="visible", timeout=10_000)
        flights_tab_id = flights_tab.get_attribute("id")
        _human_move_to(page, flights_tab)
        sb.click(f'[data-testid="DASH_TAB_FLIGHTS"]' if not flights_tab_id else f'[id="{flights_tab_id}"]')
        print("Selected Flights tab.")
        _human_pause(2)

        handle_priceline_challenge(page)
        dismiss_cookie_banner(page)
        dismiss_marketing_popup(page)

        # The combobox's accessible name only gains a "Dismiss search" prefix
        # once it has prior search history; on a fresh session it's just
        # "Departing from?" - match on that stable substring instead of the
        # full string, or a fresh session times out waiting for an exact name
        # that never appears.
        origin_input = page.get_by_role(
            "combobox",
            name=re.compile(r"Departing from\?"),
        )


        # Wait for the Flights widget to finish rendering before interacting
        origin_input.wait_for(state="visible", timeout=20_000)


        _human_pause(2)

        # Get the element's real id instead of guessing at an aria-label
        # attribute value (the accessible "name" playwright matched on isn't
        # guaranteed to live in an aria-label attribute verbatim)
        origin_id = origin_input.get_attribute("id")
        origin_selector = f'[id="{origin_id}"]'

        # The "10% off" marketing modal can appear in the gap between the
        # post-tab-click dismiss check above and this click - confirmed
        # live (click_and_verify_focus raised "did not focus the element"
        # here, with the popup visibly sitting on the page at the time).
        # Neither earlier dismiss_marketing_popup() call covers this
        # window, since both run before the origin combobox is even
        # visible yet.
        dismiss_marketing_popup(page)

        # Use sb's own CDP session to type, since it actually owns the window's
        # input focus (a second, independent Playwright CDP session can dispatch
        # keys that never get repainted until real OS focus forces a sync).
        # press_keys sends one key at a time with human-scale jitter between
        # keystrokes, instead of type()'s instant clear+set.
        _human_move_to(page, origin_input)
        click_and_verify_focus(sb, origin_selector)
        sb.press_keys(origin_selector, origin)

        print("Typed origin:", origin)

        # These dropdown rows are role="option" (a listbox), not role="button" -
        # the old selector's name pattern was fine, the role it searched under
        # was wrong, so it silently never matched.
        origin_suggestion = page.get_by_role(
            "option",
            name=re.compile(rf"\({re.escape(origin)}\s*-", re.IGNORECASE),
        ).first

        origin_suggestion.wait_for(state="visible", timeout=10_000)

        # Resolve to a real id and click through sb, same reasoning as above
        origin_suggestion_id = origin_suggestion.get_attribute("id")
        origin_suggestion_selector = f'[id="{origin_suggestion_id}"]'
        _human_move_to(page, origin_suggestion)
        sb.click(origin_suggestion_selector)

        print("Selected origin:", origin)

        # Same "Dismiss search" prefix issue as the origin box - match on the
        # stable "Going to?" substring instead of the full accessible name.
        destination_input = page.get_by_role(
            "combobox",
            name=re.compile(r"Going to\?"),
        )

        destination_input.wait_for(state="visible", timeout=20_000)

        _human_pause(2)

        destination_id = destination_input.get_attribute("id")
        destination_selector = f'[id="{destination_id}"]'

        # Same exposure as the origin click above - the marketing modal can
        # appear in this gap too, and nothing checks for it between here and
        # the post-destination-selection check further down.
        dismiss_marketing_popup(page)

        _human_move_to(page, destination_input)
        click_and_verify_focus(sb, destination_selector)
        sb.press_keys(destination_selector, destination)

        print("Typed destination:", destination)

        # Same role="option" fix as the origin suggestions.
        destination_suggestion = page.get_by_role(
            "option",
            name=re.compile(rf"\({re.escape(destination)}\s*-", re.IGNORECASE),
        ).first

        destination_suggestion.wait_for(state="visible", timeout=10_000)

        destination_suggestion_id = destination_suggestion.get_attribute("id")
        destination_suggestion_selector = f'[id="{destination_suggestion_id}"]'
        _human_move_to(page, destination_suggestion)
        sb.click(destination_suggestion_selector)

        print("Selected destination:", destination)

        dismiss_cookie_banner(page)
        dismiss_marketing_popup(page)

        select_dates(page, depart_date, return_date)

        # "Find Your Flight" opens results in a new browser tab rather than
        # navigating the current page - confirmed live (context.pages grows
        # from 1 to 2). context.expect_page() catches the new tab regardless
        # of whether the click below is Playwright-native or sb-routed.
        find_flight_button = page.get_by_role("button", name="Find Your Flight")
        find_flight_id = find_flight_button.get_attribute("id")
        _human_move_to(page, find_flight_button)

        with page.context.expect_page() as new_page_info:
            if find_flight_id:
                sb.click(f'[id="{find_flight_id}"]')
            else:
                find_flight_button.click()

        results_page = new_page_info.value
    results_page.wait_for_load_state("domcontentloaded")
    print("Results URL:", results_page.url)

    return scrape_priceline_departures(results_page, origin, destination, depart_date, return_date)


def to_priceline_date_name(date_str: str) -> str:
    # Priceline's day-cell aria-label includes an ordinal suffix
    # ("August 21st, 2026"), unlike Expedia's plain day number.
    dt = datetime.strptime(date_str, "%Y-%m-%d")
    day = dt.day
    if 11 <= day % 100 <= 13:
        suffix = "th"
    else:
        suffix = {1: "st", 2: "nd", 3: "rd"}.get(day % 10, "th")
    return dt.strftime(f"%A, %B {day}{suffix}, %Y")


def click_calendar_date(page: Page, date_name: str, max_clicks: int = 24) -> None:
    date_button = page.locator(
        f'[data-testid="heat-map-day-button"][aria-label="{date_name}"]'
    )
    next_month_button = page.get_by_role(
        "button",
        name="Go to the Next Month",
    )

    for i in range(max_clicks):
        if date_button.count() > 0 and date_button.first.is_visible():
            print(f"Found {date_name} after {i} clicks")
            break
        print(f"Click {i + 1}: {date_name} not visible yet, clicking next month")
        _human_move_to(page, next_month_button)
        next_month_button.click()
        # Deliberately slow, human-scale pacing between month flips rather
        # than firing clicks back to back.
        _human_wait(page, 700)
    else:
        raise RuntimeError(f"Could not find calendar date: {date_name}")

    _human_move_to(page, date_button.first)
    date_button.first.click()


def open_date_picker(page: Page, date_picker, retries: int = 3) -> None:
    # This Base UI popover sometimes closes itself immediately after the
    # first click (its outside-click-close listener can catch the tail of
    # the same click that opened it) - verify aria-expanded and retry
    # instead of assuming one click is enough.
    for _ in range(retries):
        _human_move_to(page, date_picker)
        date_picker.click()
        _human_pause(0.6)
        if date_picker.get_attribute("aria-expanded") == "true":
            return
    raise RuntimeError("Could not keep the date picker calendar open.")


def select_dates(page: Page, depart_date: str, return_date: str) -> None:
    date_picker = page.get_by_test_id("date-picker-input")
    date_picker.wait_for(state="visible", timeout=10_000)

    # sb's simulated click doesn't reliably toggle this popover open (it
    # never flips aria-expanded), so use Playwright's native click here
    # instead of the sb-routed click used elsewhere in this file.
    open_date_picker(page, date_picker)

    depart_name = to_priceline_date_name(depart_date)
    click_calendar_date(page, depart_name)
    print("Selected depart date:", depart_name)

    return_name = to_priceline_date_name(return_date)
    click_calendar_date(page, return_name)
    print("Selected return date:", return_name)
