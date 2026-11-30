import datetime
import pytest
from django.test import TestCase, Client
from django.contrib.auth import get_user_model
from django.urls import reverse

from Patient.models import TreatmentRoom, RoomBooking, RoomName
from Sheduling.models import TherapyAllocation, Booking, PatientSnapshot, SlotMaster
from reshedule import (
    allocate_treatment_room as reshedule_allocate_treatment_room,
    get_wheelchair_accessible_rooms
)
from final_allocation import (
    allocate_treatment_room as final_allocate_treatment_room
)

User = get_user_model()


class WheelchairRoomAllocationTests(TestCase):
    def setUp(self):
        self.today = datetime.date.today()
        self.slot_time = datetime.time(8, 0)
        self.slot = SlotMaster.objects.create(
            slot_number=1,
            slot_name="08:00 AM",
            slot_time=self.slot_time,
            is_active=True
        )

        # Create two treatment rooms: one standard, one wheelchair accessible
        rn1, _ = RoomName.objects.get_or_create(name="Room TR-1", defaults={"is_active": True})
        self.standard_room = TreatmentRoom.objects.create(
            room_no="TR-1",
            room_name=rn1,
            floor="G",
            is_active=True,
            is_wheelchair_accessible=False
        )
        rn2, _ = RoomName.objects.get_or_create(name="Room TR-2", defaults={"is_active": True})
        self.accessible_room = TreatmentRoom.objects.create(
            room_no="TR-2",
            room_name=rn2,
            floor="G",
            is_active=True,
            is_wheelchair_accessible=True
        )

        # Create patient snapshots
        self.regular_patient = PatientSnapshot.objects.create(
            pat_reg_no="REG-1001",
            pat_name="Regular Patient",
            pat_room_no="DS-1",
            is_wheelchair=False
        )
        self.wheelchair_patient = PatientSnapshot.objects.create(
            pat_reg_no="REG-1002",
            pat_name="Wheelchair Patient",
            pat_room_no="DS-1",
            is_wheelchair=True
        )

    def test_wheelchair_room_master_toggle(self):
        """Test toggling wheelchair accessibility via Room Master view."""
        user = User.objects.create_superuser(username="admin", password="password123")
        user.role = 'super_admin'
        user.save()
        client = Client()
        client.force_login(user)

        self.assertFalse(self.standard_room.is_wheelchair_accessible)
        url = reverse("treatment_room_master_toggle_wheelchair", kwargs={"pk": self.standard_room.pk})
        
        response = client.post(url, HTTP_X_REQUESTED_WITH="XMLHttpRequest")
        self.assertEqual(response.status_code, 200)
        data = response.json()
        self.assertTrue(data.get("is_wheelchair_accessible"))

        self.standard_room.refresh_from_db()
        self.assertTrue(self.standard_room.is_wheelchair_accessible)

        # Toggle back
        response = client.post(url, HTTP_X_REQUESTED_WITH="XMLHttpRequest")
        self.assertEqual(response.status_code, 200)
        self.standard_room.refresh_from_db()
        self.assertFalse(self.standard_room.is_wheelchair_accessible)

    def test_get_wheelchair_accessible_rooms(self):
        """Test helper retrieves only active wheelchair accessible rooms."""
        rooms = get_wheelchair_accessible_rooms()
        self.assertIn("TR-2", rooms)
        self.assertNotIn("TR-1", rooms)

        # Inactive accessible room shouldn't be included
        rn3, _ = RoomName.objects.get_or_create(name="Room TR-3", defaults={"is_active": True})
        inactive_room = TreatmentRoom.objects.create(
            room_no="TR-3",
            room_name=rn3,
            floor="G",
            is_active=False,
            is_wheelchair_accessible=True
        )
        rooms_after = get_wheelchair_accessible_rooms()
        self.assertNotIn("TR-3", rooms_after)

    def test_reshedule_allocate_treatment_room_respects_wheelchair(self):
        """Wheelchair patients must not be allocated non-wheelchair rooms."""
        # When is_wheelchair=True, standard_room must NOT be allocated
        room = reshedule_allocate_treatment_room(
            date=self.today,
            time_slot=self.slot,
            therapy_name="Abhyangam",
            patient=self.wheelchair_patient,
            is_wheelchair=True
        )
        self.assertIsNotNone(room)
        self.assertEqual(room.room_no, "TR-2")
        self.assertTrue(room.is_wheelchair_accessible)

        # When accessible room is booked, wheelchair patient must NOT get standard_room
        RoomBooking.objects.create(
            room=self.accessible_room,
            date=self.today,
            time_slot=self.slot,
            status='BOOKED'
        )
        room_unavailable = reshedule_allocate_treatment_room(
            date=self.today,
            time_slot=self.slot,
            therapy_name="Abhyangam",
            patient=self.wheelchair_patient,
            is_wheelchair=True
        )
        self.assertIsNone(room_unavailable)

    def test_final_allocate_treatment_room_respects_wheelchair(self):
        """final_allocation must also strictly allocate only accessible rooms to wheelchair patients."""
        room = final_allocate_treatment_room(
            date=self.today,
            time_slot=self.slot,
            therapy_name="Abhyangam",
            patient=self.wheelchair_patient,
            is_wheelchair=True
        )
        self.assertIsNotNone(room)
        self.assertEqual(room.room_no, "TR-2")
        self.assertTrue(room.is_wheelchair_accessible)

        # When accessible room is booked, wheelchair patient gets None
        RoomBooking.objects.create(
            room=self.accessible_room,
            date=self.today,
            time_slot=self.slot,
            status='BOOKED'
        )
        room_unavailable = final_allocate_treatment_room(
            date=self.today,
            time_slot=self.slot,
            therapy_name="Abhyangam",
            patient=self.wheelchair_patient,
            is_wheelchair=True
        )
        self.assertIsNone(room_unavailable)

    def test_regular_patient_can_get_any_room(self):
        """Regular non-wheelchair patient can be allocated standard room."""
        room = reshedule_allocate_treatment_room(
            date=self.today,
            time_slot=self.slot,
            therapy_name="Abhyangam",
            patient=self.regular_patient,
            is_wheelchair=False
        )
        self.assertIsNotNone(room)

    def test_therapy_allocation_and_booking_save_wheelchair_flag(self):
        """Test is_wheelchair is stored correctly on TherapyAllocation and Booking."""
        alloc = TherapyAllocation.objects.create(
            patient=self.wheelchair_patient,
            therapy_code="THEB001",
            therapy_name="Abhyangam",
            timeslot=self.slot,
            from_date=self.today,
            to_date=self.today,
            days=1,
            is_wheelchair=True,
            status='draft'
        )
        booking = Booking.objects.create(
            allocation=alloc,
            date=self.today,
            timeslot=self.slot,
            is_wheelchair=True,
            status='draft'
        )

        alloc.refresh_from_db()
        booking.refresh_from_db()
        self.assertTrue(alloc.is_wheelchair)
        self.assertTrue(booking.is_wheelchair)


