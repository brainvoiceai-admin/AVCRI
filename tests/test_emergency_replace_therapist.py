"""
CP-0 Test Suite: Emergency Therapist Replacement API.

Verifies:
1. action_type='replace' swaps the therapist in both BookingAssignment and TherapistBooking,
   updates bathing designation, records SchedulingAuditLog, and leaves other bookings untouched.
2. action_type='bathing_only' reassigns is_bathing within the assigned crew.
3. Missing or short (<3 char) reason is rejected with HTTP 400.
"""
import json
import pytest
from datetime import date, time
from django.test import TestCase, RequestFactory
from django.contrib.auth import get_user_model

from masters.models import SlotMaster, TherapistGrade, TherapistMaster, TherapyMaster
from Patient.models import TreatmentRoom, RoomName, TherapistBooking, Therapist as PatientTherapist
from Sheduling.models import PatientSnapshot, TherapyAllocation, Booking, BookingAssignment, SchedulingAuditLog
from Sheduling.views import (
    _batch_compute_booking_rescheduled_map,
    _is_booking_rescheduled,
    emergency_available_therapists_api,
    emergency_filter_treatments_api,
    emergency_replace_therapist_api,
    patient_emergency_afternoon_slots_api,
    patient_emergency_confirm_reschedule_api,
    patient_emergency_filter_treatments_api,
    therapy_change_log_api,
)

User = get_user_model()
TEST_DATE = date(2099, 12, 2)


