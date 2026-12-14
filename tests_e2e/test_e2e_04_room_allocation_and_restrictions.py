"""
Phase 3 Playwright E2E Tests — Treatment Room Allocation & Restrictions.

Stage A scenarios:
- R1: Eligible room allocation, occupancy protection (no double-booking), staying-room
      restriction, and room exhaustion failure verified across Scheduling & Room Availability UIs.

Stage B scenarios:
- R2: Room reuse after valid cancellation (authenticated browser context cancel -> Room
      Availability verification -> Single Reschedule recovery into freed room).
- R3: Wheelchair room accessibility restriction and exhaustion failure.
- R4: Strict Dhara & Pizhichil room preservation across days and conflict failure when
      original room is occupied by another active scheduled booking.
"""

import json

import pytest
from playwright.sync_api import expect

from Patient.models import RoomBooking
from Sheduling.models import BookingAssignment
from tests_e2e.fixtures.phase3_data import (
    seed_r1_room_occupancy_and_exhaustion,
    seed_r2_room_cancellation_and_reuse,
    seed_r3_wheelchair_room_restriction,
    seed_r4_dhara_strict_room_preservation,
)
from tests_e2e.fixtures.scheduling_data import seed_scheduling_admin_user
from tests_e2e.pages.login_page import LoginPage
from tests_e2e.pages.room_availability_page import RoomAvailabilityPage
from tests_e2e.pages.scheduling_page import SchedulingPage


def _login_as_admin(e2e_page, live_server):
    user, password = seed_scheduling_admin_user()
    login_page = LoginPage(e2e_page, live_server.url)
    login_page.open()
    login_page.login_and_expect_profile_redirect(user.username, password)
    return user


