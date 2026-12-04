"""
Tests for VIP preferred therapist priority, non-VIP preemption/rescheduling,
and strict fallback rules:
1. Only when a preferred therapist is genuinely unavailable (e.g., leave,
   approved treatment omission, or assigned to another VIP) may we fall back
   to another therapist.
2. Otherwise, the preferred therapist must go to the VIP patient.
3. If the preferred therapist (or fallback therapist needed by VIP) is booked/locked
   for another non-VIP patient at that slot, the therapist goes to the VIP and
   the other patient is rescheduled with an available other therapist — and must
   NOT steal the therapist back during Pass 2 of bulk_allocate_for_date.
"""
from datetime import date, time, timedelta
import pytest

from authentication.models import CustomUser
from masters.models import (
    SlotMaster,
    TherapistGrade,
    TherapistMaster,
    TherapistTreatmentOmission,
    TherapyMaster,
)
from Patient.models import RoomName, Therapist, TherapistBooking, TreatmentRoom
from Sheduling.models import (
    Booking,
    BookingAssignment,
    DoctorPatientPreferenceAllowance,
    PatientSnapshot,
    TherapyAllocation,
)
from Sheduling.preferred_therapist_service import save_preferred_therapist_roster
from final_allocation import bulk_allocate_for_date


@pytest.fixture
def vip_preempt_env(db):
    grade_sr, _ = TherapistGrade.objects.get_or_create(
        name="Senior Therapist", defaults={"display_order": 2, "is_active": True}
    )
    grade_tr, _ = TherapistGrade.objects.get_or_create(
        name="Trainee Therapist", defaults={"display_order": 4, "is_active": True}
    )
    slot, _ = SlotMaster.objects.get_or_create(
        slot_number=1,
        defaults={
            "slot_time": time(10, 0),
            "slot_name": "Slot 1: 10:00 AM",
            "is_active": True,
        },
    )
    room_name_1, _ = RoomName.objects.get_or_create(name="TR-3")
    room_1, _ = TreatmentRoom.objects.get_or_create(
        room_no="TR-3",
        defaults={"room_name": room_name_1, "is_wheelchair_accessible": True, "is_active": True},
    )
    room_name_2, _ = RoomName.objects.get_or_create(name="TR-4")
    room_2, _ = TreatmentRoom.objects.get_or_create(
        room_no="TR-4",
        defaults={"room_name": room_name_2, "is_wheelchair_accessible": True, "is_active": True},
    )

    doc_user, _ = CustomUser.objects.get_or_create(
        username="dr_vip_test",
        defaults={"first_name": "Test", "last_name": "Doctor", "role": "doctor"},
    )

    therapy_2_med, _ = TherapyMaster.objects.get_or_create(
        therapy_code="TH_MED_2",
        defaults={
            "therapy_name": "Medium Duo Therapy",
            "therapy_category": "Medium",
            "therapy_duration": "45",
            "bathing_required": "Yes",
            "treatment_room_required": "Yes",
            "no_of_senior_therapist": 2,
            "total_no_of_therapist": 2,
            "is_active": True,
        },
    )
    therapy_3_hard, _ = TherapyMaster.objects.get_or_create(
        therapy_code="TH_HARD_3",
        defaults={
            "therapy_name": "Hard Trio Therapy",
            "therapy_category": "Hard",
            "therapy_duration": "60",
            "bathing_required": "Yes",
            "treatment_room_required": "Yes",
            "no_of_senior_therapist": 2,
            "no_of_trainee_therapist": 1,
            "total_no_of_therapist": 3,
            "is_active": True,
        },
    )
    therapy_1_med, _ = TherapyMaster.objects.get_or_create(
        therapy_code="TH_MED_1",
        defaults={
            "therapy_name": "Medium Solo Therapy",
            "therapy_category": "Medium",
            "therapy_duration": "45",
            "bathing_required": "Yes",
            "treatment_room_required": "Yes",
            "no_of_senior_therapist": 1,
            "total_no_of_therapist": 1,
            "is_active": True,
        },
    )

    t_pref_primary = TherapistMaster.objects.create(
        therapist_code="THP_PREF_1",
        therapist_name="Preferred Primary",
        therapist_gender="Female",
        therapist_grade=grade_sr,
        is_bathing_therapist=True,
        is_active=True,
    )
    t_pref_sec = TherapistMaster.objects.create(
        therapist_code="THP_PREF_2",
        therapist_name="Preferred Secondary",
        therapist_gender="Female",
        therapist_grade=grade_sr,
        is_bathing_therapist=True,
        is_active=True,
    )
    t_other_1 = TherapistMaster.objects.create(
        therapist_code="THP_OTH_1",
        therapist_name="Other One",
        therapist_gender="Female",
        therapist_grade=grade_sr,
        is_bathing_therapist=True,
        is_active=True,
    )
    t_other_2 = TherapistMaster.objects.create(
        therapist_code="THP_OTH_2",
        therapist_name="Other Two",
        therapist_gender="Female",
        therapist_grade=grade_tr,
        is_bathing_therapist=True,
        is_active=True,
    )
    t_other_3 = TherapistMaster.objects.create(
        therapist_code="THP_OTH_3",
        therapist_name="Other Three",
        therapist_gender="Female",
        therapist_grade=grade_sr,
        is_bathing_therapist=True,
        is_active=True,
    )

    return {
        "slot": slot,
        "room_1": room_1,
        "room_2": room_2,
        "doc_user": doc_user,
        "therapy_2_med": therapy_2_med,
        "therapy_3_hard": therapy_3_hard,
        "therapy_1_med": therapy_1_med,
        "t_pref_primary": t_pref_primary,
        "t_pref_sec": t_pref_sec,
        "t_other_1": t_other_1,
        "t_other_2": t_other_2,
        "t_other_3": t_other_3,
    }


