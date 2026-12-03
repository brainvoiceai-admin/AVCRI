"""
Test Suite: Vamanam Therapy Dynamic Slot & Room Allocation

Requirements Verified:
1. When a therapy has is_vamanam=True (or matches Vamanam in TherapyMaster):
   - Allowed slots are EXCLUSIVELY Vamanam slots (e.g., 05:00 AM, 05:30 AM).
   - Regular therapies NEVER receive Vamanam slots (strictly excluded from allowed slots).
2. Treatment room allocation:
   - Only rooms with is_vamanam_room=True in TreatmentRoom are eligible.
   - If all Vamanam rooms are occupied, allocation fails with a descriptive reason.
   - Dynamic toggle of is_vamanam_room immediately reflects in room availability.
3. Views and Management:
   - slot_master_toggle_vamanam toggles is_vamanam_slot between True and False.
   - treatment_room_master_toggle_vamanam toggles is_vamanam_room between True and False.
   - SlotMasterManagementView separates regular_slot_list and vamanam_slot_list.
"""

import pytest
from datetime import date, time
from django.test import TestCase, Client
from django.urls import reverse
from django.contrib.auth import get_user_model

from masters.models import TherapyMaster, SlotMaster, TherapistMaster, TherapistGrade
from Patient.models import TreatmentRoom, RoomName, RoomBooking
from Sheduling.models import PatientSnapshot, TherapyAllocation, Booking
from reshedule import (
    get_allowed_slot_values,
    is_vamanam_treatment,
    get_vamanam_slots,
    get_vamanam_treatment_rooms,
    allocate_treatment_room as reshedule_allocate_treatment_room,
)
from final_allocation import allocate_treatment_room as final_allocate_treatment_room


