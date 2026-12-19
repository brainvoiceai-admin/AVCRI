"""
Tests for:
1. Scheduling priority order:
   VIP -> Preferred Therapist -> Wheelchair -> Dhara Pizhichil -> Normal
   (VIP and Preferred Therapist patients are scheduled BEFORE Wheelchair patients).
   Unpreferred-only rosters do NOT receive Preferred Therapist priority.
2. Strict leave-only fallback for VIP & Preferred Therapist patients:
   - Only when a preferred therapist is genuinely on leave (weekly off, emergency leave,
     deputation, approved treatment omission, or inactive) may scheduling fall back to
     another outside therapist.
   - If a preferred therapist is NOT on leave (e.g., busy with another VIP or another
     preferred-roster patient, or at daily session cap), scheduling MUST NOT silently
     fall back to an outside therapist.
"""
from datetime import date, time, timedelta
import pytest

from authentication.models import CustomUser
from masters.models import (
    EmergencyLeave,
    SlotMaster,
    TherapistGrade,
    TherapistLeaveMaster,
    TherapistMaster,
    TherapyMaster,
)
from Patient.models import RoomName, TherapistBooking, TreatmentRoom
from Sheduling.models import (
    Booking,
    DoctorPatientPreferenceAllowance,
    FinalScheduleRun,
    PatientPreferredTherapistRoster,
    PatientSnapshot,
    TherapyAllocation,
)
from Sheduling.preferred_therapist_service import (
    reassign_patient_upcoming_bookings_with_roster,
    save_preferred_therapist_roster,
)
from allocation_engine.scheduling.draft_conflict_checker import _booking_priority_key
from final_allocation import allocate_therapists, bulk_allocate_for_date


@pytest.fixture
def priority_leave_env(db):
    grade_sr, _ = TherapistGrade.objects.get_or_create(
        name="Senior Therapist", defaults={"display_order": 2, "is_active": True}
    )
    slot, _ = SlotMaster.objects.get_or_create(
        slot_number=1,
        defaults={
            "slot_time": time(9, 0),
            "slot_name": "Slot 1: 09:00 AM",
            "is_active": True,
        },
    )
    rn1, _ = RoomName.objects.get_or_create(name="TR-1")
    room1, _ = TreatmentRoom.objects.get_or_create(
        room_no="TR-1",
        defaults={"room_name": rn1, "is_wheelchair_accessible": True, "is_active": True},
    )
    rn2, _ = RoomName.objects.get_or_create(name="TR-2")
    room2, _ = TreatmentRoom.objects.get_or_create(
        room_no="TR-2",
        defaults={"room_name": rn2, "is_wheelchair_accessible": True, "is_active": True},
    )
    doc_user, _ = CustomUser.objects.get_or_create(
        username="dr_prio_leave",
        defaults={"first_name": "Prio", "last_name": "Doctor", "role": "doctor"},
    )
    therapy_1, _ = TherapyMaster.objects.get_or_create(
        therapy_code="TH_PL_1",
        defaults={
            "therapy_name": "Solo Priority Therapy",
            "therapy_category": "Medium",
            "therapy_duration": "45",
            "bathing_required": "Yes",
            "treatment_room_required": "Yes",
            "no_of_senior_therapist": 1,
            "total_no_of_therapist": 1,
            "is_active": True,
        },
    )
    therapy_2, _ = TherapyMaster.objects.get_or_create(
        therapy_code="TH_PL_2",
        defaults={
            "therapy_name": "Duo Priority Therapy",
            "therapy_category": "Medium",
            "therapy_duration": "45",
            "bathing_required": "Yes",
            "treatment_room_required": "Yes",
            "no_of_senior_therapist": 2,
            "total_no_of_therapist": 2,
            "is_active": True,
        },
    )
    t_pref1 = TherapistMaster.objects.create(
        therapist_code="TH_PL_PREF1",
        therapist_name="Pref Therapist 1",
        therapist_gender="Female",
        therapist_grade=grade_sr,
        is_bathing_therapist=True,
        is_active=True,
    )
    t_pref2 = TherapistMaster.objects.create(
        therapist_code="TH_PL_PREF2",
        therapist_name="Pref Therapist 2",
        therapist_gender="Female",
        therapist_grade=grade_sr,
        is_bathing_therapist=True,
        is_active=True,
    )
    t_other = TherapistMaster.objects.create(
        therapist_code="TH_PL_OTHER",
        therapist_name="Other Therapist",
        therapist_gender="Female",
        therapist_grade=grade_sr,
        is_bathing_therapist=True,
        is_active=True,
    )
    return {
        "slot": slot,
        "room1": room1,
        "room2": room2,
        "doc_user": doc_user,
        "therapy_1": therapy_1,
        "therapy_2": therapy_2,
        "t_pref1": t_pref1,
        "t_pref2": t_pref2,
        "t_other": t_other,
    }