def _setup_vip_with_roster(env, pat_reg_no, therapy, target_date, roster_codes, primary_code, secondary_code, room):
    pat = PatientSnapshot.objects.create(
        pat_reg_no=pat_reg_no,
        pat_name=f"VIP {pat_reg_no}",
        pat_sex="Female",
        pat_age=55,
        is_vip=True,
        pat_room_no="NR-10",
    )
    alloc = TherapyAllocation.objects.create(
        patient=pat,
        therapy_name=therapy.therapy_name,
        therapy_code=therapy.therapy_code,
        timeslot=env["slot"],
        room=room,
        from_date=target_date,
        to_date=target_date,
        days=1,
        is_vip=True,
        allocated_by=env["doc_user"],
    )
    bk = Booking.objects.create(
        allocation=alloc,
        date=target_date,
        timeslot=env["slot"],
        room=room,
        status="draft",
        is_vip=True,
    )
    DoctorPatientPreferenceAllowance.objects.create(
        doctor=env["doc_user"],
        patient_reg_no=pat.pat_reg_no,
        year=target_date.year,
        month=target_date.month,
        is_active=True,
    )
    save_preferred_therapist_roster(
        patient_reg_no=pat.pat_reg_no,
        therapist_codes=roster_codes,
        primary_bathing_code=primary_code,
        secondary_bathing_code=secondary_code,
        configured_by=env["doc_user"],
    )
    return pat, alloc, bk


@pytest.mark.django_db
def test_preferred_therapist_preempts_non_vip_and_reschedules_other_patient(vip_preempt_env):
    """
    If a preferred therapist is already booked for another (non-VIP) treatment
    at the same slot while another therapist is available, the preferred therapist
    must go to the VIP patient (not fall back to the other therapist for VIP),
    and the non-VIP patient must be rescheduled onto an available other therapist.
    """
    env = vip_preempt_env
    slot = env["slot"]
    target_date = date.today() + timedelta(days=1)

    t_prim = env["t_pref_primary"]
    t_sec = env["t_pref_sec"]

    # Non-VIP patient already scheduled at this slot holding t_prim
    other_pat = PatientSnapshot.objects.create(
        pat_reg_no="NONVIP_HOLD_PREF",
        pat_name="Other Patient",
        pat_sex="Female",
        pat_age=40,
        is_vip=False,
        pat_room_no="101",
    )
    other_alloc = TherapyAllocation.objects.create(
        patient=other_pat,
        therapy_name=env["therapy_1_med"].therapy_name,
        therapy_code=env["therapy_1_med"].therapy_code,
        timeslot=slot,
        room=env["room_1"],
        from_date=target_date,
        to_date=target_date,
        days=1,
        is_vip=False,
    )
    other_bk = Booking.objects.create(
        allocation=other_alloc,
        date=target_date,
        timeslot=slot,
        room=env["room_1"],
        status="scheduled",
        is_vip=False,
    )
    TherapistBooking.objects.create(
        therapist=t_prim,
        date=target_date,
        time_slot=slot,
        therapy_name=env["therapy_1_med"].therapy_name,
        patient_id=other_pat.id,
        visit=other_alloc,
        is_bathing=True,
        status="BOOKED",
    )
    th_prim_patient, _ = Therapist.objects.get_or_create(therapist_code=t_prim.therapist_code)
    BookingAssignment.objects.create(
        booking=other_bk,
        therapist=th_prim_patient,
        status="assigned",
        booking_date=target_date,
        booking_timeslot=slot,
    )

    # VIP patient prefers [t_prim, t_sec]
    _, vip_alloc, vip_bk = _setup_vip_with_roster(
        env,
        "VIP_PREF_GOES_VIP",
        env["therapy_2_med"],
        target_date,
        [t_prim.therapist_code, t_sec.therapist_code],
        t_prim.therapist_code,
        t_sec.therapist_code,
        env["room_2"],
    )

    bulk_allocate_for_date(target_date.strftime("%Y-%m-%d"))

    vip_bk.refresh_from_db()
    other_bk.refresh_from_db()
    assert vip_bk.status == "scheduled", f"VIP failed: {vip_bk.failure_reason}"
    assert other_bk.status == "scheduled", f"Other failed: {other_bk.failure_reason}"

    vip_tbs = TherapistBooking.objects.filter(visit=vip_alloc, date=target_date, status="BOOKED")
    vip_codes = {tb.therapist.therapist_code for tb in vip_tbs}
    assert vip_codes == {t_prim.therapist_code, t_sec.therapist_code}
    bathing_tb = vip_tbs.get(is_bathing=True)
    assert bathing_tb.therapist.therapist_code == t_prim.therapist_code

    vip_bas = BookingAssignment.objects.filter(booking=vip_bk)
    assert {ba.therapist.therapist_code for ba in vip_bas} == {t_prim.therapist_code, t_sec.therapist_code}

    # Non-VIP patient must have been rescheduled onto another available therapist
    other_tbs = TherapistBooking.objects.filter(visit=other_alloc, date=target_date, status="BOOKED")
    other_codes = {tb.therapist.therapist_code for tb in other_tbs}
    assert len(other_codes) == 1
    assert t_prim.therapist_code not in other_codes
    assert other_codes.issubset({
        env["t_other_1"].therapist_code,
        env["t_other_2"].therapist_code,
        env["t_other_3"].therapist_code,
    })


