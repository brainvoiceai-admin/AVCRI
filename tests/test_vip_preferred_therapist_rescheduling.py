import pytest
import json
from datetime import date, timedelta, time
from django.utils import timezone

from masters.models import (
    TherapistMaster, TherapistGrade, SlotMaster, TherapyMaster,
    TherapistLeaveMaster
)
from Patient.models import TherapistBooking, Therapist, TreatmentRoom, RoomName
from Sheduling.models import (
    PatientSnapshot, TherapyAllocation, Booking, BookingAssignment,
    DoctorPatientPreferenceAllowance, PatientPreferredTherapistRoster,
    FinalScheduleRun
)
from authentication.models import CustomUser, Module
from Sheduling.preferred_therapist_service import (
    save_preferred_therapist_roster,
    reassign_patient_upcoming_bookings_with_roster,
    get_active_preferred_roster
)
from final_allocation import bulk_allocate_for_date


@pytest.fixture
def base_setup(db):
    grade, _ = TherapistGrade.objects.get_or_create(
        name="Senior Therapist", defaults={"display_order": 1, "is_active": True}
    )
    slot, _ = SlotMaster.objects.get_or_create(
        slot_number=1,
        defaults={
            "slot_time": time(10, 0),
            "slot_name": "Slot 1 (10:00 - 10:45)",
            "is_active": True
        }
    )
    room_name, _ = RoomName.objects.get_or_create(name="TR-3")
    room, _ = TreatmentRoom.objects.get_or_create(
        room_no="TR-3",
        defaults={"room_name": room_name}
    )
    therapy, _ = TherapyMaster.objects.get_or_create(
        therapy_code="TH001",
        defaults={
            "therapy_name": "Dhanyamala Dhara",
            "therapy_category": "General",
            "therapy_duration": "45",
            "bathing_required": "Yes",
            "treatment_room_required": "Yes",
            "no_of_senior_therapist": 2,
            "total_no_of_therapist": 2,
            "is_active": True
        }
    )

    doc_user, _ = CustomUser.objects.get_or_create(
        username="dr_tara",
        defaults={"first_name": "Tara", "last_name": "Jayasri", "role": "doctor"}
    )

    # Create female therapists
    t1, _ = TherapistMaster.objects.get_or_create(
        therapist_code="THP_ADH",
        defaults={
            "therapist_name": "Adhithya",
            "therapist_gender": "Female",
            "therapist_grade": grade,
            "is_bathing_therapist": True,
            "is_active": True
        }
    )
    t2, _ = TherapistMaster.objects.get_or_create(
        therapist_code="THP_AIS",
        defaults={
            "therapist_name": "Aishwarya",
            "therapist_gender": "Female",
            "therapist_grade": grade,
            "is_bathing_therapist": True,
            "is_active": True
        }
    )
    t3, _ = TherapistMaster.objects.get_or_create(
        therapist_code="THP_AJI",
        defaults={
            "therapist_name": "Ajitha",
            "therapist_gender": "Female",
            "therapist_grade": grade,
            "is_bathing_therapist": False,
            "is_active": True
        }
    )
    t4, _ = TherapistMaster.objects.get_or_create(
        therapist_code="THP_BIN",
        defaults={
            "therapist_name": "Bindu",
            "therapist_gender": "Female",
            "therapist_grade": grade,
            "is_bathing_therapist": True,
            "is_active": True
        }
    )

    return {
        "grade": grade,
        "slot": slot,
        "room": room,
        "therapy": therapy,
        "doc_user": doc_user,
        "therapists": [t1, t2, t3, t4]
    }


@pytest.mark.django_db
def test_vip_patient_scheduled_first_and_gets_preferred_therapists(base_setup):
    """
    VIP patient should be scheduled ahead of non-VIP patient and receive
    their preferred therapists even if both patients compete for the same slot.
    """
    slot = base_setup["slot"]
    room = base_setup["room"]
    therapy = base_setup["therapy"]
    doc_user = base_setup["doc_user"]
    t1, t2, t3, t4 = base_setup["therapists"]

    target_date = date.today() + timedelta(days=1)
    target_date_str = target_date.strftime("%Y-%m-%d")

    # 1. VIP Patient
    vip_pat = PatientSnapshot.objects.create(
        pat_reg_no="229082022",
        pat_name="RAJANI SURESH",
        pat_sex="Female",
        pat_age=55,
        is_vip=True,
        pat_room_no="NR-11"
    )
    vip_alloc = TherapyAllocation.objects.create(
        patient=vip_pat,
        therapy_name=therapy.therapy_name,
        therapy_code=therapy.therapy_code,
        timeslot=slot,
        room=room,
        from_date=target_date,
        to_date=target_date,
        days=1,
        is_vip=True,
        allocated_by=doc_user
    )
    vip_bk = Booking.objects.create(
        allocation=vip_alloc,
        date=target_date,
        timeslot=slot,
        status="draft",
        is_vip=True
    )

    # Configure preferred roster for VIP patient: Adhithya (primary) & Aishwarya (secondary)
    DoctorPatientPreferenceAllowance.objects.create(
        doctor=doc_user,
        patient_reg_no=vip_pat.pat_reg_no,
        year=target_date.year,
        month=target_date.month,
        is_active=True
    )
    save_preferred_therapist_roster(
        patient_reg_no=vip_pat.pat_reg_no,
        therapist_codes=[t1.therapist_code, t2.therapist_code, t3.therapist_code],
        primary_bathing_code=t1.therapist_code,
        secondary_bathing_code=t2.therapist_code,
        configured_by=doc_user
    )

    # 2. Non-VIP Patient competing for same date and slot
    non_vip_pat = PatientSnapshot.objects.create(
        pat_reg_no="10001",
        pat_name="Regular Patient",
        pat_sex="Female",
        pat_age=40,
        is_vip=False,
        pat_room_no="101"
    )
    non_vip_alloc = TherapyAllocation.objects.create(
        patient=non_vip_pat,
        therapy_name=therapy.therapy_name,
        therapy_code=therapy.therapy_code,
        timeslot=slot,
        room=room,
        from_date=target_date,
        to_date=target_date,
        days=1,
        is_vip=False,
        allocated_by=doc_user
    )
    non_vip_bk = Booking.objects.create(
        allocation=non_vip_alloc,
        date=target_date,
        timeslot=slot,
        status="draft",
        is_vip=False
    )

    # Run allocation for target_date
    res = bulk_allocate_for_date(target_date_str)
    assert res.get("success") is True or res.get("successful_count", 0) > 0

    vip_bk.refresh_from_db()
    assert vip_bk.status == "scheduled"

    # Verify VIP patient got their preferred therapists (including primary bathing Adhithya)
    vip_tb = TherapistBooking.objects.filter(visit=vip_alloc, date=target_date, status="BOOKED")
    assigned_codes = {tb.therapist.therapist_code for tb in vip_tb}
    assert t1.therapist_code in assigned_codes, f"Expected primary bathing therapist {t1.therapist_code} to be assigned"
    # Bathing therapist must have is_bathing=True
    bathing_tb = vip_tb.filter(is_bathing=True).first()
    assert bathing_tb is not None
    assert bathing_tb.therapist.therapist_code == t1.therapist_code


@pytest.mark.django_db
def test_auto_reassign_tomorrow_bookings_when_preference_changed(base_setup):
    """
    If tomorrow's schedule has already run with old therapists, updating the preference
    today must automatically reassign tomorrow's booking to the new preferred therapists.
    """
    slot = base_setup["slot"]
    room = base_setup["room"]
    therapy = base_setup["therapy"]
    doc_user = base_setup["doc_user"]
    t1, t2, t3, t4 = base_setup["therapists"]

    tomorrow = date.today() + timedelta(days=1)

    vip_pat = PatientSnapshot.objects.create(
        pat_reg_no="999000111",
        pat_name="VIP PATIENT 2",
        pat_sex="Female",
        pat_age=50,
        is_vip=True,
        pat_room_no="CT-2"
    )
    alloc = TherapyAllocation.objects.create(
        patient=vip_pat,
        therapy_name=therapy.therapy_name,
        therapy_code=therapy.therapy_code,
        timeslot=slot,
        room=room,
        from_date=tomorrow,
        to_date=tomorrow,
        days=1,
        is_vip=True
    )
    booking = Booking.objects.create(
        allocation=alloc,
        date=tomorrow,
        timeslot=slot,
        status="scheduled",
        is_vip=True
    )

    # Initially assigned old therapists (e.g. Bindu t4 and Ajitha t3)
    TherapistBooking.objects.create(
        therapist=t4,
        date=tomorrow,
        time_slot=slot,
        therapy_name=therapy.therapy_name,
        patient_id=vip_pat.id,
        visit=alloc,
        is_bathing=True,
        status="BOOKED"
    )
    TherapistBooking.objects.create(
        therapist=t3,
        date=tomorrow,
        time_slot=slot,
        therapy_name=therapy.therapy_name,
        patient_id=vip_pat.id,
        visit=alloc,
        is_bathing=False,
        status="BOOKED"
    )
    th4, _ = Therapist.objects.get_or_create(therapist_code=t4.therapist_code)
    th3, _ = Therapist.objects.get_or_create(therapist_code=t3.therapist_code)
    BookingAssignment.objects.create(booking=booking, therapist=th4, status="assigned", booking_date=tomorrow, booking_timeslot=slot)
    BookingAssignment.objects.create(booking=booking, therapist=th3, status="assigned", booking_date=tomorrow, booking_timeslot=slot)

    # Now, doctor allows and updates preferences TODAY to Adhithya (t1) & Aishwarya (t2)
    DoctorPatientPreferenceAllowance.objects.create(
        doctor=doc_user,
        patient_reg_no=vip_pat.pat_reg_no,
        year=date.today().year,
        month=date.today().month,
        is_active=True
    )

    # Saving roster triggers automatic reassignment of upcoming bookings!
    save_preferred_therapist_roster(
        patient_reg_no=vip_pat.pat_reg_no,
        therapist_codes=[t1.therapist_code, t2.therapist_code],
        primary_bathing_code=t1.therapist_code,
        secondary_bathing_code=t2.therapist_code,
        configured_by=doc_user
    )

    # Verify that tomorrow's booking was auto-reassigned with t1 (Adhithya) & t2 (Aishwarya)!
    updated_tbs = TherapistBooking.objects.filter(visit=alloc, date=tomorrow, status="BOOKED")
    new_assigned_codes = {tb.therapist.therapist_code for tb in updated_tbs}

    assert t1.therapist_code in new_assigned_codes, f"Expected {t1.therapist_code} in {new_assigned_codes}"
    assert t2.therapist_code in new_assigned_codes, f"Expected {t2.therapist_code} in {new_assigned_codes}"
    assert t4.therapist_code not in new_assigned_codes, f"Old therapist {t4.therapist_code} should have been replaced"

    # Check that BookingAssignment records were also updated
    updated_bas = BookingAssignment.objects.filter(booking=booking, status="assigned")
    ba_codes = {ba.therapist.therapist_code for ba in updated_bas}
    assert t1.therapist_code in ba_codes
    assert t2.therapist_code in ba_codes


