import time
from playwright.sync_api import Page

from utils import wait_for_challenge_to_clear


def handle_priceline_challenge(page: Page) -> None:
    # the challenge text lives inside the #px-captcha-modal iframe, so
    # page.get_by_text() (top document only) can't see it - check for the
    # modal iframe itself instead
    challenge = page.locator("#px-captcha-modal")

    def _challenge_present() -> bool:
        return challenge.count() > 0 and challenge.first.is_visible()

    if _challenge_present():
        print("Captcha detected")

        time.sleep(2)

        button = (
            challenge.first
            .content_frame
            .locator('iframe[src="about:blank"]')
            .content_frame
            .get_by_role("button", name="Press & Hold")
        )

        button.wait_for(state="visible")

        print("Press and hold the button manually - waiting up to 120s.")
        wait_for_challenge_to_clear(_challenge_present, description="Priceline captcha")
        print("Priceline captcha cleared.")

    else:
        print("No CAPTCHA detected")