@pytest.mark.django_db
def test_draft_non_vip_does_not_steal_back_vip_displaced_therapist_in_bulk_pass2(vip_preempt_env):
    """
    When both VIP and Non-VIP bookings are 'draft' in bulk_allocate_for_date:
    - VIP needs 3 therapists on Hard therapy; t_pref_primary omitted Hard treatments
      (genuinely unavailable), so VIP uses t_pref_sec (bathing) + 2 fallback therapists.
    - Non-VIP had yesterday's continuity with t_other_1, so Pass 1 locks t_other_1 for Non-VIP.
    - Pass 2 processes VIP first and displaces t_other_1 for VIP.
    - Pass 2 then processes Non-VIP: Non-VIP MUST NOT steal t_other_1 back from VIP;
      Non-VIP must be rescheduled onto another available therapist (e.g. t_other_3),
      and VIP must keep all 3 TherapistBooking and BookingAssignment records.
    """
    env = vip_preempt_env
    slot = env["slot"]
    yesterday = date.today()
    target_date = date.today() + timedelta(days=1)

    t_prim = env["t_pref_primary"]
    t_sec = env["t_pref_sec"]
    t_oth1 = env["t_other_1"]

    # t_prim omitted the Hard Trio therapy
    TherapistTreatmentOmission.objects.create(
        therapist=t_prim,
        treatment=env["therapy_3_hard"],
        reason="Cannot perform hard treatment",
        status="approved",
        is_active=True,
    )

    # Non-VIP patient had continuity with t_oth1 yesterday
    non_vip_pat = PatientSnapshot.objects.create(
        pat_reg_no="NONVIP_DRAFT_CONT",
        pat_name="Non-VIP Draft Continuity",
        pat_sex="Female",
        pat_age=42,
        is_vip=False,
        pat_room_no="NR-10",
    )
    non_vip_alloc = TherapyAllocation.objects.create(
        patient=non_vip_pat,
        therapy_name=env["therapy_1_med"].therapy_name,
        therapy_code=env["therapy_1_med"].therapy_code,
        timeslot=slot,
        room=env["room_1"],
        from_date=yesterday,
        to_date=target_date,
        days=2,
        is_vip=False,
    )
    # Yesterday's booking gives non-VIP Pass-1 continuity on t_oth1
    TherapistBooking.objects.create(
        therapist=t_oth1,
        date=yesterday,
        time_slot=slot,
        therapy_name=env["therapy_1_med"].therapy_name,
        patient_id=non_vip_pat.id,
        visit=non_vip_alloc,
        is_bathing=True,
        status="BOOKED",
    )
    non_vip_bk = Booking.objects.create(
        allocation=non_vip_alloc,
        date=target_date,
        timeslot=slot,
        room=env["room_1"],
        status="draft",
        is_vip=False,
    )

    # VIP patient (draft) with preferred roster [t_prim, t_sec]
    _, vip_alloc, vip_bk = _setup_vip_with_roster(
        env,
        "VIP_NO_STEALBACK",
        env["therapy_3_hard"],
        target_date,
        [t_prim.therapist_code, t_sec.therapist_code],
        t_prim.therapist_code,
        t_sec.therapist_code,
        env["room_2"],
    )

    bulk_allocate_for_date(target_date.strftime("%Y-%m-%d"))

    vip_bk.refresh_from_db()
    non_vip_bk.refresh_from_db()
    assert vip_bk.status == "scheduled", f"VIP failed: {vip_bk.failure_reason}"
    assert non_vip_bk.status == "scheduled", f"Non-VIP failed: {non_vip_bk.failure_reason}"

    vip_tbs = TherapistBooking.objects.filter(visit=vip_alloc, date=target_date, status="BOOKED")
    vip_bas = BookingAssignment.objects.filter(booking=vip_bk)
    assert vip_tbs.count() == 3, f"VIP must keep all 3 TherapistBookings, got {vip_tbs.count()}"
    assert vip_bas.count() == 3, f"VIP must keep all 3 BookingAssignments, got {vip_bas.count()}"
    assert t_sec.therapist_code in {tb.therapist.therapist_code for tb in vip_tbs}
    assert t_prim.therapist_code not in {tb.therapist.therapist_code for tb in vip_tbs}

    # Non-VIP must be assigned a valid non-overlapping therapist
    non_vip_tbs = TherapistBooking.objects.filter(visit=non_vip_alloc, date=target_date, status="BOOKED")
    non_vip_bas = BookingAssignment.objects.filter(booking=non_vip_bk)
    assert non_vip_tbs.count() == 1
    assert non_vip_bas.count() == 1

    vip_codes = {ba.therapist.therapist_code for ba in vip_bas}
    non_vip_codes = {ba.therapist.therapist_code for ba in non_vip_bas}
    assert vip_codes.isdisjoint(non_vip_codes), (
        f"VIP and Non-VIP must not overlap or steal assignments: vip={vip_codes}, non_vip={non_vip_codes}"
    )


@pytest.mark.django_db
def test_wheelchair_non_vip_draft_holding_preferred_therapist_is_preempted_for_vip(vip_preempt_env):
    """
    Even if a non-VIP draft booking sorts earlier in bulk_allocate_for_date
    (e.g. Wheelchair category priority) and holds VIP's preferred primary therapist
    from yesterday's continuity, the preferred therapist must end up with the VIP
    patient and the non-VIP patient must be rescheduled to another available therapist.
    """
    env = vip_preempt_env
    slot = env["slot"]
    yesterday = date.today()
    target_date = date.today() + timedelta(days=1)

    t_prim = env["t_pref_primary"]
    t_sec = env["t_pref_sec"]

    # Non-VIP Wheelchair patient with yesterday's continuity on t_prim
    wc_pat = PatientSnapshot.objects.create(
        pat_reg_no="NONVIP_WC_CONT",
        pat_name="Wheelchair Non-VIP",
        pat_sex="Female",
        pat_age=65,
        is_vip=False,
        pat_room_no="NR-10",
    )
    wc_alloc = TherapyAllocation.objects.create(
        patient=wc_pat,
        therapy_name=env["therapy_1_med"].therapy_name,
        therapy_code=env["therapy_1_med"].therapy_code,
        timeslot=slot,
        room=env["room_1"],
        from_date=yesterday,
        to_date=target_date,
        days=2,
        is_vip=False,
        is_wheelchair=True,
    )
    TherapistBooking.objects.create(
        therapist=t_prim,
        date=yesterday,
        time_slot=slot,
        therapy_name=env["therapy_1_med"].therapy_name,
        patient_id=wc_pat.id,
        visit=wc_alloc,
        is_bathing=True,
        status="BOOKED",
    )
    wc_bk = Booking.objects.create(
        allocation=wc_alloc,
        date=target_date,
        timeslot=slot,
        room=env["room_1"],
        status="draft",
        is_vip=False,
        is_wheelchair=True,
    )

    # Normal VIP patient preferring [t_prim, t_sec]
    _, vip_alloc, vip_bk = _setup_vip_with_roster(
        env,
        "VIP_OVER_WC_NONVIP",
        env["therapy_2_med"],
        target_date,
        [t_prim.therapist_code, t_sec.therapist_code],
        t_prim.therapist_code,
        t_sec.therapist_code,
        env["room_2"],
    )

    bulk_allocate_for_date(target_date.strftime("%Y-%m-%d"))

    vip_bk.refresh_from_db()
    wc_bk.refresh_from_db()
    assert vip_bk.status == "scheduled", f"VIP failed: {vip_bk.failure_reason}"
    assert wc_bk.status == "scheduled", f"WC failed: {wc_bk.failure_reason}"

    vip_tbs = TherapistBooking.objects.filter(visit=vip_alloc, date=target_date, status="BOOKED")
    vip_codes = {tb.therapist.therapist_code for tb in vip_tbs}
    assert vip_codes == {t_prim.therapist_code, t_sec.therapist_code}
    assert vip_tbs.get(is_bathing=True).therapist.therapist_code == t_prim.therapist_code

    wc_tbs = TherapistBooking.objects.filter(visit=wc_alloc, date=target_date, status="BOOKED")
    wc_codes = {tb.therapist.therapist_code for tb in wc_tbs}
    assert len(wc_codes) == 1
    assert t_prim.therapist_code not in wc_codes


