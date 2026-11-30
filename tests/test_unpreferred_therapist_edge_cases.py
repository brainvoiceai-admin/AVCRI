"""
Pytest Suite: Unpreferred Therapist Edge Cases & Safety Invariants

Covers:
1. Rescheduling continuity must exclude unpreferred therapists even if they were the therapist
   on the previous day (last_therapists).
2. Rescheduling grade substitution: when required grade therapist is unavailable (or excluded
   as unpreferred), higher/alternate grade therapists can be substituted, but unpreferred
   therapists remain strictly excluded.
3. Preemption displacement: when a VIP patient displaces a non-VIP patient's therapist,
   the displaced patient must NOT be reassigned an unpreferred therapist.
4. Emergency leave reassignment: when a therapist takes emergency leave, replacement
   therapist candidates must NOT include the patient's active unpreferred therapists.
5. Centralized booking persistence gatekeeper (create_therapist_booking_safe): must block
   booking an unpreferred therapist for a patient at the database write boundary.
6. Overlap resolution: if a therapist is listed in both preferred and unpreferred sets,
   unpreferred takes precedence and the therapist is removed from preferred.
"""

from datetime import date, time, timedelta
from unittest.mock import patch
import pytest
from django.contrib.auth import get_user_model
from django.test import TestCase

from allocation_engine.core.allocators.therapist_allocator import (
    RESCHEDULING_THERAPIST_CONFIG,
    SCHEDULING_THERAPIST_CONFIG,
    allocate_therapists,
    allocate_therapists_with_grade_substitution,
)
from allocation_engine.core.primitives.booking_persistence import (
    create_therapist_booking_safe,
)
from allocation_engine.rescheduling.leave_reassignment import process_reassignments
from masters.models import EmergencyLeave, SlotMaster, TherapistGrade, TherapistMaster, TherapyMaster
from Patient.models import (
    RoomName,
    Therapist as PatientTherapist,
    TherapistBooking,
    TreatmentRoom,
)
from Sheduling.models import (
    Booking,
    BookingAssignment,
    PatientSnapshot,
    TherapistPreferenceRequest,
    TherapyAllocation,
)
from Sheduling.preference_views import get_active_patient_therapist_preferences
from Sheduling.preferred_therapist_service import displace_non_vip_therapist_for_slot

User = get_user_model()

