import json
from datetime import date, time, timedelta
from unittest.mock import patch
from django.test import TestCase, Client
from django.contrib.auth import get_user_model
from django.utils import timezone

from masters.models import (
    SlotMaster,
    TherapistMaster,
    TherapistGrade,
    TherapistLeaveMaster,
    EmergencyLeave,
    TherapyMaster
)
from Patient.models import TreatmentRoom, RoomName, RoomBooking, TherapistBooking, Therapist
from Sheduling.models import (
    PatientSnapshot,
    TherapyAllocation,
    Booking,
    BookingAssignment,
    SchedulingAuditLog
)

User = get_user_model()


class TestPatientEmergencyFeverReschedule(TestCase):
    def setUp(self):
        from authentication.models import Module
        Module.objects.get_or_create(name="therapy_scheduling", defaults={"display_name": "Therapy Scheduling", "is_active": True})
        self.client = Client()
        self.user = User.objects.create_user(username="test_scheduler", password="password123", role="super_admin")
        self.client.force_login(self.user)

        self.patient = PatientSnapshot.objects.create(
            pat_reg_no="IP-FEVER-001",
            pat_name="Fever Patient A",
            pat_sex="Male",
            pat_age="45",
            pat_room_no="DS-1"
        )

        # Therapist Grades
        self.grade_senior, _ = TherapistGrade.objects.get_or_create(name="Senior Therapist")
        self.grade_junior, _ = TherapistGrade.objects.get_or_create(name="Junior Therapist")

        # Treatment Rooms
        self.room_name1, _ = RoomName.objects.get_or_create(name="Treatment Room 1")
        self.room1, _ = TreatmentRoom.objects.get_or_create(
            room_no="TR-1",
            defaults={"room_name": self.room_name1, "is_active": True}
        )
        if not self.room1.is_active:
            self.room1.is_active = True
            self.room1.save()

        self.room_name2, _ = RoomName.objects.get_or_create(name="Treatment Room 2")
        self.room2, _ = TreatmentRoom.objects.get_or_create(
            room_no="TR-2",
            defaults={"room_name": self.room_name2, "is_active": True}
        )
        if not self.room2.is_active:
            self.room2.is_active = True
            self.room2.save()

        # Slots: Morning and Afternoon
        # Slot 1: 08:30 (Morning)
        self.morning_slot, _ = SlotMaster.objects.get_or_create(
            slot_number=2,
            defaults={"slot_time": time(8, 30), "is_active": True}
        )
        if self.morning_slot.slot_time != time(8, 30):
            self.morning_slot.slot_time = time(8, 30)
            self.morning_slot.save()

        # Slot 5: 14:30 (Afternoon 1)
        self.afternoon_slot1, _ = SlotMaster.objects.get_or_create(
            slot_number=5,
            defaults={"slot_time": time(14, 30), "is_active": True}
        )
        if self.afternoon_slot1.slot_time != time(14, 30):
            self.afternoon_slot1.slot_time = time(14, 30)
            self.afternoon_slot1.save()

        # Slot 6: 16:00 (Afternoon 2)
        self.afternoon_slot2, _ = SlotMaster.objects.get_or_create(
            slot_number=6,
            defaults={"slot_time": time(16, 0), "is_active": True}
        )
        if self.afternoon_slot2.slot_time != time(16, 0):
            self.afternoon_slot2.slot_time = time(16, 0)
            self.afternoon_slot2.save()

        # Therapy Master
        self.therapy, _ = TherapyMaster.objects.get_or_create(
            therapy_code="TH-FEVER-TEST",
            defaults={
                "therapy_name": "Fever Recovery Treatment",
                "total_no_of_therapist": 2,
                "no_of_junior_therapist": 2,
                "treatment_room_required": "Yes",
                "bathing_required": "No"
            }
        )

        # Therapists
        self.t1 = self._create_therapist("T-FEV-1", "Therapist One", self.grade_junior)
        self.t2 = self._create_therapist("T-FEV-2", "Therapist Two", self.grade_junior)
        self.t3 = self._create_therapist("T-FEV-3", "Therapist Three", self.grade_junior)

    def _create_therapist(self, code, name, grade):
        tm, _ = TherapistMaster.objects.get_or_create(
            therapist_code=code,
            defaults={
                "therapist_name": name,
                "therapist_grade": grade,
                "therapist_gender": "Male",
                "is_active": True,
                "is_helping_therapist": False,
                "is_bathing_therapist": True
            }
        )
        Therapist.objects.get_or_create(
            therapist_code=code,
            defaults={"therapist_name": name, "therapist_grade": grade.name}
        )
        return tm

    def test_workflow_filter_morning_treatments(self):
        """
        Step 1: Verify patient_emergency_filter_treatments_api correctly lists scheduled morning treatments
        and flags morning vs afternoon session.
        """
        target_date = date.today() + timedelta(days=1)
        alloc = TherapyAllocation.objects.create(
            patient=self.patient,
            therapy_code="TH-FEVER-TEST",
            therapy_name="Fever Recovery Treatment",
            timeslot=self.morning_slot,
            room=self.room1,
            from_date=target_date,
            to_date=target_date,
            days=1,
            status="scheduled"
        )
        b_morning = Booking.objects.create(
            allocation=alloc,
            date=target_date,
            timeslot=self.morning_slot,
            room=self.room1,
            status="scheduled"
        )
        # Assign t1 and t2
        pt1 = Therapist.objects.get(therapist_code=self.t1.therapist_code)
        pt2 = Therapist.objects.get(therapist_code=self.t2.therapist_code)
        BookingAssignment.objects.create(
            booking=b_morning,
            therapist=pt1,
            booking_date=target_date,
            booking_timeslot=self.morning_slot,
            status="assigned"
        )
        BookingAssignment.objects.create(
            booking=b_morning,
            therapist=pt2,
            booking_date=target_date,
            booking_timeslot=self.morning_slot,
            status="assigned"
        )

        resp = self.client.get(f"/sheduling/scheduling/api/patient-emergency-filter-treatments/?date={target_date.isoformat()}&only_morning=true")
        self.assertEqual(resp.status_code, 200)
        data = resp.json()
        self.assertTrue(data.get("success"))
        treatments = data.get("treatments", [])
        self.assertEqual(len(treatments), 1)
        t_data = treatments[0]
        self.assertEqual(t_data["booking_id"], b_morning.id)
        self.assertTrue(t_data["is_morning"])
        self.assertEqual(t_data["session_name"], "Morning")
        self.assertEqual(len(t_data["therapists"]), 2)

    def test_workflow_afternoon_session_can_reschedule_to_remaining_slots(self):
        """
        Step 2: Afternoon treatments can also be rescheduled to any remaining slot
        (both morning and remaining afternoon slots), excluding their current slot.
        """
        target_date = date.today() + timedelta(days=2)
        alloc = TherapyAllocation.objects.create(
            patient=self.patient,
            therapy_code="TH-FEVER-TEST",
            therapy_name="Fever Recovery Treatment",
            timeslot=self.afternoon_slot1,
            room=self.room1,
            from_date=target_date,
            to_date=target_date,
            days=1,
            status="scheduled"
        )
        b_afternoon = Booking.objects.create(
            allocation=alloc,
            date=target_date,
            timeslot=self.afternoon_slot1,
            room=self.room1,
            status="scheduled"
        )
        pt1 = Therapist.objects.get(therapist_code=self.t1.therapist_code)
        pt2 = Therapist.objects.get(therapist_code=self.t2.therapist_code)
        BookingAssignment.objects.create(
            booking=b_afternoon, therapist=pt1, booking_date=target_date, booking_timeslot=self.afternoon_slot1, status="assigned"
        )
        BookingAssignment.objects.create(
            booking=b_afternoon, therapist=pt2, booking_date=target_date, booking_timeslot=self.afternoon_slot1, status="assigned"
        )

        # Filter API includes afternoon bookings by default
        filter_resp = self.client.get(
            f"/sheduling/scheduling/api/patient-emergency-filter-treatments/?date={target_date.isoformat()}"
        )
        self.assertEqual(filter_resp.status_code, 200)
        self.assertEqual([t["booking_id"] for t in filter_resp.json()["treatments"]], [b_afternoon.id])

        resp = self.client.get(f"/sheduling/scheduling/api/patient-emergency-afternoon-slots/?booking_id={b_afternoon.id}")
        self.assertEqual(resp.status_code, 200)
        data = resp.json()
        self.assertTrue(data.get("success"))
        returned_ids = {s["slot_id"] for s in data.get("afternoon_slots", [])}
        self.assertNotIn(self.afternoon_slot1.id, returned_ids)
        self.assertIn(self.morning_slot.id, returned_ids)
        self.assertIn(self.afternoon_slot2.id, returned_ids)

        # Can confirm reschedule from afternoon (14:30) to morning (08:30)
        confirm_resp = self.client.post(
            "/sheduling/scheduling/api/patient-emergency-confirm-reschedule/",
            data=json.dumps({
                "booking_id": b_afternoon.id,
                "target_slot_id": self.morning_slot.id,
                "target_room_id": self.room1.pk,
                "reason": "Moved from afternoon to morning",
            }),
            content_type="application/json",
        )
        self.assertEqual(confirm_resp.status_code, 200)
        b_afternoon.refresh_from_db()
        self.assertEqual(b_afternoon.timeslot_id, self.morning_slot.id)

    def test_workflow_maximum_therapist_match_indicator(self):
        """
        Steps 3, 4, 5:
        Evaluate afternoon slots.
        In afternoon_slot1 (14:30), both T1 and T2 are free -> Match: 2/2 original therapists (Maximum match).
        In afternoon_slot2 (16:00), T2 is booked on another patient -> Match: 1/2 original therapists.
        Verify afternoon_slot1 is marked is_max_match=True!
        """
        target_date = date.today() + timedelta(days=3)
        alloc = TherapyAllocation.objects.create(
            patient=self.patient,
            therapy_code="TH-FEVER-TEST",
            therapy_name="Fever Recovery Treatment",
            timeslot=self.morning_slot,
            room=self.room1,
            from_date=target_date,
            to_date=target_date,
            days=1,
            status="scheduled"
        )
        b_morning = Booking.objects.create(
            allocation=alloc,
            date=target_date,
            timeslot=self.morning_slot,
            room=self.room1,
            status="scheduled"
        )
        pt1 = Therapist.objects.get(therapist_code=self.t1.therapist_code)
        pt2 = Therapist.objects.get(therapist_code=self.t2.therapist_code)
        BookingAssignment.objects.create(booking=b_morning, therapist=pt1, booking_date=target_date, booking_timeslot=self.morning_slot, status="assigned")
        BookingAssignment.objects.create(booking=b_morning, therapist=pt2, booking_date=target_date, booking_timeslot=self.morning_slot, status="assigned")
        TherapistBooking.objects.create(therapist=self.t1, date=target_date, time_slot=self.morning_slot, visit=alloc, status="BOOKED")
        TherapistBooking.objects.create(therapist=self.t2, date=target_date, time_slot=self.morning_slot, visit=alloc, status="BOOKED")

        # Book T2 at afternoon_slot2 (16:00) on a different allocation
        dummy_patient = PatientSnapshot.objects.create(pat_reg_no="IP-DUMMY-99", pat_name="Dummy Patient", pat_sex="Male")
        dummy_alloc = TherapyAllocation.objects.create(patient=dummy_patient, therapy_name="Other Therapy", status="scheduled", from_date=target_date, to_date=target_date, days=1)
        TherapistBooking.objects.create(
            therapist=self.t2,
            date=target_date,
            time_slot=self.afternoon_slot2,
            visit=dummy_alloc,
            status="BOOKED"
        )

        resp = self.client.get(f"/sheduling/scheduling/api/patient-emergency-afternoon-slots/?booking_id={b_morning.id}")
        self.assertEqual(resp.status_code, 200)
        data = resp.json()
        self.assertTrue(data.get("success"))

        afternoon_slots = data.get("afternoon_slots", [])
        slot1_info = next((s for s in afternoon_slots if s["slot_id"] == self.afternoon_slot1.id), None)
        slot2_info = next((s for s in afternoon_slots if s["slot_id"] == self.afternoon_slot2.id), None)

        self.assertIsNotNone(slot1_info)
        self.assertIsNotNone(slot2_info)

        # Slot 1 (14:30): both T1 and T2 available -> match_count = 2
        self.assertEqual(slot1_info["match_count"], 2)
        self.assertTrue(slot1_info["is_max_match"], "Slot 1 should be marked as maximum match")

        # Slot 2 (16:00): only T1 available -> match_count = 1
        self.assertEqual(slot2_info["match_count"], 1)
        self.assertFalse(slot2_info["is_max_match"], "Slot 2 should not be maximum match when Slot 1 has 2")

    def test_workflow_final_allocation_and_audit_log(self):
        """
        Step 6: Confirm patient emergency reschedule.
        Verify:
        - Timeslot updated to afternoon slot.
        - Previous morning assignments & therapist bookings deleted.
        - New assignments & therapist bookings created for afternoon slot.
        - Retained original therapists kept.
        - Audit log recorded with change_type='patient_emergency_reschedule'.
        """
        target_date = date.today() + timedelta(days=4)
        alloc = TherapyAllocation.objects.create(
            patient=self.patient,
            therapy_code="TH-FEVER-TEST",
            therapy_name="Fever Recovery Treatment",
            timeslot=self.morning_slot,
            room=self.room1,
            from_date=target_date,
            to_date=target_date,
            days=1,
            status="scheduled"
        )
        b_morning = Booking.objects.create(
            allocation=alloc,
            date=target_date,
            timeslot=self.morning_slot,
            room=self.room1,
            status="scheduled"
        )
        pt1 = Therapist.objects.get(therapist_code=self.t1.therapist_code)
        pt2 = Therapist.objects.get(therapist_code=self.t2.therapist_code)
        BookingAssignment.objects.create(booking=b_morning, therapist=pt1, booking_date=target_date, booking_timeslot=self.morning_slot, status="assigned")
        BookingAssignment.objects.create(booking=b_morning, therapist=pt2, booking_date=target_date, booking_timeslot=self.morning_slot, status="assigned")
        TherapistBooking.objects.create(therapist=self.t1, date=target_date, time_slot=self.morning_slot, visit=alloc, status="BOOKED")
        TherapistBooking.objects.create(therapist=self.t2, date=target_date, time_slot=self.morning_slot, visit=alloc, status="BOOKED")

        confirm_payload = {
            "booking_id": b_morning.id,
            "target_slot_id": self.afternoon_slot1.id,
            "target_room_id": self.room1.pk,
            "reason": "Patient had high fever at 08:00 AM; rescheduled to 02:30 PM"
        }

        resp = self.client.post(
            "/sheduling/scheduling/api/patient-emergency-confirm-reschedule/",
            data=json.dumps(confirm_payload),
            content_type="application/json"
        )
        self.assertEqual(resp.status_code, 200)
        data = resp.json()
        self.assertTrue(data.get("success"))

        b_morning.refresh_from_db()
        self.assertEqual(b_morning.timeslot, self.afternoon_slot1)
        self.assertEqual(b_morning.status, "scheduled")

        # Verify old morning TherapistBookings were removed
        old_tb = TherapistBooking.objects.filter(visit=alloc, date=target_date, time_slot=self.morning_slot)
        self.assertEqual(old_tb.count(), 0)

        # Verify new afternoon TherapistBookings exist
        new_tb = TherapistBooking.objects.filter(visit=alloc, date=target_date, time_slot=self.afternoon_slot1)
        self.assertEqual(new_tb.count(), 2)

        # Verify new assignments exist at afternoon slot
        new_asgns = BookingAssignment.objects.filter(booking=b_morning, booking_timeslot=self.afternoon_slot1)
        self.assertEqual(new_asgns.count(), 2)
        assigned_codes = {a.therapist.therapist_code for a in new_asgns}
        self.assertEqual(assigned_codes, {self.t1.therapist_code, self.t2.therapist_code})

        # Verify SchedulingAuditLog
        audit = SchedulingAuditLog.objects.filter(booking=b_morning, change_type="patient_emergency_reschedule").first()
        self.assertIsNotNone(audit)
        self.assertEqual(audit.patient_reg_no, self.patient.pat_reg_no)
        self.assertIn("8:30 AM", audit.time_slot_label)
        self.assertIn("2:30 PM", audit.time_slot_label)
        self.assertEqual(audit.reason, "Patient had high fever at 08:00 AM; rescheduled to 02:30 PM")
        self.assertEqual(audit.changed_by, self.user)

    def _seed_scheduled_morning_booking(self, target_date, room=None):
        """Seed a fully booked morning treatment (Booking + RoomBooking + TherapistBookings + Assignments)."""
        room = room or self.room1
        alloc = TherapyAllocation.objects.create(
            patient=self.patient,
            therapy_code=self.therapy.therapy_code,
            therapy_name=self.therapy.therapy_name,
            timeslot=self.morning_slot,
            room=room,
            from_date=target_date,
            to_date=target_date,
            days=1,
            status="scheduled",
            allocated_by=self.user,
        )
        booking = Booking.objects.create(
            allocation=alloc,
            date=target_date,
            timeslot=self.morning_slot,
            room=room,
            status="scheduled",
            snapshot_therapy_name=self.therapy.therapy_name,
        )
        RoomBooking.objects.create(
            room=room,
            date=target_date,
            time_slot=self.morning_slot,
            therapy_name=self.therapy.therapy_name,
            patient_id=self.patient.id,
            visit=booking,
            therapy=alloc,
            status="BOOKED",
        )
        pt1 = Therapist.objects.get(therapist_code=self.t1.therapist_code)
        pt2 = Therapist.objects.get(therapist_code=self.t2.therapist_code)
        BookingAssignment.objects.create(
            booking=booking,
            therapist=pt1,
            booking_date=target_date,
            booking_timeslot=self.morning_slot,
            status="assigned",
        )
        BookingAssignment.objects.create(
            booking=booking,
            therapist=pt2,
            booking_date=target_date,
            booking_timeslot=self.morning_slot,
            status="assigned",
        )
        TherapistBooking.objects.create(
            therapist=self.t1,
            date=target_date,
            time_slot=self.morning_slot,
            therapy_name=self.therapy.therapy_name,
            patient_id=self.patient.id,
            visit=alloc,
            status="BOOKED",
        )
        TherapistBooking.objects.create(
            therapist=self.t2,
            date=target_date,
            time_slot=self.morning_slot,
            therapy_name=self.therapy.therapy_name,
            patient_id=self.patient.id,
            visit=alloc,
            status="BOOKED",
        )
        return alloc, booking

    def test_scenario_1_reschedule_morning_treatment_to_afternoon_with_room_and_replacement(self):
        """
        Scenario 1: Reschedule a morning treatment (08:30) to an afternoon slot (16:00)
        when one original therapist is busy at 16:00 and room changes from TR-1 to TR-2.
        Verifies RoomBooking, TherapistBooking, BookingAssignment, and Booking are all
        moved cleanly from morning to afternoon with replacement therapist auto-assigned.
        """
        target_date = timezone.localdate() + timedelta(days=5)
        alloc, b_morning = self._seed_scheduled_morning_booking(target_date, room=self.room1)

        # Occupy T2 at afternoon_slot2 (16:00) so T1 is retained and T3 replaces T2
        other_pat = PatientSnapshot.objects.create(
            pat_reg_no="IP-FEVER-OTH1", pat_name="Other Afternoon Patient", pat_sex="Male"
        )
        other_alloc = TherapyAllocation.objects.create(
            patient=other_pat,
            therapy_name="Other Afternoon Therapy",
            status="scheduled",
            from_date=target_date,
            to_date=target_date,
            days=1,
        )
        TherapistBooking.objects.create(
            therapist=self.t2,
            date=target_date,
            time_slot=self.afternoon_slot2,
            visit=other_alloc,
            status="BOOKED",
        )

        resp = self.client.post(
            "/sheduling/scheduling/api/patient-emergency-confirm-reschedule/",
            data=json.dumps({
                "booking_id": b_morning.id,
                "target_slot_id": self.afternoon_slot2.id,
                "target_room_id": self.room2.pk,
                "reason": "Morning fever - moved to 4:00 PM afternoon slot",
            }),
            content_type="application/json",
        )
        self.assertEqual(resp.status_code, 200, resp.content.decode("utf-8", errors="replace"))
        payload = resp.json()
        self.assertTrue(payload["success"])
        self.assertEqual(payload["new_slot"], "4:00 PM")
        self.assertEqual(payload["room"], "TR-2")
        self.assertEqual(payload["retained_therapists_count"], 1)
        self.assertEqual(payload["replacement_therapists_count"], 1)

        b_morning.refresh_from_db()
        self.assertEqual(b_morning.timeslot_id, self.afternoon_slot2.id)
        self.assertEqual(b_morning.room_id, self.room2.pk)
        self.assertEqual(b_morning.status, "scheduled")

        # Old morning RoomBooking & TherapistBookings removed
        self.assertFalse(
            RoomBooking.objects.filter(visit=b_morning, date=target_date, time_slot=self.morning_slot).exists()
        )
        self.assertFalse(
            TherapistBooking.objects.filter(visit=alloc, date=target_date, time_slot=self.morning_slot).exists()
        )

        # New afternoon RoomBooking created in TR-2 at 16:00
        new_rb = RoomBooking.objects.filter(
            visit=b_morning, date=target_date, time_slot=self.afternoon_slot2, status="BOOKED"
        ).first()
        self.assertIsNotNone(new_rb)
        self.assertEqual(new_rb.room_id, self.room2.pk)

        # New afternoon assignments & TherapistBookings: T1 retained + T3 replacement
        new_asgns = BookingAssignment.objects.filter(
            booking=b_morning, booking_timeslot=self.afternoon_slot2, status="assigned"
        )
        self.assertEqual(
            {a.therapist.therapist_code for a in new_asgns},
            {self.t1.therapist_code, self.t3.therapist_code},
        )
        new_tbs = TherapistBooking.objects.filter(
            visit=alloc, date=target_date, time_slot=self.afternoon_slot2, status="BOOKED"
        )
        self.assertEqual(
            {tb.therapist.therapist_code for tb in new_tbs},
            {self.t1.therapist_code, self.t3.therapist_code},
        )

    def test_scenario_2_shows_available_slots_and_therapists_for_emergency_reschedule(self):
        """
        Scenario 2: Verify patient-emergency-afternoon-slots API displays available
        afternoon slots, room availability, original therapists, retained available
        therapists, unavailable therapist reasons, replacement therapist counts,
        and marks slots infeasible when therapist capacity is exhausted.
        """
        target_date = timezone.localdate() + timedelta(days=6)
        alloc, b_morning = self._seed_scheduled_morning_booking(target_date, room=self.room1)

        # Book T2 at 16:00 on another patient -> at 16:00, T1 retained + T3 available as replacement
        other_pat = PatientSnapshot.objects.create(
            pat_reg_no="IP-FEVER-OTH2", pat_name="Other Patient S2", pat_sex="Male"
        )
        other_alloc = TherapyAllocation.objects.create(
            patient=other_pat,
            therapy_name="Other Therapy S2",
            status="scheduled",
            from_date=target_date,
            to_date=target_date,
            days=1,
        )
        TherapistBooking.objects.create(
            therapist=self.t2,
            date=target_date,
            time_slot=self.afternoon_slot2,
            visit=other_alloc,
            status="BOOKED",
        )

        resp = self.client.get(
            f"/sheduling/scheduling/api/patient-emergency-afternoon-slots/?booking_id={b_morning.id}"
        )
        self.assertEqual(resp.status_code, 200)
        data = resp.json()
        self.assertTrue(data["success"])
        self.assertEqual(data["current_slot"]["label"], "8:30 AM")
        self.assertEqual(data["current_slot"]["room_no"], "TR-1")
        self.assertEqual(
            {t["code"] for t in data["original_therapists"]},
            {self.t1.therapist_code, self.t2.therapist_code},
        )

        afternoon_slots = data["afternoon_slots"]
        returned_slot_ids = {s["slot_id"] for s in afternoon_slots}
        self.assertNotIn(self.morning_slot.id, returned_slot_ids, "Morning slot must not be listed as afternoon option")
        self.assertIn(self.afternoon_slot1.id, returned_slot_ids)
        self.assertIn(self.afternoon_slot2.id, returned_slot_ids)

        slot_1430 = next(s for s in afternoon_slots if s["slot_id"] == self.afternoon_slot1.id)
        self.assertEqual(slot_1430["slot_time"], "2:30 PM")
        self.assertTrue(slot_1430["is_feasible"])
        self.assertTrue(slot_1430["room_available"])
        self.assertEqual(slot_1430["room_no"], "TR-1")
        self.assertEqual(slot_1430["match_count"], 2)
        self.assertEqual(slot_1430["total_required"], 2)
        self.assertEqual(slot_1430["shortage"], 0)
        self.assertTrue(slot_1430["is_max_match"])
        self.assertEqual(
            {t["code"] for t in slot_1430["retained_therapists"]},
            {self.t1.therapist_code, self.t2.therapist_code},
        )
        self.assertEqual(slot_1430["unavailable_orig_therapists"], [])

        slot_1600 = next(s for s in afternoon_slots if s["slot_id"] == self.afternoon_slot2.id)
        self.assertEqual(slot_1600["slot_time"], "4:00 PM")
        self.assertTrue(slot_1600["is_feasible"])
        self.assertTrue(slot_1600["room_available"])
        self.assertEqual(slot_1600["match_count"], 1)
        self.assertEqual(slot_1600["shortage"], 1)
        self.assertEqual(slot_1600["replacements_available_count"], 1)
        self.assertFalse(slot_1600["is_max_match"])
        self.assertEqual([t["code"] for t in slot_1600["retained_therapists"]], [self.t1.therapist_code])
        self.assertEqual(len(slot_1600["unavailable_orig_therapists"]), 1)
        self.assertEqual(slot_1600["unavailable_orig_therapists"][0]["code"], self.t2.therapist_code)
        self.assertIn("4:00 PM", slot_1600["unavailable_orig_therapists"][0]["reason"])

        # Now also book replacement therapist T3 at 16:00 -> 16:00 becomes infeasible
        TherapistBooking.objects.create(
            therapist=self.t3,
            date=target_date,
            time_slot=self.afternoon_slot2,
            visit=other_alloc,
            status="BOOKED",
        )
        resp2 = self.client.get(
            f"/sheduling/scheduling/api/patient-emergency-afternoon-slots/?booking_id={b_morning.id}"
        )
        self.assertEqual(resp2.status_code, 200)
        slots_after = resp2.json()["afternoon_slots"]
        slot_1430_after = next(s for s in slots_after if s["slot_id"] == self.afternoon_slot1.id)
        slot_1600_after = next(s for s in slots_after if s["slot_id"] == self.afternoon_slot2.id)
        self.assertTrue(slot_1430_after["is_feasible"])
        self.assertEqual(slot_1600_after["replacements_available_count"], 0)
        self.assertFalse(slot_1600_after["is_feasible"])

    def test_scenario_3_rescheduled_treatment_shows_in_scheduled_therapy_session(self):
        """
        Scenario 3: After emergency rescheduling a morning treatment (08:30) to
        afternoon (14:30), verify it appears in the Scheduled Therapies API
        (`/sheduling/scheduling/api/therapy-data/` for both status=scheduled and
        status=allocated) with the new afternoon timeslot, room, therapists, and
        is_rescheduled=True.
        """
        target_date = timezone.localdate() + timedelta(days=7)
        alloc, b_morning = self._seed_scheduled_morning_booking(target_date, room=self.room1)

        confirm_resp = self.client.post(
            "/sheduling/scheduling/api/patient-emergency-confirm-reschedule/",
            data=json.dumps({
                "booking_id": b_morning.id,
                "target_slot_id": self.afternoon_slot1.id,
                "target_room_id": self.room2.pk,
                "reason": "Fever emergency reschedule to afternoon",
            }),
            content_type="application/json",
        )
        self.assertEqual(confirm_resp.status_code, 200)
        self.assertTrue(confirm_resp.json()["success"])

        with patch("final_allocation.is_patient_active", return_value=True), \
             patch("allocation_engine.core.primitives.patient_utils.is_patient_active", return_value=True):
            for status_param in ("scheduled", "allocated"):
                resp = self.client.get(
                    f"/sheduling/scheduling/api/therapy-data/?date={target_date.isoformat()}&status={status_param}"
                )
                self.assertEqual(resp.status_code, 200, resp.content.decode("utf-8", errors="replace"))
                payload = resp.json()
                self.assertTrue(payload["success"])
                rows = [r for r in payload["data"] if r["booking_id"] == b_morning.id]
                self.assertEqual(
                    len(rows),
                    1,
                    f"Rescheduled booking must appear once in status={status_param} list, got {payload['data']}",
                )
                row = rows[0]
                self.assertEqual(row["timeslot"], "14:30")
                self.assertEqual(row["status"], "scheduled")
                self.assertEqual(row["booking_status"], "scheduled")
                self.assertTrue(row["is_rescheduled"])
                self.assertEqual(row["room_no"], "TR-2")
                therapist_codes = {t.get("code") for t in row["therapists"]}
                self.assertEqual(therapist_codes, {self.t1.therapist_code, self.t2.therapist_code})

    def test_scenario_4_therapy_change_log_and_audit_log_correctly_shown(self):
        """
        Scenario 4: After confirming a patient emergency reschedule (08:30 TR-1 ->
        14:30 TR-2), verify BOTH:
        1. Therapy Change Log API (`/sheduling/scheduling/api/therapy-change-log/`)
           correctly shows Slot / Time (08:30 AM -> 02:30 PM, changed=True) and
           Room (TR-1 -> TR-2, changed=True).
        2. Scheduling Audit Logs API (`/sheduling/scheduling/api/audit-logs-data/`)
           correctly returns the `patient_emergency_reschedule` log entry with full
           before/after state, reason, and user details.
        """
        target_date = timezone.localdate() + timedelta(days=8)
        alloc, b_morning = self._seed_scheduled_morning_booking(target_date, room=self.room1)
        reason_text = "Patient developed morning fever; shifted to 2:30 PM"

        confirm_resp = self.client.post(
            "/sheduling/scheduling/api/patient-emergency-confirm-reschedule/",
            data=json.dumps({
                "booking_id": b_morning.id,
                "target_slot_id": self.afternoon_slot1.id,
                "target_room_id": self.room2.pk,
                "reason": reason_text,
            }),
            content_type="application/json",
        )
        self.assertEqual(confirm_resp.status_code, 200)
        self.assertTrue(confirm_resp.json()["success"])

        # 1. Verify Therapy Change Log API
        cl_resp = self.client.get(
            "/sheduling/scheduling/api/therapy-change-log/",
            data={
                "allocation_id": str(alloc.id),
                "booking_id": str(b_morning.id),
                "date": target_date.isoformat(),
            },
        )
        self.assertEqual(cl_resp.status_code, 200, cl_resp.content.decode("utf-8", errors="replace"))
        cl_payload = cl_resp.json()
        self.assertEqual(cl_payload["allocation_id"], alloc.id)
        self.assertEqual(cl_payload["patient_reg_no"], self.patient.pat_reg_no)
        self.assertEqual(cl_payload["therapy_name"], self.therapy.therapy_name)
        self.assertEqual(len(cl_payload["change_log"]), 1)

        entry = cl_payload["change_log"][0]
        self.assertEqual(entry["booking_id"], b_morning.id)
        changes_by_field = {c["field"]: c for c in entry["changes"]}
        self.assertEqual(changes_by_field["Slot / Time"]["before"], "08:30 AM")
        self.assertEqual(changes_by_field["Slot / Time"]["after"], "02:30 PM")
        self.assertTrue(changes_by_field["Slot / Time"]["changed"])
        self.assertEqual(changes_by_field["Room"]["before"], "TR-1")
        self.assertEqual(changes_by_field["Room"]["after"], "TR-2")
        self.assertTrue(changes_by_field["Room"]["changed"])

        # 2. Verify Scheduling Audit Logs API (list + detail)
        audit_list_resp = self.client.get(
            "/sheduling/scheduling/api/audit-logs-data/",
            data={
                "date": target_date.isoformat(),
                "change_type": "patient_emergency_reschedule",
                "patient": self.patient.pat_reg_no,
            },
        )
        self.assertEqual(audit_list_resp.status_code, 200, audit_list_resp.content.decode("utf-8", errors="replace"))
        audit_list = audit_list_resp.json()
        self.assertTrue(audit_list["success"])
        self.assertEqual(audit_list["total_found"], 1)
        log_summary = audit_list["logs"][0]
        self.assertEqual(log_summary["change_type"], "patient_emergency_reschedule")
        self.assertEqual(log_summary["patient_reg_no"], self.patient.pat_reg_no)
        self.assertEqual(log_summary["room_number"], "TR-2")
        self.assertIn("8:30 AM", log_summary["time_slot_label"])
        self.assertIn("2:30 PM", log_summary["time_slot_label"])
        self.assertEqual(log_summary["reason"], reason_text)
        self.assertEqual(log_summary["changed_by_name"], self.user.username)

        # Fetch full detail record via log_id
        detail_resp = self.client.get(
            f"/sheduling/scheduling/api/audit-logs-data/?log_id={log_summary['id']}"
        )
        self.assertEqual(detail_resp.status_code, 200)
        detail = detail_resp.json()["log"]
        self.assertEqual(detail["before_state"]["slot"], "8:30 AM")
        self.assertEqual(detail["before_state"]["room"], "TR-1")
        self.assertEqual(len(detail["before_state"]["therapists"]), 2)
        self.assertEqual(detail["after_state"]["slot"], "2:30 PM")
        self.assertEqual(detail["after_state"]["room"], "TR-2")
        self.assertEqual(len(detail["after_state"]["therapists"]), 2)
        self.assertEqual(detail["after_state"]["retained_count"], 2)
        self.assertEqual(detail["after_state"]["replaced_count"], 0)

    def test_hard_treatment_excludes_530_and_1130_in_patient_emergency(self):
        """
        Rescheduling 06:30 AM shows ALL remaining sessions across morning and afternoon
        (08:30, 10:00, 11:30, 14:30, 16:00, 17:30) for non-Hard treatments (excluding 05:00/05:30),
        while for Hard treatments 11:30 AM and 5:30 PM (17:30) are excluded from shown slots
        and rejected on confirm.
        """
        slot_0500, _ = SlotMaster.objects.get_or_create(
            slot_number=8, defaults={"slot_time": time(5, 0), "slot_name": "Vamanam Slot (05:00 AM)", "is_active": True}
        )
        slot_0500.slot_time = time(5, 0)
        slot_0500.slot_name = "Vamanam Slot (05:00 AM)"
        slot_0500.is_active = True
        slot_0500.save()

        slot_0630, _ = SlotMaster.objects.get_or_create(
            slot_number=1, defaults={"slot_time": time(6, 30), "is_active": True, "is_vamanam_slot": True}
        )
        slot_0630.slot_time = time(6, 30)
        slot_0630.is_active = True
        slot_0630.save()

        slot_1000, _ = SlotMaster.objects.get_or_create(
            slot_number=3, defaults={"slot_time": time(10, 0), "is_active": True}
        )
        slot_1000.slot_time = time(10, 0)
        slot_1000.is_active = True
        slot_1000.save()

        slot_1130, _ = SlotMaster.objects.get_or_create(
            slot_number=4, defaults={"slot_time": time(11, 30), "is_active": True}
        )
        slot_1130.slot_time = time(11, 30)
        slot_1130.is_active = True
        slot_1130.save()

        slot_1730, _ = SlotMaster.objects.get_or_create(
            slot_number=7, defaults={"slot_time": time(17, 30), "is_active": True}
        )
        slot_1730.slot_time = time(17, 30)
        slot_1730.is_active = True
        slot_1730.save()

        hard_therapy = TherapyMaster.objects.create(
            therapy_code="TH-HARD-EMERG",
            therapy_name="Hard Emergency Therapy",
            therapy_category="Hard",
            total_no_of_therapist=2,
            no_of_junior_therapist=2,
            treatment_room_required="Yes",
            bathing_required="No",
        )
        easy_therapy = TherapyMaster.objects.create(
            therapy_code="TH-EASY-EMERG",
            therapy_name="Easy Emergency Therapy",
            therapy_category="Easy",
            total_no_of_therapist=2,
            no_of_junior_therapist=2,
            treatment_room_required="Yes",
            bathing_required="No",
        )

        target_date = date.today() + timedelta(days=6)
        pt1 = Therapist.objects.get(therapist_code=self.t1.therapist_code)
        pt2 = Therapist.objects.get(therapist_code=self.t2.therapist_code)

        def _make_0630_booking(therapy, room, b_date):
            alloc = TherapyAllocation.objects.create(
                patient=self.patient,
                therapy_code=therapy.therapy_code,
                therapy_name=therapy.therapy_name,
                timeslot=slot_0630,
                room=room,
                from_date=b_date,
                to_date=b_date,
                days=1,
                status="scheduled",
            )
            bk = Booking.objects.create(
                allocation=alloc,
                date=b_date,
                timeslot=slot_0630,
                room=room,
                status="scheduled",
            )
            BookingAssignment.objects.create(
                booking=bk, therapist=pt1, booking_date=b_date, booking_timeslot=slot_0630, status="assigned"
            )
            BookingAssignment.objects.create(
                booking=bk, therapist=pt2, booking_date=b_date, booking_timeslot=slot_0630, status="assigned"
            )
            return bk

        bk_hard = _make_0630_booking(hard_therapy, self.room1, target_date)
        bk_easy = _make_0630_booking(easy_therapy, self.room2, target_date + timedelta(days=1))

        hard_resp = self.client.get(
            f"/sheduling/scheduling/api/patient-emergency-afternoon-slots/?booking_id={bk_hard.id}"
        )
        self.assertEqual(hard_resp.status_code, 200)
        hard_slot_ids = {s["slot_id"] for s in hard_resp.json()["afternoon_slots"]}
        self.assertEqual(
            hard_slot_ids,
            {self.morning_slot.id, slot_1000.id, self.afternoon_slot1.id, self.afternoon_slot2.id},
        )
        self.assertNotIn(slot_0630.id, hard_slot_ids)
        self.assertNotIn(slot_0500.id, hard_slot_ids)
        self.assertNotIn(slot_1730.id, hard_slot_ids)
        self.assertNotIn(slot_1130.id, hard_slot_ids)

        easy_resp = self.client.get(
            f"/sheduling/scheduling/api/patient-emergency-afternoon-slots/?booking_id={bk_easy.id}"
        )
        self.assertEqual(easy_resp.status_code, 200)
        easy_slot_ids = {s["slot_id"] for s in easy_resp.json()["afternoon_slots"]}
        self.assertEqual(
            easy_slot_ids,
            {
                self.morning_slot.id,
                slot_1000.id,
                slot_1130.id,
                self.afternoon_slot1.id,
                self.afternoon_slot2.id,
                slot_1730.id,
            },
        )
        self.assertNotIn(slot_0630.id, easy_slot_ids)
        self.assertNotIn(slot_0500.id, easy_slot_ids)

        for restricted_slot in (slot_1130, slot_1730):
            confirm_resp = self.client.post(
                "/sheduling/scheduling/api/patient-emergency-confirm-reschedule/",
                data=json.dumps({
                    "booking_id": bk_hard.id,
                    "target_slot_id": restricted_slot.id,
                    "target_room_id": self.room1.pk,
                    "reason": "Testing restricted slot for Hard treatment",
                }),
                content_type="application/json",
            )
            self.assertEqual(confirm_resp.status_code, 400)
            self.assertIn("11:30 AM or 5:30 PM", confirm_resp.json().get("error", ""))

    def test_retained_therapist_gets_bathing_and_therapy_change_log_shows_all_changes(self):
        """
        Regression test for Patient Emergency Reschedule (2:30 PM -> 4:00 PM):
        1. Bathing therapy (2 therapists, 1 bathing required):
           - Original 2:30 PM crew: t1 (is_bathing=True, busy at 4:00 PM) + t2/Selvi (is_bathing=False,
             is_bathing_therapist=True, retained at 4:00 PM).
           - Replacement at 4:00 PM: t3 (is_bathing_therapist=True).
           - Retained therapist t2 MUST receive is_bathing=True (NOT stolen by replacement t3, and
             total bathing therapists MUST be exactly 1).
        2. BookingRescheduleHistory MUST be created and Therapy Change Log API MUST show Slot / Time,
           Room, Therapist(s) with *(Bathing), Bathing Therapist, and Reason.
        3. Even retroactively (when BookingRescheduleHistory is absent and only SchedulingAuditLog
           exists), _is_booking_rescheduled and therapy_change_log_api STILL show the changes.
        4. Non-bathing therapy (bathing_required='No') MUST NOT mark a bathing-capable replacement
           as is_bathing=True.
        """
        from Sheduling.models import BookingRescheduleHistory
        from Sheduling.views import _batch_compute_booking_rescheduled_map, _is_booking_rescheduled

        target_date = timezone.localdate() + timedelta(days=9)
        bath_therapy, _ = TherapyMaster.objects.get_or_create(
            therapy_code="TH-FEVER-BATH",
            defaults={
                "therapy_name": "Abhyangam Bathing 2T",
                "total_no_of_therapist": 2,
                "no_of_junior_therapist": 2,
                "treatment_room_required": "Yes",
                "bathing_required": "Yes",
                "is_active": True,
            },
        )
        # Create a booking originally created with timeslot=None on allocation (tests history-backed log too)
        alloc = TherapyAllocation.objects.create(
            patient=self.patient,
            therapy_code=bath_therapy.therapy_code,
            therapy_name=bath_therapy.therapy_name,
            timeslot=None,
            room=self.room1,
            from_date=target_date,
            to_date=target_date,
            days=1,
            status="allocated",
            allocated_by=self.user,
        )
        bk = Booking.objects.create(
            allocation=alloc,
            date=target_date,
            timeslot=self.afternoon_slot1,  # 2:30 PM
            room=self.room1,
            status="scheduled",
            snapshot_therapy_name=bath_therapy.therapy_name,
        )
        pt1 = Therapist.objects.get(therapist_code=self.t1.therapist_code)
        pt2 = Therapist.objects.get(therapist_code=self.t2.therapist_code)
        BookingAssignment.objects.create(
            booking=bk, therapist=pt1, booking_date=target_date, booking_timeslot=self.afternoon_slot1, status="assigned"
        )
        BookingAssignment.objects.create(
            booking=bk, therapist=pt2, booking_date=target_date, booking_timeslot=self.afternoon_slot1, status="assigned"
        )
        # At 2:30 PM: t1 is bathing, t2 (retained) is NOT bathing yet (though bathing-capable)
        TherapistBooking.objects.create(
            therapist=self.t1, date=target_date, time_slot=self.afternoon_slot1,
            visit=alloc, status="BOOKED", is_bathing=True,
        )
        TherapistBooking.objects.create(
            therapist=self.t2, date=target_date, time_slot=self.afternoon_slot1,
            visit=alloc, status="BOOKED", is_bathing=False,
        )
        # Make t1 busy at 4:00 PM so only t2 is retained and t3 (also bathing-capable) replaces t1
        other_pat = PatientSnapshot.objects.create(
            pat_reg_no="IP-BUSY-4PM", pat_name="Busy 4PM Patient", pat_sex="Male", pat_age="40", pat_room_no="DS-2"
        )
        other_alloc = TherapyAllocation.objects.create(
            patient=other_pat, therapy_code=self.therapy.therapy_code, therapy_name=self.therapy.therapy_name,
            timeslot=self.afternoon_slot2, room=self.room2, from_date=target_date, to_date=target_date, days=1, status="allocated"
        )
        TherapistBooking.objects.create(
            therapist=self.t1, date=target_date, time_slot=self.afternoon_slot2,
            visit=other_alloc, status="BOOKED", is_bathing=False,
        )

        reason_text = "Patient emergency: moved 2:30 PM to 4:00 PM"
        resp = self.client.post(
            "/sheduling/scheduling/api/patient-emergency-confirm-reschedule/",
            data=json.dumps({
                "booking_id": bk.id,
                "target_slot_id": self.afternoon_slot2.id,
                "target_room_id": self.room1.pk,
                "reason": reason_text,
            }),
            content_type="application/json",
        )
        self.assertEqual(resp.status_code, 200, resp.content.decode("utf-8", errors="replace"))
        self.assertTrue(resp.json()["success"])

        # 1. Retained therapist t2 MUST be assigned is_bathing=True; replacement t3 MUST be False
        tb_t2 = TherapistBooking.objects.get(
            visit=alloc, date=target_date, time_slot=self.afternoon_slot2, therapist=self.t2, status="BOOKED"
        )
        tb_t3 = TherapistBooking.objects.get(
            visit=alloc, date=target_date, time_slot=self.afternoon_slot2, therapist=self.t3, status="BOOKED"
        )
        self.assertTrue(tb_t2.is_bathing, "Retained bathing-capable therapist MUST be assigned as bathing")
        self.assertFalse(tb_t3.is_bathing, "Replacement therapist MUST NOT steal bathing from retained therapist")

        # 2. BookingRescheduleHistory created & Change Log shows Slot, Therapist(s), Bathing Therapist, Reason
        self.assertTrue(BookingRescheduleHistory.objects.filter(booking=bk).exists())
        bk.refresh_from_db()
        self.assertTrue(_is_booking_rescheduled(bk))
        self.assertTrue(_batch_compute_booking_rescheduled_map([bk]).get(bk.id))

        cl_resp = self.client.get(
            "/sheduling/scheduling/api/therapy-change-log/",
            data={"allocation_id": str(alloc.id), "booking_id": str(bk.id), "date": target_date.isoformat()},
        )
        self.assertEqual(cl_resp.status_code, 200)
        cl_data = cl_resp.json()
        self.assertTrue(cl_data["has_history_records"])
        self.assertEqual(len(cl_data["change_log"]), 1)
        entry = cl_data["change_log"][0]
        self.assertEqual(entry["reason"], reason_text)
        by_field = {c["field"]: c for c in entry["changes"]}
        self.assertEqual(by_field["Slot / Time"]["before"], "02:30 PM")
        self.assertEqual(by_field["Slot / Time"]["after"], "04:00 PM")
        self.assertTrue(by_field["Slot / Time"]["changed"])
        self.assertIn(f"*{self.t1.therapist_name} (Bathing)", by_field["Therapist(s)"]["before"])
        self.assertIn(f"*{self.t2.therapist_name} (Bathing)", by_field["Therapist(s)"]["after"])
        self.assertTrue(by_field["Therapist(s)"]["changed"])
        self.assertEqual(by_field["Bathing Therapist"]["before"], self.t1.therapist_name)
        self.assertEqual(by_field["Bathing Therapist"]["after"], self.t2.therapist_name)
        self.assertTrue(by_field["Bathing Therapist"]["changed"])

        # 3. Retroactive SchedulingAuditLog fallback (if BookingRescheduleHistory did not exist)
        BookingRescheduleHistory.objects.filter(booking=bk).delete()
        self.assertTrue(_is_booking_rescheduled(bk))
        self.assertTrue(_batch_compute_booking_rescheduled_map([bk]).get(bk.id))
        cl_retro = self.client.get(
            "/sheduling/scheduling/api/therapy-change-log/",
            data={"allocation_id": str(alloc.id), "booking_id": str(bk.id), "date": target_date.isoformat()},
        )
        self.assertEqual(cl_retro.status_code, 200)
        retro_data = cl_retro.json()
        self.assertEqual(len(retro_data["change_log"]), 1)
        retro_fields = {c["field"]: c for c in retro_data["change_log"][0]["changes"]}
        self.assertEqual(retro_fields["Slot / Time"]["before"], "02:30 PM")
        self.assertEqual(retro_fields["Slot / Time"]["after"], "04:00 PM")
        self.assertEqual(retro_fields["Bathing Therapist"]["before"], self.t1.therapist_name)
        self.assertEqual(retro_fields["Bathing Therapist"]["after"], self.t2.therapist_name)

        # 4. Non-bathing therapy must NOT mark bathing-capable replacement as is_bathing=True
        nb_date = target_date + timedelta(days=1)
        nb_alloc, nb_bk = self._seed_scheduled_morning_booking(nb_date, room=self.room1)
        # Make t1 busy at 2:30 PM so t3 replaces t1 on self.therapy (bathing_required='No')
        other_nb_alloc = TherapyAllocation.objects.create(
            patient=other_pat, therapy_code=self.therapy.therapy_code, therapy_name=self.therapy.therapy_name,
            timeslot=self.afternoon_slot1, room=self.room2, from_date=nb_date, to_date=nb_date, days=1, status="allocated"
        )
        TherapistBooking.objects.create(
            therapist=self.t1, date=nb_date, time_slot=self.afternoon_slot1,
            visit=other_nb_alloc, status="BOOKED", is_bathing=False,
        )
        nb_resp = self.client.post(
            "/sheduling/scheduling/api/patient-emergency-confirm-reschedule/",
            data=json.dumps({
                "booking_id": nb_bk.id,
                "target_slot_id": self.afternoon_slot1.id,
                "target_room_id": self.room1.pk,
                "reason": "Non-bathing therapy reschedule",
            }),
            content_type="application/json",
        )
        self.assertEqual(nb_resp.status_code, 200)
        self.assertFalse(
            TherapistBooking.objects.filter(
                visit=nb_alloc, date=nb_date, time_slot=self.afternoon_slot1, status="BOOKED", is_bathing=True
            ).exists(),
            "Non-bathing therapy must not assign is_bathing=True to replacement therapist",
        )