@pytest.mark.e2e
@pytest.mark.django_db(transaction=True)
def test_e2e_r1_room_allocation_occupancy_protection_and_failure_display(e2e_page, live_server):
    """
    R1: Verify room allocation, occupancy protection, staying-room restriction, and failure UI:
    - 3 concurrent IP patients (`DS-1`, `DS-2`, `DS-3`) compete for 2 mapped rooms (`TR-1`, `TR-2`)
      while an unmapped room (`TR-15`) remains free.
    - 2 patients receive distinct rooms (`TR-1` and `TR-2`); no room is double-booked.
    - 3rd patient is NOT given unmapped `TR-15` and fails into `#failed-body` with `no_room_available`.
    - `/sheduling/room-availability/` reflects `TR-1` & `TR-2` as OCCUPIED and `TR-15` as available.
    """
    seeded = seed_r1_room_occupancy_and_exhaustion()
    target_date = seeded["target_date"]
    target_date_iso = target_date.isoformat()
    slot = seeded["slot"]
    room_tr1 = seeded["room_tr1"]
    room_tr2 = seeded["room_tr2"]
    room_tr15 = seeded["room_tr15"]
    bookings = seeded["bookings"]

    _login_as_admin(e2e_page, live_server)

    # 1. Run Final Schedule for 3 concurrent draft bookings
    scheduling_page = SchedulingPage(e2e_page, live_server.url)
    scheduling_page.open()
    scheduling_page.select_draft_date(target_date_iso)

    conflict_payload = scheduling_page.check_conflicts()
    assert conflict_payload.get("has_conflicts") is True
    final_payload = scheduling_page.run_final_schedule()
    assert final_payload["stats"]["total_processed"] == 3
    assert final_payload["stats"]["successful"] == 2
    assert final_payload["stats"]["failed"] == 1
    assert scheduling_page.last_alert_message and "2 successful, 1 failed" in scheduling_page.last_alert_message

    # 2. Refresh bookings and separate scheduled vs failed
    for bk in bookings:
        bk.refresh_from_db()

    scheduled_bookings = [bk for bk in bookings if bk.status == "scheduled"]
    failed_bookings = [bk for bk in bookings if bk.status == "failed"]
    assert len(scheduled_bookings) == 2
    assert len(failed_bookings) == 1

    assigned_rooms = {bk.room_id for bk in scheduled_bookings}
    assert assigned_rooms == {room_tr1.room_no, room_tr2.room_no}, (
        f"Expected distinct rooms TR-1 & TR-2, got {assigned_rooms}"
    )

    failed_bk = failed_bookings[0]
    assert failed_bk.room_id is None
    assert "no_room_available" in (failed_bk.failure_reason or "")

    # 3. Verify Scheduled Therapies tab shows both scheduled patients with distinct rooms
    scheduling_page.open_scheduled_tab(target_date_iso)
    for sb in scheduled_bookings:
        row = scheduling_page.scheduled_row_for_patient(sb.allocation.patient.pat_name)
        expect(row).to_have_count(1)
        expect(row).to_contain_text(sb.room_id)
    expect(scheduling_page.therapist_scheduled_body).not_to_contain_text(
        failed_bk.allocation.patient.pat_name
    )

    # 4. Verify Failed tab displays the 3rd patient with `no_room_available` failure reason
    scheduling_page.open_failed_tab(target_date_iso)
    failed_row = scheduling_page.failed_row_for_patient(failed_bk.allocation.patient.pat_name)
    expect(failed_row).to_have_count(1)
    expect(failed_row.locator(".status-badge.status-failed")).to_contain_text("no_room_available")

    # 5. Verify Room Availability Dashboard reflects occupancy accurately
    room_avail_page = RoomAvailabilityPage(e2e_page, live_server.url)
    room_avail_page.open()

    occupied_data = room_avail_page.check_occupied_rooms(target_date_iso, "08:30")
    occupied_nos = {r["room_no"] for r in occupied_data["occupied_rooms"]}
    assert occupied_nos == {room_tr1.room_no, room_tr2.room_no}
    expect(room_avail_page.occupied_rooms_box).to_contain_text(room_tr1.room_no)
    expect(room_avail_page.occupied_rooms_box).to_contain_text(room_tr2.room_no)
    expect(room_avail_page.occupied_rooms_box).to_contain_text("OCCUPIED")

    avail_data = room_avail_page.check_available_rooms(target_date_iso, "08:30")
    avail_nos = {r["room_no"] for r in avail_data["rooms"]}
    assert avail_nos == {room_tr15.room_no}
    avail_room_names = room_avail_page.available_rooms_box.locator(".room-name")
    expect(avail_room_names).to_have_count(1)
    expect(avail_room_names).to_have_text([room_tr15.room_no])

    # 6. Verify RoomBooking DB constraints (exactly 2 BOOKED rows, 0 for TR-15)
    booked_rbs = RoomBooking.objects.filter(date=target_date, time_slot=slot, status="BOOKED")
    assert booked_rbs.count() == 2
    assert set(booked_rbs.values_list("room_id", flat=True)) == {room_tr1.room_no, room_tr2.room_no}
    assert not RoomBooking.objects.filter(room=room_tr15, date=target_date, status="BOOKED").exists()

    assert not e2e_page._e2e_page_errors, f"Uncaught page errors: {e2e_page._e2e_page_errors}"
    assert not e2e_page._e2e_failed_local_responses, (
        f"Unexpected HTTP >= 400 responses: {e2e_page._e2e_failed_local_responses}"
    )