@pytest.mark.django_db
def test_vip_and_preferred_scheduled_before_wheelchair(priority_leave_env):
    """
    When VIP, Preferred-Therapist, and Wheelchair patients compete for scarce
    wheelchair-accessible rooms (2 rooms) at the same slot:
    - VIP (1st) and Preferred-Therapist (2nd) must be scheduled first and win the 2 rooms.
    - Wheelchair patient (3rd) is processed after VIP and Preferred-Therapist.
    """
    env = priority_leave_env
    slot = env["slot"]
    target_date = date.today() + timedelta(days=2)

    # Extra therapist so therapists aren't the bottleneck — rooms (only 2) are the bottleneck
    grade_sr = TherapistGrade.objects.get(name="Senior Therapist")
    TherapistMaster.objects.create(
        therapist_code="TH_PL_EXTRA",
        therapist_name="Extra Therapist",
        therapist_gender="Female",
        therapist_grade=grade_sr,
        is_bathing_therapist=True,
        is_active=True,
    )

    # 1. Create Wheelchair patient FIRST in DB (should still run AFTER VIP and Preferred)
    wc_pat = PatientSnapshot.objects.create(
        pat_reg_no="WC_AFTER_VIP_PREF",
        pat_name="Wheelchair Patient",
        pat_sex="Female",
        pat_age=70,
        is_vip=False,
        is_wheelchair=True,
        pat_room_no="DS-1",
    )
    wc_alloc = TherapyAllocation.objects.create(
        patient=wc_pat,
        therapy_name=env["therapy_1"].therapy_name,
        therapy_code=env["therapy_1"].therapy_code,
        timeslot=slot,
        from_date=target_date,
        to_date=target_date,
        days=1,
        is_vip=False,
        is_wheelchair=True,
        allocated_by=env["doc_user"],
    )
    wc_bk = Booking.objects.create(
        allocation=wc_alloc,
        date=target_date,
        timeslot=slot,
        status="draft",
        is_vip=False,
        is_wheelchair=True,
    )

    # 2. Preferred-Therapist patient (non-VIP, non-wheelchair)
    pref_pat = PatientSnapshot.objects.create(
        pat_reg_no="PREF_BEFORE_WC",
        pat_name="Preferred Patient",
        pat_sex="Female",
        pat_age=45,
        is_vip=False,
        is_wheelchair=False,
        pat_room_no="DS-2",
    )
    DoctorPatientPreferenceAllowance.objects.create(
        doctor=env["doc_user"],
        patient_reg_no=pref_pat.pat_reg_no,
        year=target_date.year,
        month=target_date.month,
        is_active=True,
    )
    PatientPreferredTherapistRoster.objects.create(
        patient_reg_no=pref_pat.pat_reg_no,
        patient_name=pref_pat.pat_name,
        therapist_codes=[env["t_pref2"].therapist_code],
        primary_bathing_code=env["t_pref2"].therapist_code,
        configured_by=env["doc_user"],
        is_active=True,
    )
    pref_alloc = TherapyAllocation.objects.create(
        patient=pref_pat,
        therapy_name=env["therapy_1"].therapy_name,
        therapy_code=env["therapy_1"].therapy_code,
        timeslot=slot,
        from_date=target_date,
        to_date=target_date,
        days=1,
        is_vip=False,
        is_wheelchair=False,
        allocated_by=env["doc_user"],
    )
    pref_bk = Booking.objects.create(
        allocation=pref_alloc,
        date=target_date,
        timeslot=slot,
        status="draft",
        is_vip=False,
    )

    # 3. VIP patient (non-wheelchair) created LAST in DB
    vip_pat = PatientSnapshot.objects.create(
        pat_reg_no="VIP_FIRST_OVER_WC",
        pat_name="VIP Patient",
        pat_sex="Female",
        pat_age=50,
        is_vip=True,
        is_wheelchair=False,
        pat_room_no="DS-3",
    )
    vip_alloc = TherapyAllocation.objects.create(
        patient=vip_pat,
        therapy_name=env["therapy_1"].therapy_name,
        therapy_code=env["therapy_1"].therapy_code,
        timeslot=slot,
        from_date=target_date,
        to_date=target_date,
        days=1,
        is_vip=True,
        is_wheelchair=False,
        allocated_by=env["doc_user"],
    )
    vip_bk = Booking.objects.create(
        allocation=vip_alloc,
        date=target_date,
        timeslot=slot,
        status="draft",
        is_vip=True,
    )

    bulk_allocate_for_date(target_date.strftime("%Y-%m-%d"))

    vip_bk.refresh_from_db()
    pref_bk.refresh_from_db()
    wc_bk.refresh_from_db()

    assert vip_bk.status == "scheduled", f"VIP should be scheduled first, got {vip_bk.status} ({vip_bk.failure_reason})"
    assert pref_bk.status == "scheduled", f"Preferred patient should be scheduled before Wheelchair, got {pref_bk.status} ({pref_bk.failure_reason})"
    assert wc_bk.status == "failed", "Wheelchair patient should run after VIP and Preferred and fail when only 2 rooms exist"


