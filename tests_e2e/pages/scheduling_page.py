"""Page Object for `/sheduling/scheduling/` (`templates/dashboards/scheduling/scheduling.html`)."""

from playwright.sync_api import Page, expect


class SchedulingPage:
    URL_PATH = "/sheduling/scheduling/"

    def __init__(self, page: Page, base_url: str):
        self.page = page
        self.base_url = base_url.rstrip("/")

    @property
    def draft_tab_button(self):
        return self.page.locator("button.tab[data-tab='draft']")

    @property
    def failed_tab_button(self):
        return self.page.locator("button.tab[data-tab='failed']")

    @property
    def scheduled_tab_button(self):
        return self.page.locator("button.tab[data-tab='scheduled']")

    @property
    def draft_date_input(self):
        return self.page.locator("#draft-date")

    @property
    def final_schedule_button(self):
        return self.page.locator("#final-schedule-btn")

    @property
    def draft_therapist_body(self):
        return self.page.locator("#draft-therapist-body")

    @property
    def therapist_scheduled_body(self):
        return self.page.locator("#therapist-scheduled-body")

    @property
    def failed_body(self):
        return self.page.locator("#failed-body")

    @property
    def page_overlay(self):
        return self.page.locator("#page-overlay")

    def open(self):
        self.page.goto(f"{self.base_url}{self.URL_PATH}", wait_until="domcontentloaded")
        expect(self.draft_tab_button).to_be_visible()
        expect(self.final_schedule_button).to_be_visible()

    def select_draft_date(self, date_iso: str):
        """
        Fill `#draft-date` and wait for both the draft therapy-data reload and
        final-schedule status check to complete so `#final-schedule-btn` is enabled.
        """
        with self.page.expect_response(
            lambda resp: "/sheduling/scheduling/api/final-schedule/status/" in resp.url
            and resp.status == 200
        ), self.page.expect_response(
            lambda resp: "/sheduling/scheduling/api/therapy-data/" in resp.url
            and "status=draft" in resp.url
            and resp.status == 200
        ):
            self.draft_date_input.fill(date_iso)
            self.draft_date_input.dispatch_event("change")

        expect(self.final_schedule_button).to_be_enabled()

    def run_final_schedule(self):
        """
        Click `#final-schedule-btn`, accept the native `window.confirm` dialog,
        and wait for `POST /sheduling/scheduling/api/final-schedule/` and the
        subsequent Scheduled Therapies refresh to complete.
        """
        dialogs_seen = []

        def _accept_once(dialog):
            dialogs_seen.append(dialog.message)
            dialog.accept()

        self.page.once("dialog", _accept_once)

        with self.page.expect_response(
            lambda resp: "/sheduling/scheduling/api/final-schedule/" in resp.url
            and resp.request.method == "POST"
        ) as final_resp_info, self.page.expect_response(
            lambda resp: "/sheduling/scheduling/api/therapy-data/" in resp.url
            and ("status=allocated" in resp.url or "status=scheduled" in resp.url)
            and resp.status == 200
        ):
            self.final_schedule_button.click()

        final_resp = final_resp_info.value
        assert dialogs_seen, "Expected native confirmation dialog when clicking Final Schedule"
        assert final_resp.status == 200, (
            f"Final Schedule API returned HTTP {final_resp.status}: {final_resp.text()}"
        )
        final_payload = final_resp.json()
        assert final_payload.get("success") is True, (
            f"Final Schedule API reported failure: {final_payload}"
        )

        # Wait until page overlay hides after processing completes
        if self.page_overlay.count() > 0:
            expect(self.page_overlay).to_be_hidden()

        return final_payload

    def open_scheduled_tab(self):
        self.scheduled_tab_button.click()
        expect(self.page.locator("#scheduled.tab-content.active")).to_be_visible()
        expect(self.therapist_scheduled_body).to_be_visible()

    def scheduled_row_for_patient(self, patient_name: str):
        return self.therapist_scheduled_body.locator("tr", has_text=patient_name)
