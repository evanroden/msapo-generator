"""Photo gestures must not move either visible or quiet save status."""

import pytest

from scripts.qa_progress_photo_journey import save_status_geometry


class StatusLocator:
    def __init__(self, height):
        self.height = height

    def bounding_box(self):
        # Playwright returns None for an element hidden by display:none.
        return None if self.height == 0 else {"height": self.height}

    def evaluate(self, _expression):
        return {"x": 0, "y": 0, "width": 0, "height": self.height}


class Page:
    def __init__(self, height):
        self.status = StatusLocator(height)

    def locator(self, selector):
        assert selector == ".enfra-browser-save-status"
        return self.status


@pytest.mark.parametrize("height", (0, 24))
def test_status_height_is_stable_even_when_routine_status_is_hidden(height):
    gesture = [{"status": {"height": height}} for _ in range(5)]
    assert save_status_geometry(Page(height), gesture)["height"] == height


@pytest.mark.parametrize("height,observed", ((0, 5), (24, 27)))
def test_status_height_change_during_gesture_is_still_rejected(height, observed):
    gesture = [{"status": {"height": height}}, {"status": {"height": observed}}]
    with pytest.raises(AssertionError):
        save_status_geometry(Page(height), gesture)


def test_missing_gesture_status_is_still_rejected():
    with pytest.raises(AssertionError):
        save_status_geometry(Page(24), [{"status": None}])
