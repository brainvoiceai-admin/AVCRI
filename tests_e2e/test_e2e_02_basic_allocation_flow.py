"""
Phase 2 Playwright E2E Smoke Test — Basic Core Allocation Flow.

Verifies the complete browser-to-engine scheduling vertical slice:
1. Seed deterministic IP draft therapy for a safe future date (past the 5:30 AM lock).
2. Log in via browser and open `/sheduling/scheduling/`.
3. Select the seeded date in `#draft-date` and verify the draft therapy is loaded.
4. Click `#final-schedule-btn`, accept the confirmation dialog, and wait for
   `POST /sheduling/scheduling/api/final-schedule/` and UI refresh.
5. Verify the patient, therapy, assigned room (`TR-1`), and assigned therapist appear
   in `#therapist-scheduled-body`.
6. Verify persisted `Booking`, `RoomBooking`, `TherapistBooking`, and `BookingAssignment`
   records in the isolated test SQLite database.
"""

import pytest
from playwright.sync_api import expect

from Patient.models import RoomBooking, TherapistBooking
from Sheduling.models import BookingAssignment, FinalScheduleRun
from tests_e2e.fixtures.scheduling_data import (
    seed_basic_ip_draft_therapy,
    seed_scheduling_admin_user,
)
from tests_e2e.pages.login_page import LoginPage
from tests_e2e.pages.scheduling_page import SchedulingPage


@pytest.mark.e2e
@pytest.mark.django_db(transaction=True)
def test_e2e_basic_ip_final_schedule_allocation_smoke(e2e_page, live_server):
    user, password = seed_scheduling_admin_user()
    seeded = seed_basic_ip_draft_therapy()

    target_date = seeded["target_date"]
    target_date_iso = target_date.isoformat()
    patient = seeded["patient"]
    therapy = seeded["therapy"]
    room = seeded["room"]
    therapist = seeded["therapist"]
    allocation = seeded["allocation"]
    booking = seeded["booking"]
    slot = seeded["slot"]

    # 1. Authenticate through browser form and open Scheduling Dashboard
    login_page = LoginPage(e2e_page, live_server.url)
    login_page.open()
    login_page.login_and_expect_profile_redirect(user.username, password)

    scheduling_page = SchedulingPage(e2e_page, live_server.url)
    scheduling_page.open()

    # 2. Select seeded future date in #draft-date and confirm draft row appears
    scheduling_page.select_draft_date(target_date_iso)
    expect(scheduling_page.draft_therapist_body).to_contain_text(patient.pat_name)
    expect(scheduling_page.draft_therapist_body).to_contain_text(therapy.therapy_name)

    # 3. Trigger Final Schedule, accept confirm dialog, and wait for API + UI refresh
    scheduling_page.run_final_schedule()

    # 4. Switch to Scheduled Therapies tab and verify patient, therapy, room & therapist in UI
    scheduling_page.open_scheduled_tab()
    scheduled_row = scheduling_page.scheduled_row_for_patient(patient.pat_name)
    expect(scheduled_row).to_have_count(1)
    expect(scheduled_row).to_contain_text(patient.pat_reg_no)
    expect(scheduled_row).to_contain_text(therapy.therapy_name)
    expect(scheduled_row).to_contain_text(room.room_no)
    expect(scheduled_row).to_contain_text(therapist.therapist_name)

    # 5. Verify DB persistence in isolated test SQLite database
    booking.refresh_from_db()
    allocation.refresh_from_db()

    assert booking.status == "scheduled", (
        f"Expected booking.status='scheduled', got {booking.status!r} (reason={booking.failure_reason!r})"
    )
    assert booking.room_id == room.room_no
    assert booking.timeslot_id == slot.id
    # Note: final_schedule_api / bulk_allocate_for_date tracks per-day state on Booking.status
    # and populates allocation.room without mutating the multi-day TherapyAllocation.status header.
    assert allocation.room_id == room.room_no

    assert FinalScheduleRun.objects.filter(run_date=target_date, status="success").exists()

    rb_qs = RoomBooking.objects.filter(
        room=room,
        date=target_date,
        time_slot=slot,
        visit=booking,
        status="BOOKED",
    )
    assert rb_qs.count() == 1, f"Expected 1 BOOKED RoomBooking, found {rb_qs.count()}"

    tb_qs = TherapistBooking.objects.filter(
        therapist=therapist,
        date=target_date,
        time_slot=slot,
        visit=allocation,
        status="BOOKED",
    )
    assert tb_qs.count() == 1, f"Expected 1 BOOKED TherapistBooking, found {tb_qs.count()}"

    ba_qs = BookingAssignment.objects.filter(
        booking=booking,
        therapist__therapist_code=therapist.therapist_code,
        status="assigned",
    )
    assert ba_qs.count() == 1, f"Expected 1 assigned BookingAssignment, found {ba_qs.count()}"

    assert not e2e_page._e2e_page_errors, f"Uncaught page errors: {e2e_page._e2e_page_errors}"
    assert not e2e_page._e2e_failed_local_responses, (
        f"Unexpected HTTP >= 400 responses on live_server: {e2e_page._e2e_failed_local_responses}"
    )
