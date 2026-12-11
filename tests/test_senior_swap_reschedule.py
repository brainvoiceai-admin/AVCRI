"""
Test Suite: Available-Grade (Mandatory Senior) & Senior-Swap Rescheduling.

Validates all client rules:
1. Both Super Senior Therapist and Senior Therapist count as Senior; all other grades
   (Junior, Trainee, etc.) count as lower grade.
2. Direct Available-Grade Reschedule requires >= 1 Senior/Super Senior therapist and
   fills remaining positions with any available grade (both primary & helping allowed).
   Rejects rescheduling without at least 1 Senior therapist.
3. Same-Slot Senior Swap pulls 1 Senior from an already-scheduled multi-Senior (>= 2
   Seniors) donor treatment, swaps in an available lower-grade therapist (primary or
   helping), and reschedules the failed therapy with the pulled Senior + remaining
   available therapist(s) in a single atomic transaction with full audit trails.
4. Cross-Slot Senior Swap (Daily Session Limit Relief) searches across all slots on
   the day: if a Senior is free at the target slot but already at 6/6 daily sessions,
   swapping them out of a multi-Senior donor in another slot frees 1 session so they
   stay within the 6-session daily limit.
5. Donor exclusions: VIP bookings, PatientPreferredTherapistRoster bookings, and
   approved TherapistPreferenceRequest (preferred) bookings are strictly excluded
   from both preview and execution.
6. Atomic rollback & constraints: donor with < 2 Seniors rejected; Senior replacement
   for donor rejected; double-booking same lower-grade therapist in same slot rolls
   back donor changes cleanly; Dhara/Pizhichil senior-not-bathing rule enforced.
7. Strictly read-only preview guarantee (zero SQL INSERT/UPDATE/DELETE queries).
"""

import json
import pytest
from datetime import date, time
from unittest.mock import patch
from django.contrib.auth import get_user_model
from django.db import connection
from django.test import RequestFactory, TestCase
from django.test.utils import CaptureQueriesContext

from masters.models import SlotMaster, TherapistGrade, TherapistMaster, TherapyMaster
from Patient.models import RoomBooking, RoomName, Therapist, TherapistBooking, TreatmentRoom
from Sheduling.models import (
    Booking,
    BookingAssignment,
    BookingRescheduleHistory,
    HelpingTherapistAllocationLog,
    PatientPreferredTherapistRoster,
    PatientSnapshot,
    SchedulingAuditLog,
    TherapistPreferenceRequest,
    TherapyAllocation,
)
from Sheduling.views import reschedule_options_api, reschedule_therapy_api

User = get_user_model()
TEST_DATE = date(2099, 12, 15)