@pytest.mark.django_db
class TestVamanamTherapyAllocation(TestCase):
    def setUp(self):
        # 1. Setup Slots
        self.slot_0500, _ = SlotMaster.objects.get_or_create(
            slot_number=8,
            defaults={"slot_time": time(5, 0), "slot_name": "05:00 AM", "is_active": True, "is_vamanam_slot": True}
        )
        self.slot_0500.is_vamanam_slot = True
        self.slot_0500.is_active = True
        self.slot_0500.save()

        self.slot_0530, _ = SlotMaster.objects.get_or_create(
            slot_number=9,
            defaults={"slot_time": time(5, 30), "slot_name": "05:30 AM", "is_active": True, "is_vamanam_slot": True}
        )
        self.slot_0530.is_vamanam_slot = True
        self.slot_0530.is_active = True
        self.slot_0530.save()

        self.slot_0830, _ = SlotMaster.objects.get_or_create(
            slot_number=2,
            defaults={"slot_time": time(8, 30), "slot_name": "08:30 AM", "is_active": True, "is_vamanam_slot": False}
        )
        self.slot_0830.is_vamanam_slot = False
        self.slot_0830.is_active = True
        self.slot_0830.save()

        self.slot_1000, _ = SlotMaster.objects.get_or_create(
            slot_number=3,
            defaults={"slot_time": time(10, 0), "slot_name": "10:00 AM", "is_active": True, "is_vamanam_slot": False}
        )
        self.slot_1000.is_vamanam_slot = False
        self.slot_1000.is_active = True
        self.slot_1000.save()

        # 2. Setup Treatment Rooms
        rn1, _ = RoomName.objects.get_or_create(name="Room TR-1", defaults={"is_active": True})
        self.tr1, _ = TreatmentRoom.objects.get_or_create(
            room_no="TR-1",
            defaults={"room_name": rn1, "floor": "G", "is_active": True, "is_vamanam_room": False}
        )
        self.tr1.is_vamanam_room = False
        self.tr1.save()

        rn_vam1, _ = RoomName.objects.get_or_create(name="Room TR-VAM1", defaults={"is_active": True})
        self.tr_vam1, _ = TreatmentRoom.objects.get_or_create(
            room_no="TR-VAM1",
            defaults={"room_name": rn_vam1, "floor": "G", "is_active": True, "is_vamanam_room": True}
        )
        self.tr_vam1.is_vamanam_room = True
        self.tr_vam1.save()

        # 3. Create Therapist
        self.grade_sr, _ = TherapistGrade.objects.get_or_create(
            name="Senior Therapist",
            defaults={"display_order": 2, "is_active": True}
        )
        self.therapist_male = TherapistMaster.objects.create(
            therapist_code="TH_VAM_M1",
            therapist_name="Suresh Kumar",
            therapist_gender="Male",
            therapist_grade=self.grade_sr,
            employee_code="EMP_VAM_01",
            is_bathing_therapist=True,
            is_active=True
        )

        # 4. Therapies
        self.regular_therapy = TherapyMaster.objects.create(
            therapy_code="THEB901_REG",
            therapy_name="Abhyanga Regular",
            therapy_category="Medium",
            therapy_duration="45 mins",
            bathing_required="No",
            treatment_room_required="Yes",
            cost_of_therapy=1000,
            patient_type="IP",
            is_vamanam=False,
            no_of_senior_therapist=1,
            total_no_of_therapist=1,
            is_active=True
        )

        self.vamanam_therapy = TherapyMaster.objects.create(
            therapy_code="THEB902_VAM",
            therapy_name="Vamanam Special",
            therapy_category="Major",
            therapy_duration="60 mins",
            bathing_required="No",
            treatment_room_required="Yes",
            cost_of_therapy=2500,
            patient_type="IP",
            is_vamanam=True,
            no_of_senior_therapist=1,
            total_no_of_therapist=1,
            is_active=True
        )

        # 5. Patient Snapshot
        self.target_date = date(2026, 6, 15)
        self.patient = PatientSnapshot.objects.create(
            pat_reg_no="600088",
            pat_name="Mr. Vamanam Test Patient",
            pat_sex="Male",
            pat_age="40",
            pat_room_no="DS-1"
        )

    def test_is_vamanam_treatment_detection(self):
        """Validates detection via flag, code and name."""
        assert is_vamanam_treatment(therapy_code=self.vamanam_therapy.therapy_code) is True
        assert is_vamanam_treatment(therapy_name="Vamanam Karma") is True
        assert is_vamanam_treatment(therapy_code=self.regular_therapy.therapy_code) is False
        assert is_vamanam_treatment(therapy_name=self.regular_therapy.therapy_name) is False

    def test_vamanam_slots_retrieval(self):
        """get_vamanam_slots() returns active vamanam slot times."""
        slots = get_vamanam_slots()
        assert "05:00" in slots
        assert "05:30" in slots
        assert "08:30" not in slots

    def test_vamanam_allowed_slots_exclusivity(self):
        """Vamanam therapy strictly gets Vamanam slots; regular therapy never gets Vamanam slots."""
        vam_slots = get_allowed_slot_values(
            patient_type="IP",
            therapy_category="Major",
            therapy_name=self.vamanam_therapy.therapy_name,
            therapy_code=self.vamanam_therapy.therapy_code
        )
        assert "05:00" in vam_slots
        assert "05:30" in vam_slots
        assert "08:30" not in vam_slots
        assert "10:00" not in vam_slots

        reg_slots = get_allowed_slot_values(
            patient_type="IP",
            therapy_category="Medium",
            therapy_name=self.regular_therapy.therapy_name,
            therapy_code=self.regular_therapy.therapy_code
        )
        assert "05:00" not in reg_slots
        assert "05:30" not in reg_slots
        assert "08:30" in reg_slots

    def test_final_allocation_vamanam_treatment_room(self):
        """final_allocation allocate_treatment_room assigns Vamanam room."""
        room_vam = final_allocate_treatment_room(
            date=self.target_date,
            time_slot=self.slot_0500,
            therapy_name=self.vamanam_therapy.therapy_name,
            patient_staying_room="DS-1",
            patient=self.patient
        )
        assert room_vam is not None
        assert room_vam.room_no == "TR-VAM1"

    def test_final_allocation_vamanam_room_unavailable_when_occupied(self):
        """When all Vamanam rooms are booked, regular rooms are NOT borrowed."""
        RoomBooking.objects.create(
            room=self.tr_vam1,
            date=self.target_date,
            time_slot=self.slot_0500,
            status="BOOKED"
        )
        room_vam = final_allocate_treatment_room(
            date=self.target_date,
            time_slot=self.slot_0500,
            therapy_name=self.vamanam_therapy.therapy_name,
            patient_staying_room="DS-1",
            patient=self.patient
        )
        assert room_vam is None

    def test_reshedule_vamanam_treatment_room_allocation(self):
        """reshedule allocate_treatment_room strictly allocates rooms configured with is_vamanam_room=True."""
        allocated_room = reshedule_allocate_treatment_room(
            date=self.target_date,
            time_slot=self.slot_0500,
            therapy_name=self.vamanam_therapy.therapy_name,
            patient_staying_room="DS-1",
            patient=self.patient
        )

        assert allocated_room is not None
        assert allocated_room.room_no == "TR-VAM1"

    def test_reshedule_vamanam_room_unavailable_when_occupied(self):
        """In reshedule, if all Vamanam rooms are occupied, regular rooms are NOT borrowed."""
        RoomBooking.objects.create(
            room=self.tr_vam1,
            date=self.target_date,
            time_slot=self.slot_0500,
            status="BOOKED"
        )

        allocated_room = reshedule_allocate_treatment_room(
            date=self.target_date,
            time_slot=self.slot_0500,
            therapy_name=self.vamanam_therapy.therapy_name,
            patient_staying_room="DS-1",
            patient=self.patient
        )

        assert allocated_room is None

    def test_dynamic_vamanam_room_toggle(self):
        """Enabling is_vamanam_room on TR-1 dynamically allows it to be used for Vamanam."""
        self.tr1.is_vamanam_room = True
        self.tr1.save()

        vamanam_rooms = get_vamanam_treatment_rooms()
        assert "TR-1" in vamanam_rooms

        self.tr1.is_vamanam_room = False
        self.tr1.save()

        vamanam_rooms_after = get_vamanam_treatment_rooms()
        assert "TR-1" not in vamanam_rooms_after

    def test_slot_master_toggle_vamanam_view(self):
        """Validates slot toggle view converts regular slot to vamanam and back."""
        User = get_user_model()
        admin_user, _ = User.objects.get_or_create(
            username="test_superadmin_vam",
            defaults={"is_superuser": True, "is_staff": True, "role": "super_admin"}
        )
        if getattr(admin_user, 'role', None) != 'super_admin':
            admin_user.role = 'super_admin'
            admin_user.save()

        client = Client()
        client.force_login(admin_user)

        url = reverse("slot_master_toggle_vamanam", kwargs={"pk": self.slot_0830.pk})
        response = client.get(url, follow=True)
        assert response.status_code == 200

        self.slot_0830.refresh_from_db()
        assert self.slot_0830.is_vamanam_slot is True

        # Toggle back
        response2 = client.get(url, follow=True)
        assert response2.status_code == 200

        self.slot_0830.refresh_from_db()
        assert self.slot_0830.is_vamanam_slot is False

    def test_treatment_room_master_toggle_vamanam_view(self):
        """Validates treatment room toggle view converts room to vamanam and back."""
        User = get_user_model()
        admin_user, _ = User.objects.get_or_create(
            username="test_superadmin_vam_room",
            defaults={"is_superuser": True, "is_staff": True, "role": "super_admin"}
        )
        if getattr(admin_user, 'role', None) != 'super_admin':
            admin_user.role = 'super_admin'
            admin_user.save()

        client = Client()
        client.force_login(admin_user)

        url = reverse("treatment_room_master_toggle_vamanam", kwargs={"pk": self.tr1.room_no})
        response = client.get(url, follow=True)
        assert response.status_code == 200

        self.tr1.refresh_from_db()
        assert self.tr1.is_vamanam_room is True

        # Toggle back
        response2 = client.get(url, follow=True)
        assert response2.status_code == 200

        self.tr1.refresh_from_db()
        assert self.tr1.is_vamanam_room is False

    def test_therapy_entry_search_therapies_api_includes_vamanam_flag(self):
        """Validates that search_therapies endpoint returns is_vamanam boolean flag."""
        User = get_user_model()
        doctor_user, _ = User.objects.get_or_create(
            username="test_doc_vam",
            defaults={"is_superuser": True, "is_staff": True, "role": "doctor"}
        )
        client = Client()
        client.force_login(doctor_user)

        url = reverse("patient_therapy") + "?action=search_therapies&q=Vamanam"
        response = client.get(url)
        assert response.status_code == 200
        data = response.json()
        assert len(data) > 0
        vam_item = next(item for item in data if item["therapy_code"] == self.vamanam_therapy.therapy_code)
        assert vam_item["is_vamanam"] is True

        # Regular therapy
        url_reg = reverse("patient_therapy") + f"?action=search_therapies&q={self.regular_therapy.therapy_name}"
        response_reg = client.get(url_reg)
        data_reg = response_reg.json()
        reg_item = next(item for item in data_reg if item["therapy_code"] == self.regular_therapy.therapy_code)
        assert reg_item["is_vamanam"] is False

    def test_therapy_entry_slots_api_vamanam_filtering(self):
        """Validates action=slots on Add Therapy endpoint filters Vamanam vs Normal slots."""
        User = get_user_model()
        doctor_user, _ = User.objects.get_or_create(
            username="test_doc_vam_slots",
            defaults={"is_superuser": True, "is_staff": True, "role": "doctor"}
        )
        client = Client()
        client.force_login(doctor_user)

        # 1. When filter_type=vamanam_only or is_vamanam=true: show ONLY vamanam slots
        url_vam = reverse("patient_therapy") + "?action=slots&filter_type=vamanam_only"
        res_vam = client.get(url_vam)
        assert res_vam.status_code == 200
        slots_vam = [s["start_time"] for s in res_vam.json().get("slots", [])]
        assert "05:00" in slots_vam
        assert "05:30" in slots_vam
        assert "08:30" not in slots_vam
        assert "10:00" not in slots_vam

        # 2. When filter_type=regular_only or is_vamanam=false: show other slots EXCEPT vamanam slots
        url_reg = reverse("patient_therapy") + "?action=slots&filter_type=regular_only"
        res_reg = client.get(url_reg)
        assert res_reg.status_code == 200
        slots_reg = [s["start_time"] for s in res_reg.json().get("slots", [])]
        assert "05:00" not in slots_reg
        assert "05:30" not in slots_reg
        assert "08:30" in slots_reg
        assert "10:00" in slots_reg

    def test_patient_views_time_slots_api_filtering(self):
        """Validates /time_slots/ endpoint filters Vamanam vs Normal slots."""
        client = Client()

        # Vamanam filter
        res_vam = client.get(reverse("patient:time_slots") + "?filter_type=vamanam_only")
        assert res_vam.status_code == 200
        times_vam = [s["start_time"] for s in res_vam.json().get("slots", [])]
        assert "05:00" in times_vam
        assert "05:30" in times_vam
        assert "08:30" not in times_vam

        # Regular filter
        res_reg = client.get(reverse("patient:time_slots") + "?filter_type=regular_only")
        assert res_reg.status_code == 200
        times_reg = [s["start_time"] for s in res_reg.json().get("slots", [])]
        assert "05:00" not in times_reg
        assert "05:30" not in times_reg
        assert "08:30" in times_reg

    def test_allocate_therapy_endpoint_vamanam_slot_validation(self):
        """Validates allocate_therapy blocks regular therapy in Vamanam slot and vice-versa."""
        User = get_user_model()
        doctor_user, _ = User.objects.get_or_create(
            username="test_doc_alloc_vam",
            defaults={"is_superuser": True, "is_staff": True, "role": "doctor"}
        )
        client = Client()
        client.force_login(doctor_user)

        import json

        # Attempt to allocate regular therapy in a Vamanam slot (05:00) -> Must be rejected!
        payload_reg = {
            "patient_reg_no": self.patient.pat_reg_no,
            "therapy_code": self.regular_therapy.therapy_code,
            "therapy_name": self.regular_therapy.therapy_name,
            "from_date": "2026-06-15",
            "to_date": "2026-06-15",
            "timeslot": "05:00"
        }
        res_reg = client.post(
            reverse("allocate_therapy"),
            data=json.dumps(payload_reg),
            content_type="application/json"
        )
        assert res_reg.status_code == 400
        assert "vamanam_slot_exclusive" in res_reg.json().get("error", "")

        # Attempt to allocate Vamanam therapy in a regular slot (08:30) -> Must be rejected!
        payload_vam = {
            "patient_reg_no": self.patient.pat_reg_no,
            "therapy_code": self.vamanam_therapy.therapy_code,
            "therapy_name": self.vamanam_therapy.therapy_name,
            "from_date": "2026-06-15",
            "to_date": "2026-06-15",
            "timeslot": "08:30"
        }
        res_vam = client.post(
            reverse("allocate_therapy"),
            data=json.dumps(payload_vam),
            content_type="application/json"
        )
        assert res_vam.status_code == 400
        assert "vamanam_slot_required" in res_vam.json().get("error", "")

    def test_allocate_therapy_auto_schedules_if_final_schedule_run_exists(self):
        """Validates that adding a therapy for a date where FinalScheduleRun exists triggers automatic allocation."""
        from unittest.mock import patch
        from Sheduling.models import FinalScheduleRun
        import datetime
        import json

        User = get_user_model()
        doctor_user, _ = User.objects.get_or_create(
            username="test_doc_alloc_final_sched",
            defaults={"is_superuser": True, "is_staff": True, "role": "doctor"}
        )
        client = Client()
        client.force_login(doctor_user)

        from django.utils import timezone
        target_date = timezone.localtime(timezone.now()).date() + datetime.timedelta(days=1)
        target_date_str = target_date.strftime("%Y-%m-%d")
        FinalScheduleRun.objects.create(
            run_date=target_date,
            status="success"
        )

        with patch("final_allocation.bulk_allocate_for_date") as mock_bulk:
            mock_bulk.return_value = {"success": True}

            payload = {
                "action": "allocate",
                "patient_reg_no": self.patient.pat_reg_no,
                "therapy_code": self.regular_therapy.therapy_code,
                "therapy_name": self.regular_therapy.therapy_name,
                "from_date": target_date_str,
                "to_date": target_date_str,
                "timeslot": "08:30"
            }
            res = client.post(
                reverse("patient_therapy"),
                data=json.dumps(payload),
                content_type="application/json"
            )
            assert res.status_code == 201, f"Failed with {res.json()}"
            assert mock_bulk.called
            assert mock_bulk.call_args[0][0] == target_date_str

    def test_vamanam_therapy_code_theb126_automatic_recognition(self):
        """Validates that therapy code THEB126 is automatically recognized as Vamanam without manual flag."""
        from reshedule import VAMANAM_THERAPY_CODE
        assert VAMANAM_THERAPY_CODE == "THEB126"

        # Create a therapy with code THEB126 and is_vamanam=False
        theb126_therapy, _ = TherapyMaster.objects.get_or_create(
            therapy_code="THEB126",
            defaults={
                "therapy_name": "Vamanam ( 1 T)",
                "therapy_category": "Major",
                "therapy_duration": "60 mins",
                "bathing_required": "No",
                "treatment_room_required": "Yes",
                "cost_of_therapy": 2500,
                "patient_type": "IP",
                "is_vamanam": False,
                "is_active": True
            }
        )
        # Even with is_vamanam=False, system recognizes code THEB126 as Vamanam
        assert is_vamanam_treatment(therapy_code="THEB126") is True
        assert is_vamanam_treatment(therapy_name="Vamanam ( 1 T)") is True

    def test_primary_and_secondary_vamanam_room_allocation_priority(self):
        """Validates that Primary Vamanam rooms (TR-11, TR-12) are chosen first, falling back to Secondary (TR-9)."""
        from reshedule import allocate_vamanam_treatment_room

        rn11, _ = RoomName.objects.get_or_create(name="Room TR-11", defaults={"is_active": True})
        tr11, _ = TreatmentRoom.objects.get_or_create(
            room_no="TR-11",
            defaults={"room_name": rn11, "floor": "G", "is_active": True, "is_vamanam_room": True, "vamanam_room_type": "primary"}
        )
        tr11.is_vamanam_room = True
        tr11.vamanam_room_type = "primary"
        tr11.is_active = True
        tr11.save()

        rn12, _ = RoomName.objects.get_or_create(name="Room TR-12", defaults={"is_active": True})
        tr12, _ = TreatmentRoom.objects.get_or_create(
            room_no="TR-12",
            defaults={"room_name": rn12, "floor": "G", "is_active": True, "is_vamanam_room": True, "vamanam_room_type": "primary"}
        )
        tr12.is_vamanam_room = True
        tr12.vamanam_room_type = "primary"
        tr12.is_active = True
        tr12.save()

        rn9, _ = RoomName.objects.get_or_create(name="Room TR-9", defaults={"is_active": True})
        tr9, _ = TreatmentRoom.objects.get_or_create(
            room_no="TR-9",
            defaults={"room_name": rn9, "floor": "G", "is_active": True, "is_vamanam_room": True, "vamanam_room_type": "secondary"}
        )
        tr9.is_vamanam_room = True
        tr9.vamanam_room_type = "secondary"
        tr9.is_active = True
        tr9.save()

        # Step 1: When no rooms are booked, 1st allocation must be a Primary room (TR-11 or TR-12)
        room1 = allocate_vamanam_treatment_room(date=self.target_date, time_slot="06:30")
        assert room1 is not None
        assert room1.room_no in ["TR-11", "TR-12", "TR-VAM1"]
        assert room1.vamanam_room_type == "primary"

        # Book room1
        RoomBooking.objects.create(
            room=room1,
            date=self.target_date,
            time_slot=self.slot_0500,
            status="BOOKED"
        )

        # Step 2: 2nd allocation must be another Primary room
        room2 = allocate_vamanam_treatment_room(date=self.target_date, time_slot="06:30")
        assert room2 is not None
        assert room2.vamanam_room_type == "primary"
        assert room2.room_no != room1.room_no

        # Book room2 and any other primary room (TR-VAM1)
        RoomBooking.objects.create(
            room=room2,
            date=self.target_date,
            time_slot=self.slot_0500,
            status="BOOKED"
        )
        RoomBooking.objects.get_or_create(
            room=self.tr_vam1,
            date=self.target_date,
            time_slot=self.slot_0500,
            defaults={"status": "BOOKED"}
        )
        # Ensure TR-11 and TR-12 are both marked booked
        RoomBooking.objects.get_or_create(
            room=tr11,
            date=self.target_date,
            time_slot=self.slot_0500,
            defaults={"status": "BOOKED"}
        )
        RoomBooking.objects.get_or_create(
            room=tr12,
            date=self.target_date,
            time_slot=self.slot_0500,
            defaults={"status": "BOOKED"}
        )

        # Step 3: When all Primary rooms are booked, allocation falls back to Secondary room (TR-9)
        room3 = allocate_vamanam_treatment_room(date=self.target_date, time_slot="06:30")
        assert room3 is not None
        assert room3.room_no == "TR-9"
        assert room3.vamanam_room_type == "secondary"

        # Book Secondary room TR-9
        RoomBooking.objects.create(
            room=tr9,
            date=self.target_date,
            time_slot=self.slot_0500,
            status="BOOKED"
        )

        # Step 4: When both Primary and Secondary are booked, allocation fails (returns None)
        room4 = allocate_vamanam_treatment_room(date=self.target_date, time_slot="06:30")
        assert room4 is None

    def test_vamanam_timings_api_and_count(self):
        """Validates vamanam_timings API returns configured timings and vamanam_count_for_date counts accurately."""
        from masters.models import VamanamTimingMaster
        VamanamTimingMaster.objects.get_or_create(
            display_order=1,
            defaults={"timing_name": "05:00 AM", "timing_time": time(5, 0), "is_active": True}
        )
        VamanamTimingMaster.objects.get_or_create(
            display_order=2,
            defaults={"timing_name": "05:30 AM", "timing_time": time(5, 30), "is_active": True}
        )

        client = Client()
        # Test vamanam_timings
        res_timings = client.get(reverse("patient_therapy") + "?action=vamanam_timings")
        assert res_timings.status_code == 200
        timings = res_timings.json().get("timings", [])
        assert len(timings) >= 2
        assert timings[0]["timing_name"] == "05:00 AM"
        assert timings[1]["timing_name"] == "05:30 AM"

        # Test vamanam_count_for_date
        test_d_str = self.target_date.strftime("%Y-%m-%d")
        res_count = client.get(reverse("patient_therapy") + f"?action=vamanam_count_for_date&date={test_d_str}")
        assert res_count.status_code == 200
        assert res_count.json().get("count") == 0

        # Create a Vamanam allocation on that date
        TherapyAllocation.objects.create(
            patient=self.patient,
            therapy_code="THEB126",
            therapy_name="Vamanam ( 1 T)",
            from_date=self.target_date,
            to_date=self.target_date,
            days=1,
            vamanam_timing="05:00 AM",
            status="draft"
        )
        res_count2 = client.get(reverse("patient_therapy") + f"?action=vamanam_count_for_date&date={test_d_str}")
        assert res_count2.status_code == 200
        assert res_count2.json().get("count") == 1

    def test_vamanam_timing_crud_and_priority_management(self):
        """Validates full CRUD, toggling, and priority reordering for VamanamTimingMaster."""
        from masters.models import VamanamTimingMaster
        User = get_user_model()
        admin_user, _ = User.objects.get_or_create(
            username="test_admin_vam_crud",
            defaults={"is_superuser": True, "is_staff": True, "role": "super_admin"}
        )
        if getattr(admin_user, 'role', None) != 'super_admin':
            admin_user.role = 'super_admin'
            admin_user.save()

        client = Client()
        client.force_login(admin_user)

        # Ensure base timings 1 and 2 exist
        VamanamTimingMaster.objects.get_or_create(
            display_order=1,
            defaults={"timing_name": "05:00 AM", "timing_time": time(5, 0), "is_active": True}
        )
        VamanamTimingMaster.objects.get_or_create(
            display_order=2,
            defaults={"timing_name": "05:30 AM", "timing_time": time(5, 30), "is_active": True}
        )

        # 1. Create a 3rd Vamanam timing via POST
        add_url = reverse("vamanam_timing_add")
        res_add = client.post(add_url, {
            "timing_name": "06:00 AM",
            "timing_time": "06:00",
            "display_order": "3",
            "is_active": "on"
        }, follow=True)
        assert res_add.status_code == 200

        timing_3 = VamanamTimingMaster.objects.get(timing_time=time(6, 0))
        assert timing_3.timing_name == "06:00 AM"
        assert timing_3.display_order == 3
        assert timing_3.is_active is True

        # 2. Update timing
        update_url = reverse("vamanam_timing_update", kwargs={"pk": timing_3.pk})
        res_update = client.post(update_url, {
            "timing_name": "06:00 AM (3rd Person)",
            "timing_time": "06:00",
            "display_order": "3",
            "is_active": "on"
        }, follow=True)
        assert res_update.status_code == 200
        timing_3.refresh_from_db()
        assert timing_3.timing_name == "06:00 AM (3rd Person)"

        # 3. Reorder: Move UP (should swap with timing at priority 2)
        reorder_url = reverse("vamanam_timing_reorder", kwargs={"pk": timing_3.pk})
        res_up = client.get(f"{reorder_url}?dir=up", follow=True)
        assert res_up.status_code == 200
        timing_3.refresh_from_db()
        assert timing_3.display_order == 2

        # 4. Reorder: Move DOWN (should swap back to priority 3)
        res_down = client.get(f"{reorder_url}?dir=down", follow=True)
        assert res_down.status_code == 200
        timing_3.refresh_from_db()
        assert timing_3.display_order == 3

        # 5. Toggle active status
        toggle_url = reverse("vamanam_timing_toggle", kwargs={"pk": timing_3.pk})
        res_toggle = client.get(toggle_url, follow=True)
        assert res_toggle.status_code == 200
        timing_3.refresh_from_db()
        assert timing_3.is_active is False

        # Toggle back to active
        client.get(toggle_url, follow=True)
        timing_3.refresh_from_db()
        assert timing_3.is_active is True

        # 6. Delete timing
        delete_url = reverse("vamanam_timing_delete", kwargs={"pk": timing_3.pk})
        res_del = client.get(delete_url, follow=True)
        assert res_del.status_code == 200
        assert not VamanamTimingMaster.objects.filter(pk=timing_3.pk).exists()

    def test_dynamic_vamanam_priority_and_third_person_allocation(self):
        """
        Validates that:
        - 3rd Vamanam timing is served to 3rd person.
        - Changing priorities among timings immediately alters the auto-assignment sequence.
        """
        from masters.models import VamanamTimingMaster
        from reshedule import get_vamanam_timings

        # Clear and setup clean timings: 1 -> 05:00 AM, 2 -> 05:30 AM, 3 -> 06:00 AM
        VamanamTimingMaster.objects.all().delete()
        t1 = VamanamTimingMaster.objects.create(
            timing_name="05:00 AM",
            timing_time=time(5, 0),
            display_order=1,
            is_active=True
        )
        t2 = VamanamTimingMaster.objects.create(
            timing_name="05:30 AM",
            timing_time=time(5, 30),
            display_order=2,
            is_active=True
        )
        t3 = VamanamTimingMaster.objects.create(
            timing_name="06:00 AM",
            timing_time=time(6, 0),
            display_order=3,
            is_active=True
        )

        timings = get_vamanam_timings()
        assert timings == ["05:00 AM", "05:30 AM", "06:00 AM"]

        client = Client()
        res_api = client.get(reverse("patient_therapy") + "?action=vamanam_timings")
        assert res_api.status_code == 200
        api_timings = res_api.json().get("timings", [])
        assert len(api_timings) == 3
        # 1st person -> index 0 (05:00 AM)
        assert api_timings[0]["timing_name"] == "05:00 AM"
        # 2nd person -> index 1 (05:30 AM)
        assert api_timings[1]["timing_name"] == "05:30 AM"
        # 3rd person -> index 2 (06:00 AM)
        assert api_timings[2]["timing_name"] == "06:00 AM"

        # Now change priority: swap Priority 1 and Priority 2
        # (Make 05:30 AM Priority 1, and 05:00 AM Priority 2)
        t1.display_order = 2
        t1.save()
        t2.display_order = 1
        t2.save()

        res_api2 = client.get(reverse("patient_therapy") + "?action=vamanam_timings")
        assert res_api2.status_code == 200
        api_timings2 = res_api2.json().get("timings", [])
        # Now 1st person gets 05:30 AM!
        assert api_timings2[0]["timing_name"] == "05:30 AM"
        # 2nd person gets 05:00 AM!
        assert api_timings2[1]["timing_name"] == "05:00 AM"
        # 3rd person gets 06:00 AM!
        assert api_timings2[2]["timing_name"] == "06:00 AM"

    def test_vamanam_timing_in_scheduling_and_therapist_apis(self):
        """Tests that vamanam_timing is included in get_therapy_data_api and therapist dashboard APIs."""
        from authentication.models import Module
        Module.objects.get_or_create(
            name="therapy_scheduling",
            defaults={"display_name": "Therapy Scheduling", "is_active": True},
        )
        User = get_user_model()
        user, _ = User.objects.get_or_create(
            username="test_api_vamanam_user",
            defaults={"is_superuser": True, "is_staff": True, "role": "super_admin"}
        )
        user.role = "super_admin"
        user.is_superuser = True
        user.save()
        client = Client()
        client.force_login(user)

        # Create allocation with vamanam_timing
        alloc = TherapyAllocation.objects.create(
            patient=self.patient,
            therapy_name="Vamanam",
            therapy_code="VAM01",
            from_date=date(2026, 6, 20),
            to_date=date(2026, 6, 20),
            days=1,
            timeslot=self.slot_0500,
            vamanam_timing="05:00 AM",
            status="draft"
        )
        # Create a draft booking so no-date filter finds the allocation
        booking = Booking.objects.create(
            allocation=alloc,
            date=date(2026, 6, 20),
            timeslot=self.slot_0500,
            vamanam_timing="05:00 AM",
            status="draft"
        )

        # Check get_therapy_data_api (draft / no date)
        res_draft = client.get("/sheduling/scheduling/api/therapy-data/?status=draft")
        assert res_draft.status_code == 200
        draft_items = [d for d in res_draft.json().get("data", []) if d.get("id") == alloc.id]
        assert len(draft_items) == 1
        assert draft_items[0].get("vamanam_timing") == "05:00 AM"

        # Check get_therapy_data_api with date
        res_alloc = client.get("/sheduling/scheduling/api/therapy-data/?status=draft&date=2026-06-20")
        assert res_alloc.status_code == 200
        alloc_items = [d for d in res_alloc.json().get("data", []) if d.get("patient_reg_no") == self.patient.pat_reg_no]
        assert len(alloc_items) >= 1
        assert alloc_items[0].get("vamanam_timing") == "05:00 AM"

        # Check reschedule_options_api
        import json
        res_resched = client.post(
            "/sheduling/scheduling/api/reschedule-options/",
            data=json.dumps({"allocation_id": alloc.id, "date": "2026-06-20"}),
            content_type="application/json"
        )
        assert res_resched.status_code == 200
        assert res_resched.json().get("vamanam_timing") == "05:00 AM"

    def test_get_patient_details_api_returns_wheelchair_status(self):
        """Tests that get_patient_details_api correctly includes is_wheelchair."""
        from unittest.mock import patch, MagicMock
        from MySql_Data_pull.models import Registration

        User = get_user_model()
        user, _ = User.objects.get_or_create(
            username="test_wc_api_user",
            defaults={"is_superuser": True, "is_staff": True, "role": "super_admin"}
        )
        client = Client()
        client.force_login(user)

        mock_reg = MagicMock()
        mock_reg.pat_reg_no = self.patient.pat_reg_no
        mock_reg.pat_name = self.patient.pat_name
        mock_reg.pat_age = "35"
        mock_reg.pat_sex = "Male"
        mock_reg.pat_op_reg_no = ""
        mock_reg.pat_room_no = "101"
        mock_reg.pat_ref_id = ""
        mock_reg.dct_team = ""
        mock_reg.doctcode = ""
        mock_reg.pat_reg_date = None

        with patch.object(Registration.objects, "using") as mock_using:
            mock_using.return_value.get.return_value = mock_reg

            # Regular patient without wheelchair snapshot or allocation -> is_wheelchair False
            res = client.get(f"/get-patient-details/?pat_reg_no={self.patient.pat_reg_no}")
            assert res.status_code == 200
            assert res.json().get("is_wheelchair") is False

            # If patient has a wheelchair allocation -> is_wheelchair True
            alloc_wc = TherapyAllocation.objects.create(
                patient=self.patient,
                therapy_name="Abhyangam",
                therapy_code="ABH01",
                from_date=date(2026, 6, 20),
                to_date=date(2026, 6, 20),
                days=1,
                is_wheelchair=True,
                status="draft"
            )
            res_wc = client.get(f"/get-patient-details/?pat_reg_no={self.patient.pat_reg_no}")
            assert res_wc.status_code == 200
            assert res_wc.json().get("is_wheelchair") is True