@pytest.mark.django_db(transaction=True)
class EmergencyReplaceTherapistTests(TestCase):
    def setUp(self):
        self.rf = RequestFactory()
        self.user, _ = User.objects.get_or_create(
            username="cp0_emg_admin",
            defaults={"is_superuser": True, "is_staff": True, "role": "super_admin"},
        )
        self.user.has_module_access = lambda mod: True
        self.slot_0830, _ = SlotMaster.objects.get_or_create(
            slot_number=1, defaults={"slot_time": time(8, 30), "is_active": True}
        )
        self.grade, _ = TherapistGrade.objects.get_or_create(
            name="Senior Therapist", defaults={"display_order": 1, "is_active": True}
        )
        self.th_a, _ = TherapistMaster.objects.get_or_create(
            therapist_code="TH_CP0_EM1",
            defaults={
                "therapist_name": "Emg Therapist A",
                "therapist_gender": "Male",
                "therapist_grade": self.grade,
                "employee_code": "EMP_CP0_EM1",
                "is_bathing_therapist": True,
                "is_active": True,
            },
        )
        self.th_b, _ = TherapistMaster.objects.get_or_create(
            therapist_code="TH_CP0_EM2",
            defaults={
                "therapist_name": "Emg Therapist B",
                "therapist_gender": "Male",
                "therapist_grade": self.grade,
                "employee_code": "EMP_CP0_EM2",
                "is_bathing_therapist": True,
                "is_active": True,
            },
        )
        self.th_c, _ = TherapistMaster.objects.get_or_create(
            therapist_code="TH_CP0_EM3",
            defaults={
                "therapist_name": "Emg Therapist C",
                "therapist_gender": "Male",
                "therapist_grade": self.grade,
                "employee_code": "EMP_CP0_EM3",
                "is_bathing_therapist": True,
                "is_active": True,
            },
        )
        for tm in (self.th_a, self.th_b, self.th_c):
            PatientTherapist.objects.get_or_create(
                therapist_code=tm.therapist_code,
                defaults={
                    "therapist_name": tm.therapist_name,
                    "therapist_grade": "Senior Therapist",
                    "is_bathing_therapist": True,
                },
            )
        rn1, _ = RoomName.objects.get_or_create(name="Room TR-1", defaults={"is_active": True})
        self.room1, _ = TreatmentRoom.objects.get_or_create(
            room_no="TR-1", defaults={"room_name": rn1, "floor": "G", "is_active": True}
        )
        self.therapy, _ = TherapyMaster.objects.get_or_create(
            therapy_code="THEB_CP0_EM",
            defaults={
                "therapy_name": "CP0 Emergency Replace Therapy",
                "therapy_category": "Medium",
                "therapy_duration": "45",
                "bathing_required": "Yes",
                "treatment_room_required": "Yes",
                "total_no_of_therapist": 2,
                "no_of_senior_therapist": 2,
                "is_active": True,
            },
        )
        self.patient = PatientSnapshot.objects.create(
            pat_reg_no="880020", pat_name="Emergency Replace Patient",
            pat_sex="Male", pat_age="42", pat_room_no="DS-1",
        )
        self.alloc = TherapyAllocation.objects.create(
            patient=self.patient, therapy_code=self.therapy.therapy_code,
            therapy_name=self.therapy.therapy_name, timeslot=self.slot_0830,
            room=self.room1, from_date=TEST_DATE, to_date=TEST_DATE, days=1, status="allocated",
        )
        self.booking = Booking.objects.create(
            allocation=self.alloc, date=TEST_DATE, timeslot=self.slot_0830,
            room=self.room1, status="scheduled", snapshot_therapy_name=self.therapy.therapy_name,
        )
        BookingAssignment.objects.create(
            booking=self.booking, therapist_id=self.th_a.therapist_code, status="assigned"
        )
        BookingAssignment.objects.create(
            booking=self.booking, therapist_id=self.th_b.therapist_code, status="assigned"
        )
        TherapistBooking.objects.create(
            therapist=self.th_a, date=TEST_DATE, time_slot=self.slot_0830,
            therapy_name=self.therapy.therapy_name, patient_id=self.patient.id,
            visit=self.alloc, status="BOOKED", is_bathing=True,
        )
        TherapistBooking.objects.create(
            therapist=self.th_b, date=TEST_DATE, time_slot=self.slot_0830,
            therapy_name=self.therapy.therapy_name, patient_id=self.patient.id,
            visit=self.alloc, status="BOOKED", is_bathing=False,
        )

    def test_short_reason_rejected(self):
        req = self.rf.post(
            "/sheduling/scheduling/api/emergency-replace-therapist/",
            data=json.dumps({
                "booking_id": self.booking.id,
                "replaced_therapist_code": self.th_a.therapist_code,
                "replacement_therapist_code": self.th_c.therapist_code,
                "reason": "no",
            }),
            content_type="application/json",
        )
        req.user = self.user
        resp = emergency_replace_therapist_api(req)
        self.assertEqual(resp.status_code, 400)

    def test_bathing_only_reassignment_updates_flag_and_audits(self):
        req = self.rf.post(
            "/sheduling/scheduling/api/emergency-replace-therapist/",
            data=json.dumps({
                "action_type": "bathing_only",
                "booking_id": self.booking.id,
                "bathing_therapist_code": self.th_b.therapist_code,
                "reason": "Swap bathing therapist within team",
            }),
            content_type="application/json",
        )
        req.user = self.user
        resp = emergency_replace_therapist_api(req)
        self.assertEqual(resp.status_code, 200)
        self.assertFalse(
            TherapistBooking.objects.get(
                therapist=self.th_a, date=TEST_DATE, time_slot=self.slot_0830, status="BOOKED"
            ).is_bathing
        )
        self.assertTrue(
            TherapistBooking.objects.get(
                therapist=self.th_b, date=TEST_DATE, time_slot=self.slot_0830, status="BOOKED"
            ).is_bathing
        )
        self.assertTrue(
            SchedulingAuditLog.objects.filter(
                booking=self.booking, change_type="bathing_reassignment"
            ).exists()
        )
        # Patient's Change Log button flag & Therapy Change Log API must reflect the bathing swap
        self.assertTrue(_is_booking_rescheduled(self.booking))
        self.assertTrue(_batch_compute_booking_rescheduled_map([self.booking]).get(self.booking.id))

        cl_req = self.rf.get(
            f"/sheduling/scheduling/api/therapy-change-log/?allocation_id={self.alloc.id}&booking_id={self.booking.id}&date={TEST_DATE.isoformat()}"
        )
        cl_req.user = self.user
        cl_resp = therapy_change_log_api(cl_req)
        self.assertEqual(cl_resp.status_code, 200)
        cl_data = json.loads(cl_resp.content)
        self.assertEqual(len(cl_data["change_log"]), 1)
        entry = cl_data["change_log"][0]
        self.assertIn("Swap bathing therapist within team", entry["reason"])
        by_field = {c["field"]: c for c in entry["changes"]}
        self.assertIn("Bathing Therapist", by_field)
        self.assertEqual(by_field["Bathing Therapist"]["before"], self.th_a.therapist_name)
        self.assertEqual(by_field["Bathing Therapist"]["after"], self.th_b.therapist_name)
        self.assertTrue(by_field["Bathing Therapist"]["changed"])
        self.assertIn(f"*{self.th_a.therapist_name} (Bathing)", by_field["Therapist(s)"]["before"])
        self.assertIn(f"*{self.th_b.therapist_name} (Bathing)", by_field["Therapist(s)"]["after"])
        self.assertFalse(by_field["Therapist(s)"]["changed"])

        # Clearing bathing therapist within the group must also appear in the patient's change log
        req_clear = self.rf.post(
            "/sheduling/scheduling/api/emergency-replace-therapist/",
            data=json.dumps({
                "action_type": "bathing_only",
                "booking_id": self.booking.id,
                "bathing_therapist_code": "",
                "reason": "Remove bathing designation",
            }),
            content_type="application/json",
        )
        req_clear.user = self.user
        resp_clear = emergency_replace_therapist_api(req_clear)
        self.assertEqual(resp_clear.status_code, 200)

        cl_resp2 = therapy_change_log_api(cl_req)
        self.assertEqual(cl_resp2.status_code, 200)
        cl_data2 = json.loads(cl_resp2.content)
        self.assertEqual(len(cl_data2["change_log"]), 2)
        latest_by_field = {c["field"]: c for c in cl_data2["change_log"][0]["changes"]}
        self.assertEqual(latest_by_field["Bathing Therapist"]["before"], self.th_b.therapist_name)
        self.assertEqual(latest_by_field["Bathing Therapist"]["after"], "None")
        self.assertTrue(latest_by_field["Bathing Therapist"]["changed"])

    def test_replace_therapist_swaps_assignment_and_booking(self):
        req = self.rf.post(
            "/sheduling/scheduling/api/emergency-replace-therapist/",
            data=json.dumps({
                "action_type": "replace",
                "booking_id": self.booking.id,
                "replaced_therapist_code": self.th_a.therapist_code,
                "replacement_therapist_code": self.th_c.therapist_code,
                "bathing_therapist_code": self.th_c.therapist_code,
                "reason": "Sudden medical leave",
            }),
            content_type="application/json",
        )
        req.user = self.user
        resp = emergency_replace_therapist_api(req)
        self.assertEqual(resp.status_code, 200)

        active_codes = set(
            BookingAssignment.objects.filter(booking=self.booking, status="assigned")
            .values_list("therapist_id", flat=True)
        )
        self.assertEqual(active_codes, {self.th_b.therapist_code, self.th_c.therapist_code})
        self.assertTrue(
            TherapistBooking.objects.filter(
                therapist=self.th_c, date=TEST_DATE, time_slot=self.slot_0830, status="BOOKED", is_bathing=True
            ).exists()
        )
        self.assertFalse(
            TherapistBooking.objects.filter(
                therapist=self.th_a, date=TEST_DATE, time_slot=self.slot_0830, status="BOOKED"
            ).exists()
        )

    def test_emergency_filter_treatments_orders_slots_from_0630_chronologically(self):
        slot_0630, _ = SlotMaster.objects.get_or_create(
            slot_number=11, slot_time=time(6, 30), defaults={"is_active": True}
        )
        slot_1430, _ = SlotMaster.objects.get_or_create(
            slot_number=12, slot_time=time(14, 30), defaults={"is_active": True}
        )
        alloc_early = TherapyAllocation.objects.create(
            patient=self.patient,
            therapy_code=self.therapy.therapy_code,
            therapy_name=self.therapy.therapy_name,
            from_date=TEST_DATE,
            to_date=TEST_DATE,
            days=1,
            timeslot=slot_0630,
            status="allocated",
        )
        bk_0630 = Booking.objects.create(
            allocation=alloc_early,
            date=TEST_DATE,
            timeslot=slot_0630,
            status="scheduled",
            snapshot_therapy_name=self.therapy.therapy_name,
        )
        BookingAssignment.objects.create(
            booking=bk_0630, therapist_id=self.th_a.therapist_code, role="Senior Therapist", status="assigned"
        )
        alloc_pm = TherapyAllocation.objects.create(
            patient=self.patient,
            therapy_code=self.therapy.therapy_code,
            therapy_name=self.therapy.therapy_name,
            from_date=TEST_DATE,
            to_date=TEST_DATE,
            days=1,
            timeslot=slot_1430,
            status="allocated",
        )
        bk_1430 = Booking.objects.create(
            allocation=alloc_pm,
            date=TEST_DATE,
            timeslot=slot_1430,
            status="scheduled",
            snapshot_therapy_name=self.therapy.therapy_name,
        )
        BookingAssignment.objects.create(
            booking=bk_1430, therapist_id=self.th_b.therapist_code, role="Senior Therapist", status="assigned"
        )

        req = self.rf.get(f"/sheduling/scheduling/api/emergency-filter-treatments/?date={TEST_DATE.isoformat()}")
        req.user = self.user
        resp = emergency_filter_treatments_api(req)
        self.assertEqual(resp.status_code, 200)
        slots = [t["timeslot"] for t in json.loads(resp.content)["treatments"]]
        self.assertEqual(slots, ["06:30 AM", "08:30 AM", "02:30 PM"])

    def test_emergency_rescheduling_rejects_past_dates(self):
        from datetime import timedelta
        from django.utils import timezone

        yesterday = timezone.localdate() - timedelta(days=1)
        past_alloc = TherapyAllocation.objects.create(
            patient=self.patient,
            therapy_code=self.therapy.therapy_code,
            therapy_name=self.therapy.therapy_name,
            from_date=yesterday,
            to_date=yesterday,
            days=1,
            timeslot=self.slot_0830,
            status="allocated",
        )
        past_bk = Booking.objects.create(
            allocation=past_alloc,
            date=yesterday,
            timeslot=self.slot_0830,
            status="scheduled",
            snapshot_therapy_name=self.therapy.therapy_name,
        )
        BookingAssignment.objects.create(
            booking=past_bk, therapist_id=self.th_a.therapist_code, role="Senior Therapist", status="assigned"
        )

        for view_fn, req in (
            (emergency_filter_treatments_api, self.rf.get(f"/sheduling/scheduling/api/emergency-filter-treatments/?date={yesterday.isoformat()}")),
            (emergency_available_therapists_api, self.rf.get(f"/sheduling/scheduling/api/emergency-available-therapists/?booking_id={past_bk.id}")),
            (
                emergency_replace_therapist_api,
                self.rf.post(
                    "/sheduling/scheduling/api/emergency-replace-therapist/",
                    data=json.dumps({
                        "action_type": "replace",
                        "booking_id": past_bk.id,
                        "replaced_therapist_code": self.th_a.therapist_code,
                        "replacement_therapist_code": self.th_c.therapist_code,
                        "reason": "Past test",
                    }),
                    content_type="application/json",
                ),
            ),
            (patient_emergency_filter_treatments_api, self.rf.get(f"/sheduling/scheduling/api/patient-emergency-filter-treatments/?date={yesterday.isoformat()}")),
            (patient_emergency_afternoon_slots_api, self.rf.get(f"/sheduling/scheduling/api/patient-emergency-afternoon-slots/?booking_id={past_bk.id}")),
            (
                patient_emergency_confirm_reschedule_api,
                self.rf.post(
                    "/sheduling/scheduling/api/patient-emergency-confirm/",
                    data=json.dumps({"booking_id": past_bk.id, "target_slot_id": self.slot_0830.id}),
                    content_type="application/json",
                ),
            ),
        ):
            req.user = self.user
            res = view_fn(req)
            self.assertEqual(res.status_code, 400, f"{view_fn.__name__} did not reject past date")
            self.assertIn("past dates", json.loads(res.content).get("error", "").lower())

    def test_scheduled_header_has_equal_sized_four_action_buttons(self):
        from pathlib import Path

        html = Path("templates/dashboards/scheduling/scheduling.html").read_text(encoding="utf-8")
        self.assertIn("grid-template-columns: repeat(4, minmax(200px, 1fr))", html)
        self.assertIn("Therapist Rescheduling", html)
        self.assertIn("Patient Rescheduling", html)
        self.assertIn("Export to Excel", html)
        self.assertIn("Print to PDF", html)