@pytest.mark.django_db
def test_displace_non_vip_when_vip_preference_is_updated(base_setup):
    """
    If a non-VIP patient was assigned a therapist that the VIP patient newly prefers,
    the non-VIP patient should be displaced to an alternative available therapist,
    giving the VIP patient their newly preferred therapist.
    """
    slot = base_setup["slot"]
    room = base_setup["room"]
    therapy = base_setup["therapy"]
    doc_user = base_setup["doc_user"]
    t1, t2, t3, t4 = base_setup["therapists"]

    tomorrow = date.today() + timedelta(days=1)

    # 1. Non-VIP patient has booked t1 (Adhithya) at tomorrow's slot
    non_vip_pat = PatientSnapshot.objects.create(
        pat_reg_no="NONVIP123",
        pat_name="Non VIP Patient",
        pat_sex="Female",
        pat_age=30,
        is_vip=False,
        pat_room_no="102"
    )
    non_vip_alloc = TherapyAllocation.objects.create(
        patient=non_vip_pat,
        therapy_name=therapy.therapy_name,
        therapy_code=therapy.therapy_code,
        timeslot=slot,
        room=room,
        from_date=tomorrow,
        to_date=tomorrow,
        days=1,
        is_vip=False
    )
    non_vip_bk = Booking.objects.create(
        allocation=non_vip_alloc,
        date=tomorrow,
        timeslot=slot,
        status="scheduled",
        is_vip=False
    )
    TherapistBooking.objects.create(
        therapist=t1,
        date=tomorrow,
        time_slot=slot,
        therapy_name=therapy.therapy_name,
        patient_id=non_vip_pat.id,
        visit=non_vip_alloc,
        is_bathing=False,
        status="BOOKED"
    )
    th1, _ = Therapist.objects.get_or_create(therapist_code=t1.therapist_code)
    BookingAssignment.objects.create(booking=non_vip_bk, therapist=th1, status="assigned", booking_date=tomorrow, booking_timeslot=slot)

    # 2. VIP patient booking for tomorrow currently has t4 (Bindu)
    vip_pat = PatientSnapshot.objects.create(
        pat_reg_no="VIP777888",
        pat_name="VIP PATIENT 3",
        pat_sex="Female",
        pat_age=52,
        is_vip=True,
        pat_room_no="CT-3"
    )
    vip_alloc = TherapyAllocation.objects.create(
        patient=vip_pat,
        therapy_name=therapy.therapy_name,
        therapy_code=therapy.therapy_code,
        timeslot=slot,
        room=room,
        from_date=tomorrow,
        to_date=tomorrow,
        days=1,
        is_vip=True
    )
    vip_bk = Booking.objects.create(
        allocation=vip_alloc,
        date=tomorrow,
        timeslot=slot,
        status="scheduled",
        is_vip=True
    )
    TherapistBooking.objects.create(
        therapist=t4,
        date=tomorrow,
        time_slot=slot,
        therapy_name=therapy.therapy_name,
        patient_id=vip_pat.id,
        visit=vip_alloc,
        is_bathing=True,
        status="BOOKED"
    )
    th4, _ = Therapist.objects.get_or_create(therapist_code=t4.therapist_code)
    BookingAssignment.objects.create(booking=vip_bk, therapist=th4, status="assigned", booking_date=tomorrow, booking_timeslot=slot)

    # 3. Preference for VIP is updated to Primary Bathing: t1 (Adhithya)
    DoctorPatientPreferenceAllowance.objects.create(
        doctor=doc_user,
        patient_reg_no=vip_pat.pat_reg_no,
        year=date.today().year,
        month=date.today().month,
        is_active=True
    )
    save_preferred_therapist_roster(
        patient_reg_no=vip_pat.pat_reg_no,
        therapist_codes=[t1.therapist_code, t2.therapist_code],
        primary_bathing_code=t1.therapist_code,
        secondary_bathing_code=t2.therapist_code,
        configured_by=doc_user
    )

    # 4. Verify VIP patient now has t1 and preferred roster allocated
    vip_tbs = TherapistBooking.objects.filter(visit=vip_alloc, date=tomorrow, status="BOOKED")
    assert vip_tbs.count() == 2, "VIP therapy requires 2 therapists and should have both allocated"
    vip_codes = [tb.therapist.therapist_code for tb in vip_tbs]
    assert t1.therapist_code in vip_codes, "VIP should now have t1 (Adhithya)"

    # 5. Verify non-VIP patient was displaced to an alternative available therapist (e.g. t2 or t3 or t4)
    non_vip_tbs = TherapistBooking.objects.filter(visit=non_vip_alloc, date=tomorrow, status="BOOKED")
    assert non_vip_tbs.count() == 1
    displaced_assigned = non_vip_tbs.first().therapist.therapist_code
    assert displaced_assigned != t1.therapist_code, "Non-VIP must no longer hold t1"


@pytest.mark.django_db
def test_bulk_allocate_preempts_non_vip_for_vip_preferred_therapist(base_setup):
    """
    When non-VIP patient is already allocated VIP's preferred therapist at tomorrow's slot:
    Running bulk allocation for tomorrow must preempt the preferred therapist from non-VIP,
    assign that preferred therapist to the VIP patient (VIP does not fail),
    and allocate a new available therapist to the non-VIP patient.
    """
    slot = base_setup["slot"]
    room = base_setup["room"]
    therapy = base_setup["therapy"]
    doc_user = base_setup["doc_user"]
    t1, t2, t3, t4 = base_setup["therapists"]

    tomorrow = date.today() + timedelta(days=1)
    tomorrow_str = tomorrow.strftime("%Y-%m-%d")

    # 1. Non-VIP patient is already scheduled with t1 (Adhithya)
    non_vip_pat = PatientSnapshot.objects.create(
        pat_reg_no="NONVIP_EXISTING",
        pat_name="Existing Non-VIP Patient",
        pat_sex="Female",
        pat_age=35,
        is_vip=False,
        pat_room_no="105"
    )
    non_vip_alloc = TherapyAllocation.objects.create(
        patient=non_vip_pat,
        therapy_name=therapy.therapy_name,
        therapy_code=therapy.therapy_code,
        timeslot=slot,
        room=room,
        from_date=tomorrow,
        to_date=tomorrow,
        days=1,
        is_vip=False
    )
    non_vip_bk = Booking.objects.create(
        allocation=non_vip_alloc,
        date=tomorrow,
        timeslot=slot,
        status="scheduled",
        is_vip=False
    )
    # Existing booking holding t1
    TherapistBooking.objects.create(
        therapist=t1,
        date=tomorrow,
        time_slot=slot,
        therapy_name=therapy.therapy_name,
        patient_id=non_vip_pat.id,
        visit=non_vip_alloc,
        is_bathing=False,
        status="BOOKED"
    )
    th1, _ = Therapist.objects.get_or_create(therapist_code=t1.therapist_code)
    BookingAssignment.objects.create(
        booking=non_vip_bk,
        therapist=th1,
        status="assigned",
        booking_date=tomorrow,
        booking_timeslot=slot
    )

    # 2. VIP patient needs t1 (preferred) and t2
    vip_pat = PatientSnapshot.objects.create(
        pat_reg_no="VIP_PREEMPT_PAT",
        pat_name="VIP Preempt Patient",
        pat_sex="Female",
        pat_age=45,
        is_vip=True,
        pat_room_no="NR-12"
    )
    room2_name, _ = RoomName.objects.get_or_create(name="TR-4")
    room2, _ = TreatmentRoom.objects.get_or_create(room_no="TR-4", defaults={"room_name": room2_name})

    vip_alloc = TherapyAllocation.objects.create(
        patient=vip_pat,
        therapy_name=therapy.therapy_name,
        therapy_code=therapy.therapy_code,
        timeslot=slot,
        room=room2,
        from_date=tomorrow,
        to_date=tomorrow,
        days=1,
        is_vip=True,
        allocated_by=doc_user
    )
    vip_bk = Booking.objects.create(
        allocation=vip_alloc,
        date=tomorrow,
        timeslot=slot,
        status="draft",
        is_vip=True
    )

    # Configure preferred roster: t1 is preferred
    DoctorPatientPreferenceAllowance.objects.create(
        doctor=doc_user,
        patient_reg_no=vip_pat.pat_reg_no,
        year=tomorrow.year,
        month=tomorrow.month,
        is_active=True
    )
    save_preferred_therapist_roster(
        patient_reg_no=vip_pat.pat_reg_no,
        therapist_codes=[t1.therapist_code, t2.therapist_code, t3.therapist_code],
        primary_bathing_code=t1.therapist_code,
        secondary_bathing_code=t2.therapist_code,
        configured_by=doc_user
    )

    # 3. Run bulk allocation for tomorrow
    res = bulk_allocate_for_date(tomorrow_str)

    # 4. VIP patient must NOT get failed!
    vip_bk.refresh_from_db()
    assert vip_bk.status == "scheduled", f"VIP booking status should be scheduled, got {vip_bk.status} (reason: {vip_bk.failure_reason})"

    # VIP must receive t1 (preempted from non-VIP)
    vip_tbs = TherapistBooking.objects.filter(visit=vip_alloc, date=tomorrow, status="BOOKED")
    vip_assigned_codes = {tb.therapist.therapist_code for tb in vip_tbs}
    assert t1.therapist_code in vip_assigned_codes, f"VIP should have received preferred therapist {t1.therapist_code}"

    # 5. Non-VIP patient must have received a new therapist
    non_vip_bk.refresh_from_db()
    assert non_vip_bk.status == "scheduled"
    non_vip_tbs = TherapistBooking.objects.filter(visit=non_vip_alloc, date=tomorrow, status="BOOKED")
    non_vip_assigned_codes = {tb.therapist.therapist_code for tb in non_vip_tbs}
    assert t1.therapist_code not in non_vip_assigned_codes, f"Non-VIP should no longer have {t1.therapist_code}"
    assert len(non_vip_assigned_codes) == 1, "Non-VIP should have new replacement therapist"