@pytest.mark.e2e
@pytest.mark.django_db(transaction=True)
def test_e2e_r2_room_reusable_after_valid_cancellation_and_reschedule(e2e_page, live_server):
    """
    R2: Verify a room becomes reusable after valid cancellation:
    - 2 patients compete for sole room `TR-1` at `08:30` -> Patient 1 holds `TR-1`, Patient 2 fails.
    - Cancel Patient 1 via authenticated browser session `POST /sheduling/therapy-entry/?action=cancel_therapy`.
    - Verify `/sheduling/room-availability/` flips `TR-1` from Occupied to Available.
    - Reschedule Patient 2 via `#failed` tab -> `#singleRescheduleModal` -> `08:30 AM` and
      verify Patient 2 receives `TR-1` in `#therapist-scheduled-body` and DB.
    """
    seeded = seed_r2_room_cancellation_and_reuse()
    target_date = seeded["target_date"]
    target_date_iso = target_date.isoformat()
    slot_0830 = seeded["slot_0830"]
    room_tr1 = seeded["room_tr1"]
    bookings = seeded["bookings"]

    _login_as_admin(e2e_page, live_server)

    # 1. Run Final Schedule -> 1 patient gets TR-1, 1 patient fails with no_room_available
    scheduling_page = SchedulingPage(e2e_page, live_server.url)
    scheduling_page.open()
    scheduling_page.select_draft_date(target_date_iso)

    conflict_payload = scheduling_page.check_conflicts()
    assert conflict_payload.get("has_conflicts") is True
    final_payload = scheduling_page.run_final_schedule()
    assert final_payload["stats"]["total_processed"] == 2
    assert final_payload["stats"]["successful"] == 1
    assert final_payload["stats"]["failed"] == 1

    for bk in bookings:
        bk.refresh_from_db()
    scheduled_bk = next(bk for bk in bookings if bk.status == "scheduled")
    failed_bk = next(bk for bk in bookings if bk.status == "failed")
    assert scheduled_bk.room_id == room_tr1.room_no
    assert "no_room_available" in (failed_bk.failure_reason or "")

    # 2. Verify TR-1 is occupied on Room Availability page
    room_avail_page = RoomAvailabilityPage(e2e_page, live_server.url)
    room_avail_page.open()
    occ_before = room_avail_page.check_occupied_rooms(target_date_iso, "08:30")
    assert {r["room_no"] for r in occ_before["occupied_rooms"]} == {room_tr1.room_no}
    avail_before = room_avail_page.check_available_rooms(target_date_iso, "08:30")
    assert avail_before["total_count"] == 0

    # 3. Cancel the scheduled patient's booking via the authenticated browser context
    cancel_resp = e2e_page.request.post(
        f"{live_server.url}/sheduling/therapy-entry/?action=cancel_therapy",
        data=json.dumps(
            {
                "allocation_id": scheduled_bk.allocation_id,
                "cancel_from": target_date_iso,
                "cancel_to": target_date_iso,
                "reason": "E2E valid cancellation freeing TR-1",
            }
        ),
        headers={"Content-Type": "application/json"},
    )
    assert cancel_resp.status == 200, f"cancel_therapy failed: {cancel_resp.status} {cancel_resp.text()}"
    assert cancel_resp.json().get("status") == "ok"

    scheduled_bk.refresh_from_db()
    assert scheduled_bk.status == "cancelled"
    assert scheduled_bk.room_id is None
    assert not RoomBooking.objects.filter(
        room=room_tr1, date=target_date, time_slot=slot_0830, status="BOOKED"
    ).exists()
    assert RoomBooking.objects.filter(
        room=room_tr1, date=target_date, time_slot=slot_0830, visit=scheduled_bk, status="CANCELLED"
    ).exists()
    assert not BookingAssignment.objects.filter(booking=scheduled_bk, status="assigned").exists()

    # 4. Verify TR-1 is now Available (and no longer Occupied) in Room Availability UI
    avail_after = room_avail_page.check_available_rooms(target_date_iso, "08:30")
    assert {r["room_no"] for r in avail_after["rooms"]} == {room_tr1.room_no}
    expect(room_avail_page.available_rooms_box.locator(".room-name")).to_have_text([room_tr1.room_no])

    occ_after = room_avail_page.check_occupied_rooms(target_date_iso, "08:30")
    assert occ_after["total_count"] == 0

    # 5. Reschedule waiting failed patient into the newly freed 08:30 slot via browser modal
    scheduling_page.open()
    scheduling_page.open_failed_tab(target_date_iso)
    failed_patient_name = failed_bk.allocation.patient.pat_name
    expect(scheduling_page.failed_row_for_patient(failed_patient_name)).to_have_count(1)

    options_data = scheduling_page.open_single_reschedule_modal(failed_bk.allocation_id)
    assert options_data["success"] is True
    offered_slot_ids = {s["slot_id"] for s in options_data.get("available_slots", [])}
    assert slot_0830.id in offered_slot_ids

    scheduling_page.confirm_single_reschedule_with_slot(slot_0830.id)

    # 6. Verify rescheduled patient now occupies TR-1 in Scheduled Therapies UI and DB
    scheduling_page.open_scheduled_tab(target_date_iso)
    sched_row = scheduling_page.scheduled_row_for_patient(failed_patient_name)
    expect(sched_row).to_have_count(1)
    expect(sched_row).to_contain_text(room_tr1.room_no)
    expect(sched_row).to_contain_text("8:30 AM")

    failed_bk.refresh_from_db()
    assert failed_bk.status == "scheduled"
    assert failed_bk.room_id == room_tr1.room_no
    assert failed_bk.timeslot_id == slot_0830.id
    assert RoomBooking.objects.filter(
        room=room_tr1, date=target_date, time_slot=slot_0830, visit=failed_bk, status="BOOKED"
    ).count() == 1

    assert not e2e_page._e2e_page_errors, f"Uncaught page errors: {e2e_page._e2e_page_errors}"
    assert not e2e_page._e2e_failed_local_responses, (
        f"Unexpected HTTP >= 400 responses: {e2e_page._e2e_failed_local_responses}"
    )