@pytest.mark.django_db
def test_draft_conflict_priority_key_places_vip_and_preferred_before_wheelchair(priority_leave_env):
    """
    _booking_priority_key must sort VIP -> Preferred -> Wheelchair -> Normal,
    while unpreferred-only rosters do NOT jump ahead of Wheelchair.
    """
    env = priority_leave_env
    slot = env["slot"]
    target_date = date.today() + timedelta(days=2)

    p_vip = PatientSnapshot.objects.create(pat_reg_no="DC_VIP", pat_name="DC VIP", is_vip=True, is_wheelchair=False)
    p_pref = PatientSnapshot.objects.create(pat_reg_no="DC_PREF", pat_name="DC Pref", is_vip=False, is_wheelchair=False)
    p_unpref_only = PatientSnapshot.objects.create(pat_reg_no="DC_UNPREF", pat_name="DC Unpref", is_vip=False, is_wheelchair=False)
    p_wc = PatientSnapshot.objects.create(pat_reg_no="DC_WC", pat_name="DC WC", is_vip=False, is_wheelchair=True)

    DoctorPatientPreferenceAllowance.objects.create(
        doctor=env["doc_user"], patient_reg_no=p_pref.pat_reg_no, year=target_date.year, month=target_date.month, is_active=True
    )
    PatientPreferredTherapistRoster.objects.create(
        patient_reg_no=p_pref.pat_reg_no,
        patient_name=p_pref.pat_name,
        therapist_codes=[env["t_pref1"].therapist_code],
        primary_bathing_code=env["t_pref1"].therapist_code,
        configured_by=env["doc_user"],
        is_active=True,
    )
    al_u = DoctorPatientPreferenceAllowance.objects.create(
        doctor=env["doc_user"], patient_reg_no=p_unpref_only.pat_reg_no, year=target_date.year, month=target_date.month,
        is_active=True, allow_preferred=False, allow_unpreferred=True,
    )
    PatientPreferredTherapistRoster.objects.create(
        patient_reg_no=p_unpref_only.pat_reg_no,
        patient_name=p_unpref_only.pat_name,
        allowance=al_u,
        therapist_codes=[],
        unpreferred_therapist_codes=[env["t_other"].therapist_code],
        is_active=True,
    )

    def _ctx(pat, is_vip=False, is_wc=False):
        alloc = TherapyAllocation.objects.create(
            patient=pat, therapy_name=env["therapy_1"].therapy_name, therapy_code=env["therapy_1"].therapy_code,
            timeslot=slot, from_date=target_date, to_date=target_date, days=1, is_vip=is_vip, is_wheelchair=is_wc,
        )
        bk = Booking.objects.create(allocation=alloc, date=target_date, timeslot=slot, status="draft", is_vip=is_vip, is_wheelchair=is_wc)
        return {"alloc": alloc, "booking": bk, "patient": pat, "is_op": False}

    k_vip = _booking_priority_key(_ctx(p_vip, is_vip=True))
    k_pref = _booking_priority_key(_ctx(p_pref))
    k_wc = _booking_priority_key(_ctx(p_wc, is_wc=True))
    k_unpref = _booking_priority_key(_ctx(p_unpref_only))

    assert k_vip < k_pref < k_wc < k_unpref