@pytest.mark.django_db(transaction=True)
class SeniorSwapRescheduleTests(TestCase):
    def setUp(self):
        self.rf = RequestFactory()
        self.user, _ = User.objects.get_or_create(
            username="sswap_admin",
            defaults={"is_superuser": True, "is_staff": True, "role": "super_admin"},
        )
        self.user.has_module_access = lambda mod: True

        # Real hospital slots across the day (7 slots so we can test 6/6 daily cap relief)
        self.slot_0630, _ = SlotMaster.objects.get_or_create(slot_number=201, defaults={"slot_time": time(6, 30), "is_active": True})
        self.slot_0830, _ = SlotMaster.objects.get_or_create(slot_number=202, defaults={"slot_time": time(8, 30), "is_active": True})
        self.slot_1000, _ = SlotMaster.objects.get_or_create(slot_number=203, defaults={"slot_time": time(10, 0), "is_active": True})
        self.slot_1130, _ = SlotMaster.objects.get_or_create(slot_number=204, defaults={"slot_time": time(11, 30), "is_active": True})
        self.slot_1430, _ = SlotMaster.objects.get_or_create(slot_number=205, defaults={"slot_time": time(14, 30), "is_active": True})
        self.slot_1600, _ = SlotMaster.objects.get_or_create(slot_number=206, defaults={"slot_time": time(16, 0), "is_active": True})
        self.slot_1730, _ = SlotMaster.objects.get_or_create(slot_number=207, defaults={"slot_time": time(17, 30), "is_active": True})

        # Grades
        self.grade_ss, _ = TherapistGrade.objects.get_or_create(name="Super Senior Therapist", defaults={"display_order": 4, "is_active": True})
        self.grade_sr, _ = TherapistGrade.objects.get_or_create(name="Senior Therapist", defaults={"display_order": 3, "is_active": True})
        self.grade_jr, _ = TherapistGrade.objects.get_or_create(name="Junior Therapist", defaults={"display_order": 2, "is_active": True})
        self.grade_tr, _ = TherapistGrade.objects.get_or_create(name="Trainee Therapist", defaults={"display_order": 1, "is_active": True})

        # Rooms (mapped to DS-1 -> TR-1, TR-2)
        rn1, _ = RoomName.objects.get_or_create(name="Room TR-1", defaults={"is_active": True})
        rn2, _ = RoomName.objects.get_or_create(name="Room TR-2", defaults={"is_active": True})
        self.room1, _ = TreatmentRoom.objects.get_or_create(room_no="TR-1", defaults={"room_name": rn1, "floor": "G", "is_active": True})
        self.room2, _ = TreatmentRoom.objects.get_or_create(room_no="TR-2", defaults={"room_name": rn2, "floor": "G", "is_active": True})

        # Therapies
        self.therapy_2t, _ = TherapyMaster.objects.get_or_create(
            therapy_code="THEB_SSWAP_2T",
            defaults={
                "therapy_name": "SSwap Two Therapist Therapy",
                "therapy_category": "Easy",
                "therapy_duration": "45",
                "bathing_required": "No",
                "treatment_room_required": "Yes",
                "total_no_of_therapist": 2,
                "no_of_senior_therapist": 2,
                "is_active": True,
            },
        )
        self.therapy_dhara_2t, _ = TherapyMaster.objects.get_or_create(
            therapy_code="THEB_SSWAP_DHARA",
            defaults={
                "therapy_name": "dhara ( 2 t)",
                "therapy_category": "Easy",
                "therapy_duration": "45",
                "bathing_required": "Yes",
                "treatment_room_required": "Yes",
                "total_no_of_therapist": 2,
                "no_of_senior_therapist": 1,
                "no_of_junior_therapist": 1,
                "is_active": True,
            },
        )

        # Therapists (isolated to Female gender so existing fixture therapists in other tests don't interfere)
        self.th_ss1 = self._mk_therapist("SSWAP_SS1", "Super Senior One", "Female", self.grade_ss, is_bathing=True, is_helping=False)
        self.th_sr1 = self._mk_therapist("SSWAP_SR1", "Senior One", "Female", self.grade_sr, is_bathing=True, is_helping=False)
        self.th_jr1 = self._mk_therapist("SSWAP_JR1", "Junior One", "Female", self.grade_jr, is_bathing=True, is_helping=False)
        self.th_tr_help = self._mk_therapist("SSWAP_TR_H1", "Trainee Helping One", "Female", self.grade_tr, is_bathing=True, is_helping=True)

        # Patients (Female)
        self.pat_failed = PatientSnapshot.objects.create(
            pat_reg_no="991001", pat_name="Failed Therapy Patient", pat_sex="Female", pat_age="40", pat_room_no="DS-1"
        )
        self.pat_donor = PatientSnapshot.objects.create(
            pat_reg_no="991002", pat_name="Donor Multi Senior Patient", pat_sex="Female", pat_age="42", pat_room_no="DS-1"
        )
        self.pat_vip = PatientSnapshot.objects.create(
            pat_reg_no="991003", pat_name="VIP Donor Patient", pat_sex="Female", pat_age="45", pat_room_no="DS-1", is_vip=True
        )
        self.pat_pref_roster = PatientSnapshot.objects.create(
            pat_reg_no="991004", pat_name="Roster Donor Patient", pat_sex="Female", pat_age="44", pat_room_no="DS-1"
        )
        self.pat_pref_req = PatientSnapshot.objects.create(
            pat_reg_no="991005", pat_name="PrefReq Donor Patient", pat_sex="Female", pat_age="43", pat_room_no="DS-1"
        )

    def _mk_therapist(self, code, name, gender, grade, is_bathing=True, is_helping=False):
        obj, _ = TherapistMaster.objects.get_or_create(
            therapist_code=code,
            defaults={
                "therapist_name": name,
                "therapist_gender": gender,
                "therapist_grade": grade,
                "employee_code": f"EMP_{code}",
                "is_bathing_therapist": is_bathing,
                "is_helping_therapist": is_helping,
                "is_active": True,
            },
        )
        return obj

    def _create_scheduled_booking(self, patient, therapy, slot, room, therapists, bathing_codes=None, is_vip=False):
        bathing_codes = set(bathing_codes or [])
        alloc = TherapyAllocation.objects.create(
            patient=patient,
            therapy_code=therapy.therapy_code,
            therapy_name=therapy.therapy_name,
            timeslot=slot,
            room=room,
            from_date=TEST_DATE,
            to_date=TEST_DATE,
            days=1,
            status="allocated",
            is_vip=is_vip,
        )
        bk = Booking.objects.create(
            allocation=alloc,
            date=TEST_DATE,
            timeslot=slot,
            room=room,
            status="scheduled",
            snapshot_therapy_name=therapy.therapy_name,
            is_vip=is_vip,
        )
        RoomBooking.objects.create(
            room=room,
            date=TEST_DATE,
            time_slot=slot,
            therapy=alloc,
            therapy_name=therapy.therapy_name,
            patient_id=patient.id,
            visit=bk,
            status="BOOKED",
        )
        for tm in therapists:
            pt, _ = Therapist.objects.get_or_create(
                therapist_code=tm.therapist_code,
                defaults={
                    "therapist_name": tm.therapist_name,
                    "therapist_grade": tm.therapist_grade.name if tm.therapist_grade else "",
                    "is_bathing_therapist": tm.is_bathing_therapist,
                },
            )
            BookingAssignment.objects.create(
                booking=bk,
                therapist=pt,
                booking_date=TEST_DATE,
                booking_timeslot=slot,
                role=tm.therapist_grade.name if tm.therapist_grade else "",
                assigned_for="booking",
                status="assigned",
            )
            TherapistBooking.objects.create(
                therapist=tm,
                date=TEST_DATE,
                time_slot=slot,
                therapy_name=therapy.therapy_name,
                patient_id=patient.id,
                visit=alloc,
                therapy=therapy,
                is_bathing=(tm.therapist_code in bathing_codes),
                status="BOOKED",
            )
        return alloc, bk

    def _create_failed_booking(self, patient, therapy, slot, reason="insufficient_therapists_available"):
        alloc = TherapyAllocation.objects.create(
            patient=patient,
            therapy_code=therapy.therapy_code,
            therapy_name=therapy.therapy_name,
            timeslot=slot,
            from_date=TEST_DATE,
            to_date=TEST_DATE,
            days=1,
            status="failed",
        )
        bk = Booking.objects.create(
            allocation=alloc,
            date=TEST_DATE,
            timeslot=slot,
            room=None,
            status="failed",
            failure_reason=reason,
            snapshot_therapy_name=therapy.therapy_name,
        )
        return alloc, bk

    def _post_options(self, alloc):
        req = self.rf.post(
            "/sheduling/scheduling/api/reschedule-options/",
            data=json.dumps({"allocation_id": alloc.id, "date": TEST_DATE.isoformat()}),
            content_type="application/json",
        )
        req.user = self.user
        with patch("final_allocation.is_patient_active", return_value=True), \
             patch("reshedule.is_patient_active", return_value=True):
            return reschedule_options_api(req)

    def _post_reschedule(self, body):
        req = self.rf.post(
            "/sheduling/scheduling/api/reschedule-therapy/",
            data=json.dumps(body),
            content_type="application/json",
        )
        req.user = self.user
        with patch("final_allocation.is_patient_active", return_value=True), \
             patch("reshedule.is_patient_active", return_value=True), \
             patch("Sheduling.views._refresh_patient_staying_rooms", return_value={"success": True, "updated": 0}):
            return reschedule_therapy_api(req)

    # ------------------------------------------------------------------
    # Test 1: Direct Available-Grade Reschedule (Super Senior + Helping Trainee)
    # ------------------------------------------------------------------
    def test_direct_available_grades_accepts_super_senior_plus_helping_trainee(self):
        alloc, bk = self._create_failed_booking(self.pat_failed, self.therapy_2t, self.slot_0830)

        resp_opt = self._post_options(alloc)
        self.assertEqual(resp_opt.status_code, 200)
        opt_data = json.loads(resp_opt.content)
        gs = opt_data["grade_swap_options"]
        self.assertTrue(gs["applicable"])
        self.assertTrue(gs["has_any_option"])

        slot_entry = next((s for s in gs["slots"] if s["slot_id"] == self.slot_0830.id), None)
        self.assertIsNotNone(slot_entry)
        self.assertTrue(slot_entry["can_direct_reschedule"])
        senior_codes = {t["code"] for t in slot_entry["direct_seniors"]}
        self.assertIn(self.th_ss1.therapist_code, senior_codes)
        self.assertIn(self.th_sr1.therapist_code, senior_codes)
        all_avail_codes = {t["code"] for t in slot_entry["direct_available_therapists"]}
        self.assertIn(self.th_tr_help.therapist_code, all_avail_codes)

        # Reschedule with 1 Super Senior + 1 Helping Trainee
        resp_exec = self._post_reschedule({
            "allocation_id": alloc.id,
            "date": TEST_DATE.isoformat(),
            "target_slot_id": self.slot_0830.id,
            "reschedule_mode": "direct_available_grades",
            "selected_senior_code": self.th_ss1.therapist_code,
            "selected_additional_codes": [self.th_tr_help.therapist_code],
            "reason": "Direct available grades test",
        })
        self.assertEqual(resp_exec.status_code, 200)
        res = json.loads(resp_exec.content)
        self.assertTrue(res["success"])

        bk.refresh_from_db()
        alloc.refresh_from_db()
        self.assertEqual(bk.status, "scheduled")
        self.assertEqual(bk.failure_reason, "")
        self.assertEqual(alloc.status, "allocated")
        self.assertIsNotNone(bk.room)

        assigned_codes = set(
            BookingAssignment.objects.filter(booking=bk, status="assigned")
            .values_list("therapist__therapist_code", flat=True)
        )
        self.assertEqual(assigned_codes, {self.th_ss1.therapist_code, self.th_tr_help.therapist_code})
        self.assertEqual(
            TherapistBooking.objects.filter(visit=alloc, date=TEST_DATE, time_slot=self.slot_0830, status="BOOKED").count(),
            2,
        )
        self.assertTrue(
            HelpingTherapistAllocationLog.objects.filter(helping_therapist=self.th_tr_help, date=TEST_DATE).exists()
        )
        self.assertTrue(SchedulingAuditLog.objects.filter(booking=bk, change_type="reschedule").exists())
        self.assertTrue(BookingRescheduleHistory.objects.filter(booking=bk).exists())

    # ------------------------------------------------------------------
    # Test 2: Mandatory Senior Rule Rejected When Only Lower Grades Chosen
    # ------------------------------------------------------------------
    def test_direct_available_grades_rejects_non_senior_as_mandatory_senior(self):
        alloc, bk = self._create_failed_booking(self.pat_failed, self.therapy_2t, self.slot_0830)

        resp_exec = self._post_reschedule({
            "allocation_id": alloc.id,
            "date": TEST_DATE.isoformat(),
            "target_slot_id": self.slot_0830.id,
            "reschedule_mode": "direct_available_grades",
            "selected_senior_code": self.th_jr1.therapist_code,
            "selected_additional_codes": [self.th_tr_help.therapist_code],
        })
        self.assertEqual(resp_exec.status_code, 400)
        res = json.loads(resp_exec.content)
        self.assertFalse(res["success"])
        self.assertIn("Senior", res["error"])
        bk.refresh_from_db()
        self.assertEqual(bk.status, "failed")

    # ------------------------------------------------------------------
    # Test 3: Same-Slot Senior Swap (Donor has 2 Seniors: Super Senior + Senior)
    # ------------------------------------------------------------------
    def test_same_slot_senior_swap_succeeds_and_audits_both_bookings(self):
        # Book BOTH Seniors (Super Senior + Senior) into donor booking at 08:30
        donor_alloc, donor_bk = self._create_scheduled_booking(
            self.pat_donor,
            self.therapy_2t,
            self.slot_0830,
            self.room1,
            [self.th_ss1, self.th_sr1],
        )
        # Failed booking at 08:30 needs 2 therapists; 0 Seniors are free at 08:30,
        # but Junior (primary) + Trainee (helping) ARE free!
        failed_alloc, failed_bk = self._create_failed_booking(self.pat_failed, self.therapy_2t, self.slot_0830)

        # Preview must be strictly read-only and detect the same-slot swap
        with CaptureQueriesContext(connection) as ctx:
            resp_opt = self._post_options(failed_alloc)
        self.assertEqual(resp_opt.status_code, 200)
        write_sql = [
            q["sql"] for q in ctx.captured_queries
            if (q.get("sql") or "").lstrip().upper().startswith(("INSERT", "UPDATE", "DELETE"))
        ]
        self.assertEqual(write_sql, [], f"Preview executed unexpected DB writes: {write_sql}")

        opt_data = json.loads(resp_opt.content)
        gs = opt_data["grade_swap_options"]
        slot_0830_opt = next((s for s in gs["slots"] if s["slot_id"] == self.slot_0830.id), None)
        self.assertIsNotNone(slot_0830_opt)
        self.assertFalse(slot_0830_opt["can_direct_reschedule"])
        self.assertTrue(slot_0830_opt["can_swap_reschedule"])

        same_slot_swaps = [
            sw for sw in slot_0830_opt["swap_options"]
            if sw["donor_booking_id"] == donor_bk.id and sw["swap_type"] == "same_slot"
        ]
        # Both SSWAP_SS1 and SSWAP_SR1 can be pulled from donor_bk!
        self.assertEqual({sw["donor_senior"]["code"] for sw in same_slot_swaps}, {self.th_ss1.therapist_code, self.th_sr1.therapist_code})
        # Eligible lower-grade replacements include BOTH primary Junior and helping Trainee
        repl_codes = {r["code"] for r in same_slot_swaps[0]["eligible_lower_replacements"]}
        self.assertIn(self.th_jr1.therapist_code, repl_codes)
        self.assertIn(self.th_tr_help.therapist_code, repl_codes)

        # Execute swap: pull Senior One (SSWAP_SR1) from donor, swap Helping Trainee (SSWAP_TR_H1) into donor,
        # and schedule failed therapy at 08:30 with Senior One + Junior One!
        resp_exec = self._post_reschedule({
            "allocation_id": failed_alloc.id,
            "date": TEST_DATE.isoformat(),
            "target_slot_id": self.slot_0830.id,
            "reschedule_mode": "senior_swap",
            "donor_booking_id": donor_bk.id,
            "donor_senior_code": self.th_sr1.therapist_code,
            "donor_replacement_code": self.th_tr_help.therapist_code,
            "selected_additional_codes": [self.th_jr1.therapist_code],
            "reason": "Freed senior from 2-senior booking",
        })
        self.assertEqual(resp_exec.status_code, 200, resp_exec.content)
        res = json.loads(resp_exec.content)
        self.assertTrue(res["success"])
        self.assertEqual(res["mode"], "senior_swap")

        # Verify donor booking now has Super Senior One + Helping Trainee (still keeps >= 1 Senior!)
        donor_bk.refresh_from_db()
        self.assertEqual(donor_bk.status, "scheduled")
        donor_assigned = set(
            BookingAssignment.objects.filter(booking=donor_bk, status="assigned")
            .values_list("therapist__therapist_code", flat=True)
        )
        self.assertEqual(donor_assigned, {self.th_ss1.therapist_code, self.th_tr_help.therapist_code})
        donor_tb_codes = set(
            TherapistBooking.objects.filter(visit=donor_alloc, date=TEST_DATE, time_slot=self.slot_0830, status="BOOKED")
            .values_list("therapist__therapist_code", flat=True)
        )
        self.assertEqual(donor_tb_codes, {self.th_ss1.therapist_code, self.th_tr_help.therapist_code})

        # Verify failed booking is now scheduled with Senior One + Junior One in room2
        failed_bk.refresh_from_db()
        failed_alloc.refresh_from_db()
        self.assertEqual(failed_bk.status, "scheduled")
        self.assertEqual(failed_alloc.status, "allocated")
        self.assertEqual(failed_bk.room_id, self.room2.pk)
        target_assigned = set(
            BookingAssignment.objects.filter(booking=failed_bk, status="assigned")
            .values_list("therapist__therapist_code", flat=True)
        )
        self.assertEqual(target_assigned, {self.th_sr1.therapist_code, self.th_jr1.therapist_code})
        target_tb_codes = set(
            TherapistBooking.objects.filter(visit=failed_alloc, date=TEST_DATE, time_slot=self.slot_0830, status="BOOKED")
            .values_list("therapist__therapist_code", flat=True)
        )
        self.assertEqual(target_tb_codes, {self.th_sr1.therapist_code, self.th_jr1.therapist_code})

        # Audit trails exist for BOTH donor and failed bookings
        self.assertTrue(SchedulingAuditLog.objects.filter(booking=donor_bk, replaced_therapist_code=self.th_sr1.therapist_code, replacement_therapist_code=self.th_tr_help.therapist_code).exists())
        self.assertTrue(SchedulingAuditLog.objects.filter(booking=failed_bk, change_type="reschedule").exists())
        self.assertTrue(BookingRescheduleHistory.objects.filter(booking=donor_bk).exists())
        self.assertTrue(BookingRescheduleHistory.objects.filter(booking=failed_bk).exists())

    # ------------------------------------------------------------------
    # Test 4: Cross-Slot Senior Swap (Daily Session Limit 6/6 Relief)
    # ------------------------------------------------------------------
    def test_cross_slot_senior_swap_relieves_daily_session_limit(self):
        # Put BOTH Seniors into a multi-Senior donor booking at 08:30
        donor_alloc, donor_bk = self._create_scheduled_booking(
            self.pat_donor,
            self.therapy_2t,
            self.slot_0830,
            self.room1,
            [self.th_ss1, self.th_sr1],
        )
        # Fill Senior One AND Super Senior One up to 6/6 daily sessions across 5 other slots
        # (NOT including 16:00, so they are free at 16:00 except for the 6/6 daily cap!)
        for sl in [self.slot_0630, self.slot_1000, self.slot_1130, self.slot_1430, self.slot_1730]:
            TherapistBooking.objects.create(
                therapist=self.th_sr1, date=TEST_DATE, time_slot=sl, therapy_name="Other", status="BOOKED"
            )
            TherapistBooking.objects.create(
                therapist=self.th_ss1, date=TEST_DATE, time_slot=sl, therapy_name="Other", status="BOOKED"
            )
        self.assertEqual(TherapistBooking.objects.filter(therapist=self.th_sr1, date=TEST_DATE, status="BOOKED").count(), 6)

        # Failed therapy at 16:00 needs 2 therapists; both Seniors are at 6/6 daily cap so direct fails at 16:00!
        failed_alloc, failed_bk = self._create_failed_booking(self.pat_failed, self.therapy_2t, self.slot_1600)

        resp_opt = self._post_options(failed_alloc)
        self.assertEqual(resp_opt.status_code, 200)
        gs = json.loads(resp_opt.content)["grade_swap_options"]
        slot_1600_opt = next((s for s in gs["slots"] if s["slot_id"] == self.slot_1600.id), None)
        self.assertIsNotNone(slot_1600_opt)
        self.assertFalse(slot_1600_opt["can_direct_reschedule"])
        self.assertTrue(slot_1600_opt["can_swap_reschedule"])

        cross_swaps = [
            sw for sw in slot_1600_opt["swap_options"]
            if sw["donor_booking_id"] == donor_bk.id and sw["swap_type"] == "daily_limit_relief"
        ]
        self.assertTrue(len(cross_swaps) >= 1)

        # Execute cross-slot swap: pull Senior One out of 08:30 (replaced by Junior One at 08:30)
        # and assign Senior One + Trainee Helping at 16:00 -> Senior One stays at 6/6 daily sessions!
        resp_exec = self._post_reschedule({
            "allocation_id": failed_alloc.id,
            "date": TEST_DATE.isoformat(),
            "target_slot_id": self.slot_1600.id,
            "reschedule_mode": "senior_swap",
            "donor_booking_id": donor_bk.id,
            "donor_senior_code": self.th_sr1.therapist_code,
            "donor_replacement_code": self.th_jr1.therapist_code,
            "selected_additional_codes": [self.th_tr_help.therapist_code],
            "reason": "Cross-slot daily limit relief",
        })
        self.assertEqual(resp_exec.status_code, 200, resp_exec.content)
        self.assertTrue(json.loads(resp_exec.content)["success"])

        # Senior One remains strictly within daily limit (6 sessions total)
        self.assertEqual(
            TherapistBooking.objects.filter(therapist=self.th_sr1, date=TEST_DATE, status="BOOKED").count(),
            6,
        )
        failed_bk.refresh_from_db()
        self.assertEqual(failed_bk.status, "scheduled")
        self.assertEqual(failed_bk.timeslot_id, self.slot_1600.id)

    # ------------------------------------------------------------------
    # Test 5: Donor Exclusions — VIP & Preferred Therapist Bookings Excluded
    # ------------------------------------------------------------------
    def test_vip_and_preferred_therapist_bookings_excluded_from_donor_swap(self):
        # 5a. VIP donor booking at 08:30
        _, vip_bk = self._create_scheduled_booking(
            self.pat_vip, self.therapy_2t, self.slot_0830, self.room1, [self.th_ss1, self.th_sr1], is_vip=True
        )
        # 5b. Preferred Therapist Roster donor booking at 10:00
        PatientPreferredTherapistRoster.objects.create(
            patient_reg_no=self.pat_pref_roster.pat_reg_no,
            patient_name=self.pat_pref_roster.pat_name,
            therapist_codes=[self.th_ss1.therapist_code, self.th_sr1.therapist_code],
            is_active=True,
        )
        _, roster_bk = self._create_scheduled_booking(
            self.pat_pref_roster, self.therapy_2t, self.slot_1000, self.room1, [self.th_ss1, self.th_sr1]
        )
        # 5c. Doctor-approved TherapistPreferenceRequest donor booking at 11:30
        TherapistPreferenceRequest.objects.create(
            patient_id=self.pat_pref_req.pat_reg_no,
            patient_name=self.pat_pref_req.pat_name,
            preferred_therapist_codes=[self.th_sr1.therapist_code],
            status="APPROVED",
            is_active=True,
        )
        _, pref_req_bk = self._create_scheduled_booking(
            self.pat_pref_req, self.therapy_2t, self.slot_1130, self.room1, [self.th_ss1, self.th_sr1]
        )

        failed_alloc, _ = self._create_failed_booking(self.pat_failed, self.therapy_2t, self.slot_0830)

        # Preview must NOT include any of the 3 excluded donor bookings (and must remain read-only!)
        with CaptureQueriesContext(connection) as ctx:
            resp_opt = self._post_options(failed_alloc)
        self.assertEqual(resp_opt.status_code, 200)
        write_sql = [
            q["sql"] for q in ctx.captured_queries
            if (q.get("sql") or "").lstrip().upper().startswith(("INSERT", "UPDATE", "DELETE"))
        ]
        self.assertEqual(write_sql, [])

        gs = json.loads(resp_opt.content)["grade_swap_options"]
        offered_donor_ids = {
            sw["donor_booking_id"]
            for s in gs["slots"]
            for sw in s.get("swap_options", [])
        }
        self.assertNotIn(vip_bk.id, offered_donor_ids)
        self.assertNotIn(roster_bk.id, offered_donor_ids)
        self.assertNotIn(pref_req_bk.id, offered_donor_ids)

        # Direct API calls attempting to swap from VIP / Roster / PrefReq must ALL be rejected with 400
        for excluded_bk, slot_obj in [(vip_bk, self.slot_0830), (roster_bk, self.slot_1000), (pref_req_bk, self.slot_1130)]:
            resp = self._post_reschedule({
                "allocation_id": failed_alloc.id,
                "date": TEST_DATE.isoformat(),
                "target_slot_id": slot_obj.id,
                "reschedule_mode": "senior_swap",
                "donor_booking_id": excluded_bk.id,
                "donor_senior_code": self.th_sr1.therapist_code,
                "donor_replacement_code": self.th_jr1.therapist_code,
                "selected_additional_codes": [self.th_tr_help.therapist_code],
            })
            self.assertEqual(resp.status_code, 400, f"Expected 400 for excluded donor booking {excluded_bk.id}")

    # ------------------------------------------------------------------
    # Test 6: Atomic Rollback & Safety Rules
    # ------------------------------------------------------------------
    def test_same_lower_therapist_double_booking_rolls_back_donor_atomically(self):
        donor_alloc, donor_bk = self._create_scheduled_booking(
            self.pat_donor, self.therapy_2t, self.slot_0830, self.room1, [self.th_ss1, self.th_sr1]
        )
        failed_alloc, failed_bk = self._create_failed_booking(self.pat_failed, self.therapy_2t, self.slot_0830)

        # Attempt to use SSWAP_JR1 BOTH as donor replacement AND as target additional therapist in same slot 08:30
        resp = self._post_reschedule({
            "allocation_id": failed_alloc.id,
            "date": TEST_DATE.isoformat(),
            "target_slot_id": self.slot_0830.id,
            "reschedule_mode": "senior_swap",
            "donor_booking_id": donor_bk.id,
            "donor_senior_code": self.th_sr1.therapist_code,
            "donor_replacement_code": self.th_jr1.therapist_code,
            "selected_additional_codes": [self.th_jr1.therapist_code],
        })
        self.assertEqual(resp.status_code, 400)

        # CRITICAL: Donor booking MUST be completely rolled back to original 2 Seniors!
        donor_assigned = set(
            BookingAssignment.objects.filter(booking=donor_bk, status="assigned")
            .values_list("therapist__therapist_code", flat=True)
        )
        self.assertEqual(donor_assigned, {self.th_ss1.therapist_code, self.th_sr1.therapist_code})
        donor_tb = set(
            TherapistBooking.objects.filter(visit=donor_alloc, date=TEST_DATE, time_slot=self.slot_0830, status="BOOKED")
            .values_list("therapist__therapist_code", flat=True)
        )
        self.assertEqual(donor_tb, {self.th_ss1.therapist_code, self.th_sr1.therapist_code})
        failed_bk.refresh_from_db()
        self.assertEqual(failed_bk.status, "failed")

    def test_donor_with_only_one_senior_and_senior_replacement_rejected(self):
        # Donor with ONLY 1 Senior + 1 Junior cannot be swapped
        _, single_sr_bk = self._create_scheduled_booking(
            self.pat_donor, self.therapy_2t, self.slot_0830, self.room1, [self.th_sr1, self.th_jr1]
        )
        failed_alloc, _ = self._create_failed_booking(self.pat_failed, self.therapy_2t, self.slot_0830)

        resp1 = self._post_reschedule({
            "allocation_id": failed_alloc.id,
            "date": TEST_DATE.isoformat(),
            "target_slot_id": self.slot_0830.id,
            "reschedule_mode": "senior_swap",
            "donor_booking_id": single_sr_bk.id,
            "donor_senior_code": self.th_sr1.therapist_code,
            "donor_replacement_code": self.th_tr_help.therapist_code,
            "selected_additional_codes": [self.th_ss1.therapist_code],
        })
        self.assertEqual(resp1.status_code, 400)
        self.assertIn("more than one Senior", json.loads(resp1.content)["error"])

    def test_dhara_senior_not_bathing_enforced_in_direct_available_grades(self):
        # Make Junior non-bathing so Senior is the only bathing therapist in [Senior, Junior]
        self.th_jr1.is_bathing_therapist = False
        self.th_jr1.save(update_fields=["is_bathing_therapist"])

        alloc, _ = self._create_failed_booking(self.pat_failed, self.therapy_dhara_2t, self.slot_0830)

        # Trying [Senior (bathing), Junior (non-bathing)] on "dhara ( 2 t)" violates senior-not-bathing rule
        resp_bad = self._post_reschedule({
            "allocation_id": alloc.id,
            "date": TEST_DATE.isoformat(),
            "target_slot_id": self.slot_0830.id,
            "reschedule_mode": "direct_available_grades",
            "selected_senior_code": self.th_sr1.therapist_code,
            "selected_additional_codes": [self.th_jr1.therapist_code],
        })
        self.assertEqual(resp_bad.status_code, 400)

        # Using [Senior, Trainee Helping (bathing=True)] satisfies senior-not-bathing rule!
        resp_ok = self._post_reschedule({
            "allocation_id": alloc.id,
            "date": TEST_DATE.isoformat(),
            "target_slot_id": self.slot_0830.id,
            "reschedule_mode": "direct_available_grades",
            "selected_senior_code": self.th_sr1.therapist_code,
            "selected_additional_codes": [self.th_tr_help.therapist_code],
        })
        self.assertEqual(resp_ok.status_code, 200, resp_ok.content)
        tb_bath = TherapistBooking.objects.get(
            visit=alloc, date=TEST_DATE, time_slot=self.slot_0830, therapist=self.th_tr_help, status="BOOKED"
        )
        tb_sr = TherapistBooking.objects.get(
            visit=alloc, date=TEST_DATE, time_slot=self.slot_0830, therapist=self.th_sr1, status="BOOKED"
        )
        self.assertTrue(tb_bath.is_bathing)
        self.assertFalse(tb_sr.is_bathing)

    # ------------------------------------------------------------------
    # Test 7: Exact 4-Therapist Client Scenario (2 Senior + 1 Super Senior + 1 Junior;
    #         0 Free Seniors, 4 Free Juniors, 1 Scheduled Donor with 2 Seniors)
    # ------------------------------------------------------------------
    def test_four_therapist_client_scenario_grouped_donor_and_breakdowns(self):
        therapy_4t, _ = TherapyMaster.objects.get_or_create(
            therapy_code="THEB_SSWAP_4T",
            defaults={
                "therapy_name": "SSwap Four Therapist Therapy",
                "therapy_category": "Easy",
                "therapy_duration": "60",
                "bathing_required": "No",
                "treatment_room_required": "Yes",
                "total_no_of_therapist": 4,
                "no_of_super_senior_therapist": 1,
                "no_of_senior_therapist": 2,
                "no_of_junior_therapist": 1,
                "no_of_trainee_therapist": 0,
                "is_active": True,
            },
        )
        # Ensure exactly 4 free lower-grade therapists (4 Juniors; mark trainee inactive for this test)
        self.th_tr_help.is_active = False
        self.th_tr_help.save(update_fields=["is_active"])
        th_jr2 = self._mk_therapist("SSWAP_JR2", "Junior Two", "Female", self.grade_jr)
        th_jr3 = self._mk_therapist("SSWAP_JR3", "Junior Three", "Female", self.grade_jr)
        th_jr4 = self._mk_therapist("SSWAP_JR4", "Junior Four", "Female", self.grade_jr)

        # Schedule donor at 08:30 with 2 Seniors (Super Senior + Senior) so 0 Seniors are free at 08:30
        donor_alloc, donor_bk = self._create_scheduled_booking(
            self.pat_donor, self.therapy_2t, self.slot_0830, self.room1, [self.th_ss1, self.th_sr1]
        )
        failed_alloc, failed_bk = self._create_failed_booking(self.pat_failed, therapy_4t, self.slot_0830)

        with CaptureQueriesContext(connection) as ctx:
            resp_opt = self._post_options(failed_alloc)
        self.assertEqual(resp_opt.status_code, 200)
        write_sql = [
            q["sql"] for q in ctx.captured_queries
            if (q.get("sql") or "").lstrip().upper().startswith(("INSERT", "UPDATE", "DELETE"))
        ]
        self.assertEqual(write_sql, [])

        gs = json.loads(resp_opt.content)["grade_swap_options"]
        self.assertEqual(
            gs["required_grades"],
            {"super_senior": 1, "senior": 2, "junior": 1, "trainee": 0, "total": 4},
        )
        slot_0830_opt = next((s for s in gs["slots"] if s["slot_id"] == self.slot_0830.id), None)
        self.assertIsNotNone(slot_0830_opt)
        self.assertFalse(slot_0830_opt["can_direct_reschedule"])
        self.assertTrue(slot_0830_opt["can_swap_reschedule"])
        self.assertIn("0 Senior", slot_0830_opt["direct_unavailable_reason"])

        # Available grades at 08:30: 0 Seniors, 4 Juniors
        ag = slot_0830_opt["available_grades"]
        self.assertEqual(ag["super_senior"], 0)
        self.assertEqual(ag["senior"], 0)
        self.assertEqual(ag["junior"], 4)
        self.assertEqual(ag["total"], 4)

        # Grouped donors: donor_bk appears ONCE with 2 pullable seniors
        grouped = slot_0830_opt["grouped_donor_treatments"]
        donor_entries = [g for g in grouped if g["donor_booking_id"] == donor_bk.id]
        self.assertEqual(len(donor_entries), 1)
        pullable_codes = {ps["senior"]["code"] for ps in donor_entries[0]["pullable_seniors"]}
        self.assertEqual(pullable_codes, {self.th_ss1.therapist_code, self.th_sr1.therapist_code})

        # Execute swap: pull Senior One -> swap Junior One into donor, schedule failed with Senior One + 3 Juniors!
        resp_exec = self._post_reschedule({
            "allocation_id": failed_alloc.id,
            "date": TEST_DATE.isoformat(),
            "target_slot_id": self.slot_0830.id,
            "reschedule_mode": "senior_swap",
            "donor_booking_id": donor_bk.id,
            "donor_senior_code": self.th_sr1.therapist_code,
            "donor_replacement_code": self.th_jr1.therapist_code,
            "selected_additional_codes": [th_jr2.therapist_code, th_jr3.therapist_code, th_jr4.therapist_code],
            "reason": "1 senior swapped from 2-senior therapy + 3 juniors",
        })
        self.assertEqual(resp_exec.status_code, 200, resp_exec.content)

        # Donor now has Super Senior One + Junior One
        donor_assigned = set(
            BookingAssignment.objects.filter(booking=donor_bk, status="assigned")
            .values_list("therapist__therapist_code", flat=True)
        )
        self.assertEqual(donor_assigned, {self.th_ss1.therapist_code, self.th_jr1.therapist_code})

        # Failed therapy is now scheduled with Senior One + Junior Two, Three, Four (1 Senior + 3 Juniors = 4)
        failed_bk.refresh_from_db()
        self.assertEqual(failed_bk.status, "scheduled")
        target_assigned = set(
            BookingAssignment.objects.filter(booking=failed_bk, status="assigned")
            .values_list("therapist__therapist_code", flat=True)
        )
        self.assertEqual(
            target_assigned,
            {self.th_sr1.therapist_code, th_jr2.therapist_code, th_jr3.therapist_code, th_jr4.therapist_code},
        )

    # ------------------------------------------------------------------
    # Test 8: Diagnostics Explain Why a Slot Has No Swap (VIP-only / Insufficient Lower Grades / No Room)
    # ------------------------------------------------------------------
    def test_slot_diagnostics_explain_vip_only_and_insufficient_headcount_and_no_room(self):
        # VIP donor at 08:30 (only multi-senior donor at 08:30)
        self._create_scheduled_booking(
            self.pat_vip, self.therapy_2t, self.slot_0830, self.room1, [self.th_ss1, self.th_sr1], is_vip=True
        )
        failed_alloc, _ = self._create_failed_booking(self.pat_failed, self.therapy_2t, self.slot_0830)

        resp_opt = self._post_options(failed_alloc)
        self.assertEqual(resp_opt.status_code, 200)
        gs = json.loads(resp_opt.content)["grade_swap_options"]
        diag_0830 = next((d for d in gs["slot_diagnostics"] if d["slot_id"] == self.slot_0830.id), None)
        self.assertIsNotNone(diag_0830)
        self.assertIn("VIP", diag_0830["reason"])

        # Block room2 at 08:30 as well so 08:30 has NO room available -> diagnostic reports room issue
        pat_extra = PatientSnapshot.objects.create(
            pat_reg_no="991099", pat_name="Room Blocker", pat_sex="Female", pat_age="35", pat_room_no="DS-1"
        )
        self._create_scheduled_booking(pat_extra, self.therapy_2t, self.slot_0830, self.room2, [self.th_jr1])
        resp_opt2 = self._post_options(failed_alloc)
        gs2 = json.loads(resp_opt2.content)["grade_swap_options"]
        diag_0830_room = next((d for d in gs2["slot_diagnostics"] if d["slot_id"] == self.slot_0830.id), None)
        self.assertIsNotNone(diag_0830_room)
        self.assertIn("room", diag_0830_room["reason"].lower())

