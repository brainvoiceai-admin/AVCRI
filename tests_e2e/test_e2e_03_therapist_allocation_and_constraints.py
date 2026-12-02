"""
Phase 3 Playwright E2E Tests — Therapist Allocation & Constraints.

Stage A scenarios:
- T1: Therapist requirements (gender, grade, therapist count, bathing `*` badge, helping exclusion).
- T2: Therapist availability (weekly off, emergency leave, shift restriction, 6-session daily cap).
- T3: Same-therapist continuity across consecutive days + Continuity Matrix verification.

Stage B scenarios:
- T4: Failed therapist allocation display + Single Reschedule Modal recovery with Helping Therapist.
"""

import pytest
from playwright.sync_api import expect

from Patient.models import TherapistBooking
from Sheduling.models import (
    BookingAssignment,
    HelpingTherapistAllocationLog,
    TherapistContinuityPlan,
)
from tests_e2e.fixtures.phase3_data import (
    seed_t1_therapist_requirements,
    seed_t2_availability_leave_shift_and_daily_cap,
    seed_t3_continuity_across_two_days,
    seed_t4_therapist_shortage_and_helping_recovery,
)
from tests_e2e.fixtures.scheduling_data import seed_scheduling_admin_user
from tests_e2e.pages.login_page import LoginPage
from tests_e2e.pages.scheduling_page import SchedulingPage
from tests_e2e.pages.therapist_availability_page import TherapistAvailabilityPage


def _login_as_admin(e2e_page, live_server):
    user, password = seed_scheduling_admin_user()
    login_page = LoginPage(e2e_page, live_server.url)
    login_page.open()
    login_page.login_and_expect_profile_redirect(user.username, password)
    return user


@pytest.mark.e2e
@pytest.mark.django_db(transaction=True)
def test_e2e_t1_therapist_requirements_gender_grade_and_bathing_badges(e2e_page, live_server):
    """
    T1: Verify therapist assignment respects therapy requirements:
    - Multi-therapist count (1 Senior + 1 Junior = 2 therapists)
    - Patient gender matching (Male patient excludes Female therapist)
    - Bathing therapist assignment + `*` badge rendered in `#therapist-scheduled-body`
    - Helping therapist (`is_helping_therapist=True`) is NOT assigned during standard Final Schedule
    """
    seeded = seed_t1_therapist_requirements()
    target_date = seeded["target_date"]
    target_date_iso = target_date.isoformat()
    patient = seeded["patient"]
    therapy = seeded["therapy"]
    room = seeded["room"]
    booking = seeded["booking"]
    allocation = seeded["allocation"]
    slot = seeded["slot"]

    th_senior = seeded["th_male_senior_bath"]
    th_junior = seeded["th_male_junior"]
    th_female = seeded["th_female_senior_bath"]
    th_helping = seeded["th_male_helping"]

    _login_as_admin(e2e_page, live_server)

    scheduling_page = SchedulingPage(e2e_page, live_server.url)
    scheduling_page.open()
    scheduling_page.select_draft_date(target_date_iso)
    expect(scheduling_page.draft_therapist_body).to_contain_text(patient.pat_name)

    final_payload = scheduling_page.run_final_schedule()
    assert final_payload["stats"]["successful"] == 1
    assert final_payload["stats"]["failed"] == 0
    assert scheduling_page.last_alert_message and "1 successful, 0 failed" in scheduling_page.last_alert_message

    scheduling_page.open_scheduled_tab(target_date_iso)
    row = scheduling_page.scheduled_row_for_patient(patient.pat_name)
    expect(row).to_have_count(1)
    expect(row).to_contain_text(room.room_no)
    expect(row).to_contain_text(therapy.therapy_name)

    # Verify exact 2 therapist badges in UI, with `*` bathing prefix on Senior bathing therapist
    badges = row.locator(".therapist-badge")
    expect(badges).to_have_count(2)
    bathing_badge = row.locator(".therapist-badge.bathing-therapist")
    expect(bathing_badge).to_have_count(1)
    expect(bathing_badge).to_contain_text(f"*{th_senior.therapist_name}")
    expect(row).to_contain_text(th_junior.therapist_name)
    expect(row).not_to_contain_text(th_female.therapist_name)
    expect(row).not_to_contain_text(th_helping.therapist_name)

    # Verify persisted DB state
    booking.refresh_from_db()
    assert booking.status == "scheduled"
    assert booking.room_id == room.room_no

    tb_rows = list(
        TherapistBooking.objects.filter(
            date=target_date,
            time_slot=slot,
            visit=allocation,
            status="BOOKED",
        ).select_related("therapist")
    )
    assert len(tb_rows) == 2
    assigned_codes = {tb.therapist.therapist_code for tb in tb_rows}
    assert assigned_codes == {th_senior.therapist_code, th_junior.therapist_code}
    bathing_tb_codes = {tb.therapist.therapist_code for tb in tb_rows if tb.is_bathing}
    assert bathing_tb_codes == {th_senior.therapist_code}

    ba_codes = set(
        BookingAssignment.objects.filter(booking=booking, status="assigned").values_list(
            "therapist__therapist_code", flat=True
        )
    )
    assert ba_codes == {th_senior.therapist_code, th_junior.therapist_code}
    assert not TherapistBooking.objects.filter(
        therapist__in=[th_female, th_helping], date=target_date, status="BOOKED"
    ).exists()

    assert not e2e_page._e2e_page_errors, f"Uncaught page errors: {e2e_page._e2e_page_errors}"
    assert not e2e_page._e2e_failed_local_responses, (
        f"Unexpected HTTP >= 400 responses: {e2e_page._e2e_failed_local_responses}"
    )


