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

    def test_noop_update_therapy_and_prescription_do_not_bump_updated_at(self):
        """Clicking Update without changing any field must not bump updated_at or log a change."""
        from django.conf import settings
        from Sheduling.models import PrescriptionAllocation, PrescriptionChangeLog
        from Sheduling.views import prescription_entry_page

        today = date.today()
        end_date = today + timedelta(days=2)

        # 1. Therapy allocate + no-op update
        alloc_resp = self._post_action(
            "allocate",
            {
                "patient_reg_no": self.patient.pat_reg_no,
                "patient_name": self.patient.pat_name,
                "therapy_code": self.therapy.therapy_code,
                "therapy_name": self.therapy.therapy_name,
                "slot": "08:30",
                "ext_int": "External",
                "usage": "ABF",
                "from_date": today.isoformat(),
                "to_date": end_date.isoformat(),
                "days": 3,
                "items_groups": [],
            },
        )
        self.assertIn(alloc_resp.status_code, (200, 201), alloc_resp.content)
        th_id = json.loads(alloc_resp.content)["allocation_id"]
        th_alloc = TherapyAllocation.objects.get(pk=th_id)
        orig_th_updated_at = th_alloc.updated_at

        noop_th_resp = self._post_action(
            "update_therapy",
            {
                "allocation_id": th_id,
                "therapy_code": self.therapy.therapy_code,
                "therapy_name": self.therapy.therapy_name,
                "slot": "08:30",
                "ext_int": "External",
                "usage": "ABF",
                "from_date": today.isoformat(),
                "to_date": end_date.isoformat(),
                "items_groups": [],
            },
        )
        self.assertEqual(noop_th_resp.status_code, 200, noop_th_resp.content)
        noop_th_data = json.loads(noop_th_resp.content)
        self.assertTrue(noop_th_data.get("unchanged"))
        th_alloc.refresh_from_db()
        self.assertEqual(th_alloc.updated_at, orig_th_updated_at)

        # Real therapy change updates updated_at
        real_th_resp = self._post_action(
            "update_therapy",
            {
                "allocation_id": th_id,
                "therapy_code": self.therapy.therapy_code,
                "therapy_name": self.therapy.therapy_name,
                "slot": "08:30",
                "ext_int": "External",
                "usage": "BBF",
                "from_date": today.isoformat(),
                "to_date": end_date.isoformat(),
                "items_groups": [],
            },
        )
        self.assertEqual(real_th_resp.status_code, 200, real_th_resp.content)
        self.assertFalse(json.loads(real_th_resp.content).get("unchanged", False))
        th_alloc.refresh_from_db()
        self.assertGreater(th_alloc.updated_at, orig_th_updated_at)

        # 2. Prescription allocate + no-op update
        def _post_rx(action, payload):
            req = self.rf.post(
                f"/sheduling/prescription-entry/?action={action}",
                data=json.dumps(payload),
                content_type="application/json",
            )
            req.user = self.user
            return prescription_entry_page(req)

        rx_alloc_resp = _post_rx(
            "allocate",
            {
                "patient_reg_no": self.patient.pat_reg_no,
                "patient_name": self.patient.pat_name,
                "prescription_name": "Kashayam",
                "scope": "Internal",
                "usage": "M",
                "from_date": today.isoformat(),
                "to_date": end_date.isoformat(),
                "days": 3,
                "items_groups": [
                    {
                        "items": [{"item_code": "MED1", "item_name": "Med One"}],
                        "dosage": "15",
                        "uno": "ml",
                        "medication_usage": "Before food",
                    }
                ],
            },
        )
        self.assertEqual(rx_alloc_resp.status_code, 200, rx_alloc_resp.content)
        rx_id = json.loads(rx_alloc_resp.content)["allocation_id"]
        rx_alloc = PrescriptionAllocation.objects.get(pk=rx_id)
        orig_rx_updated_at = rx_alloc.updated_at
        logs_before = PrescriptionChangeLog.objects.filter(patient_id=self.patient.id).count()

        noop_rx_resp = _post_rx(
            "update_prescription",
            {
                "allocation_id": rx_id,
                "prescription_name": "Kashayam",
                "scope": "Internal",
                "usage": "M",
                "from_date": today.isoformat(),
                "to_date": end_date.isoformat(),
                "days": 3,
                "items_groups": [
                    {
                        "items": [{"item_code": "MED1", "item_name": "Med One"}],
                        "dosage": "15",
                        "uno": "ml",
                        "medication_usage": "Before food",
                    }
                ],
            },
        )
        self.assertEqual(noop_rx_resp.status_code, 200, noop_rx_resp.content)
        self.assertTrue(json.loads(noop_rx_resp.content).get("unchanged"))
        rx_alloc.refresh_from_db()
        self.assertEqual(rx_alloc.updated_at, orig_rx_updated_at)
        self.assertEqual(PrescriptionChangeLog.objects.filter(patient_id=self.patient.id).count(), logs_before)

        # Real prescription change logs update and bumps updated_at
        real_rx_resp = _post_rx(
            "update_prescription",
            {
                "allocation_id": rx_id,
                "prescription_name": "Kashayam",
                "scope": "Internal",
                "usage": "M, N",
                "from_date": today.isoformat(),
                "to_date": end_date.isoformat(),
                "days": 3,
                "items_groups": [
                    {
                        "items": [{"item_code": "MED1", "item_name": "Med One"}],
                        "dosage": "20",
                        "uno": "ml",
                        "medication_usage": "Before food",
                    }
                ],
            },
        )
        self.assertEqual(real_rx_resp.status_code, 200, real_rx_resp.content)
        self.assertFalse(json.loads(real_rx_resp.content).get("unchanged", False))
        rx_alloc.refresh_from_db()
        self.assertGreater(rx_alloc.updated_at, orig_rx_updated_at)
        self.assertGreater(PrescriptionChangeLog.objects.filter(patient_id=self.patient.id).count(), logs_before)

        # 3. Verify CSS action colors match Added=Blue, Edit=Yellow, Resumed=Green, Cancel=Red
        for css_rel in ("static/css/updated_dash_therapy_entry.css", "static/css/updated_dash_prescription_entry.css"):
            css_text = (settings.BASE_DIR / css_rel).read_text(encoding="utf-8")
            self.assertIn(".action-resumed {\n  background: #16a34a", css_text.replace("\r\n", "\n"))
            self.assertIn("tr.action-added {\n  background: #ebf5ff", css_text.replace("\r\n", "\n"))
            self.assertIn("tr.action-updated {\n  background: #fff8e1", css_text.replace("\r\n", "\n"))
            self.assertIn("tr.action-resumed {\n  background: #f0fdf4", css_text.replace("\r\n", "\n"))
            self.assertIn("tr.action-cancelled {\n  background: #ffebee", css_text.replace("\r\n", "\n"))

    def test_future_cancel_and_resume_do_not_mark_today_cancelled_or_resumed(self):
        """
        Cancelling or resuming future dates (while today's date remains active) must set
        today_is_cancelled=False and today_is_resumed=False on both patient_therapies and
        patient_prescriptions; cancelling/resuming today's date itself flips those flags True.
        """
        from Sheduling.views import prescription_entry_page

        today = date.today()
        tomorrow = today + timedelta(days=1)
        end_date = today + timedelta(days=3)

        # --- Therapy flow ---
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
                "days": 4,
                "items_groups": [],
            },
        )
        self.assertIn(alloc_resp.status_code, (200, 201), alloc_resp.content)
        th_id = json.loads(alloc_resp.content)["allocation_id"]

        # Cancel ONLY tomorrow..end_date (today stays active)
        c_future = self._post_action(
            "cancel_therapy",
            {
                "allocation_id": th_id,
                "cancel_from": tomorrow.isoformat(),
                "cancel_to": end_date.isoformat(),
                "reason": "Cancel future only",
            },
        )
        self.assertEqual(c_future.status_code, 200, c_future.content)
        th_row = next(t for t in json.loads(self._get_action("patient_therapies", {"patient_reg_no": self.patient.pat_reg_no}).content) if t["allocation_id"] == th_id)
        self.assertFalse(th_row["today_is_cancelled"])
        self.assertFalse(th_row["today_is_resumed"])

        # Resume ONLY tomorrow (a future date) -> today_is_resumed still False
        r_future = self._post_action(
            "resume_therapy",
            {"allocation_id": th_id, "resume_date": tomorrow.isoformat()},
        )
        self.assertEqual(r_future.status_code, 200, r_future.content)
        th_row = next(t for t in json.loads(self._get_action("patient_therapies", {"patient_reg_no": self.patient.pat_reg_no}).content) if t["allocation_id"] == th_id)
        self.assertFalse(th_row["today_is_cancelled"])
        self.assertFalse(th_row["today_is_resumed"])

        # Now cancel TODAY -> today_is_cancelled=True
        c_today = self._post_action(
            "cancel_therapy",
            {
                "allocation_id": th_id,
                "cancel_from": today.isoformat(),
                "cancel_to": today.isoformat(),
                "reason": "Cancel today",
            },
        )
        self.assertEqual(c_today.status_code, 200, c_today.content)
        th_row = next(t for t in json.loads(self._get_action("patient_therapies", {"patient_reg_no": self.patient.pat_reg_no}).content) if t["allocation_id"] == th_id)
        self.assertTrue(th_row["today_is_cancelled"])
        self.assertFalse(th_row["today_is_resumed"])

        # Resume TODAY -> today_is_cancelled=False, today_is_resumed=True
        r_today = self._post_action(
            "resume_therapy",
            {"allocation_id": th_id, "resume_date": today.isoformat()},
        )
        self.assertEqual(r_today.status_code, 200, r_today.content)
        th_row = next(t for t in json.loads(self._get_action("patient_therapies", {"patient_reg_no": self.patient.pat_reg_no}).content) if t["allocation_id"] == th_id)
        self.assertFalse(th_row["today_is_cancelled"])
        self.assertTrue(th_row["today_is_resumed"])

        # --- Prescription flow ---
        def _post_rx(action, payload):
            req = self.rf.post(
                f"/sheduling/prescription-entry/?action={action}",
                data=json.dumps(payload),
                content_type="application/json",
            )
            req.user = self.user
            return prescription_entry_page(req)

        def _get_rx(action, params):
            req = self.rf.get("/sheduling/prescription-entry/", {"action": action, **params})
            req.user = self.user
            return prescription_entry_page(req)

        rx_alloc = _post_rx(
            "allocate",
            {
                "patient_reg_no": self.patient.pat_reg_no,
                "patient_name": self.patient.pat_name,
                "prescription_name": "FutureCancelRx",
                "scope": "Internal",
                "usage": "M",
                "from_date": today.isoformat(),
                "to_date": end_date.isoformat(),
                "days": 4,
                "items_groups": [{"items": [{"item_code": "MED1", "item_name": "Med One"}], "dosage": "10", "uno": "ml"}],
            },
        )
        self.assertEqual(rx_alloc.status_code, 200, rx_alloc.content)
        rx_id = json.loads(rx_alloc.content)["allocation_id"]

        # Cancel tomorrow..end_date -> today_is_cancelled=False
        rx_cf = _post_rx(
            "cancel_prescription",
            {"allocation_id": rx_id, "cancel_from": tomorrow.isoformat(), "cancel_to": end_date.isoformat(), "reason": "Future cancel"},
        )
        self.assertEqual(rx_cf.status_code, 200, rx_cf.content)
        rx_row = next(r for r in json.loads(_get_rx("patient_prescriptions", {"patient_reg_no": self.patient.pat_reg_no}).content) if r["id"] == rx_id)
        self.assertFalse(rx_row["today_is_cancelled"])
        self.assertFalse(rx_row["today_is_resumed"])

        # Cancel today -> today_is_cancelled=True
        rx_ct = _post_rx(
            "cancel_prescription",
            {"allocation_id": rx_id, "cancel_from": today.isoformat(), "cancel_to": today.isoformat(), "reason": "Today cancel"},
        )
        self.assertEqual(rx_ct.status_code, 200, rx_ct.content)
        rx_row = next(r for r in json.loads(_get_rx("patient_prescriptions", {"patient_reg_no": self.patient.pat_reg_no}).content) if r["id"] == rx_id)
        self.assertTrue(rx_row["today_is_cancelled"])

        # Resume today -> today_is_cancelled=False, today_is_resumed=True
        rx_rt = _post_rx(
            "resume_prescription",
            {"allocation_id": rx_id, "resume_date": today.isoformat()},
        )
        self.assertEqual(rx_rt.status_code, 200, rx_rt.content)
        rx_row = next(r for r in json.loads(_get_rx("patient_prescriptions", {"patient_reg_no": self.patient.pat_reg_no}).content) if r["id"] == rx_id)
        self.assertFalse(rx_row["today_is_cancelled"])
        self.assertTrue(rx_row["today_is_resumed"])

    def test_cancel_modal_clamps_allowed_cancel_range_to_today_onwards(self):
        """
        Both therapy entry and prescription entry Request Cancellation modals must display and default
        to max(from_date, today) as the allowed cancel start date rather than showing locked past dates.
        """
        from django.conf import settings
        th_js = (settings.BASE_DIR / "static/js/updated_dash_therapy_entry.js").read_text(encoding="utf-8")
        self.assertIn("const allowedStart = (t.from_date && t.from_date > todayStr) ? t.from_date : todayStr;", th_js)
        self.assertIn("$cancelFrom.attr('min', allowedStart);", th_js)
        self.assertIn("$cancelTo.attr('min', allowedStart);", th_js)
        self.assertIn("$cancelFrom.val(allowedStart);", th_js)
        self.assertIn("Allowed cancel range: ${allowedRangeText}", th_js)

        rx_js = (settings.BASE_DIR / "static/js/updated_dash_prescription_entry.js").read_text(encoding="utf-8")
        self.assertIn("const allowedStart = (p.from_date && p.from_date > todayStr) ? p.from_date : todayStr;", rx_js)
        self.assertIn("$cancelFrom.attr('min', allowedStart);", rx_js)
        self.assertIn("$cancelTo.attr('min', allowedStart);", rx_js)
        self.assertIn("$cancelFrom.val(allowedStart);", rx_js)
        self.assertIn("Allowed cancel range: ${allowedRangeText}", rx_js)

        import re
        th_tpl = (settings.BASE_DIR / "templates/dashboards/prescriptions/therapy_entry.html").read_text(encoding="utf-8")
        th_match = re.search(r"updated_dash_therapy_entry\.js'\s*%\}\?v=(\d+)\.(\d+)", th_tpl)
        self.assertIsNotNone(th_match)
        self.assertGreaterEqual((int(th_match.group(1)), int(th_match.group(2))), (4, 15))
        rx_tpl = (settings.BASE_DIR / "templates/dashboards/prescriptions/prescription_entry.html").read_text(encoding="utf-8")
        rx_match = re.search(r"updated_dash_prescription_entry\.js'\s*%\}\?v=(\d+)\.(\d+)", rx_tpl)
        self.assertIsNotNone(rx_match)
        self.assertGreaterEqual((int(rx_match.group(1)), int(rx_match.group(2))), (11, 10))
