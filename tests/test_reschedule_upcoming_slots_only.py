"""
Tests enforcing that rescheduling ONLY displays and assigns UPCOMING time slots
— never already-finished or past time slots.

Covers:
1. Layer-2 rule helpers (allocation_engine.rules.upcoming_slot)
2. Patient Emergency Reschedule (afternoon-slots preview + confirm-reschedule API)
   — exact scenario: moving a 2:30 PM booking into an already-finished 10:00 AM slot at 10:48 AM
3. Failed Therapy Single Reschedule (reschedule_options_api & reschedule_therapy_api):
   - Option 1: Helping therapist in already-finished registered slot blocked
   - Option B: Available slots dropdown hides finished slots & rejects POST to finished slot
   - Option C: Available Grades / Senior Swap hides finished slots & rejects POST to finished slot
   - Auto-reschedule (visit_rescheduler) skips finished slots and picks an upcoming slot
4. Future dates (tomorrow): all slots remain visible & eligible.
"""
import json
from datetime import date, datetime, time, timedelta
from unittest.mock import patch
from zoneinfo import ZoneInfo

import pytest
from django.test import Client, RequestFactory, TestCase

from allocation_engine.rules.upcoming_slot import (
    PAST_SLOT_RESCHEDULE_REASON,
    filter_upcoming_slot_values,
    filter_upcoming_slots_qs,
    is_slot_finished_for_reschedule,
    is_slot_upcoming_for_reschedule,
)
from authentication.models import CustomUser, Module
from masters.models import SlotMaster, TherapistGrade, TherapistMaster, TherapyMaster
from Patient.models import RoomBooking, RoomName, Therapist, TherapistBooking, TreatmentRoom
from Sheduling.models import Booking, BookingAssignment, PatientSnapshot, TherapyAllocation
from Sheduling.views import (
    patient_emergency_afternoon_slots_api,
    patient_emergency_confirm_reschedule_api,
    patient_emergency_filter_treatments_api,
    reschedule_options_api,
    reschedule_therapy_api,
)

IST = ZoneInfo("Asia/Kolkata")
SIM_TODAY = date(2099, 12, 17)
SIM_NOW_1048 = datetime(2099, 12, 17, 10, 48, 0, tzinfo=IST)
SIM_NOW_1352 = datetime(2099, 12, 17, 13, 52, 0, tzinfo=IST)
SIM_TOMORROW = SIM_TODAY + timedelta(days=1)
SIM_YESTERDAY = SIM_TODAY - timedelta(days=1)


