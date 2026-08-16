import re
from datetime import datetime

from playwright.sync_api import Page

from hotwire.hotwire_challenge import handle_hotwire_challenge
from models import FlightDeparture
from utils import (
    click_and_verify_focus,
    dedupe_departures,
    duration_to_minutes,
    foreground_lock,
    make_scrape_id,
)

# Card container found by live-inspecting the actual results page: a real
# semantic testid, `<li data-test-id="offer-listing">`. Confirmed live that
# the one non-flight card mixed into the list (a "flight + hotel" cross-sell
# promo, e.g. "We've found you a great deal!") uses `<li data-test-id="">`
# instead - so filtering on this exact non-empty value already excludes it,
# no extra has-not filter needed (unlike CheapOair's ad cards).
_CARD_SELECTOR = 'li[data-test-id="offer-listing"]'

_STOPS_COUNT_RE = re.compile(r"(\d+)\s+stops?", re.IGNORECASE)
# Confirmed live that some cards embed operating-carrier text directly in
# the airline name line, e.g. "American Airlines operated by American
# Airlines and ENVOY AIR AS AMERICAN EAGLE" - split it the same way
# cheapoair.py does, so `airline` stays a clean canonical name and the
# operating-carrier detail lands in `operating_airline` instead of being
# left blank when it's actually available.
_OPERATED_BY_RE = re.compile(r"^(.*?)\s+operated by\s+(.*)$", re.IGNORECASE)
# Matches Hotwire's per-layover line, e.g. "54m in PHL" or "1h 32m in CLT" -
# confirmed live that (unlike Trip.com/CheapOair, which only ever expose one
# of {code, city name}) Hotwire's collapsed card view gives the layover
# duration together with the real 3-letter AIRPORT CODE directly, so
# layover_airport_codes can actually be populated here.
_LAYOVER_RE = re.compile(r"^((?:\d+h\s*)?\d+m|\d+h)\s+in\s+([A-Z]{3})$")


