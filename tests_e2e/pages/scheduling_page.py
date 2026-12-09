"""Page Object for `/sheduling/scheduling/` (`templates/dashboards/scheduling/scheduling.html`)."""

from playwright.sync_api import Page, expect


class SchedulingPage:
    URL_PATH = "/sheduling/scheduling/"

    def __init__(self, page: Page, base_url: str):
        self.page = page
        self.base_url = base_url.rstrip("/")
        self.last_dialogs: list[tuple[str, str]] = []
        self.last_alert_message: str | None = None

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
    def continuity_tab_button(self):
        return self.page.locator("button.tab[data-tab='continuity']")

    @property
    def draft_date_input(self):
        return self.page.locator("#draft-date")

    @property
    def failed_date_input(self):
        return self.page.locator("#failed-date")

    @property
    def scheduled_date_input(self):
        return self.page.locator("#scheduled-date")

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

    @property
    def draft_conflict_modal(self):
        return self.page.locator("#draftConflictReviewModal")

    @property
    def draft_conflict_proceed_button(self):
        return self.page.locator("#draftConflictProceedAnywayBtn")

    @property
    def single_reschedule_modal(self):
        return self.page.locator("#singleRescheduleModal")

    @property
    def single_reschedule_patient(self):
        return self.page.locator("#singleReschedulePatient")

    @property
    def single_reschedule_therapy(self):
        return self.page.locator("#singleRescheduleTherapy")

    @property
    def single_reschedule_reason(self):
        return self.page.locator("#singleRescheduleReason")

    @property
    def helping_choice_radio(self):
        return self.page.locator("#choice_helping")

    @property
    def slot_choice_radio(self):
        return self.page.locator("#choice_available_slot")

    @property
    def available_slots_dropdown(self):
        return self.page.locator("#availableSlotsDropdown")

    @property
    def confirm_single_reschedule_button(self):
        return self.page.locator("#confirmSingleRescheduleBtn")

    @property
    def continuity_from_input(self):
        return self.page.locator("#cont-from")

    @property
    def continuity_to_input(self):
        return self.page.locator("#cont-to")

    @property
    def load_matrix_button(self):
        return self.page.locator("#load-matrix-btn")

    @property
    def continuity_body(self):
        return self.page.locator("#cont-body")

    def open(self):
        self.page.goto(f"{self.base_url}{self.URL_PATH}", wait_until="domcontentloaded")
        expect(self.draft_tab_button).to_be_visible()
        expect(self.final_schedule_button).to_be_visible()

    def open_draft_tab(self):
        self.draft_tab_button.click()
        expect(self.page.locator("#draft.tab-content.active")).to_be_visible()

    def select_draft_date(self, date_iso: str):
        """
        Fill `#draft-date` and wait for both the draft therapy-data reload and
        final-schedule status check to complete so `#final-schedule-btn` is enabled.
        """
        self.open_draft_tab()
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

    def run_final_schedule(self, proceed_on_conflict: bool = False):
        """
        Click `#final-schedule-btn`, accept both the native `window.confirm` and
        post-completion `window.alert` dialogs without leaking listeners, and wait for
        `POST /sheduling/scheduling/api/final-schedule/` plus Scheduled & Failed UI refreshes.

        When `proceed_on_conflict=True`, expects the pre-schedule check to open
        `#draftConflictReviewModal` and clicks `#draftConflictProceedAnywayBtn` ("Proceed Anyway")
        to proceed with Final Schedule.
        """
        dialogs_seen: list[tuple[str, str]] = []

        def _handle_dialog(dialog):
            dialogs_seen.append((dialog.type, dialog.message))
            dialog.accept()

        self.page.on("dialog", _handle_dialog)
        try:
            if proceed_on_conflict:
                with self.page.expect_response(
                    lambda resp: "/sheduling/scheduling/api/draft-conflicts/" in resp.url
                    and resp.status == 200
                ) as conflict_resp_info:
                    self.final_schedule_button.click()

                conflict_payload = conflict_resp_info.value.json()
                assert conflict_payload.get("has_conflicts") is True, (
                    f"Expected pre-schedule conflict modal for room/slot contention, got {conflict_payload}"
                )
                expect(self.draft_conflict_modal).to_be_visible()
                expect(self.draft_conflict_proceed_button).to_be_visible()

                with self.page.expect_response(
                    lambda resp: "/sheduling/scheduling/api/final-schedule/" in resp.url
                    and resp.request.method == "POST"
                ) as final_resp_info, self.page.expect_response(
                    lambda resp: "/sheduling/scheduling/api/therapy-data/" in resp.url
                    and ("status=allocated" in resp.url or "status=scheduled" in resp.url)
                    and resp.status == 200
                ), self.page.expect_response(
                    lambda resp: "/sheduling/scheduling/api/therapy-data/" in resp.url
                    and "status=failed" in resp.url
                    and resp.status == 200
                ):
                    self.draft_conflict_proceed_button.click()

                expect(self.draft_conflict_modal).to_be_hidden()
            else:
                with self.page.expect_response(
                    lambda resp: "/sheduling/scheduling/api/final-schedule/" in resp.url
                    and resp.request.method == "POST"
                ) as final_resp_info, self.page.expect_response(
                    lambda resp: "/sheduling/scheduling/api/therapy-data/" in resp.url
                    and ("status=allocated" in resp.url or "status=scheduled" in resp.url)
                    and resp.status == 200
                ), self.page.expect_response(
                    lambda resp: "/sheduling/scheduling/api/therapy-data/" in resp.url
                    and "status=failed" in resp.url
                    and resp.status == 200
                ):
                    self.final_schedule_button.click()

            final_resp = final_resp_info.value

            # Wait until page overlay hides after processing completes
            if self.page_overlay.count() > 0:
                expect(self.page_overlay).to_be_hidden()
        finally:
            self.page.remove_listener("dialog", _handle_dialog)

        self.last_dialogs = dialogs_seen
        alert_messages = [msg for dtype, msg in dialogs_seen if dtype == "alert"]
        self.last_alert_message = alert_messages[-1] if alert_messages else None

        assert any(dtype == "confirm" for dtype, _ in dialogs_seen), (
            f"Expected native confirmation dialog when clicking Final Schedule, saw {dialogs_seen}"
        )
        assert final_resp.status == 200, (
            f"Final Schedule API returned HTTP {final_resp.status}: {final_resp.text()}"
        )
        final_payload = final_resp.json()
        assert final_payload.get("success") is True, (
            f"Final Schedule API reported failure: {final_payload}"
        )

        return final_payload

    def open_scheduled_tab(self, date_iso: str | None = None):
        self.scheduled_tab_button.click()
        expect(self.page.locator("#scheduled.tab-content.active")).to_be_visible()
        if date_iso:
            with self.page.expect_response(
                lambda resp: "/sheduling/scheduling/api/therapy-data/" in resp.url
                and ("status=allocated" in resp.url or "status=scheduled" in resp.url)
                and f"date={date_iso}" in resp.url
                and resp.status == 200
            ):
                self.scheduled_date_input.fill(date_iso)
                self.scheduled_date_input.dispatch_event("change")
        expect(self.therapist_scheduled_body).to_be_visible()

    def open_failed_tab(self, date_iso: str | None = None):
        self.failed_tab_button.click()
        expect(self.page.locator("#failed.tab-content.active")).to_be_visible()
        if date_iso:
            with self.page.expect_response(
                lambda resp: "/sheduling/scheduling/api/therapy-data/" in resp.url
                and "status=failed" in resp.url
                and f"date={date_iso}" in resp.url
                and resp.status == 200
            ):
                self.failed_date_input.fill(date_iso)
                self.failed_date_input.dispatch_event("change")
        expect(self.failed_body).to_be_visible()

    def scheduled_row_for_patient(self, patient_name: str):
        return self.therapist_scheduled_body.locator("tr", has_text=patient_name)

    def failed_row_for_patient(self, patient_name: str):
        return self.failed_body.locator("tr", has_text=patient_name)

    def open_single_reschedule_modal(self, allocation_id: int):
        """
        Click the Reschedule button for `allocation_id` in `#failed-body` and wait for
        `POST /sheduling/scheduling/api/reschedule-options/` to populate `#singleRescheduleModal`.
        """
        btn = self.failed_body.locator(f"button.reschedule-single[data-id='{allocation_id}']")
        expect(btn).to_be_visible()
        with self.page.expect_response(
            lambda resp: "/sheduling/scheduling/api/reschedule-options/" in resp.url
            and resp.request.method == "POST"
        ) as opt_resp_info:
            btn.click()

        opt_resp = opt_resp_info.value
        assert opt_resp.status == 200, (
            f"reschedule-options returned HTTP {opt_resp.status}: {opt_resp.text()}"
        )
        expect(self.single_reschedule_modal).to_be_visible()
        expect(self.page.locator("#singleRescheduleContent")).to_be_visible()
        return opt_resp.json()

    def _submit_single_reschedule(self):
        """Click Confirm Reschedule, capture alert safely, and wait for API + UI refreshes."""
        dialogs_seen: list[tuple[str, str]] = []

        def _handle_dialog(dialog):
            dialogs_seen.append((dialog.type, dialog.message))
            dialog.accept()

        self.page.on("dialog", _handle_dialog)
        try:
            with self.page.expect_response(
                lambda resp: "/sheduling/scheduling/api/reschedule-therapy/" in resp.url
                and resp.request.method == "POST"
            ) as resched_resp_info, self.page.expect_response(
                lambda resp: "/sheduling/scheduling/api/therapy-data/" in resp.url
                and "status=failed" in resp.url
                and resp.status == 200
            ), self.page.expect_response(
                lambda resp: "/sheduling/scheduling/api/therapy-data/" in resp.url
                and ("status=allocated" in resp.url or "status=scheduled" in resp.url)
                and resp.status == 200
            ):
                self.confirm_single_reschedule_button.click()

            resched_resp = resched_resp_info.value
            expect(self.single_reschedule_modal).to_be_hidden()
        finally:
            self.page.remove_listener("dialog", _handle_dialog)

        self.last_dialogs = dialogs_seen
        alert_messages = [msg for dtype, msg in dialogs_seen if dtype == "alert"]
        self.last_alert_message = alert_messages[-1] if alert_messages else None

        assert resched_resp.status == 200, (
            f"reschedule-therapy returned HTTP {resched_resp.status}: {resched_resp.text()}"
        )
        payload = resched_resp.json()
        assert payload.get("success") is True, f"reschedule-therapy failed: {payload}"
        return payload

    def confirm_single_reschedule_with_helping(self):
        """Select Option A (Helping Therapist in Registered Slot) and confirm reschedule."""
        expect(self.helping_choice_radio).to_be_enabled()
        self.helping_choice_radio.check()
        return self._submit_single_reschedule()

    def confirm_single_reschedule_with_slot(self, slot_id: int):
        """Select Option B (Available Time Slot dropdown) with `slot_id` and confirm reschedule."""
        self.slot_choice_radio.check()
        expect(self.available_slots_dropdown).to_be_enabled()
        self.available_slots_dropdown.select_option(str(slot_id))
        return self._submit_single_reschedule()

    def open_continuity_tab_and_load(self, from_date_iso: str, to_date_iso: str):
        """Switch to Continuity Matrix tab, set date range, click Load Matrix, and return JSON."""
        self.continuity_tab_button.click()
        expect(self.page.locator("#continuity.tab-content.active")).to_be_visible()
        self.continuity_from_input.fill(from_date_iso)
        self.continuity_to_input.fill(to_date_iso)

        with self.page.expect_response(
            lambda resp: "/sheduling/scheduling/api/continuity-matrix/" in resp.url
            and f"from_date={from_date_iso}" in resp.url
            and f"to_date={to_date_iso}" in resp.url
        ) as matrix_resp_info:
            self.load_matrix_button.click()

        matrix_resp = matrix_resp_info.value
        assert matrix_resp.status == 200, (
            f"continuity-matrix returned HTTP {matrix_resp.status}: {matrix_resp.text()}"
        )
        expect(self.continuity_body).to_be_visible()
        return matrix_resp.json()