@pytest.mark.django_db
def test_non_vip_preferred_does_not_fallback_when_preferred_not_on_leave(priority_leave_env):
    """
    If a non-VIP preferred-therapist patient's preferred therapist is NOT on leave
    (e.g. booked by a VIP at that slot), scheduling MUST NOT fall back to an outside
    available therapist (t_other).
    """
    env = priority_leave_env
    slot = env["slot"]
    target_date = date.today() + timedelta(days=2)

    # VIP holds t_pref1 at slot (so t_pref1 is NOT on leave, just booked)
    vip_hold = PatientSnapshot.objects.create(
        pat_reg_no="VIP_HOLD_PREF1", pat_name="VIP Hold", pat_sex="Female", pat_age=50, is_vip=True, pat_room_no="NR-1"
    )
    vip_alloc = TherapyAllocation.objects.create(
        patient=vip_hold, therapy_name=env["therapy_1"].therapy_name, therapy_code=env["therapy_1"].therapy_code,
        timeslot=slot, room=env["room1"], from_date=target_date, to_date=target_date, days=1, is_vip=True,
    )
    Booking.objects.create(allocation=vip_alloc, date=target_date, timeslot=slot, room=env["room1"], status="scheduled", is_vip=True)
    TherapistBooking.objects.create(
        therapist=env["t_pref1"], date=target_date, time_slot=slot,
        therapy_name=env["therapy_1"].therapy_name, patient_id=vip_hold.id, visit=vip_alloc, is_bathing=True, status="BOOKED",
    )

    # Non-VIP patient with preferred roster [t_pref1, t_pref2] needing 2 therapists
    # t_pref2 is free, t_pref1 is with VIP (NOT on leave), and t_other is completely free.
    pref_pat = PatientSnapshot.objects.create(
        pat_reg_no="PREF_NO_FALLBACK_BUSY", pat_name="Pref Patient", pat_sex="Female", pat_age=42, is_vip=False, pat_room_no="NR-2"
    )
    DoctorPatientPreferenceAllowance.objects.create(
        doctor=env["doc_user"], patient_reg_no=pref_pat.pat_reg_no, year=target_date.year, month=target_date.month, is_active=True
    )
    save_preferred_therapist_roster(
        patient_reg_no=pref_pat.pat_reg_no,
        therapist_codes=[env["t_pref1"].therapist_code, env["t_pref2"].therapist_code],
        primary_bathing_code=env["t_pref1"].therapist_code,
        secondary_bathing_code=env["t_pref2"].therapist_code,
        configured_by=env["doc_user"],
    )
    pref_alloc = TherapyAllocation.objects.create(
        patient=pref_pat, therapy_name=env["therapy_2"].therapy_name, therapy_code=env["therapy_2"].therapy_code,
        timeslot=slot, room=env["room2"], from_date=target_date, to_date=target_date, days=1, is_vip=False, allocated_by=env["doc_user"],
    )
    pref_bk = Booking.objects.create(allocation=pref_alloc, date=target_date, timeslot=slot, room=env["room2"], status="draft", is_vip=False)

    bulk_allocate_for_date(target_date.strftime("%Y-%m-%d"))

    pref_bk.refresh_from_db()
    assert pref_bk.status == "failed", f"Expected failed (no fallback when not on leave), got {pref_bk.status}"
    assert "another VIP" in (pref_bk.failure_reason or "")
    # Must NOT have assigned t_other
    assert TherapistBooking.objects.filter(visit=pref_alloc, date=target_date, status="BOOKED").count() == 0