@pytest.mark.django_db
def test_fallback_to_other_therapist_only_when_preferred_is_unavailable(vip_preempt_env):
    """
    Only when a preferred therapist is genuinely unavailable (e.g., approved omission
    for the treatment) may allocation fall back to another therapist. When preferred
    therapists are available, they must be chosen over other therapists.
    """
    env = vip_preempt_env
    slot = env["slot"]
    target_date = date.today() + timedelta(days=1)

    t_prim = env["t_pref_primary"]
    t_sec = env["t_pref_sec"]

    # Case A: t_prim is available -> VIP gets [t_prim, t_sec], NOT any t_other_*
    vip_pat_a, vip_alloc_a, vip_bk_a = _setup_vip_with_roster(
        env,
        "VIP_PREF_AVAIL",
        env["therapy_2_med"],
        target_date,
        [t_prim.therapist_code, t_sec.therapist_code],
        t_prim.therapist_code,
        t_sec.therapist_code,
        env["room_1"],
    )
    bulk_allocate_for_date(target_date.strftime("%Y-%m-%d"))

    vip_bk_a.refresh_from_db()
    assert vip_bk_a.status == "scheduled", f"VIP Case A failed: {vip_bk_a.failure_reason}"
    codes_a = {
        tb.therapist.therapist_code
        for tb in TherapistBooking.objects.filter(visit=vip_alloc_a, date=target_date, status="BOOKED")
    }
    assert codes_a == {t_prim.therapist_code, t_sec.therapist_code}

    # Case B: next day for same VIP, t_prim has an approved omission for Hard therapy -> falls back to other therapist
    next_date = target_date + timedelta(days=1)
    TherapistTreatmentOmission.objects.create(
        therapist=t_prim,
        treatment=env["therapy_3_hard"],
        reason="Omitted hard treatment",
        status="approved",
        is_active=True,
    )
    vip_alloc_b = TherapyAllocation.objects.create(
        patient=vip_pat_a,
        therapy_name=env["therapy_3_hard"].therapy_name,
        therapy_code=env["therapy_3_hard"].therapy_code,
        timeslot=slot,
        room=env["room_2"],
        from_date=next_date,
        to_date=next_date,
        days=1,
        is_vip=True,
        allocated_by=env["doc_user"],
    )
    vip_bk_b = Booking.objects.create(
        allocation=vip_alloc_b,
        date=next_date,
        timeslot=slot,
        room=env["room_2"],
        status="draft",
        is_vip=True,
    )
    bulk_allocate_for_date(next_date.strftime("%Y-%m-%d"))

    vip_bk_b.refresh_from_db()
    assert vip_bk_b.status == "scheduled", f"VIP Case B failed: {vip_bk_b.failure_reason}"
    tbs_b = TherapistBooking.objects.filter(visit=vip_alloc_b, date=next_date, status="BOOKED")
    codes_b = {tb.therapist.therapist_code for tb in tbs_b}
    assert len(codes_b) == 3
    assert t_prim.therapist_code not in codes_b
    assert t_sec.therapist_code in codes_b
    assert tbs_b.get(is_bathing=True).therapist.therapist_code == t_sec.therapist_code