@pytest.mark.e2e
@pytest.mark.django_db(transaction=True)
def test_e2e_t2_therapist_availability_leave_shift_and_daily_cap(e2e_page, live_server):
    """
    T2: Verify unavailable & restricted therapists are excluded in both
    `/sheduling/therapist-availability/` and `/sheduling/scheduling/`:
    - Weekly off (`TherapistLeaveMaster`)
    - Emergency leave (`EmergencyLeave`)
    - Off-shift (`ShiftMaster` / `ShiftSlotMapping` / `TherapistShiftMapping`)
    - Daily 6-session hard cap (`TherapistBooking` on 6 unrelated filler slots)
    """
    seeded = seed_t2_availability_leave_shift_and_daily_cap()
    target_date = seeded["target_date"]
    target_date_iso = target_date.isoformat()

    th_eligible = seeded["th_eligible"]
    th_wk_off = seeded["th_wk_off"]
    th_em_leave = seeded["th_em_leave"]
    th_off_shift = seeded["th_off_shift"]
    th_at_cap = seeded["th_at_cap"]
    filler_patient = seeded["filler_patient"]
    patient_a = seeded["patient_a"]
    patient_b = seeded["patient_b"]
    booking_a = seeded["booking_a"]
    booking_b = seeded["booking_b"]
    alloc_a = seeded["alloc_a"]
    alloc_b = seeded["alloc_b"]

    _login_as_admin(e2e_page, live_server)

    # 1. Verify Therapist Availability Dashboard filters leave & off-shift therapists
    avail_page = TherapistAvailabilityPage(e2e_page, live_server.url)
    avail_page.open()

    avail_data = avail_page.check_available_therapists(target_date_iso, "08:30", gender="male")
    avail_codes = {t["code"] for t in avail_data["therapists"]}
    assert th_eligible.therapist_code in avail_codes
    assert th_wk_off.therapist_code not in avail_codes
    assert th_em_leave.therapist_code not in avail_codes
    assert th_off_shift.therapist_code not in avail_codes

    expect(avail_page.available_therapists_box).to_contain_text(th_eligible.therapist_name)
    expect(avail_page.available_therapists_box).not_to_contain_text(th_wk_off.therapist_name)
    expect(avail_page.available_therapists_box).not_to_contain_text(th_em_leave.therapist_name)
    expect(avail_page.available_therapists_box).not_to_contain_text(th_off_shift.therapist_name)

    leave_data = avail_page.check_therapists_on_leave(target_date_iso, gender="male", leave_type="all")
    leave_codes = {item["code"] for item in leave_data["leaves"]}
    assert th_wk_off.therapist_code in leave_codes
    assert th_em_leave.therapist_code in leave_codes
    expect(avail_page.therapist_leaves_box).to_contain_text(th_wk_off.therapist_name)
    expect(avail_page.therapist_leaves_box).to_contain_text(th_em_leave.therapist_name)

    # 2. Run Final Schedule on `/sheduling/scheduling/` with 2 competing target patients
    scheduling_page = SchedulingPage(e2e_page, live_server.url)
    scheduling_page.open()
    scheduling_page.select_draft_date(target_date_iso)
    expect(scheduling_page.draft_therapist_body).to_contain_text(patient_a.pat_name)
    expect(scheduling_page.draft_therapist_body).to_contain_text(patient_b.pat_name)
    # Filler patient must never appear as a draft target
    expect(scheduling_page.draft_therapist_body).not_to_contain_text(filler_patient.pat_name)

    final_payload = scheduling_page.run_final_schedule()
    assert final_payload["stats"]["total_processed"] == 2
    assert final_payload["stats"]["successful"] == 1
    assert final_payload["stats"]["failed"] == 1

    # 3. Verify 1 target patient is scheduled strictly with `th_eligible`
    scheduling_page.open_scheduled_tab(target_date_iso)
    expect(scheduling_page.therapist_scheduled_body).to_contain_text(th_eligible.therapist_name)
    for blocked_th in (th_wk_off, th_em_leave, th_off_shift, th_at_cap):
        expect(scheduling_page.therapist_scheduled_body).not_to_contain_text(blocked_th.therapist_name)

    # 4. Verify the 2nd target patient failed due to therapist shortage (proving all 4 were blocked)
    scheduling_page.open_failed_tab(target_date_iso)
    expect(scheduling_page.failed_body).to_contain_text("insufficient_therapists_available")

    # 5. Verify exact DB state (including 6-booking daily cap without counting filler as target)
    booking_a.refresh_from_db()
    booking_b.refresh_from_db()
    statuses = sorted([booking_a.status, booking_b.status])
    assert statuses == ["failed", "scheduled"]

    scheduled_booking = booking_a if booking_a.status == "scheduled" else booking_b
    failed_booking = booking_b if booking_a.status == "scheduled" else booking_a
    assert "insufficient_therapists_available" in (failed_booking.failure_reason or "")

    assigned_codes = set(
        BookingAssignment.objects.filter(booking=scheduled_booking, status="assigned").values_list(
            "therapist__therapist_code", flat=True
        )
    )
    assert assigned_codes == {th_eligible.therapist_code}

    # `th_at_cap` must stay at exact count 6 (all 6 strictly for unrelated filler patient)
    cap_bookings = TherapistBooking.objects.filter(
        therapist=th_at_cap, date=target_date, status="BOOKED"
    )
    assert cap_bookings.count() == 6
    assert set(cap_bookings.values_list("patient_id", flat=True)) == {filler_patient.id}
    assert not TherapistBooking.objects.filter(
        therapist=th_at_cap, visit__in=[alloc_a, alloc_b], status="BOOKED"
    ).exists()

    # Leave & off-shift therapists must have 0 bookings on target_date
    assert not TherapistBooking.objects.filter(
        therapist__in=[th_wk_off, th_em_leave, th_off_shift], date=target_date, status="BOOKED"
    ).exists()

    assert not e2e_page._e2e_page_errors, f"Uncaught page errors: {e2e_page._e2e_page_errors}"
    assert not e2e_page._e2e_failed_local_responses, (
        f"Unexpected HTTP >= 400 responses: {e2e_page._e2e_failed_local_responses}"
    )


