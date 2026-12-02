"""Page Object for `/sheduling/room-availability/` (`templates/dashboards/room/room_availability.html`)."""

from playwright.sync_api import Page, expect


class RoomAvailabilityPage:
    URL_PATH = "/sheduling/room-availability/"

    def __init__(self, page: Page, base_url: str):
        self.page = page
        self.base_url = base_url.rstrip("/")

    @property
    def date_input(self):
        return self.page.locator("#date")

    @property
    def time_select(self):
        return self.page.locator("#time")

    @property
    def floor_select(self):
        return self.page.locator("#floor")

    @property
    def check_availability_button(self):
        return self.page.locator("#availabilityBtn")

    @property
    def available_rooms_box(self):
        return self.page.locator("#availableRooms")

    @property
    def occupied_date_input(self):
        return self.page.locator("#occupiedDate")

    @property
    def occupied_time_select(self):
        return self.page.locator("#occupiedTime")

    @property
    def occupied_floor_select(self):
        return self.page.locator("#occupiedFloor")

    @property
    def check_occupied_button(self):
        return self.page.locator("#occupiedBtn")

    @property
    def occupied_rooms_box(self):
        return self.page.locator("#occupiedRooms")

    def open(self):
        """Open `/sheduling/room-availability/` and wait for active time slots to populate."""
        with self.page.expect_response(
            lambda resp: "/sheduling/room-availability/api/time-slots/" in resp.url
            and resp.status == 200
        ):
            self.page.goto(f"{self.base_url}{self.URL_PATH}", wait_until="domcontentloaded")

        expect(self.check_availability_button).to_be_visible()
        expect(self.check_occupied_button).to_be_visible()

    def check_available_rooms(self, date_iso: str, time_hhmm: str, floor: str = "all"):
        """Query available rooms for `(date_iso, time_hhmm, floor)` and return API JSON."""
        self.date_input.fill(date_iso)
        expect(self.time_select.locator(f"option[value='{time_hhmm}']")).to_be_attached()
        self.time_select.select_option(time_hhmm)
        self.floor_select.select_option(floor)

        with self.page.expect_response(
            lambda resp: "/sheduling/room-availability/api/available-rooms/" in resp.url
            and f"date={date_iso}" in resp.url
            and f"time={time_hhmm}" in resp.url
        ) as resp_info:
            self.check_availability_button.click()

        resp = resp_info.value
        assert resp.status == 200, (
            f"available-rooms API returned HTTP {resp.status}: {resp.text()}"
        )
        expect(self.check_availability_button).to_be_enabled()
        return resp.json()

    def check_occupied_rooms(self, date_iso: str, time_hhmm: str, floor: str = "all"):
        """Query occupied rooms for `(date_iso, time_hhmm, floor)` and return API JSON."""
        self.occupied_date_input.fill(date_iso)
        expect(self.occupied_time_select.locator(f"option[value='{time_hhmm}']")).to_be_attached()
        self.occupied_time_select.select_option(time_hhmm)
        self.occupied_floor_select.select_option(floor)

        with self.page.expect_response(
            lambda resp: "/sheduling/room-availability/api/occupied-rooms/" in resp.url
            and f"date={date_iso}" in resp.url
            and f"time={time_hhmm}" in resp.url
        ) as resp_info:
            self.check_occupied_button.click()

        resp = resp_info.value
        assert resp.status == 200, (
            f"occupied-rooms API returned HTTP {resp.status}: {resp.text()}"
        )
        expect(self.check_occupied_button).to_be_enabled()
        return resp.json()