@pytest.mark.django_db
def test_vip_does_not_fallback_when_preferred_held_by_another_preferred_patient(priority_leave_env):
    """
    If a VIP's preferred therapist is NOT on leave (held at that slot by another
    preferred-roster patient who cannot be displaced), VIP must NOT fall back to t_other.
    """
    env = priority_leave_env
    slot = env["slot"]
    target_date = date.today() + timedelta(days=2)

    # Another preferred-roster patient already scheduled holding t_pref1
    other_pref = PatientSnapshot.objects.create(
        pat_reg_no="OTHER_PREF_HOLD", pat_name="Other Pref", pat_sex="Female", pat_age=40, is_vip=False, pat_room_no="NR-1"
    )
    DoctorPatientPreferenceAllowance.objects.create(
        doctor=env["doc_user"], patient_reg_no=other_pref.pat_reg_no, year=target_date.year, month=target_date.month, is_active=True
    )
    PatientPreferredTherapistRoster.objects.create(
        patient_reg_no=other_pref.pat_reg_no,
        patient_name=other_pref.pat_name,
        therapist_codes=[env["t_pref1"].therapist_code],
        primary_bathing_code=env["t_pref1"].therapist_code,
        configured_by=env["doc_user"],
        is_active=True,
    )
    other_alloc = TherapyAllocation.objects.create(
        patient=other_pref, therapy_name=env["therapy_1"].therapy_name, therapy_code=env["therapy_1"].therapy_code,
        timeslot=slot, room=env["room1"], from_date=target_date, to_date=target_date, days=1,
    )
    Booking.objects.create(allocation=other_alloc, date=target_date, timeslot=slot, room=env["room1"], status="scheduled")
    TherapistBooking.objects.create(
        therapist=env["t_pref1"], date=target_date, time_slot=slot,
        therapy_name=env["therapy_1"].therapy_name, patient_id=other_pref.id, visit=other_alloc, is_bathing=True, status="BOOKED",
    )

    # VIP patient with roster [t_pref1, t_pref2] needing 2 therapists; t_other is free
    vip_pat = PatientSnapshot.objects.create(
        pat_reg_no="VIP_BLOCKED_BY_PREF", pat_name="VIP Blocked", pat_sex="Female", pat_age=55, is_vip=True, pat_room_no="NR-2"
    )
    DoctorPatientPreferenceAllowance.objects.create(
        doctor=env["doc_user"], patient_reg_no=vip_pat.pat_reg_no, year=target_date.year, month=target_date.month, is_active=True
    )
    PatientPreferredTherapistRoster.objects.create(
        patient_reg_no=vip_pat.pat_reg_no,
        patient_name=vip_pat.pat_name,
        therapist_codes=[env["t_pref1"].therapist_code, env["t_pref2"].therapist_code],
        primary_bathing_code=env["t_pref1"].therapist_code,
        secondary_bathing_code=env["t_pref2"].therapist_code,
        configured_by=env["doc_user"],
        is_active=True,
    )
    vip_alloc = TherapyAllocation.objects.create(
        patient=vip_pat, therapy_name=env["therapy_2"].therapy_name, therapy_code=env["therapy_2"].therapy_code,
        timeslot=slot, room=env["room2"], from_date=target_date, to_date=target_date, days=1, is_vip=True, allocated_by=env["doc_user"],
    )
    vip_bk = Booking.objects.create(allocation=vip_alloc, date=target_date, timeslot=slot, room=env["room2"], status="draft", is_vip=True)

    bulk_allocate_for_date(target_date.strftime("%Y-%m-%d"))

    vip_bk.refresh_from_db()
    assert vip_bk.status == "failed", f"Expected VIP to fail without falling back to t_other, got {vip_bk.status}"
    assert "not on leave" in (vip_bk.failure_reason or "")
    assert TherapistBooking.objects.filter(visit=vip_alloc, date=target_date, status="BOOKED").count() == 0