@pytest.mark.django_db
class TestRescheduleUpcomingSlotsOnly(TestCase):
    def setUp(self):
        self.rf = RequestFactory()
        self.client = Client()
        Module.objects.get_or_create(
            name="therapy_scheduling",
            defaults={"display_name": "Therapy Scheduling", "url_name": "scheduling_dashboard", "is_active": True},
        )
        self.admin = CustomUser.objects.create_superuser(
            username="upcoming_resched_admin",
            email="upcoming_resched_admin@example.com",
            password="testpassword123",
            role="super_admin",
        )
        self.client.force_login(self.admin)

        self.grade_sr, _ = TherapistGrade.objects.get_or_create(
            name="Senior Therapist", defaults={"display_order": 2, "is_active": True}
        )
        self.grade_jr, _ = TherapistGrade.objects.get_or_create(
            name="Junior Therapist", defaults={"display_order": 3, "is_active": True}
        )

        # Standard slots across morning & afternoon
        self.slot_0630, _ = SlotMaster.objects.get_or_create(
            slot_number=1, defaults={"slot_name": "6:30 AM", "slot_time": time(6, 30), "is_active": True}
        )
        self.slot_0830, _ = SlotMaster.objects.get_or_create(
            slot_number=2, defaults={"slot_name": "8:30 AM", "slot_time": time(8, 30), "is_active": True}
        )
        self.slot_1000, _ = SlotMaster.objects.get_or_create(
            slot_number=3, defaults={"slot_name": "10:00 AM", "slot_time": time(10, 0), "is_active": True}
        )
        self.slot_1130, _ = SlotMaster.objects.get_or_create(
            slot_number=4, defaults={"slot_name": "11:30 AM", "slot_time": time(11, 30), "is_active": True}
        )
        self.slot_1430, _ = SlotMaster.objects.get_or_create(
            slot_number=5, defaults={"slot_name": "2:30 PM", "slot_time": time(14, 30), "is_active": True}
        )
        self.slot_1600, _ = SlotMaster.objects.get_or_create(
            slot_number=6, defaults={"slot_name": "4:00 PM", "slot_time": time(16, 0), "is_active": True}
        )
        self.slot_1730, _ = SlotMaster.objects.get_or_create(
            slot_number=7, defaults={"slot_name": "5:30 PM", "slot_time": time(17, 30), "is_active": True}
        )

        self.rn1, _ = RoomName.objects.get_or_create(name="Treatment Room 1")
        self.rn2, _ = RoomName.objects.get_or_create(name="Treatment Room 2")
        self.room1, _ = TreatmentRoom.objects.get_or_create(
            room_no="TR-1", defaults={"room_name": self.rn1, "is_active": True}
        )
        self.room2, _ = TreatmentRoom.objects.get_or_create(
            room_no="TR-2", defaults={"room_name": self.rn2, "is_active": True}
        )

        self.therapy = TherapyMaster.objects.create(
            therapy_code="TH_UP_01",
            therapy_name="Abhyangam Upcoming Test",
            therapy_category="Medium",
            therapy_duration="45",
            bathing_required="No",
            treatment_room_required="Yes",
            no_of_senior_therapist=1,
            total_no_of_therapist=1,
            patient_type="IP",
            is_active=True,
        )

        self.tm_sr = TherapistMaster.objects.create(
            therapist_code="UP_SR1",
            therapist_name="Senior One",
            therapist_gender="Male",
            therapist_grade=self.grade_sr,
            employee_code="EMP_UP_SR1",
            is_helping_therapist=False,
            is_active=True,
        )
        self.th_sr = Therapist.objects.create(
            therapist_code="UP_SR1",
            therapist_name="Senior One",
            therapist_grade="Senior Therapist",
        )
        self.tm_help = TherapistMaster.objects.create(
            therapist_code="UP_HLP1",
            therapist_name="Helper One",
            therapist_gender="Male",
            therapist_grade=self.grade_jr,
            employee_code="EMP_UP_HLP1",
            is_helping_therapist=True,
            is_active=True,
        )

        self.patient = PatientSnapshot.objects.create(
            pat_reg_no="710001",
            pat_name="Upcoming Test Patient",
            pat_sex="Male",
            pat_age="40",
            pat_room_no="DS-1",
        )

    def test_upcoming_slot_rule_helpers(self):
        # Today at 10:48 AM -> 06:30, 08:30, 10:00, 10:48 finished; 11:30, 14:30, 16:00, 17:30 upcoming
        self.assertFalse(is_slot_upcoming_for_reschedule(SIM_TODAY, time(6, 30), now_local=SIM_NOW_1048))
        self.assertFalse(is_slot_upcoming_for_reschedule(SIM_TODAY, time(10, 0), now_local=SIM_NOW_1048))
        self.assertFalse(is_slot_upcoming_for_reschedule(SIM_TODAY, time(10, 48), now_local=SIM_NOW_1048))
        self.assertTrue(is_slot_finished_for_reschedule(SIM_TODAY, self.slot_1000, now_local=SIM_NOW_1048))
        self.assertTrue(is_slot_upcoming_for_reschedule(SIM_TODAY, self.slot_1130, now_local=SIM_NOW_1048))
        self.assertTrue(is_slot_upcoming_for_reschedule(SIM_TODAY, self.slot_1430, now_local=SIM_NOW_1048))

        # Tomorrow -> all slots upcoming
        self.assertTrue(is_slot_upcoming_for_reschedule(SIM_TOMORROW, self.slot_0630, now_local=SIM_NOW_1048))
        self.assertTrue(is_slot_upcoming_for_reschedule(SIM_TOMORROW, self.slot_1000, now_local=SIM_NOW_1048))

        # Yesterday -> no slots upcoming
        self.assertFalse(is_slot_upcoming_for_reschedule(SIM_YESTERDAY, self.slot_1730, now_local=SIM_NOW_1048))

        filtered = filter_upcoming_slot_values(
            SIM_TODAY,
            ["06:30", "08:30", "10:00", "11:30", "14:30", "16:00", "17:30"],
            now_local=SIM_NOW_1048,
        )
        self.assertEqual(filtered, ["11:30", "14:30", "16:00", "17:30"])

        qs = filter_upcoming_slots_qs(SlotMaster.objects.filter(is_active=True), SIM_TODAY, now_local=SIM_NOW_1048)
        qs_times = [s.slot_time for s in qs.order_by("slot_time")]
        self.assertNotIn(time(6, 30), qs_times)
        self.assertNotIn(time(8, 30), qs_times)
        self.assertNotIn(time(10, 0), qs_times)
        self.assertIn(time(11, 30), qs_times)
        self.assertIn(time(16, 0), qs_times)

    def test_patient_emergency_reschedule_hides_and_blocks_finished_10am_slot_for_230pm_booking(self):
        """
        Exact user-reported bug:
        At 10:48 AM today, a scheduled 2:30 PM booking MUST NOT show 6:30/8:30/10:00 AM
        in Patient Emergency Reschedule, MUST reject POST moving to 10:00 AM, and MUST allow
        moving to an upcoming slot (4:00 PM).
        """
        alloc = TherapyAllocation.objects.create(
            patient=self.patient,
            therapy_code=self.therapy.therapy_code,
            therapy_name=self.therapy.therapy_name,
            from_date=SIM_TODAY,
            to_date=SIM_TODAY,
            days=1,
            timeslot=self.slot_1430,
            room=self.room1,
            status="allocated",
        )
        booking = Booking.objects.create(
            allocation=alloc,
            date=SIM_TODAY,
            timeslot=self.slot_1430,
            room=self.room1,
            status="scheduled",
        )
        BookingAssignment.objects.create(
            booking=booking, therapist=self.th_sr, booking_date=SIM_TODAY,
            booking_timeslot=self.slot_1430, status="assigned",
        )
        TherapistBooking.objects.create(
            therapist=self.tm_sr, date=SIM_TODAY, time_slot=self.slot_1430,
            visit=alloc, status="BOOKED",
        )
        RoomBooking.objects.create(
            room=self.room1, date=SIM_TODAY, time_slot=self.slot_1430,
            patient_id=self.patient.id, visit=booking, status="BOOKED",
        )

        with patch("allocation_engine.rules.upcoming_slot.get_local_now", return_value=SIM_NOW_1048):
            # 1. Preview slots API must NOT return 6:30, 8:30, or 10:00 AM
            req_slots = self.rf.get(f"/sheduling/scheduling/api/patient-emergency-afternoon-slots/?booking_id={booking.id}")
            req_slots.user = self.admin
            resp_slots = patient_emergency_afternoon_slots_api(req_slots)
            self.assertEqual(resp_slots.status_code, 200)
            data_slots = json.loads(resp_slots.content)
            returned_ids = {s["slot_id"] for s in data_slots["afternoon_slots"]}
            self.assertNotIn(self.slot_0630.id, returned_ids)
            self.assertNotIn(self.slot_0830.id, returned_ids)
            self.assertNotIn(self.slot_1000.id, returned_ids)
            self.assertNotIn(self.slot_1430.id, returned_ids)  # current slot excluded
            self.assertIn(self.slot_1130.id, returned_ids)
            self.assertIn(self.slot_1600.id, returned_ids)
            self.assertIn(self.slot_1730.id, returned_ids)

            # 2. Direct POST attempting to move 2:30 PM -> finished 10:00 AM MUST fail with 400
            req_bad = self.rf.post(
                "/sheduling/scheduling/api/patient-emergency-confirm-reschedule/",
                data=json.dumps({
                    "booking_id": booking.id,
                    "target_slot_id": self.slot_1000.id,
                    "reason": "Patient requested earlier slot",
                }),
                content_type="application/json",
            )
            req_bad.user = self.admin
            resp_bad = patient_emergency_confirm_reschedule_api(req_bad)
            self.assertEqual(resp_bad.status_code, 400)
            self.assertIn("upcoming", json.loads(resp_bad.content).get("error", "").lower())
            booking.refresh_from_db()
            self.assertEqual(booking.timeslot_id, self.slot_1430.id)

            # 3. Direct POST moving 2:30 PM -> upcoming 4:00 PM MUST succeed
            req_ok = self.rf.post(
                "/sheduling/scheduling/api/patient-emergency-confirm-reschedule/",
                data=json.dumps({
                    "booking_id": booking.id,
                    "target_slot_id": self.slot_1600.id,
                    "reason": "Patient emergency",
                }),
                content_type="application/json",
            )
            req_ok.user = self.admin
            resp_ok = patient_emergency_confirm_reschedule_api(req_ok)
            self.assertEqual(resp_ok.status_code, 200, f"Unexpected 400: {resp_ok.content.decode('utf-8')}")
            self.assertTrue(json.loads(resp_ok.content).get("success"))
            booking.refresh_from_db()
            self.assertEqual(booking.timeslot_id, self.slot_1600.id)

    def test_failed_reschedule_options_and_execution_block_finished_slots_and_allow_upcoming(self):
        """
        At 10:48 AM today for a failed 10:00 AM booking:
        - reschedule_options_api hides 06:30, 08:30, 10:00 from BOTH Option B (available_slots)
          AND Option C (grade_swap_options.slots), and disables Option 1 (helping in finished 10:00 AM).
        - reschedule_therapy_api rejects target_slot_id=10:00 AM, use_registered_slot=True (10:00 AM),
          and Option C direct_available_grades into 10:00 AM with HTTP 400.
        - Auto-reschedule (no target_slot_id) skips finished slots and books into an upcoming slot (>= 11:30).
        """
        alloc = TherapyAllocation.objects.create(
            patient=self.patient,
            therapy_code=self.therapy.therapy_code,
            therapy_name=self.therapy.therapy_name,
            from_date=SIM_TODAY,
            to_date=SIM_TODAY,
            days=1,
            timeslot=self.slot_1000,
            status="failed",
        )
        booking = Booking.objects.create(
            allocation=alloc,
            date=SIM_TODAY,
            timeslot=self.slot_1000,
            status="failed",
            failure_reason="insufficient_therapists_available",
        )

        with patch("allocation_engine.rules.upcoming_slot.get_local_now", return_value=SIM_NOW_1048), \
             patch("final_allocation.is_patient_active", return_value=True), \
             patch("allocation_engine.rescheduling.senior_swap_rescheduler._is_patient_active_compat", return_value=True):
            # 1. Options API must omit finished slots from available_slots & grade_swap_options
            req_opt = self.rf.post(
                "/sheduling/scheduling/api/reschedule-options/",
                data=json.dumps({"allocation_id": alloc.id, "date": SIM_TODAY.isoformat()}),
                content_type="application/json",
            )
            req_opt.user = self.admin
            resp_opt = reschedule_options_api(req_opt)
            self.assertEqual(resp_opt.status_code, 200)
            opt_data = json.loads(resp_opt.content)

            avail_ids = {s["slot_id"] for s in opt_data.get("available_slots", [])}
            self.assertNotIn(self.slot_0630.id, avail_ids)
            self.assertNotIn(self.slot_0830.id, avail_ids)
            self.assertNotIn(self.slot_1000.id, avail_ids)
            self.assertIn(self.slot_1130.id, avail_ids, f"opt_data={opt_data}")
            self.assertIn(self.slot_1430.id, avail_ids)

            # Option 1 (helping therapist in finished 10:00 AM registered slot) must be disabled
            self.assertFalse(opt_data.get("can_use_helping_in_registered_slot"))
            self.assertIn("finished", (opt_data.get("helping_unavailable_reason") or "").lower())

            # Option C (grade_swap_options) must NOT include finished slots
            gs_slot_ids = {s["slot_id"] for s in (opt_data.get("grade_swap_options") or {}).get("slots", [])}
            self.assertNotIn(self.slot_0630.id, gs_slot_ids)
            self.assertNotIn(self.slot_0830.id, gs_slot_ids)
            self.assertNotIn(self.slot_1000.id, gs_slot_ids)

            # 2. Option B POST into finished 10:00 AM rejected (400)
            req_b = self.rf.post(
                "/sheduling/scheduling/api/reschedule-therapy/",
                data=json.dumps({
                    "allocation_id": alloc.id,
                    "date": SIM_TODAY.isoformat(),
                    "target_slot_id": self.slot_1000.id,
                }),
                content_type="application/json",
            )
            req_b.user = self.admin
            resp_b = reschedule_therapy_api(req_b)
            self.assertEqual(resp_b.status_code, 400)

            # 3. Option 1 (use_registered_slot=True on finished 10:00 AM) rejected (400)
            req_h = self.rf.post(
                "/sheduling/scheduling/api/reschedule-therapy/",
                data=json.dumps({
                    "allocation_id": alloc.id,
                    "date": SIM_TODAY.isoformat(),
                    "use_registered_slot": True,
                    "registered_slot_id": self.slot_1000.id,
                }),
                content_type="application/json",
            )
            req_h.user = self.admin
            resp_h = reschedule_therapy_api(req_h)
            self.assertEqual(resp_h.status_code, 400)

            # 4. Option C POST into finished 10:00 AM rejected (400)
            req_c = self.rf.post(
                "/sheduling/scheduling/api/reschedule-therapy/",
                data=json.dumps({
                    "allocation_id": alloc.id,
                    "date": SIM_TODAY.isoformat(),
                    "reschedule_mode": "direct_available_grades",
                    "target_slot_id": self.slot_1000.id,
                    "selected_senior_code": self.tm_sr.therapist_code,
                    "selected_additional_codes": [],
                }),
                content_type="application/json",
            )
            req_c.user = self.admin
            resp_c = reschedule_therapy_api(req_c)
            self.assertEqual(resp_c.status_code, 400)

            # 5. Auto-reschedule (no target_slot_id) skips finished slots and picks an upcoming slot (>= 11:30)
            req_auto = self.rf.post(
                "/sheduling/scheduling/api/reschedule-therapy/",
                data=json.dumps({
                    "allocation_id": alloc.id,
                    "date": SIM_TODAY.isoformat(),
                }),
                content_type="application/json",
            )
            req_auto.user = self.admin
            resp_auto = reschedule_therapy_api(req_auto)
            self.assertEqual(resp_auto.status_code, 200)
            auto_data = json.loads(resp_auto.content)
            self.assertTrue(auto_data.get("success"), f"Auto-reschedule failed: {auto_data}")
            booking.refresh_from_db()
            self.assertEqual(booking.status, "scheduled")
            self.assertGreater(booking.timeslot.slot_time, SIM_NOW_1048.time())

    def test_tomorrow_reschedule_still_shows_morning_slots(self):
        """For tomorrow (future date), morning slots like 10:00 AM remain visible and selectable."""
        alloc = TherapyAllocation.objects.create(
            patient=self.patient,
            therapy_code=self.therapy.therapy_code,
            therapy_name=self.therapy.therapy_name,
            from_date=SIM_TOMORROW,
            to_date=SIM_TOMORROW,
            days=1,
            timeslot=self.slot_1430,
            room=self.room1,
            status="allocated",
        )
        booking = Booking.objects.create(
            allocation=alloc,
            date=SIM_TOMORROW,
            timeslot=self.slot_1430,
            room=self.room1,
            status="scheduled",
        )
        BookingAssignment.objects.create(
            booking=booking, therapist=self.th_sr, booking_date=SIM_TOMORROW,
            booking_timeslot=self.slot_1430, status="assigned",
        )

        with patch("allocation_engine.rules.upcoming_slot.get_local_now", return_value=SIM_NOW_1048):
            req_slots = self.rf.get(f"/sheduling/scheduling/api/patient-emergency-afternoon-slots/?booking_id={booking.id}")
            req_slots.user = self.admin
            resp_slots = patient_emergency_afternoon_slots_api(req_slots)
            self.assertEqual(resp_slots.status_code, 200)
            returned_ids = {s["slot_id"] for s in json.loads(resp_slots.content)["afternoon_slots"]}
            self.assertIn(self.slot_0630.id, returned_ids)
            self.assertIn(self.slot_0830.id, returned_ids)
            self.assertIn(self.slot_1000.id, returned_ids)

    def _create_scheduled_booking(self, target_date, slot, room):
        alloc = TherapyAllocation.objects.create(
            patient=self.patient,
            therapy_code=self.therapy.therapy_code,
            therapy_name=self.therapy.therapy_name,
            from_date=target_date,
            to_date=target_date,
            days=1,
            timeslot=slot,
            room=room,
            status="allocated",
        )
        booking = Booking.objects.create(
            allocation=alloc,
            date=target_date,
            timeslot=slot,
            room=room,
            status="scheduled",
        )
        BookingAssignment.objects.create(
            booking=booking,
            therapist=self.th_sr,
            booking_date=target_date,
            booking_timeslot=slot,
            status="assigned",
        )
        TherapistBooking.objects.create(
            therapist=self.tm_sr,
            date=target_date,
            time_slot=slot,
            visit=alloc,
            status="BOOKED",
        )
        RoomBooking.objects.create(
            room=room,
            date=target_date,
            time_slot=slot,
            patient_id=self.patient.id,
            visit=booking,
            status="BOOKED",
        )
        return booking

    def test_patient_emergency_disables_and_blocks_finished_source_slots_and_past_dates(self):
        """
        Patient Emergency Reschedule must:
        1. On today at 1:52 PM: mark finished 10:00 AM & 11:30 AM bookings as can_reschedule=False
           and upcoming 2:30 PM booking as can_reschedule=True (ordered first).
        2. On a past date (yesterday): return is_past_date=True and mark every booking can_reschedule=False.
        3. Reject afternoon-slots preview & confirm-reschedule (HTTP 400) for finished source bookings
           on today AND for any booking on a past date.
        4. On tomorrow (future date): return is_past_date=False and mark morning 6:30 AM as can_reschedule=True.
        """
        bk_finished_1000 = self._create_scheduled_booking(SIM_TODAY, self.slot_1000, self.room1)
        bk_finished_1130 = self._create_scheduled_booking(SIM_TODAY, self.slot_1130, self.room1)
        bk_upcoming_1430 = self._create_scheduled_booking(SIM_TODAY, self.slot_1430, self.room1)
        bk_yesterday_1730 = self._create_scheduled_booking(SIM_YESTERDAY, self.slot_1730, self.room1)
        bk_tomorrow_0630 = self._create_scheduled_booking(SIM_TOMORROW, self.slot_0630, self.room1)

        with patch("allocation_engine.rules.upcoming_slot.get_local_now", return_value=SIM_NOW_1352):
            # 1. Filter treatments on today at 1:52 PM
            req_today = self.rf.get(
                f"/sheduling/scheduling/api/patient-emergency-filter-treatments/?date={SIM_TODAY.isoformat()}"
            )
            req_today.user = self.admin
            resp_today = patient_emergency_filter_treatments_api(req_today)
            self.assertEqual(resp_today.status_code, 200)
            today_data = json.loads(resp_today.content)

            self.assertTrue(today_data["success"])
            self.assertFalse(today_data["is_past_date"])
            self.assertEqual(today_data["today"], SIM_TODAY.isoformat())
            self.assertEqual(today_data["upcoming_count"], 1)
            self.assertEqual(today_data["finished_count"], 2)

            by_id = {t["booking_id"]: t for t in today_data["treatments"]}
            self.assertTrue(by_id[bk_upcoming_1430.id]["can_reschedule"])
            self.assertTrue(by_id[bk_upcoming_1430.id]["is_upcoming"])
            self.assertEqual(by_id[bk_upcoming_1430.id]["disabled_reason"], "")

            self.assertFalse(by_id[bk_finished_1000.id]["can_reschedule"])
            self.assertFalse(by_id[bk_finished_1000.id]["is_upcoming"])
            self.assertIn("finished", by_id[bk_finished_1000.id]["disabled_reason"].lower())

            self.assertFalse(by_id[bk_finished_1130.id]["can_reschedule"])
            self.assertFalse(by_id[bk_finished_1130.id]["is_upcoming"])

            # Upcoming treatment sorted ahead of finished treatments
            self.assertEqual(today_data["treatments"][0]["booking_id"], bk_upcoming_1430.id)

            # 2. Filter treatments on past date (yesterday)
            req_past = self.rf.get(
                f"/sheduling/scheduling/api/patient-emergency-filter-treatments/?date={SIM_YESTERDAY.isoformat()}"
            )
            req_past.user = self.admin
            resp_past = patient_emergency_filter_treatments_api(req_past)
            self.assertEqual(resp_past.status_code, 200)
            past_data = json.loads(resp_past.content)

            self.assertTrue(past_data["is_past_date"])
            self.assertEqual(past_data["upcoming_count"], 0)
            self.assertEqual(past_data["finished_count"], 1)
            self.assertFalse(past_data["treatments"][0]["can_reschedule"])
            self.assertIn("passed", past_data["treatments"][0]["disabled_reason"].lower())

            # 3a. Preview slots & confirm-reschedule blocked for finished 10:00 AM booking today
            req_fin_slots = self.rf.get(
                f"/sheduling/scheduling/api/patient-emergency-afternoon-slots/?booking_id={bk_finished_1000.id}"
            )
            req_fin_slots.user = self.admin
            resp_fin_slots = patient_emergency_afternoon_slots_api(req_fin_slots)
            self.assertEqual(resp_fin_slots.status_code, 400)
            self.assertIn("upcoming", json.loads(resp_fin_slots.content).get("error", "").lower())

            req_fin_confirm = self.rf.post(
                "/sheduling/scheduling/api/patient-emergency-confirm-reschedule/",
                data=json.dumps({
                    "booking_id": bk_finished_1000.id,
                    "target_slot_id": self.slot_1600.id,
                    "reason": "Late attempt on finished slot",
                }),
                content_type="application/json",
            )
            req_fin_confirm.user = self.admin
            resp_fin_confirm = patient_emergency_confirm_reschedule_api(req_fin_confirm)
            self.assertEqual(resp_fin_confirm.status_code, 400)
            bk_finished_1000.refresh_from_db()
            self.assertEqual(bk_finished_1000.timeslot_id, self.slot_1000.id)

            # 3b. Preview slots & confirm-reschedule blocked for past-date (yesterday) booking
            req_past_slots = self.rf.get(
                f"/sheduling/scheduling/api/patient-emergency-afternoon-slots/?booking_id={bk_yesterday_1730.id}"
            )
            req_past_slots.user = self.admin
            resp_past_slots = patient_emergency_afternoon_slots_api(req_past_slots)
            self.assertEqual(resp_past_slots.status_code, 400)

            req_past_confirm = self.rf.post(
                "/sheduling/scheduling/api/patient-emergency-confirm-reschedule/",
                data=json.dumps({
                    "booking_id": bk_yesterday_1730.id,
                    "target_slot_id": self.slot_1600.id,
                    "reason": "Attempt on past date",
                }),
                content_type="application/json",
            )
            req_past_confirm.user = self.admin
            resp_past_confirm = patient_emergency_confirm_reschedule_api(req_past_confirm)
            self.assertEqual(resp_past_confirm.status_code, 400)
            bk_yesterday_1730.refresh_from_db()
            self.assertEqual(bk_yesterday_1730.timeslot_id, self.slot_1730.id)

            # 4. Future date (tomorrow) allows 6:30 AM booking
            req_tmrw = self.rf.get(
                f"/sheduling/scheduling/api/patient-emergency-filter-treatments/?date={SIM_TOMORROW.isoformat()}"
            )
            req_tmrw.user = self.admin
            resp_tmrw = patient_emergency_filter_treatments_api(req_tmrw)
            self.assertEqual(resp_tmrw.status_code, 200)
            tmrw_data = json.loads(resp_tmrw.content)
            self.assertFalse(tmrw_data["is_past_date"])
            self.assertEqual(tmrw_data["upcoming_count"], 1)
            self.assertTrue(
                next(t for t in tmrw_data["treatments"] if t["booking_id"] == bk_tomorrow_0630.id)["can_reschedule"]
            )