def _extract_hotwire_departure(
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

    # The second ".truncate-lines-2" text line under secondary-section is
    # the airline name - the first is always the route summary ("Boston
    # (BOS) - Raleigh (RDU)"), confirmed live across every card sampled.
    airline_el = card.locator(
        'div[data-stid="secondary-section"] .truncate-lines-2'
    ).nth(1)
    if airline_el.count() == 0:
        # Card hasn't actually rendered its content yet - retried by the
        # caller, same contract as every other site.
        return None, raw_text
    airline_text = airline_el.inner_text().strip()

    operated_by_match = _OPERATED_BY_RE.match(airline_text)
    if operated_by_match:
        airline = operated_by_match.group(1).strip()
        operating_airline = operated_by_match.group(2).strip()
    else:
        airline = airline_text
        operating_airline = ""

    # Plain single-text-node divs (no nested spans) - unlike CheapOair/
    # Trip.com's time markup, no flex-split line-break collapsing needed.
    time_els = card.locator(".step-indicator-brand-color-time")
    if time_els.count() < 2:
        return None, raw_text
    departure_time = time_els.first.inner_text().strip()
    arrival_time = time_els.last.inner_text().strip()

    tertiary_rows = card.locator('div[data-stid="tertiary-section"] > div')
    if tertiary_rows.count() == 0:
        return None, raw_text
    duration_stops_text = " ".join(tertiary_rows.first.inner_text().split())

    duration_match = re.match(r"^(.*?)\s*•", duration_stops_text)
    duration = duration_match.group(1).strip() if duration_match else ""

    layover_airport_codes = ""
    layover_airport_names = ""
    layover_durations = ""
    layover_minutes_list = ""

    if re.search(r"nonstop", duration_stops_text, re.IGNORECASE):
        stops = 0
    else:
        stops_match = _STOPS_COUNT_RE.search(duration_stops_text)
        stops = int(stops_match.group(1)) if stops_match else 1

        # Any tertiary-section rows beyond the first duration/stops summary
        # are per-layover lines, one per connection, in itinerary order -
        # confirmed live for a 1-stop card ("54m in PHL"). A 2+ stop card
        # wasn't available on the live route/dates used for inspection, so
        # this generalizes to "however many layover lines are actually
        # present" rather than assuming a fixed count - if Hotwire doesn't
        # expose a breakdown for 2+ stops, these fields simply stay blank,
        # never guessed.
        layover_codes = []
        layover_durs = []
        for i in range(1, tertiary_rows.count()):
            layover_text = " ".join(tertiary_rows.nth(i).inner_text().split())
            layover_match = _LAYOVER_RE.match(layover_text)
            if layover_match:
                layover_durs.append(layover_match.group(1))
                layover_codes.append(layover_match.group(2))
        if layover_codes:
            layover_airport_codes = "|".join(layover_codes)
            layover_durations = "|".join(layover_durs)
            layover_minutes_list = "|".join(
                str(duration_to_minutes(d)) if duration_to_minutes(d) is not None else ""
                for d in layover_durs
            )

    # Confirmed live: when a card has a scarcity badge ("3 left at this
    # price"), that badge renders as its OWN price-display-row BEFORE the
    # real price row - so blindly taking .first grabbed "3 left at" and
    # parsed the "3" out of it as the price (a real, live-caught bug: a
    # $428 flight came out as $3.0). Search every price-display-row instead
    # and take the one whose aria-hidden text actually starts with "$".
    price_match = None
    for i in range(card.locator('[data-test-id="price-display-row"]').count()):
        row = card.locator('[data-test-id="price-display-row"]').nth(i)
        price_el = row.locator('span[aria-hidden="true"]').first
        if price_el.count() == 0:
            continue
        price_text = price_el.inner_text().strip()
        candidate_match = re.match(r"\$\s*([\d,.]+)", price_text)
        if candidate_match:
            price_match = candidate_match
            break
    if price_match is None:
        return None, raw_text

    departure = FlightDeparture(
        scrape_id=scrape_id,
        observed_at=observed_at,
        source="Hotwire",
        origin=origin,
        destination=destination,
        departure_date=depart_date,
        return_date=return_date,
        result_position=result_position,
        airline=airline,
        # Populated only when the card's own airline line literally says
        # "operated by ..." (confirmed live this happens on some cards) -
        # blank otherwise, never guessed.
        operating_airline=operating_airline,
        # Not exposed anywhere in the collapsed card view.
        flight_numbers="",
        departure_time=departure_time,
        arrival_time=arrival_time,
        duration=duration,
        duration_minutes=duration_to_minutes(duration),
        stops=stops,
        layover_airport_codes=layover_airport_codes,
        # Hotwire only ever exposes the code here, never a city name.
        layover_airport_names=layover_airport_names,
        layover_durations=layover_durations,
        layover_minutes_list=layover_minutes_list,
        # No fare-tier breakdown exposed - only one price shown per card.
        fare_brand="",
        displayed_roundtrip_price=float(price_match.group(1).replace(",", "")),
        currency="USD",
    )
    return departure, raw_text


def load_all_hotwire_departures(page: Page) -> tuple:
    """Hotwire-specific loader: re-confirmed live that there IS a "Show
    More" button (a real `<button class="uitk-button ... uitk-button-
    secondary">`) below the initial batch - a single click on a BOS->RDU
    search took the card count from an initial 25 straight to 89. This
    contradicts an earlier assumption (40 rounds of scrolling with a frozen
    page height, no button found) that no longer holds - either Hotwire
    changed its results page since, or the earlier check just didn't wait
    long enough for the button to render. Uses the same peak-tracking click
    loop as Priceline's "View More Flights"/Trip.com's "Show more results",
    since a click can transiently dip the count mid-render.

    Returns (final_card_count, stated_total) - stated_total is always None
    for Hotwire (no "X of Y" total text found live), kept for logging
    symmetry with the other sources."""
    cards = page.locator(_CARD_SELECTOR)
    cards.first.wait_for(state="visible", timeout=30_000)

    # Give the batch time to fully render before reading a stable count.
    page.wait_for_timeout(4000)

    # Confirmed live that page.get_by_role("button", name="Show More")
    # never matches this element even once it's genuinely clickable -
    # Playwright's accessible-role resolution excludes it (it renders
    # behind a "Show More / Loading" placeholder until an intersection
    # observer-style trigger swaps it in, at which point it's still not
    # picked up as an accessible button). A plain CSS class + text locator,
    # same workaround used for Trip.com's load-more button, finds it
    # reliably instead.
    show_more = page.locator("button.uitk-button").filter(has_text=re.compile(r"^Show More$"))

    # The button doesn't reliably register as visible until actually
    # scrolled to - a bare is_visible() check right after settling (or,
    # after a click, right after the next batch renders) can miss it
    # entirely (caught live: a run with no scrolling first saw 0 matches
    # and stopped at 25 cards, when 89 were really available). This same
    # hunt runs again after every click, since a fresh "Show More" for the
    # next batch renders below the newly-added cards, further down the
    # page than wherever the previous click left the scroll position - not
    # re-scrolling here would risk repeating the exact same "button exists
    # but isn't yet visible" miss on every batch after the first.
    def _scroll_until_show_more_visible() -> bool:
        for _ in range(15):
            if show_more.count() > 0 and show_more.first.is_visible():
                return True
            page.mouse.wheel(0, 1200)
            page.wait_for_timeout(600)
        return show_more.count() > 0 and show_more.first.is_visible()

    # Confirmed live (seen repeatedly): the button can render VISIBLE but
    # still disabled=true - a loading placeholder swapped for the real
    # interactive button once the previous batch's fetch settles.
    # is_visible() alone doesn't catch this, and handing a disabled button
    # straight to .click() is risky beyond just "waits for enabled": if the
    # disabled element gets replaced by a fresh one before ever becoming
    # enabled (confirmed live: "element was detached from the DOM,
    # retrying"), a single .click() call burns its whole default 30s
    # timeout on a now-stale reference and raises, failing this entire
    # source. Retrying the click itself with a short per-attempt timeout,
    # re-resolving visibility/enabled state between attempts, means a
    # disable/detach cycle costs a couple seconds instead of the source.
    def _click_show_more(max_attempts: int = 5) -> bool:
        for attempt in range(max_attempts):
            if not _scroll_until_show_more_visible():
                return False
            try:
                if not show_more.first.is_enabled():
                    page.wait_for_timeout(500)
                    continue
            except Exception:
                # Detached between the visibility check above and this one
                # (the exact race this whole helper exists to survive) -
                # just retry from the top rather than let it propagate.
                page.wait_for_timeout(500)
                continue
            try:
                show_more.first.scroll_into_view_if_needed()
                show_more.first.click(timeout=5_000)
                return True
            except Exception as exc:
                print(f"Show More click attempt {attempt + 1} failed ({exc.__class__.__name__}), retrying.")
                page.wait_for_timeout(500)
        return False

    _scroll_until_show_more_visible()

    peak_count = cards.count()
    quiet_rounds = 0
    quiet_rounds_required = 3
    max_clicks = 30

    print(f"Initial Hotwire departure cards: {peak_count}")

    for _ in range(max_clicks):
        if not _click_show_more():
            print("Show More button no longer present/clickable.")
            break
        # Give the batch real time to finish rendering before recounting -
        # too short a wait here can catch the list mid-render and misread
        # that as the final state.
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

    final_count = cards.count()
    print(f"Final loaded Hotwire cards: {final_count}")

    return final_count, None


def scrape_hotwire_departures(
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
    # trips' Hotwire scrapes landing on the same clock tick (bounded
    # parallelism, see collector.py) still can't collide - see its own
    # docstring for why the timestamp alone isn't a guarantee.
    scrape_id = make_scrape_id("hotwire", now)

    final_loaded_count, stated_total = load_all_hotwire_departures(page)

    cards = page.locator(_CARD_SELECTOR)

    departures_by_position: dict = {}
    failed_positions: list = []
    last_raw_text_by_position: dict = {}

    total = cards.count()
    for i in range(total):
        position = i + 1
        card = cards.nth(i)

        departure, raw_text = _extract_hotwire_departure(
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
            departure, raw_text = _extract_hotwire_departure(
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

    print("Hotwire stated total: unavailable")
    print(f"Final loaded cards: {final_loaded_count}")
    print(f"Parsed rows: {len(departures)}")
    print(f"Parse failures: {len(still_failed_positions)}")

    deduped = dedupe_departures(departures)
    if len(deduped) < len(departures):
        print(f"Duplicate cards removed (same flight, seen twice this scrape): {len(departures) - len(deduped)}")

    return deduped


def search_hotwire(
    sb,
    page: Page,
    origin: str,
    destination: str,
    depart_date: str,
    return_date: str,
) -> list[FlightDeparture]:
    # Redundant defense-in-depth: sb_cdp already suppresses navigator.webdriver,
    # but this covers any navigation path where that patch doesn't apply.
    # Registered on the context (not just this page) so it also covers any
    # new tab a later step (e.g. clicking Search) might open.
    page.context.add_init_script(
        "Object.defineProperty(navigator, 'webdriver', {get: () => undefined});"
    )

    page.goto(
        "https://www.hotwire.com/flights/",
        wait_until="domcontentloaded",
    )
    print("Hotwire loaded.")

    # Held for this whole interactive phase (not just the
    # bring_active_window_to_front() call) - see foreground_lock's own
    # docstring for why: a concurrent trip's OWN bring_active_window_to_front()
    # call can steal OS focus back at any point in between, not just during
    # this call, so every focus-dependent click in between needs the same
    # window to still be foreground.
    with foreground_lock():
        # make sure the real OS window has focus so keystrokes actually land
        sb.bring_active_window_to_front()

        # Unlike the other sites, these are buttons, not text inputs directly -
        # clicking one reveals the real input in place (data-stid is a stable,
        # site-consistent naming scheme here, unlike the missing/dynamic id).
        origin_trigger = page.get_by_role("button", name="Leaving from")
        origin_trigger.wait_for(state="visible", timeout=10_000)
        sb.click('[data-stid="location-field-leg1-origin-menu-trigger"]')

        origin_selector = "#location-field-leg1-origin"
        click_and_verify_focus(sb, origin_selector)
        sb.press_keys(origin_selector, origin)

        print("Typed origin:", origin)

        # data-stid is shared across all result rows (not unique per row), and
        # the aria-label can match more than one (e.g. "All Airports" and a
        # specific terminal both contain "(BOS -") - same pattern as
        # Priceline/CheapOair's suggestion lists, take the first.
        origin_suggestion_selector = (
            f'button[data-stid^="location-field-leg1-origin-result-item-button"]'
            f'[aria-label*="({origin} -"]'
        )
        origin_suggestion = page.locator(origin_suggestion_selector).first
        origin_suggestion.wait_for(state="visible", timeout=10_000)
        sb.click(origin_suggestion_selector)

        print("Selected origin:", origin)

        destination_trigger = page.get_by_role("button", name="Going to")
        destination_trigger.wait_for(state="visible", timeout=10_000)
        sb.click('[data-stid="location-field-leg1-destination-menu-trigger"]')

        destination_selector = "#location-field-leg1-destination"
        click_and_verify_focus(sb, destination_selector)
        sb.press_keys(destination_selector, destination)

        print("Typed destination:", destination)

        destination_suggestion_selector = (
            f'button[data-stid^="location-field-leg1-destination-result-item-button"]'
            f'[aria-label*="({destination} -"]'
        )
        destination_suggestion = page.locator(destination_suggestion_selector).first
        destination_suggestion.wait_for(state="visible", timeout=10_000)
        sb.click(destination_suggestion_selector)

        print("Selected destination:", destination)

        select_dates(sb, page, depart_date, return_date)

        search_button = page.get_by_role("button", name="Find a flight")
        search_button.wait_for(state="visible", timeout=10_000)
        search_id = search_button.get_attribute("id")
        search_selector = f'[id="{search_id}"]' if search_id else None

        pages_before = len(page.context.pages)

        if search_selector:
            sb.click(search_selector)
        else:
            search_button.click()

        page.wait_for_timeout(2000)

        # Same new-tab handoff as CheapOair: a fresh tab Playwright
        # auto-attaches to carries none of the human-timing history the
        # original tab built up, so route through sb's own CDP session
        # instead of grabbing the new Playwright page directly.
        if len(page.context.pages) > pages_before:
            print("New tab detected after Search, switching via sb.")
            sb.switch_to_newest_tab()
            print("sb active tab URL:", sb.get_current_url())
            page = page.context.pages[-1]
        else:
            print("Search results loaded in the same tab.")

    page.wait_for_timeout(3000)
    handle_hotwire_challenge(page)

    return scrape_hotwire_departures(page, origin, destination, depart_date, return_date)


def to_hotwire_date_name(date_str: str) -> str:
    # Day-cell accessible name is "Aug 14, <weekday>" - Playwright's string
    # `name` matching is substring by default, so the "Aug 14," prefix
    # alone is enough without needing the trailing weekday text.
    dt = datetime.strptime(date_str, "%Y-%m-%d")
    return dt.strftime("%b %-d,")


def click_calendar_date(page: Page, date_name: str, max_clicks: int = 24) -> None:
    date_button = page.get_by_role("button", name=date_name)
    next_month_button = page.get_by_role("button", name="Next month")

    for i in range(max_clicks):
        if date_button.count() > 0 and date_button.first.is_visible():
            print(f"Found {date_name} after {i} clicks")
            break
        print(f"Click {i + 1}: {date_name} not visible yet, clicking next month")
        next_month_button.click()
        # Deliberately slow, human-scale pacing between month flips rather
        # than firing clicks back to back.
        page.wait_for_timeout(700)
    else:
        raise RuntimeError(f"Could not find calendar date: {date_name}")

    date_button.first.click()


def select_dates(sb, page: Page, depart_date: str, return_date: str) -> None:
    depart_trigger = page.get_by_role("button", name="Departing")
    depart_trigger.wait_for(state="visible", timeout=10_000)
    sb.click('[id="d1-btn"]')

    depart_dt = datetime.strptime(depart_date, "%Y-%m-%d")
    depart_name = to_hotwire_date_name(depart_date)
    click_calendar_date(page, depart_name)
    print("Selected depart date:", depart_name)

    status = page.get_by_text(f"{depart_dt.strftime('%a, %b %-d')}: Departing")
    if status.count() > 0:
        print("Confirmed:", status.first.inner_text())

    return_dt = datetime.strptime(return_date, "%Y-%m-%d")
    return_name = to_hotwire_date_name(return_date)
    click_calendar_date(page, return_name)
    print("Selected return date:", return_name)

    status = page.get_by_text(f"{return_dt.strftime('%a, %b %-d')}: Returning")
    if status.count() > 0:
        print("Confirmed:", status.first.inner_text())

    close_button = page.get_by_role(
        "button", name="Save changes and close the"
    )
    if close_button.count() > 0 and close_button.first.is_visible():
        close_id = close_button.first.get_attribute("id")
        if close_id:
            sb.click(f'[id="{close_id}"]')
        else:
            close_button.first.click()
        print("Closed calendar.")