@pytest.mark.django_db
def test_preemption_when_no_alternative_therapist_marks_non_vip_failed_for_rescheduling(base_setup):
    """
    If non-VIP is holding the VIP's preferred therapist, but NO other therapist is available at that slot:
    The preferred therapist must still be rescheduled to the VIP patient (VIP does not fail),
    and the non-VIP booking must be marked as failed/needs rescheduling with a clear failure reason.
    """
    slot = base_setup["slot"]
    room = base_setup["room"]
    therapy = base_setup["therapy"]
    doc_user = base_setup["doc_user"]
    t1, t2, t3, t4 = base_setup["therapists"]

    # Deactivate t2, t3, t4 so ONLY t1 is available
    TherapistMaster.objects.filter(id__in=[t2.id, t3.id, t4.id]).update(is_active=False)

    tomorrow = date.today() + timedelta(days=1)

    # 1-therapist therapy
    therapy_single, _ = TherapyMaster.objects.get_or_create(
        therapy_code="TH_SINGLE",
        defaults={
            "therapy_name": "Single Therapist Therapy",
            "therapy_category": "General",
            "therapy_duration": "45",
            "bathing_required": "No",
            "treatment_room_required": "Yes",
            "no_of_senior_therapist": 1,
            "total_no_of_therapist": 1,
            "is_active": True
        }
    )

    # 1. Non-VIP patient is currently booked with t1
    non_vip_pat = PatientSnapshot.objects.create(
        pat_reg_no="NONVIP_SOLO",
        pat_name="Non-VIP Solo Patient",
        pat_sex="Female",
        pat_age=28,
        is_vip=False,
        pat_room_no="108"
    )
    non_vip_alloc = TherapyAllocation.objects.create(
        patient=non_vip_pat,
        therapy_name=therapy_single.therapy_name,
        therapy_code=therapy_single.therapy_code,
        timeslot=slot,
        room=room,
        from_date=tomorrow,
        to_date=tomorrow,
        days=1,
        is_vip=False
    )
    non_vip_bk = Booking.objects.create(
        allocation=non_vip_alloc,
        date=tomorrow,
        timeslot=slot,
        status="scheduled",
        is_vip=False
    )
    TherapistBooking.objects.create(
        therapist=t1,
        date=tomorrow,
        time_slot=slot,
        therapy_name=therapy_single.therapy_name,
        patient_id=non_vip_pat.id,
        visit=non_vip_alloc,
        status="BOOKED"
    )
    th1, _ = Therapist.objects.get_or_create(therapist_code=t1.therapist_code)
    BookingAssignment.objects.create(
        booking=non_vip_bk,
        therapist=th1,
        status="assigned",
        booking_date=tomorrow,
        booking_timeslot=slot
    )

    # 2. VIP patient needs t1
    from Sheduling.preferred_therapist_service import displace_non_vip_therapist_for_slot
    # Displace non-VIP holding t1
    freed = displace_non_vip_therapist_for_slot(t1, tomorrow, slot)
    assert freed is True

    # Check non-VIP status: because no alternative was active, non-VIP booking is marked failed for rescheduling
    non_vip_bk.refresh_from_db()
    assert non_vip_bk.status == "failed"
    assert "Displaced: Preferred therapist reassigned to VIP patient" in non_vip_bk.failure_reason

    # Verify t1 is now free from non-VIP
    assert not TherapistBooking.objects.filter(therapist=t1, date=tomorrow, time_slot=slot, status="BOOKED").exists()


@pytest.mark.django_db
def test_vip_patient_never_fails_when_preferred_therapist_on_leave(base_setup):
    """
    If a VIP patient's preferred therapist is on leave, the VIP patient must not get marked as failed;
    they should automatically fall back to another available therapist and be scheduled successfully.
    """
    slot = base_setup["slot"]
    room = base_setup["room"]
    therapy = base_setup["therapy"]
    doc_user = base_setup["doc_user"]
    t1, t2, t3, t4 = base_setup["therapists"]

    tomorrow = date.today() + timedelta(days=1)
    tomorrow_str = tomorrow.strftime("%Y-%m-%d")

    # Put t1 (preferred) on leave tomorrow
    TherapistLeaveMaster.objects.create(
        therapist=t1,
        leave_day=tomorrow.weekday(),
        is_active=True
    )

    # VIP Patient prefers t1
    vip_pat = PatientSnapshot.objects.create(
        pat_reg_no="VIP_LEAVE_FALLBACK",
        pat_name="VIP Leave Fallback Patient",
        pat_sex="Female",
        pat_age=60,
        is_vip=True,
        pat_room_no="NR-11"
    )
    vip_alloc = TherapyAllocation.objects.create(
        patient=vip_pat,
        therapy_name=therapy.therapy_name,
        therapy_code=therapy.therapy_code,
        timeslot=slot,
        room=room,
        from_date=tomorrow,
        to_date=tomorrow,
        days=1,
        is_vip=True,
        allocated_by=doc_user
    )
    vip_bk = Booking.objects.create(
        allocation=vip_alloc,
        date=tomorrow,
        timeslot=slot,
        status="draft",
        is_vip=True
    )

    DoctorPatientPreferenceAllowance.objects.create(
        doctor=doc_user,
        patient_reg_no=vip_pat.pat_reg_no,
        year=tomorrow.year,
        month=tomorrow.month,
        is_active=True
    )
    save_preferred_therapist_roster(
        patient_reg_no=vip_pat.pat_reg_no,
        therapist_codes=[t1.therapist_code, t2.therapist_code, t3.therapist_code],
        primary_bathing_code=t1.therapist_code,
        secondary_bathing_code=t2.therapist_code,
        configured_by=doc_user
    )

    # Run allocation
    bulk_allocate_for_date(tomorrow_str)

    # VIP patient must NOT fail!
    vip_bk.refresh_from_db()
    assert vip_bk.status == "scheduled", f"VIP booking should be scheduled, got {vip_bk.status} (reason: {vip_bk.failure_reason})"
    vip_tbs = TherapistBooking.objects.filter(visit=vip_alloc, date=tomorrow, status="BOOKED")
    assert vip_tbs.count() == 2, "VIP therapy must have allocated required therapists"
    assigned_codes = {tb.therapist.therapist_code for tb in vip_tbs}
    assert t1.therapist_code not in assigned_codes, "t1 was on leave and should not be assigned"
    assert t2.therapist_code in assigned_codes, "Secondary preferred therapist t2 should be assigned"


@pytest.mark.django_db
def test_vip_fails_when_preferred_therapist_assigned_to_another_vip(base_setup):
    """
    If a preferred therapist is already assigned to ANOTHER VIP patient at that slot:
    1. The preferred therapist cannot be displaced from the first VIP patient.
    2. The second VIP patient's treatment MUST get marked as failed (not forced onto random non-preferred therapists).
    3. The failure reason must clearly state that preferred therapist is assigned to another VIP patient.
    """
    slot = base_setup["slot"]
    room = base_setup["room"]
    therapy = base_setup["therapy"]
    doc_user = base_setup["doc_user"]
    t1, t2, t3, t4 = base_setup["therapists"]

    tomorrow = date.today() + timedelta(days=1)
    tomorrow_str = tomorrow.strftime("%Y-%m-%d")

    # 1. VIP 1 is scheduled with t1 & t2 at slot
    vip1_pat = PatientSnapshot.objects.create(
        pat_reg_no="VIP_FIRST",
        pat_name="First VIP Patient",
        pat_sex="Female",
        pat_age=50,
        is_vip=True,
        pat_room_no="101"
    )
    vip1_alloc = TherapyAllocation.objects.create(
        patient=vip1_pat,
        therapy_name=therapy.therapy_name,
        therapy_code=therapy.therapy_code,
        timeslot=slot,
        room=room,
        from_date=tomorrow,
        to_date=tomorrow,
        days=1,
        is_vip=True,
        allocated_by=doc_user
    )
    vip1_bk = Booking.objects.create(
        allocation=vip1_alloc,
        date=tomorrow,
        timeslot=slot,
        room=room,
        status="scheduled",
        is_vip=True
    )
    # Existing bookings for VIP 1
    TherapistBooking.objects.create(
        therapist=t1,
        date=tomorrow,
        time_slot=slot,
        therapy_name=therapy.therapy_name,
        patient_id=vip1_pat.id,
        visit=vip1_alloc,
        is_bathing=True,
        status="BOOKED"
    )
    TherapistBooking.objects.create(
        therapist=t2,
        date=tomorrow,
        time_slot=slot,
        therapy_name=therapy.therapy_name,
        patient_id=vip1_pat.id,
        visit=vip1_alloc,
        is_bathing=False,
        status="BOOKED"
    )

    # 2. VIP 2 wants t1 (and t2) at the SAME slot
    vip2_pat = PatientSnapshot.objects.create(
        pat_reg_no="VIP_SECOND",
        pat_name="Second VIP Patient",
        pat_sex="Female",
        pat_age=40,
        is_vip=True,
        pat_room_no="102"
    )
    room2_name, _ = RoomName.objects.get_or_create(name="TR-4")
    room2, _ = TreatmentRoom.objects.get_or_create(room_no="TR-4", defaults={"room_name": room2_name})

    vip2_alloc = TherapyAllocation.objects.create(
        patient=vip2_pat,
        therapy_name=therapy.therapy_name,
        therapy_code=therapy.therapy_code,
        timeslot=slot,
        room=room2,
        from_date=tomorrow,
        to_date=tomorrow,
        days=1,
        is_vip=True,
        allocated_by=doc_user
    )
    vip2_bk = Booking.objects.create(
        allocation=vip2_alloc,
        date=tomorrow,
        timeslot=slot,
        status="draft",
        is_vip=True
    )

    # Configure VIP 2 roster with t1 and t2 only
    DoctorPatientPreferenceAllowance.objects.create(
        doctor=doc_user,
        patient_reg_no=vip2_pat.pat_reg_no,
        year=tomorrow.year,
        month=tomorrow.month,
        is_active=True
    )
    save_preferred_therapist_roster(
        patient_reg_no=vip2_pat.pat_reg_no,
        therapist_codes=[t1.therapist_code, t2.therapist_code],
        primary_bathing_code=t1.therapist_code,
        secondary_bathing_code=t2.therapist_code,
        configured_by=doc_user
    )

    # 3. Run bulk allocation
    bulk_allocate_for_date(tomorrow_str)

    # VIP 1 must remain scheduled with t1 and t2
    vip1_bk.refresh_from_db()
    assert vip1_bk.status == "scheduled"
    vip1_tbs = TherapistBooking.objects.filter(visit=vip1_alloc, date=tomorrow, status="BOOKED")
    vip1_codes = {tb.therapist.therapist_code for tb in vip1_tbs}
    assert t1.therapist_code in vip1_codes
    assert t2.therapist_code in vip1_codes

    # VIP 2 MUST FAIL because preferred therapist is assigned to another VIP!
    vip2_bk.refresh_from_db()
    assert vip2_bk.status == "failed", f"Expected VIP 2 to fail due to other VIP conflict, but got {vip2_bk.status}"
    assert "another VIP patient" in vip2_bk.failure_reason, f"Unexpected failure reason: {vip2_bk.failure_reason}"


