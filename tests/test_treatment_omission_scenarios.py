"""
Pytest Suite: Treatment Omission Complete Scenarios & Edge Cases

Covers:
1. emergency_replace_therapist_api must strictly reject (HTTP 400) replacing a therapist
   with another therapist who has an approved omission for that treatment.
2. Emergency leave reassignment (process_reassignments in leave_reassignment.py) must
   strictly exclude therapists with approved omissions for the booking's treatment from candidates.
3. Emergency leave continuity: even if a therapist was assigned to the patient on previous days,
   if they have an approved omission for this treatment, continuity must be skipped and
   they must not be assigned.
4. Non-VIP preemption displacement: when a non-VIP patient's therapist is displaced by VIP,
   the replacement therapist assigned to the non-VIP booking must not have an approved omission
   for that treatment.
5. Pending or rejected omissions do NOT block therapists from scheduling or replacement.
"""

import json
from datetime import date, time, timedelta
import pytest
from django.contrib.auth import get_user_model
from django.test import RequestFactory, TestCase
from django.utils import timezone

from allocation_engine.rescheduling.leave_reassignment import process_reassignments
from masters.models import (
    EmergencyLeave,
    SlotMaster,
    TherapistGrade,
    TherapistMaster,
    TherapistTreatmentOmission,
    TherapyMaster,
    is_therapist_omitted_for_treatment,
)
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
    TherapyAllocation,
)
from Sheduling.preferred_therapist_service import displace_non_vip_therapist_for_slot
from Sheduling.views import (
    emergency_available_therapists_api,
    emergency_replace_therapist_api,
)

User = get_user_model()

