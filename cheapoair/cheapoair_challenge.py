import re

from playwright.sync_api import Page

from utils import wait_for_challenge_to_clear


def handle_cheapoair_challenge(page: Page) -> None:
    """No CheapOair CAPTCHA/verification page was actually encountered
    during live inspection, so unlike expedia_challenge.py/
    priceline_challenge.py this isn't targeting a confirmed, specific DOM
    structure - it's a best-effort generic check for common challenge
    signals (captcha-vendor iframes, "Press & Hold"/"verify you're human"
    text). Detect-only: never attempts to solve anything itself, just waits
    - bounded, see wait_for_challenge_to_clear - for a human to solve it
    live in the (never headless) browser window."""
    challenge_iframe = page.locator(
        'iframe[src*="captcha" i], iframe[title*="captcha" i], '
        'iframe[src*="hcaptcha" i], iframe[src*="recaptcha" i]'
    )
    challenge_text = page.get_by_text(
        re.compile(r"press\s*&?\s*hold|verify you.?re human|human verification", re.IGNORECASE)
    )

    def _challenge_present() -> bool:
        return (challenge_iframe.count() > 0 and challenge_iframe.first.is_visible()) or (
            challenge_text.count() > 0 and challenge_text.first.is_visible()
        )

    if _challenge_present():
        print("CheapOair verification challenge detected - waiting up to 120s for manual completion.")
        wait_for_challenge_to_clear(_challenge_present, description="CheapOair verification challenge")
        print("CheapOair verification challenge cleared.")
    else:
        print("No CAPTCHA detected")