@pytest.mark.django_db
def test_failed_vip_not_hidden_in_reschedule_page_and_can_change_slot(client, base_setup):
    """
    When a VIP patient's treatment fails (e.g. because preferred therapist is with another VIP):
    1. The VIP patient must NOT be hidden in the reschedule page / API.
    2. In reschedule, the user can fetch available slots (/reschedule-options/).
    3. The user can change the time slot (/reschedule-therapy/) to a slot where preferred therapist is free.
    4. The treatment successfully schedules with their respective preferred therapist at the new slot!
    """
    slot = base_setup["slot"]
    room = base_setup["room"]
    therapy = base_setup["therapy"]
    doc_user = base_setup["doc_user"]
    t1, t2, t3, t4 = base_setup["therapists"]

    tomorrow = date.today() + timedelta(days=1)
    tomorrow_str = tomorrow.strftime("%Y-%m-%d")

    # Login client as doc_user / admin
    Module.objects.get_or_create(
        name="therapy_scheduling",
        defaults={"display_name": "Therapy Scheduling", "is_active": True},
    )
    doc_user.role = "super_admin"
    doc_user.is_superuser = True
    doc_user.save()
    client.force_login(doc_user)

    # Create slot 2 (02:30 PM - standard IP slot)
    slot2, _ = SlotMaster.objects.get_or_create(
        slot_number=2,
        defaults={
            "slot_time": time(14, 30),
            "slot_name": "Slot 2 (02:30 PM)",
            "is_active": True
        }
    )

    # VIP 1 is booked with t1 at slot 1
    vip1_pat = PatientSnapshot.objects.create(
        pat_reg_no="VIP_HOLDER",
        pat_name="Holder VIP Patient",
        pat_sex="Female",
        pat_age=50,
        is_vip=True,
        pat_room_no="NR-11"
    )
    vip1_alloc = TherapyAllocation.objects.create(
        patient=vip1_pat,
        therapy_name=therapy.therapy_name,
        therapy_code=therapy.therapy_code,
        timeslot=slot,
        room=room,
        from_date=tomorrow,
        to_date=tomorrow,
        days=1,
        is_vip=True,
        allocated_by=doc_user
    )
    Booking.objects.create(
        allocation=vip1_alloc,
        date=tomorrow,
        timeslot=slot,
        room=room,
        status="scheduled",
        is_vip=True
    )
    TherapistBooking.objects.create(
        therapist=t1,
        date=tomorrow,
        time_slot=slot,
        therapy_name=therapy.therapy_name,
        patient_id=vip1_pat.id,
        visit=vip1_alloc,
        is_bathing=True,
        status="BOOKED"
    )
    TherapistBooking.objects.create(
        therapist=t2,
        date=tomorrow,
        time_slot=slot,
        therapy_name=therapy.therapy_name,
        patient_id=vip1_pat.id,
        visit=vip1_alloc,
        is_bathing=False,
        status="BOOKED"
    )

    # VIP 2 failed at slot 1 because t1 & t2 were with VIP 1
    vip2_pat = PatientSnapshot.objects.create(
        pat_reg_no="VIP_NEEDS_RESCHED",
        pat_name="Reschedule VIP Patient",
        pat_sex="Female",
        pat_age=45,
        is_vip=True,
        pat_room_no="NR-12"
    )
    room2_name, _ = RoomName.objects.get_or_create(name="TR-4")
    room2, _ = TreatmentRoom.objects.get_or_create(room_no="TR-4", defaults={"room_name": room2_name, "is_active": True})

    vip2_alloc = TherapyAllocation.objects.create(
        patient=vip2_pat,
        therapy_name=therapy.therapy_name,
        therapy_code=therapy.therapy_code,
        timeslot=slot,
        room=room2,
        from_date=tomorrow,
        to_date=tomorrow,
        days=1,
        is_vip=True,
        allocated_by=doc_user
    )
    vip2_bk = Booking.objects.create(
        allocation=vip2_alloc,
        date=tomorrow,
        timeslot=slot,
        status="failed",
        failure_reason="Preferred therapist is assigned to another VIP patient at this slot. Change slot to reschedule.",
        is_vip=True
    )

    # Configure VIP 2 roster with t1 and t2
    DoctorPatientPreferenceAllowance.objects.create(
        doctor=doc_user,
        patient_reg_no=vip2_pat.pat_reg_no,
        year=tomorrow.year,
        month=tomorrow.month,
        is_active=True
    )
    save_preferred_therapist_roster(
        patient_reg_no=vip2_pat.pat_reg_no,
        therapist_codes=[t1.therapist_code, t2.therapist_code],
        primary_bathing_code=t1.therapist_code,
        secondary_bathing_code=t2.therapist_code,
        configured_by=doc_user
    )

    # 1. VIP 2 must NOT be hidden in API therapy-data (failed)
    res_alloc = client.get(f'/sheduling/scheduling/api/therapy-data/?date={tomorrow_str}&status=failed')
    assert res_alloc.status_code == 200
    alloc_data = res_alloc.json()
    failed_booking_ids = [b['booking_id'] for b in alloc_data.get('data', [])]
    assert vip2_bk.id in failed_booking_ids, "Failed VIP booking must NOT be hidden in therapy-data API"

    # 2. VIP 2 can get reschedule options (slot 2 is available)
    res_opt = client.post(
        '/sheduling/scheduling/api/reschedule-options/',
        data=json.dumps({
            'allocation_id': vip2_alloc.id,
            'date': tomorrow_str
        }),
        content_type='application/json'
    )
    assert res_opt.status_code == 200
    opt_data = res_opt.json()
    assert opt_data.get('success') is True
    available_slot_ids = [s['slot_id'] for s in opt_data.get('available_slots', [])]
    assert slot2.id in available_slot_ids, "Slot 2 where preferred therapist is free must be offered"

    # 3. Change time slot to slot 2 and reschedule
    res_resched = client.post(
        '/sheduling/scheduling/api/reschedule-therapy/',
        data=json.dumps({
            'allocation_id': vip2_alloc.id,
            'date': tomorrow_str,
            'target_slot_id': slot2.id
        }),
        content_type='application/json'
    )
    assert res_resched.status_code == 200
    resched_data = res_resched.json()
    assert resched_data.get('success') is True

    # 4. VIP 2 is now successfully scheduled at slot 2 with preferred therapists!
    vip2_bk.refresh_from_db()
    assert vip2_bk.status == "scheduled", f"VIP 2 should be scheduled at slot 2, got {vip2_bk.status}"
    assert vip2_bk.timeslot == slot2, f"VIP 2 slot should be updated to slot 2, got {vip2_bk.timeslot}"

    # Verify VIP 2 has t1 and t2 assigned at slot 2
    vip2_tbs = TherapistBooking.objects.filter(visit=vip2_alloc, date=tomorrow, time_slot=slot2, status="BOOKED")
    vip2_codes = {tb.therapist.therapist_code for tb in vip2_tbs}
    assert t1.therapist_code in vip2_codes, f"VIP 2 must have t1 at new slot, got {vip2_codes}"
    assert t2.therapist_code in vip2_codes, f"VIP 2 must have t2 at new slot, got {vip2_codes}"


