"""
Tests for Add Therapy rules:
1. Today's date is editable and cancellable (even after 5:30 AM IST), while past dates (< today) remain locked.
2. Partial cancellation and resume compute exact status_summary counts & overall_status from Booking rows
   (e.g., 7 days entered -> 2 scheduled -> 1 cancelled => 1 Allocated / 5 Draft / 1 Cancelled).
"""
import json
import pytest
from datetime import date, datetime, time, timedelta
from unittest.mock import patch
from zoneinfo import ZoneInfo

from django.contrib.auth import get_user_model
from django.test import RequestFactory, TestCase

from masters.models import SlotMaster, TherapyMaster
from Sheduling.models import Booking, BookingItem, PatientSnapshot, TherapyAllocation
from Sheduling.views import _schedule_lock_upto_date, therapy_entry

User = get_user_model()
IST = ZoneInfo("Asia/Kolkata")


@pytest.mark.django_db(transaction=True)
class TodayCancelUpdateAndStatusCountsTests(TestCase):
    def setUp(self):
        self.rf = RequestFactory()
        self.user, _ = User.objects.get_or_create(
            username="today_cancel_admin",
            defaults={"is_superuser": True, "is_staff": True, "role": "super_admin"},
        )
        self.slot_0830, _ = SlotMaster.objects.get_or_create(
            slot_number=1, defaults={"slot_time": time(8, 30), "is_active": True}
        )
        self.slot_1000, _ = SlotMaster.objects.get_or_create(
            slot_number=2, defaults={"slot_time": time(10, 0), "is_active": True}
        )
        self.therapy, _ = TherapyMaster.objects.get_or_create(
            therapy_code="THEB_TODAY_TST",
            defaults={
                "therapy_name": "Today Editable Therapy",
                "therapy_category": "Easy",
                "therapy_duration": "45",
                "bathing_required": "No",
                "treatment_room_required": "Yes",
                "total_no_of_therapist": 1,
                "no_of_senior_therapist": 0,
                "is_active": True,
            },
        )
        self.patient, _ = PatientSnapshot.objects.get_or_create(
            pat_reg_no="770099",
            defaults={
                "pat_name": "Today Cancel Patient",
                "pat_sex": "Male",
                "pat_age": "35",
                "pat_room_no": "DS-2",
            },
        )

    def _post_action(self, action, payload):
        req = self.rf.post(
            f"/sheduling/therapy-entry/?action={action}",
            data=json.dumps(payload),
            content_type="application/json",
        )
        req.user = self.user
        return therapy_entry(req)

    def _get_action(self, action, params):
        req = self.rf.get("/sheduling/therapy-entry/", {"action": action, **params})
        req.user = self.user
        return therapy_entry(req)

    def test_schedule_lock_allows_today_after_530am_and_locks_past(self):
        fake_now = datetime(2026, 12, 11, 10, 15, 0, tzinfo=IST)
        with patch("Sheduling.views.timezone.now", return_value=fake_now):
            lock_upto, first_editable = _schedule_lock_upto_date()
        self.assertEqual(lock_upto, date(2026, 12, 10))
        self.assertEqual(first_editable, date(2026, 12, 11))

    def test_allocate_cancel_and_update_today_allowed_past_locked(self):
        fake_now = datetime(2026, 12, 11, 14, 0, 0, tzinfo=IST)
        today = date(2026, 12, 11)
        yesterday = date(2026, 12, 10)
        end_date = today + timedelta(days=2)

        with patch("Sheduling.views.timezone.now", return_value=fake_now):
            alloc_resp = self._post_action(
                "allocate",
                {
                    "patient_reg_no": self.patient.pat_reg_no,
                    "patient_name": self.patient.pat_name,
                    "therapy_code": self.therapy.therapy_code,
                    "therapy_name": self.therapy.therapy_name,
                    "slot": "08:30",
                    "from_date": today.isoformat(),
                    "to_date": end_date.isoformat(),
                    "days": 3,
                    "items_groups": [],
                },
            )
            self.assertIn(alloc_resp.status_code, (200, 201), alloc_resp.content)
            alloc_data = json.loads(alloc_resp.content)
            alloc_id = alloc_data["allocation_id"]
            self.assertEqual(alloc_data["status_summary"], {"draft": 3})

            today_bk = Booking.objects.get(allocation_id=alloc_id, date=today)
            self.assertEqual(today_bk.status, "draft")

            # Updating slot must update today's booking as well
            upd_resp = self._post_action(
                "update_therapy",
                {
                    "allocation_id": alloc_id,
                    "therapy_name": self.therapy.therapy_name,
                    "slot": "10:00",
                    "from_date": today.isoformat(),
                    "to_date": end_date.isoformat(),
                },
            )
            self.assertEqual(upd_resp.status_code, 200, upd_resp.content)
            today_bk.refresh_from_db()
            self.assertEqual(today_bk.timeslot_id, self.slot_1000.id)

            # Cancelling yesterday must still be blocked
            past_cancel_resp = self._post_action(
                "cancel_therapy",
                {
                    "allocation_id": alloc_id,
                    "cancel_from": yesterday.isoformat(),
                    "cancel_to": yesterday.isoformat(),
                    "reason": "Past date test",
                },
            )
            self.assertEqual(past_cancel_resp.status_code, 400)
            self.assertEqual(json.loads(past_cancel_resp.content)["error"], "schedule_locked")

            # Cancelling today must succeed
            today_cancel_resp = self._post_action(
                "cancel_therapy",
                {
                    "allocation_id": alloc_id,
                    "cancel_from": today.isoformat(),
                    "cancel_to": today.isoformat(),
                    "reason": "Patient requested today cancel",
                },
            )
            self.assertEqual(today_cancel_resp.status_code, 200, today_cancel_resp.content)
            today_bk.refresh_from_db()
            self.assertEqual(today_bk.status, "cancelled")

    def test_seven_days_two_scheduled_one_cancelled_status_counts(self):
        fake_now = datetime(2026, 12, 11, 11, 0, 0, tzinfo=IST)
        start = date(2026, 12, 11)
        end = start + timedelta(days=6)

        alloc = TherapyAllocation.objects.create(
            patient=self.patient,
            therapy_code=self.therapy.therapy_code,
            therapy_name=self.therapy.therapy_name,
            timeslot=self.slot_0830,
            from_date=start,
            to_date=end,
            days=7,
            status="allocated",
        )
        for offset in range(7):
            bk = Booking.objects.create(
                allocation=alloc,
                date=start + timedelta(days=offset),
                timeslot=self.slot_0830,
                status="scheduled" if offset < 2 else "draft",
                snapshot_therapy_name=self.therapy.therapy_name,
            )
            BookingItem.objects.create(
                booking=bk,
                item_code="OIL1",
                item_name="Test Oil",
                status=bk.status,
            )

        with patch("Sheduling.views.timezone.now", return_value=fake_now):
            # Cancel Day 1 (which was 'scheduled')
            c1_resp = self._post_action(
                "cancel_therapy",
                {
                    "allocation_id": alloc.id,
                    "cancel_from": start.isoformat(),
                    "cancel_to": start.isoformat(),
                    "reason": "Cancel day 1",
                },
            )
            self.assertEqual(c1_resp.status_code, 200, c1_resp.content)
            c1_data = json.loads(c1_resp.content)
            self.assertEqual(c1_data["status_summary"], {"allocated": 1, "draft": 5, "cancelled": 1})
            self.assertEqual(c1_data["overall_status"], "allocated")

            alloc.refresh_from_db()
            self.assertEqual(alloc.status, "allocated")

            list_resp = self._get_action("patient_therapies", {"patient_reg_no": self.patient.pat_reg_no})
            self.assertEqual(list_resp.status_code, 200)
            therapies = json.loads(list_resp.content)
            entry = next(t for t in therapies if t["allocation_id"] == alloc.id)
            self.assertEqual(entry["status_summary"], {"allocated": 1, "draft": 5, "cancelled": 1})
            self.assertEqual(entry["status"], "allocated")

            # Also cancel a draft day (Day 4, leaving Day 2 & Day 3 between cancelled ends)
            day4 = start + timedelta(days=3)
            c2_resp = self._post_action(
                "cancel_therapy",
                {
                    "allocation_id": alloc.id,
                    "cancel_from": day4.isoformat(),
                    "cancel_to": day4.isoformat(),
                    "reason": "Cancel day 4",
                },
            )
            self.assertEqual(c2_resp.status_code, 200, c2_resp.content)
            c2_data = json.loads(c2_resp.content)
            self.assertEqual(c2_data["status_summary"], {"allocated": 1, "draft": 4, "cancelled": 2})

            # Resume Day 1 -> draft becomes 5, cancelled becomes 1, allocated stays 1
            r1_resp = self._post_action(
                "resume_therapy",
                {
                    "allocation_id": alloc.id,
                    "resume_date": start.isoformat(),
                },
            )
            self.assertEqual(r1_resp.status_code, 200, r1_resp.content)
            r1_data = json.loads(r1_resp.content)
            self.assertEqual(r1_data["status_summary"], {"allocated": 1, "draft": 5, "cancelled": 1})
            self.assertEqual(r1_data["overall_status"], "allocated")