TARGET_DATE = date(2099, 12, 1)
TARGET_DATE_STR = TARGET_DATE.isoformat()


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
class TestUnpreferredTherapistEdgeCases(TestCase):
    """
    Test suite verifying edge cases for unpreferred therapist handling across
    continuity in rescheduling, grade substitution, preemption displacement,
    emergency leave reassignment, database persistence, and preference overlap.
    """

    def setUp(self):
        self.slot1 = _ensure_slot(1, time(8, 0))
        self.slot2 = _ensure_slot(2, time(9, 0))

        self.grade_super = _ensure_grade("Super Senior Therapist", 1)
        self.grade_senior = _ensure_grade("Senior Therapist", 2)
        self.grade_junior = _ensure_grade("Junior Therapist", 3)
        self.grade_trainee = _ensure_grade("Trainee Therapist", 4)

        # Therapists
        self.th_senior_pref = _ensure_therapist("TH_EDGE_PREF", "Edge Pref", "Male", self.grade_senior, "EMP_EP")
        self.th_senior_unpref = _ensure_therapist("TH_EDGE_UNPREF", "Edge Unpref", "Male", self.grade_senior, "EMP_EU")
        self.th_senior_alt = _ensure_therapist("TH_EDGE_ALT", "Edge Alt Senior", "Male", self.grade_senior, "EMP_EA")
        self.th_junior_unpref = _ensure_therapist("TH_EDGE_JUN_UNP", "Edge Junior Unpref", "Male", self.grade_junior, "EMP_EJU")
        self.th_junior_alt = _ensure_therapist("TH_EDGE_JUN_ALT", "Edge Junior Alt", "Male", self.grade_junior, "EMP_EJA")

        # Patients with numeric identifiers
        self.patient_a = PatientSnapshot.objects.create(
            pat_reg_no="100101",
            pat_name="Patient Edge Alpha",
            pat_sex="Male",
            pat_age="35",
            is_vip=False,
        )
        self.patient_b = PatientSnapshot.objects.create(
            pat_reg_no="100102",
            pat_name="Patient Edge Beta",
            pat_sex="Male",
            pat_age="40",
            is_vip=False,
        )
        self.patient_vip = PatientSnapshot.objects.create(
            pat_reg_no="100103",
            pat_name="Patient Edge VIP",
            pat_sex="Male",
            pat_age="50",
            is_vip=True,
        )

        self.therapy_senior_1 = _ensure_therapy(
            "THY_SENIOR_1", "Senior Therapy 1", grade_counts={"senior": 1}
        )
        self.therapy_junior_1 = _ensure_therapy(
            "THY_JUNIOR_1", "Junior Therapy 1", grade_counts={"junior": 1}
        )

        self.doc_user, _ = User.objects.get_or_create(
            username="dr_edge_test", defaults={"email": "dr_edge@example.com"}
        )

    def test_rescheduling_unpreferred_excluded_even_with_continuity(self):
        """
        Test 1: In rescheduling mode (RESCHEDULING_THERAPIST_CONFIG), if an unpreferred
        therapist was assigned previously (in last_therapists), they MUST be excluded
        from reallocation, and an alternative available therapist must be selected.
        """
        # Register TH_EDGE_UNPREF as unpreferred for patient_a
        TherapistPreferenceRequest.objects.create(
            patient_id=self.patient_a.pat_reg_no,
            patient_name=self.patient_a.pat_name,
            unpreferred_therapist_codes=[self.th_senior_unpref.therapist_code],
            status="APPROVED",
            is_active=True,
            approved_by=self.doc_user,
        )

        # Allocate in rescheduling mode with continuity passing the unpreferred therapist
        reqs = {"senior": 1, "total": 1, "therapy_name": self.therapy_senior_1.therapy_name}
        allocated = allocate_therapists(
            date=TARGET_DATE,
            time_slot=self.slot1,
            therapy_requirements=reqs,
            last_therapists=[self.th_senior_unpref.therapist_code],
            patient_gender="Male",
            patient_id=self.patient_a.pat_reg_no,
            config=RESCHEDULING_THERAPIST_CONFIG,
        )

        allocated_codes = [t.therapist_code for t in allocated]
        self.assertNotIn(
            self.th_senior_unpref.therapist_code,
            allocated_codes,
            "Unpreferred therapist MUST be excluded even when passed in last_therapists during rescheduling!",
        )
        self.assertTrue(len(allocated) >= 1, "An alternative therapist should be allocated")
        self.assertIn(allocated[0].therapist_code, [self.th_senior_pref.therapist_code, self.th_senior_alt.therapist_code])

    def test_rescheduling_grade_substitution_allows_other_grade_but_excludes_unpreferred(self):
        """
        Test 2: When required grade therapist (e.g. Junior) is not available or is unpreferred,
        the scheduler can substitute another grade (e.g. Senior), but unpreferred therapists
        remain strictly excluded.
        """
        # Patient requires Junior therapist.
        # Only Junior therapist available is th_junior_unpref, who is UNPREFERRED.
        # An alternative Senior therapist (th_senior_alt) is available.
        TherapistPreferenceRequest.objects.create(
            patient_id=self.patient_a.pat_reg_no,
            patient_name=self.patient_a.pat_name,
            unpreferred_therapist_codes=[self.th_junior_unpref.therapist_code],
            status="APPROVED",
            is_active=True,
            approved_by=self.doc_user,
        )

        # Make th_junior_alt busy so only th_junior_unpref would be the junior candidate
        alloc_dummy = TherapyAllocation.objects.create(
            patient=self.patient_b,
            therapy_name="Dummy",
            from_date=TARGET_DATE,
            to_date=TARGET_DATE,
            days=1,
            timeslot=self.slot1,
        )
        TherapistBooking.objects.create(
            therapist=self.th_junior_alt,
            date=TARGET_DATE,
            time_slot=self.slot1,
            status="BOOKED",
            visit=alloc_dummy,
            patient_id=int(self.patient_b.pat_reg_no),
        )

        reqs = {"junior": 1, "total": 1, "therapy_name": self.therapy_junior_1.therapy_name}
        allocated = allocate_therapists_with_grade_substitution(
            date=TARGET_DATE,
            time_slot=self.slot1,
            therapy_requirements=reqs,
            patient_gender="Male",
            patient_id=self.patient_a.pat_reg_no,
        )

        allocated_codes = [t.therapist_code for t in allocated]
        self.assertNotIn(
            self.th_junior_unpref.therapist_code,
            allocated_codes,
            "Unpreferred junior therapist MUST NOT be selected even if they are the only junior!",
        )
        # Grade substitution should substitute an available Senior therapist
        self.assertTrue(len(allocated) >= 1, "Grade substitution should succeed with available senior therapist")
        self.assertIn(allocated[0].therapist_grade.name, ["Senior Therapist", "Super Senior Therapist"])

    def test_vip_displacement_does_not_assign_unpreferred_therapist_to_displaced_patient(self):
        """
        Test 3: When a VIP patient preemption displaces a non-VIP patient's booking,
        the displaced patient must NOT be reassigned to a therapist they designated as unpreferred.
        """
        # Patient B (non-VIP) is booked with th_senior_pref
        alloc_b = TherapyAllocation.objects.create(
            patient=self.patient_b,
            therapy_name=self.therapy_senior_1.therapy_name,
            from_date=TARGET_DATE,
            to_date=TARGET_DATE,
            days=1,
            timeslot=self.slot1,
        )
        tb_b = TherapistBooking.objects.create(
            therapist=self.th_senior_pref,
            date=TARGET_DATE,
            time_slot=self.slot1,
            status="BOOKED",
            visit=alloc_b,
            patient_id=int(self.patient_b.pat_reg_no),
        )
        booking_b = Booking.objects.create(
            allocation=alloc_b,
            date=TARGET_DATE,
            timeslot=self.slot1,
            status="scheduled",
        )
        BookingAssignment.objects.create(
            booking=booking_b,
            therapist=PatientTherapist.objects.get(therapist_code=self.th_senior_pref.therapist_code),
            booking_date=TARGET_DATE,
            booking_timeslot=self.slot1,
            status="assigned",
        )

        # Patient B has designated th_senior_unpref as UNPREFERRED
        TherapistPreferenceRequest.objects.create(
            patient_id=self.patient_b.pat_reg_no,
            patient_name=self.patient_b.pat_name,
            unpreferred_therapist_codes=[self.th_senior_unpref.therapist_code],
            status="APPROVED",
            is_active=True,
            approved_by=self.doc_user,
        )

        # VIP preemption: VIP wants th_senior_pref at this slot
        displace_non_vip_therapist_for_slot(
            therapist_obj=self.th_senior_pref,
            target_date=TARGET_DATE,
            slot_obj=self.slot1,
        )

        # Verify that th_senior_pref was released from Patient B
        tb_after = TherapistBooking.objects.filter(
            visit=alloc_b,
            date=TARGET_DATE,
            time_slot=self.slot1,
            status="BOOKED",
        ).first()

        if tb_after and tb_after.therapist:
            self.assertNotEqual(
                tb_after.therapist.therapist_code,
                self.th_senior_unpref.therapist_code,
                "Displaced non-VIP patient must NOT be assigned their unpreferred therapist!",
            )
            self.assertEqual(
                tb_after.therapist.therapist_code,
                self.th_senior_alt.therapist_code,
                "Displaced non-VIP patient should be assigned the alternative non-unpreferred therapist",
            )

    def test_emergency_leave_reassignment_excludes_unpreferred_therapist(self):
        """
        Test 4: When a therapist takes emergency leave and process_reassignments runs,
        replacement candidates must NOT include the patient's active unpreferred therapist.
        """
        # Patient A has a booking with th_senior_pref
        alloc_a = TherapyAllocation.objects.create(
            patient=self.patient_a,
            therapy_name=self.therapy_senior_1.therapy_name,
            from_date=TARGET_DATE,
            to_date=TARGET_DATE,
            days=1,
            timeslot=self.slot1,
        )
        tb_a = TherapistBooking.objects.create(
            therapist=self.th_senior_pref,
            date=TARGET_DATE,
            time_slot=self.slot1,
            status="BOOKED",
            visit=alloc_a,
            patient_id=int(self.patient_a.pat_reg_no),
        )
        booking_a = Booking.objects.create(
            allocation=alloc_a,
            date=TARGET_DATE,
            timeslot=self.slot1,
            status="scheduled",
        )
        BookingAssignment.objects.create(
            booking=booking_a,
            therapist=PatientTherapist.objects.get(therapist_code=self.th_senior_pref.therapist_code),
            booking_date=TARGET_DATE,
            booking_timeslot=self.slot1,
            status="assigned",
        )

        # Patient A designated th_senior_unpref as UNPREFERRED
        TherapistPreferenceRequest.objects.create(
            patient_id=self.patient_a.pat_reg_no,
            patient_name=self.patient_a.pat_name,
            unpreferred_therapist_codes=[self.th_senior_unpref.therapist_code],
            status="APPROVED",
            is_active=True,
            approved_by=self.doc_user,
        )

        # th_senior_pref takes EmergencyLeave
        EmergencyLeave.objects.create(
            leave_id="EL_EDGE_01",
            therapist=self.th_senior_pref,
            employee_code=self.th_senior_pref.employee_code,
            from_date=TARGET_DATE,
            to_date=TARGET_DATE,
        )

        # Run emergency leave reassignment
        summary = process_reassignments(target_date=TARGET_DATE, dry_run=False)

        # Check the newly assigned therapist for booking_a
        tb_a.refresh_from_db()
        self.assertNotEqual(
            tb_a.therapist.therapist_code,
            self.th_senior_unpref.therapist_code,
            "Emergency reassignment must NOT assign the patient's unpreferred therapist!",
        )
        self.assertEqual(
            tb_a.therapist.therapist_code,
            self.th_senior_alt.therapist_code,
            "Emergency reassignment should select the alternative available therapist",
        )

    def test_create_therapist_booking_safe_blocks_unpreferred_therapist(self):
        """
        Test 5: Centralized persistence boundary (create_therapist_booking_safe)
        must block creating a TherapistBooking if the therapist is unpreferred for the patient.
        """
        TherapistPreferenceRequest.objects.create(
            patient_id=self.patient_a.pat_reg_no,
            patient_name=self.patient_a.pat_name,
            unpreferred_therapist_codes=[self.th_senior_unpref.therapist_code],
            status="APPROVED",
            is_active=True,
            approved_by=self.doc_user,
        )

        alloc_a = TherapyAllocation.objects.create(
            patient=self.patient_a,
            therapy_name=self.therapy_senior_1.therapy_name,
            from_date=TARGET_DATE,
            to_date=TARGET_DATE,
            days=1,
            timeslot=self.slot1,
        )

        # Attempt to create booking for unpreferred therapist
        tb, created = create_therapist_booking_safe(
            therapist=self.th_senior_unpref,
            date=TARGET_DATE,
            time_slot=self.slot1,
            therapy_name=self.therapy_senior_1.therapy_name,
            patient_id=self.patient_a.pat_reg_no,
            visit=alloc_a,
        )

        self.assertIsNone(tb, "create_therapist_booking_safe should return None for unpreferred therapist")
        self.assertFalse(created, "Booking creation should be rejected")
        self.assertFalse(
            TherapistBooking.objects.filter(
                therapist=self.th_senior_unpref,
                patient_id=int(self.patient_a.pat_reg_no),
                date=TARGET_DATE,
            ).exists(),
            "No DB record should be created for an unpreferred therapist booking!",
        )

    def test_preference_overlap_resolution_unpreferred_overrides_preferred(self):
        """
        Test 6: Overlap handling - if a therapist is listed in both preferred and
        unpreferred sets, unpreferred must take precedence and the code must be removed
        from the preferred set.
        """
        TherapistPreferenceRequest.objects.create(
            patient_id=self.patient_a.pat_reg_no,
            patient_name=self.patient_a.pat_name,
            preferred_therapist_codes=[self.th_senior_pref.therapist_code, self.th_senior_unpref.therapist_code],
            unpreferred_therapist_codes=[self.th_senior_unpref.therapist_code],
            status="APPROVED",
            is_active=True,
            approved_by=self.doc_user,
        )

        pref_set, unpref_set = get_active_patient_therapist_preferences(self.patient_a.pat_reg_no)

        self.assertIn(self.th_senior_unpref.therapist_code, unpref_set, "Therapist must be in unpreferred set")
        self.assertNotIn(
            self.th_senior_unpref.therapist_code,
            pref_set,
            "Therapist present in unpreferred set MUST NOT be in preferred set (unpreferred overrides preferred)!",
        )
        self.assertIn(self.th_senior_pref.therapist_code, pref_set, "Purely preferred therapist remains in preferred set")
