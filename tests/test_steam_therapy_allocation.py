"""
Test Suite: Steam Therapy TR-12 & TR-9 Room Allocation (No Slot Restriction)

Requirements Verified:
1. When a therapy has is_steam_therapy=True in TherapyMaster:
   - There are NO forced slot restrictions; slots are allocated according to user selection / standard patient rules.
   - get_allowed_slot_values() follows standard rules (no forced 17:30 constraint).
   - In allocate_treatment_room / expand_therapies_for_visit:
     - Treatment rooms eligible are strictly TR-12 and TR-9 (even if patient is staying in DS-1, NR-10, etc.).
     - If TR-12 is available, it is allocated.
     - If TR-12 is occupied, TR-9 is allocated as alternative.
     - If both TR-12 and TR-9 are occupied, allocation fails with no_room_available (no other rooms like TR-1, TR-2 borrowed).
"""

import pytest
from datetime import date, time
from unittest.mock import patch
from django.test import TestCase

from masters.models import TherapyMaster, SlotMaster, TherapistMaster, TherapistGrade
from Patient.models import TreatmentRoom, RoomName, RoomBooking
from Sheduling.models import PatientSnapshot, TherapyAllocation, Booking
from reshedule import get_allowed_slot_values, is_steam_therapy_treatment, get_steam_therapy_rooms
from final_allocation import allocate_treatment_room, expand_therapies_for_visit


