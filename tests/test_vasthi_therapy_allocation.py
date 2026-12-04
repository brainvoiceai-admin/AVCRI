"""
Test Suite: Vasthi Therapy Dynamic Slot & Cottage Room Allocation

Requirements Verified:
1. Vasthi Identification:
   - Dynamic toggle is_vasthi=True on TherapyMaster marks therapy as Vasthi.
   - Therapy group 'Vasthi' is recognized as Vasthi.
   - THEB037 (Mathra Vasthi) is exempt.
2. Dynamic Slot Configuration:
   - Dynamic toggle is_vasthi_slot=True on SlotMaster marks slot as Vasthi slot (defaults to 08:30).
   - get_vasthi_slots() returns active Vasthi slots.
3. Dedicated Vasthi Room Allocation (allocate_vasthi_treatment_room):
   - Vasthi treatment for a patient in a Cottage Room (e.g. CT-1) preferably allocates TRC-1.
   - If more than one patient is admitted in the same Cottage Room, only one patient is assigned
     to the Cottage Room (TRC-1); the remaining patients are assigned to other suitable treatment rooms (TR-1 to TR-16).
   - Non-cottage patients (e.g. DS-1, NR-7) follow normal staying room rules.
   - Existing normal treatment room allocation for non-Vasthi therapies remains completely unaffected.
4. Admin / Management Views:
   - therapy_master_toggle_vasthi toggles is_vasthi.
   - slot_master_toggle_vasthi toggles is_vasthi_slot.
"""

import json
import pytest
from datetime import date, time, timedelta
from unittest.mock import patch
from django.test import TestCase, Client
from django.urls import reverse
from django.contrib.auth import get_user_model
from django.utils import timezone

from masters.models import (
    TherapyMaster,
    SlotMaster,
    TherapyGroup,
    TherapistGrade,
    TherapistMaster,
)
from Patient.models import (
    TreatmentRoom,
    RoomName,
    RoomBooking,
    TherapistBooking,
    AllocationAttempt,
)
from Sheduling.models import (
    PatientSnapshot,
    TherapyAllocation,
    Booking,
    FinalScheduleRun,
    TherapistContinuityPlan,
)
from allocation_engine.core.allocators.slot_policy import get_allowed_slot_values
from reshedule import (
    is_vasthi_treatment,
    get_vasthi_slots,
    allocate_vasthi_treatment_room,
    allocate_treatment_room as reshedule_allocate_treatment_room,
)
from final_allocation import (
    allocate_treatment_room as final_allocate_treatment_room,
    bulk_allocate_for_date,
)