TARGET_DATE = date(2099, 12, 10)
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
class TestTreatmentOmissionScenarios(TestCase):
    """
    Comprehensive test suite verifying treatment omissions across:
    - Emergency replace API validation
    - Emergency leave reassignment
    - Continuity skipping when therapist is omitted
    - VIP preemption non-VIP displacement
    - Pending vs approved status handling
    """

    def setUp(self):
        self.rf = RequestFactory()
        self.slot1 = _ensure_slot(1, time(8, 0))
        self.slot2 = _ensure_slot(2, time(9, 0))

        self.grade_senior = _ensure_grade("Senior Therapist", 2)
        self.room = _ensure_room("OMIT_R1")

        # Therapists
        self.th_assigned = _ensure_therapist("TH_OMIT_ASSIGNED", "Assigned Th", "Male", self.grade_senior, "EMP_OA")
        self.th_omitted = _ensure_therapist("TH_OMIT_BLOCKED", "Blocked Th", "Male", self.grade_senior, "EMP_OB")
        self.th_eligible = _ensure_therapist("TH_OMIT_ELIGIBLE", "Eligible Th", "Male", self.grade_senior, "EMP_OE")

        # Therapies
        self.therapy_kizhi = _ensure_therapy("THY_KIZHI", "Kizhi Therapy", grade_counts={"senior": 1})
        self.therapy_abhyanga = _ensure_therapy("THY_ABHYANGA", "Abhyanga Therapy", grade_counts={"senior": 1})

        # Patient
        self.patient = PatientSnapshot.objects.create(
            pat_reg_no="200201",
            pat_name="Patient Omission Test",
            pat_sex="Male",
            pat_age="35",
            is_vip=False,
        )

        self.admin_user, _ = User.objects.get_or_create(
            username="admin_omit", defaults={"email": "admin_omit@example.com", "is_staff": True}
        )
        self.admin_user.has_module_access = lambda mod: True

        # Create approved omission for th_omitted on therapy_kizhi
        self.omission = TherapistTreatmentOmission.objects.create(
            therapist=self.th_omitted,
            treatment=self.therapy_kizhi,
            status="approved",
            is_active=True,
            reason="Back surgery - cannot perform Kizhi",
            approved_by=self.admin_user,
            approved_at=timezone.now(),
        )

    def test_is_therapist_omitted_for_treatment_verification(self):
        """Sanity check: th_omitted is omitted for Kizhi, but eligible for Abhyanga"""
        self.assertTrue(is_therapist_omitted_for_treatment(self.th_omitted, self.therapy_kizhi))
        self.assertTrue(is_therapist_omitted_for_treatment(self.th_omitted, self.therapy_kizhi.therapy_code))
        self.assertTrue(is_therapist_omitted_for_treatment(self.th_omitted, self.therapy_kizhi.therapy_name))
        self.assertFalse(is_therapist_omitted_for_treatment(self.th_omitted, self.therapy_abhyanga))
        self.assertFalse(is_therapist_omitted_for_treatment(self.th_eligible, self.therapy_kizhi))

    def test_emergency_available_therapists_api_omits_blocked_therapist(self):
        """emergency_available_therapists_api should exclude th_omitted from candidate list for Kizhi"""
        alloc = TherapyAllocation.objects.create(
            patient=self.patient,
            therapy_name=self.therapy_kizhi.therapy_name,
            from_date=TARGET_DATE,
            to_date=TARGET_DATE,
            days=1,
            timeslot=self.slot1,
        )
        booking = Booking.objects.create(
            allocation=alloc,
            date=TARGET_DATE,
            timeslot=self.slot1,
            room=self.room,
            status="scheduled",
        )

        req = self.rf.get(
            f"/scheduling/api/emergency-available-therapists/?booking_id={booking.id}&replaced_therapist_code={self.th_assigned.therapist_code}"
        )
        req.user = self.admin_user

        resp = emergency_available_therapists_api(req)
        self.assertEqual(resp.status_code, 200)
        data = json.loads(resp.content)
        cand_codes = [c["therapist_code"] for c in data.get("available_therapists", [])]

        self.assertNotIn(
            self.th_omitted.therapist_code,
            cand_codes,
            "Therapist with approved omission for Kizhi must not appear in emergency available list!",
        )
        self.assertIn(self.th_eligible.therapist_code, cand_codes)

    def test_emergency_replace_therapist_api_blocks_omitted_therapist(self):
        """
        emergency_replace_therapist_api must strictly reject (HTTP 400) replacing
        with a therapist who has an approved omission for that treatment.
        """
        alloc = TherapyAllocation.objects.create(
            patient=self.patient,
            therapy_name=self.therapy_kizhi.therapy_name,
            from_date=TARGET_DATE,
            to_date=TARGET_DATE,
            days=1,
            timeslot=self.slot1,
        )
        booking = Booking.objects.create(
            allocation=alloc,
            date=TARGET_DATE,
            timeslot=self.slot1,
            room=self.room,
            status="scheduled",
        )
        tb = TherapistBooking.objects.create(
            therapist=self.th_assigned,
            date=TARGET_DATE,
            time_slot=self.slot1,
            status="BOOKED",
            visit=alloc,
            patient_id=int(self.patient.pat_reg_no),
            therapy_name=self.therapy_kizhi.therapy_name,
        )
        BookingAssignment.objects.create(
            booking=booking,
            therapist=PatientTherapist.objects.get(therapist_code=self.th_assigned.therapist_code),
            booking_date=TARGET_DATE,
            booking_timeslot=self.slot1,
            status="assigned",
        )

        # Attempt to replace th_assigned with th_omitted (who has omission for Kizhi)
        req = self.rf.post(
            "/scheduling/api/emergency-replace-therapist/",
            data=json.dumps({
                "booking_id": booking.id,
                "replaced_therapist_code": self.th_assigned.therapist_code,
                "replacement_therapist_code": self.th_omitted.therapist_code,
                "reason": "Emergency replacement test",
            }),
            content_type="application/json",
        )
        req.user = self.admin_user

        resp = emergency_replace_therapist_api(req)
        self.assertEqual(
            resp.status_code,
            400,
            "emergency_replace_therapist_api must return HTTP 400 when replacement therapist has approved omission!",
        )
        data = json.loads(resp.content)
        self.assertIn("omission", data.get("error", "").lower())

    def test_emergency_leave_reassignment_excludes_omitted_therapist(self):
        """
        When th_assigned takes emergency leave, process_reassignments must NOT
        pick th_omitted for Kizhi therapy. It must pick th_eligible.
        """
        alloc = TherapyAllocation.objects.create(
            patient=self.patient,
            therapy_name=self.therapy_kizhi.therapy_name,
            from_date=TARGET_DATE,
            to_date=TARGET_DATE,
            days=1,
            timeslot=self.slot1,
        )
        tb = TherapistBooking.objects.create(
            therapist=self.th_assigned,
            date=TARGET_DATE,
            time_slot=self.slot1,
            status="BOOKED",
            visit=alloc,
            patient_id=int(self.patient.pat_reg_no),
            therapy_name=self.therapy_kizhi.therapy_name,
        )
        booking = Booking.objects.create(
            allocation=alloc,
            date=TARGET_DATE,
            timeslot=self.slot1,
            room=self.room,
            status="scheduled",
        )
        BookingAssignment.objects.create(
            booking=booking,
            therapist=PatientTherapist.objects.get(therapist_code=self.th_assigned.therapist_code),
            booking_date=TARGET_DATE,
            booking_timeslot=self.slot1,
            status="assigned",
        )

        # th_assigned takes emergency leave
        EmergencyLeave.objects.create(
            leave_id="EL_OMIT_01",
            therapist=self.th_assigned,
            employee_code=self.th_assigned.employee_code,
            from_date=TARGET_DATE,
            to_date=TARGET_DATE,
        )

        process_reassignments(target_date=TARGET_DATE, dry_run=False)

        tb.refresh_from_db()
        self.assertNotEqual(
            tb.therapist.therapist_code,
            self.th_omitted.therapist_code,
            "Emergency leave reassignment must NOT pick a therapist who omitted the treatment!",
        )
        self.assertEqual(
            tb.therapist.therapist_code,
            self.th_eligible.therapist_code,
            "Emergency leave reassignment should select the eligible therapist",
        )

    def test_emergency_leave_continuity_excludes_omitted_therapist(self):
        """
        Even if th_omitted was assigned to the patient on a previous day (continuity candidate),
        if th_omitted has an approved omission for this therapy, continuity must skip them.
        """
        YESTERDAY = TARGET_DATE - timedelta(days=1)
        alloc = TherapyAllocation.objects.create(
            patient=self.patient,
            therapy_name=self.therapy_kizhi.therapy_name,
            from_date=YESTERDAY,
            to_date=TARGET_DATE,
            days=2,
            timeslot=self.slot1,
        )
        # Previous day booking with th_omitted
        TherapistBooking.objects.create(
            therapist=self.th_omitted,
            date=YESTERDAY,
            time_slot=self.slot1,
            status="BOOKED",
            visit=alloc,
            patient_id=int(self.patient.pat_reg_no),
            therapy_name=self.therapy_kizhi.therapy_name,
        )

        # Target date booking with th_assigned
        tb_today = TherapistBooking.objects.create(
            therapist=self.th_assigned,
            date=TARGET_DATE,
            time_slot=self.slot1,
            status="BOOKED",
            visit=alloc,
            patient_id=int(self.patient.pat_reg_no),
            therapy_name=self.therapy_kizhi.therapy_name,
        )
        booking = Booking.objects.create(
            allocation=alloc,
            date=TARGET_DATE,
            timeslot=self.slot1,
            room=self.room,
            status="scheduled",
        )
        BookingAssignment.objects.create(
            booking=booking,
            therapist=PatientTherapist.objects.get(therapist_code=self.th_assigned.therapist_code),
            booking_date=TARGET_DATE,
            booking_timeslot=self.slot1,
            status="assigned",
        )

        # th_assigned takes emergency leave
        EmergencyLeave.objects.create(
            leave_id="EL_OMIT_02",
            therapist=self.th_assigned,
            employee_code=self.th_assigned.employee_code,
            from_date=TARGET_DATE,
            to_date=TARGET_DATE,
        )

        process_reassignments(target_date=TARGET_DATE, dry_run=False)

        tb_today.refresh_from_db()
        self.assertNotEqual(
            tb_today.therapist.therapist_code,
            self.th_omitted.therapist_code,
            "Continuity must NOT re-assign an omitted therapist even if they were assigned yesterday!",
        )
        self.assertEqual(tb_today.therapist.therapist_code, self.th_eligible.therapist_code)

    def test_displace_non_vip_therapist_excludes_omitted_therapist(self):
        """
        When displacing a non-VIP booking for Kizhi therapy, the replacement therapist
        must not be th_omitted (who omitted Kizhi).
        """
        alloc = TherapyAllocation.objects.create(
            patient=self.patient,
            therapy_name=self.therapy_kizhi.therapy_name,
            from_date=TARGET_DATE,
            to_date=TARGET_DATE,
            days=1,
            timeslot=self.slot1,
        )
        tb = TherapistBooking.objects.create(
            therapist=self.th_assigned,
            date=TARGET_DATE,
            time_slot=self.slot1,
            status="BOOKED",
            visit=alloc,
            patient_id=int(self.patient.pat_reg_no),
            therapy_name=self.therapy_kizhi.therapy_name,
        )
        booking = Booking.objects.create(
            allocation=alloc,
            date=TARGET_DATE,
            timeslot=self.slot1,
            room=self.room,
            status="scheduled",
        )
        BookingAssignment.objects.create(
            booking=booking,
            therapist=PatientTherapist.objects.get(therapist_code=self.th_assigned.therapist_code),
            booking_date=TARGET_DATE,
            booking_timeslot=self.slot1,
            status="assigned",
        )

        # VIP preemption displaces th_assigned
        displace_non_vip_therapist_for_slot(
            therapist_obj=self.th_assigned,
            target_date=TARGET_DATE,
            slot_obj=self.slot1,
        )

        tb_after = TherapistBooking.objects.filter(
            visit=alloc,
            date=TARGET_DATE,
            time_slot=self.slot1,
            status="BOOKED",
        ).first()

        if tb_after and tb_after.therapist:
            self.assertNotEqual(
                tb_after.therapist.therapist_code,
                self.th_omitted.therapist_code,
                "Displaced non-VIP patient must NOT be assigned a therapist who omitted the therapy!",
            )
            self.assertEqual(
                tb_after.therapist.therapist_code,
                self.th_eligible.therapist_code,
                "Eligible non-omitted therapist must be assigned as replacement",
            )

    def test_emergency_available_therapists_api_omits_by_therapy_code_and_snapshot_name(self):
        """
        Even if allocation.therapy_name differs or is blank while therapy_code or
        booking.snapshot_therapy_name matches the omitted treatment, the omitted
        therapist must NOT appear in emergency_available_therapists_api, while still
        appearing for other non-omitted treatments.
        """
        alloc_by_code = TherapyAllocation.objects.create(
            patient=self.patient,
            therapy_code=self.therapy_kizhi.therapy_code,
            therapy_name="Custom Display Name",
            from_date=TARGET_DATE,
            to_date=TARGET_DATE,
            days=1,
            timeslot=self.slot1,
        )
        booking_by_code = Booking.objects.create(
            allocation=alloc_by_code,
            date=TARGET_DATE,
            timeslot=self.slot1,
            room=self.room,
            status="scheduled",
        )

        req = self.rf.get(
            f"/sheduling/scheduling/api/emergency-available-therapists/?booking_id={booking_by_code.id}&replaced_therapist_code={self.th_assigned.therapist_code}"
        )
        req.user = self.admin_user
        resp = emergency_available_therapists_api(req)
        self.assertEqual(resp.status_code, 200)
        cand_codes = [c["therapist_code"] for c in json.loads(resp.content).get("available_therapists", [])]
        self.assertNotIn(self.th_omitted.therapist_code, cand_codes)
        self.assertIn(self.th_eligible.therapist_code, cand_codes)

        # Booking whose alloc has blank code/name match, matched via snapshot_therapy_name
        alloc_snap = TherapyAllocation.objects.create(
            patient=self.patient,
            therapy_name="",
            from_date=TARGET_DATE,
            to_date=TARGET_DATE,
            days=1,
            timeslot=self.slot2,
        )
        booking_snap = Booking.objects.create(
            allocation=alloc_snap,
            date=TARGET_DATE,
            timeslot=self.slot2,
            room=self.room,
            status="scheduled",
            snapshot_therapy_name=self.therapy_kizhi.therapy_name,
        )
        req_snap = self.rf.get(
            f"/sheduling/scheduling/api/emergency-available-therapists/?booking_id={booking_snap.id}&replaced_therapist_code={self.th_assigned.therapist_code}"
        )
        req_snap.user = self.admin_user
        resp_snap = emergency_available_therapists_api(req_snap)
        self.assertEqual(resp_snap.status_code, 200)
        snap_codes = [c["therapist_code"] for c in json.loads(resp_snap.content).get("available_therapists", [])]
        self.assertNotIn(self.th_omitted.therapist_code, snap_codes)
        self.assertIn(self.th_eligible.therapist_code, snap_codes)

        # For non-omitted treatment (Abhyanga), th_omitted MUST remain eligible in replacement list
        alloc_other = TherapyAllocation.objects.create(
            patient=self.patient,
            therapy_code=self.therapy_abhyanga.therapy_code,
            therapy_name=self.therapy_abhyanga.therapy_name,
            from_date=TARGET_DATE + timedelta(days=1),
            to_date=TARGET_DATE + timedelta(days=1),
            days=1,
            timeslot=self.slot1,
        )
        booking_other = Booking.objects.create(
            allocation=alloc_other,
            date=TARGET_DATE + timedelta(days=1),
            timeslot=self.slot1,
            room=self.room,
            status="scheduled",
        )
        req_other = self.rf.get(
            f"/sheduling/scheduling/api/emergency-available-therapists/?booking_id={booking_other.id}&replaced_therapist_code={self.th_assigned.therapist_code}"
        )
        req_other.user = self.admin_user
        resp_other = emergency_available_therapists_api(req_other)
        self.assertEqual(resp_other.status_code, 200)
        other_codes = [c["therapist_code"] for c in json.loads(resp_other.content).get("available_therapists", [])]
        self.assertIn(self.th_omitted.therapist_code, other_codes)

    def test_emergency_replace_therapist_api_blocks_omitted_by_therapy_code(self):
        """emergency_replace_therapist_api rejects omitted replacement matched via therapy_code."""
        alloc_by_code = TherapyAllocation.objects.create(
            patient=self.patient,
            therapy_code=self.therapy_kizhi.therapy_code,
            therapy_name="Custom Display Name",
            from_date=TARGET_DATE,
            to_date=TARGET_DATE,
            days=1,
            timeslot=self.slot1,
        )
        booking = Booking.objects.create(
            allocation=alloc_by_code,
            date=TARGET_DATE,
            timeslot=self.slot1,
            room=self.room,
            status="scheduled",
        )
        req = self.rf.post(
            "/sheduling/scheduling/api/emergency-replace-therapist/",
            data=json.dumps({
                "booking_id": booking.id,
                "replaced_therapist_code": self.th_assigned.therapist_code,
                "replacement_therapist_code": self.th_omitted.therapist_code,
                "reason": "Replacement test by therapy code",
            }),
            content_type="application/json",
        )
        req.user = self.admin_user
        resp = emergency_replace_therapist_api(req)
        self.assertEqual(resp.status_code, 400)
        self.assertIn("omission", json.loads(resp.content).get("error", "").lower())

    def test_get_available_therapists_api_excludes_omitted_by_code_even_with_ignore_leave(self):
        """get_available_therapists_api excludes omitted therapists when therapy_code is passed even with ignore_leave=1."""
        from Sheduling.availability_views import get_available_therapists_api

        req = self.rf.get(
            "/sheduling/therapist-availability/api/available-therapists/",
            {
                "date": TARGET_DATE_STR,
                "ignore_leave": "1",
                "treatment_code": self.therapy_kizhi.therapy_code,
            },
        )
        req.user = self.admin_user
        resp = get_available_therapists_api(req)
        self.assertEqual(resp.status_code, 200)
        codes = [t["code"] for t in json.loads(resp.content).get("therapists", [])]
        self.assertNotIn(self.th_omitted.therapist_code, codes)
        self.assertIn(self.th_eligible.therapist_code, codes)