@pytest.mark.django_db
class TestSteamTherapyAllocation(TestCase):
    def setUp(self):
        # 1. Ensure Slots exist
        self.slot_0830, _ = SlotMaster.objects.get_or_create(
            slot_number=2,
            defaults={"slot_time": time(8, 30), "slot_name": "08:30 AM", "is_active": True}
        )
        self.slot_1000, _ = SlotMaster.objects.get_or_create(
            slot_number=3,
            defaults={"slot_time": time(10, 0), "slot_name": "10:00 AM", "is_active": True}
        )
        self.slot_1730, _ = SlotMaster.objects.get_or_create(
            slot_number=7,
            defaults={"slot_time": time(17, 30), "slot_name": "05:30 PM", "is_active": True}
        )

        # 2. Ensure Treatment Rooms exist (TR-1 for DS-1 mapping, TR-12 and TR-9 for Steam)
        rn1, _ = RoomName.objects.get_or_create(name="Room TR-1", defaults={"is_active": True})
        self.tr1, _ = TreatmentRoom.objects.get_or_create(
            room_no="TR-1",
            defaults={"room_name": rn1, "floor": "G", "is_active": True, "is_steam_room": False}
        )
        self.tr1.is_steam_room = False
        self.tr1.save()

        rn9, _ = RoomName.objects.get_or_create(name="Room TR-9", defaults={"is_active": True})
        self.tr9, _ = TreatmentRoom.objects.get_or_create(
            room_no="TR-9",
            defaults={"room_name": rn9, "floor": "G", "is_active": True, "is_steam_room": True}
        )
        self.tr9.is_steam_room = True
        self.tr9.save()

        rn12, _ = RoomName.objects.get_or_create(name="Room TR-12", defaults={"is_active": True})
        self.tr12, _ = TreatmentRoom.objects.get_or_create(
            room_no="TR-12",
            defaults={"room_name": rn12, "floor": "G", "is_active": True, "is_steam_room": True}
        )
        self.tr12.is_steam_room = True
        self.tr12.save()

        # 3. Create Therapist
        self.grade_sr, _ = TherapistGrade.objects.get_or_create(
            name="Senior Therapist",
            defaults={"display_order": 2, "is_active": True}
        )
        self.therapist_male = TherapistMaster.objects.create(
            therapist_code="TH_STEAM_M1",
            therapist_name="Ramesh Kumar",
            therapist_gender="Male",
            therapist_grade=self.grade_sr,
            employee_code="EMP_STEAM_01",
            is_bathing_therapist=True,
            is_active=True
        )

        # 4. Create Standard Therapy vs Steam Therapy
        self.regular_therapy = TherapyMaster.objects.create(
            therapy_code="THEB901",
            therapy_name="Abhyanga Regular",
            therapy_category="Medium",
            therapy_duration="45 mins",
            bathing_required="No",
            treatment_room_required="Yes",
            cost_of_therapy=1000,
            patient_type="IP",
            is_steam_therapy=False,
            no_of_senior_therapist=1,
            total_no_of_therapist=1,
            is_active=True
        )

        self.steam_therapy = TherapyMaster.objects.create(
            therapy_code="THEB902",
            therapy_name="Bashpa Sweda (Steam Therapy)",
            therapy_category="Medium",
            therapy_duration="45 mins",
            bathing_required="No",
            treatment_room_required="Yes",
            cost_of_therapy=1200,
            patient_type="IP",
            is_steam_therapy=True,  # Steam therapy enabled!
            no_of_senior_therapist=1,
            total_no_of_therapist=1,
            is_active=True
        )

        # 5. Create Patient with staying room DS-1 (Inpatient 6-digit reg no)
        self.target_date = date(2026, 6, 15)
        self.patient = PatientSnapshot.objects.create(
            pat_reg_no="600099",
            pat_name="Arun Verma",
            pat_sex="Male",
            pat_age="35",
            pat_room_no="DS-1"
        )

    def test_is_steam_therapy_helper_detection(self):
        """Validates is_steam_therapy_treatment detects flag by name and code."""
        assert is_steam_therapy_treatment(therapy_code="THEB902") is True
        assert is_steam_therapy_treatment(therapy_name="Bashpa Sweda (Steam Therapy)") is True
        assert is_steam_therapy_treatment(therapy_code="THEB901") is False
        assert is_steam_therapy_treatment(therapy_name="Abhyanga Regular") is False

    def test_no_slot_restriction_for_steam_therapy(self):
        """Steam therapy has NO forced 17:30 slot restriction; follows standard allowed slots."""
        steam_slots = get_allowed_slot_values(
            patient_type="IP",
            therapy_category="Medium",
            therapy_name=self.steam_therapy.therapy_name,
            therapy_code=self.steam_therapy.therapy_code
        )
        # Should have standard IP slots (06:30, 08:30, 10:00, etc.), not locked only to 17:30
        assert len(steam_slots) > 1
        assert "08:30" in steam_slots
        assert "10:00" in steam_slots

    def test_allocate_treatment_room_assigns_tr12_first_for_steam_therapy(self):
        """Validates allocate_treatment_room assigns TR-12 first for steam therapy, bypassing staying room DS-1."""
        # For regular therapy, DS-1 staying room normally maps to TR-1
        room_regular = allocate_treatment_room(
            date=self.target_date,
            time_slot=self.slot_0830,
            therapy_name=self.regular_therapy.therapy_name,
            patient_staying_room="DS-1",
            patient=self.patient
        )
        assert room_regular is not None
        assert room_regular.room_no == "TR-1"

        # For steam therapy at selected slot (e.g. 08:30 AM), it assigns TR-12
        room_steam = allocate_treatment_room(
            date=self.target_date,
            time_slot=self.slot_0830,
            therapy_name=self.steam_therapy.therapy_name,
            patient_staying_room="DS-1",
            patient=self.patient
        )
        assert room_steam is not None
        assert room_steam.room_no == "TR-12"

    def test_allocate_treatment_room_falls_back_to_tr9_if_tr12_occupied(self):
        """Validates allocate_treatment_room assigns TR-9 when TR-12 is booked at the selected slot."""
        # Block TR-12 at 10:00
        RoomBooking.objects.create(
            room=self.tr12,
            date=self.target_date,
            time_slot=self.slot_1000,
            status="BOOKED"
        )

        room_steam = allocate_treatment_room(
            date=self.target_date,
            time_slot=self.slot_1000,
            therapy_name=self.steam_therapy.therapy_name,
            patient_staying_room="DS-1",
            patient=self.patient
        )
        assert room_steam is not None
        assert room_steam.room_no == "TR-9"

    def test_steam_therapy_fails_if_both_tr12_and_tr9_are_booked(self):
        """Validates that steam therapy will NOT borrow other rooms (e.g. TR-1) if both TR-12 and TR-9 are occupied."""
        # Block both TR-12 and TR-9 at 08:30
        RoomBooking.objects.create(
            room=self.tr12,
            date=self.target_date,
            time_slot=self.slot_0830,
            status="BOOKED"
        )
        RoomBooking.objects.create(
            room=self.tr9,
            date=self.target_date,
            time_slot=self.slot_0830,
            status="BOOKED"
        )

        room = allocate_treatment_room(
            date=self.target_date,
            time_slot=self.slot_0830,
            therapy_name=self.steam_therapy.therapy_name,
            patient_staying_room="DS-1",
            patient=self.patient
        )
        assert room is None

    @patch("final_allocation.is_patient_active")
    def test_expand_therapies_for_visit_respects_selected_slot_and_steam_room(self, mock_is_active):
        """Full execution test: Steam therapy retains user-selected slot (10:00 AM) and gets TR-12."""
        mock_is_active.return_value = True
        allocation = TherapyAllocation.objects.create(
            patient=self.patient,
            therapy_code=self.steam_therapy.therapy_code,
            therapy_name=self.steam_therapy.therapy_name,
            from_date=self.target_date,
            to_date=self.target_date,
            days=1,
            timeslot=self.slot_1000,  # User selected 10:00 AM!
            room=self.tr12,
            required_therapist_roles=[{"role": "senior", "count": 1}],
            status="draft"
        )

        draft_booking = Booking.objects.create(
            allocation=allocation,
            date=self.target_date,
            timeslot=self.slot_1000,  # User selected 10:00 AM!
            room=self.tr12,
            status="draft"
        )

        tasks = expand_therapies_for_visit(allocation.id, self.target_date, create_bookings=True)
        assert len(tasks) > 0
        assert tasks[0]["status"] in ["BOOKED", "SUCCESS"], f"expand_therapies_for_visit failed with: {tasks[0].get('reason')}"

        draft_booking.refresh_from_db()
        assert draft_booking.status == "scheduled"
        # Slot must remain 10:00 AM (the user's selected slot, NOT forced to 17:30)
        assert draft_booking.timeslot == self.slot_1000
        assert draft_booking.room in [self.tr12, self.tr9]
        assert draft_booking.room.room_no == "TR-12"

    def test_dynamic_steam_room_toggle_allocation(self):
        """Validates that turning on steam therapy room toggle in room master dynamically considers the new room."""
        # Initially, steam rooms are TR-12 and TR-9
        steam_rooms = get_steam_therapy_rooms()
        assert "TR-12" in steam_rooms
        assert "TR-9" in steam_rooms
        assert "TR-1" not in steam_rooms

        # Turn ON steam therapy room toggle for TR-1 in room master
        self.tr1.is_steam_room = True
        self.tr1.save()

        # Dynamic query reflects new steam room TR-1
        updated_steam_rooms = get_steam_therapy_rooms()
        assert "TR-1" in updated_steam_rooms

        # When TR-12 and TR-9 are both booked at 08:30:
        RoomBooking.objects.create(
            room=self.tr12,
            date=self.target_date,
            time_slot=self.slot_0830,
            status="BOOKED"
        )
        RoomBooking.objects.create(
            room=self.tr9,
            date=self.target_date,
            time_slot=self.slot_0830,
            status="BOOKED"
        )

        # Allocate room for steam therapy: should now dynamically pick newly toggled TR-1!
        room = allocate_treatment_room(
            date=self.target_date,
            time_slot=self.slot_0830,
            therapy_name=self.steam_therapy.therapy_name,
            patient_staying_room="DS-1",
            patient=self.patient
        )
        assert room is not None
        assert room.room_no == "TR-1"

        # If we toggle TR-1 back OFF:
        self.tr1.is_steam_room = False
        self.tr1.save()

        # It should no longer be eligible for steam therapy when TR-12 and TR-9 are booked
        room_after_toggle_off = allocate_treatment_room(
            date=self.target_date,
            time_slot=self.slot_0830,
            therapy_name=self.steam_therapy.therapy_name,
            patient_staying_room="DS-1",
            patient=self.patient
        )
        assert room_after_toggle_off is None

    def test_treatment_room_master_toggle_steam_view(self):
        """Validates the toggle view endpoint changes is_steam_room status."""
        from django.contrib.auth import get_user_model
        from django.test import Client
        from django.urls import reverse

        User = get_user_model()
        admin_user, _ = User.objects.get_or_create(
            username="test_superadmin",
            defaults={"is_superuser": True, "is_staff": True, "role": "super_admin"}
        )
        if getattr(admin_user, 'role', None) != 'super_admin':
            admin_user.role = 'super_admin'
            admin_user.save()
        client = Client()
        client.force_login(admin_user)

        # Ensure TR-1 starts with is_steam_room=False
        self.tr1.is_steam_room = False
        self.tr1.save()

        url = reverse("treatment_room_master_toggle_steam", kwargs={"pk": self.tr1.room_no})
        response = client.get(url, follow=True)
        assert response.status_code == 200

        self.tr1.refresh_from_db()
        assert self.tr1.is_steam_room is True

        # Toggle back
        response2 = client.get(url, follow=True)
        assert response2.status_code == 200

        self.tr1.refresh_from_db()
        assert self.tr1.is_steam_room is False


