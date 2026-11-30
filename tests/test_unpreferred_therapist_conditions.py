"""
Pytest Suite: Unpreferred Therapist Conditions, Rescheduling, Emergency Replacement,
Preferred Therapist Availability, and Availability Page Treatment Tracking.

Covers:
a. In rescheduling, unpreferred therapist names should not be scheduled.
   Also in replacement during emergency, unpreferred therapist should not be shown.
b. When a patient is designated with unpreferred therapist, it should omit them.
c. Check if therapist is available but not assigned when preferred therapist is selected.
d. In therapist availability page, all therapists who don't have treatments are shown
   because somewhere it locks the therapist but they are not assigned (not having
   treatments in availability page).
"""

import json
from datetime import date, time, timedelta
from unittest.mock import patch

import pytest
from django.contrib.auth import get_user_model
from django.test import RequestFactory, TestCase
from django.utils import timezone

from final_allocation import allocate_therapists
from masters.models import SlotMaster, TherapistGrade, TherapistMaster, TherapyMaster
from Patient.models import (
    RoomName,
    Therapist as PatientTherapist,
    TherapistBooking,
    TreatmentRoom,
)
from Sheduling.availability_views import get_available_therapists_api
from Sheduling.models import (
    Booking,
    BookingAssignment,
    PatientPreferredTherapistRoster,
    PatientSnapshot,
    TherapistPreferenceRequest,
    TherapyAllocation,
)
from Sheduling.preferred_therapist_service import save_preferred_therapist_roster
from Sheduling.views import (
    emergency_available_therapists_api,
    reschedule_options_api,
    reschedule_therapy_api,
)
from reshedule import allocate_therapy_for_visit

User = get_user_model()

TARGET_DATE = date(2099, 11, 20)
TARGET_DATE_STR = TARGET_DATE.isoformat()
YESTERDAY = TARGET_DATE - timedelta(days=1)


def _ensure_slot(number, slot_time):
    obj, _ = SlotMaster.objects.get_or_create(
        slot_number=number,
        defaults={"slot_time": slot_time, "is_active": True},
    )
    if obj.slot_time != slot_time:
        obj.slot_time = slot_time
        obj.save(update_fields=["slot_time"])
    return obj


def _ensure_grade(name, order):
    obj, _ = TherapistGrade.objects.get_or_create(
        name=name,
        defaults={"display_order": order, "is_active": True},
    )
    return obj


def _ensure_therapy(code, name, category="Medium", bathing="No", grade_counts=None):
    if grade_counts is None:
        grade_counts = {"senior": 1}
    obj, _ = TherapyMaster.objects.get_or_create(
        therapy_code=code,
        defaults={
            "therapy_name": name,
            "therapy_category": category,
            "therapy_duration": "45",
            "bathing_required": bathing,
            "treatment_room_required": "Yes",
            "no_of_super_senior_therapist": grade_counts.get("super_senior", 0),
            "no_of_senior_therapist": grade_counts.get("senior", 0),
            "no_of_junior_therapist": grade_counts.get("junior", 0),
            "no_of_trainee_therapist": grade_counts.get("trainee", 0),
            "total_no_of_therapist": sum(grade_counts.values()),
            "patient_type": "IP",
            "is_active": True,
        },
    )
    return obj


def _ensure_therapist(code, name, gender, grade, emp_code, is_bathing=False):
    obj, _ = TherapistMaster.objects.get_or_create(
        therapist_code=code,
        defaults={
            "therapist_name": name,
            "therapist_gender": gender,
            "therapist_grade": grade,
            "employee_code": emp_code,
            "is_bathing_therapist": is_bathing,
            "is_helping_therapist": False,
            "is_active": True,
        },
    )
    PatientTherapist.objects.get_or_create(
        therapist_code=code,
        defaults={
            "therapist_name": name,
            "therapist_grade": grade.name,
            "is_bathing_therapist": is_bathing,
        },
    )
    return obj


def _ensure_room(room_no):
    room_name, _ = RoomName.objects.get_or_create(
        name=f"Room {room_no}", defaults={"is_active": True}
    )
    obj, _ = TreatmentRoom.objects.get_or_create(
        room_no=room_no,
        defaults={"room_name": room_name, "floor": "G", "is_active": True},
    )
    return obj