@pytest.mark.e2e
@pytest.mark.django_db(transaction=True)
def test_e2e_r3_wheelchair_room_restriction_and_exhaustion_failure(e2e_page, live_server):
    """
    R3: Verify wheelchair room accessibility restrictions:
    - Non-accessible `TR-1` is skipped even when free.
    - 1st wheelchair patient is allocated strictly to accessible `TR-2`.
    - 2nd concurrent wheelchair patient fails into `#failed-body` with
      `no_room_available: No wheelchair accessible treatment room available`.
    """
    seeded = seed_r3_wheelchair_room_restriction()
    target_date = seeded["target_date"]
    target_date_iso = target_date.isoformat()
    slot_0830 = seeded["slot_0830"]
    room_non_wc = seeded["room_non_wc"]
    room_wc = seeded["room_wc"]
    bookings = seeded["bookings"]

    _login_as_admin(e2e_page, live_server)

    scheduling_page = SchedulingPage(e2e_page, live_server.url)
    scheduling_page.open()
    scheduling_page.select_draft_date(target_date_iso)

    conflict_payload = scheduling_page.check_conflicts()
    assert conflict_payload.get("has_conflicts") is True
    final_payload = scheduling_page.run_final_schedule()
    assert final_payload["stats"]["total_processed"] == 2
    assert final_payload["stats"]["successful"] == 1
    assert final_payload["stats"]["failed"] == 1

    for bk in bookings:
        bk.refresh_from_db()

    scheduled_bk = next(bk for bk in bookings if bk.status == "scheduled")
    failed_bk = next(bk for bk in bookings if bk.status == "failed")

    assert scheduled_bk.room_id == room_wc.room_no
    assert failed_bk.room_id is None
    assert "No wheelchair accessible treatment room available" in (failed_bk.failure_reason or "")

    # Scheduled tab shows 1st wheelchair patient in accessible TR-2
    scheduling_page.open_scheduled_tab(target_date_iso)
    sched_row = scheduling_page.scheduled_row_for_patient(scheduled_bk.allocation.patient.pat_name)
    expect(sched_row).to_have_count(1)
    expect(sched_row).to_contain_text(room_wc.room_no)
    expect(scheduling_page.therapist_scheduled_body).not_to_contain_text(
        failed_bk.allocation.patient.pat_name
    )

    # Failed tab shows 2nd wheelchair patient with wheelchair accessibility reason
    scheduling_page.open_failed_tab(target_date_iso)
    failed_row = scheduling_page.failed_row_for_patient(failed_bk.allocation.patient.pat_name)
    expect(failed_row).to_have_count(1)
    expect(failed_row.locator(".status-badge.status-failed")).to_contain_text(
        "No wheelchair accessible treatment room available"
    )

    # DB proves non-accessible TR-1 remained strictly unbooked
    assert RoomBooking.objects.filter(
        room=room_wc, date=target_date, time_slot=slot_0830, status="BOOKED"
    ).count() == 1
    assert not RoomBooking.objects.filter(
        room=room_non_wc, date=target_date, time_slot=slot_0830, status="BOOKED"
    ).exists()

    assert not e2e_page._e2e_page_errors, f"Uncaught page errors: {e2e_page._e2e_page_errors}"
    assert not e2e_page._e2e_failed_local_responses, (
        f"Unexpected HTTP >= 400 responses: {e2e_page._e2e_failed_local_responses}"
    )


