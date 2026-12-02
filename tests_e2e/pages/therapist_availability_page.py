"""Page Object for `/sheduling/therapist-availability/` (`templates/dashboards/therapist/therapist_availability.html`)."""

from playwright.sync_api import Page, expect


class TherapistAvailabilityPage:
    URL_PATH = "/sheduling/therapist-availability/"

    def __init__(self, page: Page, base_url: str):
        self.page = page
        self.base_url = base_url.rstrip("/")

    @property
    def summary_box(self):
        return self.page.locator("#tomorrowSummary")

    @property
    def summary_generate_button(self):
        return self.page.locator("#summaryGenerateBtn")

    @property
    def date_input(self):
        return self.page.locator("#date")

    @property
    def time_select(self):
        return self.page.locator("#time")

    @property
    def gender_select(self):
        return self.page.locator("#gender")

    @property
    def check_availability_button(self):
        return self.page.locator("#availabilityBtn")

    @property
    def available_therapists_box(self):
        return self.page.locator("#availableTherapists")

    @property
    def leave_date_input(self):
        return self.page.locator("#leaveDate")

    @property
    def leave_gender_select(self):
        return self.page.locator("#leaveGender")

    @property
    def leave_type_select(self):
        return self.page.locator("#leaveType")

    @property
    def check_leaves_button(self):
        return self.page.locator("#leaveBtn")

    @property
    def therapist_leaves_box(self):
        return self.page.locator("#therapistLeaves")

    def open(self):
        """
        Open `/sheduling/therapist-availability/` and wait for the initial time-slot list
        and automatic availability summary refresh to settle cleanly.
        """
        with self.page.expect_response(
            lambda resp: "/sheduling/therapist-availability/api/time-slots/" in resp.url
            and resp.status == 200
        ):
            self.page.goto(f"{self.base_url}{self.URL_PATH}", wait_until="domcontentloaded")

        expect(self.check_availability_button).to_be_visible()
        expect(self.check_leaves_button).to_be_visible()
        # Wait until the automatic summary generation settles so no background fetches are still in-flight
        expect(self.summary_generate_button).to_be_enabled()
        expect(self.summary_box).to_contain_text("Therapist Available")

    def check_available_therapists(self, date_iso: str, time_hhmm: str, gender: str = "male"):
        """Query available therapists for `(date_iso, time_hhmm, gender)` and return API JSON."""
        self.date_input.fill(date_iso)
        expect(self.time_select.locator(f"option[value='{time_hhmm}']")).to_be_attached()
        self.time_select.select_option(time_hhmm)
        self.gender_select.select_option(gender)

        with self.page.expect_response(
            lambda resp: "/sheduling/therapist-availability/api/available-therapists/" in resp.url
            and f"date={date_iso}" in resp.url
            and f"time={time_hhmm}" in resp.url
            and f"gender={gender}" in resp.url
        ) as resp_info:
            self.check_availability_button.click()

        resp = resp_info.value
        assert resp.status == 200, (
            f"available-therapists API returned HTTP {resp.status}: {resp.text()}"
        )
        expect(self.check_availability_button).to_be_enabled()
        return resp.json()

    def check_therapists_on_leave(
        self,
        date_iso: str,
        gender: str = "all",
        leave_type: str = "all",
    ):
        """Query therapists on leave for `(date_iso, gender, leave_type)` and return API JSON."""
        self.leave_date_input.fill(date_iso)
        self.leave_gender_select.select_option(gender)
        self.leave_type_select.select_option(leave_type)

        with self.page.expect_response(
            lambda resp: "/sheduling/therapist-availability/api/therapists-on-leave/" in resp.url
            and f"date={date_iso}" in resp.url
        ) as resp_info:
            self.check_leaves_button.click()

        resp = resp_info.value
        assert resp.status == 200, (
            f"therapists-on-leave API returned HTTP {resp.status}: {resp.text()}"
        )
        expect(self.check_leaves_button).to_be_enabled()
        return resp.json()