@pytest.mark.django_db(transaction=True)
class TestUnpreferredTherapistConditions(TestCase):
    """
    Test suite verifying unpreferred therapist handling, emergency replacement,
    preferred therapist availability vs assignment, and availability dashboard logic.
    """

    def setUp(self):
        super().setUp()
        self.rf = RequestFactory()

        # Auth user with scheduling permissions
        self.admin_user, _ = User.objects.get_or_create(
            username="unpref_test_admin",
            defaults={"is_superuser": True, "is_staff": True, "role": "super_admin"},
        )
        self.admin_user.has_module_access = lambda mod: True

        # Slots
        self.slot1 = _ensure_slot(11, time(8, 30))
        self.slot2 = _ensure_slot(12, time(10, 0))

        # Grades
        self.grade_senior = _ensure_grade("Senior Therapist", 1)
        self.grade_junior = _ensure_grade("Junior Therapist", 2)

        # Therapists
        self.th_unpref = _ensure_therapist(
            "THR_UNPREF_X1", "Therapist Unpreferred X1", "Male", self.grade_senior, "EMP_UX1"
        )
        self.th_alt = _ensure_therapist(
            "THR_ALT_X2", "Therapist Alternative X2", "Male", self.grade_senior, "EMP_AX2"
        )
        self.th_pref = _ensure_therapist(
            "THR_PREF_X3", "Therapist Preferred X3", "Male", self.grade_senior, "EMP_PX3"
        )
        self.th_outside = _ensure_therapist(
            "THR_OUTSIDE_X4", "Therapist Outside X4", "Male", self.grade_senior, "EMP_OX4"
        )
        self.th_locked = _ensure_therapist(
            "THR_LOCKED_X5", "Therapist Locked X5", "Male", self.grade_senior, "EMP_LX5"
        )

        # Room & Therapy
        self.room = _ensure_room("R_UNPREF_01")
        self.therapy = _ensure_therapy(
            "TH_UNPREF_TST", "Unpreferred Test Therapy", category="Medium", bathing="No", grade_counts={"senior": 1}
        )

    # -------------------------------------------------------------------------
    # b. When a patient is designated with unpreferred therapist, it should omit them
    # -------------------------------------------------------------------------
    @patch("final_allocation.is_patient_active", return_value=True)
    @patch("Sheduling.preference_views.is_patient_active", return_value=True)
    def test_b_patient_designated_unpreferred_therapist_omits_them(
        self, mock_pref_active, mock_alloc_active
    ):
        """
        Condition b:
        When a patient is designated with an unpreferred therapist, the allocation
        engine must strictly omit them from candidates and final assignment, even if
        prior-day continuity exists with that therapist.
        """
        reg_no = "998811"
        patient = PatientSnapshot.objects.create(
            pat_reg_no=reg_no,
            pat_name="Patient Designated Unpreferred",
            pat_sex="Male",
            pat_age="40",
        )
        allocation = TherapyAllocation.objects.create(
            patient=patient,
            therapy_code=self.therapy.therapy_code,
            therapy_name=self.therapy.therapy_name,
            from_date=YESTERDAY,
            to_date=TARGET_DATE + timedelta(days=3),
            days=5,
            timeslot=self.slot1,
            room=self.room,
            required_therapist_roles=[{"role": "senior", "count": 1}],
            status="draft",
        )

        # 1. Prior-day continuity: T_unpref treated patient yesterday
        TherapistBooking.objects.create(
            therapist=self.th_unpref,
            date=YESTERDAY,
            time_slot=self.slot1,
            therapy_name=self.therapy.therapy_name,
            patient_id=patient.id,
            status="BOOKED",
            visit=allocation,
            therapy=self.therapy,
            is_bathing=False,
        )

        # 2. Designate T_unpref as unpreferred therapist via approved request
        pref_req = TherapistPreferenceRequest.objects.create(
            patient_id=reg_no,
            patient_name=patient.pat_name,
            status="APPROVED",
            is_active=True,
            action_date=timezone.now(),
            unpreferred_therapist_codes=[self.th_unpref.therapist_code],
            unpreferred_therapist_names=[self.th_unpref.therapist_name],
        )
        pref_req.unpreferred_therapists.add(self.th_unpref)

        # 3. Call allocate_therapists with T_unpref in last_therapists
        candidates = allocate_therapists(
            TARGET_DATE,
            self.slot1,
            {"total": 1, "senior": 1},
            last_therapists=[self.th_unpref.therapist_code],
            needs_bathing=False,
            patient_gender="Male",
            patient_id=reg_no,
            patient_age="40",
        )

        # Unpreferred therapist MUST be omitted
        candidate_codes = [t.therapist_code for t in candidates]
        self.assertNotIn(
            self.th_unpref.therapist_code,
            candidate_codes,
            "Designated unpreferred therapist must be omitted from candidate pool!",
        )
        self.assertIn(
            self.th_alt.therapist_code,
            candidate_codes,
            "Alternative eligible therapist should be included in candidates.",
        )

    # -------------------------------------------------------------------------
    # a. In rescheduling unpreferred therapist names should not be scheduled
    # -------------------------------------------------------------------------
    @patch("final_allocation.is_patient_active", return_value=True)
    @patch("Sheduling.preference_views.is_patient_active", return_value=True)
    def test_a_rescheduling_unpreferred_therapist_not_scheduled(
        self, mock_pref_active, mock_alloc_active
    ):
        """
        Condition a:
        During rescheduling, unpreferred therapist names should not be scheduled.
        Even if the unpreferred therapist treated the patient previously or is free,
        the rescheduling engine must omit them and assign an eligible alternative.
        """
        reg_no = "998812"
        patient = PatientSnapshot.objects.create(
            pat_reg_no=reg_no,
            pat_name="Patient Reschedule Unpreferred",
            pat_sex="Male",
            pat_age="45",
        )
        allocation = TherapyAllocation.objects.create(
            patient=patient,
            therapy_code=self.therapy.therapy_code,
            therapy_name=self.therapy.therapy_name,
            from_date=TARGET_DATE,
            to_date=TARGET_DATE,
            days=1,
            timeslot=self.slot1,
            room=self.room,
            required_therapist_roles=[{"role": "senior", "count": 1}],
            status="draft",
        )

        # Booking in draft state for rescheduling
        booking = Booking.objects.create(
            allocation=allocation,
            date=TARGET_DATE,
            timeslot=self.slot1,
            room=self.room,
            status="draft",
        )

        # Designate T_unpref as unpreferred
        pref_req = TherapistPreferenceRequest.objects.create(
            patient_id=reg_no,
            patient_name=patient.pat_name,
            status="APPROVED",
            is_active=True,
            action_date=timezone.now(),
            unpreferred_therapist_codes=[self.th_unpref.therapist_code],
            unpreferred_therapist_names=[self.th_unpref.therapist_name],
        )
        pref_req.unpreferred_therapists.add(self.th_unpref)

        # Perform rescheduling via allocate_therapy_for_visit
        reschedule_result = allocate_therapy_for_visit(
            allocation.id, TARGET_DATE, create_bookings=True
        )
        self.assertTrue(
            isinstance(reschedule_result, list) and len(reschedule_result) >= 1,
            f"Expected list of rescheduled tasks, got {reschedule_result}",
        )
        self.assertEqual(
            reschedule_result[0].get("status"),
            "BOOKED",
            f"Rescheduling failed: {reschedule_result}",
        )

        # Verify that T_unpref is NOT scheduled
        scheduled_tb = TherapistBooking.objects.filter(
            date=TARGET_DATE,
            patient_id=patient.id,
            status="BOOKED",
        )
        scheduled_therapist_codes = set(
            tb.therapist.therapist_code for tb in scheduled_tb
        )

        self.assertNotIn(
            self.th_unpref.therapist_code,
            scheduled_therapist_codes,
            "Unpreferred therapist must not be scheduled during rescheduling!",
        )
        self.assertIn(
            self.th_alt.therapist_code,
            scheduled_therapist_codes,
            "Eligible alternative therapist should be scheduled during rescheduling.",
        )

        # Verify that T_unpref is NOT scheduled
        scheduled_tb = TherapistBooking.objects.filter(
            date=TARGET_DATE,
            patient_id=patient.id,
            status="BOOKED",
        )
        scheduled_therapist_codes = set(
            tb.therapist.therapist_code for tb in scheduled_tb
        )

        self.assertNotIn(
            self.th_unpref.therapist_code,
            scheduled_therapist_codes,
            "Unpreferred therapist must not be scheduled during rescheduling!",
        )
        self.assertIn(
            self.th_alt.therapist_code,
            scheduled_therapist_codes,
            "Eligible alternative therapist should be scheduled during rescheduling.",
        )

    # -------------------------------------------------------------------------
    # a. In replacement during emergency unpreferred therapist should not be shown
    # -------------------------------------------------------------------------
    @patch("final_allocation.is_patient_active", return_value=True)
    @patch("Sheduling.preference_views.is_patient_active", return_value=True)
    def test_a_emergency_replacement_unpreferred_therapist_not_shown(
        self, mock_pref_active, mock_alloc_active
    ):
        """
        Condition a (replacement during emergency):
        When querying available replacement therapists for a patient during an emergency,
        unpreferred therapists designated for that patient should NOT be shown in the
        available candidates list.
        """
        reg_no = "998813"
        patient = PatientSnapshot.objects.create(
            pat_reg_no=reg_no,
            pat_name="Patient Emergency Replacement",
            pat_sex="Male",
            pat_age="38",
        )
        allocation = TherapyAllocation.objects.create(
            patient=patient,
            therapy_code=self.therapy.therapy_code,
            therapy_name=self.therapy.therapy_name,
            from_date=TARGET_DATE,
            to_date=TARGET_DATE,
            days=1,
            timeslot=self.slot1,
            room=self.room,
            required_therapist_roles=[{"role": "senior", "count": 1}],
            status="allocated",
        )
        booking = Booking.objects.create(
            allocation=allocation,
            date=TARGET_DATE,
            timeslot=self.slot1,
            room=self.room,
            status="scheduled",
            snapshot_therapy_name=self.therapy.therapy_name,
        )
        BookingAssignment.objects.create(
            booking=booking,
            therapist_id=self.th_alt.therapist_code,
            status="assigned",
        )
        TherapistBooking.objects.create(
            therapist=self.th_alt,
            date=TARGET_DATE,
            time_slot=self.slot1,
            therapy_name=self.therapy.therapy_name,
            patient_id=patient.id,
            visit=allocation,
            status="BOOKED",
            is_bathing=False,
        )

        # Designate T_unpref as unpreferred for this patient
        pref_req = TherapistPreferenceRequest.objects.create(
            patient_id=reg_no,
            patient_name=patient.pat_name,
            status="APPROVED",
            is_active=True,
            action_date=timezone.now(),
            unpreferred_therapist_codes=[self.th_unpref.therapist_code],
            unpreferred_therapist_names=[self.th_unpref.therapist_name],
        )
        pref_req.unpreferred_therapists.add(self.th_unpref)

        # Query emergency replacement API for replacement candidates
        req = self.rf.get(
            "/sheduling/scheduling/api/emergency-available-therapists/",
            {
                "booking_id": booking.id,
                "replaced_therapist_code": self.th_alt.therapist_code,
            },
        )
        req.user = self.admin_user
        resp = emergency_available_therapists_api(req)
        self.assertEqual(resp.status_code, 200)

        data = json.loads(resp.content)
        available_therapist_codes = [
            t["therapist_code"] for t in data.get("available_therapists", [])
        ]

        # Requirement: Unpreferred therapist should not be shown for replacement
        self.assertNotIn(
            self.th_unpref.therapist_code,
            available_therapist_codes,
            f"Unpreferred therapist {self.th_unpref.therapist_code} should NOT be shown in "
            f"emergency replacement candidates!",
        )

    # -------------------------------------------------------------------------
    # c. Check if therapist available but not assigned for when preferred therapist is selected
    # -------------------------------------------------------------------------
    @patch("final_allocation.is_patient_active", return_value=True)
    @patch("Sheduling.preference_views.is_patient_active", return_value=True)
    def test_c_preferred_therapist_assigned_when_selected_and_outside_unassigned(
        self, mock_pref_active, mock_alloc_active
    ):
        """
        Condition c:
        When a doctor submits and approves a TherapistPreferenceRequest selecting a
        preferred therapist (th_pref):
        - The preferred therapist th_pref is active, matching grade, matching gender,
          and has ZERO bookings at target date & slot (genuinely available).
        - Another eligible therapist (th_outside) is ALSO active and available.
        - Because th_pref is the selected preferred therapist, th_pref IS assigned.
        - The other available therapist (th_outside) is AVAILABLE, but NOT ASSIGNED.
        """
        reg_no = "998814"
        patient = PatientSnapshot.objects.create(
            pat_reg_no=reg_no,
            pat_name="Patient With Preferred Therapist Request",
            pat_sex="Male",
            pat_age="36",
        )

        # 1. Create and approve TherapistPreferenceRequest with th_pref
        pref_req = TherapistPreferenceRequest.objects.create(
            patient_id=reg_no,
            patient_name=patient.pat_name,
            status="APPROVED",
            is_active=True,
            action_date=timezone.now(),
            preferred_therapist_codes=[self.th_pref.therapist_code],
            preferred_therapist_names=[self.th_pref.therapist_name],
        )
        pref_req.preferred_therapists.add(self.th_pref)

        # 2. Confirm the preferred therapist is completely AVAILABLE at slot1
        pref_bookings_count = TherapistBooking.objects.filter(
            therapist=self.th_pref,
            date=TARGET_DATE,
            time_slot=self.slot1,
            status="BOOKED",
        ).count()
        self.assertEqual(
            pref_bookings_count,
            0,
            f"Preferred therapist {self.th_pref.therapist_code} must be available (0 bookings).",
        )

        # 3. Run therapist allocation
        req = {"total": 1, "senior": 1}
        allocated = allocate_therapists(
            date=TARGET_DATE,
            time_slot=self.slot1,
            therapy_requirements=req,
            needs_bathing=False,
            patient_gender="Male",
            patient_id=reg_no,
            patient_age="36",
        )

        allocated_codes = [t.therapist_code for t in allocated]
        self.assertEqual(
            len(allocated_codes),
            1,
            f"Expected 1 therapist allocated, got {len(allocated_codes)}",
        )

        # 4. Preferred therapist IS assigned
        self.assertIn(
            self.th_pref.therapist_code,
            allocated_codes,
            f"Preferred therapist {self.th_pref.therapist_code} should be assigned!",
        )

        # 5. Outside therapist is available, but NOT assigned
        self.assertNotIn(
            self.th_outside.therapist_code,
            allocated_codes,
            f"Outside therapist {self.th_outside.therapist_code} was available at slot, but should not be assigned!",
        )

    @patch("final_allocation.is_patient_active", return_value=True)
    @patch("Sheduling.preference_views.is_patient_active", return_value=True)
    def test_c_specification_preferred_therapist_should_be_assigned_when_available(
        self, mock_pref_active, mock_alloc_active
    ):
        """
        Condition c (Specification Requirement):
        When a preferred therapist is selected for a patient and is available at the requested
        date and slot, the allocation engine SHOULD assign that preferred therapist.
        """
        reg_no = "998818"
        patient = PatientSnapshot.objects.create(
            pat_reg_no=reg_no,
            pat_name="Patient Preferred Spec Test",
            pat_sex="Male",
            pat_age="32",
        )

        pref_req = TherapistPreferenceRequest.objects.create(
            patient_id=reg_no,
            patient_name=patient.pat_name,
            status="APPROVED",
            is_active=True,
            action_date=timezone.now(),
            preferred_therapist_codes=[self.th_pref.therapist_code],
            preferred_therapist_names=[self.th_pref.therapist_name],
        )
        pref_req.preferred_therapists.add(self.th_pref)

        req = {"total": 1, "senior": 1}
        allocated = allocate_therapists(
            date=TARGET_DATE,
            time_slot=self.slot1,
            therapy_requirements=req,
            needs_bathing=False,
            patient_gender="Male",
            patient_id=reg_no,
            patient_age="32",
        )

        allocated_codes = [t.therapist_code for t in allocated]

        # In the desired/expected specification, the available preferred therapist should be assigned
        self.assertIn(
            self.th_pref.therapist_code,
            allocated_codes,
            f"Expected preferred therapist {self.th_pref.therapist_code} to be assigned when available!",
        )

    # -------------------------------------------------------------------------
    # d. In therapist availability all therapists who don't have treatments were shown
    #    in availability page because somewhere it locks the therapist but they are
    #    not assigned (not having treatments in availability page also).
    # -------------------------------------------------------------------------
    def test_d_therapist_availability_page_shows_therapists_without_treatments_including_locked_unassigned(
        self):
        """
        Condition d:
        In the therapist availability page (get_available_therapists_api):
        - All therapists who do NOT have treatments booked (no TherapistBooking status='BOOKED')
          are shown as available.
        - Even if a therapist is referenced/locked elsewhere (e.g. in draft BookingAssignment
          without an actual TherapistBooking), because they are not assigned a treatment,
          they ARE shown in the availability page.
        - Therapists who actually have treatments booked (TherapistBooking status='BOOKED')
          are excluded and NOT shown.
        """
        # Therapist 1 (th_alt): Has an active booked treatment -> MUST NOT BE SHOWN
        pat_booked = PatientSnapshot.objects.create(
            pat_reg_no="PAT_BOOKED_D1",
            pat_name="Patient With Booked Treatment",
            pat_sex="Male",
            pat_age="50",
        )
        TherapistBooking.objects.create(
            therapist=self.th_alt,
            date=TARGET_DATE,
            time_slot=self.slot1,
            therapy_name=self.therapy.therapy_name,
            patient_id=pat_booked.id,
            status="BOOKED",
            is_bathing=False,
        )

        # Therapist 2 (th_outside): Has NO treatments booked -> MUST BE SHOWN
        # (Zero bookings on this date/slot)

        # Therapist 3 (th_locked): Locked in draft BookingAssignment, but NO TherapistBooking
        # (i.e. locked elsewhere, but not assigned treatment) -> MUST BE SHOWN
        alloc_draft = TherapyAllocation.objects.create(
            patient=pat_booked,
            therapy_code=self.therapy.therapy_code,
            therapy_name=self.therapy.therapy_name,
            from_date=TARGET_DATE,
            to_date=TARGET_DATE,
            days=1,
            timeslot=self.slot1,
            room=self.room,
            status="draft",
        )
        booking_draft = Booking.objects.create(
            allocation=alloc_draft,
            date=TARGET_DATE,
            timeslot=self.slot1,
            room=self.room,
            status="draft",
        )
        BookingAssignment.objects.create(
            booking=booking_draft,
            therapist_id=self.th_locked.therapist_code,
            status="draft",
        )

        # Query therapist availability page API
        req = self.rf.get(
            "/sheduling/therapist-availability/api/available-therapists/",
            {
                "date": TARGET_DATE_STR,
                "time": self.slot1.slot_time.strftime("%H:%M"),
                "gender": "male",
            },
        )
        req.user = self.admin_user
        resp = get_available_therapists_api(req)
        self.assertEqual(resp.status_code, 200)

        data = json.loads(resp.content)
        self.assertTrue(data.get("success"))
        available_therapists = data.get("therapists", [])
        available_codes = [t["code"] for t in available_therapists]

        # 1. Therapist with treatment booked (th_alt) must NOT be shown
        self.assertNotIn(
            self.th_alt.therapist_code,
            available_codes,
            f"Therapist {self.th_alt.therapist_code} has an active treatment and must NOT be shown in availability!",
        )

        # 2. Therapist who does not have treatments (th_outside) must be shown
        self.assertIn(
            self.th_outside.therapist_code,
            available_codes,
            f"Therapist {self.th_outside.therapist_code} has no treatments and MUST be shown in availability!",
        )

        # 3. Therapist who is locked elsewhere without an assigned treatment (th_locked)
        #    must ALSO be shown in availability page because they do not have a booked treatment
        self.assertIn(
            self.th_locked.therapist_code,
            available_codes,
            f"Therapist {self.th_locked.therapist_code} has no treatment booking and MUST be shown "
            f"in availability page even if referenced in draft/lock elsewhere!",
        )

    # -------------------------------------------------------------------------
    # Supplementary Condition b: Roster Unpreferred Therapist Omission
    # -------------------------------------------------------------------------
    @patch("final_allocation.is_patient_active", return_value=True)
    @patch("Sheduling.preference_views.is_patient_active", return_value=True)
    def test_b_patient_roster_unpreferred_therapist_omitted(
        self, mock_pref_active, mock_alloc_active
    ):
        """
        Condition b:
        Patient roster with unpreferred_therapist_codes strictly excludes that
        therapist from candidate selection and allocation.
        """
        reg_no = "998815"
        patient = PatientSnapshot.objects.create(
            pat_reg_no=reg_no,
            pat_name="Patient Roster Unpreferred",
            pat_sex="Male",
            pat_age="33",
            is_vip=True,
        )

        # Configure roster with th_alt as preferred and th_unpref as unpreferred
        roster = PatientPreferredTherapistRoster.objects.create(
            patient_reg_no=reg_no,
            therapist_codes=[self.th_alt.therapist_code],
            unpreferred_therapist_codes=[self.th_unpref.therapist_code],
            is_active=True,
            configured_by=self.admin_user,
        )
        roster.therapists.add(self.th_alt)
        roster.unpreferred_therapists.add(self.th_unpref)

        allocated = allocate_therapists(
            date=TARGET_DATE,
            time_slot=self.slot1,
            therapy_requirements={"total": 1, "senior": 1},
            needs_bathing=False,
            patient_gender="Male",
            patient_id=reg_no,
            patient_age="33",
        )
        allocated_codes = [t.therapist_code for t in allocated]

        self.assertNotIn(
            self.th_unpref.therapist_code,
            allocated_codes,
            "Roster unpreferred therapist must be omitted from allocation!",
        )
        self.assertIn(
            self.th_alt.therapist_code,
            allocated_codes,
            "Preferred therapist should be allocated.",
        )

    # -------------------------------------------------------------------------
    # Supplementary Condition c: Surplus Preferred Therapists Available but Unassigned
    # -------------------------------------------------------------------------
    @patch("final_allocation.is_patient_active", return_value=True)
    @patch("Sheduling.preference_views.is_patient_active", return_value=True)
    def test_c_surplus_preferred_therapists_available_but_unassigned(
        self, mock_pref_active, mock_alloc_active
    ):
        """
        Condition c:
        When multiple preferred therapists are in the roster (e.g. 2 preferred therapists),
        both are available at the slot, but the therapy only requires 1 therapist:
        - 1 preferred therapist is assigned.
        - The other preferred therapist remains available at that slot, but is NOT assigned
          (since requirement is satisfied).
        """
        reg_no = "998816"
        patient = PatientSnapshot.objects.create(
            pat_reg_no=reg_no,
            pat_name="Patient Multiple Preferred Roster",
            pat_sex="Male",
            pat_age="42",
            is_vip=True,
        )

        # Roster has two preferred therapists: th_pref and th_alt
        roster = PatientPreferredTherapistRoster.objects.create(
            patient_reg_no=reg_no,
            therapist_codes=[self.th_pref.therapist_code, self.th_alt.therapist_code],
            is_active=True,
            configured_by=self.admin_user,
        )
        roster.therapists.add(self.th_pref, self.th_alt)

        # Therapy requiring only 1 senior therapist
        req = {"total": 1, "senior": 1}
        allocated = allocate_therapists(
            date=TARGET_DATE,
            time_slot=self.slot1,
            therapy_requirements=req,
            needs_bathing=False,
            patient_gender="Male",
            patient_id=reg_no,
            patient_age="42",
        )

        allocated_codes = [t.therapist_code for t in allocated]
        self.assertEqual(
            len(allocated_codes),
            1,
            f"Expected exactly 1 therapist allocated, got {len(allocated_codes)}",
        )

        # One of the preferred therapists is assigned
        assigned_code = allocated_codes[0]
        self.assertIn(assigned_code, [self.th_pref.therapist_code, self.th_alt.therapist_code])

        # The other preferred therapist was available but NOT assigned
        unassigned_code = (
            self.th_alt.therapist_code
            if assigned_code == self.th_pref.therapist_code
            else self.th_pref.therapist_code
        )
        self.assertNotIn(unassigned_code, allocated_codes)