@pytest.mark.django_db
class TestVasthiTherapyAllocation(TestCase):
    def setUp(self):
        # 1. Setup Slots
        self.slot_0830, _ = SlotMaster.objects.get_or_create(
            slot_number=2,
            defaults={"slot_time": time(8, 30), "slot_name": "08:30 AM", "is_active": True, "is_vasthi_slot": True}
        )
        self.slot_0830.is_vasthi_slot = True
        self.slot_0830.is_active = True
        self.slot_0830.save()

        self.slot_1000, _ = SlotMaster.objects.get_or_create(
            slot_number=3,
            defaults={"slot_time": time(10, 0), "slot_name": "10:00 AM", "is_active": True, "is_vasthi_slot": False}
        )
        self.slot_1000.is_vasthi_slot = False
        self.slot_1000.is_active = True
        self.slot_1000.save()

        # 2. Setup Treatment Rooms
        # Cottage Treatment Rooms
        rnc1, _ = RoomName.objects.get_or_create(name="Cottage TRC-1", defaults={"is_active": True})
        self.trc1, _ = TreatmentRoom.objects.get_or_create(
            room_no="TRC-1",
            defaults={"room_name": rnc1, "floor": "G", "is_active": True}
        )
        self.trc1.is_active = True
        self.trc1.save()

        rnc2, _ = RoomName.objects.get_or_create(name="Cottage TRC-2", defaults={"is_active": True})
        self.trc2, _ = TreatmentRoom.objects.get_or_create(
            room_no="TRC-2",
            defaults={"room_name": rnc2, "floor": "G", "is_active": True}
        )
        self.trc2.is_active = True
        self.trc2.save()

        # Standard Treatment Rooms (TR-1, TR-2, TR-3)
        rn1, _ = RoomName.objects.get_or_create(name="Room TR-1", defaults={"is_active": True})
        self.tr1, _ = TreatmentRoom.objects.get_or_create(
            room_no="TR-1",
            defaults={"room_name": rn1, "floor": "G", "is_active": True}
        )
        self.tr1.is_active = True
        self.tr1.save()

        rn2, _ = RoomName.objects.get_or_create(name="Room TR-2", defaults={"is_active": True})
        self.tr2, _ = TreatmentRoom.objects.get_or_create(
            room_no="TR-2",
            defaults={"room_name": rn2, "floor": "G", "is_active": True}
        )
        self.tr2.is_active = True
        self.tr2.save()

        rn3, _ = RoomName.objects.get_or_create(name="Room TR-3", defaults={"is_active": True})
        self.tr3, _ = TreatmentRoom.objects.get_or_create(
            room_no="TR-3",
            defaults={"room_name": rn3, "floor": "G", "is_active": True}
        )
        self.tr3.is_active = True
        self.tr3.save()

        # 3. Setup Therapies
        self.grp_vasthi, _ = TherapyGroup.objects.get_or_create(name="Vasthi", defaults={"is_active": True})

        self.th_kashaya, _ = TherapyMaster.objects.get_or_create(
            therapy_code="THEB020",
            defaults={"therapy_name": "Kashayavasthi", "therapy_group": self.grp_vasthi, "is_vasthi": True, "is_active": True}
        )
        self.th_kashaya.is_vasthi = True
        self.th_kashaya.save()

        self.th_mathra, _ = TherapyMaster.objects.get_or_create(
            therapy_code="THEB037",
            defaults={"therapy_name": "Mathra Vasthi", "therapy_group": self.grp_vasthi, "is_vasthi": False, "is_active": True}
        )
        self.th_mathra.is_vasthi = False
        self.th_mathra.save()

        self.th_abhyanga, _ = TherapyMaster.objects.get_or_create(
            therapy_code="THEB001",
            defaults={"therapy_name": "Abhyanga", "is_vasthi": False, "is_active": True}
        )
        self.th_abhyanga.is_vasthi = False
        self.th_abhyanga.save()

        # 4. User and Client
        User = get_user_model()
        self.admin_user, _ = User.objects.get_or_create(
            username="vasthi_admin",
            defaults={"is_staff": True, "is_superuser": True, "role": "super_admin"}
        )
        self.admin_user.role = "super_admin"
        self.admin_user.set_password("pass123")
        self.admin_user.save()
        self.client = Client()
        self.client.login(username="vasthi_admin", password="pass123")

        self.target_date = date(2026, 11, 10)

    def test_vasthi_identification(self):
        """Test is_vasthi_treatment detection and exception for Mathra Vasthi."""
        self.assertTrue(is_vasthi_treatment(self.th_kashaya.therapy_name, self.th_kashaya.therapy_code))
        self.assertTrue(is_vasthi_treatment("Kashayavasthi"))
        # Mathra Vasthi (THEB037) is exempt
        self.assertFalse(is_vasthi_treatment(self.th_mathra.therapy_name, self.th_mathra.therapy_code))
        # Normal therapy is not Vasthi
        self.assertFalse(is_vasthi_treatment(self.th_abhyanga.therapy_name, self.th_abhyanga.therapy_code))

    def test_dynamic_vasthi_toggle_on_therapy(self):
        """Toggling is_vasthi on any therapy makes it a Vasthi treatment."""
        self.th_abhyanga.is_vasthi = True
        self.th_abhyanga.save()
        self.assertTrue(is_vasthi_treatment(self.th_abhyanga.therapy_name, self.th_abhyanga.therapy_code))

        self.th_abhyanga.is_vasthi = False
        self.th_abhyanga.save()
        self.assertFalse(is_vasthi_treatment(self.th_abhyanga.therapy_name, self.th_abhyanga.therapy_code))

    def test_get_vasthi_slots(self):
        """Test that get_vasthi_slots returns configured active Vasthi slots."""
        slots = get_vasthi_slots()
        self.assertIn("08:30", slots)

    def test_cottage_patient_preferred_vasthi_room(self):
        """
        Rule: For patients admitted to a Cottage Room, the system should preferably
        allocate the Vasthi treatment to the Cottage Room (e.g., CT-1 -> TRC-1).
        """
        p1, _ = PatientSnapshot.objects.get_or_create(
            pat_reg_no="P_COT_1",
            defaults={"pat_name": "Cottage Patient 1", "pat_room_no": "CT-1"}
        )

        room = allocate_vasthi_treatment_room(
            self.target_date,
            self.slot_0830,
            therapy_name=self.th_kashaya.therapy_name,
            patient_staying_room="CT-1",
            patient=p1
        )
        self.assertIsNotNone(room)
        self.assertEqual(room.room_no, "TRC-1")

        # Test through main allocate_treatment_room functions
        res_room = reshedule_allocate_treatment_room(
            self.target_date,
            self.slot_0830,
            therapy_name=self.th_kashaya.therapy_name,
            patient_staying_room="CT-1",
            patient=p1
        )
        self.assertIsNotNone(res_room)
        self.assertEqual(res_room.room_no, "TRC-1")

        final_room = final_allocate_treatment_room(
            self.target_date,
            self.slot_0830,
            therapy_name=self.th_kashaya.therapy_name,
            patient_staying_room="CT-1",
            patient=p1
        )
        self.assertIsNotNone(final_room)
        self.assertEqual(final_room.room_no, "TRC-1")

    def test_multiple_patients_in_same_cottage_room(self):
        """
        Rule: If more than one patient is admitted in the Cottage Room, only one patient
        should be assigned to the Cottage Room for the treatment; the remaining patients
        should be assigned to other suitable treatment rooms.
        """
        p1, _ = PatientSnapshot.objects.get_or_create(
            pat_reg_no="P_COT_1",
            defaults={"pat_name": "Cottage Patient 1", "pat_room_no": "CT-1"}
        )
        p2, _ = PatientSnapshot.objects.get_or_create(
            pat_reg_no="P_COT_2",
            defaults={"pat_name": "Cottage Patient 2", "pat_room_no": "CT-1"}
        )

        # Allocate P1 -> Gets TRC-1
        room_p1 = allocate_vasthi_treatment_room(
            self.target_date,
            self.slot_0830,
            therapy_name=self.th_kashaya.therapy_name,
            patient_staying_room="CT-1",
            patient=p1
        )
        self.assertEqual(room_p1.room_no, "TRC-1")

        # Simulate TRC-1 being booked for P1
        RoomBooking.objects.create(
            room=room_p1,
            date=self.target_date,
            time_slot=self.slot_0830,
            status="BOOKED"
        )

        # Allocate P2 from same cottage CT-1:
        # Since TRC-1 is booked, P2 must be assigned to an alternative suitable room (e.g. TR-1)
        room_p2 = allocate_vasthi_treatment_room(
            self.target_date,
            self.slot_0830,
            therapy_name=self.th_kashaya.therapy_name,
            patient_staying_room="CT-1",
            patient=p2
        )
        self.assertIsNotNone(room_p2)
        self.assertNotEqual(room_p2.room_no, "TRC-1")
        self.assertTrue(room_p2.room_no.startswith("TR-"))

        # Verify through final_allocation.allocate_treatment_room as well
        room_p2_final = final_allocate_treatment_room(
            self.target_date,
            self.slot_0830,
            therapy_name=self.th_kashaya.therapy_name,
            patient_staying_room="CT-1",
            patient=p2
        )
        self.assertIsNotNone(room_p2_final)
        self.assertNotEqual(room_p2_final.room_no, "TRC-1")

    def test_non_cottage_patients_follow_normal_rules(self):
        """Non-cottage patients (e.g., DS-1) follow standard room mapping (TR-1/TR-2)."""
        p_ds, _ = PatientSnapshot.objects.get_or_create(
            pat_reg_no="P_DS_1",
            defaults={"pat_name": "DS Patient", "pat_room_no": "DS-1"}
        )
        room = allocate_vasthi_treatment_room(
            self.target_date,
            self.slot_0830,
            therapy_name=self.th_kashaya.therapy_name,
            patient_staying_room="DS-1",
            patient=p_ds
        )
        self.assertIsNotNone(room)
        self.assertIn(room.room_no, ["TR-1", "TR-2", "TR-3", "TR-4"])

    def test_non_vasthi_therapy_in_cottage_unaffected(self):
        """Normal non-vasthi therapy allocation in CT-1 still uses standard room logic."""
        p_cot, _ = PatientSnapshot.objects.get_or_create(
            pat_reg_no="P_COT_NORM",
            defaults={"pat_name": "Cottage Normal", "pat_room_no": "CT-1"}
        )
        room = reshedule_allocate_treatment_room(
            self.target_date,
            self.slot_1000,
            therapy_name=self.th_abhyanga.therapy_name,
            patient_staying_room="CT-1",
            patient=p_cot
        )
        self.assertEqual(room.room_no, "TRC-1")

    def test_toggle_vasthi_therapy_view(self):
        """Test therapy_master_toggle_vasthi endpoint toggles is_vasthi field."""
        url = reverse("therapy_master_toggle_vasthi", kwargs={"pk": self.th_abhyanga.pk})
        self.assertFalse(self.th_abhyanga.is_vasthi)

        # Toggle to True
        response = self.client.post(url, HTTP_X_REQUESTED_WITH="XMLHttpRequest")
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.json()["is_vasthi"])
        self.th_abhyanga.refresh_from_db()
        self.assertTrue(self.th_abhyanga.is_vasthi)

        # Toggle back to False
        response = self.client.post(url, HTTP_X_REQUESTED_WITH="XMLHttpRequest")
        self.assertEqual(response.status_code, 200)
        self.assertFalse(response.json()["is_vasthi"])
        self.th_abhyanga.refresh_from_db()
        self.assertFalse(self.th_abhyanga.is_vasthi)

    def test_toggle_vasthi_slot_view(self):
        """Test slot_master_toggle_vasthi endpoint toggles is_vasthi_slot field."""
        url = reverse("slot_master_toggle_vasthi", kwargs={"pk": self.slot_1000.pk})
        self.assertFalse(self.slot_1000.is_vasthi_slot)

        # Toggle to True
        response = self.client.post(url, HTTP_X_REQUESTED_WITH="XMLHttpRequest")
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.json()["is_vasthi_slot"])
        self.slot_1000.refresh_from_db()
        self.assertTrue(self.slot_1000.is_vasthi_slot)

        # Toggle back to False
        response = self.client.post(url, HTTP_X_REQUESTED_WITH="XMLHttpRequest")
        self.assertEqual(response.status_code, 200)
        self.assertFalse(response.json()["is_vasthi_slot"])
        self.slot_1000.refresh_from_db()
        self.assertFalse(self.slot_1000.is_vasthi_slot)

    def test_time_slots_api_includes_vasthi_slot(self):
        """Test time_slots API returns is_vasthi_slot attribute."""
        url = reverse("patient:time_slots")
        response = self.client.get(url)
        self.assertEqual(response.status_code, 200)
        data = response.json()
        self.assertIn("slots", data)
        slot_0830_item = next((s for s in data["slots"] if s["start_time"] == "08:30"), None)
        self.assertIsNotNone(slot_0830_item)
        self.assertTrue(slot_0830_item["is_vasthi_slot"])

    def test_get_vasthi_slot_names_and_dynamic_display(self):
        """Test get_vasthi_slot_names returns formatted dynamic names when multiple slots are turned on."""
        from reshedule import get_vasthi_slot_names

        # Initially only slot_0830 (08:30 AM) is on
        names = get_vasthi_slot_names()
        self.assertEqual(len(names), 1)
        self.assertIn("8:30 AM", names[0])

        # Turn on slot_1000 ("Slot 3", 10:00 AM)
        self.slot_1000.is_vasthi_slot = True
        self.slot_1000.slot_name = "Slot 3"
        self.slot_1000.save()

        names_multi = get_vasthi_slot_names()
        self.assertEqual(len(names_multi), 2)
        self.assertTrue(any("10:00 AM" in n for n in names_multi))

        # Check Therapy Master Form GET request displays the dynamic slot names
        url_create = reverse("therapy_master_add")
        res_create = self.client.get(url_create)
        self.assertEqual(res_create.status_code, 200)
        html_create = res_create.content.decode("utf-8")
        # Ensure static condition text is NOT present
        self.assertNotIn("For patients admitted in a Cottage Room, preferably allocates to their Cottage Room", html_create)
        # Ensure dynamic Vasthi slots are present
        self.assertIn("Vasthi Slots:", html_create)
        self.assertIn("10:00 AM", html_create)
        self.assertIn("8:30 AM", html_create)

        # Check Therapy Master Manage page GET request
        url_manage = reverse("therapy_master_manage")
        res_manage = self.client.get(url_manage)
        self.assertEqual(res_manage.status_code, 200)
        html_manage = res_manage.content.decode("utf-8")
        self.assertNotIn("8:30 AM slot; Cottage preferred room rule", html_manage)

    def test_therapy_entry_search_therapies_returns_is_vasthi(self):
        """Test search_therapies action returns is_vasthi flag accurately."""
        url = reverse("patient_therapy") + "?action=search_therapies&q=vasthi"
        res = self.client.get(url)
        self.assertEqual(res.status_code, 200)
        data = res.json()
        kashaya = next((t for t in data if t.get("therapy_code") == "THEB020"), None)
        self.assertIsNotNone(kashaya)
        self.assertTrue(kashaya.get("is_vasthi"))

        mathra = next((t for t in data if t.get("therapy_code") == "THEB037"), None)
        if mathra:
            self.assertFalse(mathra.get("is_vasthi"))

        url_all = reverse("patient_therapy") + "?action=search_therapies&q=abhyanga"
        res_all = self.client.get(url_all)
        self.assertEqual(res_all.status_code, 200)
        abhyanga = next((t for t in res_all.json() if t.get("therapy_code") == "THEB001"), None)
        self.assertIsNotNone(abhyanga)
        self.assertFalse(abhyanga.get("is_vasthi"))

    def test_therapy_entry_slots_vasthi_only_filter(self):
        """Test action=slots with filter_type=vasthi_only returns only Vasthi slots."""
        url_vasthi = reverse("patient_therapy") + "?action=slots&filter_type=vasthi_only"
        res_vasthi = self.client.get(url_vasthi)
        self.assertEqual(res_vasthi.status_code, 200)
        vasthi_slots = res_vasthi.json().get("slots", [])
        self.assertTrue(len(vasthi_slots) >= 1)
        # All returned slots must be vasthi slots
        for s in vasthi_slots:
            self.assertTrue(s.get("is_vasthi_slot"))
            self.assertFalse(s.get("is_vamanam_slot"))
        self.assertTrue(any(s.get("start_time") == "08:30" for s in vasthi_slots))

        # Check regular_only excludes vamanam but includes vasthi & normal slots
        url_reg = reverse("patient_therapy") + "?action=slots&filter_type=regular_only"
        res_reg = self.client.get(url_reg)
        self.assertEqual(res_reg.status_code, 200)
        reg_slots = res_reg.json().get("slots", [])
        for s in reg_slots:
            self.assertFalse(s.get("is_vamanam_slot"))
        self.assertTrue(any(s.get("start_time") == "08:30" for s in reg_slots))
        self.assertTrue(any(s.get("start_time") == "10:00" for s in reg_slots))