@pytest.mark.django_db(transaction=True)
class TestWheelchairRoomAllocationQAScenarios(TestCase):
    """
    End-to-end QA scenarios for Wheelchair Accessible Room Allocation:
    1. Accessible room allocation.
    2. Restriction on non-accessible rooms (including pre-populated non-accessible room rejection).
    3. Allocation when multiple accessible rooms are available.
    4. Allocation when all accessible rooms are occupied -> unallocated with appropriate reason.
    5. Wheelchair patient allocation across multiple time slots without booking conflicts.
    6. Cancel wheelchair-accessible room treatment at 06:30 AM while other accessible rooms are full
       -> newly added wheelchair patient allocates into freed room AND rescheduling shows 06:30 AM
       as available and schedules cleanly.
    """

    def setUp(self):
        from django.test import RequestFactory
        from masters.models import TherapyMaster, TherapistMaster, TherapistGrade
        from Patient.models import Therapist as PatientTherapist

        self.rf = RequestFactory()
        self.user, _ = User.objects.get_or_create(
            username="wc_qa_superadmin",
            defaults={"is_superuser": True, "is_staff": True, "role": "super_admin"},
        )
        self.user.role = "super_admin"
        self.user.is_superuser = True
        self.user.save()
        self.user.has_module_access = lambda mod: True

        self.target_date = datetime.date(2099, 12, 18)

        # Reset wheelchair flags so accessible room pool is strictly controlled
        TreatmentRoom.objects.filter(is_wheelchair_accessible=True).update(is_wheelchair_accessible=False)

        # Slots: 06:30 AM (matching production is_vamanam_slot=True), 08:30 AM, 10:00 AM, 02:30 PM
        def _mk_slot(slot_number, t, name, *, is_vam=False):
            s, _ = SlotMaster.objects.get_or_create(
                slot_number=slot_number,
                defaults={"slot_time": t, "slot_name": name, "is_active": True, "is_vamanam_slot": is_vam},
            )
            s.slot_time = t
            s.slot_name = name
            s.is_active = True
            s.is_vamanam_slot = is_vam
            s.save()
            return s

        self.slot_0630 = _mk_slot(601, datetime.time(6, 30), "06:30 AM", is_vam=True)
        self.slot_0830 = _mk_slot(602, datetime.time(8, 30), "08:30 AM", is_vam=False)
        self.slot_1000 = _mk_slot(603, datetime.time(10, 0), "10:00 AM", is_vam=False)
        self.slot_1430 = _mk_slot(604, datetime.time(14, 30), "02:30 PM", is_vam=False)

        def _mk_room(room_no, *, wc=False, active=True):
            rn, _ = RoomName.objects.get_or_create(name=f"Room {room_no}", defaults={"is_active": True})
            r, _ = TreatmentRoom.objects.get_or_create(
                room_no=room_no,
                defaults={
                    "room_name": rn,
                    "floor": "G",
                    "is_active": active,
                    "is_wheelchair_accessible": wc,
                },
            )
            r.is_wheelchair_accessible = wc
            r.is_active = active
            r.save()
            return r

        # Non-accessible rooms (DS-1 maps to TR-1; TR-3 and '19' are also non-accessible)
        self.room_19 = _mk_room("19", wc=False)
        self.tr1 = _mk_room("TR-1", wc=False)
        self.tr3 = _mk_room("TR-3", wc=False)

        # Wheelchair-accessible rooms (start with TR-2 and TR-4 active)
        self.tr2 = _mk_room("TR-2", wc=True)
        self.tr4 = _mk_room("TR-4", wc=True)

        # 6 active Male Senior therapists
        self.grade_sr, _ = TherapistGrade.objects.get_or_create(
            name="Senior Therapist",
            defaults={"display_order": 2, "is_active": True},
        )
        self.therapists = []
        self.patient_therapists = []
        for idx in range(1, 7):
            t = TherapistMaster.objects.create(
                therapist_code=f"TH_WCQA_M{idx}",
                therapist_name=f"WC QA Therapist {idx}",
                therapist_gender="Male",
                therapist_grade=self.grade_sr,
                employee_code=f"EMP_WCQA_M{idx}",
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

        # Regular Medium IP therapy (allowed in 06:30, 08:30, 10:00, 14:30)
        self.therapy = TherapyMaster.objects.create(
            therapy_code="THEB_WCQA_01",
            therapy_name="WCQA Abhyangam",
            therapy_category="Medium",
            therapy_duration="45 mins",
            bathing_required="No",
            treatment_room_required="Yes",
            cost_of_therapy=1000,
            patient_type="IP",
            no_of_senior_therapist=1,
            total_no_of_therapist=1,
            is_active=True,
        )

        # 6 IP wheelchair patients staying in DS-1 (mapped to non-accessible TR-1)
        self.patients = [
            PatientSnapshot.objects.create(
                pat_reg_no=f"76000{idx}",
                pat_name=f"WC QA Patient {idx}",
                pat_sex="Male",
                pat_age="45",
                pat_room_no="DS-1",
                is_wheelchair=True,
            )
            for idx in range(1, 7)
        ]

    def _create_draft_wc(self, patient_idx, slot, *, room=None):
        alloc = TherapyAllocation.objects.create(
            patient=self.patients[patient_idx],
            therapy_code=self.therapy.therapy_code,
            therapy_name=self.therapy.therapy_name,
            from_date=self.target_date,
            to_date=self.target_date,
            days=1,
            timeslot=slot,
            room=room,
            is_wheelchair=True,
            status="draft",
        )
        bk = Booking.objects.create(
            allocation=alloc,
            date=self.target_date,
            timeslot=slot,
            room=room,
            is_wheelchair=True,
            status="draft",
            snapshot_therapy_name=self.therapy.therapy_name,
        )
        return alloc, bk

    def _create_scheduled_wc(self, patient_idx, room, slot):
        from Patient.models import TherapistBooking
        from Sheduling.models import BookingAssignment

        alloc = TherapyAllocation.objects.create(
            patient=self.patients[patient_idx],
            therapy_code=self.therapy.therapy_code,
            therapy_name=self.therapy.therapy_name,
            from_date=self.target_date,
            to_date=self.target_date,
            days=1,
            timeslot=slot,
            room=room,
            is_wheelchair=True,
            status="allocated",
        )
        bk = Booking.objects.create(
            allocation=alloc,
            date=self.target_date,
            timeslot=slot,
            room=room,
            is_wheelchair=True,
            status="scheduled",
            snapshot_therapy_name=self.therapy.therapy_name,
        )
        RoomBooking.objects.create(
            room=room,
            date=self.target_date,
            time_slot=slot,
            therapy_name=self.therapy.therapy_name,
            patient_id=self.patients[patient_idx].id,
            visit=bk,
            therapy=alloc,
            status="BOOKED",
        )
        TherapistBooking.objects.create(
            therapist=self.therapists[patient_idx],
            date=self.target_date,
            time_slot=slot,
            therapy_name=self.therapy.therapy_name,
            patient_id=self.patients[patient_idx].id,
            visit=alloc,
            therapy=self.therapy,
            status="BOOKED",
        )
        BookingAssignment.objects.create(
            booking=bk,
            therapist=self.patient_therapists[patient_idx],
            booking_date=self.target_date,
            booking_timeslot=slot,
            role="Senior Therapist",
            assigned_for="booking",
            status="assigned",
        )
        return alloc, bk

    # ------------------------------------------------------------------
    # Scenario 1: Verify accessible room allocation
    # ------------------------------------------------------------------
    def test_wc_1_accessible_room_allocation_end_to_end(self):
        """Scenario 1: Wheelchair patient is allocated an accessible room end-to-end."""
        from unittest.mock import patch
        from final_allocation import expand_therapies_for_visit
        from Sheduling.models import BookingAssignment

        alloc, bk = self._create_draft_wc(0, self.slot_0830)
        with patch("final_allocation.is_patient_active", return_value=True):
            tasks = expand_therapies_for_visit(alloc.id, self.target_date.isoformat(), create_bookings=True)

        self.assertEqual(len(tasks), 1)
        self.assertEqual(tasks[0]["status"], "BOOKED", f"Wheelchair allocation failed: {tasks[0]}")
        bk.refresh_from_db()
        self.assertEqual(bk.status, "scheduled")
        self.assertIsNotNone(bk.room)
        self.assertTrue(bk.room.is_wheelchair_accessible)
        self.assertIn(bk.room.room_no, {"TR-2", "TR-4"})
        self.assertEqual(BookingAssignment.objects.filter(booking=bk, status="assigned").count(), 1)
        self.assertTrue(
            RoomBooking.objects.filter(room=bk.room, date=self.target_date, time_slot=self.slot_0830, visit=bk, status="BOOKED").exists()
        )

    # ------------------------------------------------------------------
    # Scenario 2: Verify restriction on non-accessible rooms
    # ------------------------------------------------------------------
    def test_wc_2_restriction_on_non_accessible_rooms_end_to_end(self):
        """
        Scenario 2:
        - Part A: Pre-populated non-accessible room (TR-1) on a wheelchair booking is rejected
          and replaced with an accessible room.
        - Part B: When NO accessible rooms exist (only TR-1, TR-3, '19' are free), wheelchair
          patient is NEVER allocated a non-accessible room.
        """
        from unittest.mock import patch
        from final_allocation import expand_therapies_for_visit

        # Part A: Draft wheelchair booking pre-populated with non-accessible TR-1
        alloc1, bk1 = self._create_draft_wc(0, self.slot_0830, room=self.tr1)
        with patch("final_allocation.is_patient_active", return_value=True):
            tasks1 = expand_therapies_for_visit(alloc1.id, self.target_date.isoformat(), create_bookings=True)

        self.assertEqual(tasks1[0]["status"], "BOOKED")
        bk1.refresh_from_db()
        self.assertTrue(bk1.room.is_wheelchair_accessible)
        self.assertNotIn(bk1.room.room_no, {"TR-1", "TR-3", "19"})

        # Part B: Disable all accessible rooms -> only TR-1, TR-3, '19' remain active
        self.tr2.is_wheelchair_accessible = False
        self.tr2.save(update_fields=["is_wheelchair_accessible"])
        self.tr4.is_wheelchair_accessible = False
        self.tr4.save(update_fields=["is_wheelchair_accessible"])

        alloc2, bk2 = self._create_draft_wc(1, self.slot_1000, room=None)
        with patch("final_allocation.is_patient_active", return_value=True):
            tasks2 = expand_therapies_for_visit(alloc2.id, self.target_date.isoformat(), create_bookings=True)

        self.assertEqual(tasks2[0]["status"], "FAILED")
        self.assertIsNone(tasks2[0]["room_no"])
        bk2.refresh_from_db()
        self.assertEqual(bk2.status, "failed")
        self.assertIsNone(bk2.room)
        self.assertFalse(RoomBooking.objects.filter(visit=bk2, status="BOOKED").exists())

        # Part C: Even if pre-populated with non-accessible TR-1 when no accessible room exists -> MUST fail
        alloc3, bk3 = self._create_draft_wc(2, self.slot_1000, room=self.tr1)
        with patch("final_allocation.is_patient_active", return_value=True):
            tasks3 = expand_therapies_for_visit(alloc3.id, self.target_date.isoformat(), create_bookings=True)

        self.assertEqual(tasks3[0]["status"], "FAILED")
        self.assertIsNone(tasks3[0]["room_no"])
        bk3.refresh_from_db()
        self.assertEqual(bk3.status, "failed")
        self.assertFalse(RoomBooking.objects.filter(visit=bk3, status="BOOKED").exists())

    # ------------------------------------------------------------------
    # Scenario 3: Verify allocation when multiple accessible rooms are available
    # ------------------------------------------------------------------
    def test_wc_3_multiple_accessible_rooms_available(self):
        """Scenario 3: With TR-2, TR-4, TR-6 all accessible & available, each wheelchair patient gets an eligible accessible room."""
        from unittest.mock import patch
        from final_allocation import bulk_allocate_for_date

        rn6, _ = RoomName.objects.get_or_create(name="Room TR-6", defaults={"is_active": True})
        tr6, _ = TreatmentRoom.objects.get_or_create(
            room_no="TR-6",
            defaults={"room_name": rn6, "floor": "G", "is_active": True, "is_wheelchair_accessible": True},
        )
        tr6.is_wheelchair_accessible = True
        tr6.is_active = True
        tr6.save()

        self.assertEqual(set(get_wheelchair_accessible_rooms()), {"TR-2", "TR-4", "TR-6"})

        bks = [self._create_draft_wc(idx, self.slot_0830)[1] for idx in range(3)]
        with patch("final_allocation.is_patient_active", return_value=True):
            res = bulk_allocate_for_date(self.target_date.isoformat())

        self.assertTrue(res.get("success"))
        assigned_rooms = []
        for bk in bks:
            bk.refresh_from_db()
            self.assertEqual(bk.status, "scheduled", f"Booking failed: {bk.failure_reason}")
            self.assertIsNotNone(bk.room)
            self.assertTrue(bk.room.is_wheelchair_accessible)
            assigned_rooms.append(bk.room.room_no)

        self.assertEqual(set(assigned_rooms), {"TR-2", "TR-4", "TR-6"})

    # ------------------------------------------------------------------
    # Scenario 4: Verify allocation when all accessible rooms are occupied
    # ------------------------------------------------------------------
    def test_wc_4_all_accessible_rooms_occupied_unallocated_with_reason(self):
        """Scenario 4: When all accessible rooms (TR-2, TR-4) are occupied, 3rd wheelchair patient fails with appropriate reason."""
        from unittest.mock import patch
        from final_allocation import expand_therapies_for_visit

        self._create_scheduled_wc(0, self.tr2, self.slot_0830)
        self._create_scheduled_wc(1, self.tr4, self.slot_0830)

        alloc3, bk3 = self._create_draft_wc(2, self.slot_0830)
        with patch("final_allocation.is_patient_active", return_value=True):
            tasks = expand_therapies_for_visit(alloc3.id, self.target_date.isoformat(), create_bookings=True)

        self.assertEqual(len(tasks), 1)
        self.assertEqual(tasks[0]["status"], "FAILED")
        self.assertIsNone(tasks[0]["room_no"])
        self.assertIn("no_room_available", tasks[0]["reason"])
        self.assertIn("wheelchair", tasks[0]["reason"].lower())

        bk3.refresh_from_db()
        self.assertEqual(bk3.status, "failed")
        self.assertIsNone(bk3.room)
        self.assertIn("wheelchair", bk3.failure_reason.lower())
        self.assertFalse(RoomBooking.objects.filter(visit=bk3, status="BOOKED").exists())

    # ------------------------------------------------------------------
    # Scenario 5: Verify wheelchair patient allocation across multiple time slots
    # ------------------------------------------------------------------
    def test_wc_5_wheelchair_patient_allocation_across_multiple_time_slots(self):
        """Scenario 5: Same wheelchair patient scheduled across 4 time slots receives accessible rooms with zero booking conflicts."""
        from unittest.mock import patch
        from final_allocation import bulk_allocate_for_date

        slots = [self.slot_0630, self.slot_0830, self.slot_1000, self.slot_1430]
        bks = [self._create_draft_wc(0, s)[1] for s in slots]

        with patch("final_allocation.is_patient_active", return_value=True):
            res = bulk_allocate_for_date(self.target_date.isoformat())

        self.assertTrue(res.get("success"))
        for slot, bk in zip(slots, bks):
            bk.refresh_from_db()
            self.assertEqual(bk.status, "scheduled", f"Slot {slot.slot_name} failed: {bk.failure_reason}")
            self.assertEqual(bk.timeslot_id, slot.id)
            self.assertIsNotNone(bk.room)
            self.assertTrue(bk.room.is_wheelchair_accessible)
            # Exactly one active RoomBooking for this room & slot
            self.assertEqual(
                RoomBooking.objects.filter(room=bk.room, date=self.target_date, time_slot=slot, status="BOOKED").count(),
                1,
            )

    # ------------------------------------------------------------------
    # Scenario 6: Cancel wheelchair treatment at 06:30 AM while other accessible
    # rooms are full -> allocate new patient AND verify 06:30 AM in rescheduling
    # ------------------------------------------------------------------
    def test_wc_6_cancel_wheelchair_at_0630_and_allocate_or_reschedule_new_patient(self):
        """
        Scenario 6:
        - Both accessible rooms (TR-2, TR-4) are occupied at 06:30 AM (with FinalScheduleRun active).
        - Part A: Cancel Patient 1's wheelchair treatment in TR-2 at 06:30 AM via therapy_entry
          (?action=cancel_therapy), then allocate a new wheelchair patient (Patient 3) at 06:30 AM
          via Add Therapy (action=allocate) while TR-4 is still occupied -> must allocate TR-2.
        - Part B: With TR-2 & TR-4 full at 06:30 AM, Patient 4 fails at 06:30 AM. Cancel Patient 2
          (TR-4) at 06:30 AM -> reschedule_options_api MUST show 06:30 AM (TR-4) as available and
          reschedule_therapy_api MUST schedule Patient 4 into 06:30 AM (TR-4) with therapist assigned.
        """
        import json
        from unittest.mock import patch
        from Patient.models import TherapistBooking
        from Sheduling.models import BookingAssignment, FinalScheduleRun
        from Sheduling.views import therapy_entry, reschedule_options_api, reschedule_therapy_api

        FinalScheduleRun.objects.create(run_date=self.target_date, status="success")

        # Occupy both accessible rooms at 06:30 AM
        alloc1, bk1 = self._create_scheduled_wc(0, self.tr2, self.slot_0630)
        alloc2, bk2 = self._create_scheduled_wc(1, self.tr4, self.slot_0630)

        # Part A: Cancel Patient 1 (TR-2) at 06:30 AM via therapy_entry
        cancel1_req = self.rf.post(
            "/sheduling/therapy-entry/?action=cancel_therapy",
            data=json.dumps({
                "allocation_id": alloc1.id,
                "cancel_from": self.target_date.isoformat(),
                "cancel_to": self.target_date.isoformat(),
                "reason": "QA Wheelchair cancel 06:30 TR-2",
            }),
            content_type="application/json",
        )
        cancel1_req.user = self.user
        self.assertEqual(therapy_entry(cancel1_req).status_code, 200)

        # Add a new wheelchair patient (Patient 3) at 06:30 AM via Add Therapy (action=allocate)
        add_p3_req = self.rf.post(
            "/sheduling/therapy-entry/",
            data=json.dumps({
                "action": "allocate",
                "patient_reg_no": self.patients[2].pat_reg_no,
                "patient_name": self.patients[2].pat_name,
                "patient_sex": self.patients[2].pat_sex,
                "patient_age": self.patients[2].pat_age,
                "patient_room_no": self.patients[2].pat_room_no,
                "therapy_code": self.therapy.therapy_code,
                "therapy_name": self.therapy.therapy_name,
                "from_date": self.target_date.isoformat(),
                "to_date": self.target_date.isoformat(),
                "timeslot": "06:30",
                "is_wheelchair": True,
            }),
            content_type="application/json",
        )
        add_p3_req.user = self.user
        with patch("final_allocation.is_patient_active", return_value=True):
            add_p3_resp = therapy_entry(add_p3_req)

        self.assertEqual(add_p3_resp.status_code, 201, f"Add therapy failed: {add_p3_resp.content}")
        add_p3_data = json.loads(add_p3_resp.content)
        p3_bk = Booking.objects.get(allocation_id=add_p3_data["allocation_id"], date=self.target_date)
        self.assertEqual(
            p3_bk.status,
            "scheduled",
            f"New wheelchair patient failed at freed 06:30 AM slot: reason={p3_bk.failure_reason}",
        )
        self.assertIsNotNone(p3_bk.room)
        self.assertEqual(p3_bk.room.room_no, "TR-2")
        self.assertTrue(p3_bk.room.is_wheelchair_accessible)
        self.assertEqual(BookingAssignment.objects.filter(booking=p3_bk, status="assigned").count(), 1)

        # Part B: Both TR-2 (Patient 3) & TR-4 (Patient 2) are now filled at 06:30 AM.
        # Patient 4 failed at 06:30 AM -> cancel Patient 2 (TR-4) -> 06:30 AM must show in rescheduling!
        alloc4 = TherapyAllocation.objects.create(
            patient=self.patients[3],
            therapy_code=self.therapy.therapy_code,
            therapy_name=self.therapy.therapy_name,
            from_date=self.target_date,
            to_date=self.target_date,
            days=1,
            timeslot=self.slot_0630,
            room=None,
            is_wheelchair=True,
            status="failed",
        )
        bk4 = Booking.objects.create(
            allocation=alloc4,
            date=self.target_date,
            timeslot=self.slot_0630,
            room=None,
            is_wheelchair=True,
            status="failed",
            failure_reason="no_room_available: No wheelchair accessible treatment room available",
            snapshot_therapy_name=self.therapy.therapy_name,
        )

        cancel2_req = self.rf.post(
            "/sheduling/therapy-entry/?action=cancel_therapy",
            data=json.dumps({
                "allocation_id": alloc2.id,
                "cancel_from": self.target_date.isoformat(),
                "cancel_to": self.target_date.isoformat(),
                "reason": "QA Wheelchair cancel 06:30 TR-4",
            }),
            content_type="application/json",
        )
        cancel2_req.user = self.user
        self.assertEqual(therapy_entry(cancel2_req).status_code, 200)

        # reschedule_options_api MUST show 06:30 AM with TR-4 available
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
            f"06:30 AM missing from reschedule available_slots after cancelling TR-4: {opt_data.get('available_slots')}",
        )
        self.assertEqual(slot_map[self.slot_0630.id]["room_no"], "TR-4")

        # Execute reschedule into freed 06:30 AM slot -> TR-4 + therapist must be assigned
        resched_req = self.rf.post(
            "/sheduling/scheduling/api/reschedule-therapy/",
            data=json.dumps({
                "allocation_id": alloc4.id,
                "date": self.target_date.isoformat(),
                "target_slot_id": self.slot_0630.id,
            }),
            content_type="application/json",
        )
        resched_req.user = self.user
        with patch("final_allocation.is_patient_active", return_value=True), \
             patch("reshedule.is_patient_active", return_value=True):
            resched_resp = reschedule_therapy_api(resched_req)
        self.assertEqual(resched_resp.status_code, 200)
        resched_data = json.loads(resched_resp.content)
        self.assertTrue(resched_data.get("success"), f"Wheelchair 06:30 reschedule failed: {resched_data}")

        bk4.refresh_from_db()
        self.assertEqual(bk4.status, "scheduled")
        self.assertEqual(bk4.timeslot_id, self.slot_0630.id)
        self.assertIsNotNone(bk4.room)
        self.assertEqual(bk4.room.room_no, "TR-4")
        self.assertTrue(bk4.room.is_wheelchair_accessible)
        self.assertEqual(BookingAssignment.objects.filter(booking=bk4, status="assigned").count(), 1)
        self.assertEqual(
            TherapistBooking.objects.filter(visit=alloc4, date=self.target_date, time_slot=self.slot_0630, status="BOOKED").count(),
            1,
        )