@pytest.mark.django_db
def test_vip_displacement_replacement_not_double_booked_in_same_allocate_call(vip_preempt_env):
    """
    When VIP needs multiple grades (e.g. Senior + Trainee) and displaces a Senior
    from a non-VIP booking onto a free Trainee replacement during allocate_therapists,
    the cached availability context must refresh so that same Trainee replacement
    is NOT also picked for the VIP booking in the same allocate_therapists call.
    """
    from final_allocation import allocate_therapists, therapist_requirements

    env = vip_preempt_env
    slot = env["slot"]
    target_date = date.today() + timedelta(days=1)

    t_prim = env["t_pref_primary"]  # Senior
    t_sec = env["t_pref_sec"]       # Senior
    t_tr1 = env["t_other_2"]        # Trainee

    grade_tr = TherapistGrade.objects.get(name="Trainee Therapist")
    t_tr2 = TherapistMaster.objects.create(
        therapist_code="THP_OTH_TR2",
        therapist_name="Other Trainee Two",
        therapist_gender="Female",
        therapist_grade=grade_tr,
        is_bathing_therapist=True,
        is_active=True,
    )

    # Occupy all other Senior therapists so displacement of t_prim must pick a Trainee
    for idx, sr_t in enumerate((env["t_other_1"], env["t_other_3"], t_sec), start=1):
        busy_pat = PatientSnapshot.objects.create(
            pat_reg_no=f"BUSY_SR_{idx}",
            pat_name=f"Busy {sr_t.therapist_code}",
            pat_sex="Female",
            pat_age=45,
            is_vip=False,
            pat_room_no="NR-10",
        )
        busy_alloc = TherapyAllocation.objects.create(
            patient=busy_pat,
            therapy_name=env["therapy_1_med"].therapy_name,
            therapy_code=env["therapy_1_med"].therapy_code,
            timeslot=slot,
            room=env["room_1"],
            from_date=target_date,
            to_date=target_date,
            days=1,
            is_vip=False,
        )
        TherapistBooking.objects.create(
            therapist=sr_t,
            date=target_date,
            time_slot=slot,
            therapy_name=env["therapy_1_med"].therapy_name,
            patient_id=busy_pat.id,
            visit=busy_alloc,
            is_bathing=True,
            status="BOOKED",
        )

    # Non-VIP holds t_prim (Senior)
    other_pat = PatientSnapshot.objects.create(
        pat_reg_no="NONVIP_HOLD_SR_PRIM",
        pat_name="Other Holding Senior",
        pat_sex="Female",
        pat_age=40,
        is_vip=False,
        pat_room_no="NR-10",
    )
    other_alloc = TherapyAllocation.objects.create(
        patient=other_pat,
        therapy_name=env["therapy_1_med"].therapy_name,
        therapy_code=env["therapy_1_med"].therapy_code,
        timeslot=slot,
        room=env["room_1"],
        from_date=target_date,
        to_date=target_date,
        days=1,
        is_vip=False,
    )
    other_bk = Booking.objects.create(
        allocation=other_alloc,
        date=target_date,
        timeslot=slot,
        room=env["room_1"],
        status="scheduled",
        is_vip=False,
    )
    TherapistBooking.objects.create(
        therapist=t_prim,
        date=target_date,
        time_slot=slot,
        therapy_name=env["therapy_1_med"].therapy_name,
        patient_id=other_pat.id,
        visit=other_alloc,
        is_bathing=True,
        status="BOOKED",
    )
    th_prim_pt, _ = Therapist.objects.get_or_create(therapist_code=t_prim.therapist_code)
    BookingAssignment.objects.create(
        booking=other_bk,
        therapist=th_prim_pt,
        status="assigned",
        booking_date=target_date,
        booking_timeslot=slot,
    )

    # VIP needs 1 Senior + 1 Trainee; roster has [t_prim, t_sec] (t_sec busy -> t_tr1/t_tr2 free outside roster)
    sr_plus_tr, _ = TherapyMaster.objects.get_or_create(
        therapy_code="TH_SR_TR_2",
        defaults={
            "therapy_name": "Senior Plus Trainee",
            "therapy_category": "Medium",
            "therapy_duration": "45",
            "bathing_required": "Yes",
            "treatment_room_required": "Yes",
            "no_of_senior_therapist": 1,
            "no_of_trainee_therapist": 1,
            "total_no_of_therapist": 2,
            "is_active": True,
        },
    )
    vip_pat, vip_alloc, _ = _setup_vip_with_roster(
        env,
        "VIP_NO_DOUBLE_BOOK",
        sr_plus_tr,
        target_date,
        [t_prim.therapist_code, t_sec.therapist_code],
        t_prim.therapist_code,
        t_sec.therapist_code,
        env["room_2"],
    )

    allocated = allocate_therapists(
        date=target_date,
        time_slot=slot,
        therapy_requirements=therapist_requirements(vip_alloc),
        needs_bathing=True,
        patient_gender="Female",
        patient_id=vip_pat.pat_reg_no,
        patient_age="55",
    )

    other_bk.refresh_from_db()
    assert other_bk.status == "scheduled", f"Other failed: {other_bk.failure_reason}"

    vip_codes = {t.therapist_code for t in allocated}
    other_codes = {
        tb.therapist.therapist_code
        for tb in TherapistBooking.objects.filter(visit=other_alloc, date=target_date, status="BOOKED")
    }
    assert t_prim.therapist_code in vip_codes
    assert len(vip_codes) == 2
    assert len(other_codes) == 1
    assert other_codes.issubset({t_tr1.therapist_code, t_tr2.therapist_code})
    assert vip_codes.isdisjoint(other_codes), f"Replacement therapist double-booked: vip={vip_codes}, other={other_codes}"


@pytest.mark.django_db
def test_pick_bathing_therapist_preserves_roster_order_when_primary_and_secondary_unavailable(vip_preempt_env):
    """
    When both Primary and Secondary bathing therapists are unavailable (e.g. weekly off
    or emergency leave), pick_bathing_therapist_from_roster must preserve the configured
    therapist_codes list order instead of iterating an unordered set.
    """
    from masters.models import EmergencyLeave
    from Sheduling.preferred_therapist_service import get_active_preferred_roster, pick_bathing_therapist_from_roster

    env = vip_preempt_env
    slot = env["slot"]
    target_date = date.today() + timedelta(days=1)

    t_prim = env["t_pref_primary"]
    t_sec = env["t_pref_sec"]
    t_first_fallback = env["t_other_1"]
    t_later_fallback = env["t_other_3"]

    EmergencyLeave.objects.create(
        therapist=t_prim, from_date=target_date, to_date=target_date, leave_type="emergency"
    )
    EmergencyLeave.objects.create(
        therapist=t_sec, from_date=target_date, to_date=target_date, leave_type="emergency"
    )

    pat, _, _ = _setup_vip_with_roster(
        env,
        "VIP_BATH_ORDER",
        env["therapy_2_med"],
        target_date,
        [t_prim.therapist_code, t_first_fallback.therapist_code, t_later_fallback.therapist_code, t_sec.therapist_code],
        t_prim.therapist_code,
        t_sec.therapist_code,
        env["room_1"],
    )
    roster_info = get_active_preferred_roster(pat.pat_reg_no)
    picked, role = pick_bathing_therapist_from_roster(roster_info, target_date, slot)
    assert role == "pool_bathing"
    assert picked == t_first_fallback