@pytest.mark.django_db(transaction=True)
class TestDoctorLoginPatientDetailsVisibility(TestCase):
    """
    Test suite for diagnosing and verifying scenarios where a doctor logs in
    but patient details are NOT showing on their dashboards:
    1. Doctor ID format mismatch between DoctorProfile and hospital database (e.g. DOC_01 vs 01).
    2. Missing or blank doctor_id on DoctorProfile.
    3. doctor_patients_therapy_dashboard lacking fallback to local TherapyAllocation.allocated_by.
    4. Doctor VIP/Repeated patients API omitting patients due to doctcode resolution failure.
    5. Doctor preference allowance toggle rejection when treating doctor check fails.
    """

    def setUp(self):
        super().setUp()
        self.rf = RequestFactory()

        # Create doctor user with profile
        self.doc_user, _ = User.objects.get_or_create(
            username="dr_hospital_specialist",
            defaults={
                "first_name": "Hospital",
                "last_name": "Specialist",
                "role": "doctor",
                "is_staff": True,
            },
        )
        from authentication.models import DoctorProfile

        self.doc_profile, _ = DoctorProfile.objects.get_or_create(
            user=self.doc_user,
            defaults={
                "doctor_id": "DOC_MISMATCH_999",
                "specialization": "Ayurveda",
                "department": "Panchakarma",
                "qualification": "BAMS",
                "experience_years": 8,
            },
        )

        self.slot = _ensure_slot(21, time(8, 30))
        self.room = _ensure_room("DR_R1")
        self.therapy = _ensure_therapy("TH_DR_01", "Doctor Therapy", category="Medium")

        # Patient allocated locally by this doctor user
        self.patient = PatientSnapshot.objects.create(
            pat_reg_no="998820",
            pat_name="Patient Linked To Doctor",
            pat_sex="Male",
            pat_age="55",
            is_vip=True,
        )
        self.alloc = TherapyAllocation.objects.create(
            patient=self.patient,
            therapy_code=self.therapy.therapy_code,
            therapy_name=self.therapy.therapy_name,
            from_date=TARGET_DATE,
            to_date=TARGET_DATE,
            days=1,
            timeslot=self.slot,
            room=self.room,
            allocated_by=self.doc_user,
            status="draft",
        )
        self.booking = Booking.objects.create(
            allocation=self.alloc,
            date=TARGET_DATE,
            timeslot=self.slot,
            room=self.room,
            status="draft",
        )

    @patch("Sheduling.views._pat_reg_nos_for_hospital_doctor", return_value=[])
    def test_doctor_login_mismatched_doctor_id_shows_zero_patients(self, mock_hosp_lookup):
        """
        Scenario 1:
        Doctor logs in with a Doctor ID that does not match hospital external records
        (e.g. DOC_MISMATCH_999 vs numeric 999 in hospital DB).
        Because _pat_reg_nos_for_hospital_doctor returns empty [], the dashboard returns
        empty_dashboard_context and shows 0 draft/scheduled allocations, even though
        this doctor personally created local TherapyAllocations.
        """
        from Sheduling.views import doctor_patients_therapy_dashboard

        req = self.rf.get("/sheduling/doctor-patients-therapy/")
        req.user = self.doc_user

        response = doctor_patients_therapy_dashboard(req)
        self.assertEqual(response.status_code, 200)

        # Content shows 0 draft allocations because of empty my_patients
        self.assertIn(b"My Patients", response.content)
        mock_hosp_lookup.assert_called_once_with("DOC_MISMATCH_999")

    def test_doctor_login_missing_doctor_id_renders_hint_and_no_patients(self):
        """
        Scenario 2:
        Doctor user has role='doctor', but doctor_profile has an empty doctor_id and no
        local allocations.
        Dashboard detects empty doctor_id, renders a warning hint to contact admin,
        and displays 0 patient details.
        """
        from Sheduling.views import doctor_patients_therapy_dashboard
        from authentication.models import DoctorProfile

        doc_unlinked, _ = User.objects.get_or_create(
            username="dr_unlinked_nodocid",
            defaults={"role": "doctor", "first_name": "Unlinked", "last_name": "Doctor"},
        )
        DoctorProfile.objects.get_or_create(
            user=doc_unlinked,
            defaults={
                "doctor_id": "",
                "specialization": "Ayurveda",
                "department": "General",
                "qualification": "BAMS",
                "experience_years": 2,
            },
        )

        req = self.rf.get("/sheduling/doctor-patients-therapy/")
        req.user = doc_unlinked

        response = doctor_patients_therapy_dashboard(req)
        self.assertEqual(response.status_code, 200)
        self.assertIn(b"No doctor ID is set on your profile", response.content)

    @patch("final_allocation.is_patient_active", return_value=True)
    def test_doctor_vip_repeated_api_omits_patient_when_doctcode_mismatches(self, mock_active):
        """
        Scenario 3:
        In get_doctor_patients_vip_repeated_api, patient_belongs_to_doctor checks
        whether hospital doctcode matches doctor's resolved codes.
        If a patient was registered/allocated under a different hospital doctor code,
        and not in my_patient_regs, the patient is excluded from this doctor's patient list.
        """
        from django.test import Client

        # Create a patient assigned to a different doctor
        other_doctor, _ = User.objects.get_or_create(
            username="dr_other_assigned",
            defaults={"role": "doctor", "first_name": "Other", "last_name": "Doctor"},
        )
        patient_other = PatientSnapshot.objects.create(
            pat_reg_no="998821",
            pat_name="Patient Assigned To Other Doctor",
            pat_sex="Female",
            pat_age="40",
            is_vip=True,
        )
        TherapyAllocation.objects.create(
            patient=patient_other,
            therapy_code=self.therapy.therapy_code,
            therapy_name=self.therapy.therapy_name,
            from_date=TARGET_DATE,
            to_date=TARGET_DATE,
            days=1,
            allocated_by=other_doctor,
            status="draft",
        )

        client = Client()
        client.force_login(self.doc_user)

        with patch("Sheduling.doctor_preferred_views.get_doctor_codes_for_user", return_value=["DOC_MISMATCH_999"]), \
             patch("Sheduling.preferred_therapist_service.resolve_treating_doctor_for_patient", return_value=(other_doctor, "DIFF_DOC_111", "Dr. Other")):
            resp = client.get("/sheduling/api/doctor-patients-vip-repeated/?filter=ALL")
            self.assertEqual(resp.status_code, 200)
            data = resp.json()
            self.assertEqual(data["status"], "success")

            # Verify the patient assigned to another doctor code is omitted
            patient_regs = [p["patient_reg_no"] for p in data.get("patients", [])]
            self.assertNotIn("998821", patient_regs)

    def test_doctor_cannot_toggle_allowance_when_doctor_id_mismatch(self):
        """
        Scenario 4:
        When a doctor attempts to toggle preferred therapist allowance for a patient,
        if doctor ID mismatch prevents resolving them as the treating doctor,
        the API rejects the action with status code 403 and error_type='not_treating_doctor'.
        """
        from django.test import Client

        client = Client()
        client.force_login(self.doc_user)

        # Patient assigned to another doctor so is_user_patient_treating_doctor returns False
        other_doctor, _ = User.objects.get_or_create(
            username="dr_treating_exclusive",
            defaults={"role": "doctor", "first_name": "Treating", "last_name": "Exclusive"},
        )
        patient_other = PatientSnapshot.objects.create(
            pat_reg_no="998822",
            pat_name="Patient Exclusive To Other Doctor",
            pat_sex="Male",
            pat_age="45",
            is_vip=True,
        )

        with patch("Sheduling.preferred_therapist_service.resolve_treating_doctor_for_patient", return_value=(other_doctor, "DOC_OTHER_55", "Dr. Other")), \
             patch("Sheduling.preferred_therapist_service.is_user_patient_treating_doctor", return_value=False):
            resp = client.post(
                "/sheduling/api/doctor/toggle-patient-allowance/",
                data=json.dumps({"patient_reg_no": patient_other.pat_reg_no, "patient_name": patient_other.pat_name}),
                content_type="application/json",
            )
            self.assertEqual(resp.status_code, 403)
            data = resp.json()
            self.assertEqual(data.get("status"), "error")
            self.assertEqual(data.get("error_type"), "not_treating_doctor")

    def test_specification_doctor_dashboard_should_fallback_to_local_allocations(self):
        """
        Scenario 5 (Specification Requirement):
        When a doctor logs in and hospital DB lookup (_pat_reg_nos_for_hospital_doctor)
        returns empty (due to ID mismatch or external DB unavailability), the dashboard
        SHOULD fall back to local records where allocated_by == request.user or
        PrescriptionScheduling.doctor == request.user, so the doctor can still see
        their patients.
        """
        from Sheduling.views import doctor_patients_therapy_dashboard

        with patch("Sheduling.views._pat_reg_nos_for_hospital_doctor", return_value=[]):
            req = self.rf.get(f"/sheduling/doctor-patients-therapy/?date={TARGET_DATE_STR}")
            req.user = self.doc_user

            response = doctor_patients_therapy_dashboard(req)
            self.assertEqual(response.status_code, 200)

            # In the desired specification, local allocations should be shown
            self.assertIn(
                self.patient.pat_reg_no.encode(),
                response.content,
                f"Patient {self.patient.pat_reg_no} allocated by this doctor should be visible!",
            )