@pytest.mark.django_db(transaction=True)
class TestVamanamTherapyQAScenarios(TestCase):
    """
    End-to-end Vamanam QA Test Suite ("Vamana requires a specific room and time slot"):
    1.  First Vamanam patient allocation (Primary Vamanam room + 05:00 AM timing + Vamanam slot).
    2.  Second Vamanam patient allocation (both Primary rooms TR-11 & TR-12 + 05:00 AM / 05:30 AM timings).
    2b. Third Vamanam patient allocation to Secondary Vamanam room (TR-9).
    3.  More than two Vamanam patients (without secondary room: 3rd fails; with secondary TR-9: 4th fails).
    4.  TR-12 unavailable (occupied or inactive) -> configured fallback only, never non-Vamanam room.
    5.  TR-11 unavailable (occupied or inactive) -> configured fallback for 05:30 AM allocation.
    6.  Room-slot conflict prevention & rescheduling another Vamanam patient after cancellation.
    7.  Allocation on subsequent days -> configured room and slot combinations maintained.
    8.  Two Vamanam therapies allocated for the same patient -> 2nd Vamanam must fail.
    """

    def setUp(self):
        from datetime import timedelta
        from django.test import RequestFactory
        from masters.models import VamanamTimingMaster
        from Patient.models import Therapist as PatientTherapist

        self.rf = RequestFactory()
        User = get_user_model()
        self.user, _ = User.objects.get_or_create(
            username="vam_qa_superadmin",
            defaults={"is_superuser": True, "is_staff": True, "role": "super_admin"},
        )
        self.user.role = "super_admin"
        self.user.is_superuser = True
        self.user.save()
        self.user.has_module_access = lambda mod: True

        self.target_date = date(2099, 12, 10)
        self.day2 = self.target_date + timedelta(days=1)
        self.day3 = self.target_date + timedelta(days=2)

        # Reset Vamanam flags so configured set is strictly controlled
        TreatmentRoom.objects.filter(is_vamanam_room=True).update(is_vamanam_room=False)
        SlotMaster.objects.filter(is_vamanam_slot=True).update(is_vamanam_slot=False)

        # Designated Vamanam slot (06:30 AM) + regular slot (10:00 AM)
        self.slot_0630, _ = SlotMaster.objects.get_or_create(
            slot_number=501,
            defaults={
                "slot_time": time(6, 30),
                "slot_name": "06:30 AM",
                "is_active": True,
                "is_vamanam_slot": True,
            },
        )
        self.slot_0630.slot_time = time(6, 30)
        self.slot_0630.is_active = True
        self.slot_0630.is_vamanam_slot = True
        self.slot_0630.save()

        self.slot_1000, _ = SlotMaster.objects.get_or_create(
            slot_number=502,
            defaults={
                "slot_time": time(10, 0),
                "slot_name": "10:00 AM",
                "is_active": True,
                "is_vamanam_slot": False,
            },
        )
        self.slot_1000.slot_time = time(10, 0)
        self.slot_1000.is_active = True
        self.slot_1000.is_vamanam_slot = False
        self.slot_1000.save()

        # Configure Vamanam timings in priority order: 1 -> 05:00 AM, 2 -> 05:30 AM, 3 -> 06:00 AM
        VamanamTimingMaster.objects.all().delete()
        self.timing_0500 = VamanamTimingMaster.objects.create(
            timing_name="05:00 AM", timing_time=time(5, 0), display_order=1, is_active=True
        )
        self.timing_0530 = VamanamTimingMaster.objects.create(
            timing_name="05:30 AM", timing_time=time(5, 30), display_order=2, is_active=True
        )
        self.timing_0600 = VamanamTimingMaster.objects.create(
            timing_name="06:00 AM", timing_time=time(6, 0), display_order=3, is_active=True
        )

        def _mk_room(room_no, *, vamanam=False, vtype="primary", active=True):
            rn, _ = RoomName.objects.get_or_create(name=f"Room {room_no}", defaults={"is_active": True})
            obj, _ = TreatmentRoom.objects.get_or_create(
                room_no=room_no,
                defaults={
                    "room_name": rn,
                    "floor": "1",
                    "is_active": active,
                    "is_vamanam_room": vamanam,
                    "vamanam_room_type": vtype,
                },
            )
            obj.is_vamanam_room = vamanam
            obj.vamanam_room_type = vtype
            obj.is_active = active
            obj.save()
            return obj

        # Non-Vamanam rooms (must NEVER be borrowed by Vamanam)
        self.room_19 = _mk_room("19", vamanam=False)
        self.tr1 = _mk_room("TR-1", vamanam=False)
        self.tr10 = _mk_room("TR-10", vamanam=False)

        # Designated Vamanam rooms: Primary = TR-11, TR-12; Secondary = TR-9
        self.tr11 = _mk_room("TR-11", vamanam=True, vtype="primary")
        self.tr12 = _mk_room("TR-12", vamanam=True, vtype="primary")
        self.tr9 = _mk_room("TR-9", vamanam=True, vtype="secondary")

        # 6 Active Male Senior therapists
        self.grade_sr, _ = TherapistGrade.objects.get_or_create(
            name="Senior Therapist",
            defaults={"display_order": 2, "is_active": True},
        )
        self.therapists = []
        self.patient_therapists = []
        for idx in range(1, 7):
            t = TherapistMaster.objects.create(
                therapist_code=f"TH_VQA_M{idx}",
                therapist_name=f"Vamanam QA Therapist {idx}",
                therapist_gender="Male",
                therapist_grade=self.grade_sr,
                employee_code=f"EMP_VQA_M{idx}",
                is_bathing_therapist=True,
                is_helping_therapist=False,
                is_active=True,
            )
            pt, _ = PatientTherapist.objects.get_or_create(
                therapist_code=t.therapist_code,
                defaults={
                    "therapist_name": t.therapist_name,
                    "therapist_grade": "Senior Therapist",
                    "is_bathing_therapist": True,
                },
            )
            self.therapists.append(t)
            self.patient_therapists.append(pt)

        # Vamanam therapy matching production THEB126 (Hard category, 1 Senior therapist)
        self.vamanam_therapy, _ = TherapyMaster.objects.update_or_create(
            therapy_code="THEB126",
            defaults={
                "therapy_name": "Vamanam ( 1 T)",
                "therapy_category": "Hard",
                "therapy_duration": "60 mins",
                "bathing_required": "No",
                "treatment_room_required": "Yes",
                "cost_of_therapy": 2500,
                "patient_type": "IP",
                "is_vamanam": True,
                "no_of_senior_therapist": 1,
                "total_no_of_therapist": 1,
                "is_active": True,
            },
        )

        # 6 Distinct IP patients staying in DS-1 (mapped to non-Vamanam room TR-1)
        self.patients = [
            PatientSnapshot.objects.create(
                pat_reg_no=f"75900{idx}",
                pat_name=f"Vamanam QA Patient {idx}",
                pat_sex="Male",
                pat_age="36",
                pat_room_no="DS-1",
            )
            for idx in range(1, 7)
        ]

    def _create_draft_vamanam(
        self,
        patient_idx,
        *,
        vamanam_timing="05:00 AM",
        from_date=None,
        to_date=None,
        slot=None,
        room=None,
    ):
        from datetime import timedelta

        d_from = from_date or self.target_date
        d_to = to_date or d_from
        days = (d_to - d_from).days + 1
        use_slot = slot if slot is not None else self.slot_0630

        alloc = TherapyAllocation.objects.create(
            patient=self.patients[patient_idx],
            therapy_code=self.vamanam_therapy.therapy_code,
            therapy_name=self.vamanam_therapy.therapy_name,
            from_date=d_from,
            to_date=d_to,
            days=days,
            timeslot=use_slot,
            room=room,
            vamanam_timing=vamanam_timing,
            status="draft",
        )
        bookings = []
        for offset in range(days):
            d = d_from + timedelta(days=offset)
            bk = Booking.objects.create(
                allocation=alloc,
                date=d,
                timeslot=use_slot,
                room=room,
                vamanam_timing=vamanam_timing,
                status="draft",
                snapshot_therapy_name=self.vamanam_therapy.therapy_name,
            )
            bookings.append(bk)
        return alloc, bookings

    def _create_scheduled_vamanam(
        self,
        patient_idx,
        room,
        *,
        vamanam_timing="05:00 AM",
        booking_date=None,
        slot=None,
    ):
        from Patient.models import TherapistBooking
        from Sheduling.models import BookingAssignment

        d = booking_date or self.target_date
        use_slot = slot if slot is not None else self.slot_0630
        alloc = TherapyAllocation.objects.create(
            patient=self.patients[patient_idx],
            therapy_code=self.vamanam_therapy.therapy_code,
            therapy_name=self.vamanam_therapy.therapy_name,
            from_date=d,
            to_date=d,
            days=1,
            timeslot=use_slot,
            room=room,
            vamanam_timing=vamanam_timing,
            status="allocated",
        )
        bk = Booking.objects.create(
            allocation=alloc,
            date=d,
            timeslot=use_slot,
            room=room,
            vamanam_timing=vamanam_timing,
            status="scheduled",
            snapshot_therapy_name=self.vamanam_therapy.therapy_name,
        )
        RoomBooking.objects.create(
            room=room,
            date=d,
            time_slot=use_slot,
            therapy_name=self.vamanam_therapy.therapy_name,
            patient_id=self.patients[patient_idx].id,
            visit=bk,
            therapy=alloc,
            status="BOOKED",
        )
        TherapistBooking.objects.create(
            therapist=self.therapists[patient_idx],
            date=d,
            time_slot=use_slot,
            therapy_name=self.vamanam_therapy.therapy_name,
            patient_id=self.patients[patient_idx].id,
            visit=alloc,
            therapy=self.vamanam_therapy,
            status="BOOKED",
        )
        BookingAssignment.objects.create(
            booking=bk,
            therapist=self.patient_therapists[patient_idx],
            booking_date=d,
            booking_timeslot=use_slot,
            role="Senior Therapist",
            assigned_for="booking",
            status="assigned",
        )
        return alloc, bk

    # ------------------------------------------------------------------
    # Scenario 1: First Vamanam patient allocation
    # ------------------------------------------------------------------
    def test_vamanam_1_first_patient_allocation_primary_room_and_0500_timing(self):
        """
        Scenario 1: First Vamanam patient gets the first configured Primary Vamanam room
        (TR-11 / TR-12), designated Vamanam slot (06:30 AM), and 05:00 AM timing.
        """
        from unittest.mock import patch
        from final_allocation import expand_therapies_for_visit
        from Sheduling.models import BookingAssignment
        from Sheduling.views import therapy_entry

        # Count is 0 before 1st Vamanam patient -> 1st timing is 05:00 AM
        cnt_req = self.rf.get(f"/sheduling/therapy-entry/?action=vamanam_count_for_date&date={self.target_date.isoformat()}")
        cnt_req.user = self.user
        import json
        cnt_data = json.loads(therapy_entry(cnt_req).content)
        self.assertEqual(cnt_data["count"], 0)

        tim_req = self.rf.get("/sheduling/therapy-entry/?action=vamanam_timings")
        tim_req.user = self.user
        tim_data = json.loads(therapy_entry(tim_req).content)
        self.assertEqual(tim_data["timings"][0]["timing_name"], "05:00 AM")

        alloc1, [bk1] = self._create_draft_vamanam(0, vamanam_timing="05:00 AM")
        with patch("final_allocation.is_patient_active", return_value=True):
            tasks = expand_therapies_for_visit(alloc1.id, self.target_date.isoformat(), create_bookings=True)

        self.assertEqual(len(tasks), 1)
        self.assertEqual(tasks[0]["status"], "BOOKED", f"1st Vamanam failed: {tasks[0]}")
        bk1.refresh_from_db()
        self.assertEqual(bk1.status, "scheduled")
        self.assertEqual(bk1.timeslot_id, self.slot_0630.id)
        self.assertEqual(bk1.vamanam_timing, "05:00 AM")
        self.assertIsNotNone(bk1.room)
        self.assertTrue(bk1.room.is_vamanam_room)
        self.assertEqual(bk1.room.vamanam_room_type, "primary")
        self.assertIn(bk1.room.room_no, {"TR-11", "TR-12"})
        self.assertEqual(BookingAssignment.objects.filter(booking=bk1, status="assigned").count(), 1)
        self.assertTrue(
            RoomBooking.objects.filter(room=bk1.room, date=self.target_date, time_slot=self.slot_0630, visit=bk1, status="BOOKED").exists()
        )

    # ------------------------------------------------------------------
    # Scenario 2: Second Vamanam patient allocation
    # ------------------------------------------------------------------
    def test_vamanam_2_second_patient_allocation_both_primary_rooms_and_0500_0530_timings(self):
        """
        Scenario 2: First Vamanam patient (05:00 AM) and second Vamanam patient (05:30 AM)
        occupy both distinct Primary Vamanam rooms (TR-11 and TR-12) at the Vamanam slot.
        """
        import json
        from unittest.mock import patch
        from final_allocation import bulk_allocate_for_date
        from Sheduling.views import therapy_entry

        alloc1, [bk1] = self._create_draft_vamanam(0, vamanam_timing="05:00 AM")

        # Count is 1 after 1st patient -> 2nd patient auto-assigns index 1 (05:30 AM)
        cnt_req = self.rf.get(f"/sheduling/therapy-entry/?action=vamanam_count_for_date&date={self.target_date.isoformat()}")
        cnt_req.user = self.user
        self.assertEqual(json.loads(therapy_entry(cnt_req).content)["count"], 1)

        alloc2, [bk2] = self._create_draft_vamanam(1, vamanam_timing="05:30 AM")

        with patch("final_allocation.is_patient_active", return_value=True):
            res = bulk_allocate_for_date(self.target_date.isoformat())

        self.assertTrue(res.get("success"))
        bk1.refresh_from_db()
        bk2.refresh_from_db()

        self.assertEqual(bk1.status, "scheduled")
        self.assertEqual(bk2.status, "scheduled")
        self.assertEqual(bk1.vamanam_timing, "05:00 AM")
        self.assertEqual(bk2.vamanam_timing, "05:30 AM")
        self.assertEqual(bk1.timeslot_id, self.slot_0630.id)
        self.assertEqual(bk2.timeslot_id, self.slot_0630.id)
        self.assertEqual({bk1.room.room_no, bk2.room.room_no}, {"TR-11", "TR-12"})
        self.assertEqual(bk1.room.vamanam_room_type, "primary")
        self.assertEqual(bk2.room.vamanam_room_type, "primary")

    # ------------------------------------------------------------------
    # Scenario 2b: Third Vamanam patient -> Secondary Vamanam room TR-9
    # ------------------------------------------------------------------
    def test_vamanam_2b_third_patient_allocation_to_secondary_room_tr9(self):
        """
        Scenario 2b: When both Primary Vamanam rooms (TR-11, TR-12) are taken by the first 2
        patients, the 3rd Vamanam patient is allocated to Secondary Vamanam room TR-9.
        """
        from unittest.mock import patch
        from final_allocation import expand_therapies_for_visit

        self._create_scheduled_vamanam(0, self.tr11, vamanam_timing="05:00 AM")
        self._create_scheduled_vamanam(1, self.tr12, vamanam_timing="05:30 AM")

        alloc3, [bk3] = self._create_draft_vamanam(2, vamanam_timing="06:00 AM")
        with patch("final_allocation.is_patient_active", return_value=True):
            tasks3 = expand_therapies_for_visit(alloc3.id, self.target_date.isoformat(), create_bookings=True)

        self.assertEqual(len(tasks3), 1)
        self.assertEqual(tasks3[0]["status"], "BOOKED", f"3rd Vamanam failed: {tasks3[0]}")
        self.assertEqual(tasks3[0]["room_no"], "TR-9")
        bk3.refresh_from_db()
        self.assertEqual(bk3.status, "scheduled")
        self.assertEqual(bk3.room.room_no, "TR-9")
        self.assertEqual(bk3.room.vamanam_room_type, "secondary")
        self.assertEqual(bk3.vamanam_timing, "06:00 AM")

    # ------------------------------------------------------------------
    # Scenario 3: More than two Vamanam patients available
    # ------------------------------------------------------------------
    def test_vamanam_3_more_than_two_patients_unallocated_when_capacity_exhausted(self):
        """
        Scenario 3:
        - Part A: With ONLY 2 Primary rooms (TR-11, TR-12) configured (no secondary mapping),
          first 2 patients allocate to TR-11 & TR-12 and the 3rd remains unallocated (failed).
        - Part B: With Primary (TR-11, TR-12) + Secondary (TR-9) configured, first 3 patients
          allocate to TR-11, TR-12, TR-9 and the 4th remains unallocated (never borrows regular rooms).
        """
        from unittest.mock import patch
        from final_allocation import bulk_allocate_for_date

        # Part A: disable secondary room TR-9 so only 2 primary rooms exist
        self.tr9.is_vamanam_room = False
        self.tr9.save(update_fields=["is_vamanam_room"])

        p1_a, [p1_bk] = self._create_draft_vamanam(0, vamanam_timing="05:00 AM")
        p2_a, [p2_bk] = self._create_draft_vamanam(1, vamanam_timing="05:30 AM")
        p3_a, [p3_bk] = self._create_draft_vamanam(2, vamanam_timing="06:00 AM")

        with patch("final_allocation.is_patient_active", return_value=True):
            res_a = bulk_allocate_for_date(self.target_date.isoformat())
        self.assertTrue(res_a.get("success"))

        scheduled_a = []
        failed_a = []
        for bk in (p1_bk, p2_bk, p3_bk):
            bk.refresh_from_db()
            if bk.status == "scheduled":
                scheduled_a.append(bk.room.room_no)
            else:
                failed_a.append(bk)

        self.assertEqual(set(scheduled_a), {"TR-11", "TR-12"})
        self.assertEqual(len(failed_a), 1)
        self.assertEqual(failed_a[0].status, "failed")
        self.assertIsNone(failed_a[0].room)
        self.assertIn("no_room_available", failed_a[0].failure_reason)

        # Part B: re-enable secondary room TR-9 on day2; allocate 4 patients -> 3 booked, 4th fails
        self.tr9.is_vamanam_room = True
        self.tr9.vamanam_room_type = "secondary"
        self.tr9.save(update_fields=["is_vamanam_room", "vamanam_room_type"])

        day2_bks = []
        for idx, timing in enumerate(["05:00 AM", "05:30 AM", "06:00 AM", "06:00 AM"]):
            _, [bk] = self._create_draft_vamanam(idx, vamanam_timing=timing, from_date=self.day2)
            day2_bks.append(bk)

        with patch("final_allocation.is_patient_active", return_value=True):
            res_b = bulk_allocate_for_date(self.day2.isoformat())
        self.assertTrue(res_b.get("success"))

        scheduled_b = []
        failed_b = []
        for bk in day2_bks:
            bk.refresh_from_db()
            if bk.status == "scheduled":
                self.assertTrue(bk.room.is_vamanam_room)
                self.assertNotIn(bk.room.room_no, {"19", "TR-1", "TR-10"})
                scheduled_b.append(bk.room.room_no)
            else:
                failed_b.append(bk)

        self.assertEqual(set(scheduled_b), {"TR-11", "TR-12", "TR-9"})
        self.assertEqual(len(failed_b), 1)
        self.assertEqual(failed_b[0].status, "failed")
        self.assertIsNone(failed_b[0].room)
        self.assertIn("no_room_available", failed_b[0].failure_reason)

    # ------------------------------------------------------------------
    # Scenario 4: TR-12 unavailable (occupied or inactive)
    # ------------------------------------------------------------------
    def test_vamanam_4_tr12_unavailable_follows_fallback_never_assigns_non_vamanam_room(self):
        """
        Scenario 4: When TR-12 is unavailable (occupied or inactive), Vamanam follows
        configured fallback (TR-11 -> TR-9) and fails cleanly when exhausted without
        silently borrowing any non-Vamanam room ('19', 'TR-1', 'TR-10').
        """
        from unittest.mock import patch
        from final_allocation import expand_therapies_for_visit

        # Part A: TR-12 is already occupied at 06:30 AM
        self._create_scheduled_vamanam(0, self.tr12, vamanam_timing="05:00 AM")

        a1, [b1] = self._create_draft_vamanam(1, vamanam_timing="05:00 AM")
        a2, [b2] = self._create_draft_vamanam(2, vamanam_timing="05:30 AM")
        a3, [b3] = self._create_draft_vamanam(3, vamanam_timing="06:00 AM")

        with patch("final_allocation.is_patient_active", return_value=True):
            t1 = expand_therapies_for_visit(a1.id, self.target_date.isoformat(), create_bookings=True)
            t2 = expand_therapies_for_visit(a2.id, self.target_date.isoformat(), create_bookings=True)
            t3 = expand_therapies_for_visit(a3.id, self.target_date.isoformat(), create_bookings=True)

        self.assertEqual(t1[0]["status"], "BOOKED")
        self.assertEqual(t1[0]["room_no"], "TR-11")
        self.assertEqual(t2[0]["status"], "BOOKED")
        self.assertEqual(t2[0]["room_no"], "TR-9")
        self.assertEqual(t3[0]["status"], "FAILED")
        self.assertIn("no_room_available", t3[0]["reason"])
        b3.refresh_from_db()
        self.assertIsNone(b3.room)

        # Part B: TR-12 is inactive (is_active=False) on day2
        self.tr12.is_active = False
        self.tr12.save(update_fields=["is_active"])
        self.assertEqual(get_vamanam_treatment_rooms(), ["TR-11", "TR-9"])

        d2_a1, _ = self._create_draft_vamanam(0, vamanam_timing="05:00 AM", from_date=self.day2)
        d2_a2, _ = self._create_draft_vamanam(1, vamanam_timing="05:30 AM", from_date=self.day2)
        d2_a3, [d2_b3] = self._create_draft_vamanam(2, vamanam_timing="06:00 AM", from_date=self.day2)

        with patch("final_allocation.is_patient_active", return_value=True):
            r1 = expand_therapies_for_visit(d2_a1.id, self.day2.isoformat(), create_bookings=True)
            r2 = expand_therapies_for_visit(d2_a2.id, self.day2.isoformat(), create_bookings=True)
            r3 = expand_therapies_for_visit(d2_a3.id, self.day2.isoformat(), create_bookings=True)

        self.assertEqual(r1[0]["room_no"], "TR-11")
        self.assertEqual(r2[0]["room_no"], "TR-9")
        self.assertEqual(r3[0]["status"], "FAILED")
        d2_b3.refresh_from_db()
        self.assertIsNone(d2_b3.room)

    # ------------------------------------------------------------------
    # Scenario 5: TR-11 unavailable (occupied or inactive)
    # ------------------------------------------------------------------
    def test_vamanam_5_tr11_unavailable_follows_fallback_for_0530_allocation(self):
        """
        Scenario 5: When TR-11 is unavailable (occupied or inactive), the 05:30 AM Vamanam
        allocation follows the configured fallback (TR-12 -> TR-9) and never silently
        assigns a non-Vamanam room.
        """
        from unittest.mock import patch
        from final_allocation import expand_therapies_for_visit

        # Part A: TR-11 already occupied at 06:30 AM
        self._create_scheduled_vamanam(0, self.tr11, vamanam_timing="05:00 AM")

        a2, [b2] = self._create_draft_vamanam(1, vamanam_timing="05:30 AM")
        a3, [b3] = self._create_draft_vamanam(2, vamanam_timing="05:30 AM")
        a4, [b4] = self._create_draft_vamanam(3, vamanam_timing="05:30 AM")

        with patch("final_allocation.is_patient_active", return_value=True):
            t2 = expand_therapies_for_visit(a2.id, self.target_date.isoformat(), create_bookings=True)
            t3 = expand_therapies_for_visit(a3.id, self.target_date.isoformat(), create_bookings=True)
            t4 = expand_therapies_for_visit(a4.id, self.target_date.isoformat(), create_bookings=True)

        self.assertEqual(t2[0]["status"], "BOOKED")
        self.assertEqual(t2[0]["room_no"], "TR-12")
        self.assertEqual(t3[0]["status"], "BOOKED")
        self.assertEqual(t3[0]["room_no"], "TR-9")
        self.assertEqual(t4[0]["status"], "FAILED")
        self.assertIn("no_room_available", t4[0]["reason"])
        b4.refresh_from_db()
        self.assertIsNone(b4.room)

        # Part B: TR-11 inactive (is_active=False) on day2
        self.tr11.is_active = False
        self.tr11.save(update_fields=["is_active"])
        self.assertEqual(get_vamanam_treatment_rooms(), ["TR-12", "TR-9"])

        d2_a1, _ = self._create_draft_vamanam(0, vamanam_timing="05:30 AM", from_date=self.day2)
        d2_a2, _ = self._create_draft_vamanam(1, vamanam_timing="05:30 AM", from_date=self.day2)
        d2_a3, [d2_b3] = self._create_draft_vamanam(2, vamanam_timing="05:30 AM", from_date=self.day2)

        with patch("final_allocation.is_patient_active", return_value=True):
            r1 = expand_therapies_for_visit(d2_a1.id, self.day2.isoformat(), create_bookings=True)
            r2 = expand_therapies_for_visit(d2_a2.id, self.day2.isoformat(), create_bookings=True)
            r3 = expand_therapies_for_visit(d2_a3.id, self.day2.isoformat(), create_bookings=True)

        self.assertEqual(r1[0]["room_no"], "TR-12")
        self.assertEqual(r2[0]["room_no"], "TR-9")
        self.assertEqual(r3[0]["status"], "FAILED")
        d2_b3.refresh_from_db()
        self.assertIsNone(d2_b3.room)

    # ------------------------------------------------------------------
    # Scenario 6: Conflict prevention & rescheduling Vamanam after cancellation
    # ------------------------------------------------------------------
    def test_vamanam_6_conflict_prevention_and_reschedule_after_cancellation(self):
        """
        Scenario 6:
        - Part A (Conflict prevention): No overlapping Vamanam bookings in the same room/slot.
        - Part B (QA reported failure): Occupy TR-11, TR-12, TR-9 with 3 scheduled Vamanam
          bookings; 4th & 5th Vamanam patients failed (no_room_available). Cancel Patient 1
          (TR-11) via therapy_entry (?action=cancel_therapy) -> reschedule_options_api must show
          the freed Vamanam slot/room (TR-11) and reschedule_therapy_api must successfully
          reschedule Patient 4 (explicit target_slot_id) and Patient 5 after cancelling Patient 2
          (auto-reschedule without target_slot_id) with valid Vamanam room + therapist assigned.
        """
        import json
        from unittest.mock import patch
        from Patient.models import TherapistBooking
        from Sheduling.models import BookingAssignment
        from Sheduling.views import therapy_entry, reschedule_options_api, reschedule_therapy_api

        # Occupy all 3 Vamanam rooms at 06:30 AM
        alloc1, bk1 = self._create_scheduled_vamanam(0, self.tr11, vamanam_timing="05:00 AM")
        alloc2, bk2 = self._create_scheduled_vamanam(1, self.tr12, vamanam_timing="05:30 AM")
        alloc3, bk3 = self._create_scheduled_vamanam(2, self.tr9, vamanam_timing="06:00 AM")

        # Confirm zero overlapping active RoomBookings on TR-11 / TR-12 / TR-9
        for rm in (self.tr11, self.tr12, self.tr9):
            self.assertEqual(
                RoomBooking.objects.filter(room=rm, date=self.target_date, time_slot=self.slot_0630, status="BOOKED").count(),
                1,
            )

        # Patient 4 & Patient 5 have failed Vamanam bookings at 06:30 AM
        def _create_failed_vamanam(patient_idx, timing):
            a = TherapyAllocation.objects.create(
                patient=self.patients[patient_idx],
                therapy_code=self.vamanam_therapy.therapy_code,
                therapy_name=self.vamanam_therapy.therapy_name,
                from_date=self.target_date,
                to_date=self.target_date,
                days=1,
                timeslot=self.slot_0630,
                room=None,
                vamanam_timing=timing,
                status="failed",
            )
            b = Booking.objects.create(
                allocation=a,
                date=self.target_date,
                timeslot=self.slot_0630,
                room=None,
                vamanam_timing=timing,
                status="failed",
                failure_reason="no_room_available: All Vamanam treatment rooms (TR-11, TR-12, TR-9) are not available",
                snapshot_therapy_name=self.vamanam_therapy.therapy_name,
            )
            return a, b

        alloc4, bk4 = _create_failed_vamanam(3, "05:00 AM")
        alloc5, bk5 = _create_failed_vamanam(4, "05:30 AM")

        # Cancel Patient 1's Vamanam booking (TR-11) via therapy_entry
        cancel1_req = self.rf.post(
            "/sheduling/therapy-entry/?action=cancel_therapy",
            data=json.dumps({
                "allocation_id": alloc1.id,
                "cancel_from": self.target_date.isoformat(),
                "cancel_to": self.target_date.isoformat(),
                "reason": "QA Vamanam cancel TR-11",
            }),
            content_type="application/json",
        )
        cancel1_req.user = self.user
        cancel1_resp = therapy_entry(cancel1_req)
        self.assertEqual(cancel1_resp.status_code, 200)

        # reschedule_options_api for Patient 4 must show 06:30 AM with TR-11 available
        opt_req = self.rf.post(
            "/sheduling/scheduling/api/reschedule-options/",
            data=json.dumps({"allocation_id": alloc4.id, "date": self.target_date.isoformat()}),
            content_type="application/json",
        )
        opt_req.user = self.user
        with patch("final_allocation.is_patient_active", return_value=True), \
             patch("reshedule.is_patient_active", return_value=True):
            opt_resp = reschedule_options_api(opt_req)
        self.assertEqual(opt_resp.status_code, 200)
        opt_data = json.loads(opt_resp.content)
        self.assertTrue(opt_data.get("success"))
        slot_map = {s["slot_id"]: s for s in opt_data.get("available_slots", [])}
        self.assertIn(
            self.slot_0630.id,
            slot_map,
            f"Freed 06:30 AM Vamanam slot missing after cancellation: {opt_data}",
        )
        self.assertEqual(slot_map[self.slot_0630.id]["room_no"], "TR-11")

        # Reschedule Patient 4 into freed 06:30 AM slot (with explicit target_slot_id)
        resched4_req = self.rf.post(
            "/sheduling/scheduling/api/reschedule-therapy/",
            data=json.dumps({
                "allocation_id": alloc4.id,
                "date": self.target_date.isoformat(),
                "target_slot_id": self.slot_0630.id,
            }),
            content_type="application/json",
        )
        resched4_req.user = self.user
        with patch("final_allocation.is_patient_active", return_value=True), \
             patch("reshedule.is_patient_active", return_value=True):
            resched4_resp = reschedule_therapy_api(resched4_req)
        self.assertEqual(resched4_resp.status_code, 200)
        resched4_data = json.loads(resched4_resp.content)
        self.assertTrue(resched4_data.get("success"), f"Vamanam reschedule failed after cancel: {resched4_data}")

        bk4.refresh_from_db()
        self.assertEqual(bk4.status, "scheduled")
        self.assertEqual(bk4.timeslot_id, self.slot_0630.id)
        self.assertIsNotNone(bk4.room)
        self.assertEqual(bk4.room.room_no, "TR-11")
        self.assertEqual(BookingAssignment.objects.filter(booking=bk4, status="assigned").count(), 1)
        self.assertEqual(
            TherapistBooking.objects.filter(visit=alloc4, date=self.target_date, time_slot=self.slot_0630, status="BOOKED").count(),
            1,
        )
        # No overlapping RoomBooking on TR-11
        self.assertEqual(
            RoomBooking.objects.filter(room=self.tr11, date=self.target_date, time_slot=self.slot_0630, status="BOOKED").count(),
            1,
        )

        # Cancel Patient 2 (TR-12) and auto-reschedule Patient 5 (without target_slot_id)
        cancel2_req = self.rf.post(
            "/sheduling/therapy-entry/?action=cancel_therapy",
            data=json.dumps({
                "allocation_id": alloc2.id,
                "cancel_from": self.target_date.isoformat(),
                "cancel_to": self.target_date.isoformat(),
                "reason": "QA Vamanam cancel TR-12",
            }),
            content_type="application/json",
        )
        cancel2_req.user = self.user
        self.assertEqual(therapy_entry(cancel2_req).status_code, 200)

        resched5_req = self.rf.post(
            "/sheduling/scheduling/api/reschedule-therapy/",
            data=json.dumps({
                "allocation_id": alloc5.id,
                "date": self.target_date.isoformat(),
            }),
            content_type="application/json",
        )
        resched5_req.user = self.user
        with patch("final_allocation.is_patient_active", return_value=True), \
             patch("reshedule.is_patient_active", return_value=True):
            resched5_resp = reschedule_therapy_api(resched5_req)
        self.assertEqual(resched5_resp.status_code, 200)
        resched5_data = json.loads(resched5_resp.content)
        self.assertTrue(resched5_data.get("success"), f"Vamanam auto-reschedule failed after cancel: {resched5_data}")

        bk5.refresh_from_db()
        self.assertEqual(bk5.status, "scheduled")
        self.assertEqual(bk5.timeslot_id, self.slot_0630.id)
        self.assertIsNotNone(bk5.room)
        self.assertEqual(bk5.room.room_no, "TR-12")
        self.assertEqual(BookingAssignment.objects.filter(booking=bk5, status="assigned").count(), 1)
        # Zero overlapping active RoomBookings across all Vamanam rooms
        for rm in (self.tr11, self.tr12, self.tr9):
            self.assertEqual(
                RoomBooking.objects.filter(room=rm, date=self.target_date, time_slot=self.slot_0630, status="BOOKED").count(),
                1,
            )

    # ------------------------------------------------------------------
    # Scenario 7: Allocation on subsequent days
    # ------------------------------------------------------------------
    def test_vamanam_7_subsequent_days_maintain_configured_room_and_slot(self):
        """
        Scenario 7: Multi-day Vamanam allocations across 3 consecutive days maintain the
        configured Vamanam slot (06:30 AM), Primary Vamanam rooms (TR-11, TR-12), and
        configured timings (05:00 AM, 05:30 AM) on every subsequent day.
        """
        from unittest.mock import patch
        from final_allocation import bulk_allocate_for_date
        from Sheduling.models import BookingAssignment

        alloc1, p1_bks = self._create_draft_vamanam(
            0, vamanam_timing="05:00 AM", from_date=self.target_date, to_date=self.day3
        )
        alloc2, p2_bks = self._create_draft_vamanam(
            1, vamanam_timing="05:30 AM", from_date=self.target_date, to_date=self.day3
        )

        days = [self.target_date, self.day2, self.day3]
        with patch("final_allocation.is_patient_active", return_value=True):
            for d in days:
                res = bulk_allocate_for_date(d.isoformat())
                self.assertTrue(res.get("success"), f"Bulk allocation failed on {d}: {res}")

        for day_idx, d in enumerate(days):
            b1 = p1_bks[day_idx]
            b2 = p2_bks[day_idx]
            b1.refresh_from_db()
            b2.refresh_from_db()

            self.assertEqual(b1.status, "scheduled", f"Day {day_idx + 1} P1 failed: {b1.failure_reason}")
            self.assertEqual(b2.status, "scheduled", f"Day {day_idx + 1} P2 failed: {b2.failure_reason}")
            self.assertEqual(b1.timeslot_id, self.slot_0630.id)
            self.assertEqual(b2.timeslot_id, self.slot_0630.id)
            self.assertEqual(b1.vamanam_timing, "05:00 AM")
            self.assertEqual(b2.vamanam_timing, "05:30 AM")
            self.assertEqual({b1.room.room_no, b2.room.room_no}, {"TR-11", "TR-12"})
            self.assertEqual(BookingAssignment.objects.filter(booking=b1, status="assigned").count(), 1)
            self.assertEqual(BookingAssignment.objects.filter(booking=b2, status="assigned").count(), 1)

    # ------------------------------------------------------------------
    # Scenario 8: 2 Vamanam allocated for the SAME patient -> 2nd must fail
    # ------------------------------------------------------------------
    def test_vamanam_8_two_vamanam_allocated_for_same_patient_second_fails(self):
        """
        Scenario 8: When two Vamanam therapies are created for the SAME patient on the same
        date, the 1st Vamanam allocates cleanly and the 2nd Vamanam MUST fail (no duplicate
        Vamanam booking for the same patient).
        """
        from unittest.mock import patch
        from final_allocation import bulk_allocate_for_date
        from Patient.models import TherapistBooking

        alloc_first, [bk_first] = self._create_draft_vamanam(0, vamanam_timing="05:00 AM")
        alloc_second, [bk_second] = self._create_draft_vamanam(0, vamanam_timing="05:30 AM")

        with patch("final_allocation.is_patient_active", return_value=True):
            res = bulk_allocate_for_date(self.target_date.isoformat())
        self.assertTrue(res.get("success"))

        bk_first.refresh_from_db()
        bk_second.refresh_from_db()

        statuses = [bk_first.status, bk_second.status]
        self.assertEqual(
            statuses.count("scheduled"),
            1,
            f"Expected exactly 1 scheduled Vamanam for same patient, got statuses={statuses}",
        )
        self.assertEqual(
            statuses.count("failed"),
            1,
            f"Expected 2nd Vamanam for same patient to fail, got statuses={statuses}",
        )

        failed_bk = bk_second if bk_second.status == "failed" else bk_first
        self.assertIsNone(failed_bk.room)
        self.assertTrue(
            any(
                key in (failed_bk.failure_reason or "").lower()
                for key in ("patient_already_has_booking", "hard_treatment_same_session_conflict")
            ),
            f"Unexpected failure reason for duplicate Vamanam: {failed_bk.failure_reason}",
        )
        # Only 1 active RoomBooking and 1 TherapistBooking for this patient at 06:30 AM
        self.assertEqual(
            RoomBooking.objects.filter(
                patient_id=self.patients[0].id, date=self.target_date, time_slot=self.slot_0630, status="BOOKED"
            ).count(),
            1,
        )
        self.assertEqual(
            TherapistBooking.objects.filter(
                patient_id=self.patients[0].id, date=self.target_date, time_slot=self.slot_0630, status="BOOKED"
            ).count(),
            1,
        )

    # ------------------------------------------------------------------
    # Scenario 9: 3rd Vamanam blocked on Add Therapy page when only 2 timings exist
    # ------------------------------------------------------------------
    def test_vamanam_9_third_treatment_blocked_on_add_therapy_when_only_2_timings_configured(self):
        """
        Scenario 9: When only 2 active Vamanam timings exist (05:00 AM, 05:30 AM — no 3rd timing):
        - Patient 1 and Patient 2 succeed via Add Therapy (`action=allocate`).
        - `vamanam_count_for_date` reports `is_full=True` with `"3rd Vamanam slot is not available"`.
        - Attempting to add Patient 3 via `therapy_entry?action=allocate` OR `/sheduling/api/allocate_therapy/`
          is rejected with HTTP 400 (`vamanam_timing_slot_unavailable`) and `"3rd Vamanam slot is not available"`.
        - Editing Patient 2 on the same date (`action=update_therapy`) still succeeds (self-excluded),
          while moving a 3rd patient's Vamanam onto that full date is rejected.
        """
        import json
        from unittest.mock import patch
        from Sheduling.views import allocate_therapy, therapy_entry

        # Disable the 3rd timing so only 2 active Vamanam timings exist
        self.timing_0600.is_active = False
        self.timing_0600.save(update_fields=["is_active"])

        def _post_allocate(patient_idx, timing, d=None):
            d_iso = (d or self.target_date).isoformat()
            req = self.rf.post(
                "/sheduling/therapy-entry/?action=allocate",
                data=json.dumps({
                    "patient_reg_no": self.patients[patient_idx].pat_reg_no,
                    "patient_name": self.patients[patient_idx].pat_name,
                    "patient_sex": self.patients[patient_idx].pat_sex,
                    "patient_age": self.patients[patient_idx].pat_age,
                    "patient_room_no": self.patients[patient_idx].pat_room_no,
                    "therapy_code": self.vamanam_therapy.therapy_code,
                    "therapy_name": self.vamanam_therapy.therapy_name,
                    "slot": "06:30",
                    "vamanam_timing": timing,
                    "from_date": d_iso,
                    "to_date": d_iso,
                    "items_groups": [],
                }),
                content_type="application/json",
            )
            req.user = self.user
            with patch("final_allocation.is_patient_active", return_value=True):
                return therapy_entry(req)

        # 1st and 2nd Vamanam treatments succeed
        res1 = _post_allocate(0, "05:00 AM")
        self.assertEqual(res1.status_code, 201, res1.content)
        res2 = _post_allocate(1, "05:30 AM")
        self.assertEqual(res2.status_code, 201, res2.content)
        alloc2_id = json.loads(res2.content)["allocation_id"]

        # vamanam_count_for_date signals full capacity with clear 3rd-slot message
        cnt_req = self.rf.get(
            f"/sheduling/therapy-entry/?action=vamanam_count_for_date&date={self.target_date.isoformat()}"
        )
        cnt_req.user = self.user
        cnt_data = json.loads(therapy_entry(cnt_req).content)
        self.assertEqual(cnt_data["count"], 2)
        self.assertEqual(cnt_data["max_timings"], 2)
        self.assertTrue(cnt_data["is_full"])
        self.assertIn("3rd Vamanam slot is not available", cnt_data["message"])

        # 3rd Vamanam via Add Therapy endpoint MUST be blocked with HTTP 400
        res3 = _post_allocate(2, "05:30 AM")
        self.assertEqual(res3.status_code, 400)
        res3_data = json.loads(res3.content)
        self.assertEqual(res3_data.get("error"), "vamanam_timing_slot_unavailable")
        self.assertIn("3rd Vamanam slot is not available", res3_data.get("message", ""))
        self.assertFalse(
            TherapyAllocation.objects.filter(patient=self.patients[2]).exists()
        )

        # 3rd Vamanam via /sheduling/api/allocate_therapy/ MUST also be blocked
        api_req = self.rf.post(
            "/sheduling/api/allocate_therapy/",
            data=json.dumps({
                "patient_reg_no": self.patients[2].pat_reg_no,
                "patient_name": self.patients[2].pat_name,
                "therapy_code": self.vamanam_therapy.therapy_code,
                "therapy_name": self.vamanam_therapy.therapy_name,
                "from_date": self.target_date.isoformat(),
                "to_date": self.target_date.isoformat(),
                "timeslot": "06:30",
            }),
            content_type="application/json",
        )
        api_req.user = self.user
        api_res = allocate_therapy(api_req)
        self.assertEqual(api_res.status_code, 400)
        api_data = json.loads(api_res.content)
        self.assertEqual(api_data.get("error"), "vamanam_timing_slot_unavailable")
        self.assertIn("3rd Vamanam slot is not available", api_data.get("message", ""))

        # Editing Patient 2 on the same date must still succeed (self-excluded)
        upd_ok_req = self.rf.post(
            "/sheduling/therapy-entry/?action=update_therapy",
            data=json.dumps({
                "allocation_id": alloc2_id,
                "slot": "06:30",
                "vamanam_timing": "05:30 AM",
                "from_date": self.target_date.isoformat(),
                "to_date": self.target_date.isoformat(),
                "notes": "Updated note on existing 2nd Vamanam",
            }),
            content_type="application/json",
        )
        upd_ok_req.user = self.user
        upd_ok_res = therapy_entry(upd_ok_req)
        self.assertEqual(upd_ok_res.status_code, 200, upd_ok_res.content)

        # Moving a Vamanam from day2 onto the already-full target_date must be rejected
        res_day2 = _post_allocate(2, "05:00 AM", d=self.day2)
        self.assertEqual(res_day2.status_code, 201, res_day2.content)
        alloc_day2_id = json.loads(res_day2.content)["allocation_id"]

        upd_block_req = self.rf.post(
            "/sheduling/therapy-entry/?action=update_therapy",
            data=json.dumps({
                "allocation_id": alloc_day2_id,
                "slot": "06:30",
                "from_date": self.target_date.isoformat(),
                "to_date": self.target_date.isoformat(),
            }),
            content_type="application/json",
        )
        upd_block_req.user = self.user
        upd_block_res = therapy_entry(upd_block_req)
        self.assertEqual(upd_block_res.status_code, 400)
        self.assertIn("3rd Vamanam slot is not available", json.loads(upd_block_res.content).get("message", ""))

    # ------------------------------------------------------------------
    # Scenario 10: Cancelling one of 2 Vamanam bookings frees the timing slot
    # ------------------------------------------------------------------
    def test_vamanam_10_cancellation_frees_vamanam_timing_slot_on_add_therapy(self):
        """
        Scenario 10: With 2 timings configured, once 2 Vamanam patients are booked, cancelling
        Patient 1 frees the 05:00 AM timing so Patient 3 can be added via Add Therapy.
        """
        import json
        from unittest.mock import patch
        from Sheduling.views import therapy_entry

        self.timing_0600.is_active = False
        self.timing_0600.save(update_fields=["is_active"])

        alloc1, _ = self._create_draft_vamanam(0, vamanam_timing="05:00 AM")
        self._create_draft_vamanam(1, vamanam_timing="05:30 AM")

        # Cancel Patient 1 on target_date
        cancel_req = self.rf.post(
            "/sheduling/therapy-entry/?action=cancel_therapy",
            data=json.dumps({
                "allocation_id": alloc1.id,
                "cancel_from": self.target_date.isoformat(),
                "cancel_to": self.target_date.isoformat(),
                "reason": "Patient postponed Vamanam",
            }),
            content_type="application/json",
        )
        cancel_req.user = self.user
        self.assertEqual(therapy_entry(cancel_req).status_code, 200)

        # Count drops to 1 and 05:00 AM is available again
        cnt_req = self.rf.get(
            f"/sheduling/therapy-entry/?action=vamanam_count_for_date&date={self.target_date.isoformat()}"
        )
        cnt_req.user = self.user
        cnt_data = json.loads(therapy_entry(cnt_req).content)
        self.assertEqual(cnt_data["count"], 1)
        self.assertFalse(cnt_data["is_full"])
        self.assertEqual(cnt_data["available_timings"], ["05:00 AM"])

        # Adding Patient 3 via Add Therapy now succeeds
        add3_req = self.rf.post(
            "/sheduling/therapy-entry/?action=allocate",
            data=json.dumps({
                "patient_reg_no": self.patients[2].pat_reg_no,
                "patient_name": self.patients[2].pat_name,
                "patient_sex": self.patients[2].pat_sex,
                "patient_age": self.patients[2].pat_age,
                "patient_room_no": self.patients[2].pat_room_no,
                "therapy_code": self.vamanam_therapy.therapy_code,
                "therapy_name": self.vamanam_therapy.therapy_name,
                "slot": "06:30",
                "vamanam_timing": "05:00 AM",
                "from_date": self.target_date.isoformat(),
                "to_date": self.target_date.isoformat(),
                "items_groups": [],
            }),
            content_type="application/json",
        )
        add3_req.user = self.user
        with patch("final_allocation.is_patient_active", return_value=True):
            add3_res = therapy_entry(add3_req)
        self.assertEqual(add3_res.status_code, 201, add3_res.content)

    # ------------------------------------------------------------------
    # Scenario 11: When 3rd timing IS configured, 3rd Vamanam is allowed &
    #              allocated to Primary room first, then Secondary (TR-9)
    # ------------------------------------------------------------------
    def test_vamanam_11_third_timing_configured_allows_3rd_and_allocates_primary_then_secondary(self):
        """
        Scenario 11: With 3 active Vamanam timings configured (05:00, 05:30, 06:00):
        - Adding 3 Vamanam treatments via Add Therapy succeeds; adding a 4th is blocked
          with `"4th Vamanam slot is not available"`.
        - Scheduling all 3 allocates Primary rooms (TR-11, TR-12) first and Secondary
          Vamanam room (TR-9) for the 3rd patient when Primary rooms are filled.
        - If a Primary room is still available (e.g., 1st patient cancelled), the newly added
          Vamanam receives the available Primary room before Secondary TR-9.
        """
        import json
        from unittest.mock import patch
        from final_allocation import bulk_allocate_for_date
        from Sheduling.views import therapy_entry

        # All 3 timings active (05:00 AM, 05:30 AM, 06:00 AM)
        self.timing_0600.is_active = True
        self.timing_0600.save(update_fields=["is_active"])

        def _add_vamanam(patient_idx, timing, d):
            req = self.rf.post(
                "/sheduling/therapy-entry/?action=allocate",
                data=json.dumps({
                    "patient_reg_no": self.patients[patient_idx].pat_reg_no,
                    "patient_name": self.patients[patient_idx].pat_name,
                    "patient_sex": self.patients[patient_idx].pat_sex,
                    "patient_age": self.patients[patient_idx].pat_age,
                    "patient_room_no": self.patients[patient_idx].pat_room_no,
                    "therapy_code": self.vamanam_therapy.therapy_code,
                    "therapy_name": self.vamanam_therapy.therapy_name,
                    "slot": "06:30",
                    "vamanam_timing": timing,
                    "from_date": d.isoformat(),
                    "to_date": d.isoformat(),
                    "items_groups": [],
                }),
                content_type="application/json",
            )
            req.user = self.user
            with patch("final_allocation.is_patient_active", return_value=True):
                return therapy_entry(req)

        # Part A: Add 3 Vamanam patients on target_date -> all 3 allowed; 4th blocked
        r1 = _add_vamanam(0, "05:00 AM", self.target_date)
        r2 = _add_vamanam(1, "05:30 AM", self.target_date)
        r3 = _add_vamanam(2, "06:00 AM", self.target_date)
        self.assertEqual(r1.status_code, 201, r1.content)
        self.assertEqual(r2.status_code, 201, r2.content)
        self.assertEqual(r3.status_code, 201, r3.content)

        r4 = _add_vamanam(3, "06:00 AM", self.target_date)
        self.assertEqual(r4.status_code, 400)
        self.assertIn("4th Vamanam slot is not available", json.loads(r4.content).get("message", ""))

        # Schedule target_date -> Primary rooms TR-11 & TR-12 filled first, 3rd gets Secondary TR-9
        with patch("final_allocation.is_patient_active", return_value=True):
            bulk_res = bulk_allocate_for_date(self.target_date.isoformat())
        self.assertTrue(bulk_res.get("success"))

        alloc_ids = [json.loads(r.content)["allocation_id"] for r in (r1, r2, r3)]
        bks = [Booking.objects.get(allocation_id=aid, date=self.target_date) for aid in alloc_ids]
        for bk in bks:
            self.assertEqual(bk.status, "scheduled", f"Vamanam failed: {bk.failure_reason}")
        self.assertEqual({bk.room.room_no for bk in bks}, {"TR-11", "TR-12", "TR-9"})
        # First 2 get Primary rooms; 3rd gets Secondary TR-9 when Primary is filled
        self.assertEqual({bks[0].room.room_no, bks[1].room.room_no}, {"TR-11", "TR-12"})
        self.assertEqual(bks[2].room.room_no, "TR-9")
        self.assertEqual(bks[2].room.vamanam_room_type, "secondary")

        # Part B: On day2, if only 1 Primary room is occupied, the next Vamanam gets the free Primary room
        self._create_scheduled_vamanam(0, self.tr11, vamanam_timing="05:00 AM", booking_date=self.day2)
        d2_r2 = _add_vamanam(1, "05:30 AM", self.day2)
        self.assertEqual(d2_r2.status_code, 201, d2_r2.content)
        d2_alloc2_id = json.loads(d2_r2.content)["allocation_id"]

        with patch("final_allocation.is_patient_active", return_value=True):
            d2_res = bulk_allocate_for_date(self.day2.isoformat())
        self.assertTrue(d2_res.get("success"))
        d2_bk2 = Booking.objects.get(allocation_id=d2_alloc2_id, date=self.day2)
        self.assertEqual(d2_bk2.status, "scheduled")
        self.assertEqual(d2_bk2.room.room_no, "TR-12")
        self.assertEqual(d2_bk2.room.vamanam_room_type, "primary")





