import random
import re
from playwright.sync_api import Page
import time


def handle_challenge(page: Page) -> None:
    challenge = page.get_by_text(
        re.compile(
            r"show us your human side|human or a bot|caught our attention",
            re.IGNORECASE,
        )
    )

    if challenge.count() > 0:
        print("CAPTCHA detected")

        # Run your command here
        time.sleep(2)
            
        slider = (
            page.locator('iframe[title="Verification system\"]')
            .content_frame
            .locator("i")
            .nth(1)
        )

        # Find the element's position
        box = slider.bounding_box()

        if box is None:
            raise RuntimeError("Could not find draggable element")

        # Start in the center of the element
        start_x = box["x"] + box["width"] / 2
        start_y = box["y"] + box["height"] / 2

        # Approach along a slightly curved, non-monotonic path instead of a
        # straight line, since a dead-straight cursor track onto the target
        # is itself a bot signal
        approach_steps = 15
        for i in range(1, approach_steps + 1):
            t = i / approach_steps
            wobble = (0.5 - abs(t - 0.5)) * random.uniform(-8, 8)
            page.mouse.move(
                start_x - 120 + 120 * t,
                start_y + wobble,
                steps=1,
            )
            time.sleep(random.uniform(0.005, 0.02))

        # Click and HOLD
        page.mouse.down()
        time.sleep(random.uniform(0.05, 0.15))

        # Drag ~250 pixels to the right in uneven segments with small
        # vertical jitter, at a human-scale pace rather than one uniform move
        traveled = 0.0
        target_distance = 250 + random.uniform(-5, 5)
        while traveled < target_distance:
            step = random.uniform(8, 24)
            traveled = min(traveled + step, target_distance)
            page.mouse.move(
                start_x + traveled,
                start_y + random.uniform(-2, 2),
                steps=random.randint(1, 3),
            )
            time.sleep(random.uniform(0.01, 0.04))

        time.sleep(random.uniform(0.05, 0.15))

        # Release
        page.mouse.up()

    else:
        print("No CAPTCHA detected")