@pytest.mark.django_db
def test_vip_multi_therapist_partial_roster_and_preemption_schedules_successfully(base_setup):
    """
    When a VIP patient requires 3 therapists:
    - Preferred roster has 2 therapists (e.g. t1, t2), but t2 is on leave.
    - t1 is preferred and available.
    - The third needed therapist (t3) is occupied by a non-VIP patient.
    - t4 is free.
    Reassigning upcoming bookings must:
    1. Allocate t1 (preferred).
    2. Fall back to other available therapists to fulfill the remaining 2 therapists.
    3. Displace non-VIP holding t3 so VIP gets t3, and allocate t4.
    4. The VIP booking must be marked as 'scheduled' (NOT 'failed') with all 3 therapists assigned!
    5. The non-VIP patient must be displaced to an available therapist or marked for rescheduling.
    """
    slot = base_setup["slot"]
    room = base_setup["room"]
    doc_user = base_setup["doc_user"]
    t1, t2, t3, t4 = base_setup["therapists"]

    tomorrow = date.today() + timedelta(days=1)

    # 3-therapist therapy
    therapy_3, _ = TherapyMaster.objects.get_or_create(
        therapy_code="TH_TRIO",
        defaults={
            "therapy_name": "Trio Therapy",
            "therapy_category": "General",
            "therapy_duration": "45",
            "bathing_required": "Yes",
            "treatment_room_required": "Yes",
            "no_of_senior_therapist": 1,
            "total_no_of_therapist": 3,
            "is_active": True
        }
    )

    # t2 is on leave tomorrow
    TherapistLeaveMaster.objects.create(
        therapist=t2,
        leave_day=tomorrow.weekday(),
        is_active=True
    )

    # Non-VIP patient is currently holding t3 at slot
    non_vip_pat = PatientSnapshot.objects.create(
        pat_reg_no="NONVIP_HOLD_T3",
        pat_name="Non-VIP Holding T3",
        pat_sex="Female",
        pat_age=30,
        is_vip=False,
        pat_room_no="105"
    )
    non_vip_alloc = TherapyAllocation.objects.create(
        patient=non_vip_pat,
        therapy_name="Solo Therapy",
        therapy_code="TH_SOLO",
        timeslot=slot,
        room=room,
        from_date=tomorrow,
        to_date=tomorrow,
        days=1,
        is_vip=False
    )
    non_vip_bk = Booking.objects.create(
        allocation=non_vip_alloc,
        date=tomorrow,
        timeslot=slot,
        status="scheduled",
        is_vip=False
    )
    TherapistBooking.objects.create(
        therapist=t3,
        date=tomorrow,
        time_slot=slot,
        therapy_name="Solo Therapy",
        patient_id=non_vip_pat.id,
        visit=non_vip_alloc,
        status="BOOKED"
    )
    th3, _ = Therapist.objects.get_or_create(therapist_code=t3.therapist_code)
    BookingAssignment.objects.create(
        booking=non_vip_bk,
        therapist=th3,
        status="assigned",
        booking_date=tomorrow,
        booking_timeslot=slot
    )

    # VIP Patient requires 3 therapists. Preferred roster has t1 and t2 only.
    vip_pat = PatientSnapshot.objects.create(
        pat_reg_no="VIP_TRIO_PAT",
        pat_name="VIP Trio Patient",
        pat_sex="Female",
        pat_age=55,
        is_vip=True,
        pat_room_no="NR-14"
    )
    room2_name, _ = RoomName.objects.get_or_create(name="TR-4")
    room2, _ = TreatmentRoom.objects.get_or_create(room_no="TR-4", defaults={"room_name": room2_name})

    vip_alloc = TherapyAllocation.objects.create(
        patient=vip_pat,
        therapy_name=therapy_3.therapy_name,
        therapy_code=therapy_3.therapy_code,
        timeslot=slot,
        room=room2,
        from_date=tomorrow,
        to_date=tomorrow,
        days=1,
        is_vip=True,
        allocated_by=doc_user
    )
    FinalScheduleRun.objects.create(run_date=tomorrow, status='success')
    vip_bk = Booking.objects.create(
        allocation=vip_alloc,
        date=tomorrow,
        timeslot=slot,
        status="scheduled",
        is_vip=True
    )
    TherapistBooking.objects.create(
        therapist=t4,
        date=tomorrow,
        time_slot=slot,
        therapy_name=therapy_3.therapy_name,
        patient_id=vip_pat.id,
        visit=vip_alloc,
        status="BOOKED"
    )
    th4, _ = Therapist.objects.get_or_create(therapist_code=t4.therapist_code)
    BookingAssignment.objects.create(
        booking=vip_bk,
        therapist=th4,
        status="assigned",
        booking_date=tomorrow,
        booking_timeslot=slot
    )

    DoctorPatientPreferenceAllowance.objects.create(
        doctor=doc_user,
        patient_reg_no=vip_pat.pat_reg_no,
        year=tomorrow.year,
        month=tomorrow.month,
        is_active=True
    )
    save_preferred_therapist_roster(
        patient_reg_no=vip_pat.pat_reg_no,
        therapist_codes=[t1.therapist_code, t2.therapist_code],
        primary_bathing_code=t1.therapist_code,
        secondary_bathing_code=t2.therapist_code,
        configured_by=doc_user
    )

    # Reassign bookings
    reassign_patient_upcoming_bookings_with_roster(vip_pat.pat_reg_no)

    # VIP booking must be SCHEDULED (NOT failed)
    vip_bk.refresh_from_db()
    assert vip_bk.status == "scheduled", f"VIP booking must be scheduled, got {vip_bk.status} ({vip_bk.failure_reason})"

    # VIP must have 3 therapists: t1 (preferred) + 2 others (preempted t3 + t4)
    vip_tbs = TherapistBooking.objects.filter(visit=vip_alloc, date=tomorrow, status="BOOKED")
    assert vip_tbs.count() == 3, f"Expected 3 therapists for VIP, got {vip_tbs.count()}"
    vip_codes = {tb.therapist.therapist_code for tb in vip_tbs}
    assert t1.therapist_code in vip_codes, f"Preferred therapist t1 must be allocated, got {vip_codes}"

    # Non-VIP booking must no longer hold t3 (preempted for VIP)
    non_vip_tbs = TherapistBooking.objects.filter(visit=non_vip_alloc, date=tomorrow, status="BOOKED")
    for n_tb in non_vip_tbs:
        assert n_tb.therapist.therapist_code != t3.therapist_code


@pytest.mark.django_db
def test_adding_preferred_roster_after_final_schedule_reschedules_and_uses_available_slot(base_setup):
    """
    When FinalScheduleRun is already given (both today and tomorrow):
    - If a patient's preferred therapists are added/updated afterwards and are only
      available in an alternate slot (e.g. booked at registered slot 1 or failed before),
      reassign_patient_upcoming_bookings_with_roster must automatically reschedule onto the
      available slot instead of failing with 'insufficient_therapists_available'.
    """
    slot1 = base_setup["slot"]
    room = base_setup["room"]
    therapy = base_setup["therapy"]
    doc_user = base_setup["doc_user"]
    t1, t2, t3, t4 = base_setup["therapists"]

    today_d = date.today()
    tomorrow = today_d + timedelta(days=1)

    slot2, _ = SlotMaster.objects.get_or_create(
        slot_number=2,
        defaults={
            "slot_time": time(14, 30),
            "slot_name": "Slot 2 (02:30 PM)",
            "is_active": True,
        },
    )

    FinalScheduleRun.objects.get_or_create(run_date=today_d, defaults={"status": "success"})
    FinalScheduleRun.objects.get_or_create(run_date=tomorrow, defaults={"status": "success"})

    # Occupy slot1 with another VIP using t1 & t2, and make t3 & t4 busy at slot1 too
    vip_hold = PatientSnapshot.objects.create(
        pat_reg_no="VIP_HOLD_S1", pat_name="Hold VIP", pat_sex="Female", pat_age=50, is_vip=True, pat_room_no="NR-1"
    )
    hold_alloc = TherapyAllocation.objects.create(
        patient=vip_hold, therapy_name=therapy.therapy_name, therapy_code=therapy.therapy_code,
        timeslot=slot1, room=room, from_date=today_d, to_date=tomorrow, days=2, is_vip=True, allocated_by=doc_user
    )
    for d_run in (today_d, tomorrow):
        Booking.objects.create(allocation=hold_alloc, date=d_run, timeslot=slot1, room=room, status="scheduled", is_vip=True)
        for th_b, is_b in [(t1, True), (t2, False), (t3, False), (t4, False)]:
            TherapistBooking.objects.create(
                therapist=th_b, date=d_run, time_slot=slot1, therapy_name=therapy.therapy_name,
                patient_id=vip_hold.id, visit=hold_alloc, is_bathing=is_b, status="BOOKED"
            )

    # Create accessible Cottage treatment room TRC-10 for CT-10
    rn_c10, _ = RoomName.objects.get_or_create(name="TRC-10")
    room_c10, _ = TreatmentRoom.objects.get_or_create(
        room_no="TRC-10",
        defaults={"room_name": rn_c10, "is_active": True},
    )

    # Non-VIP Cottage quota patient failed at slot1 after Final Schedule (t1 & t2 ARE free at slot2!)
    cottage_pat = PatientSnapshot.objects.create(
        pat_reg_no="COTTAGE_RESCHED_AFTER_FINAL",
        pat_name="Cottage Post Final Patient",
        pat_sex="Female",
        pat_age=48,
        is_vip=False,
        pat_room_no="CT-10",
    )
    cot_alloc = TherapyAllocation.objects.create(
        patient=cottage_pat,
        therapy_name=therapy.therapy_name,
        therapy_code=therapy.therapy_code,
        timeslot=slot1,
        room=room_c10,
        from_date=today_d,
        to_date=tomorrow,
        days=2,
        is_vip=False,
        allocated_by=doc_user,
    )
    bk_today = Booking.objects.create(
        allocation=cot_alloc,
        date=today_d,
        timeslot=slot1,
        status="failed",
        failure_reason="insufficient_therapists_available",
        is_vip=False,
    )
    bk_tomorrow = Booking.objects.create(
        allocation=cot_alloc,
        date=tomorrow,
        timeslot=slot1,
        status="failed",
        failure_reason="insufficient_therapists_available",
        is_vip=False,
    )

    DoctorPatientPreferenceAllowance.objects.create(
        doctor=doc_user,
        patient_reg_no=cottage_pat.pat_reg_no,
        year=today_d.year,
        month=today_d.month,
        is_active=True,
    )
    # Pin local clock to 08:00 AM IST on today_d so both 10:00 AM and 2:30 PM slots
    # are upcoming regardless of what time of day CI / local pytest runs.
    from datetime import datetime as dt_datetime
    from unittest.mock import patch as mock_patch
    from zoneinfo import ZoneInfo

    sim_morning_ist = dt_datetime(today_d.year, today_d.month, today_d.day, 8, 0, 0, tzinfo=ZoneInfo("Asia/Kolkata"))
    with mock_patch("allocation_engine.rules.upcoming_slot.get_local_now", return_value=sim_morning_ist):
        save_preferred_therapist_roster(
            patient_reg_no=cottage_pat.pat_reg_no,
            therapist_codes=[t1.therapist_code, t2.therapist_code],
            primary_bathing_code=t1.therapist_code,
            secondary_bathing_code=t2.therapist_code,
            configured_by=doc_user,
        )

    for bk_check, d_check in [(bk_today, today_d), (bk_tomorrow, tomorrow)]:
        bk_check.refresh_from_db()
        assert bk_check.status == "scheduled", f"Expected {d_check} rescheduled, got {bk_check.status} ({bk_check.failure_reason})"
        assert bk_check.timeslot == slot2
        codes = {
            tb.therapist.therapist_code
            for tb in TherapistBooking.objects.filter(visit=cot_alloc, date=d_check, time_slot=slot2, status="BOOKED")
        }
        assert codes == {t1.therapist_code, t2.therapist_code}