@pytest.mark.django_db(transaction=True)
class TestSteamTherapySCHReq058Scenarios(TestCase):
    """
    SCH_REQ_058 — Steam Therapy Designated Rooms (Scenarios 1–6).

    Covers missing and partial test scenarios:
    1. All three designated Steam rooms (TR-12, TR-9, TR-11) available -> priority selection order.
    2. All three designated Steam rooms occupied -> patient remains unallocated with failure reason.
    3. Steam therapy is never allocated to non-designated rooms ('19', 'TR-1', 'TR-10') end-to-end.
    4. Inactive designated Steam room (is_active=False) is excluded from allocation.
    5. Rescheduling Steam therapy after cancellation of TR-12 at 11:30 AM -> 11:30 AM becomes
       available in reschedule_options_api and reschedules cleanly with room + therapist assigned
       (and 5:30 PM reschedule also assigns room + therapist).
    6. Add Therapy page (action=allocate) after full or partial cancellation of an existing Steam
       booking allocates into the freed Steam room (and preserves uncancelled days).
    """

    def setUp(self):
        from datetime import timedelta
        from django.contrib.auth import get_user_model
        from django.test import RequestFactory
        from Patient.models import Therapist as PatientTherapist

        self.rf = RequestFactory()
        User = get_user_model()
        self.user, _ = User.objects.get_or_create(
            username="sch_req_058_admin",
            defaults={"is_superuser": True, "is_staff": True, "role": "super_admin"},
        )
        self.user.role = "super_admin"
        self.user.is_superuser = True
        self.user.save()
        self.user.has_module_access = lambda mod: True

        # Reset Steam flags so configured set is strictly TR-12, TR-9, TR-11
        TreatmentRoom.objects.filter(is_steam_room=True).update(is_steam_room=False)

        self.target_date = date(2099, 11, 25)
        self.next_date = self.target_date + timedelta(days=1)

        # Slots (10:00 AM, 11:30 AM, 05:30 PM)
        self.slot_1000, _ = SlotMaster.objects.get_or_create(
            slot_number=401,
            defaults={"slot_time": time(10, 0), "slot_name": "10:00 AM", "is_active": True},
        )
        self.slot_1000.slot_time = time(10, 0)
        self.slot_1000.is_active = True
        self.slot_1000.save(update_fields=["slot_time", "is_active"])

        self.slot_1130, _ = SlotMaster.objects.get_or_create(
            slot_number=402,
            defaults={"slot_time": time(11, 30), "slot_name": "11:30 AM", "is_active": True},
        )
        self.slot_1130.slot_time = time(11, 30)
        self.slot_1130.is_active = True
        self.slot_1130.save(update_fields=["slot_time", "is_active"])

        self.slot_1730, _ = SlotMaster.objects.get_or_create(
            slot_number=403,
            defaults={"slot_time": time(17, 30), "slot_name": "05:30 PM", "is_active": True},
        )
        self.slot_1730.slot_time = time(17, 30)
        self.slot_1730.is_active = True
        self.slot_1730.save(update_fields=["slot_time", "is_active"])

        def _mk_room(room_no, *, steam=False, active=True):
            rn, _ = RoomName.objects.get_or_create(name=f"Room {room_no}", defaults={"is_active": True})
            obj, _ = TreatmentRoom.objects.get_or_create(
                room_no=room_no,
                defaults={
                    "room_name": rn,
                    "floor": "1",
                    "is_active": active,
                    "is_steam_room": steam,
                },
            )
            obj.is_steam_room = steam
            obj.is_active = active
            obj.save()
            return obj

        # Non-designated rooms (including '19', 'TR-1', 'TR-10')
        self.room_19 = _mk_room("19", steam=False, active=True)
        self.tr1 = _mk_room("TR-1", steam=False, active=True)
        self.tr10 = _mk_room("TR-10", steam=False, active=True)

        # Designated Steam rooms: TR-12, TR-9, TR-11
        self.tr12 = _mk_room("TR-12", steam=True, active=True)
        self.tr9 = _mk_room("TR-9", steam=True, active=True)
        self.tr11 = _mk_room("TR-11", steam=True, active=True)

        # Therapists (6 active Male Senior therapists)
        self.grade_sr, _ = TherapistGrade.objects.get_or_create(
            name="Senior Therapist",
            defaults={"display_order": 2, "is_active": True},
        )
        self.therapists = []
        self.patient_therapists = []
        for idx in range(1, 7):
            t = TherapistMaster.objects.create(
                therapist_code=f"TH_058_M{idx}",
                therapist_name=f"SCH058 Therapist {idx}",
                therapist_gender="Male",
                therapist_grade=self.grade_sr,
                employee_code=f"EMP_058_M{idx}",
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

        # Steam therapy (Medium category so IP/OP slots including 11:30 & 17:30 are eligible)
        self.steam_therapy = TherapyMaster.objects.create(
            therapy_code="THEB_058_ST",
            therapy_name="SCH058 Abhyangam & Steam",
            therapy_category="Medium",
            therapy_duration="45 mins",
            bathing_required="No",
            treatment_room_required="Yes",
            cost_of_therapy=1200,
            patient_type="IP",
            is_steam_therapy=True,
            no_of_senior_therapist=1,
            total_no_of_therapist=1,
            is_active=True,
        )

        # 6 distinct IP patients staying in DS-1 (mapped to non-Steam TR-1)
        self.patients = [
            PatientSnapshot.objects.create(
                pat_reg_no=f"65800{idx}",
                pat_name=f"SCH058 Patient {idx}",
                pat_sex="Male",
                pat_age="38",
                pat_room_no="DS-1",
            )
            for idx in range(1, 7)
        ]

    def _create_scheduled_steam_booking(self, patient_idx, room, slot, booking_date=None, to_date=None):
        from Patient.models import TherapistBooking
        from Sheduling.models import BookingAssignment

        d_from = booking_date or self.target_date
        d_to = to_date or d_from
        days = (d_to - d_from).days + 1
        alloc = TherapyAllocation.objects.create(
            patient=self.patients[patient_idx],
            therapy_code=self.steam_therapy.therapy_code,
            therapy_name=self.steam_therapy.therapy_name,
            from_date=d_from,
            to_date=d_to,
            days=days,
            timeslot=slot,
            room=room,
            status="allocated",
        )
        bookings = []
        from datetime import timedelta

        for offset in range(days):
            d = d_from + timedelta(days=offset)
            bk = Booking.objects.create(
                allocation=alloc,
                date=d,
                timeslot=slot,
                room=room,
                status="scheduled",
                snapshot_therapy_name=self.steam_therapy.therapy_name,
            )
            RoomBooking.objects.create(
                room=room,
                date=d,
                time_slot=slot,
                therapy_name=self.steam_therapy.therapy_name,
                patient_id=self.patients[patient_idx].id,
                visit=bk,
                therapy=alloc,
                status="BOOKED",
            )
            TherapistBooking.objects.create(
                therapist=self.therapists[patient_idx],
                date=d,
                time_slot=slot,
                therapy_name=self.steam_therapy.therapy_name,
                patient_id=self.patients[patient_idx].id,
                visit=alloc,
                therapy=self.steam_therapy,
                status="BOOKED",
            )
            BookingAssignment.objects.create(
                booking=bk,
                therapist=self.patient_therapists[patient_idx],
                booking_date=d,
                booking_timeslot=slot,
                role="Senior Therapist",
                assigned_for="booking",
                status="assigned",
            )
            bookings.append(bk)
        return alloc, bookings

    def _create_draft_steam(self, patient_idx, slot, *, room=None, booking_date=None):
        d = booking_date or self.target_date
        alloc = TherapyAllocation.objects.create(
            patient=self.patients[patient_idx],
            therapy_code=self.steam_therapy.therapy_code,
            therapy_name=self.steam_therapy.therapy_name,
            from_date=d,
            to_date=d,
            days=1,
            timeslot=slot,
            room=room,
            status="draft",
        )
        bk = Booking.objects.create(
            allocation=alloc,
            date=d,
            timeslot=slot,
            room=room,
            status="draft",
            snapshot_therapy_name=self.steam_therapy.therapy_name,
        )
        return alloc, bk

    # ------------------------------------------------------------------
    # Scenario 1: All 3 designated Steam rooms available (TR-11, TR-9, TR-12)
    # ------------------------------------------------------------------
    def test_sch_req_058_1_all_three_designated_steam_rooms_available_selection_order(self):
        """SCH_REQ_058 #1: With TR-11, TR-9, TR-12 all active & free, allocation follows TR-12 -> TR-9 -> TR-11."""
        self.assertEqual(get_steam_therapy_rooms(), ["TR-12", "TR-9", "TR-11"])

        expected_rooms = ["TR-12", "TR-9", "TR-11"]
        for idx, expected_room_no in enumerate(expected_rooms):
            alloc, bk = self._create_draft_steam(idx, self.slot_1000)
            with patch("final_allocation.is_patient_active", return_value=True):
                tasks = expand_therapies_for_visit(alloc.id, self.target_date.isoformat(), create_bookings=True)
            self.assertEqual(len(tasks), 1)
            self.assertEqual(tasks[0]["status"], "BOOKED", f"Patient {idx} failed: {tasks[0]}")
            self.assertEqual(tasks[0]["room_no"], expected_room_no)
            bk.refresh_from_db()
            self.assertEqual(bk.status, "scheduled")
            self.assertEqual(bk.room.room_no, expected_room_no)

    # ------------------------------------------------------------------
    # Scenario 2: All 3 designated Steam rooms occupied
    # ------------------------------------------------------------------
    def test_sch_req_058_2_all_designated_steam_rooms_occupied_remains_unallocated_with_reason(self):
        """SCH_REQ_058 #2: When TR-12, TR-9, TR-11 are all occupied, 4th Steam patient fails with descriptive reason."""
        for idx, room in enumerate([self.tr12, self.tr9, self.tr11]):
            self._create_scheduled_steam_booking(idx, room, self.slot_1000)

        alloc4, bk4 = self._create_draft_steam(3, self.slot_1000)
        with patch("final_allocation.is_patient_active", return_value=True):
            tasks = expand_therapies_for_visit(alloc4.id, self.target_date.isoformat(), create_bookings=True)

        self.assertEqual(len(tasks), 1)
        self.assertEqual(tasks[0]["status"], "FAILED")
        self.assertIn("no_room_available", tasks[0]["reason"])
        self.assertIn("steam", tasks[0]["reason"].lower())
        self.assertIsNone(tasks[0]["room_no"])

        bk4.refresh_from_db()
        self.assertEqual(bk4.status, "failed")
        self.assertIsNone(bk4.room)
        self.assertIn("no_room_available", bk4.failure_reason)
        self.assertFalse(RoomBooking.objects.filter(visit=bk4, status="BOOKED").exists())

    # ------------------------------------------------------------------
    # Scenario 3: Steam therapy is never allocated to non-designated rooms
    # ------------------------------------------------------------------
    def test_sch_req_058_3_steam_never_allocated_to_non_designated_rooms_end_to_end(self):
        """SCH_REQ_058 #3: End-to-end bulk allocation only uses TR-12/TR-9/TR-11 and never borrows '19', 'TR-1', or 'TR-10'."""
        from final_allocation import bulk_allocate_for_date

        created = [self._create_draft_steam(idx, self.slot_1000) for idx in range(4)]
        with patch("final_allocation.is_patient_active", return_value=True):
            result = bulk_allocate_for_date(self.target_date.isoformat())

        self.assertTrue(result.get("success"))
        scheduled_rooms = []
        failed_bookings = []
        for _, bk in created:
            bk.refresh_from_db()
            if bk.status == "scheduled":
                self.assertIsNotNone(bk.room)
                self.assertTrue(bk.room.is_steam_room, f"Steam got non-Steam room {bk.room.room_no}")
                self.assertIn(bk.room.room_no, {"TR-12", "TR-9", "TR-11"})
                self.assertNotIn(bk.room.room_no, {"19", "TR-1", "TR-10"})
                scheduled_rooms.append(bk.room.room_no)
            else:
                self.assertEqual(bk.status, "failed")
                self.assertIsNone(bk.room)
                failed_bookings.append(bk)

        self.assertEqual(set(scheduled_rooms), {"TR-12", "TR-9", "TR-11"})
        self.assertEqual(len(failed_bookings), 1)

        # Also verify a draft Steam booking with pre-populated non-Steam room '19' does NOT stay in '19'
        alloc5, bk5 = self._create_draft_steam(4, self.slot_1000, room=self.room_19)
        with patch("final_allocation.is_patient_active", return_value=True):
            tasks5 = expand_therapies_for_visit(alloc5.id, self.target_date.isoformat(), create_bookings=True)
        self.assertEqual(tasks5[0]["status"], "FAILED")
        self.assertNotEqual(tasks5[0].get("room_no"), "19")

    # ------------------------------------------------------------------
    # Scenario 4: Inactive designated Steam room excluded from allocation
    # ------------------------------------------------------------------
    def test_sch_req_058_4_inactive_designated_steam_room_excluded_from_allocation(self):
        """SCH_REQ_058 #4: When TR-12 is is_active=False, it is excluded; only TR-9 and TR-11 are allocated."""
        self.tr12.is_active = False
        self.tr12.save(update_fields=["is_active"])

        self.assertEqual(get_steam_therapy_rooms(), ["TR-9", "TR-11"])

        picked_unit = allocate_treatment_room(
            date=self.target_date,
            time_slot=self.slot_1000,
            therapy_name=self.steam_therapy.therapy_name,
            patient_staying_room="DS-1",
            patient=self.patients[0],
        )
        self.assertIsNotNone(picked_unit)
        self.assertEqual(picked_unit.room_no, "TR-9")

        # End-to-end: 1st -> TR-9, 2nd -> TR-11, 3rd -> FAILED (TR-12 never allocated)
        a1, b1 = self._create_draft_steam(0, self.slot_1000)
        a2, b2 = self._create_draft_steam(1, self.slot_1000)
        a3, b3 = self._create_draft_steam(2, self.slot_1000)

        with patch("final_allocation.is_patient_active", return_value=True):
            t1 = expand_therapies_for_visit(a1.id, self.target_date.isoformat(), create_bookings=True)
            t2 = expand_therapies_for_visit(a2.id, self.target_date.isoformat(), create_bookings=True)
            t3 = expand_therapies_for_visit(a3.id, self.target_date.isoformat(), create_bookings=True)

        self.assertEqual(t1[0]["status"], "BOOKED")
        self.assertEqual(t1[0]["room_no"], "TR-9")
        self.assertEqual(t2[0]["status"], "BOOKED")
        self.assertEqual(t2[0]["room_no"], "TR-11")
        self.assertEqual(t3[0]["status"], "FAILED")
        self.assertIn("no_room_available", t3[0]["reason"])
        b3.refresh_from_db()
        self.assertEqual(b3.status, "failed")
        self.assertIsNone(b3.room)

    # ------------------------------------------------------------------
    # Scenario 5: Steam rescheduling after cancelling existing booking at 11:30 AM
    # ------------------------------------------------------------------
    def test_sch_req_058_5_steam_reschedule_after_cancellation_shows_1130_and_assigns_therapist(self):
        """
        SCH_REQ_058 #5:
        - Occupy TR-12, TR-9, TR-11 at 11:30 AM.
        - Cancel TR-12 Steam booking via therapy_entry (?action=cancel_therapy).
        - reschedule_options_api for a failed Steam booking at 11:30 AM must show 11:30 AM (TR-12) as free.
        - reschedule_therapy_api into 11:30 AM must allocate TR-12 AND assign therapist (BookingAssignment + TherapistBooking).
        - Rescheduling another failed Steam booking to 05:30 PM (17:30) must also allocate a Steam room AND therapist.
        """
        import json
        from Patient.models import TherapistBooking
        from Sheduling.models import BookingAssignment
        from Sheduling.views import therapy_entry, reschedule_options_api, reschedule_therapy_api

        alloc1, _ = self._create_scheduled_steam_booking(0, self.tr12, self.slot_1130)
        self._create_scheduled_steam_booking(1, self.tr9, self.slot_1130)
        self._create_scheduled_steam_booking(2, self.tr11, self.slot_1130)

        # 4th patient's Steam booking previously failed at 11:30 AM due to no_room_available
        alloc4 = TherapyAllocation.objects.create(
            patient=self.patients[3],
            therapy_code=self.steam_therapy.therapy_code,
            therapy_name=self.steam_therapy.therapy_name,
            from_date=self.target_date,
            to_date=self.target_date,
            days=1,
            timeslot=self.slot_1130,
            room=None,
            status="failed",
        )
        bk4 = Booking.objects.create(
            allocation=alloc4,
            date=self.target_date,
            timeslot=self.slot_1130,
            room=None,
            status="failed",
            failure_reason="no_room_available: All steam therapy rooms (TR-12, TR-9, TR-11) are not available",
            snapshot_therapy_name=self.steam_therapy.therapy_name,
        )

        # Cancel Patient 1's Steam booking in TR-12 at 11:30 AM
        cancel_req = self.rf.post(
            "/sheduling/therapy-entry/?action=cancel_therapy",
            data=json.dumps({
                "allocation_id": alloc1.id,
                "cancel_from": self.target_date.isoformat(),
                "cancel_to": self.target_date.isoformat(),
                "reason": "QA SCH_REQ_058 cancel TR-12",
            }),
            content_type="application/json",
        )
        cancel_req.user = self.user
        cancel_resp = therapy_entry(cancel_req)
        self.assertEqual(cancel_resp.status_code, 200)

        # Step A: reschedule_options_api must show 11:30 AM with TR-12 available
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
            self.slot_1130.id,
            slot_map,
            f"11:30 AM slot missing from available_slots after cancelling TR-12: {opt_data.get('available_slots')}",
        )
        self.assertEqual(slot_map[self.slot_1130.id]["room_no"], "TR-12")

        # Step B: Execute reschedule into freed 11:30 AM slot -> TR-12 + therapist must be allocated
        resched_req = self.rf.post(
            "/sheduling/scheduling/api/reschedule-therapy/",
            data=json.dumps({
                "allocation_id": alloc4.id,
                "date": self.target_date.isoformat(),
                "target_slot_id": self.slot_1130.id,
            }),
            content_type="application/json",
        )
        resched_req.user = self.user
        with patch("final_allocation.is_patient_active", return_value=True), \
             patch("reshedule.is_patient_active", return_value=True):
            resched_resp = reschedule_therapy_api(resched_req)
        self.assertEqual(resched_resp.status_code, 200)
        resched_data = json.loads(resched_resp.content)
        self.assertTrue(resched_data.get("success"), f"Reschedule failed: {resched_data}")

        bk4.refresh_from_db()
        self.assertEqual(bk4.status, "scheduled")
        self.assertEqual(bk4.timeslot_id, self.slot_1130.id)
        self.assertIsNotNone(bk4.room)
        self.assertEqual(bk4.room.room_no, "TR-12")
        self.assertEqual(
            BookingAssignment.objects.filter(booking=bk4, status="assigned").count(),
            1,
            "Therapist BookingAssignment must be created after rescheduling into freed 11:30 AM slot",
        )
        self.assertEqual(
            TherapistBooking.objects.filter(
                visit=alloc4, date=self.target_date, time_slot=self.slot_1130, status="BOOKED"
            ).count(),
            1,
        )

        # Step C: With 11:30 AM now full again, reschedule a 5th failed Steam booking to 05:30 PM (17:30)
        # and verify both designated Steam room AND therapist are allocated
        alloc5 = TherapyAllocation.objects.create(
            patient=self.patients[4],
            therapy_code=self.steam_therapy.therapy_code,
            therapy_name=self.steam_therapy.therapy_name,
            from_date=self.target_date,
            to_date=self.target_date,
            days=1,
            timeslot=self.slot_1130,
            room=None,
            status="failed",
        )
        bk5 = Booking.objects.create(
            allocation=alloc5,
            date=self.target_date,
            timeslot=self.slot_1130,
            room=None,
            status="failed",
            failure_reason="no_room_available",
            snapshot_therapy_name=self.steam_therapy.therapy_name,
        )
        resched_530_req = self.rf.post(
            "/sheduling/scheduling/api/reschedule-therapy/",
            data=json.dumps({
                "allocation_id": alloc5.id,
                "date": self.target_date.isoformat(),
                "target_slot_id": self.slot_1730.id,
            }),
            content_type="application/json",
        )
        resched_530_req.user = self.user
        with patch("final_allocation.is_patient_active", return_value=True), \
             patch("reshedule.is_patient_active", return_value=True):
            resched_530_resp = reschedule_therapy_api(resched_530_req)
        self.assertEqual(resched_530_resp.status_code, 200)
        resched_530_data = json.loads(resched_530_resp.content)
        self.assertTrue(resched_530_data.get("success"), f"5:30 PM reschedule failed: {resched_530_data}")

        bk5.refresh_from_db()
        self.assertEqual(bk5.status, "scheduled")
        self.assertEqual(bk5.timeslot_id, self.slot_1730.id)
        self.assertIsNotNone(bk5.room)
        self.assertTrue(bk5.room.is_steam_room)
        self.assertEqual(
            BookingAssignment.objects.filter(booking=bk5, status="assigned").count(),
            1,
            "Therapist BookingAssignment must be created when rescheduled to 5:30 PM",
        )
        self.assertEqual(
            TherapistBooking.objects.filter(
                visit=alloc5, date=self.target_date, time_slot=self.slot_1730, status="BOOKED"
            ).count(),
            1,
        )

    # ------------------------------------------------------------------
    # Scenario 6: Add Therapy page Steam allocation after cancellation
    # ------------------------------------------------------------------
    def test_sch_req_058_6_add_therapy_steam_allocation_after_full_and_partial_cancellation(self):
        """
        SCH_REQ_058 #6:
        - FinalScheduleRun exists for target_date and next_date (Add Therapy auto-schedules).
        - 3 Steam therapies occupy TR-12 (2 days: target_date..next_date), TR-9, TR-11 at 10:00 AM.
        - Part A: Partially cancel Patient 1's Steam booking on target_date ONLY via Add Therapy
          cancel_therapy, then add a new Steam therapy for Patient 4 on target_date via Add Therapy
          action=allocate -> must allocate into freed TR-12 while Patient 1 keeps next_date in TR-12.
        - Part B: Add a new Steam therapy for Patient 5 on next_date via action=allocate while
          Patient 1 is still active on next_date in TR-12 -> must allocate into TR-9 (never '19'
          and never fail), leaving Patient 1's next_date booking in TR-12 intact.
        """
        import json
        from Patient.models import TherapistBooking
        from Sheduling.models import BookingAssignment, FinalScheduleRun
        from Sheduling.views import therapy_entry

        FinalScheduleRun.objects.create(run_date=self.target_date, status="success")
        FinalScheduleRun.objects.create(run_date=self.next_date, status="success")

        # Patient 1 has a 2-day Steam therapy in TR-12; Patients 2 & 3 occupy TR-9 & TR-11 on target_date
        alloc1, p1_bks = self._create_scheduled_steam_booking(
            0, self.tr12, self.slot_1000, booking_date=self.target_date, to_date=self.next_date
        )
        self._create_scheduled_steam_booking(1, self.tr9, self.slot_1000, booking_date=self.target_date)
        self._create_scheduled_steam_booking(2, self.tr11, self.slot_1000, booking_date=self.target_date)

        # Cancel Patient 1 on target_date ONLY (partial cancellation, matching '1 Allocated / 1 Cancelled')
        cancel_req = self.rf.post(
            "/sheduling/therapy-entry/?action=cancel_therapy",
            data=json.dumps({
                "allocation_id": alloc1.id,
                "cancel_from": self.target_date.isoformat(),
                "cancel_to": self.target_date.isoformat(),
                "reason": "QA SCH_REQ_058 single-day cancel",
            }),
            content_type="application/json",
        )
        cancel_req.user = self.user
        cancel_resp = therapy_entry(cancel_req)
        self.assertEqual(cancel_resp.status_code, 200)

        p1_bks[0].refresh_from_db()
        p1_bks[1].refresh_from_db()
        self.assertEqual(p1_bks[0].status, "cancelled")
        self.assertIsNone(p1_bks[0].room)
        self.assertEqual(p1_bks[1].status, "scheduled")
        self.assertEqual(p1_bks[1].room.room_no, "TR-12")

        # Part A: Add a new Steam therapy for Patient 4 on target_date via Add Therapy page (action=allocate)
        add_p4_req = self.rf.post(
            "/sheduling/therapy-entry/",
            data=json.dumps({
                "action": "allocate",
                "patient_reg_no": self.patients[3].pat_reg_no,
                "patient_name": self.patients[3].pat_name,
                "patient_sex": self.patients[3].pat_sex,
                "patient_age": self.patients[3].pat_age,
                "patient_room_no": self.patients[3].pat_room_no,
                "therapy_code": self.steam_therapy.therapy_code,
                "therapy_name": self.steam_therapy.therapy_name,
                "from_date": self.target_date.isoformat(),
                "to_date": self.target_date.isoformat(),
                "timeslot": "10:00",
            }),
            content_type="application/json",
        )
        add_p4_req.user = self.user
        with patch("final_allocation.is_patient_active", return_value=True):
            add_p4_resp = therapy_entry(add_p4_req)

        self.assertEqual(add_p4_resp.status_code, 201, f"Add therapy failed: {add_p4_resp.content}")
        add_p4_data = json.loads(add_p4_resp.content)
        p4_bk = Booking.objects.get(allocation_id=add_p4_data["allocation_id"], date=self.target_date)
        self.assertEqual(
            p4_bk.status,
            "scheduled",
            f"Newly added Steam booking failed after cancellation: reason={p4_bk.failure_reason}",
        )
        self.assertIsNotNone(p4_bk.room)
        self.assertEqual(p4_bk.room.room_no, "TR-12")
        self.assertTrue(p4_bk.room.is_steam_room)
        self.assertEqual(BookingAssignment.objects.filter(booking=p4_bk, status="assigned").count(), 1)
        self.assertEqual(
            TherapistBooking.objects.filter(
                visit_id=add_p4_data["allocation_id"], date=self.target_date, time_slot=self.slot_1000, status="BOOKED"
            ).count(),
            1,
        )

        # Part B: Add a new Steam therapy for Patient 5 on next_date (while Patient 1's uncancelled day2
        # booking is still scheduled in TR-12, even though alloc1.status == 'cancelled')
        add_p5_req = self.rf.post(
            "/sheduling/therapy-entry/",
            data=json.dumps({
                "action": "allocate",
                "patient_reg_no": self.patients[4].pat_reg_no,
                "patient_name": self.patients[4].pat_name,
                "patient_sex": self.patients[4].pat_sex,
                "patient_age": self.patients[4].pat_age,
                "patient_room_no": self.patients[4].pat_room_no,
                "therapy_code": self.steam_therapy.therapy_code,
                "therapy_name": self.steam_therapy.therapy_name,
                "from_date": self.next_date.isoformat(),
                "to_date": self.next_date.isoformat(),
                "timeslot": "10:00",
            }),
            content_type="application/json",
        )
        add_p5_req.user = self.user
        with patch("final_allocation.is_patient_active", return_value=True):
            add_p5_resp = therapy_entry(add_p5_req)

        self.assertEqual(add_p5_resp.status_code, 201, f"Add therapy next_date failed: {add_p5_resp.content}")
        add_p5_data = json.loads(add_p5_resp.content)
        p5_bk = Booking.objects.get(allocation_id=add_p5_data["allocation_id"], date=self.next_date)
        p1_bks[1].refresh_from_db()

        self.assertEqual(
            p5_bk.status,
            "scheduled",
            f"Steam booking on next_date failed: reason={p5_bk.failure_reason}",
        )
        self.assertIsNotNone(p5_bk.room)
        self.assertEqual(p5_bk.room.room_no, "TR-9")
        self.assertTrue(p5_bk.room.is_steam_room)
        # Patient 1's active next_date booking in TR-12 must remain untouched
        self.assertEqual(p1_bks[1].status, "scheduled")
        self.assertEqual(p1_bks[1].room.room_no, "TR-12")


