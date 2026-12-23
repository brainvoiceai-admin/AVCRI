"""
CP-0 Test Suite: Reschedule All Failed Priority Ordering & Master-Only Dhara Flag.

Verifies:
1. reschedule_all_failed_api processes failed bookings in strict category priority:
   Wheelchair (0) -> Dhara & Pizhichil (is_dhara_pizhichil=True in TherapyMaster) (1) -> Normal (2).
2. Unmarked therapies whose names happen to contain "Dhara & Pizhichil" do NOT get priority 1.
"""
import json
import pytest
from datetime import date, time
from unittest.mock import patch
from django.test import TestCase, RequestFactory
from django.contrib.auth import get_user_model

from masters.models import SlotMaster, TherapistGrade, TherapistMaster, TherapyMaster
from Patient.models import TreatmentRoom, RoomName
from Sheduling.models import PatientSnapshot, TherapyAllocation, Booking
from Sheduling.views import reschedule_all_failed_api
from final_allocation import is_dhara_pizhichil_treatment, get_patient_category_priority

User = get_user_model()
TEST_DATE = date(2099, 11, 28)


@pytest.mark.django_db(transaction=True)
class RescheduleAllFailedPriorityTests(TestCase):
    def setUp(self):
        self.rf = RequestFactory()
        self.user, _ = User.objects.get_or_create(
            username="cp0_prio_admin",
            defaults={"is_superuser": True, "is_staff": True, "role": "super_admin"},
        )
        self.user.has_module_access = lambda mod: True
        self.slot_0830, _ = SlotMaster.objects.get_or_create(
            slot_number=1, defaults={"slot_time": time(8, 30), "is_active": True}
        )
        self.grade, _ = TherapistGrade.objects.get_or_create(
            name="Senior Therapist", defaults={"display_order": 1, "is_active": True}
        )
        self.th, _ = TherapistMaster.objects.get_or_create(
            therapist_code="TH_CP0_PR1",
            defaults={
                "therapist_name": "Priority Therapist",
                "therapist_gender": "Male",
                "therapist_grade": self.grade,
                "employee_code": "EMP_CP0_PR1",
                "is_bathing_therapist": True,
                "is_active": True,
            },
        )
        rn1, _ = RoomName.objects.get_or_create(name="Room TR-1", defaults={"is_active": True})
        self.room1, _ = TreatmentRoom.objects.get_or_create(
            room_no="TR-1",
            defaults={"room_name": rn1, "floor": "G", "is_wheelchair_accessible": True, "is_active": True},
        )
        self.normal_therapy, _ = TherapyMaster.objects.get_or_create(
            therapy_code="THEB_CP0_NORM",
            defaults={
                "therapy_name": "CP0 Normal Therapy",
                "therapy_category": "Easy",
                "therapy_duration": "45",
                "bathing_required": "No",
                "treatment_room_required": "Yes",
                "total_no_of_therapist": 1,
                "no_of_senior_therapist": 1,
                "is_dhara_pizhichil": False,
                "is_active": True,
            },
        )
        self.dp_therapy, _ = TherapyMaster.objects.get_or_create(
            therapy_code="THEB_CP0_DP",
            defaults={
                "therapy_name": "CP0 Master Flagged DP",
                "therapy_category": "Easy",
                "therapy_duration": "45",
                "bathing_required": "No",
                "treatment_room_required": "Yes",
                "total_no_of_therapist": 1,
                "no_of_senior_therapist": 1,
                "is_dhara_pizhichil": True,
                "is_active": True,
            },
        )
        self.unmarked_dp_name, _ = TherapyMaster.objects.get_or_create(
            therapy_code="THEB_CP0_FAKE_DP",
            defaults={
                "therapy_name": "Unmarked Dhara & Pizhichil Name",
                "therapy_category": "Easy",
                "therapy_duration": "45",
                "bathing_required": "No",
                "treatment_room_required": "Yes",
                "total_no_of_therapist": 1,
                "no_of_senior_therapist": 1,
                "is_dhara_pizhichil": False,
                "is_active": True,
            },
        )

    def test_unmarked_dhara_name_has_normal_priority(self):
        self.assertTrue(is_dhara_pizhichil_treatment(therapy_code=self.dp_therapy.therapy_code))
        self.assertFalse(is_dhara_pizhichil_treatment(therapy_code=self.unmarked_dp_name.therapy_code))
        self.assertFalse(is_dhara_pizhichil_treatment(therapy_name="Random Dhara & Pizhichil Not In Master"))

        pat = PatientSnapshot.objects.create(
            pat_reg_no="880010", pat_name="Fake DP Pat", pat_sex="Male", pat_age="40", pat_room_no="DS-1"
        )
        alloc_fake = TherapyAllocation.objects.create(
            patient=pat, therapy_code=self.unmarked_dp_name.therapy_code,
            therapy_name=self.unmarked_dp_name.therapy_name, timeslot=self.slot_0830,
            from_date=TEST_DATE, to_date=TEST_DATE, days=1, status="failed",
        )
        self.assertEqual(get_patient_category_priority(pat, allocation=alloc_fake), 2)

    def test_reschedule_all_failed_processes_wheelchair_then_dp_then_normal(self):
        # Create in reverse order (Normal -> DP -> Wheelchair) to prove sorting works
        p_norm = PatientSnapshot.objects.create(
            pat_reg_no="880011", pat_name="Normal Pat", pat_sex="Male", pat_age="40", pat_room_no="DS-1"
        )
        p_dp = PatientSnapshot.objects.create(
            pat_reg_no="880012", pat_name="DP Pat", pat_sex="Male", pat_age="40", pat_room_no="DS-1"
        )
        p_wc = PatientSnapshot.objects.create(
            pat_reg_no="880013", pat_name="WC Pat", pat_sex="Male", pat_age="40", pat_room_no="DS-1", is_wheelchair=True
        )

        a_norm = TherapyAllocation.objects.create(
            patient=p_norm, therapy_code=self.normal_therapy.therapy_code,
            therapy_name=self.normal_therapy.therapy_name, timeslot=self.slot_0830,
            from_date=TEST_DATE, to_date=TEST_DATE, days=1, status="failed",
        )
        a_dp = TherapyAllocation.objects.create(
            patient=p_dp, therapy_code=self.dp_therapy.therapy_code,
            therapy_name=self.dp_therapy.therapy_name, timeslot=self.slot_0830,
            from_date=TEST_DATE, to_date=TEST_DATE, days=1, status="failed",
        )
        a_wc = TherapyAllocation.objects.create(
            patient=p_wc, therapy_code=self.normal_therapy.therapy_code,
            therapy_name=self.normal_therapy.therapy_name, timeslot=self.slot_0830,
            from_date=TEST_DATE, to_date=TEST_DATE, days=1, status="failed", is_wheelchair=True,
        )

        for a in (a_norm, a_dp, a_wc):
            Booking.objects.create(
                allocation=a, date=TEST_DATE, timeslot=self.slot_0830,
                status="failed", snapshot_therapy_name=a.therapy_name,
            )

        call_order = []

        def fake_allocate(alloc_id, target_date, **kwargs):
            call_order.append(alloc_id)
            return [{"status": "FAILED", "reason": "mocked"}]

        req = self.rf.post(
            "/sheduling/scheduling/api/reschedule-all-failed/",
            data=json.dumps({"date": TEST_DATE.isoformat()}),
            content_type="application/json",
        )
        req.user = self.user
        with patch("reshedule.allocate_therapy_for_visit", side_effect=fake_allocate), \
             patch("Sheduling.views._refresh_patient_staying_rooms", return_value={"updated": 0}):
            resp = reschedule_all_failed_api(req)

        self.assertEqual(resp.status_code, 200)
        self.assertEqual(call_order, [a_wc.id, a_dp.id, a_norm.id])

    def test_priority_order_wheelchair_preferred_vip_vamanam_dp_normal(self):
        from types import SimpleNamespace
        from allocation_engine.core.allocators.prioritization import get_patient_priority_ranks

        vam_alloc = SimpleNamespace(therapy_name="Vamanam", therapy_code="THEB126")
        vasthi_alloc = SimpleNamespace(therapy_name="Matra Vasthi", therapy_code="THEB998")
        norm_alloc = SimpleNamespace(therapy_name="Abhyangam", therapy_code="THEB999")

        r_wc = get_patient_priority_ranks(0, has_preferred=False, is_vip=False, allocation=norm_alloc)
        r_pref = get_patient_priority_ranks(2, has_preferred=True, is_vip=False, allocation=norm_alloc)
        r_vip = get_patient_priority_ranks(2, has_preferred=False, is_vip=True, allocation=norm_alloc)
        r_vam = get_patient_priority_ranks(2, has_preferred=False, is_vip=False, allocation=vam_alloc)
        r_vasthi = get_patient_priority_ranks(2, has_preferred=False, is_vip=False, allocation=vasthi_alloc)
        r_dp = get_patient_priority_ranks(1, has_preferred=False, is_vip=False, allocation=norm_alloc)
        r_norm = get_patient_priority_ranks(2, has_preferred=False, is_vip=False, allocation=norm_alloc)

        self.assertLess(r_vip, r_pref)
        self.assertLess(r_pref, r_wc)
        self.assertLess(r_wc, r_vam)
        self.assertLess(r_vam, r_vasthi)
        self.assertLess(r_vasthi, r_dp)
        self.assertLess(r_dp, r_norm)

    def test_room_displacement_wheelchair_moves_normal_patient_to_alternative_room(self):
        from datetime import timedelta
        from Patient.models import TreatmentRoom, RoomBooking
        from allocation_engine.core.allocators.room_allocator import (
            allocate_treatment_room,
            RESCHEDULING_ROOM_CONFIG,
        )

        tr_wc = TreatmentRoom.objects.create(
            room_no="TR-WC-1", is_wheelchair_accessible=True, is_active=True
        )
        tr_reg = TreatmentRoom.objects.create(
            room_no="TR-REG-1", is_wheelchair_accessible=False, is_active=True
        )

        p_norm = PatientSnapshot.objects.create(
            pat_reg_no="880021", pat_name="Normal Occupant", pat_sex="Male", pat_age="40", pat_room_no="DS-1"
        )
        a_norm = TherapyAllocation.objects.create(
            patient=p_norm, therapy_code=self.normal_therapy.therapy_code,
            therapy_name=self.normal_therapy.therapy_name, timeslot=self.slot_0830,
            from_date=TEST_DATE, to_date=TEST_DATE, days=1, status="scheduled",
        )
        b_norm = Booking.objects.create(
            allocation=a_norm, date=TEST_DATE, timeslot=self.slot_0830,
            room=tr_wc, status="scheduled", snapshot_therapy_name=a_norm.therapy_name,
        )
        RoomBooking.objects.create(
            room=tr_wc, date=TEST_DATE, time_slot=self.slot_0830,
            therapy_name=a_norm.therapy_name, patient_id=p_norm.id,
            visit=b_norm, therapy=a_norm, status="BOOKED",
        )

        p_wc = PatientSnapshot.objects.create(
            pat_reg_no="880022", pat_name="WC Priority", pat_sex="Male", pat_age="40",
            pat_room_no="DS-1", is_wheelchair=True,
        )
        a_wc = TherapyAllocation.objects.create(
            patient=p_wc, therapy_code=self.normal_therapy.therapy_code,
            therapy_name=self.normal_therapy.therapy_name, timeslot=self.slot_0830,
            from_date=TEST_DATE, to_date=TEST_DATE, days=1, status="failed", is_wheelchair=True,
        )
        b_wc = Booking.objects.create(
            allocation=a_wc, date=TEST_DATE, timeslot=self.slot_0830,
            status="failed", is_wheelchair=True, snapshot_therapy_name=a_wc.therapy_name,
        )

        with patch(
            "allocation_engine.core.allocators.room_allocator.get_treatment_rooms_for_staying_room",
            return_value=["TR-WC-1", "TR-REG-1"],
        ), patch(
            "allocation_engine.core.allocators.room_allocator.get_wheelchair_accessible_rooms",
            return_value=["TR-WC-1"],
        ):
            # Read-only preview returns TR-WC-1 without mutating b_norm
            ro_room = allocate_treatment_room(
                TEST_DATE, self.slot_0830, therapy_name=a_wc.therapy_name,
                patient_id=p_wc.id, patient_staying_room="DS-1", patient=p_wc,
                booking_id=b_wc.id, is_wheelchair=True, therapy_code=a_wc.therapy_code,
                allow_room_displacement=True, create_bookings=False,
                config=RESCHEDULING_ROOM_CONFIG,
            )
            self.assertEqual(ro_room.room_no, "TR-WC-1")
            b_norm.refresh_from_db()
            self.assertEqual(b_norm.room.room_no, "TR-WC-1")

            # Mutating allocation moves b_norm to TR-REG-1 and assigns TR-WC-1 to b_wc
            rw_room = allocate_treatment_room(
                TEST_DATE, self.slot_0830, therapy_name=a_wc.therapy_name,
                patient_id=p_wc.id, patient_staying_room="DS-1", patient=p_wc,
                booking_id=b_wc.id, is_wheelchair=True, therapy_code=a_wc.therapy_code,
                allow_room_displacement=True, create_bookings=True,
                config=RESCHEDULING_ROOM_CONFIG,
            )
            self.assertEqual(rw_room.room_no, "TR-WC-1")
            b_norm.refresh_from_db()
            self.assertEqual(b_norm.room.room_no, "TR-REG-1")
            self.assertEqual(b_norm.status, "scheduled")

    def test_can_displace_therapist_for_slot_readonly_respects_priority(self):
        from masters.models import TherapistMaster, TherapistGrade
        from Patient.models import TherapistBooking
        from Sheduling.preferred_therapist_service import can_displace_therapist_for_slot
        from allocation_engine.core.allocators.prioritization import get_patient_priority_ranks

        grade, _ = TherapistGrade.objects.get_or_create(name="Senior Therapist")
        tm = TherapistMaster.objects.create(
            therapist_code="THP-TEST-99", therapist_name="Test Therapist",
            therapist_gender="Male", therapist_grade=grade, is_active=True,
        )
        p_norm = PatientSnapshot.objects.create(
            pat_reg_no="880031", pat_name="Normal Pat", pat_sex="Male", pat_age="40", pat_room_no="DS-1"
        )
        a_norm = TherapyAllocation.objects.create(
            patient=p_norm, therapy_code=self.normal_therapy.therapy_code,
            therapy_name=self.normal_therapy.therapy_name, timeslot=self.slot_0830,
            from_date=TEST_DATE, to_date=TEST_DATE, days=1, status="scheduled",
        )
        b_norm = Booking.objects.create(
            allocation=a_norm, date=TEST_DATE, timeslot=self.slot_0830,
            status="scheduled", snapshot_therapy_name=a_norm.therapy_name,
        )
        TherapistBooking.objects.create(
            therapist=tm, date=TEST_DATE, time_slot=self.slot_0830,
            therapy_name=a_norm.therapy_name, patient_id=p_norm.id,
            visit=a_norm, status="BOOKED",
        )

        pref_ranks = get_patient_priority_ranks(2, has_preferred=True, is_vip=False, allocation=a_norm)
        self.assertTrue(can_displace_therapist_for_slot(tm, TEST_DATE, self.slot_0830, caller_priority_ranks=pref_ranks))
        norm_ranks = get_patient_priority_ranks(2, has_preferred=False, is_vip=False, allocation=a_norm)
        self.assertFalse(can_displace_therapist_for_slot(tm, TEST_DATE, self.slot_0830, caller_priority_ranks=norm_ranks))

    def test_two_hard_treatments_same_patient_ordered_by_priority(self):
        from allocation_engine.core.allocators.prioritization import (
            get_patient_category_priority,
            get_patient_priority_ranks,
        )

        pat = PatientSnapshot.objects.create(
            pat_reg_no="880041", pat_name="Two Hard Pat", pat_sex="Male", pat_age="40", pat_room_no="DS-1"
        )
        hard_norm = TherapyAllocation.objects.create(
            patient=pat, therapy_code="THEB999", therapy_name="Navara Kizhi",
            timeslot=self.slot_0830, from_date=TEST_DATE, to_date=TEST_DATE, days=1, status="draft",
        )
        hard_dp = TherapyAllocation.objects.create(
            patient=pat, therapy_code=self.dp_therapy.therapy_code, therapy_name=self.dp_therapy.therapy_name,
            timeslot=self.slot_0830, from_date=TEST_DATE, to_date=TEST_DATE, days=1, status="draft",
        )
        hard_vasthi = TherapyAllocation.objects.create(
            patient=pat, therapy_code="THEB997", therapy_name="Matra Vasthi",
            timeslot=self.slot_0830, from_date=TEST_DATE, to_date=TEST_DATE, days=1, status="draft",
        )
        from masters.models import SlotMaster
        from datetime import time as dt_time
        slot_0630, _ = SlotMaster.objects.get_or_create(
            slot_number=301,
            defaults={"slot_time": dt_time(6, 30), "slot_name": "Slot 06:30 AM", "is_vamanam_slot": True, "is_active": True},
        )
        hard_vam = TherapyAllocation.objects.create(
            patient=pat, therapy_code="THEB126", therapy_name="Vamanam",
            timeslot=slot_0630, from_date=TEST_DATE, to_date=TEST_DATE, days=1, status="draft",
        )

        ordered = sorted(
            [hard_norm, hard_dp, hard_vasthi, hard_vam],
            key=lambda al: get_patient_priority_ranks(
                get_patient_category_priority(pat, allocation=al),
                has_preferred=False,
                is_vip=False,
                allocation=al,
            ),
        )
        self.assertEqual([a.therapy_name for a in ordered], ["Vamanam", "Matra Vasthi", self.dp_therapy.therapy_name, "Navara Kizhi"])

    def test_vasthi_room_continuity_reuses_previous_room(self):
        from datetime import timedelta
        from Patient.models import TreatmentRoom
        from allocation_engine.rules.vasthi import allocate_vasthi_treatment_room

        TreatmentRoom.objects.get_or_create(room_no="TR-1", defaults={"is_active": True})
        tr2, _ = TreatmentRoom.objects.get_or_create(room_no="TR-2", defaults={"is_active": True})

        pat = PatientSnapshot.objects.create(
            pat_reg_no="880051", pat_name="Vasthi Cont Pat", pat_sex="Male", pat_age="45", pat_room_no="DS-1"
        )
        prev_date = TEST_DATE - timedelta(days=1)
        prev_alloc = TherapyAllocation.objects.create(
            patient=pat, therapy_code="THEB997", therapy_name="Kashaya Vasthi",
            timeslot=self.slot_0830, room=tr2, from_date=prev_date, to_date=TEST_DATE, days=2, status="allocated",
        )
        Booking.objects.create(
            allocation=prev_alloc, date=prev_date, timeslot=self.slot_0830,
            room=tr2, status="scheduled", snapshot_therapy_name="Kashaya Vasthi",
        )

        chosen = allocate_vasthi_treatment_room(
            date=TEST_DATE,
            time_slot=self.slot_0830,
            therapy_name="Kashaya Vasthi",
            patient_id=pat.id,
            patient_staying_room="DS-1",
            patient=pat,
        )
        self.assertIsNotNone(chosen)
        self.assertEqual(chosen.room_no, "TR-2")