@pytest.mark.e2e
@pytest.mark.django_db(transaction=True)
def test_e2e_r4_strict_room_preservation_across_days_and_conflict_failure(e2e_page, live_server):
    """
    R4: Verify strict Dhara & Pizhichil room preservation across 3 days:
    - Day 1: Patient DP is assigned `TR-1`.
    - Day 2: Patient DP preserves `TR-1`.
    - Day 3: `TR-1` is genuinely occupied by another active scheduled booking (`blocker_patient`),
      while `TR-2` and a therapist remain free. Patient DP must NOT move to `TR-2` and must
      fail into `#failed-body` with room unavailability referencing `TR-1`.
    """
    seeded = seed_r4_dhara_strict_room_preservation()
    day1_iso = seeded["day1"].isoformat()
    day2_iso = seeded["day2"].isoformat()
    day3 = seeded["day3"]
    day3_iso = day3.isoformat()
    room_tr1 = seeded["room_tr1"]
    room_tr2 = seeded["room_tr2"]
    patient_dp = seeded["patient_dp"]
    bk_d1 = seeded["bk_d1"]
    bk_d2 = seeded["bk_d2"]
    bk_d3 = seeded["bk_d3"]
    blocker_patient = seeded["blocker_patient"]

    _login_as_admin(e2e_page, live_server)

    scheduling_page = SchedulingPage(e2e_page, live_server.url)
    scheduling_page.open()

    # 1. Day 1: allocates TR-1
    scheduling_page.select_draft_date(day1_iso)
    d1_payload = scheduling_page.run_final_schedule()
    assert d1_payload["stats"]["successful"] == 1
    assert d1_payload["stats"]["failed"] == 0

    scheduling_page.open_scheduled_tab(day1_iso)
    expect(scheduling_page.scheduled_row_for_patient(patient_dp.pat_name)).to_contain_text(
        room_tr1.room_no
    )

    # 2. Day 2: preserves TR-1
    scheduling_page.select_draft_date(day2_iso)
    d2_payload = scheduling_page.run_final_schedule()
    assert d2_payload["stats"]["successful"] == 1
    assert d2_payload["stats"]["failed"] == 0

    scheduling_page.open_scheduled_tab(day2_iso)
    expect(scheduling_page.scheduled_row_for_patient(patient_dp.pat_name)).to_contain_text(
        room_tr1.room_no
    )

    # 3. Day 3: TR-1 is occupied by blocker_patient -> strict failure (must NOT switch to free TR-2)
    scheduling_page.select_draft_date(day3_iso)
    d3_payload = scheduling_page.run_final_schedule(proceed_on_conflict=True)
    assert d3_payload["stats"]["total_processed"] == 1
    assert d3_payload["stats"]["successful"] == 0
    assert d3_payload["stats"]["failed"] == 1

    # Scheduled tab on Day 3 shows blocker_patient holding TR-1, and NOT patient_dp
    scheduling_page.open_scheduled_tab(day3_iso)
    blocker_row = scheduling_page.scheduled_row_for_patient(blocker_patient.pat_name)
    expect(blocker_row).to_have_count(1)
    expect(blocker_row).to_contain_text(room_tr1.room_no)
    expect(scheduling_page.therapist_scheduled_body).not_to_contain_text(patient_dp.pat_name)

    # Failed tab on Day 3 shows patient_dp failed due to room unavailability (TR-1 occupied;
    # note: visit_allocator formats staying-room `no_room_available` for IP patients with DS-1)
    scheduling_page.open_failed_tab(day3_iso)
    failed_row = scheduling_page.failed_row_for_patient(patient_dp.pat_name)
    expect(failed_row).to_have_count(1)
    failed_badge = failed_row.locator(".status-badge.status-failed")
    expect(failed_badge).to_contain_text("no_room_available")
    expect(failed_badge).to_contain_text(room_tr1.room_no)

    # 4. Verify persisted DB state across all 3 days
    bk_d1.refresh_from_db()
    bk_d2.refresh_from_db()
    bk_d3.refresh_from_db()

    assert bk_d1.status == "scheduled" and bk_d1.room_id == room_tr1.room_no
    assert bk_d2.status == "scheduled" and bk_d2.room_id == room_tr1.room_no
    assert bk_d3.status == "failed" and bk_d3.room_id is None
    assert "no_room_available" in (bk_d3.failure_reason or "")
    assert room_tr1.room_no in (bk_d3.failure_reason or "")

    # Free TR-2 must NEVER have been assigned to patient_dp on Day 3 (strict room preservation)
    assert not RoomBooking.objects.filter(
        room=room_tr2, date=day3, status="BOOKED"
    ).exists()
    assert RoomBooking.objects.filter(
        room=room_tr1, date=day3, patient_id=blocker_patient.id, status="BOOKED"
    ).count() == 1

    assert not e2e_page._e2e_page_errors, f"Uncaught page errors: {e2e_page._e2e_page_errors}"
    assert not e2e_page._e2e_failed_local_responses, (
        f"Unexpected HTTP >= 400 responses: {e2e_page._e2e_failed_local_responses}"
    )