@pytest.mark.django_db
def test_non_vip_preferred_roster_post_final_schedule_and_reschedule_fallback(base_setup):
    """
    A non-VIP patient allowed via doctor monthly quota with 2 preferred therapists
    when 1 preferred therapist is on leave must still schedule cleanly using the available
    preferred therapist + an available fallback therapist (both in bulk_allocate_for_date
    and in allocate_therapy_for_visit), rather than failing with insufficient_therapists_available.
    """
    from reshedule import allocate_therapy_for_visit

    slot = base_setup["slot"]
    room = base_setup["room"]
    therapy = base_setup["therapy"]
    doc_user = base_setup["doc_user"]
    t1, t2, t3, t4 = base_setup["therapists"]

    tomorrow = date.today() + timedelta(days=1)
    FinalScheduleRun.objects.get_or_create(run_date=tomorrow, defaults={"status": "success"})

    # t2 is on weekly off tomorrow
    TherapistLeaveMaster.objects.create(therapist=t2, leave_day=tomorrow.weekday(), is_active=True)

    # Create Cottage treatment room TRC-12 for CT-12
    rn_c12, _ = RoomName.objects.get_or_create(name="TRC-12")
    room_c12, _ = TreatmentRoom.objects.get_or_create(
        room_no="TRC-12",
        defaults={"room_name": rn_c12, "is_active": True},
    )

    pat = PatientSnapshot.objects.create(
        pat_reg_no="NONVIP_PREF_FALLBACK",
        pat_name="Non-VIP Preferred Fallback",
        pat_sex="Female",
        pat_age=52,
        is_vip=False,
        pat_room_no="CT-12",
    )
    DoctorPatientPreferenceAllowance.objects.create(
        doctor=doc_user,
        patient_reg_no=pat.pat_reg_no,
        year=tomorrow.year,
        month=tomorrow.month,
        is_active=True,
    )
    save_preferred_therapist_roster(
        patient_reg_no=pat.pat_reg_no,
        therapist_codes=[t1.therapist_code, t2.therapist_code],
        primary_bathing_code=t1.therapist_code,
        secondary_bathing_code=t2.therapist_code,
        configured_by=doc_user,
    )

    alloc = TherapyAllocation.objects.create(
        patient=pat,
        therapy_name=therapy.therapy_name,
        therapy_code=therapy.therapy_code,
        timeslot=slot,
        room=room_c12,
        from_date=tomorrow,
        to_date=tomorrow,
        days=1,
        is_vip=False,
        allocated_by=doc_user,
    )
    bk = Booking.objects.create(
        allocation=alloc, date=tomorrow, timeslot=slot, room=room_c12, status="draft", is_vip=False
    )

    # 1. Added after Final Schedule -> bulk_allocate_for_date schedules t1 + fallback
    bulk_allocate_for_date(tomorrow.strftime("%Y-%m-%d"))
    bk.refresh_from_db()
    assert bk.status == "scheduled", f"Expected scheduled after Final Schedule, got {bk.status} ({bk.failure_reason})"
    codes = {
        tb.therapist.therapist_code
        for tb in TherapistBooking.objects.filter(visit=alloc, date=tomorrow, status="BOOKED")
    }
    assert len(codes) == 2
    assert t1.therapist_code in codes

    # 2. If it were failed and rescheduled via allocate_therapy_for_visit, it also succeeds
    bk.status = "failed"
    bk.failure_reason = "insufficient_therapists_available"
    bk.save(update_fields=["status", "failure_reason"])
    TherapistBooking.objects.filter(visit=alloc, date=tomorrow).delete()
    BookingAssignment.objects.filter(booking=bk).delete()

    tasks = allocate_therapy_for_visit(alloc.id, tomorrow.strftime("%Y-%m-%d"), create_bookings=True)
    assert isinstance(tasks, list) and any(t.get("status") == "BOOKED" for t in tasks)
    bk.refresh_from_db()
    assert bk.status == "scheduled"
    codes_resched = {
        tb.therapist.therapist_code
        for tb in TherapistBooking.objects.filter(visit=alloc, date=tomorrow, status="BOOKED")
    }
    assert len(codes_resched) == 2
    assert t1.therapist_code in codes_resched


@pytest.mark.django_db
def test_unpreferred_only_roster_and_cross_grade_preferred_therapist_priority(base_setup):
    """
    1. If a patient has an active roster with ONLY unpreferred_therapist_codes (empty preferred pool),
       scheduling & grade-substitution rescheduling must still assign available non-excluded therapists.
    2. If a therapy asks for Trainee grade and the patient's preferred roster has an available Senior
       therapist while an outside Trainee is also available, the available preferred Senior must be
       prioritized over the non-preferred outsider.
    """
    from final_allocation import allocate_therapists
    from reshedule import allocate_therapists_with_grade_substitution

    slot = base_setup["slot"]
    doc_user = base_setup["doc_user"]
    t1, t2, t3, t4 = base_setup["therapists"]
    tomorrow = date.today() + timedelta(days=1)

    # Case 1: Unpreferred-only roster
    pat_u = PatientSnapshot.objects.create(
        pat_reg_no="UNPREF_ONLY_PAT",
        pat_name="Unpreferred Only Patient",
        pat_sex="Female",
        pat_age=40,
        is_vip=False,
        pat_room_no="NR-20",
    )
    al_u = DoctorPatientPreferenceAllowance.objects.create(
        doctor=doc_user,
        patient_reg_no=pat_u.pat_reg_no,
        year=tomorrow.year,
        month=tomorrow.month,
        is_active=True,
        allow_preferred=False,
        allow_unpreferred=True,
    )
    PatientPreferredTherapistRoster.objects.create(
        patient_reg_no=pat_u.pat_reg_no,
        patient_name=pat_u.pat_name,
        allowance=al_u,
        therapist_codes=[],
        unpreferred_therapist_codes=[t4.therapist_code],
        configured_by=doc_user,
        is_active=True,
    )

    reqs_2_sr = {"total": 2, "super_senior": 0, "senior": 2, "junior": 0, "trainee": 0, "therapy_name": "Dhanyamala Dhara"}
    alloc_u = allocate_therapists(
        tomorrow, slot, reqs_2_sr, needs_bathing=True, patient_gender="Female", patient_id=pat_u.pat_reg_no
    )
    assert len(alloc_u) == 2
    assert t4.therapist_code not in {t.therapist_code for t in alloc_u}

    alloc_u_sub = allocate_therapists_with_grade_substitution(
        tomorrow, slot, reqs_2_sr, needs_bathing=True, patient_gender="Female", patient_id=pat_u.pat_reg_no
    )
    assert len(alloc_u_sub) == 2
    assert t4.therapist_code not in {t.therapist_code for t in alloc_u_sub}

    # Case 2: Preferred Senior prioritized over outside Trainee when therapy requests Trainee
    grade_tr, _ = TherapistGrade.objects.get_or_create(
        name="Trainee Therapist", defaults={"display_order": 4, "is_active": True}
    )
    outside_tr, _ = TherapistMaster.objects.get_or_create(
        therapist_code="THP_OUT_TR",
        defaults={
            "therapist_name": "Outside Trainee",
            "therapist_gender": "Female",
            "therapist_grade": grade_tr,
            "is_bathing_therapist": True,
            "is_active": True,
        },
    )
    pat_cg = PatientSnapshot.objects.create(
        pat_reg_no="VIP_CROSS_GRADE",
        pat_name="VIP Cross Grade",
        pat_sex="Female",
        pat_age=55,
        is_vip=True,
        pat_room_no="CT-20",
    )
    DoctorPatientPreferenceAllowance.objects.create(
        doctor=doc_user,
        patient_reg_no=pat_cg.pat_reg_no,
        year=tomorrow.year,
        month=tomorrow.month,
        is_active=True,
    )
    save_preferred_therapist_roster(
        patient_reg_no=pat_cg.pat_reg_no,
        therapist_codes=[t1.therapist_code, t2.therapist_code],
        primary_bathing_code=t1.therapist_code,
        secondary_bathing_code=t2.therapist_code,
        configured_by=doc_user,
    )
    reqs_1_tr = {"total": 1, "super_senior": 0, "senior": 0, "junior": 0, "trainee": 1, "therapy_name": "Dhanyamala Dhara"}
    alloc_cg = allocate_therapists(
        tomorrow, slot, reqs_1_tr, needs_bathing=True, patient_gender="Female", patient_id=pat_cg.pat_reg_no
    )
    assert len(alloc_cg) == 1
    assert alloc_cg[0].therapist_code == t1.therapist_code
    assert alloc_cg[0].therapist_code != outside_tr.therapist_code


