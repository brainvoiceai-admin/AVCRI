"""
Test suite for Dhara & Pizhichil Room Continuity, Temporary Cancellation,
and 3-Tier Patient Allocation Priority (Wheelchair -> Dhara Pizhichil -> Normal).

Validates:
1. TherapyMaster option:
   - 'is_dhara_pizhichil' boolean flag in TherapyMaster.
   - Toggle view therapy_master_toggle_dhara_pizhichil flips the state.
   - Only therapies with is_dhara_pizhichil=True strictly enforce room continuity.
2. Room Continuity across days:
   - Once assigned at treatment start, the same room is preserved on subsequent days.
3. Temporary Treatment Cancellation & Resumption:
   - When cancelled for a day, the room/slot is vacant and allocatable to another patient.
   - When resumed on subsequent days, the original Dhara Pizhichil room is retained.
   - The original Dhara Pizhichil patient is prioritized ahead of normal treatment patients.
4. Patient Allocation Priority:
   - Priority 1: Wheelchair patients
   - Priority 2: Dhara Pizhichil patients
   - Priority 3: Normal treatment patients
"""
import json
import pytest
from datetime import date, time, timedelta
from unittest.mock import patch
from django.test import TestCase, Client, RequestFactory
from django.contrib.auth import get_user_model
from django.urls import reverse

from masters.models import SlotMaster, TherapistGrade, TherapistMaster, TherapyMaster
from Patient.models import (
    AllocationAttempt,
    TreatmentRoom,
    RoomName,
    RoomBooking,
    TherapistBooking,
)
from Sheduling.models import (
    PatientSnapshot,
    TherapyAllocation,
    Booking,
    TherapistContinuityPlan,
)
from Sheduling.views import therapy_entry
from final_allocation import (
    bulk_allocate_for_date,
    allocate_treatment_room,
    get_treatment_rooms_for_staying_room,
    is_dhara_pizhichil_treatment,
    get_dhara_pizhichil_assigned_room,
    get_patient_category_priority,
)
from reshedule import allocate_therapy_for_visit

User = get_user_model()
BASE_DATE = date(2099, 10, 1)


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


def _ensure_therapist(code, name, gender, grade, emp_code):
    obj, _ = TherapistMaster.objects.get_or_create(
        therapist_code=code,
        defaults={
            "therapist_name": name,
            "therapist_gender": gender,
            "therapist_grade": grade,
            "employee_code": emp_code,
            "is_bathing_therapist": True,
            "is_active": True,
        },
    )
    return obj


def _ensure_room(room_no, is_wheelchair=False):
    rn, _ = RoomName.objects.get_or_create(name=f"Room {room_no}", defaults={"is_active": True})
    obj, _ = TreatmentRoom.objects.get_or_create(
        room_no=room_no,
        defaults={
            "room_name": rn,
            "floor": "G",
            "is_wheelchair_accessible": is_wheelchair,
            "is_active": True,
        },
    )
    if obj.is_wheelchair_accessible != is_wheelchair:
        obj.is_wheelchair_accessible = is_wheelchair
        obj.save(update_fields=["is_wheelchair_accessible"])
    return obj