@pytest.mark.django_db
def test_preferred_falls_back_when_therapist_on_emergency_or_weekly_leave(priority_leave_env):
    """
    When a preferred therapist IS on leave (EmergencyLeave or TherapistLeaveMaster),
    BOTH VIP and non-VIP preferred patients CAN fall back to another available therapist.
    """
    env = priority_leave_env
    slot = env["slot"]
    target_date = date.today() + timedelta(days=2)

    # Put t_pref1 on EmergencyLeave
    EmergencyLeave.objects.create(
        therapist=env["t_pref1"],
        from_date=target_date,
        to_date=target_date,
        leave_type="emergency",
    )

    pref_pat = PatientSnapshot.objects.create(
        pat_reg_no="PREF_LEAVE_OK", pat_name="Pref Leave OK", pat_sex="Female", pat_age=45, is_vip=False, pat_room_no="NR-1"
    )
    DoctorPatientPreferenceAllowance.objects.create(
        doctor=env["doc_user"], patient_reg_no=pref_pat.pat_reg_no, year=target_date.year, month=target_date.month, is_active=True
    )
    save_preferred_therapist_roster(
        patient_reg_no=pref_pat.pat_reg_no,
        therapist_codes=[env["t_pref1"].therapist_code, env["t_pref2"].therapist_code],
        primary_bathing_code=env["t_pref1"].therapist_code,
        secondary_bathing_code=env["t_pref2"].therapist_code,
        configured_by=env["doc_user"],
    )
    pref_alloc = TherapyAllocation.objects.create(
        patient=pref_pat, therapy_name=env["therapy_2"].therapy_name, therapy_code=env["therapy_2"].therapy_code,
        timeslot=slot, room=env["room1"], from_date=target_date, to_date=target_date, days=1, is_vip=False, allocated_by=env["doc_user"],
    )
    pref_bk = Booking.objects.create(allocation=pref_alloc, date=target_date, timeslot=slot, room=env["room1"], status="draft", is_vip=False)

    bulk_allocate_for_date(target_date.strftime("%Y-%m-%d"))

    pref_bk.refresh_from_db()
    assert pref_bk.status == "scheduled", f"Expected scheduled via leave fallback, got {pref_bk.status} ({pref_bk.failure_reason})"
    assigned_codes = {
        tb.therapist.therapist_code
        for tb in TherapistBooking.objects.filter(visit=pref_alloc, date=target_date, status="BOOKED")
    }
    assert assigned_codes == {env["t_pref2"].therapist_code, env["t_other"].therapist_code}


@pytest.mark.django_db
def test_non_vip_preferred_session_capped_does_not_fallback_to_outsider(priority_leave_env):
    """
    If a non-VIP preferred patient's preferred therapist has reached 6 sessions on target_date
    (so they are NOT on leave, just capped), allocate_therapists must NOT silently assign t_other.
    """
    env = priority_leave_env
    target_date = date.today() + timedelta(days=3)

    other_slots = [
        SlotMaster.objects.get_or_create(
            slot_number=10 + i,
            defaults={"slot_time": time(8 + i, 0), "slot_name": f"S{10+i}", "is_active": True},
        )[0]
        for i in range(6)
    ]
    for s in other_slots:
        TherapistBooking.objects.create(
            therapist=env["t_pref1"], date=target_date, time_slot=s, status="BOOKED"
        )

    pat = PatientSnapshot.objects.create(
        pat_reg_no="PREF_CAPPED_NO_FB", pat_name="Pref Capped", pat_sex="Female", pat_age=38, is_vip=False
    )
    DoctorPatientPreferenceAllowance.objects.create(
        doctor=env["doc_user"], patient_reg_no=pat.pat_reg_no, year=target_date.year, month=target_date.month, is_active=True
    )
    PatientPreferredTherapistRoster.objects.create(
        patient_reg_no=pat.pat_reg_no,
        patient_name=pat.pat_name,
        therapist_codes=[env["t_pref1"].therapist_code],
        primary_bathing_code=env["t_pref1"].therapist_code,
        configured_by=env["doc_user"],
        is_active=True,
    )

    allocated = allocate_therapists(
        date=target_date,
        time_slot=env["slot"],
        therapy_requirements={"total": 1, "senior": 1},
        needs_bathing=True,
        patient_gender="Female",
        patient_id=pat.pat_reg_no,
    )
    assert allocated == []