@pytest.mark.django_db
def test_partial_pass1_non_vip_draft_booking_completes_all_assignments_after_vip_displacement(vip_preempt_env):
    """
    If a multi-therapist non-VIP 'draft' booking has one of its Pass-1 therapists
    displaced by a VIP during Pass 2, the non-VIP booking must remain 'draft'
    until its own Pass 2 runs and complete with matching BookingAssignment and
    TherapistBooking counts (no partial 1/N BA mismatch).
    """
    env = vip_preempt_env
    slot = env["slot"]
    yesterday = date.today()
    target_date = date.today() + timedelta(days=1)

    t_prim = env["t_pref_primary"]
    t_sec = env["t_pref_sec"]
    t_oth1 = env["t_other_1"]
    t_oth3 = env["t_other_3"]

    # Extra senior therapist so both VIP (2) and Non-VIP (2) can complete without conflict
    grade_sr = TherapistGrade.objects.get(name="Senior Therapist")
    TherapistMaster.objects.create(
        therapist_code="THP_OTH_SR4",
        therapist_name="Other Senior Four",
        therapist_gender="Female",
        therapist_grade=grade_sr,
        is_bathing_therapist=True,
        is_active=True,
    )

    TherapistTreatmentOmission.objects.create(
        therapist=t_prim,
        treatment=env["therapy_3_hard"],
        reason="Cannot perform hard treatment",
        status="approved",
        is_active=True,
    )

    # Non-VIP needs 2 therapists; had continuity with t_oth1 and t_oth3 yesterday
    non_vip_pat = PatientSnapshot.objects.create(
        pat_reg_no="NONVIP_PARTIAL_P1",
        pat_name="Non-VIP Multi Draft",
        pat_sex="Female",
        pat_age=42,
        is_vip=False,
        pat_room_no="NR-10",
    )
    non_vip_alloc = TherapyAllocation.objects.create(
        patient=non_vip_pat,
        therapy_name=env["therapy_2_med"].therapy_name,
        therapy_code=env["therapy_2_med"].therapy_code,
        timeslot=slot,
        room=env["room_1"],
        from_date=yesterday,
        to_date=target_date,
        days=2,
        is_vip=False,
    )
    TherapistBooking.objects.create(
        therapist=t_oth1,
        date=yesterday,
        time_slot=slot,
        therapy_name=env["therapy_2_med"].therapy_name,
        patient_id=non_vip_pat.id,
        visit=non_vip_alloc,
        is_bathing=True,
        status="BOOKED",
    )
    TherapistBooking.objects.create(
        therapist=t_oth3,
        date=yesterday,
        time_slot=slot,
        therapy_name=env["therapy_2_med"].therapy_name,
        patient_id=non_vip_pat.id,
        visit=non_vip_alloc,
        is_bathing=False,
        status="BOOKED",
    )
    non_vip_bk = Booking.objects.create(
        allocation=non_vip_alloc,
        date=target_date,
        timeslot=slot,
        room=env["room_1"],
        status="draft",
        is_vip=False,
    )

    _, vip_alloc, vip_bk = _setup_vip_with_roster(
        env,
        "VIP_OVER_MULTI_DRAFT",
        env["therapy_3_hard"],
        target_date,
        [t_prim.therapist_code, t_sec.therapist_code],
        t_prim.therapist_code,
        t_sec.therapist_code,
        env["room_2"],
    )

    bulk_allocate_for_date(target_date.strftime("%Y-%m-%d"))

    vip_bk.refresh_from_db()
    non_vip_bk.refresh_from_db()
    assert vip_bk.status == "scheduled", f"VIP failed: {vip_bk.failure_reason}"
    assert non_vip_bk.status == "scheduled", f"Non-VIP failed: {non_vip_bk.failure_reason}"

    vip_ba_codes = {ba.therapist.therapist_code for ba in BookingAssignment.objects.filter(booking=vip_bk)}
    vip_tb_codes = {tb.therapist.therapist_code for tb in TherapistBooking.objects.filter(visit=vip_alloc, date=target_date, status="BOOKED")}
    assert len(vip_ba_codes) == 3
    assert vip_ba_codes == vip_tb_codes

    nv_ba_codes = {ba.therapist.therapist_code for ba in BookingAssignment.objects.filter(booking=non_vip_bk)}
    nv_tb_codes = {tb.therapist.therapist_code for tb in TherapistBooking.objects.filter(visit=non_vip_alloc, date=target_date, status="BOOKED")}
    assert len(nv_ba_codes) == 2
    assert nv_ba_codes == nv_tb_codes
    assert vip_ba_codes.isdisjoint(nv_ba_codes)