@pytest.mark.e2e
@pytest.mark.django_db(transaction=True)
def test_e2e_t3_same_therapist_continuity_across_days_and_matrix(e2e_page, live_server):
    """
    T3: Verify same-therapist continuity across consecutive days via Final Schedule
    and confirm green continuity status in the Continuity Matrix tab.
    """
    seeded = seed_t3_continuity_across_two_days()
    day1 = seeded["day1"]
    day2 = seeded["day2"]
    day1_iso = day1.isoformat()
    day2_iso = day2.isoformat()
    patient = seeded["patient"]
    room = seeded["room"]
    booking_d1 = seeded["booking_d1"]
    booking_d2 = seeded["booking_d2"]

    _login_as_admin(e2e_page, live_server)

    scheduling_page = SchedulingPage(e2e_page, live_server.url)
    scheduling_page.open()

    # 1. Run Final Schedule for Day 1
    scheduling_page.select_draft_date(day1_iso)
    d1_payload = scheduling_page.run_final_schedule()
    assert d1_payload["stats"]["successful"] == 1

    d1_assignments = list(
        BookingAssignment.objects.filter(booking=booking_d1, status="assigned").select_related("therapist")
    )
    assert len(d1_assignments) == 1
    day1_therapist = d1_assignments[0].therapist

    scheduling_page.open_scheduled_tab(day1_iso)
    expect(scheduling_page.scheduled_row_for_patient(patient.pat_name)).to_contain_text(
        day1_therapist.therapist_name
    )

    # 2. Run Final Schedule for Day 2 -> must preserve Day 1 therapist via continuity plan
    scheduling_page.select_draft_date(day2_iso)
    d2_payload = scheduling_page.run_final_schedule()
    assert d2_payload["stats"]["successful"] == 1

    scheduling_page.open_scheduled_tab(day2_iso)
    d2_row = scheduling_page.scheduled_row_for_patient(patient.pat_name)
    expect(d2_row).to_have_count(1)
    expect(d2_row).to_contain_text(room.room_no)
    expect(d2_row).to_contain_text(day1_therapist.therapist_name)

    # 3. Verify DB continuity on Day 2 & TherapistContinuityPlan persistence
    booking_d2.refresh_from_db()
    assert booking_d2.status == "scheduled"
    d2_assignments = list(
        BookingAssignment.objects.filter(booking=booking_d2, status="assigned").select_related("therapist")
    )
    assert len(d2_assignments) == 1
    assert d2_assignments[0].therapist.therapist_code == day1_therapist.therapist_code

    assert TherapistContinuityPlan.objects.filter(
        date=day2,
        therapist__therapist_code=day1_therapist.therapist_code,
    ).exists()

    # 4. Verify Continuity Matrix tab displays green continuity indicator for Day 2
    matrix_data = scheduling_page.open_continuity_tab_and_load(day1_iso, day2_iso)
    matching_rows = [
        r for r in matrix_data.get("rows", []) if r.get("patient", {}).get("reg_no") == patient.pat_reg_no
    ]
    assert len(matching_rows) == 1
    d2_cell = matching_rows[0]["cells"][day2_iso]
    assert d2_cell["therapists"][0]["name"] == day1_therapist.therapist_name
    assert d2_cell["therapists"][0]["status"] == "green"

    expect(scheduling_page.continuity_body).to_contain_text(patient.pat_name)
    pills = scheduling_page.continuity_body.locator(
        ".cont-therapist-pill", has_text=day1_therapist.therapist_name
    )
    expect(pills).to_have_count(2)
    expect(pills.nth(1)).to_have_css("color", "rgb(5, 150, 105)")

    assert not e2e_page._e2e_page_errors, f"Uncaught page errors: {e2e_page._e2e_page_errors}"
    assert not e2e_page._e2e_failed_local_responses, (
        f"Unexpected HTTP >= 400 responses: {e2e_page._e2e_failed_local_responses}"
    )