@pytest.mark.django_db(transaction=True)
class TestCottageSteamTherapyStrictRoomEnforcement(TestCase):
    """
    Regression tests ensuring Steam Therapy (is_steam_therapy=True in TherapyMaster)
    is strictly allocated ONLY to active designated Steam Rooms (never TRC-* cottage rooms
    or non-steam rooms) across scheduling, therapy edits, and rescheduling.
    """

    def setUp(self):
        from django.contrib.auth import get_user_model
        from django.test import RequestFactory
        from Patient.models import Therapist as PatientTherapist

        self.rf = RequestFactory()
        User = get_user_model()
        self.user, _ = User.objects.get_or_create(
            username="cottage_steam_admin",
            defaults={"is_superuser": True, "is_staff": True, "role": "super_admin"},
        )
        self.user.role = "super_admin"
        self.user.is_superuser = True
        self.user.save()
        self.user.has_module_access = lambda mod: True

        TreatmentRoom.objects.filter(is_steam_room=True).update(is_steam_room=False)

        self.target_date = date(2099, 12, 10)

        self.slot_0830, _ = SlotMaster.objects.get_or_create(
            slot_number=451,
            defaults={"slot_time": time(8, 30), "slot_name": "08:30 AM", "is_active": True},
        )
        self.slot_0830.slot_time = time(8, 30)
        self.slot_0830.is_active = True
        self.slot_0830.save(update_fields=["slot_time", "is_active"])

        self.slot_1000, _ = SlotMaster.objects.get_or_create(
            slot_number=452,
            defaults={"slot_time": time(10, 0), "slot_name": "10:00 AM", "is_active": True},
        )
        self.slot_1000.slot_time = time(10, 0)
        self.slot_1000.is_active = True
        self.slot_1000.save(update_fields=["slot_time", "is_active"])

        def _mk_room(room_no, *, steam=False, active=True):
            rn, _ = RoomName.objects.get_or_create(name=f"Room {room_no}", defaults={"is_active": True})
            obj, _ = TreatmentRoom.objects.get_or_create(
                room_no=room_no,
                defaults={"room_name": rn, "floor": "1", "is_active": active, "is_steam_room": steam},
            )
            obj.is_steam_room = steam
            obj.is_active = active
            obj.save()
            return obj

        self.trc6 = _mk_room("TRC-6", steam=False, active=True)
        self.tr12 = _mk_room("TR-12", steam=True, active=True)
        self.tr9 = _mk_room("TR-9", steam=True, active=True)

        self.grade_sr, _ = TherapistGrade.objects.get_or_create(
            name="Senior Therapist",
            defaults={"display_order": 2, "is_active": True},
        )
        self.therapist = TherapistMaster.objects.create(
            therapist_code="TH_CT_ST_M1",
            therapist_name="Cottage Steam Therapist",
            therapist_gender="Male",
            therapist_grade=self.grade_sr,
            employee_code="EMP_CT_ST_M1",
            is_bathing_therapist=True,
            is_active=True,
        )
        PatientTherapist.objects.get_or_create(
            therapist_code=self.therapist.therapist_code,
            defaults={
                "therapist_name": self.therapist.therapist_name,
                "therapist_grade": "Senior Therapist",
                "is_bathing_therapist": True,
            },
        )

        self.regular_therapy = TherapyMaster.objects.create(
            therapy_code="THEB_CT_REG",
            therapy_name="Cottage Regular Abhyangam",
            therapy_category="Medium",
            therapy_duration="45 mins",
            bathing_required="No",
            treatment_room_required="Yes",
            cost_of_therapy=1000,
            patient_type="IP",
            is_steam_therapy=False,
            no_of_senior_therapist=1,
            total_no_of_therapist=1,
            is_active=True,
        )
        self.steam_therapy = TherapyMaster.objects.create(
            therapy_code="THEB_CT_STM",
            therapy_name="Cottage Abhyangam & Steam",
            therapy_category="Medium",
            therapy_duration="45 mins",
            bathing_required="No",
            treatment_room_required="Yes",
            cost_of_therapy=1200,
            patient_type="IP",
            is_steam_therapy=True,
            no_of_senior_therapist=1,
            total_no_of_therapist=1,
            is_active=True,
        )

        self.cottage_patient = PatientSnapshot.objects.create(
            pat_reg_no="699006",
            pat_name="Cottage Patient CT6",
            pat_sex="Male",
            pat_age="42",
            pat_room_no="CT-6",
        )

    def test_cottage_patient_steam_gets_steam_room_not_trc6_even_with_name_drift(self):
        """
        Cottage patient (CT-6) with Steam Therapy whose allocation therapy_name drifted slightly
        from TherapyMaster.therapy_name still gets TR-12 (via therapy_code), never TRC-6.
        """
        alloc = TherapyAllocation.objects.create(
            patient=self.cottage_patient,
            therapy_code=self.steam_therapy.therapy_code,
            therapy_name="Cottage Abhyangam & Steam (Edited Label)",
            from_date=self.target_date,
            to_date=self.target_date,
            days=1,
            timeslot=self.slot_0830,
            status="draft",
        )
        bk = Booking.objects.create(
            allocation=alloc,
            date=self.target_date,
            timeslot=self.slot_0830,
            status="draft",
            snapshot_therapy_name=alloc.therapy_name,
        )

        with patch("final_allocation.is_patient_active", return_value=True):
            tasks = expand_therapies_for_visit(alloc.id, self.target_date.isoformat(), create_bookings=True)

        self.assertEqual(tasks[0]["status"], "BOOKED", f"Unexpected failure: {tasks[0]}")
        bk.refresh_from_db()
        self.assertEqual(bk.status, "scheduled")
        self.assertIsNotNone(bk.room)
        self.assertEqual(bk.room.room_no, "TR-12")
        self.assertTrue(bk.room.is_steam_room)

    def test_cottage_patient_editing_regular_to_steam_clears_trc6_and_assigns_steam_room(self):
        """
        When a Cottage patient's regular therapy (scheduled in TRC-6) is edited to a Steam Therapy
        via update_therapy (even without therapy_code in payload), therapy_code is synced, TRC-6 is
        cleared, and the booking is re-allocated to designated Steam Room TR-12.
        """
        import json
        from Sheduling.models import FinalScheduleRun
        from Sheduling.views import therapy_entry

        FinalScheduleRun.objects.get_or_create(run_date=self.target_date, defaults={"status": "success"})

        # Step 1: Allocate regular therapy -> scheduled in cottage room TRC-6
        alloc = TherapyAllocation.objects.create(
            patient=self.cottage_patient,
            therapy_code=self.regular_therapy.therapy_code,
            therapy_name=self.regular_therapy.therapy_name,
            from_date=self.target_date,
            to_date=self.target_date,
            days=1,
            timeslot=self.slot_0830,
            status="draft",
        )
        bk_reg = Booking.objects.create(
            allocation=alloc,
            date=self.target_date,
            timeslot=self.slot_0830,
            status="draft",
            snapshot_therapy_name=self.regular_therapy.therapy_name,
        )
        with patch("final_allocation.is_patient_active", return_value=True):
            tasks_reg = expand_therapies_for_visit(alloc.id, self.target_date.isoformat(), create_bookings=True)
        self.assertEqual(tasks_reg[0]["status"], "BOOKED")
        bk_reg.refresh_from_db()
        self.assertEqual(bk_reg.room.room_no, "TRC-6")

        # Also verify stale-code detection helper directly
        self.assertTrue(
            is_steam_therapy_treatment(
                therapy_name=self.steam_therapy.therapy_name,
                therapy_code=self.regular_therapy.therapy_code,
            )
        )

        # Step 2: Edit therapy_name to Steam Therapy WITHOUT sending therapy_code
        upd_req = self.rf.post(
            "/sheduling/therapy-entry/?action=update_therapy",
            data=json.dumps({
                "allocation_id": alloc.id,
                "therapy_name": self.steam_therapy.therapy_name,
                "slot": "08:30",
                "from_date": self.target_date.isoformat(),
                "to_date": self.target_date.isoformat(),
            }),
            content_type="application/json",
        )
        upd_req.user = self.user
        with patch("final_allocation.is_patient_active", return_value=True):
            upd_resp = therapy_entry(upd_req)
        self.assertEqual(upd_resp.status_code, 200, upd_resp.content.decode("utf-8"))

        alloc.refresh_from_db()
        self.assertEqual(alloc.therapy_code, self.steam_therapy.therapy_code)

        bk_after = Booking.objects.get(allocation=alloc, date=self.target_date)
        self.assertEqual(bk_after.status, "scheduled")
        self.assertIsNotNone(bk_after.room)
        self.assertEqual(bk_after.room.room_no, "TR-12")
        self.assertTrue(bk_after.room.is_steam_room)

    def test_reschedule_rejects_stale_trc6_and_preserves_steam_failure_reason(self):
        """
        In rescheduling (slot_attempter):
        1. A Steam booking with a stale non-Steam room (TRC-6) must NOT reuse TRC-6; it moves to TR-12.
        2. When all Steam rooms (TR-12, TR-9) are occupied (while TRC-6 is free), rescheduling fails
           and reports the Steam room failure reason (NOT 'staying room CT-6 (TRC-6)').
        """
        from allocation_engine.rescheduling.slot_attempter import attempt_allocate_slot
        from allocation_engine.core.primitives.therapy_catalog import therapist_requirements

        alloc = TherapyAllocation.objects.create(
            patient=self.cottage_patient,
            therapy_code=self.steam_therapy.therapy_code,
            therapy_name=self.steam_therapy.therapy_name,
            from_date=self.target_date,
            to_date=self.target_date,
            days=1,
            timeslot=self.slot_0830,
            room=self.trc6,
            status="draft",
        )
        bk = Booking.objects.create(
            allocation=alloc,
            date=self.target_date,
            timeslot=self.slot_0830,
            room=self.trc6,
            status="draft",
            snapshot_therapy_name=self.steam_therapy.therapy_name,
        )
        req = therapist_requirements(alloc)

        # Case 1: TRC-6 pre-attached -> must reject TRC-6 and pick TR-12
        task_ok, success_ok, _ = attempt_allocate_slot(
            alloc, bk, self.target_date, self.slot_0830, req,
            needs_room_flag=True, needs_bath_flag=False,
            used_slots=[], create_bookings=False, patient_id=self.cottage_patient.id,
            last_allocation={"therapists": [], "continuity_assigned": {}, "history_checked": True},
            AllocationAttempt=None,
        )
        self.assertTrue(success_ok, f"Expected Steam room allocation, got: {task_ok}")
        self.assertEqual(task_ok["room_no"], "TR-12")

        # Case 2: Occupy both Steam rooms (TR-12, TR-9) while TRC-6 remains FREE
        RoomBooking.objects.create(room=self.tr12, date=self.target_date, time_slot=self.slot_0830, status="BOOKED")
        RoomBooking.objects.create(room=self.tr9, date=self.target_date, time_slot=self.slot_0830, status="BOOKED")

        task_fail, success_fail, reason_fail = attempt_allocate_slot(
            alloc, bk, self.target_date, self.slot_0830, req,
            needs_room_flag=True, needs_bath_flag=False,
            used_slots=[], create_bookings=False, patient_id=self.cottage_patient.id,
            last_allocation={"therapists": [], "continuity_assigned": {}, "history_checked": True},
            AllocationAttempt=None,
        )
        self.assertFalse(success_fail)
        self.assertIsNone(task_fail["room_no"])
        self.assertIn("steam", reason_fail.lower())
        self.assertNotIn("TRC-6", reason_fail)

    def test_no_active_steam_rooms_configured_never_falls_back_to_trc6_or_non_steam(self):
        """
        If all rooms have is_steam_room=False in Room Master, Steam Therapy for a Cottage patient
        must fail cleanly and NEVER fall back to TRC-6 or non-Steam TR-12/TR-9.
        """
        TreatmentRoom.objects.filter(is_steam_room=True).update(is_steam_room=False)
        self.assertEqual(get_steam_therapy_rooms(), [])

        alloc = TherapyAllocation.objects.create(
            patient=self.cottage_patient,
            therapy_code=self.steam_therapy.therapy_code,
            therapy_name=self.steam_therapy.therapy_name,
            from_date=self.target_date,
            to_date=self.target_date,
            days=1,
            timeslot=self.slot_0830,
            status="draft",
        )
        bk = Booking.objects.create(
            allocation=alloc,
            date=self.target_date,
            timeslot=self.slot_0830,
            status="draft",
            snapshot_therapy_name=self.steam_therapy.therapy_name,
        )

        with patch("final_allocation.is_patient_active", return_value=True):
            tasks = expand_therapies_for_visit(alloc.id, self.target_date.isoformat(), create_bookings=True)

        self.assertEqual(tasks[0]["status"], "FAILED")
        self.assertIsNone(tasks[0]["room_no"])
        self.assertIn("no steam therapy rooms configured", tasks[0]["reason"].lower())
        bk.refresh_from_db()
        self.assertEqual(bk.status, "failed")
        self.assertIsNone(bk.room)