@pytest.mark.django_db
def test_displaced_non_vip_auto_rescheduled_and_indicated_in_continuity_matrix(vip_preempt_env):
    """
    When a VIP preempts a therapist from an already-scheduled non-VIP booking and no
    replacement therapist is available at that slot, the non-VIP booking must be
    automatically rescheduled to an alternate available slot (NOT marked 'failed' in
    the Rescheduling queue) and the Continuity Matrix must explain why it changed.
    """
    from datetime import time
    import json
    from django.test import RequestFactory
    from Patient.models import RoomName, RoomBooking
    from Sheduling.matrix_views import continuity_matrix_api
    from Sheduling.preferred_therapist_service import displace_non_vip_therapist_for_slot

    env = vip_preempt_env
    slot1 = env["slot"]  # 10:00
    slot2 = SlotMaster.objects.create(slot_number=4, slot_time=time(11, 30), is_active=True)

    yesterday = date.today()
    target_date = date.today() + timedelta(days=1)

    t_prim = env["t_pref_primary"]  # Senior Female
    t_sec = env["t_pref_sec"]       # Senior Female
    t_oth1 = env["t_other_1"]       # Senior Female
    t_oth2 = env["t_other_2"]       # Trainee Female
    t_oth3 = env["t_other_3"]       # Senior Female

    # Non-VIP had t_prim on Day 1 and is already scheduled with t_prim on Day 2 at 08:30
    non_vip_pat = PatientSnapshot.objects.create(
        pat_reg_no="20112026",
        pat_name="POORNIMA.B",
        pat_sex="Female",
        pat_age=35,
        is_vip=False,
        pat_room_no="NR-10",
    )
    non_vip_alloc = TherapyAllocation.objects.create(
        patient=non_vip_pat,
        therapy_name=env["therapy_1_med"].therapy_name,
        therapy_code=env["therapy_1_med"].therapy_code,
        timeslot=slot1,
        room=env["room_1"],
        from_date=yesterday,
        to_date=target_date,
        days=2,
        is_vip=False,
    )
    # Day 1 scheduled baseline for continuity comparison
    bk_day1 = Booking.objects.create(
        allocation=non_vip_alloc, date=yesterday, timeslot=slot1, room=env["room_1"], status="scheduled", is_vip=False
    )
    TherapistBooking.objects.create(
        therapist=t_prim, date=yesterday, time_slot=slot1, therapy_name=env["therapy_1_med"].therapy_name,
        patient_id=non_vip_pat.id, visit=non_vip_alloc, is_bathing=True, status="BOOKED",
    )
    th_prim_obj, _ = Therapist.objects.get_or_create(
        therapist_code=t_prim.therapist_code, defaults={"therapist_name": t_prim.therapist_name}
    )
    BookingAssignment.objects.create(
        booking=bk_day1, therapist=th_prim_obj, status="assigned", booking_date=yesterday, booking_timeslot=slot1
    )

    # Day 2 already scheduled at slot1 with t_prim
    bk_day2 = Booking.objects.create(
        allocation=non_vip_alloc, date=target_date, timeslot=slot1, room=env["room_1"], status="scheduled", is_vip=False
    )
    TherapistBooking.objects.create(
        therapist=t_prim, date=target_date, time_slot=slot1, therapy_name=env["therapy_1_med"].therapy_name,
        patient_id=non_vip_pat.id, visit=non_vip_alloc, is_bathing=True, status="BOOKED",
    )
    RoomBooking.objects.create(
        room=env["room_1"], date=target_date, time_slot=slot1, therapy_name=env["therapy_1_med"].therapy_name,
        patient_id=non_vip_pat.id, visit=bk_day2, therapy=non_vip_alloc, status="BOOKED",
    )
    BookingAssignment.objects.create(
        booking=bk_day2, therapist=th_prim_obj, status="assigned", booking_date=target_date, booking_timeslot=slot1
    )

    # Block all other active female therapists at slot1 (08:30) so no same-slot replacement exists at slot1,
    # while leaving t_oth1 free at slot2 (10:00) for auto-rescheduling!
    for idx, busy_t in enumerate((t_sec, t_oth1, t_oth2, t_oth3), start=1):
        bp = PatientSnapshot.objects.create(
            pat_reg_no=f"BUSY_S1_{idx}", pat_name=f"Busy S1 {idx}", pat_sex="Female", pat_age=40, is_vip=False, pat_room_no="NR-10"
        )
        ba = TherapyAllocation.objects.create(
            patient=bp, therapy_name=env["therapy_1_med"].therapy_name, therapy_code=env["therapy_1_med"].therapy_code,
            timeslot=slot1, room=env["room_2"], from_date=target_date, to_date=target_date, days=1,
        )
        TherapistBooking.objects.create(
            therapist=busy_t, date=target_date, time_slot=slot1, therapy_name=env["therapy_1_med"].therapy_name,
            patient_id=bp.id, visit=ba, is_bathing=True, status="BOOKED",
        )

    # Also occupy t_prim with another VIP at slot2 (11:30) so auto-reschedule to slot2
    # must pick another available therapist (e.g. t_oth1), demonstrating Continuity Matrix explanation
    other_vip_s2 = PatientSnapshot.objects.create(
        pat_reg_no="VIP_BUSY_S2", pat_name="Busy VIP S2", pat_sex="Female", pat_age=50, is_vip=True, pat_room_no="CT-9"
    )
    other_vip_s2_alloc = TherapyAllocation.objects.create(
        patient=other_vip_s2, therapy_name=env["therapy_1_med"].therapy_name, therapy_code=env["therapy_1_med"].therapy_code,
        timeslot=slot2, room=env["room_2"], from_date=target_date, to_date=target_date, days=1, is_vip=True,
    )
    TherapistBooking.objects.create(
        therapist=t_prim, date=target_date, time_slot=slot2, therapy_name=env["therapy_1_med"].therapy_name,
        patient_id=other_vip_s2.id, visit=other_vip_s2_alloc, is_bathing=True, status="BOOKED",
    )

    # VIP needs t_prim at slot1
    vip_pat, vip_alloc, vip_bk = _setup_vip_with_roster(
        env,
        "126112025",
        env["therapy_1_med"],
        target_date,
        [t_prim.therapist_code, t_sec.therapist_code],
        t_prim.therapist_code,
        t_sec.therapist_code,
        env["room_2"],
    )

    # Trigger displacement
    freed = displace_non_vip_therapist_for_slot(t_prim, target_date, slot1, vip_patient=vip_pat)
    assert freed is True

    # Assign t_prim to VIP at slot1
    TherapistBooking.objects.create(
        therapist=t_prim, date=target_date, time_slot=slot1, therapy_name=env["therapy_1_med"].therapy_name,
        patient_id=vip_pat.id, visit=vip_alloc, is_bathing=True, status="BOOKED",
    )
    BookingAssignment.objects.create(
        booking=vip_bk, therapist=th_prim_obj, status="assigned", booking_date=target_date, booking_timeslot=slot1
    )
    vip_bk.status = "scheduled"
    vip_bk.save(update_fields=["status"])

    # Non-VIP must be auto-rescheduled to slot2 (10:00) and scheduled, NOT marked 'failed' for Rescheduling UI
    bk_day2.refresh_from_db()
    assert bk_day2.status == "scheduled", f"Expected auto-rescheduled 'scheduled', got {bk_day2.status} ({bk_day2.failure_reason})"
    assert bk_day2.failure_reason == ""
    assert bk_day2.timeslot_id == slot2.id
    assert not Booking.objects.filter(id=bk_day2.id, status="failed").exists()

    nv_assignments = BookingAssignment.objects.filter(booking=bk_day2, status="assigned")
    assert nv_assignments.count() == 1
    assert nv_assignments.first().therapist.therapist_code != t_prim.therapist_code

    # Continuity Matrix must show VIP Preemption / Auto-Rescheduled reason (not Red algorithm_mismatch)
    rf = RequestFactory()
    req = rf.get(f"/sheduling/scheduling/api/continuity-matrix/?from_date={yesterday.isoformat()}&to_date={target_date.isoformat()}")
    view_func = getattr(continuity_matrix_api, "__wrapped__", continuity_matrix_api)
    res = view_func(req)
    assert res.status_code == 200
    data = json.loads(res.content)
    poornima_rows = [r for r in data["rows"] if r["patient"]["reg_no"] == "20112026"]
    assert len(poornima_rows) == 1
    day2_cell = poornima_rows[0]["cells"][target_date.isoformat()]
    assert "VIP Preemption" in (day2_cell.get("change_reason") or "")
    t_entry = day2_cell["therapists"][0]
    assert t_entry["status"] == "purple"
    assert t_entry["sub_reason_code"] == "vip_preemption_rescheduled"
    assert "Auto-Rescheduled" in t_entry["sub_reason_title"]
    assert "VIP" in t_entry["sub_reason_notes"]