@pytest.mark.django_db
def test_post_final_schedule_add_preferred_t1_t2_t3_and_treatment_preempts_and_reassigns_others(base_setup):
    """
    Exact user scenario:
    1. Final Schedule has ALREADY been given for tomorrow (`FinalScheduleRun` exists).
       Another regular patient is already scheduled at `slot1` holding `t1`, `t2`, `t3`.
    2. User marks Preferred Therapists [t1, t2, t3] for a patient (even with `is_vip=False`!)
       and adds a treatment for that patient on that day (`therapy_entry`).
    3. `t1, t2, t3` MUST be assigned to that new treatment at `slot1`, and the already-scheduled
       patient must be reassigned (either replaced in `slot1` or auto-rescheduled to `slot2`).
    """
    from django.test import RequestFactory
    from Patient.models import RoomBooking
    from Sheduling.views import therapy_entry

    slot1 = base_setup["slot"]
    room1 = base_setup["room"]
    grade_sr = base_setup["grade"]
    doc_user = base_setup["doc_user"]
    t1, t2, t3, t4 = base_setup["therapists"]

    slot2, _ = SlotMaster.objects.get_or_create(
        slot_number=2,
        defaults={"slot_time": time(14, 30), "slot_name": "Slot 2 (02:30 PM)", "is_active": True},
    )
    rn2, _ = RoomName.objects.get_or_create(name="TR-4")
    room2, _ = TreatmentRoom.objects.get_or_create(
        room_no="TR-4", defaults={"room_name": rn2, "is_active": True}
    )

    therapy_3, _ = TherapyMaster.objects.get_or_create(
        therapy_code="TH_TRIO_PREF",
        defaults={
            "therapy_name": "Pizhichil Trio",
            "therapy_category": "General",
            "therapy_duration": "45",
            "bathing_required": "Yes",
            "treatment_room_required": "Yes",
            "no_of_senior_therapist": 3,
            "total_no_of_therapist": 3,
            "is_active": True,
        },
    )
    therapy_1, _ = TherapyMaster.objects.get_or_create(
        therapy_code="TH_SOLO_REG",
        defaults={
            "therapy_name": "Abhyangam Solo",
            "therapy_category": "General",
            "therapy_duration": "45",
            "bathing_required": "Yes",
            "treatment_room_required": "Yes",
            "no_of_senior_therapist": 1,
            "total_no_of_therapist": 1,
            "is_active": True,
        },
    )

    tomorrow = date.today() + timedelta(days=1)
    FinalScheduleRun.objects.get_or_create(run_date=tomorrow, defaults={"status": "success"})

    # Other regular patients ALREADY scheduled at slot1 after Final Schedule:
    # - Reg1 holds t1, Reg2 holds t2, Reg3 holds t3.
    # - t4 is free at slot1 (can replace 1st displaced patient in slot1);
    # - Reg2 & Reg3 have no remaining replacement in slot1, so they must be auto-rescheduled to slot2!
    # Create treatment rooms for regular patients (NR-15..NR-17 -> TR-5, TR-6, TR-7, TR-8)
    # and preferred patient (NR-10 -> TR-3, TR-4)
    reg_rooms = []
    for rno in ("TR-5", "TR-6", "TR-7", "TR-8"):
        rn_r, _ = RoomName.objects.get_or_create(name=rno)
        rm_r, _ = TreatmentRoom.objects.get_or_create(room_no=rno, defaults={"room_name": rn_r, "is_active": True})
        reg_rooms.append(rm_r)

    reg_bookings = []
    for idx, t_hold in enumerate((t1, t2, t3), start=1):
        rm_i = reg_rooms[idx - 1]
        r_pat = PatientSnapshot.objects.create(
            pat_reg_no=f"REG_POST_FINAL_{idx}",
            pat_name=f"Regular Patient {idx}",
            pat_sex="Female",
            pat_age=40,
            is_vip=False,
            pat_room_no=f"NR-{14 + idx}",
        )
        r_alloc = TherapyAllocation.objects.create(
            patient=r_pat,
            therapy_name=therapy_1.therapy_name,
            therapy_code=therapy_1.therapy_code,
            timeslot=slot1,
            room=rm_i,
            from_date=tomorrow,
            to_date=tomorrow,
            days=1,
            status="allocated",
            is_vip=False,
            allocated_by=doc_user,
        )
        r_bk = Booking.objects.create(
            allocation=r_alloc,
            date=tomorrow,
            timeslot=slot1,
            room=rm_i,
            status="scheduled",
            is_vip=False,
        )
        TherapistBooking.objects.create(
            therapist=t_hold,
            date=tomorrow,
            time_slot=slot1,
            therapy_name=therapy_1.therapy_name,
            patient_id=r_pat.id,
            visit=r_alloc,
            is_bathing=True,
            status="BOOKED",
        )
        RoomBooking.objects.create(
            room=rm_i,
            date=tomorrow,
            time_slot=slot1,
            therapy_name=therapy_1.therapy_name,
            patient_id=r_pat.id,
            visit=r_bk,
            therapy=r_alloc,
            status="BOOKED",
        )
        th_p, _ = Therapist.objects.get_or_create(therapist_code=t_hold.therapist_code)
        BookingAssignment.objects.create(
            booking=r_bk,
            therapist=th_p,
            status="assigned",
            booking_date=tomorrow,
            booking_timeslot=slot1,
        )
        reg_bookings.append((r_alloc, r_bk, t_hold))

    # Now add Preferred Therapists [t1, t2, t3] for target patient (with is_vip=False!)
    pref_pat = PatientSnapshot.objects.create(
        pat_reg_no="PREF_POST_FINAL_TRIO",
        pat_name="Preferred Post Final Patient",
        pat_sex="Female",
        pat_age=52,
        is_vip=False,
        pat_room_no="NR-10",
    )
    DoctorPatientPreferenceAllowance.objects.create(
        doctor=doc_user,
        patient_reg_no=pref_pat.pat_reg_no,
        year=tomorrow.year,
        month=tomorrow.month,
        is_active=True,
    )
    save_preferred_therapist_roster(
        patient_reg_no=pref_pat.pat_reg_no,
        therapist_codes=[t1.therapist_code, t2.therapist_code, t3.therapist_code],
        primary_bathing_code=t1.therapist_code,
        secondary_bathing_code=t2.therapist_code,
        configured_by=doc_user,
    )

    # Now add a 3-therapist treatment for this patient for tomorrow at slot1 via therapy_entry
    factory = RequestFactory()
    payload = {
        "patient_reg_no": pref_pat.pat_reg_no,
        "patient_name": pref_pat.pat_name,
        "patient_room_no": pref_pat.pat_room_no,
        "patient_sex": "Female",
        "patient_age": 52,
        "therapy_code": therapy_3.therapy_code,
        "therapy_name": therapy_3.therapy_name,
        "timeslot": slot1.slot_time.strftime("%H:%M"),
        "from_date": tomorrow.isoformat(),
        "to_date": tomorrow.isoformat(),
        "is_vip": False,
    }
    req = factory.post(
        "/sheduling/therapy-entry/?action=allocate",
        data=json.dumps(payload),
        content_type="application/json",
    )
    req.user = doc_user
    resp = therapy_entry(req)
    assert resp.status_code == 201, f"Unexpected response: {resp.status_code} {resp.content}"

    pref_alloc = TherapyAllocation.objects.filter(patient=pref_pat, therapy_code=therapy_3.therapy_code).first()
    assert pref_alloc is not None
    pref_bk = Booking.objects.get(allocation=pref_alloc, date=tomorrow)
    assert pref_bk.status == "scheduled", f"Expected scheduled, got {pref_bk.status} ({pref_bk.failure_reason})"

    # Preferred patient MUST get t1, t2, t3 at slot1!
    pref_codes = {
        tb.therapist.therapist_code
        for tb in TherapistBooking.objects.filter(visit=pref_alloc, date=tomorrow, time_slot=slot1, status="BOOKED")
    }
    assert pref_codes == {t1.therapist_code, t2.therapist_code, t3.therapist_code}, (
        f"Expected preferred [t1, t2, t3], got {pref_codes}"
    )

    # Other patients must NO LONGER hold t1, t2, t3 at slot1, and MUST have been reassigned!
    for r_alloc, r_bk, orig_t in reg_bookings:
        r_bk.refresh_from_db()
        assert r_bk.status == "scheduled", f"Regular patient {r_alloc.id} should be reassigned, got {r_bk.status} ({r_bk.failure_reason})"
        r_tbs = TherapistBooking.objects.filter(visit=r_alloc, date=tomorrow, status="BOOKED")
        assert r_tbs.count() == 1
        assert not TherapistBooking.objects.filter(
            visit=r_alloc, date=tomorrow, time_slot=slot1, therapist__therapist_code=orig_t.therapist_code, status="BOOKED"
        ).exists()