@pytest.mark.django_db
def test_reassign_upcoming_bookings_blocks_outside_fallback_when_not_on_leave(priority_leave_env):
    """
    In reassign_patient_upcoming_bookings_with_roster, if a preferred therapist is NOT on leave
    (e.g. booked by VIP at that slot), outside fallback must NOT happen.
    """
    env = priority_leave_env
    slot = env["slot"]
    tomorrow = date.today() + timedelta(days=1)
    FinalScheduleRun.objects.get_or_create(run_date=tomorrow, defaults={"status": "success"})

    # VIP holds t_pref1 at slot
    vip_hold = PatientSnapshot.objects.create(
        pat_reg_no="VIP_REASSIGN_HOLD", pat_name="VIP Hold", pat_sex="Female", pat_age=50, is_vip=True
    )
    vip_alloc = TherapyAllocation.objects.create(
        patient=vip_hold, therapy_name=env["therapy_1"].therapy_name, therapy_code=env["therapy_1"].therapy_code,
        timeslot=slot, room=env["room1"], from_date=tomorrow, to_date=tomorrow, days=1, is_vip=True,
    )
    Booking.objects.create(allocation=vip_alloc, date=tomorrow, timeslot=slot, room=env["room1"], status="scheduled", is_vip=True)
    TherapistBooking.objects.create(
        therapist=env["t_pref1"], date=tomorrow, time_slot=slot,
        therapy_name=env["therapy_1"].therapy_name, patient_id=vip_hold.id, visit=vip_alloc, is_bathing=True, status="BOOKED",
    )

    # Non-VIP preferred patient needing 2 therapists with roster [t_pref1, t_pref2]
    pref_pat = PatientSnapshot.objects.create(
        pat_reg_no="PREF_REASSIGN_BLOCK", pat_name="Pref Reassign", pat_sex="Female", pat_age=42, is_vip=False
    )
    DoctorPatientPreferenceAllowance.objects.create(
        doctor=env["doc_user"], patient_reg_no=pref_pat.pat_reg_no, year=tomorrow.year, month=tomorrow.month, is_active=True
    )
    PatientPreferredTherapistRoster.objects.create(
        patient_reg_no=pref_pat.pat_reg_no,
        patient_name=pref_pat.pat_name,
        therapist_codes=[env["t_pref1"].therapist_code, env["t_pref2"].therapist_code],
        primary_bathing_code=env["t_pref1"].therapist_code,
        secondary_bathing_code=env["t_pref2"].therapist_code,
        configured_by=env["doc_user"],
        is_active=True,
    )
    pref_alloc = TherapyAllocation.objects.create(
        patient=pref_pat, therapy_name=env["therapy_2"].therapy_name, therapy_code=env["therapy_2"].therapy_code,
        timeslot=slot, room=env["room2"], from_date=tomorrow, to_date=tomorrow, days=1, is_vip=False, allocated_by=env["doc_user"],
    )
    pref_bk = Booking.objects.create(allocation=pref_alloc, date=tomorrow, timeslot=slot, room=env["room2"], status="draft", is_vip=False)

    reassign_patient_upcoming_bookings_with_roster(pref_pat.pat_reg_no)

    pref_bk.refresh_from_db()
    assert pref_bk.status == "failed"
    assert TherapistBooking.objects.filter(visit=pref_alloc, date=tomorrow, status="BOOKED").count() == 0