@pytest.mark.django_db(transaction=True)
class DharaPizhichilRoomContinuityAndPriorityTests(TestCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.slot_0830 = _ensure_slot(1, time(8, 30))
        cls.slot_1000 = _ensure_slot(2, time(10, 0))
        cls.slot_1430 = _ensure_slot(4, time(14, 30))
        cls.grade = _ensure_grade("Senior Therapist", 1)

        # Therapists
        cls.th1 = _ensure_therapist("TH_DP_1", "Therapist One", "Male", cls.grade, "EMP_DP_1")
        cls.th2 = _ensure_therapist("TH_DP_2", "Therapist Two", "Male", cls.grade, "EMP_DP_2")
        cls.th3 = _ensure_therapist("TH_DP_3", "Therapist Three", "Male", cls.grade, "EMP_DP_3")
        cls.th4 = _ensure_therapist("TH_DP_4", "Therapist Four", "Male", cls.grade, "EMP_DP_4")

        # Rooms (TR-1, TR-2, TR-3 are eligible for DS-1; TR-15 is only eligible for NR-28..33)
        cls.room_tr1 = _ensure_room("TR-1", is_wheelchair=False)
        cls.room_tr2 = _ensure_room("TR-2", is_wheelchair=True)  # Wheelchair accessible
        cls.room_tr3 = _ensure_room("TR-3", is_wheelchair=False)
        cls.room_tr15 = _ensure_room("TR-15", is_wheelchair=False)

        # Therapies
        cls.dhara_pizhichil_therapy, _ = TherapyMaster.objects.get_or_create(
            therapy_code="THEB_DP_TEST",
            defaults={
                "therapy_name": "Special Dhara & Pizhichil",
                "therapy_category": "Hard",
                "therapy_duration": "60",
                "bathing_required": "Yes",
                "treatment_room_required": "Yes",
                "no_of_senior_therapist": 1,
                "total_no_of_therapist": 1,
                "is_dhara_pizhichil": True,
                "is_active": True,
            },
        )
        if not cls.dhara_pizhichil_therapy.is_dhara_pizhichil:
            cls.dhara_pizhichil_therapy.is_dhara_pizhichil = True
            cls.dhara_pizhichil_therapy.save(update_fields=["is_dhara_pizhichil"])

        cls.normal_therapy, _ = TherapyMaster.objects.get_or_create(
            therapy_code="THEB_NORM_TEST",
            defaults={
                "therapy_name": "General Abhyangam",
                "therapy_category": "Medium",
                "therapy_duration": "45",
                "bathing_required": "No",
                "treatment_room_required": "Yes",
                "no_of_senior_therapist": 1,
                "total_no_of_therapist": 1,
                "is_dhara_pizhichil": False,
                "is_active": True,
            },
        )

    def setUp(self):
        self.client = Client()
        self.rf = RequestFactory()
        self.admin_user = User.objects.create_user(
            username="admin_test_dp", password="adminpassword123", email="admin@test.com", role="super_admin"
        )
        self.client.force_login(self.admin_user)

    def tearDown(self):
        TherapistContinuityPlan.objects.filter(date__gte=BASE_DATE).delete()
        AllocationAttempt.objects.filter(date__gte=BASE_DATE).delete()
        RoomBooking.objects.filter(date__gte=BASE_DATE).delete()
        TherapistBooking.objects.filter(date__gte=BASE_DATE).delete()
        Booking.objects.filter(date__gte=BASE_DATE).delete()
        TherapyAllocation.objects.filter(patient__pat_reg_no__startswith="PAT-DP-").delete()
        PatientSnapshot.objects.filter(pat_reg_no__startswith="PAT-DP-").delete()

    def test_therapy_master_dhara_pizhichil_toggle_view(self):
        """Verify the toggle endpoint toggles is_dhara_pizhichil on and off."""
        t = self.dhara_pizhichil_therapy
        self.assertTrue(t.is_dhara_pizhichil)

        # Toggle OFF
        url = reverse('therapy_master_toggle_dhara_pizhichil', args=[t.pk])
        resp = self.client.post(url, HTTP_X_REQUESTED_WITH='XMLHttpRequest')
        self.assertEqual(resp.status_code, 200)
        t.refresh_from_db()
        self.assertFalse(t.is_dhara_pizhichil)

        # Toggle back ON
        resp = self.client.post(url, HTTP_X_REQUESTED_WITH='XMLHttpRequest')
        self.assertEqual(resp.status_code, 200)
        t.refresh_from_db()
        self.assertTrue(t.is_dhara_pizhichil)

    def test_is_dhara_pizhichil_treatment_respects_master_flag(self):
        """Verify is_dhara_pizhichil_treatment helper checks TherapyMaster flag."""
        # Therapy marked with flag=True
        self.assertTrue(is_dhara_pizhichil_treatment(
            therapy_name=self.dhara_pizhichil_therapy.therapy_name,
            therapy_code=self.dhara_pizhichil_therapy.therapy_code
        ))
        # Normal therapy with flag=False
        self.assertFalse(is_dhara_pizhichil_treatment(
            therapy_name=self.normal_therapy.therapy_name,
            therapy_code=self.normal_therapy.therapy_code
        ))

    def test_dhara_pizhichil_room_continuity_across_consecutive_days(self):
        """
        Requirement 1:
        Once a room is assigned to a Dhara Pizhichil patient at treatment start,
        the SAME room must be maintained on subsequent days until discharge.
        """
        day1 = BASE_DATE
        day2 = BASE_DATE + timedelta(days=1)

        pat = PatientSnapshot.objects.create(
            pat_reg_no="PAT-DP-001", pat_name="DP Patient 1", pat_room_no="DS-1"
        )
        alloc = TherapyAllocation.objects.create(
            patient=pat,
            therapy_code=self.dhara_pizhichil_therapy.therapy_code,
            therapy_name=self.dhara_pizhichil_therapy.therapy_name,
            from_date=day1,
            to_date=day2,
            days=2,
            timeslot=self.slot_0830,
            status="draft",
        )

        # Day 1: allocate room TR-1
        allocated_day1 = allocate_treatment_room(
            day1, self.slot_0830, None,
            therapy_name=self.dhara_pizhichil_therapy.therapy_name,
            patient_id=pat.id,
            patient_staying_room="DS-1",
            patient=pat
        )
        self.assertIsNotNone(allocated_day1)
        assigned_room = allocated_day1

        # Simulate booking persistence on Day 1
        RoomBooking.objects.create(
            room=assigned_room,
            date=day1,
            time_slot=self.slot_0830,
            therapy_name=self.dhara_pizhichil_therapy.therapy_name,
            patient_id=pat.id,
            status="BOOKED"
        )
        alloc.room = assigned_room
        alloc.save(update_fields=['room'])

        # Day 2: allocate room
        allocated_day2 = allocate_treatment_room(
            day2, self.slot_0830, None,
            therapy_name=self.dhara_pizhichil_therapy.therapy_name,
            patient_id=pat.id,
            patient_staying_room="DS-1",
            patient=pat
        )
        # MUST BE THE EXACT SAME ROOM AS DAY 1
        self.assertEqual(allocated_day2.room_no, assigned_room.room_no)

    def test_temporary_cancellation_and_resumption_room_continuity(self):
        """
        Requirement 2:
        - Day 1: Room TR-1 assigned.
        - Day 2: Treatment cancelled for DP patient. Slot in TR-1 can be given to Patient B.
        - Day 3: Treatment resumes. DP patient must get the original room (TR-1).
        """
        day1 = BASE_DATE + timedelta(days=10)
        day2 = BASE_DATE + timedelta(days=11)
        day3 = BASE_DATE + timedelta(days=12)

        pat_a = PatientSnapshot.objects.create(
            pat_reg_no="PAT-DP-002", pat_name="DP Patient 2", pat_room_no="DS-1"
        )
        alloc_a = TherapyAllocation.objects.create(
            patient=pat_a,
            therapy_code=self.dhara_pizhichil_therapy.therapy_code,
            therapy_name=self.dhara_pizhichil_therapy.therapy_name,
            from_date=day1, to_date=day3, days=3,
            timeslot=self.slot_0830,
            room=self.room_tr1,
            status="scheduled",
        )
        # Day 1 booked in TR-1
        RoomBooking.objects.create(
            room=self.room_tr1, date=day1, time_slot=self.slot_0830,
            therapy_name=self.dhara_pizhichil_therapy.therapy_name,
            patient_id=pat_a.id, status="BOOKED"
        )

        # Day 2: CANCELLED for Patient A
        rb_day2_cancel = RoomBooking.objects.create(
            room=self.room_tr1, date=day2, time_slot=self.slot_0830,
            therapy_name=self.dhara_pizhichil_therapy.therapy_name,
            patient_id=pat_a.id, status="CANCELED"
        )

        # Another patient (Patient B) wants TR-1 on Day 2
        pat_b = PatientSnapshot.objects.create(
            pat_reg_no="PAT-DP-003", pat_name="Normal Patient B", pat_room_no="DS-1"
        )
        room_for_b = allocate_treatment_room(
            day2, self.slot_0830, None,
            therapy_name=self.normal_therapy.therapy_name,
            patient_id=pat_b.id,
            patient_staying_room="DS-1",
            patient=pat_b
        )
        # Patient B can take TR-1 on Day 2 because Patient A is cancelled!
        self.assertEqual(room_for_b.room_no, "TR-1")

        # Book TR-1 for Patient B on Day 2
        RoomBooking.objects.create(
            room=self.room_tr1, date=day2, time_slot=self.slot_0830,
            therapy_name=self.normal_therapy.therapy_name,
            patient_id=pat_b.id, status="BOOKED"
        )

        # Day 3: Patient A resumes treatment!
        # Must retain original room TR-1!
        room_for_a_resumed = allocate_treatment_room(
            day3, self.slot_0830, None,
            therapy_name=self.dhara_pizhichil_therapy.therapy_name,
            patient_id=pat_a.id,
            patient_staying_room="DS-1",
            patient=pat_a
        )
        self.assertEqual(room_for_a_resumed.room_no, "TR-1")

    def test_patient_allocation_priority_tiers(self):
        """
        Requirement 3:
        1. Wheelchair patients (priority 0)
        2. Dhara Pizhichil patients (priority 1)
        3. Normal patients (priority 2)
        """
        pat_wc = PatientSnapshot.objects.create(
            pat_reg_no="PAT-DP-WC", pat_name="Wheelchair Patient", is_wheelchair=True
        )
        pat_dp = PatientSnapshot.objects.create(
            pat_reg_no="PAT-DP-DP", pat_name="Dhara Pizhichil Patient", is_wheelchair=False
        )
        pat_norm = PatientSnapshot.objects.create(
            pat_reg_no="PAT-DP-NORM", pat_name="Normal Patient", is_wheelchair=False
        )

        alloc_wc = TherapyAllocation.objects.create(
            patient=pat_wc, therapy_code=self.normal_therapy.therapy_code,
            therapy_name=self.normal_therapy.therapy_name, is_wheelchair=True,
            from_date=BASE_DATE, to_date=BASE_DATE, days=1
        )
        alloc_dp = TherapyAllocation.objects.create(
            patient=pat_dp, therapy_code=self.dhara_pizhichil_therapy.therapy_code,
            therapy_name=self.dhara_pizhichil_therapy.therapy_name, is_wheelchair=False,
            from_date=BASE_DATE, to_date=BASE_DATE, days=1
        )
        alloc_norm = TherapyAllocation.objects.create(
            patient=pat_norm, therapy_code=self.normal_therapy.therapy_code,
            therapy_name=self.normal_therapy.therapy_name, is_wheelchair=False,
            from_date=BASE_DATE, to_date=BASE_DATE, days=1
        )

        p_wc = get_patient_category_priority(pat_wc, allocation=alloc_wc)
        p_dp = get_patient_category_priority(pat_dp, allocation=alloc_dp)
        p_norm = get_patient_category_priority(pat_norm, allocation=alloc_norm)

        self.assertEqual(p_wc, 0, "Wheelchair patients must have Priority Tier 0 (highest)")
        self.assertEqual(p_dp, 1, "Dhara Pizhichil patients must have Priority Tier 1 (second)")
        self.assertEqual(p_norm, 2, "Normal treatment patients must have Priority Tier 2 (third)")
        self.assertLess(p_wc, p_dp)
        self.assertLess(p_dp, p_norm)

    def test_strict_room_continuity_refuses_room_substitution(self):
        """
        For Dhara Pizhichil, if the assigned room is occupied at a slot,
        allocate_treatment_room MUST return None, NOT an alternative room!
        """
        day = BASE_DATE + timedelta(days=20)
        pat = PatientSnapshot.objects.create(
            pat_reg_no="PAT-DP-004", pat_name="DP Patient 4", pat_room_no="DS-1"
        )
        alloc = TherapyAllocation.objects.create(
            patient=pat,
            therapy_code=self.dhara_pizhichil_therapy.therapy_code,
            therapy_name=self.dhara_pizhichil_therapy.therapy_name,
            from_date=day - timedelta(days=1), to_date=day + timedelta(days=2), days=4,
            timeslot=self.slot_0830,
            room=self.room_tr1,  # Originally assigned TR-1
            status="scheduled",
        )
        # TR-1 is occupied on day at slot_0830 by someone else
        dummy_pat = PatientSnapshot.objects.create(pat_reg_no="PAT-DP-OCC", pat_name="Occupant")
        RoomBooking.objects.create(
            room=self.room_tr1, date=day, time_slot=self.slot_0830,
            therapy_name="Some Other", patient_id=dummy_pat.id, status="BOOKED"
        )

        # Allocate room for DP patient on day at slot_0830:
        # TR-1 is occupied. Even though TR-2 and TR-3 are free,
        # it MUST return None (NO room substitution permitted for Dhara Pizhichil)!
        res = allocate_treatment_room(
            day, self.slot_0830, None,
            therapy_name=self.dhara_pizhichil_therapy.therapy_name,
            patient_id=pat.id,
            patient_staying_room="DS-1",
            patient=pat
        )
        self.assertIsNone(res, "Dhara Pizhichil must never substitute a different room when the assigned room is busy")

        # But if we check slot_1000 where TR-1 is free:
        res_slot2 = allocate_treatment_room(
            day, self.slot_1000, None,
            therapy_name=self.dhara_pizhichil_therapy.therapy_name,
            patient_id=pat.id,
            patient_staying_room="DS-1",
            patient=pat
        )
        self.assertIsNotNone(res_slot2)
        self.assertEqual(res_slot2.room_no, "TR-1", "Dhara Pizhichil should keep TR-1 in an alternative free slot")

    # ------------------------------------------------------------------
    # Helpers for end-to-end scheduling / rescheduling / cancel flows
    # ------------------------------------------------------------------
    def _create_patient_with_bookings(
        self, reg_no, name, therapy, dates, slot, staying_room="DS-1", sex="Male"
    ):
        pat = PatientSnapshot.objects.create(
            pat_reg_no=reg_no,
            pat_name=name,
            pat_sex=sex,
            pat_age="40",
            pat_room_no=staying_room,
        )
        alloc = TherapyAllocation.objects.create(
            patient=pat,
            therapy_code=therapy.therapy_code,
            therapy_name=therapy.therapy_name,
            from_date=dates[0],
            to_date=dates[-1],
            days=len(dates),
            timeslot=slot,
            status="draft",
        )
        bookings = []
        for d in dates:
            bookings.append(
                Booking.objects.create(
                    allocation=alloc,
                    date=d,
                    timeslot=slot,
                    status="draft",
                    snapshot_therapy_name=therapy.therapy_name,
                )
            )
        return pat, alloc, bookings

    def _run_bulk(self, target_date):
        with patch("final_allocation.is_patient_active", return_value=True), \
             patch("allocation_engine.core.primitives.patient_utils.is_patient_active", return_value=True):
            return bulk_allocate_for_date(target_date.isoformat())

    def _run_reschedule(self, alloc_id, target_date):
        with patch("reshedule.is_patient_active", return_value=True), \
             patch("allocation_engine.rescheduling.slot_attempter.is_patient_active", return_value=True), \
             patch("allocation_engine.core.primitives.patient_utils.is_patient_active", return_value=True):
            return allocate_therapy_for_visit(alloc_id, target_date)

    def _post_therapy_entry(self, action, body):
        req = self.rf.post(
            f"/sheduling/therapy-entry/?action={action}",
            data=json.dumps(body),
            content_type="application/json",
        )
        req.user = self.admin_user
        with patch("final_allocation.is_patient_active", return_value=True), \
             patch("allocation_engine.core.primitives.patient_utils.is_patient_active", return_value=True):
            return therapy_entry(req)

    # ------------------------------------------------------------------
    # Scenario 1: Initial room allocation for Dhara Pizhichil patient
    # ------------------------------------------------------------------
    def test_scenario_1_initial_room_allocation_for_dhara_pizhichil_patient(self):
        """
        Scenario 1: Initial room allocation for a Dhara Pizhichil patient via full
        bulk scheduling assigns an eligible treatment room and persists it on
        Booking, TherapyAllocation, and RoomBooking.
        """
        day1 = BASE_DATE + timedelta(days=30)
        pat, alloc, [bk1] = self._create_patient_with_bookings(
            "PAT-DP-S1", "DP Scenario 1 Patient", self.dhara_pizhichil_therapy, [day1], self.slot_0830
        )

        result = self._run_bulk(day1)
        self.assertTrue(result["success"])
        self.assertEqual(result["successful"], 1)
        self.assertEqual(result["failed"], 0)

        bk1.refresh_from_db()
        alloc.refresh_from_db()

        eligible_rooms = get_treatment_rooms_for_staying_room("DS-1")
        self.assertEqual(bk1.status, "scheduled")
        self.assertIsNotNone(bk1.room)
        self.assertIn(bk1.room.room_no, eligible_rooms)
        self.assertNotEqual(bk1.room.room_no, "TR-15")
        self.assertEqual(alloc.room_id, bk1.room_id)

        rb = RoomBooking.objects.filter(
            visit=bk1, date=day1, time_slot=self.slot_0830, status="BOOKED"
        ).first()
        self.assertIsNotNone(rb)
        self.assertEqual(rb.room_id, bk1.room_id)
        self.assertEqual(
            get_dhara_pizhichil_assigned_room(patient_id=pat.id, patient=pat),
            bk1.room,
        )

    # ------------------------------------------------------------------
    # Scenario 2: Verify room continuity on the second day
    # ------------------------------------------------------------------
    def test_scenario_2_room_continuity_on_second_day(self):
        """
        Scenario 2: On Day 2 of Dhara Pizhichil treatment, full bulk scheduling
        must assign the exact same room as Day 1.
        """
        day1 = BASE_DATE + timedelta(days=35)
        day2 = day1 + timedelta(days=1)
        pat, alloc, [bk1, bk2] = self._create_patient_with_bookings(
            "PAT-DP-S2", "DP Scenario 2 Patient", self.dhara_pizhichil_therapy, [day1, day2], self.slot_0830
        )

        r1 = self._run_bulk(day1)
        self.assertEqual(r1["successful"], 1)
        bk1.refresh_from_db()
        self.assertEqual(bk1.status, "scheduled")
        self.assertIsNotNone(bk1.room)

        r2 = self._run_bulk(day2)
        self.assertEqual(r2["successful"], 1)
        bk2.refresh_from_db()
        self.assertEqual(bk2.status, "scheduled")
        self.assertEqual(
            bk2.room.room_no,
            bk1.room.room_no,
            "Day 2 must assign the exact same room as Day 1",
        )

        rb2 = RoomBooking.objects.filter(
            visit=bk2, date=day2, time_slot=self.slot_0830, status="BOOKED"
        ).first()
        self.assertIsNotNone(rb2)
        self.assertEqual(rb2.room_id, bk1.room_id)

    # ------------------------------------------------------------------
    # Scenario 3: Verify room continuity for multiple consecutive days
    # ------------------------------------------------------------------
    def test_scenario_3_room_continuity_for_multiple_consecutive_days(self):
        """
        Scenario 3: Across 5 consecutive treatment days, the exact same room
        must be maintained on every single day throughout treatment.
        """
        start = BASE_DATE + timedelta(days=40)
        days = [start + timedelta(days=i) for i in range(5)]
        pat, alloc, bookings = self._create_patient_with_bookings(
            "PAT-DP-S3", "DP Scenario 3 Patient", self.dhara_pizhichil_therapy, days, self.slot_0830
        )

        assigned_room_nos = []
        for d, bk in zip(days, bookings):
            res = self._run_bulk(d)
            self.assertEqual(res["successful"], 1, f"Day {d} should succeed: {res}")
            self.assertEqual(res["failed"], 0)
            bk.refresh_from_db()
            self.assertEqual(bk.status, "scheduled")
            self.assertIsNotNone(bk.room)
            assigned_room_nos.append(bk.room.room_no)

            rb = RoomBooking.objects.filter(
                visit=bk, date=d, time_slot=self.slot_0830, status="BOOKED"
            ).first()
            self.assertIsNotNone(rb)
            self.assertEqual(rb.room_id, bk.room_id)

        self.assertEqual(
            len(set(assigned_room_nos)),
            1,
            f"Same room must be maintained across all 5 days, got {assigned_room_nos}",
        )

    # ------------------------------------------------------------------
    # Scenario 4: Verify room continuity when treatment is rescheduled
    # ------------------------------------------------------------------
    def test_scenario_4_room_continuity_when_treatment_is_rescheduled(self):
        """
        Scenario 4: When a Dhara Pizhichil patient's original room is busy at
        the preferred slot (08:30) and treatment is automatically rescheduled
        to a different time slot (10:00), the room must remain unchanged (TR-1)
        rather than switching to another free room (TR-2/TR-3) at 08:30.
        """
        day1 = BASE_DATE + timedelta(days=50)
        day2 = day1 + timedelta(days=1)

        pat, alloc, [bk1, bk2] = self._create_patient_with_bookings(
            "PAT-DP-S4", "DP Scenario 4 Patient", self.dhara_pizhichil_therapy, [day1, day2], self.slot_0830
        )

        # Day 1: initial scheduling assigns TR-1 at 08:30
        res1 = self._run_bulk(day1)
        self.assertEqual(res1["successful"], 1)
        bk1.refresh_from_db()
        original_room = bk1.room
        self.assertEqual(original_room.room_no, "TR-1")

        # Day 2: another patient occupies TR-1 at 08:30 (TR-2 and TR-3 remain free at 08:30)
        blocker = PatientSnapshot.objects.create(
            pat_reg_no="PAT-DP-S4-BLK", pat_name="Blocker Patient", pat_sex="Male", pat_age="45", pat_room_no="DS-1"
        )
        blocker_alloc = TherapyAllocation.objects.create(
            patient=blocker,
            therapy_code=self.normal_therapy.therapy_code,
            therapy_name=self.normal_therapy.therapy_name,
            from_date=day2,
            to_date=day2,
            days=1,
            timeslot=self.slot_0830,
            room=original_room,
            status="allocated",
        )
        blocker_bk = Booking.objects.create(
            allocation=blocker_alloc,
            date=day2,
            timeslot=self.slot_0830,
            room=original_room,
            status="scheduled",
            snapshot_therapy_name=self.normal_therapy.therapy_name,
        )
        RoomBooking.objects.create(
            room=original_room,
            date=day2,
            time_slot=self.slot_0830,
            therapy_name=self.normal_therapy.therapy_name,
            patient_id=blocker.id,
            visit=blocker_bk,
            therapy=blocker_alloc,
            status="BOOKED",
        )

        # Bulk allocation at preferred 08:30 fails because TR-1 is occupied (must NOT switch to TR-2/TR-3)
        res2 = self._run_bulk(day2)
        self.assertEqual(res2["failed"], 1)
        bk2.refresh_from_db()
        self.assertEqual(bk2.status, "failed")

        # Reschedule Day 2: algorithm moves time slot to 10:00 while preserving TR-1
        tasks = self._run_reschedule(alloc.id, day2)
        self.assertIsInstance(tasks, list)
        self.assertEqual(len(tasks), 1)
        self.assertEqual(tasks[0]["status"], "BOOKED", f"Reschedule should succeed in alternate slot: {tasks}")
        self.assertTrue(tasks[0].get("slot_changed"), "Time slot should change from 08:30 to an alternate slot")

        bk2.refresh_from_db()
        self.assertEqual(bk2.status, "scheduled")
        self.assertNotEqual(bk2.timeslot_id, self.slot_0830.id, "Time slot must change during reschedule")
        self.assertEqual(
            bk2.room.room_no,
            original_room.room_no,
            "Room must remain unchanged even when the time slot changes on reschedule",
        )

        rb2 = RoomBooking.objects.filter(
            visit=bk2, date=day2, time_slot=bk2.timeslot, status="BOOKED"
        ).first()
        self.assertIsNotNone(rb2)
        self.assertEqual(rb2.room_id, original_room.pk)

    # ------------------------------------------------------------------
    # Scenario 5: Verify room continuity when treatment is temporarily cancelled
    # ------------------------------------------------------------------
    def test_scenario_5_room_retained_when_treatment_temporarily_cancelled(self):
        """
        Scenario 5: When a Dhara Pizhichil patient's treatment is temporarily
        cancelled via cancel_therapy for a day, that day's slot is freed while
        the original room assignment remains retained in the system.
        """
        day1 = BASE_DATE + timedelta(days=60)
        day2 = day1 + timedelta(days=1)
        day3 = day1 + timedelta(days=2)

        pat, alloc, [bk1, bk2, bk3] = self._create_patient_with_bookings(
            "PAT-DP-S5", "DP Scenario 5 Patient", self.dhara_pizhichil_therapy, [day1, day2, day3], self.slot_0830
        )

        # Schedule Day 1 and Day 2 -> both get TR-1
        self.assertEqual(self._run_bulk(day1)["successful"], 1)
        self.assertEqual(self._run_bulk(day2)["successful"], 1)
        bk1.refresh_from_db()
        original_room = bk1.room
        self.assertEqual(original_room.room_no, "TR-1")

        # Temporarily cancel Day 2 through the real cancel_therapy endpoint
        cancel_resp = self._post_therapy_entry(
            "cancel_therapy",
            {
                "allocation_id": alloc.id,
                "cancel_from": day2.isoformat(),
                "cancel_to": day2.isoformat(),
                "reason": "Temporary fever pause",
            },
        )
        self.assertEqual(cancel_resp.status_code, 200)

        bk2.refresh_from_db()
        alloc.refresh_from_db()

        # Day 2 booking is cancelled and its slot/room booking is released
        self.assertEqual(bk2.status, "cancelled")
        self.assertIsNone(bk2.room)
        self.assertFalse(
            RoomBooking.objects.filter(
                room=original_room, date=day2, time_slot=self.slot_0830, status="BOOKED"
            ).exists()
        )

        # Original room assignment is STILL retained in the system
        self.assertEqual(alloc.room_id, original_room.pk)
        self.assertEqual(
            get_dhara_pizhichil_assigned_room(patient_id=pat.id, patient=pat),
            original_room,
        )
        self.assertEqual(
            get_dhara_pizhichil_assigned_room(patient_id=pat.id, patient=pat, allocation=alloc),
            original_room,
        )

        # Day 3 scheduling still assigns the retained original room (TR-1)
        res3 = self._run_bulk(day3)
        self.assertEqual(res3["successful"], 1)
        bk3.refresh_from_db()
        self.assertEqual(bk3.status, "scheduled")
        self.assertEqual(bk3.room_id, original_room.pk)

    # ------------------------------------------------------------------
    # Scenario 6: Verify room priority when another patient occupies vacant slot
    # ------------------------------------------------------------------
    def test_scenario_6_room_priority_retained_when_another_patient_occupied_vacant_slot(self):
        """
        Scenario 6:
        - Day 1: Dhara Pizhichil Patient A is assigned TR-1 at 08:30.
        - Day 2: Patient A is temporarily cancelled; Normal Patient B occupies
          the vacant TR-1 slot at 08:30.
        - Day 3: Patient A resumes and BOTH Patient A and Patient B compete for
          08:30 in bulk_allocate_for_date (even with Patient B created earlier
          and having Day 2 booking in TR-1).
        Expected: Original Dhara Pizhichil Patient A retains priority for TR-1,
        and Normal Patient B is allocated another eligible room (TR-2 / TR-3).
        """
        day1 = BASE_DATE + timedelta(days=70)
        day2 = day1 + timedelta(days=1)
        day3 = day1 + timedelta(days=2)

        # Day 1: Allocate Dhara Pizhichil Patient A -> gets TR-1
        pat_a, alloc_a, [bk_a1, bk_a2, bk_a3] = self._create_patient_with_bookings(
            "PAT-DP-S6-A", "DP Original Patient A", self.dhara_pizhichil_therapy, [day1, day2, day3], self.slot_0830
        )
        res1 = self._run_bulk(day1)
        self.assertEqual(res1["successful"], 1)
        bk_a1.refresh_from_db()
        original_room = bk_a1.room
        self.assertEqual(original_room.room_no, "TR-1")

        # Temporarily cancel Patient A for Days 2-3 (then resume Day 3 when treatment resumes)
        cancel_resp = self._post_therapy_entry(
            "cancel_therapy",
            {
                "allocation_id": alloc_a.id,
                "cancel_from": day2.isoformat(),
                "cancel_to": day3.isoformat(),
                "reason": "Temporary pause",
            },
        )
        self.assertEqual(cancel_resp.status_code, 200)

        # Day 2: Normal Patient B books the vacant TR-1 at 08:30 (with draft for Day 2 & Day 3)
        pat_b, alloc_b, [bk_b2, bk_b3] = self._create_patient_with_bookings(
            "PAT-DP-S6-B", "Normal Occupant Patient B", self.normal_therapy, [day2, day3], self.slot_0830
        )
        res2 = self._run_bulk(day2)
        self.assertEqual(res2["successful"], 1)
        bk_b2.refresh_from_db()
        self.assertEqual(bk_b2.status, "scheduled")
        self.assertEqual(
            bk_b2.room.room_no,
            original_room.room_no,
            "Normal Patient B should be allowed to use vacant TR-1 on Patient A's cancelled Day 2",
        )

        # Day 3: Patient A resumes treatment via resume_therapy
        resume_resp = self._post_therapy_entry(
            "resume_therapy",
            {
                "allocation_id": alloc_a.id,
                "resume_date": day3.isoformat(),
            },
        )
        self.assertEqual(resume_resp.status_code, 200)
        bk_a3.refresh_from_db()
        self.assertEqual(bk_a3.status, "draft")

        # Day 3: Run bulk allocation with BOTH Patient A (resumed DP) and Patient B (Normal) competing at 08:30
        res3 = self._run_bulk(day3)
        self.assertEqual(res3["successful"], 2, f"Both patients should be allocated on Day 3: {res3}")
        self.assertEqual(res3["failed"], 0)

        bk_a3.refresh_from_db()
        bk_b3.refresh_from_db()

        self.assertEqual(bk_a3.status, "scheduled")
        self.assertEqual(
            bk_a3.room.room_no,
            original_room.room_no,
            "Original Dhara Pizhichil patient must retain TR-1 room priority when resuming",
        )
        self.assertEqual(bk_b3.status, "scheduled")
        self.assertNotEqual(
            bk_b3.room.room_no,
            original_room.room_no,
            "Normal patient must move to another eligible room rather than displacing DP patient",
        )
        self.assertIn(bk_b3.room.room_no, get_treatment_rooms_for_staying_room("DS-1"))

    # ------------------------------------------------------------------
    # Scenario 7: Multiple Dhara Pizhichil patients retain respective rooms
    # ------------------------------------------------------------------
    def test_scenario_7_multiple_dhara_pizhichil_patients_retain_respective_rooms(self):
        """
        Scenario 7: When multiple Dhara Pizhichil patients are allocated in the
        same slot, each receives a distinct eligible room on Day 1 and retains
        their own respective room across Days 2 and 3 (even when later-day
        draft bookings are created in reversed patient order).
        """
        day1 = BASE_DATE + timedelta(days=80)
        day2 = day1 + timedelta(days=1)
        day3 = day1 + timedelta(days=2)

        patients_and_allocs = []
        day1_bookings = {}
        for idx in (1, 2, 3):
            pat, alloc, [bk1] = self._create_patient_with_bookings(
                f"PAT-DP-S7-{idx}",
                f"DP Multi Patient {idx}",
                self.dhara_pizhichil_therapy,
                [day1],
                self.slot_0830,
            )
            alloc.to_date = day3
            alloc.days = 3
            alloc.save(update_fields=["to_date", "days"])
            patients_and_allocs.append((pat, alloc))
            day1_bookings[pat.id] = bk1

        # Day 1: all 3 Dhara Pizhichil patients get distinct eligible rooms
        res1 = self._run_bulk(day1)
        self.assertEqual(res1["successful"], 3, f"All 3 DP patients should succeed on Day 1: {res1}")
        self.assertEqual(res1["failed"], 0)

        day1_rooms = {}
        eligible_rooms = set(get_treatment_rooms_for_staying_room("DS-1"))
        for pat, alloc in patients_and_allocs:
            bk1 = day1_bookings[pat.id]
            bk1.refresh_from_db()
            self.assertEqual(bk1.status, "scheduled")
            self.assertIsNotNone(bk1.room)
            self.assertIn(bk1.room.room_no, eligible_rooms)
            day1_rooms[pat.id] = bk1.room.room_no

        self.assertEqual(
            len(set(day1_rooms.values())),
            3,
            f"All 3 DP patients must receive distinct rooms on Day 1, got {day1_rooms}",
        )

        # Days 2 & 3: create draft bookings in REVERSED patient order to prove
        # room continuity is per-patient and not dependent on booking order.
        for follow_day in (day2, day3):
            follow_bookings = {}
            for pat, alloc in reversed(patients_and_allocs):
                follow_bookings[pat.id] = Booking.objects.create(
                    allocation=alloc,
                    date=follow_day,
                    timeslot=self.slot_0830,
                    status="draft",
                    snapshot_therapy_name=self.dhara_pizhichil_therapy.therapy_name,
                )

            res = self._run_bulk(follow_day)
            self.assertEqual(res["successful"], 3, f"All 3 DP patients should succeed on {follow_day}: {res}")
            self.assertEqual(res["failed"], 0)

            for pat, alloc in patients_and_allocs:
                bk = follow_bookings[pat.id]
                bk.refresh_from_db()
                self.assertEqual(bk.status, "scheduled")
                self.assertEqual(
                    bk.room.room_no,
                    day1_rooms[pat.id],
                    f"Patient {pat.pat_reg_no} must retain room {day1_rooms[pat.id]} on {follow_day}, got {bk.room.room_no}",
                )
                rb = RoomBooking.objects.filter(
                    visit=bk, date=follow_day, time_slot=self.slot_0830, status="BOOKED"
                ).first()
                self.assertIsNotNone(rb)
                self.assertEqual(rb.room.room_no, day1_rooms[pat.id])