@pytest.mark.django_db(transaction=True)
class TestVasthiSchedulingRulesScenarios(TestCase):
    """
    End-to-end tests for Vasthi scheduling rules:
    1. Turn on 08:30 as Vasthi slot & mark treatment as Vasthi in Therapy Master ->
       Add Therapy page only shows Vasthi slots when selected.
    2. Vasthi should be scheduled to Vasthi slot only (08:30 when 08:30 is turned on).
    3. Cancel a Vasthi treatment for a patient at 08:30 and re-add the same Vasthi
       treatment at 08:30 -> allocated to 08:30 slot.
    4. Resume a cancelled Vasthi treatment -> allocated to Vasthi slot (08:30).
    """

    def setUp(self):
        # Slots: 08:30 (Vasthi), 10:00 (normal), 14:30 (normal)
        self.slot_0830, _ = SlotMaster.objects.get_or_create(
            slot_number=2,
            defaults={
                "slot_time": time(8, 30),
                "slot_name": "08:30 AM",
                "is_active": True,
                "is_vasthi_slot": True,
                "is_vamanam_slot": False,
            },
        )
        self.slot_0830.slot_time = time(8, 30)
        self.slot_0830.is_active = True
        self.slot_0830.is_vasthi_slot = True
        self.slot_0830.is_vamanam_slot = False
        self.slot_0830.save()

        self.slot_1000, _ = SlotMaster.objects.get_or_create(
            slot_number=3,
            defaults={
                "slot_time": time(10, 0),
                "slot_name": "10:00 AM",
                "is_active": True,
                "is_vasthi_slot": False,
                "is_vamanam_slot": False,
            },
        )
        self.slot_1000.slot_time = time(10, 0)
        self.slot_1000.is_active = True
        self.slot_1000.is_vasthi_slot = False
        self.slot_1000.is_vamanam_slot = False
        self.slot_1000.save()

        self.slot_1430, _ = SlotMaster.objects.get_or_create(
            slot_number=5,
            defaults={
                "slot_time": time(14, 30),
                "slot_name": "02:30 PM",
                "is_active": True,
                "is_vasthi_slot": False,
                "is_vamanam_slot": False,
            },
        )
        self.slot_1430.slot_time = time(14, 30)
        self.slot_1430.is_active = True
        self.slot_1430.is_vasthi_slot = False
        self.slot_1430.is_vamanam_slot = False
        self.slot_1430.save()

        # Ensure no other active slot is accidentally marked as Vasthi
        SlotMaster.objects.exclude(pk=self.slot_0830.pk).update(is_vasthi_slot=False)

        # Rooms (DS-1 maps to TR-1, TR-2, TR-3, TR-4, TR-7, TR-8)
        for rno in ("TR-1", "TR-2"):
            rn, _ = RoomName.objects.get_or_create(name=f"Room {rno}", defaults={"is_active": True})
            room, _ = TreatmentRoom.objects.get_or_create(
                room_no=rno,
                defaults={"room_name": rn, "floor": "G", "is_active": True},
            )
            room.is_active = True
            room.save()

        # Therapist grade & active therapists
        self.grade, _ = TherapistGrade.objects.get_or_create(
            name="Senior Therapist",
            defaults={"display_order": 1, "is_active": True},
        )
        self.th1, _ = TherapistMaster.objects.get_or_create(
            therapist_code="TH_VASTHI_1",
            defaults={
                "therapist_name": "Vasthi Therapist One",
                "therapist_gender": "Male",
                "therapist_grade": self.grade,
                "employee_code": "EMP_VASTHI_1",
                "is_bathing_therapist": True,
                "is_active": True,
            },
        )
        self.th2, _ = TherapistMaster.objects.get_or_create(
            therapist_code="TH_VASTHI_2",
            defaults={
                "therapist_name": "Vasthi Therapist Two",
                "therapist_gender": "Male",
                "therapist_grade": self.grade,
                "employee_code": "EMP_VASTHI_2",
                "is_bathing_therapist": True,
                "is_active": True,
            },
        )

        # Therapies:
        # 1) Custom therapy with neutral name (not containing "vasthi") to verify dynamic master toggle
        self.custom_therapy, _ = TherapyMaster.objects.get_or_create(
            therapy_code="THEB_VST_CUSTOM",
            defaults={
                "therapy_name": "Custom Detox Protocol",
                "therapy_category": "Medium",
                "therapy_duration": "45",
                "bathing_required": "No",
                "treatment_room_required": "Yes",
                "no_of_senior_therapist": 1,
                "total_no_of_therapist": 1,
                "is_vasthi": False,
                "is_active": True,
            },
        )
        self.custom_therapy.is_vasthi = False
        self.custom_therapy.therapy_group = None
        self.custom_therapy.no_of_senior_therapist = 1
        self.custom_therapy.total_no_of_therapist = 1
        self.custom_therapy.treatment_room_required = "Yes"
        self.custom_therapy.bathing_required = "No"
        self.custom_therapy.is_active = True
        self.custom_therapy.save()

        # 2) Standard Vasthi therapy
        self.grp_vasthi, _ = TherapyGroup.objects.get_or_create(name="Vasthi", defaults={"is_active": True})
        self.kashaya_therapy, _ = TherapyMaster.objects.get_or_create(
            therapy_code="THEB_VST_KASH",
            defaults={
                "therapy_name": "Kashayavasthi Rule Test",
                "therapy_group": self.grp_vasthi,
                "therapy_category": "Medium",
                "therapy_duration": "45",
                "bathing_required": "No",
                "treatment_room_required": "Yes",
                "no_of_senior_therapist": 1,
                "total_no_of_therapist": 1,
                "is_vasthi": True,
                "is_active": True,
            },
        )
        self.kashaya_therapy.is_vasthi = True
        self.kashaya_therapy.no_of_senior_therapist = 1
        self.kashaya_therapy.total_no_of_therapist = 1
        self.kashaya_therapy.treatment_room_required = "Yes"
        self.kashaya_therapy.bathing_required = "No"
        self.kashaya_therapy.is_active = True
        self.kashaya_therapy.save()

        # Admin user & authenticated client
        User = get_user_model()
        self.admin_user, _ = User.objects.get_or_create(
            username="vasthi_sched_admin",
            defaults={"is_staff": True, "is_superuser": True, "role": "super_admin"},
        )
        self.admin_user.role = "super_admin"
        self.admin_user.set_password("pass123")
        self.admin_user.save()

        self.client = Client()
        self.client.force_login(self.admin_user)

        # Always use future dates so _schedule_lock_upto_date() never blocks cancel/allocate
        self.future_base = timezone.localdate() + timedelta(days=10)

    def tearDown(self):
        TherapistContinuityPlan.objects.filter(date__gte=self.future_base).delete()
        AllocationAttempt.objects.filter(date__gte=self.future_base).delete()
        RoomBooking.objects.filter(date__gte=self.future_base).delete()
        TherapistBooking.objects.filter(date__gte=self.future_base).delete()
        Booking.objects.filter(date__gte=self.future_base).delete()
        FinalScheduleRun.objects.filter(run_date__gte=self.future_base).delete()
        TherapyAllocation.objects.filter(patient__pat_reg_no__startswith="PAT-VST-").delete()
        PatientSnapshot.objects.filter(pat_reg_no__startswith="PAT-VST-").delete()

    def _post_therapy_entry(self, action, payload):
        url = reverse("patient_therapy") + f"?action={action}"
        with patch("final_allocation.is_patient_active", return_value=True), \
             patch("reshedule.is_patient_active", return_value=True), \
             patch("allocation_engine.core.primitives.patient_utils.is_patient_active", return_value=True), \
             patch("Sheduling.nurse_allocation.allocate_nurses_for_date", return_value=None):
            return self.client.post(url, data=json.dumps(payload), content_type="application/json")

    def _run_bulk(self, target_date):
        with patch("final_allocation.is_patient_active", return_value=True), \
             patch("allocation_engine.core.primitives.patient_utils.is_patient_active", return_value=True):
            return bulk_allocate_for_date(target_date.isoformat())

    # ------------------------------------------------------------------
    # Scenario 1: Turn on 08:30 as Vasthi slot & mark treatment as Vasthi
    #             -> Add Therapy page shows ONLY Vasthi slots
    # ------------------------------------------------------------------
    def test_scenario_1_toggle_0830_vasthi_slot_and_therapy_shows_only_vasthi_slots_on_add_therapy(self):
        """
        Scenario 1:
        - Start with 08:30 NOT marked as Vasthi slot and custom therapy NOT marked as Vasthi.
        - Turn ON 08:30 via slot_master_toggle_vasthi.
        - Mark custom treatment as Vasthi via therapy_master_toggle_vasthi.
        - On Add Therapy page:
          * search_therapies flags the therapy with is_vasthi=True.
          * action=slots (both by therapy_code/therapy_name and filter_type=vasthi_only)
            returns ONLY the 08:30 Vasthi slot (excluding 10:00 and 14:30).
        """
        # Start with both toggles OFF
        self.slot_0830.is_vasthi_slot = False
        self.slot_0830.save(update_fields=["is_vasthi_slot"])
        self.custom_therapy.is_vasthi = False
        self.custom_therapy.save(update_fields=["is_vasthi"])

        # 1. Turn ON 08:30 as Vasthi slot in Slot Master
        slot_toggle_url = reverse("slot_master_toggle_vasthi", kwargs={"pk": self.slot_0830.pk})
        slot_resp = self.client.post(slot_toggle_url, HTTP_X_REQUESTED_WITH="XMLHttpRequest")
        self.assertEqual(slot_resp.status_code, 200)
        self.assertTrue(slot_resp.json()["is_vasthi_slot"])
        self.slot_0830.refresh_from_db()
        self.assertTrue(self.slot_0830.is_vasthi_slot)

        # 2. Mark treatment as Vasthi in Therapy Master
        th_toggle_url = reverse("therapy_master_toggle_vasthi", kwargs={"pk": self.custom_therapy.pk})
        th_resp = self.client.post(th_toggle_url, HTTP_X_REQUESTED_WITH="XMLHttpRequest")
        self.assertEqual(th_resp.status_code, 200)
        self.assertTrue(th_resp.json()["is_vasthi"])
        self.custom_therapy.refresh_from_db()
        self.assertTrue(self.custom_therapy.is_vasthi)

        # 3. Verify Add Therapy search_therapies reports is_vasthi=True for the selected treatment
        search_url = reverse("patient_therapy") + "?action=search_therapies&q=Custom Detox"
        search_resp = self.client.get(search_url)
        self.assertEqual(search_resp.status_code, 200)
        matched = next(
            (t for t in search_resp.json() if t.get("therapy_code") == self.custom_therapy.therapy_code),
            None,
        )
        self.assertIsNotNone(matched)
        self.assertTrue(matched["is_vasthi"])

        # 4. Selecting this treatment on Add Therapy -> slots API returns ONLY Vasthi slot (08:30)
        slots_by_therapy_url = (
            reverse("patient_therapy")
            + f"?action=slots&therapy_code={self.custom_therapy.therapy_code}"
            + f"&therapy_name={self.custom_therapy.therapy_name}"
        )
        res_by_therapy = self.client.get(slots_by_therapy_url)
        self.assertEqual(res_by_therapy.status_code, 200)
        returned_times = [s["start_time"] for s in res_by_therapy.json().get("slots", [])]
        self.assertEqual(
            returned_times,
            ["08:30"],
            f"Add Therapy slots for a Vasthi treatment must show ONLY 08:30 Vasthi slot, got {returned_times}",
        )

        # Also verify filter_type=vasthi_only used by Add Therapy JS
        slots_vasthi_only_url = reverse("patient_therapy") + "?action=slots&filter_type=vasthi_only"
        res_vasthi_only = self.client.get(slots_vasthi_only_url)
        self.assertEqual(res_vasthi_only.status_code, 200)
        vasthi_only_slots = res_vasthi_only.json().get("slots", [])
        self.assertEqual([s["start_time"] for s in vasthi_only_slots], ["08:30"])
        self.assertTrue(all(s["is_vasthi_slot"] for s in vasthi_only_slots))

    # ------------------------------------------------------------------
    # Scenario 2: Vasthi should be scheduled to Vasthi slot only (08:30)
    # ------------------------------------------------------------------
    def test_scenario_2_vasthi_scheduled_to_vasthi_slot_only(self):
        """
        Scenario 2:
        With 08:30 turned on as the Vasthi slot:
        - Submitting a Vasthi therapy on Add Therapy (even if a non-Vasthi slot 10:00
          is posted) normalizes to 08:30 and bulk_allocate_for_date schedules it to 08:30.
        - A draft Vasthi booking seeded on non-Vasthi slot 10:00 is forced by
          bulk_allocate_for_date onto 08:30 (Booking, RoomBooking, TherapistBooking all 08:30).
        - Slot policy restricts Vasthi treatments strictly to ['08:30'].
        """
        target_d1 = self.future_base + timedelta(days=1)
        target_d2 = self.future_base + timedelta(days=2)

        # Mark custom therapy as Vasthi
        self.custom_therapy.is_vasthi = True
        self.custom_therapy.save(update_fields=["is_vasthi"])

        # Part A: Add Therapy action=allocate with non-Vasthi slot '10:00' -> normalized to 08:30
        resp = self._post_therapy_entry(
            "allocate",
            {
                "patient_reg_no": "PAT-VST-S2A",
                "patient_name": "Vasthi Patient S2A",
                "patient_sex": "Male",
                "patient_age": "40",
                "patient_room_no": "DS-1",
                "therapy_code": self.custom_therapy.therapy_code,
                "therapy_name": self.custom_therapy.therapy_name,
                "from_date": target_d1.isoformat(),
                "to_date": target_d1.isoformat(),
                "timeslot": "10:00",  # non-Vasthi slot should be forced to 08:30
            },
        )
        self.assertEqual(resp.status_code, 201, f"Allocate failed: {resp.content}")
        alloc_id = resp.json()["allocation_id"]
        alloc = TherapyAllocation.objects.get(pk=alloc_id)
        self.assertEqual(alloc.timeslot_id, self.slot_0830.id)

        bk1 = Booking.objects.get(allocation=alloc, date=target_d1)
        self.assertEqual(bk1.timeslot_id, self.slot_0830.id)

        bulk_res1 = self._run_bulk(target_d1)
        self.assertTrue(bulk_res1["success"])
        self.assertEqual(bulk_res1["successful"], 1)

        bk1.refresh_from_db()
        self.assertEqual(bk1.status, "scheduled")
        self.assertEqual(bk1.timeslot_id, self.slot_0830.id)
        self.assertTrue(
            RoomBooking.objects.filter(visit=bk1, date=target_d1, time_slot=self.slot_0830, status="BOOKED").exists()
        )
        self.assertTrue(
            TherapistBooking.objects.filter(visit=alloc, date=target_d1, time_slot=self.slot_0830, status="BOOKED").exists()
        )

        # Part B: Draft Vasthi booking directly seeded on non-Vasthi slot 10:00 -> bulk_allocate_for_date moves to 08:30
        pat2 = PatientSnapshot.objects.create(
            pat_reg_no="PAT-VST-S2B",
            pat_name="Vasthi Patient S2B",
            pat_sex="Male",
            pat_age="42",
            pat_room_no="DS-1",
        )
        alloc2 = TherapyAllocation.objects.create(
            patient=pat2,
            therapy_code=self.kashaya_therapy.therapy_code,
            therapy_name=self.kashaya_therapy.therapy_name,
            from_date=target_d2,
            to_date=target_d2,
            days=1,
            timeslot=self.slot_1000,  # non-Vasthi slot
            status="draft",
        )
        bk2 = Booking.objects.create(
            allocation=alloc2,
            date=target_d2,
            timeslot=self.slot_1000,  # non-Vasthi slot
            status="draft",
            snapshot_therapy_name=self.kashaya_therapy.therapy_name,
        )

        bulk_res2 = self._run_bulk(target_d2)
        self.assertTrue(bulk_res2["success"])
        self.assertEqual(bulk_res2["successful"], 1)

        bk2.refresh_from_db()
        self.assertEqual(bk2.status, "scheduled")
        self.assertEqual(
            bk2.timeslot_id,
            self.slot_0830.id,
            "Vasthi draft booking on 10:00 must be scheduled strictly to Vasthi slot 08:30",
        )
        self.assertTrue(
            RoomBooking.objects.filter(visit=bk2, date=target_d2, time_slot=self.slot_0830, status="BOOKED").exists()
        )
        self.assertTrue(
            TherapistBooking.objects.filter(visit=alloc2, date=target_d2, time_slot=self.slot_0830, status="BOOKED").exists()
        )

        # Part C: Slot policy restricts allowed slots to Vasthi slot only
        allowed = get_allowed_slot_values(
            "IP",
            "Medium",
            therapy_name=self.kashaya_therapy.therapy_name,
            therapy_code=self.kashaya_therapy.therapy_code,
        )
        self.assertEqual(allowed, ["08:30"])

    # ------------------------------------------------------------------
    # Scenario 3: Cancel Vasthi at 08:30 and re-add same Vasthi at 08:30
    #             -> allocated to 08:30 slot
    # ------------------------------------------------------------------
    def test_scenario_3_cancel_vasthi_at_0830_and_readd_same_vasthi_at_0830(self):
        """
        Scenario 3:
        - Patient is scheduled for a Vasthi treatment at 08:30 (FinalScheduleRun exists).
        - Cancel that Vasthi treatment via action=cancel_therapy.
        - Re-add the exact same Vasthi treatment for the same patient at 08:30 via action=allocate.
        - Expected: The newly added Vasthi treatment is allocated (scheduled) cleanly to 08:30.
        """
        target_d = self.future_base + timedelta(days=5)
        FinalScheduleRun.objects.get_or_create(run_date=target_d)

        payload = {
            "patient_reg_no": "PAT-VST-S3",
            "patient_name": "Vasthi Cancel Readd Patient",
            "patient_sex": "Male",
            "patient_age": "45",
            "patient_room_no": "DS-1",
            "therapy_code": self.kashaya_therapy.therapy_code,
            "therapy_name": self.kashaya_therapy.therapy_name,
            "from_date": target_d.isoformat(),
            "to_date": target_d.isoformat(),
            "timeslot": "08:30",
        }

        # 1. Initial add + auto-allocation at 08:30
        add1_resp = self._post_therapy_entry("allocate", payload)
        self.assertEqual(add1_resp.status_code, 201, f"Initial allocate failed: {add1_resp.content}")
        alloc1_id = add1_resp.json()["allocation_id"]
        bk1 = Booking.objects.get(allocation_id=alloc1_id, date=target_d)
        self.assertEqual(bk1.status, "scheduled")
        self.assertEqual(bk1.timeslot_id, self.slot_0830.id)

        # 2. Cancel the Vasthi treatment at 08:30
        cancel_resp = self._post_therapy_entry(
            "cancel_therapy",
            {
                "allocation_id": alloc1_id,
                "cancel_from": target_d.isoformat(),
                "cancel_to": target_d.isoformat(),
                "reason": "Patient requested cancellation",
            },
        )
        self.assertEqual(cancel_resp.status_code, 200, f"Cancel failed: {cancel_resp.content}")
        bk1.refresh_from_db()
        self.assertEqual(bk1.status, "cancelled")
        self.assertIsNone(bk1.room)
        self.assertFalse(
            RoomBooking.objects.filter(
                visit=bk1, date=target_d, time_slot=self.slot_0830, status="BOOKED"
            ).exists()
        )
        self.assertFalse(
            TherapistBooking.objects.filter(
                visit_id=alloc1_id, date=target_d, time_slot=self.slot_0830, status="BOOKED"
            ).exists()
        )

        # 3. Re-add the SAME Vasthi treatment for the SAME patient at 08:30
        add2_resp = self._post_therapy_entry("allocate", payload)
        self.assertEqual(add2_resp.status_code, 201, f"Re-add allocate failed: {add2_resp.content}")
        add2_data = add2_resp.json()
        self.assertFalse(add2_data.get("deduplicated", False), "Must create a new allocation after cancellation")
        alloc2_id = add2_data["allocation_id"]
        self.assertNotEqual(alloc2_id, alloc1_id)

        bk2 = Booking.objects.get(allocation_id=alloc2_id, date=target_d)
        self.assertEqual(
            bk2.status,
            "scheduled",
            f"Re-added Vasthi booking should be scheduled at 08:30, failure_reason={bk2.failure_reason!r}",
        )
        self.assertEqual(bk2.timeslot_id, self.slot_0830.id)
        self.assertIsNotNone(bk2.room)
        self.assertTrue(
            RoomBooking.objects.filter(
                visit=bk2, date=target_d, time_slot=self.slot_0830, status="BOOKED"
            ).exists()
        )
        self.assertTrue(
            TherapistBooking.objects.filter(
                visit_id=alloc2_id, date=target_d, time_slot=self.slot_0830, status="BOOKED"
            ).exists()
        )

    # ------------------------------------------------------------------
    # Scenario 4: Resume a cancelled Vasthi treatment -> allocated to Vasthi slot
    # ------------------------------------------------------------------
    def test_scenario_4_resume_vasthi_treatment_allocates_to_vasthi_slot(self):
        """
        Scenario 4:
        - Path A (FinalScheduleRun exists): Schedule Vasthi at 08:30 -> cancel ->
          resume_therapy immediately allocates the resumed booking to the Vasthi slot (08:30).
        - Path B (Before FinalScheduleRun): Cancel draft Vasthi -> resume_therapy restores
          draft -> bulk_allocate_for_date schedules it to the Vasthi slot (08:30).
        """
        # --- Path A: Immediate allocation on resume when FinalScheduleRun exists ---
        d_live = self.future_base + timedelta(days=8)
        FinalScheduleRun.objects.get_or_create(run_date=d_live)

        add_resp = self._post_therapy_entry(
            "allocate",
            {
                "patient_reg_no": "PAT-VST-S4A",
                "patient_name": "Vasthi Resume Live Patient",
                "patient_sex": "Male",
                "patient_age": "48",
                "patient_room_no": "DS-1",
                "therapy_code": self.kashaya_therapy.therapy_code,
                "therapy_name": self.kashaya_therapy.therapy_name,
                "from_date": d_live.isoformat(),
                "to_date": d_live.isoformat(),
                "timeslot": "08:30",
            },
        )
        self.assertEqual(add_resp.status_code, 201)
        alloc_live_id = add_resp.json()["allocation_id"]
        bk_live = Booking.objects.get(allocation_id=alloc_live_id, date=d_live)
        self.assertEqual(bk_live.status, "scheduled")
        self.assertEqual(bk_live.timeslot_id, self.slot_0830.id)

        # Cancel
        cancel_resp = self._post_therapy_entry(
            "cancel_therapy",
            {
                "allocation_id": alloc_live_id,
                "cancel_from": d_live.isoformat(),
                "cancel_to": d_live.isoformat(),
                "reason": "Temporary hold",
            },
        )
        self.assertEqual(cancel_resp.status_code, 200)
        bk_live.refresh_from_db()
        self.assertEqual(bk_live.status, "cancelled")

        # Resume -> should auto-allocate strictly to Vasthi slot (08:30)
        resume_resp = self._post_therapy_entry(
            "resume_therapy",
            {
                "allocation_id": alloc_live_id,
                "resume_date": d_live.isoformat(),
            },
        )
        self.assertEqual(resume_resp.status_code, 200, f"Resume failed: {resume_resp.content}")

        bk_live.refresh_from_db()
        self.assertEqual(
            bk_live.status,
            "scheduled",
            f"Resumed Vasthi booking must be allocated, failure_reason={bk_live.failure_reason!r}",
        )
        self.assertEqual(bk_live.timeslot_id, self.slot_0830.id)
        self.assertIsNotNone(bk_live.room)
        self.assertTrue(
            RoomBooking.objects.filter(
                visit=bk_live, date=d_live, time_slot=self.slot_0830, status="BOOKED"
            ).exists()
        )
        self.assertTrue(
            TherapistBooking.objects.filter(
                visit_id=alloc_live_id, date=d_live, time_slot=self.slot_0830, status="BOOKED"
            ).exists()
        )

        # --- Path B: Resume before FinalScheduleRun -> draft -> bulk_allocate_for_date ---
        d_draft = self.future_base + timedelta(days=9)
        add_draft_resp = self._post_therapy_entry(
            "allocate",
            {
                "patient_reg_no": "PAT-VST-S4B",
                "patient_name": "Vasthi Resume Draft Patient",
                "patient_sex": "Male",
                "patient_age": "50",
                "patient_room_no": "DS-1",
                "therapy_code": self.kashaya_therapy.therapy_code,
                "therapy_name": self.kashaya_therapy.therapy_name,
                "from_date": d_draft.isoformat(),
                "to_date": d_draft.isoformat(),
                "timeslot": "08:30",
            },
        )
        self.assertEqual(add_draft_resp.status_code, 201)
        alloc_draft_id = add_draft_resp.json()["allocation_id"]
        bk_draft = Booking.objects.get(allocation_id=alloc_draft_id, date=d_draft)
        self.assertEqual(bk_draft.status, "draft")

        # Cancel then resume
        self.assertEqual(
            self._post_therapy_entry(
                "cancel_therapy",
                {
                    "allocation_id": alloc_draft_id,
                    "cancel_from": d_draft.isoformat(),
                    "cancel_to": d_draft.isoformat(),
                    "reason": "Temporary hold before schedule run",
                },
            ).status_code,
            200,
        )
        self.assertEqual(
            self._post_therapy_entry(
                "resume_therapy",
                {
                    "allocation_id": alloc_draft_id,
                    "resume_date": d_draft.isoformat(),
                },
            ).status_code,
            200,
        )
        bk_draft.refresh_from_db()
        self.assertEqual(bk_draft.status, "draft")

        # Run Final Schedule -> allocated to 08:30 Vasthi slot
        res_draft = self._run_bulk(d_draft)
        self.assertTrue(res_draft["success"])
        self.assertEqual(res_draft["successful"], 1)

        bk_draft.refresh_from_db()
        self.assertEqual(bk_draft.status, "scheduled")
        self.assertEqual(bk_draft.timeslot_id, self.slot_0830.id)
        self.assertIsNotNone(bk_draft.room)
        self.assertTrue(
            RoomBooking.objects.filter(
                visit=bk_draft, date=d_draft, time_slot=self.slot_0830, status="BOOKED"
            ).exists()
        )
        self.assertTrue(
            TherapistBooking.objects.filter(
                visit_id=alloc_draft_id, date=d_draft, time_slot=self.slot_0830, status="BOOKED"
            ).exists()
        )