@pytest.mark.django_db
def test_allocate_therapy_api_post_final_schedule_preempts_regular_and_falls_back_on_leave(base_setup):
    """
    When /sheduling/api/allocate_therapy/ is called AFTER FinalScheduleRun exists:
    - Preferred therapist `t1` NOT on leave (even at 5/6 sessions and booked by a regular patient at slot1)
      must displace the regular patient and be allocated to the preferred patient.
    - Preferred therapist `t2` ON leave allows fallback to another available grade therapist.
    """
    from django.test import RequestFactory
    from masters.models import EmergencyLeave
    from Patient.models import RoomBooking
    from Sheduling.views import allocate_therapy

    slot1 = base_setup["slot"]
    doc_user = base_setup["doc_user"]
    t1, t2, t3, t4 = base_setup["therapists"]
    tomorrow = date.today() + timedelta(days=1)

    FinalScheduleRun.objects.get_or_create(run_date=tomorrow, defaults={"status": "success"})

    grade_jr, _ = TherapistGrade.objects.get_or_create(
        name="Junior Therapist", defaults={"display_order": 3, "is_active": True}
    )
    t_out_jr = TherapistMaster.objects.create(
        therapist_code="THP_OUT_JR_FB",
        therapist_name="Outside Junior Fallback",
        therapist_gender="Female",
        therapist_grade=grade_jr,
        is_bathing_therapist=True,
        is_active=True,
    )

    # Make t3 and t4 busy at slot1 so outside fallback must use t_out_jr (another grade)
    slot2, _ = SlotMaster.objects.get_or_create(
        slot_number=2,
        defaults={"slot_time": time(14, 30), "slot_name": "Slot 2 (02:30 PM)", "is_active": True},
    )
    rn_r1, _ = RoomName.objects.get_or_create(name="TR-5")
    rm_r1, _ = TreatmentRoom.objects.get_or_create(room_no="TR-5", defaults={"room_name": rn_r1, "is_active": True})
    rn_p, _ = RoomName.objects.get_or_create(name="TR-6")
    rm_p, _ = TreatmentRoom.objects.get_or_create(room_no="TR-6", defaults={"room_name": rn_p, "is_active": True})

    # Pre-book t1 for 5 other sessions today + 1 regular patient at slot1 (total 6 in DB before displacing slot1!)
    for idx in range(5):
        s_extra, _ = SlotMaster.objects.get_or_create(
            slot_number=30 + idx,
            defaults={"slot_time": time(6 + idx, 0), "slot_name": f"Extra {idx}", "is_active": True},
        )
        TherapistBooking.objects.create(therapist=t1, date=tomorrow, time_slot=s_extra, status="BOOKED")

    therapy_2 = base_setup["therapy"]  # requires 2 Senior
    therapy_1, _ = TherapyMaster.objects.get_or_create(
        therapy_code="TH_SOLO_ALLOC_API",
        defaults={
            "therapy_name": "Solo Alloc API",
            "therapy_category": "Medium",
            "therapy_duration": "45",
            "bathing_required": "Yes",
            "treatment_room_required": "Yes",
            "no_of_senior_therapist": 1,
            "total_no_of_therapist": 1,
            "is_active": True,
        },
    )

    reg_pat = PatientSnapshot.objects.create(
        pat_reg_no="REG_HOLD_ALLOC_API",
        pat_name="Regular Hold Alloc API",
        pat_sex="Female",
        pat_age=40,
        is_vip=False,
        pat_room_no="NR-15",
    )
    reg_alloc = TherapyAllocation.objects.create(
        patient=reg_pat,
        therapy_name=therapy_1.therapy_name,
        therapy_code=therapy_1.therapy_code,
        timeslot=slot1,
        room=rm_r1,
        from_date=tomorrow,
        to_date=tomorrow,
        days=1,
        status="allocated",
        is_vip=False,
        allocated_by=doc_user,
    )
    reg_bk = Booking.objects.create(
        allocation=reg_alloc, date=tomorrow, timeslot=slot1, room=rm_r1, status="scheduled", is_vip=False
    )
    TherapistBooking.objects.create(
        therapist=t1, date=tomorrow, time_slot=slot1, therapy_name=therapy_1.therapy_name,
        patient_id=reg_pat.id, visit=reg_alloc, is_bathing=True, status="BOOKED",
    )
    RoomBooking.objects.create(
        room=rm_r1, date=tomorrow, time_slot=slot1, therapy_name=therapy_1.therapy_name,
        patient_id=reg_pat.id, visit=reg_bk, therapy=reg_alloc, status="BOOKED",
    )
    th_p, _ = Therapist.objects.get_or_create(therapist_code=t1.therapist_code)
    BookingAssignment.objects.create(
        booking=reg_bk, therapist=th_p, status="assigned", booking_date=tomorrow, booking_timeslot=slot1
    )

    # Ensure t_out_jr is omitted for reg_pat's solo therapy so reg_bk cleanly auto-reschedules to slot2
    # while leaving t_out_jr available at slot1 for pref_pat's cross-grade leave fallback.
    from masters.models import TherapistTreatmentOmission
    TherapistTreatmentOmission.objects.create(therapist=t_out_jr, treatment=therapy_1, status="approved", is_active=True)

    # Occupy t3 and t4 at slot1 so t_out_jr is the available fallback grade therapist
    TherapistBooking.objects.create(therapist=t3, date=tomorrow, time_slot=slot1, status="BOOKED")
    TherapistBooking.objects.create(therapist=t4, date=tomorrow, time_slot=slot1, status="BOOKED")

    # t2 is on leave tomorrow
    EmergencyLeave.objects.create(therapist=t2, from_date=tomorrow, to_date=tomorrow, leave_type="emergency")

    pref_pat = PatientSnapshot.objects.create(
        pat_reg_no="PREF_ALLOC_API_01",
        pat_name="Preferred Alloc API Patient",
        pat_sex="Female",
        pat_age=50,
        is_vip=False,
        pat_room_no="NR-16",
    )
    DoctorPatientPreferenceAllowance.objects.create(
        doctor=doc_user, patient_reg_no=pref_pat.pat_reg_no, year=tomorrow.year, month=tomorrow.month, is_active=True
    )
    save_preferred_therapist_roster(
        patient_reg_no=pref_pat.pat_reg_no,
        therapist_codes=[t1.therapist_code, t2.therapist_code],
        primary_bathing_code=t1.therapist_code,
        secondary_bathing_code=t2.therapist_code,
        configured_by=doc_user,
    )

    factory = RequestFactory()
    payload = {
        "patient_reg_no": pref_pat.pat_reg_no,
        "patient_name": pref_pat.pat_name,
        "patient_sex": "Female",
        "patient_age": 50,
        "therapy_code": therapy_2.therapy_code,
        "therapy_name": therapy_2.therapy_name,
        "timeslot": slot1.slot_time.strftime("%H:%M"),
        "room_no": rm_p.room_no,
        "from_date": tomorrow.isoformat(),
        "to_date": tomorrow.isoformat(),
        "is_vip": False,
    }
    req = factory.post("/sheduling/api/allocate_therapy/", data=json.dumps(payload), content_type="application/json")
    req.user = doc_user
    resp = allocate_therapy(req)
    assert resp.status_code == 201

    pref_alloc = TherapyAllocation.objects.filter(patient=pref_pat, therapy_code=therapy_2.therapy_code).first()
    pref_bk = Booking.objects.get(allocation=pref_alloc, date=tomorrow)
    assert pref_bk.status == "scheduled", f"Expected scheduled post-final-schedule, got {pref_bk.status} ({pref_bk.failure_reason})"

    assigned_codes = {
        tb.therapist.therapist_code
        for tb in TherapistBooking.objects.filter(visit=pref_alloc, date=tomorrow, time_slot=slot1, status="BOOKED")
    }
    assert assigned_codes == {t1.therapist_code, t_out_jr.therapist_code}

    # Regular patient was cleanly moved off t1 and kept scheduled
    reg_bk.refresh_from_db()
    assert reg_bk.status == "scheduled"
    assert not TherapistBooking.objects.filter(
        visit=reg_alloc, date=tomorrow, time_slot=slot1, therapist=t1, status="BOOKED"
    ).exists()


@pytest.mark.django_db
def test_grade_substitution_and_avoid_soft_sort_for_preferred_patient(base_setup):
    """
    1. allocate_therapists_with_grade_substitution displaces a non-VIP patient holding a preferred therapist.
    2. When preferred therapists are on leave, avoid_therapists (another normal patient's continuity plan)
       does not hard-block an available fallback therapist.
    """
    from final_allocation import allocate_therapists
    from reshedule import allocate_therapists_with_grade_substitution
    from masters.models import EmergencyLeave

    slot = base_setup["slot"]
    room = base_setup["room"]
    doc_user = base_setup["doc_user"]
    t1, t2, t3, t4 = base_setup["therapists"]
    tomorrow = date.today() + timedelta(days=2)

    reg_pat = PatientSnapshot.objects.create(
        pat_reg_no="REG_GSUB_HOLD", pat_name="Regular GSub Hold", pat_sex="Female", pat_age=38, is_vip=False
    )
    reg_alloc = TherapyAllocation.objects.create(
        patient=reg_pat, therapy_name=base_setup["therapy"].therapy_name, therapy_code=base_setup["therapy"].therapy_code,
        timeslot=slot, room=room, from_date=tomorrow, to_date=tomorrow, days=1,
    )
    reg_bk = Booking.objects.create(allocation=reg_alloc, date=tomorrow, timeslot=slot, room=room, status="scheduled")
    TherapistBooking.objects.create(therapist=t1, date=tomorrow, time_slot=slot, visit=reg_alloc, patient_id=reg_pat.id, status="BOOKED")

    pref_pat = PatientSnapshot.objects.create(
        pat_reg_no="PREF_GSUB_PAT", pat_name="Pref GSub Patient", pat_sex="Female", pat_age=48, is_vip=False
    )
    DoctorPatientPreferenceAllowance.objects.create(
        doctor=doc_user, patient_reg_no=pref_pat.pat_reg_no, year=tomorrow.year, month=tomorrow.month, is_active=True
    )
    PatientPreferredTherapistRoster.objects.create(
        patient_reg_no=pref_pat.pat_reg_no,
        patient_name=pref_pat.pat_name,
        therapist_codes=[t1.therapist_code],
        primary_bathing_code=t1.therapist_code,
        configured_by=doc_user,
        is_active=True,
    )

    reqs_1_tr = {"total": 1, "super_senior": 0, "senior": 0, "junior": 0, "trainee": 1, "therapy_name": "Dhanyamala Dhara"}
    res_sub = allocate_therapists_with_grade_substitution(
        tomorrow, slot, reqs_1_tr, needs_bathing=True, patient_gender="Female", patient_id=pref_pat.pat_reg_no
    )
    assert [t.therapist_code for t in res_sub] == [t1.therapist_code]

    # Case 2: t1 on leave -> fallback outside pool can still use t4 even if t4 is in avoid_therapists
    EmergencyLeave.objects.create(therapist=t1, from_date=tomorrow, to_date=tomorrow, leave_type="emergency")
    # Busy t2, t3 so t4 is the only remaining Senior therapist
    TherapistBooking.objects.get_or_create(therapist=t2, date=tomorrow, time_slot=slot, status="BOOKED")
    TherapistBooking.objects.get_or_create(therapist=t3, date=tomorrow, time_slot=slot, status="BOOKED")
    reqs_1_sr = {"total": 1, "super_senior": 0, "senior": 1, "junior": 0, "trainee": 0, "therapy_name": "Dhanyamala Dhara"}
    res_fb = allocate_therapists(
        tomorrow, slot, reqs_1_sr, needs_bathing=True, patient_gender="Female",
        avoid_therapists=[t4.therapist_code], patient_id=pref_pat.pat_reg_no,
    )
    assert [t.therapist_code for t in res_fb] == [t4.therapist_code]