@pytest.mark.django_db
def test_strict_therapist_count_blocks_partial_or_zero_therapist_scheduled_status(vip_preempt_env):
    """
    If a treatment requires N therapists (e.g. 3) and fewer than N (e.g. 0 or 2)
    are assigned, it must NEVER be marked 'scheduled' or shown on the therapist schedule.
    """
    from allocation_engine.core.primitives.booking_persistence import (
        finalize_complete_bookings_for_date,
        get_booking_therapist_satisfaction,
    )
    from Sheduling.views import _has_required_therapists_for_display
    from reshedule import expand_therapies_for_visit, therapist_requirements

    env = vip_preempt_env
    slot = env["slot"]
    target_date = date.today() + timedelta(days=1)

    # Leave ONLY 2 active therapists total (therapy_3_hard strictly requires 3)
    TherapistMaster.objects.exclude(
        therapist_code__in=[env["t_pref_primary"].therapist_code, env["t_pref_sec"].therapist_code]
    ).update(is_active=False)

    pat = PatientSnapshot.objects.create(
        pat_reg_no="STRICT_3T_PAT",
        pat_name="Strict Three Therapist Patient",
        pat_sex="Female",
        pat_age=40,
        is_vip=False,
        pat_room_no="NR-10",
    )
    alloc = TherapyAllocation.objects.create(
        patient=pat,
        therapy_name=env["therapy_3_hard"].therapy_name,
        therapy_code=env["therapy_3_hard"].therapy_code,
        timeslot=slot,
        room=env["room_1"],
        from_date=target_date,
        to_date=target_date,
        days=1,
    )
    bk = Booking.objects.create(
        allocation=alloc,
        date=target_date,
        timeslot=slot,
        room=env["room_1"],
        status="draft",
    )

    # 1. Bulk schedule must NOT mark it scheduled with < 3 therapists
    bulk_allocate_for_date(target_date.strftime("%Y-%m-%d"))
    bk.refresh_from_db()
    assert bk.status == "failed"
    assert TherapistBooking.objects.filter(visit=alloc, date=target_date, status="BOOKED").count() == 0
    assert BookingAssignment.objects.filter(booking=bk, status="assigned").count() == 0

    # 2. Rescheduler must ALSO fail cleanly instead of scheduling with 0 or 2 therapists
    expand_therapies_for_visit(alloc.id, target_date, create_bookings=True)
    bk.refresh_from_db()
    assert bk.status == "failed"

    # 3. Even if a stale booking was forced into status='scheduled' with 0 therapists (or 2/3 therapists),
    # satisfaction check & display check reject it and finalize_complete_bookings_for_date fixes it to 'failed'.
    bk.status = "scheduled"
    bk.save(update_fields=["status"])
    req = therapist_requirements(alloc)
    assert req.get("total") == 3
    assert not _has_required_therapists_for_display(bk, req)
    satisfied, req_cnt, act_cnt = get_booking_therapist_satisfaction(bk)
    assert not satisfied
    assert req_cnt == 3
    assert act_cnt == 0

    finalize_complete_bookings_for_date(alloc, target_date, include_failed=True)
    bk.refresh_from_db()
    assert bk.status == "failed"


@pytest.mark.django_db
def test_vip_displacement_never_leaves_scheduled_booking_with_partial_therapists(vip_preempt_env):
    """
    If a non-VIP scheduled booking requiring 3 therapists (currently 3/3) has 1 therapist
    displaced by VIP and no replacement is available, displace_non_vip_therapist_for_slot
    must NEVER leave it in 'scheduled' status with 2/3 therapists — it must auto-reschedule
    or fail cleanly with 0 partial assignments.
    """
    from Sheduling.preferred_therapist_service import displace_non_vip_therapist_for_slot

    env = vip_preempt_env
    slot = env["slot"]
    target_date = date.today() + timedelta(days=1)

    t1 = env["t_pref_primary"]
    t2 = env["t_other_1"]
    t3 = env["t_other_2"]
    # Disable t_pref_sec and t_other_3 so no 3rd replacement therapist exists when VIP takes t1
    env["t_pref_sec"].is_active = False
    env["t_pref_sec"].save(update_fields=["is_active"])
    env["t_other_3"].is_active = False
    env["t_other_3"].save(update_fields=["is_active"])

    th1, _ = Therapist.objects.get_or_create(therapist_code=t1.therapist_code, defaults={"therapist_name": t1.therapist_name})
    th2, _ = Therapist.objects.get_or_create(therapist_code=t2.therapist_code, defaults={"therapist_name": t2.therapist_name})
    th3, _ = Therapist.objects.get_or_create(therapist_code=t3.therapist_code, defaults={"therapist_name": t3.therapist_name})

    # Active 3-therapist non-VIP booking (3/3 satisfied)
    pat = PatientSnapshot.objects.create(
        pat_reg_no="ACTIVE_3T_DISP", pat_name="Active Three Therapist", pat_sex="Female", pat_age=50, pat_room_no="NR-10"
    )
    alloc = TherapyAllocation.objects.create(
        patient=pat, therapy_name=env["therapy_3_hard"].therapy_name,
        therapy_code=env["therapy_3_hard"].therapy_code, timeslot=slot,
        room=env["room_1"], from_date=target_date, to_date=target_date, days=1,
    )
    bk = Booking.objects.create(
        allocation=alloc, date=target_date, timeslot=slot, room=env["room_1"], status="scheduled"
    )
    for t_m, th_p, is_b in [(t1, th1, True), (t2, th2, False), (t3, th3, False)]:
        TherapistBooking.objects.create(
            therapist=t_m, date=target_date, time_slot=slot,
            therapy_name=env["therapy_3_hard"].therapy_name, patient_id=pat.id, visit=alloc,
            is_bathing=is_b, status="BOOKED",
        )
        BookingAssignment.objects.create(
            booking=bk, therapist=th_p, status="assigned", booking_date=target_date, booking_timeslot=slot
        )

    # Displace t1: only t2 and t3 remain (2/3), so it must NOT stay 'scheduled' with 2 therapists
    freed = displace_non_vip_therapist_for_slot(t1, target_date, slot)
    assert freed is True
    bk.refresh_from_db()
    assert bk.status == "failed"
    assert BookingAssignment.objects.filter(booking=bk, status="assigned").count() == 0
    assert TherapistBooking.objects.filter(visit=alloc, date=target_date, status="BOOKED").count() == 0
    assert not TherapistBooking.objects.filter(therapist=t1, date=target_date, time_slot=slot, status="BOOKED").exists()



