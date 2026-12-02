"""
Deterministic test data factories for Playwright E2E Phase 1 & Phase 2 tests.

All seeded objects live solely in the isolated pytest-django SQLite test database.
"""

from datetime import time, timedelta
from django.contrib.auth import get_user_model
from django.utils import timezone

from authentication.models import Module
from masters.models import (
    SlotMaster,
    TherapistGrade,
    TherapistMaster,
    TherapyMaster,
)
from Patient.models import RoomName, Therapist as PatientTherapist, TreatmentRoom
from Sheduling.models import Booking, PatientSnapshot, TherapyAllocation


def get_safe_future_schedule_date(days_ahead: int = 3):
    """
    Return a deterministic future date strictly beyond the 5:30 AM Asia/Kolkata
    schedule lock window so tests behave identically at any hour of the day.
    """
    return timezone.localdate() + timedelta(days=days_ahead)


def seed_scheduling_admin_user(
    username: str = "e2e_sched_admin",
    password: str = "E2eTestPass!2026",
):
    """
    Create an active super_admin user and ensure the `therapy_scheduling` Module exists
    so RBAC decorators (`@scheduling_access_required`, `@api_access_required`) authorize access.
    """
    Module.objects.get_or_create(
        name="therapy_scheduling",
        defaults={
            "display_name": "Therapy Scheduling",
            "url_name": "scheduling_dashboard",
            "url_path": "/sheduling/scheduling/",
            "is_active": True,
        },
    )

    User = get_user_model()
    user, created = User.objects.get_or_create(
        username=username,
        defaults={
            "role": "super_admin",
            "is_staff": True,
            "is_superuser": True,
            "is_active": True,
            "first_name": "E2E",
            "last_name": "Admin",
        },
    )
    user.role = "super_admin"
    user.is_staff = True
    user.is_superuser = True
    user.is_active = True
    user.set_password(password)
    user.save()
    return user, password


def seed_basic_ip_draft_therapy(target_date=None):
    """
    Seed the minimum deterministic master & draft records for one IP therapy allocation:
    - SlotMaster: 08:30 AM (active, non-Vamanam)
    - TreatmentRoom: TR-1 (active, standard room mapped to IP staying room DS-1)
    - TherapistMaster + Patient.Therapist: 1 active Male Senior bathing-capable therapist
    - TherapyMaster: Medium IP therapy requiring 1 Senior therapist & a treatment room
    - PatientSnapshot: 6-digit IP Male patient staying in DS-1 (maps to TR-1)
    - TherapyAllocation + Booking (status='draft') for `target_date`
    """
    if target_date is None:
        target_date = get_safe_future_schedule_date()

    slot_0830, _ = SlotMaster.objects.get_or_create(
        slot_number=801,
        defaults={
            "slot_time": time(8, 30),
            "slot_name": "08:30 AM",
            "is_active": True,
            "is_vamanam_slot": False,
        },
    )
    slot_0830.slot_time = time(8, 30)
    slot_0830.slot_name = "08:30 AM"
    slot_0830.is_active = True
    slot_0830.is_vamanam_slot = False
    slot_0830.save()

    room_name, _ = RoomName.objects.get_or_create(
        name="E2E Room TR-1",
        defaults={"is_active": True},
    )
    room_tr1, _ = TreatmentRoom.objects.get_or_create(
        room_no="TR-1",
        defaults={
            "room_name": room_name,
            "floor": "G",
            "is_active": True,
            "is_steam_room": False,
            "is_vamanam_room": False,
            "is_wheelchair_accessible": False,
        },
    )
    room_tr1.is_active = True
    room_tr1.save(update_fields=["is_active"])

    grade_senior, _ = TherapistGrade.objects.get_or_create(
        name="Senior Therapist",
        defaults={"display_order": 2, "is_active": True},
    )

    therapist, _ = TherapistMaster.objects.get_or_create(
        therapist_code="TH_E2E_M1",
        defaults={
            "employee_code": "EMP_E2E_M1",
            "therapist_name": "E2E Senior Therapist",
            "therapist_gender": "Male",
            "therapist_grade": grade_senior,
            "is_bathing_therapist": True,
            "is_helping_therapist": False,
            "is_active": True,
        },
    )
    therapist.is_active = True
    therapist.therapist_gender = "Male"
    therapist.therapist_grade = grade_senior
    therapist.is_bathing_therapist = True
    therapist.is_helping_therapist = False
    therapist.save()

    patient_therapist, _ = PatientTherapist.objects.get_or_create(
        therapist_code=therapist.therapist_code,
        defaults={
            "therapist_name": therapist.therapist_name,
            "therapist_grade": "Senior Therapist",
            "is_bathing_therapist": True,
        },
    )

    therapy, _ = TherapyMaster.objects.get_or_create(
        therapy_code="THEB_E2E_01",
        defaults={
            "therapy_name": "E2E Abhyangam Standard",
            "therapy_category": "Medium",
            "therapy_duration": "45 mins",
            "bathing_required": "No",
            "treatment_room_required": "Yes",
            "cost_of_therapy": 1000,
            "patient_type": "IP",
            "no_of_senior_therapist": 1,
            "total_no_of_therapist": 1,
            "is_active": True,
        },
    )

    # 6-digit registration number -> IP patient; staying room DS-1 maps directly to TR-1
    patient, _ = PatientSnapshot.objects.get_or_create(
        pat_reg_no="890001",
        defaults={
            "pat_name": "E2E Smoke Patient",
            "pat_sex": "Male",
            "pat_age": "42",
            "pat_room_no": "DS-1",
            "is_wheelchair": False,
            "is_vip": False,
        },
    )

    allocation = TherapyAllocation.objects.create(
        patient=patient,
        therapy_code=therapy.therapy_code,
        therapy_name=therapy.therapy_name,
        timeslot=slot_0830,
        room=None,
        from_date=target_date,
        to_date=target_date,
        days=1,
        status="draft",
    )

    booking = Booking.objects.create(
        allocation=allocation,
        date=target_date,
        timeslot=slot_0830,
        room=None,
        status="draft",
        snapshot_therapy_name=therapy.therapy_name,
    )

    return {
        "target_date": target_date,
        "slot": slot_0830,
        "room": room_tr1,
        "therapist": therapist,
        "patient_therapist": patient_therapist,
        "therapy": therapy,
        "patient": patient,
        "allocation": allocation,
        "booking": booking,
    }
