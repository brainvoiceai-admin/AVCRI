"""
BUG-9 Regression Test Suite: TreatmentRoom Primary Key Comparisons in Change Log & Reschedule Detection.

Verifies that `TreatmentRoom` (whose primary key is `room_no`, with no `.id` attribute)
is compared via `.pk` in both:
1. `Sheduling.views.therapy_change_log_api` (fallback comparison when no BookingRescheduleHistory exists,
   e.g. after a patient emergency fever reschedule).
2. `Sheduling.views._is_booking_rescheduled` (fallback room comparison without history).
"""

import json
from datetime import date, time

from django.contrib.auth import get_user_model
from django.test import RequestFactory, TestCase

from Patient.models import RoomName, TreatmentRoom
from Sheduling.models import Booking, BookingRescheduleHistory, PatientSnapshot, TherapyAllocation
from Sheduling.views import _is_booking_rescheduled, therapy_change_log_api
from masters.models import SlotMaster

User = get_user_model()
TEST_DATE = date(2099, 12, 1)


class TherapyChangeLogRoomPkTests(TestCase):
    def setUp(self):
        self.rf = RequestFactory()
        self.user, _ = User.objects.get_or_create(
            username="bug9_admin",
            defaults={"is_superuser": True, "is_staff": True, "role": "super_admin"},
        )
        self.user.has_module_access = lambda mod: True

        self.slot_morning, _ = SlotMaster.objects.get_or_create(
            slot_number=301,
            defaults={"slot_time": time(8, 30), "is_active": True},
        )
        self.slot_afternoon, _ = SlotMaster.objects.get_or_create(
            slot_number=302,
            defaults={"slot_time": time(14, 30), "is_active": True},
        )

        rn1, _ = RoomName.objects.get_or_create(name="Room TR-1", defaults={"is_active": True})
        self.room1, _ = TreatmentRoom.objects.get_or_create(
            room_no="TR-1",
            defaults={"room_name": rn1, "floor": "G", "is_active": True},
        )
        rn2, _ = RoomName.objects.get_or_create(name="Room TR-2", defaults={"is_active": True})
        self.room2, _ = TreatmentRoom.objects.get_or_create(
            room_no="TR-2",
            defaults={"room_name": rn2, "floor": "G", "is_active": True},
        )

        self.patient = PatientSnapshot.objects.create(
            pat_reg_no="889001",
            pat_name="BUG9 Emergency Patient",
            pat_sex="Male",
            pat_age="45",
            pat_room_no="DS-1",
        )

    def _call_change_log_api(self, allocation, booking):
        req = self.rf.get(
            "/sheduling/scheduling/api/therapy-change-log/",
            data={
                "allocation_id": str(allocation.id),
                "booking_id": str(booking.id),
                "date": TEST_DATE.isoformat(),
            },
        )
        req.user = self.user
        return therapy_change_log_api(req)

    def test_change_log_fallback_after_emergency_reschedule_with_room_change(self):
        """Fallback change log succeeds (200) and reports room & slot change when no BookingRescheduleHistory exists."""
        alloc = TherapyAllocation.objects.create(
            patient=self.patient,
            therapy_code="THEB_B9_1",
            therapy_name="BUG9 Abhyangam",
            timeslot=self.slot_morning,
            room=self.room1,
            from_date=TEST_DATE,
            to_date=TEST_DATE,
            days=1,
            status="allocated",
        )
        booking = Booking.objects.create(
            allocation=alloc,
            date=TEST_DATE,
            timeslot=self.slot_afternoon,
            room=self.room2,
            status="scheduled",
            snapshot_therapy_name=alloc.therapy_name,
        )

        resp = self._call_change_log_api(alloc, booking)
        self.assertEqual(resp.status_code, 200, resp.content.decode("utf-8", errors="replace"))
        payload = json.loads(resp.content)
        self.assertFalse(payload["has_history_records"])
        self.assertEqual(len(payload["change_log"]), 1)

        changes_by_field = {c["field"]: c for c in payload["change_log"][0]["changes"]}
        self.assertTrue(changes_by_field["Slot / Time"]["changed"])
        self.assertEqual(changes_by_field["Room"]["before"], "TR-1")
        self.assertEqual(changes_by_field["Room"]["after"], "TR-2")
        self.assertTrue(changes_by_field["Room"]["changed"])

    def test_change_log_fallback_after_emergency_reschedule_with_same_room(self):
        """Fallback change log succeeds (200) and marks Room unchanged when slot changed but room stayed TR-1."""
        alloc = TherapyAllocation.objects.create(
            patient=self.patient,
            therapy_code="THEB_B9_2",
            therapy_name="BUG9 Dhara",
            timeslot=self.slot_morning,
            room=self.room1,
            from_date=TEST_DATE,
            to_date=TEST_DATE,
            days=1,
            status="allocated",
        )
        booking = Booking.objects.create(
            allocation=alloc,
            date=TEST_DATE,
            timeslot=self.slot_afternoon,
            room=self.room1,
            status="scheduled",
            snapshot_therapy_name=alloc.therapy_name,
        )

        resp = self._call_change_log_api(alloc, booking)
        self.assertEqual(resp.status_code, 200, resp.content.decode("utf-8", errors="replace"))
        payload = json.loads(resp.content)
        self.assertFalse(payload["has_history_records"])
        self.assertEqual(len(payload["change_log"]), 1)

        changes_by_field = {c["field"]: c for c in payload["change_log"][0]["changes"]}
        self.assertTrue(changes_by_field["Slot / Time"]["changed"])
        self.assertEqual(changes_by_field["Room"]["before"], "TR-1")
        self.assertEqual(changes_by_field["Room"]["after"], "TR-1")
        self.assertFalse(changes_by_field["Room"]["changed"])

    def test_change_log_fallback_with_room_only_change(self):
        """Fallback change log does NOT flag room-only differences when slot is unchanged."""
        alloc = TherapyAllocation.objects.create(
            patient=self.patient,
            therapy_code="THEB_B9_3",
            therapy_name="BUG9 Kizhi",
            timeslot=self.slot_morning,
            room=self.room1,
            from_date=TEST_DATE,
            to_date=TEST_DATE,
            days=1,
            status="allocated",
        )
        booking = Booking.objects.create(
            allocation=alloc,
            date=TEST_DATE,
            timeslot=self.slot_morning,
            room=self.room2,
            status="scheduled",
            snapshot_therapy_name=alloc.therapy_name,
        )

        resp = self._call_change_log_api(alloc, booking)
        self.assertEqual(resp.status_code, 200, resp.content.decode("utf-8", errors="replace"))
        payload = json.loads(resp.content)
        self.assertEqual(len(payload["change_log"]), 0)

    def test_is_booking_rescheduled_ignores_room_only_change_without_history(self):
        """_is_booking_rescheduled returns False when slot is unchanged and only room differs."""
        alloc = TherapyAllocation.objects.create(
            patient=self.patient,
            therapy_code="THEB_B9_4",
            therapy_name="BUG9 Room Only",
            timeslot=self.slot_morning,
            room=self.room1,
            from_date=TEST_DATE,
            to_date=TEST_DATE,
            days=1,
            status="allocated",
        )
        booking_changed = Booking.objects.create(
            allocation=alloc,
            date=TEST_DATE,
            timeslot=self.slot_morning,
            room=self.room2,
            status="scheduled",
            snapshot_therapy_name=alloc.therapy_name,
        )
        self.assertFalse(_is_booking_rescheduled(booking_changed))

        booking_same = Booking.objects.create(
            allocation=alloc,
            date=TEST_DATE,
            timeslot=self.slot_morning,
            room=self.room1,
            status="scheduled",
            snapshot_therapy_name=alloc.therapy_name,
        )
        self.assertFalse(_is_booking_rescheduled(booking_same))

    def test_multiday_slot_reschedule_date_shows_booking_date_not_from_date(self):
        """On Day 2+ of a multi-day therapy, fallback Change Log Date shows booking.date (not from_date)."""
        from datetime import timedelta
        from Sheduling.models import AuditLog

        day1 = TEST_DATE
        day4 = TEST_DATE + timedelta(days=3)
        alloc = TherapyAllocation.objects.create(
            patient=self.patient,
            therapy_code="THEB_B9_MULTI",
            therapy_name="BUG9 Multi-day",
            timeslot=self.slot_morning,
            room=self.room1,
            from_date=day1,
            to_date=day4,
            days=4,
            status="allocated",
        )
        AuditLog.objects.create(
            action="allocate_therapy",
            obj_type="TherapyAllocation",
            obj_id=str(alloc.id),
            data={"timeslot": str(self.slot_morning), "room": None},
        )
        booking_day4_same_slot = Booking.objects.create(
            allocation=alloc,
            date=day4,
            timeslot=self.slot_morning,
            room=self.room2,
            status="scheduled",
            snapshot_therapy_name=alloc.therapy_name,
        )
        self.assertFalse(_is_booking_rescheduled(booking_day4_same_slot))

        booking_day4_new_slot = Booking.objects.create(
            allocation=alloc,
            date=day4,
            timeslot=self.slot_afternoon,
            room=self.room2,
            status="scheduled",
            snapshot_therapy_name=alloc.therapy_name,
        )
        self.assertTrue(_is_booking_rescheduled(booking_day4_new_slot))

        req = self.rf.get(
            "/sheduling/scheduling/api/therapy-change-log/",
            data={
                "allocation_id": str(alloc.id),
                "booking_id": str(booking_day4_new_slot.id),
                "date": day4.isoformat(),
            },
        )
        req.user = self.user
        resp = therapy_change_log_api(req)
        self.assertEqual(resp.status_code, 200)
        payload = json.loads(resp.content)
        self.assertEqual(len(payload["change_log"]), 1)
        changes_by_field = {c["field"]: c for c in payload["change_log"][0]["changes"]}
        self.assertTrue(changes_by_field["Slot / Time"]["changed"])
        self.assertFalse(changes_by_field["Room"]["changed"])
        self.assertNotIn("Date", changes_by_field)
        self.assertEqual(payload["change_log"][0]["date"], day4.strftime("%d/%m/%Y"))

    def test_change_log_with_history_record_preserved(self):
        """Existing BookingRescheduleHistory-backed change log behavior remains unchanged."""
        alloc = TherapyAllocation.objects.create(
            patient=self.patient,
            therapy_code="THEB_B9_5",
            therapy_name="BUG9 With History",
            timeslot=self.slot_morning,
            room=self.room1,
            from_date=TEST_DATE,
            to_date=TEST_DATE,
            days=1,
            status="allocated",
        )
        booking = Booking.objects.create(
            allocation=alloc,
            date=TEST_DATE,
            timeslot=self.slot_afternoon,
            room=self.room2,
            status="scheduled",
            snapshot_therapy_name=alloc.therapy_name,
        )
        BookingRescheduleHistory.objects.create(
            booking=booking,
            allocation=alloc,
            before_date=TEST_DATE,
            after_date=TEST_DATE,
            before_slot=self.slot_morning,
            after_slot=self.slot_afternoon,
            before_room=self.room1,
            after_room=self.room2,
            reason="Standard reschedule",
            rescheduled_by=self.user,
        )

        resp = self._call_change_log_api(alloc, booking)
        self.assertEqual(resp.status_code, 200)
        payload = json.loads(resp.content)
        self.assertTrue(payload["has_history_records"])
        self.assertEqual(len(payload["change_log"]), 1)
        changes_by_field = {c["field"]: c for c in payload["change_log"][0]["changes"]}
        self.assertEqual(changes_by_field["Room"]["before"], "TR-1")
        self.assertEqual(changes_by_field["Room"]["after"], "TR-2")
        self.assertTrue(changes_by_field["Room"]["changed"])