@pytest.mark.e2e
@pytest.mark.django_db(transaction=True)
def test_e2e_t4_failed_therapist_allocation_and_single_reschedule_recovery(e2e_page, live_server):
    """
    T4: Verify failed therapist allocation display and Single Reschedule Modal recovery:
    - Primary therapist is already booked at `08:30`; Helping therapist is excluded from Final Schedule.
    - Final Schedule marks booking failed with `insufficient_therapists_available` and shows it in `#failed-body`.
    - Clicking `.reschedule-single` opens `#singleRescheduleModal`, displays failure reason,
      enables Option A (`#choice_helping` in `08:30`), and lists `10:00 AM` as alternate slot.
    - Confirming Option A schedules the booking in `08:30` with the Helping therapist and persists
      `Booking`, `TherapistBooking`, `BookingAssignment`, and `HelpingTherapistAllocationLog`.
    """
    seeded = seed_t4_therapist_shortage_and_helping_recovery()
    target_date = seeded["target_date"]
    target_date_iso = target_date.isoformat()
    slot_0830 = seeded["slot_0830"]
    slot_1000 = seeded["slot_1000"]
    room_tr1 = seeded["room_tr1"]
    th_helping = seeded["th_helping"]
    patient = seeded["patient"]
    allocation = seeded["allocation"]
    booking = seeded["booking"]

    _login_as_admin(e2e_page, live_server)

    scheduling_page = SchedulingPage(e2e_page, live_server.url)
    scheduling_page.open()
    scheduling_page.select_draft_date(target_date_iso)
    expect(scheduling_page.draft_therapist_body).to_contain_text(patient.pat_name)

    # 1. Final Schedule fails due to primary therapist shortage at 08:30
    final_payload = scheduling_page.run_final_schedule()
    assert final_payload["stats"]["total_processed"] == 1
    assert final_payload["stats"]["successful"] == 0
    assert final_payload["stats"]["failed"] == 1
    assert scheduling_page.last_alert_message and "0 successful, 1 failed" in scheduling_page.last_alert_message

    booking.refresh_from_db()
    assert booking.status == "failed"
    assert "insufficient_therapists_available" in (booking.failure_reason or "")

    # 2. Verify failure reason renders in `#failed-body`
    scheduling_page.open_failed_tab(target_date_iso)
    failed_row = scheduling_page.failed_row_for_patient(patient.pat_name)
    expect(failed_row).to_have_count(1)
    expect(failed_row.locator(".status-badge.status-failed")).to_contain_text(
        "insufficient_therapists_available"
    )

    # 3. Open Single Reschedule Modal -> inspect API & modal options
    options_data = scheduling_page.open_single_reschedule_modal(allocation.id)
    assert options_data["success"] is True
    assert options_data["is_shortage_failure"] is True
    assert options_data["can_use_helping_in_registered_slot"] is True
    offered_slot_ids = {s["slot_id"] for s in options_data.get("available_slots", [])}
    assert slot_1000.id in offered_slot_ids

    expect(scheduling_page.single_reschedule_patient).to_contain_text(patient.pat_name)
    expect(scheduling_page.single_reschedule_reason).to_contain_text("insufficient_therapists_available")
    expect(scheduling_page.helping_choice_radio).to_be_enabled()
    expect(
        scheduling_page.available_slots_dropdown.locator(f"option[value='{slot_1000.id}']")
    ).to_be_attached()

    # 4. Confirm reschedule with Option A (Helping Therapist in Registered Slot 08:30)
    resched_payload = scheduling_page.confirm_single_reschedule_with_helping()
    assert resched_payload["success"] is True
    assert scheduling_page.last_alert_message is not None

    # Failed table no longer lists the recovered patient
    expect(scheduling_page.failed_body).not_to_contain_text(patient.pat_name)

    # 5. Scheduled Therapies tab shows recovered patient at 8:30 AM with TR-1 & Helping therapist
    scheduling_page.open_scheduled_tab(target_date_iso)
    sched_row = scheduling_page.scheduled_row_for_patient(patient.pat_name)
    expect(sched_row).to_have_count(1)
    expect(sched_row).to_contain_text("8:30 AM")
    expect(sched_row).to_contain_text(room_tr1.room_no)
    expect(sched_row).to_contain_text(th_helping.therapist_name)

    # 6. Verify persisted DB records
    booking.refresh_from_db()
    assert booking.status == "scheduled"
    assert booking.timeslot_id == slot_0830.id
    assert booking.room_id == room_tr1.room_no

    assert BookingAssignment.objects.filter(
        booking=booking,
        therapist__therapist_code=th_helping.therapist_code,
        status="assigned",
    ).exists()
    assert TherapistBooking.objects.filter(
        therapist=th_helping,
        date=target_date,
        time_slot=slot_0830,
        visit=allocation,
        status="BOOKED",
        is_helping_therapist_assignment=True,
    ).exists()
    assert HelpingTherapistAllocationLog.objects.filter(
        helping_therapist=th_helping,
        date=target_date,
    ).exists()

    assert not e2e_page._e2e_page_errors, f"Uncaught page errors: {e2e_page._e2e_page_errors}"
    assert not e2e_page._e2e_failed_local_responses, (
        f"Unexpected HTTP >= 400 responses: {e2e_page._e2e_failed_local_responses}"
    )
