"""
Regression tests for Therapist Availability Dashboard and Therapist Distribution
(Difficulty) Dashboard accuracy fixes.

Covers:
1. Therapist Availability Dashboard:
   - On-Leave API excludes inactive therapists and helping therapists (by default),
     deduplicates therapists appearing in multiple leave categories (e.g., Week Off +
     Emergency Leave), and respects leave_type filter for Deputed records.
   - Available (whole-day) + Full-Day On Leave == Active Primary Therapists.
   - Half-day Emergency Leave remains available in whole-day total (with half_day_leave_count),
     is excluded only from the leave half's time slots, and is flagged is_half_day=True on Leave API.
   - Stale TherapistBooking(BOOKED) rows belonging to failed bookings or cancelled allocations
     do NOT reduce slot availability, while standalone bookings (visit=None) still block.
   - Therapists who already have >= 6 active sessions on the target date are excluded from
     slot-wise availability.
   - get_time_slots_api excludes dedicated Vamanam (< 06:30) slots by default.
   - get_therapy_data_api exposes patient_age & required_therapist_gender (applying the
     pediatric < 5 years -> Female therapist rule), excludes cancelled allocations, and
     supports status=completed.
2. Therapist Distribution (Difficulty) Dashboard:
   - Includes scheduled, in_progress, and completed bookings in both top and bottom charts;
     excludes draft bookings, failed bookings, and cancelled allocations.
   - Excludes nurse treatments and 0-therapist treatments from bottom scheduled treatment counts.
   - Resolves stale allocation.therapy_code via therapy_name so top assignments and bottom
     requirements agree 1:1.
   - Accounts for wheelchair extra bathing_therapists_count via 'additional' requirement count.
   - Does NOT default missing TherapistMaster gender to 'Male'.
"""
import json
from datetime import date, time, timedelta
from unittest.mock import MagicMock, patch
import pytest
from django.test import TestCase, RequestFactory

from authentication.models import CustomUser, Module
from masters.models import (
    EmergencyLeave,
    SlotMaster,
    TherapistDeputation,
    TherapistGrade,
    TherapistLeaveMaster,
    TherapistMaster,
    TherapyMaster,
    NurseTreatmentMaster,
)
from Patient.models import Therapist, TherapistBooking
from Sheduling.availability_views import (
    get_available_therapists_api,
    get_therapist_required_summary_api,
    get_therapists_on_leave_api,
    get_time_slots_api,
)
from Sheduling.models import Booking, BookingAssignment, PatientSnapshot, TherapyAllocation
from Sheduling.therapist_views import get_therapist_difficulty_data
from Sheduling.views import get_therapy_data_api


@pytest.mark.django_db
class TestTherapistAvailabilityDashboardFixes(TestCase):
    def setUp(self):
        self.rf = RequestFactory()
        self.user = CustomUser.objects.create_superuser(
            username="avail_test_admin",
            email="avail_test_admin@example.com",
            password="testpassword123",
            role="super_admin",
        )
        Module.objects.get_or_create(
            name="therapy_scheduling",
            defaults={
                "display_name": "Therapy Scheduling",
                "url_name": "therapy_scheduling",
                "url_path": "/sheduling/",
                "is_active": True,
            },
        )
        # Monday
        self.target_date = date(2099, 10, 12)
        self.grade_sr = TherapistGrade.objects.create(
            name="Senior Therapist", display_order=2, is_active=True
        )
        self.grade_jr = TherapistGrade.objects.create(
            name="Junior Therapist", display_order=3, is_active=True
        )

        # Standard slots + Vamanam slots
        self.slot_vam = SlotMaster.objects.create(
            slot_number=98, slot_name="Vamanam Slot (05:00 AM)", slot_time=time(5, 0), is_active=True
        )
        self.slot_1 = SlotMaster.objects.create(
            slot_number=1, slot_name="Slot 1", slot_time=time(6, 30), is_vamanam_slot=True, is_active=True
        )
        self.slot_2 = SlotMaster.objects.create(
            slot_number=2, slot_name="Slot 2", slot_time=time(8, 30), is_active=True
        )
        self.slot_3 = SlotMaster.objects.create(
            slot_number=3, slot_name="Slot 3", slot_time=time(10, 0), is_active=True
        )
        self.slot_4 = SlotMaster.objects.create(
            slot_number=4, slot_name="Slot 4", slot_time=time(11, 30), is_active=True
        )
        self.slot_5 = SlotMaster.objects.create(
            slot_number=5, slot_name="Slot 5", slot_time=time(14, 30), is_active=True
        )
        self.slot_6 = SlotMaster.objects.create(
            slot_number=6, slot_name="Slot 6", slot_time=time(16, 0), is_active=True
        )
        self.slot_7 = SlotMaster.objects.create(
            slot_number=7, slot_name="Slot 7", slot_time=time(17, 30), is_active=True
        )

        # Active primary therapists (5 total: 3 Female, 2 Male)
        self.th_f1 = TherapistMaster.objects.create(
            therapist_code="AV_F1", therapist_name="Female Active 1",
            therapist_gender="Female", therapist_grade=self.grade_sr,
            employee_code="E_AV_F1", is_active=True, is_helping_therapist=False,
        )
        self.th_f2 = TherapistMaster.objects.create(
            therapist_code="AV_F2", therapist_name="Female Active 2",
            therapist_gender="Female", therapist_grade=self.grade_jr,
            employee_code="E_AV_F2", is_active=True, is_helping_therapist=False,
        )
        self.th_f3 = TherapistMaster.objects.create(
            therapist_code="AV_F3", therapist_name="Female HalfDay 3",
            therapist_gender="Female", therapist_grade=self.grade_jr,
            employee_code="E_AV_F3", is_active=True, is_helping_therapist=False,
        )
        self.th_m1 = TherapistMaster.objects.create(
            therapist_code="AV_M1", therapist_name="Male Active 1",
            therapist_gender="Male", therapist_grade=self.grade_sr,
            employee_code="E_AV_M1", is_active=True, is_helping_therapist=False,
        )
        self.th_m2 = TherapistMaster.objects.create(
            therapist_code="AV_M2", therapist_name="Male Deputed 2",
            therapist_gender="Male", therapist_grade=self.grade_jr,
            employee_code="E_AV_M2", is_active=True, is_helping_therapist=False,
        )
        # Inactive therapist & Helping therapist (must NOT inflate primary leave counts)
        self.th_inactive = TherapistMaster.objects.create(
            therapist_code="AV_INACT", therapist_name="Inactive Therapist",
            therapist_gender="Female", therapist_grade=self.grade_jr,
            employee_code="E_AV_INACT", is_active=False, is_helping_therapist=False,
        )
        self.th_helping = TherapistMaster.objects.create(
            therapist_code="AV_HELP", therapist_name="Helping Therapist",
            therapist_gender="Female", therapist_grade=self.grade_jr,
            employee_code="E_AV_HELP", is_active=True, is_helping_therapist=True,
        )

    def _get(self, view_fn, path):
        req = self.rf.get(path)
        req.user = self.user
        resp = view_fn(req)
        self.assertEqual(resp.status_code, 200)
        return json.loads(resp.content)

    def test_on_leave_deduplication_active_filter_deputed_filter_and_half_day(self):
        ds = self.target_date.isoformat()
        dow = self.target_date.weekday()

        # F2 has BOTH Week Off AND full-day Emergency Leave (must appear ONCE, combined)
        TherapistLeaveMaster.objects.create(therapist=self.th_f2, leave_day=dow, is_active=True)
        EmergencyLeave.objects.create(
            therapist=self.th_f2, employee_code=self.th_f2.employee_code,
            from_date=self.target_date, to_date=self.target_date,
            leave_type="Sick", is_half_day=False,
        )
        # Inactive & helping therapists on leave (must be excluded from primary leave list)
        TherapistLeaveMaster.objects.create(therapist=self.th_inactive, leave_day=dow, is_active=True)
        EmergencyLeave.objects.create(
            therapist=self.th_helping, employee_code=self.th_helping.employee_code,
            from_date=self.target_date, to_date=self.target_date,
            leave_type="Casual", is_half_day=False,
        )
        # F3 has Half-Day Forenoon Emergency Leave (available in afternoon + in whole-day total)
        EmergencyLeave.objects.create(
            therapist=self.th_f3, employee_code=self.th_f3.employee_code,
            from_date=self.target_date, to_date=self.target_date,
            leave_type="Casual", is_half_day=True, half_day_session="Forenoon",
        )
        # M2 is Deputed
        TherapistDeputation.objects.create(
            therapist=self.th_m2, destination="Branch Clinic",
            start_date=self.target_date, duration_days=2, end_date=self.target_date,
            status="approved",
        )

        # 1) leave_type=all -> 3 unique active primary therapists (F2 combined, F3 half-day, M2 deputed)
        all_leaves = self._get(
            get_therapists_on_leave_api,
            f"/sheduling/therapist-availability/api/therapists-on-leave/?date={ds}&gender=all&leave_type=all",
        )
        self.assertEqual(all_leaves["total_count"], 3)
        self.assertEqual(all_leaves["full_day_count"], 2)
        self.assertEqual(all_leaves["half_day_count"], 1)
        by_id = {x["id"]: x for x in all_leaves["leaves"]}
        self.assertNotIn(self.th_inactive.pk, by_id)
        self.assertNotIn(self.th_helping.pk, by_id)
        self.assertEqual(by_id[self.th_f2.pk]["leave_type"], "Week Off + Emergency Leave")
        self.assertFalse(by_id[self.th_f2.pk]["is_half_day"])
        self.assertTrue(by_id[self.th_f3.pk]["is_half_day"])
        self.assertEqual(by_id[self.th_f3.pk]["half_day_session"], "Forenoon")
        self.assertEqual(by_id[self.th_m2.pk]["leave_type"], "Deputed")

        # 2) leave_type=week_off must NOT include Deputed or Emergency-only
        wo = self._get(
            get_therapists_on_leave_api,
            f"/sheduling/therapist-availability/api/therapists-on-leave/?date={ds}&gender=all&leave_type=week_off",
        )
        self.assertEqual([x["id"] for x in wo["leaves"]], [self.th_f2.pk])

        # 3) leave_type=deputed returns ONLY Deputed
        dep = self._get(
            get_therapists_on_leave_api,
            f"/sheduling/therapist-availability/api/therapists-on-leave/?date={ds}&gender=all&leave_type=deputed",
        )
        self.assertEqual([x["id"] for x in dep["leaves"]], [self.th_m2.pk])

        # 4) Header total available: F1, F3 (half-day), M1 = 3. Plus full_day_count (2) == 5 active primary!
        avail_all = self._get(
            get_available_therapists_api,
            f"/sheduling/therapist-availability/api/available-therapists/?date={ds}&gender=all",
        )
        self.assertEqual(avail_all["total_count"], 3)
        self.assertEqual(avail_all["half_day_leave_count"], 1)
        self.assertEqual(avail_all["total_count"] + all_leaves["full_day_count"], 5)

        # 5) Slot-wise half-day check: F3 unavailable in Forenoon (08:30), available in Afternoon (14:30)
        avail_fn = self._get(
            get_available_therapists_api,
            f"/sheduling/therapist-availability/api/available-therapists/?date={ds}&gender=female&time=08:30",
        )
        self.assertEqual({t["id"] for t in avail_fn["therapists"]}, {self.th_f1.pk})

        avail_an = self._get(
            get_available_therapists_api,
            f"/sheduling/therapist-availability/api/available-therapists/?date={ds}&gender=female&time=14:30",
        )
        self.assertEqual({t["id"] for t in avail_an["therapists"]}, {self.th_f1.pk, self.th_f3.pk})

    def test_stale_failed_cancelled_therapist_bookings_ignored_and_6_session_cap_enforced(self):
        ds = self.target_date.isoformat()
        ps = PatientSnapshot.objects.create(
            pat_reg_no="99001", pat_name="Test Patient", pat_sex="F", pat_age="35"
        )
        # Failed booking with stale TherapistBooking(BOOKED) for F1 at 10:00
        alloc_fail = TherapyAllocation.objects.create(
            patient=ps, therapy_code="T1", therapy_name="Abhyanga",
            from_date=self.target_date, to_date=self.target_date, days=1, status="active",
        )
        Booking.objects.create(
            allocation=alloc_fail, date=self.target_date, timeslot=self.slot_3, status="failed"
        )
        TherapistBooking.objects.create(
            therapist=self.th_f1, date=self.target_date, time_slot=self.slot_3,
            status="BOOKED", visit=alloc_fail,
        )

        # Cancelled allocation with stale TherapistBooking(BOOKED) for F2 at 10:00
        alloc_canc = TherapyAllocation.objects.create(
            patient=ps, therapy_code="T2", therapy_name="Shirodhara",
            from_date=self.target_date, to_date=self.target_date, days=1, status="cancelled",
        )
        Booking.objects.create(
            allocation=alloc_canc, date=self.target_date, timeslot=self.slot_3, status="scheduled"
        )
        TherapistBooking.objects.create(
            therapist=self.th_f2, date=self.target_date, time_slot=self.slot_3,
            status="BOOKED", visit=alloc_canc,
        )

        # Standalone booking (visit=None) for F3 at 10:00 -> MUST still block F3
        TherapistBooking.objects.create(
            therapist=self.th_f3, date=self.target_date, time_slot=self.slot_3,
            status="BOOKED", visit=None,
        )

        # M1 has 6 active scheduled bookings across slots 1..6 -> capped at slot 7 (17:30)!
        for sl in [self.slot_1, self.slot_2, self.slot_3, self.slot_4, self.slot_5, self.slot_6]:
            a_cap = TherapyAllocation.objects.create(
                patient=ps, therapy_code="T_CAP", therapy_name="Abhyanga",
                from_date=self.target_date, to_date=self.target_date, days=1, status="active",
            )
            Booking.objects.create(
                allocation=a_cap, date=self.target_date, timeslot=sl, status="scheduled"
            )
            TherapistBooking.objects.create(
                therapist=self.th_m1, date=self.target_date, time_slot=sl,
                status="BOOKED", visit=a_cap,
            )

        # At 10:00: F1 & F2 must be AVAILABLE (stale bookings ignored), F3 must be EXCLUDED
        avail_10 = self._get(
            get_available_therapists_api,
            f"/sheduling/therapist-availability/api/available-therapists/?date={ds}&gender=female&time=10:00",
        )
        self.assertEqual({t["id"] for t in avail_10["therapists"]}, {self.th_f1.pk, self.th_f2.pk})

        # At 17:30: M1 is NOT booked at slot 7, but has 6/6 sessions -> MUST be excluded! M2 is free.
        avail_1730 = self._get(
            get_available_therapists_api,
            f"/sheduling/therapist-availability/api/available-therapists/?date={ds}&gender=male&time=17:30",
        )
        self.assertEqual({t["id"] for t in avail_1730["therapists"]}, {self.th_m2.pk})

    def test_time_slots_excludes_vamanam_slots_and_therapy_data_exposes_pediatric_gender(self):
        # 1) get_time_slots_api excludes 05:00 Vamanam slot, keeps 06:30 onwards
        slots_resp = self._get(get_time_slots_api, "/sheduling/therapist-availability/api/time-slots/")
        starts = [s["start_time"] for s in slots_resp["time_slots"]]
        self.assertNotIn("05:00", starts)
        self.assertIn("06:30", starts)
        self.assertIn("08:30", starts)

        # 2) get_therapy_data_api exposes patient_age & required_therapist_gender (<5 boy -> Female)
        TherapyMaster.objects.create(
            therapy_code="TM_PED", therapy_name="Pediatric Abhyanga",
            therapy_category="Easy", therapy_duration="30",
            bathing_required="No", treatment_room_required="Yes",
            no_of_junior_therapist=1, total_no_of_therapist=1,
            patient_type="IP", is_active=True,
        )
        boy_3 = PatientSnapshot.objects.create(
            pat_reg_no="88001", pat_name="Young Boy", pat_sex="M", pat_age="3"
        )
        boy_8 = PatientSnapshot.objects.create(
            pat_reg_no="88002", pat_name="Older Boy", pat_sex="M", pat_age="8"
        )
        alloc_3 = TherapyAllocation.objects.create(
            patient=boy_3, therapy_code="TM_PED", therapy_name="Pediatric Abhyanga",
            from_date=self.target_date, to_date=self.target_date, days=1, status="active",
        )
        alloc_8 = TherapyAllocation.objects.create(
            patient=boy_8, therapy_code="TM_PED", therapy_name="Pediatric Abhyanga",
            from_date=self.target_date, to_date=self.target_date, days=1, status="active",
        )
        alloc_canc = TherapyAllocation.objects.create(
            patient=boy_8, therapy_code="TM_PED", therapy_name="Pediatric Abhyanga",
            from_date=self.target_date, to_date=self.target_date, days=1, status="cancelled",
        )
        Booking.objects.create(allocation=alloc_3, date=self.target_date, timeslot=self.slot_2, status="draft")
        Booking.objects.create(allocation=alloc_8, date=self.target_date, timeslot=self.slot_2, status="completed")
        Booking.objects.create(allocation=alloc_canc, date=self.target_date, timeslot=self.slot_2, status="draft")

        ds = self.target_date.isoformat()
        draft_resp = self._get(get_therapy_data_api, f"/sheduling/scheduling/api/therapy-data/?status=draft&date={ds}")
        self.assertEqual(len(draft_resp["data"]), 1)
        self.assertEqual(draft_resp["data"][0]["patient_age"], "3")
        self.assertEqual(draft_resp["data"][0]["required_therapist_gender"], "Female")

        comp_resp = self._get(get_therapy_data_api, f"/sheduling/scheduling/api/therapy-data/?status=completed&date={ds}")
        self.assertEqual(len(comp_resp["data"]), 1)
        self.assertEqual(comp_resp["data"][0]["patient_age"], "8")
        self.assertEqual(comp_resp["data"][0]["required_therapist_gender"], "Male")

    def test_required_summary_api_counts_only_unallocated_draft_and_reschedule_failed(self):
        """
        Dedicated /therapist-availability/api/required-summary/ endpoint:
        - Counts ONLY unallocated demand: draft (not yet scheduled) + failed (pending reschedule)
        - Excludes already-allocated scheduled, in_progress, and completed bookings (so Required = 0 when all are allocated)
        - Falls back to allocation.timeslot if failed booking.timeslot is None
        - Excludes cancelled allocations/bookings, Patient Inactive failed bookings, nurse & 0-therapist therapies
        - Accessible by non-scheduling roles (e.g. hr) without 403
        """
        TherapyMaster.objects.create(
            therapy_code="TM_REQ2", therapy_name="Abhyangam 2T",
            therapy_category="Medium", therapy_duration="45",
            bathing_required="No", treatment_room_required="Yes",
            no_of_senior_therapist=1, no_of_junior_therapist=1, total_no_of_therapist=2,
            patient_type="IP", is_active=True,
        )
        TherapyMaster.objects.create(
            therapy_code="TM_REQ1", therapy_name="Lepam 1T",
            therapy_category="Easy", therapy_duration="30",
            bathing_required="No", treatment_room_required="Yes",
            no_of_junior_therapist=1, total_no_of_therapist=1,
            patient_type="IP", is_active=True,
        )
        TherapyMaster.objects.create(
            therapy_code="TM_ZERO", therapy_name="Nasyam No Tpt",
            therapy_category="Easy", therapy_duration="15",
            bathing_required="No", treatment_room_required="No",
            total_no_of_therapist=0, patient_type="IP", is_active=True,
        )
        NurseTreatmentMaster.objects.create(
            treatment_code="NT_REQ", name="Nurse Vital Check", is_active=True
        )

        pat_f = PatientSnapshot.objects.create(pat_reg_no="89001", pat_name="Female Pat", pat_sex="Female", pat_age="45")
        pat_m = PatientSnapshot.objects.create(pat_reg_no="89002", pat_name="Male Pat", pat_sex="Male", pat_age="50")
        pat_boy3 = PatientSnapshot.objects.create(pat_reg_no="89003", pat_name="Child Boy", pat_sex="Male", pat_age="3")

        # 1) Already scheduled on 06:30 -> MUST NOT be counted in Required (0 required)
        a_sched = TherapyAllocation.objects.create(
            patient=pat_f, therapy_code="TM_REQ2", therapy_name="Abhyangam 2T",
            from_date=self.target_date, to_date=self.target_date, days=1, status="allocated", timeslot=self.slot_1,
        )
        Booking.objects.create(allocation=a_sched, date=self.target_date, timeslot=self.slot_1, status="scheduled")

        # 2) Failed (pending reschedule) with booking.timeslot=None -> falls back to allocation.timeslot (06:30) -> 2 Male
        a_fail = TherapyAllocation.objects.create(
            patient=pat_m, therapy_code="TM_REQ2", therapy_name="Abhyangam 2T",
            from_date=self.target_date, to_date=self.target_date, days=1, status="failed", timeslot=self.slot_1,
        )
        Booking.objects.create(
            allocation=a_fail, date=self.target_date, timeslot=None, status="failed",
            failure_reason="insufficient_therapists",
        )

        # 3) Draft pediatric male (<5 -> Female required) on 08:30 -> 1 Female
        a_ped = TherapyAllocation.objects.create(
            patient=pat_boy3, therapy_code="TM_REQ1", therapy_name="Lepam 1T",
            from_date=self.target_date, to_date=self.target_date, days=1, status="draft", timeslot=self.slot_2,
        )
        Booking.objects.create(allocation=a_ped, date=self.target_date, timeslot=self.slot_2, status="draft")

        # 4) Already completed on 08:30 -> MUST NOT be counted in Required (0 required)
        a_comp = TherapyAllocation.objects.create(
            patient=pat_m, therapy_code="TM_REQ1", therapy_name="Lepam 1T",
            from_date=self.target_date, to_date=self.target_date, days=1, status="allocated", timeslot=self.slot_2,
        )
        Booking.objects.create(allocation=a_comp, date=self.target_date, timeslot=self.slot_2, status="completed")

        # Excluded rows: Patient Inactive failed, cancelled allocation draft, nurse draft, 0-therapist draft
        a_inact = TherapyAllocation.objects.create(
            patient=pat_f, therapy_code="TM_REQ2", therapy_name="Abhyangam 2T",
            from_date=self.target_date, to_date=self.target_date, days=1, status="draft", timeslot=self.slot_1,
        )
        Booking.objects.create(
            allocation=a_inact, date=self.target_date, timeslot=self.slot_1, status="failed",
            failure_reason="Patient Inactive",
        )
        a_canc = TherapyAllocation.objects.create(
            patient=pat_f, therapy_code="TM_REQ2", therapy_name="Abhyangam 2T",
            from_date=self.target_date, to_date=self.target_date, days=1, status="cancelled", timeslot=self.slot_1,
        )
        Booking.objects.create(allocation=a_canc, date=self.target_date, timeslot=self.slot_1, status="draft")
        a_nurse = TherapyAllocation.objects.create(
            patient=pat_f, therapy_code="NT_REQ", therapy_name="Nurse Vital Check",
            from_date=self.target_date, to_date=self.target_date, days=1, status="draft", timeslot=self.slot_1,
        )
        Booking.objects.create(allocation=a_nurse, date=self.target_date, timeslot=self.slot_1, status="draft")
        a_zero = TherapyAllocation.objects.create(
            patient=pat_f, therapy_code="TM_ZERO", therapy_name="Nasyam No Tpt",
            from_date=self.target_date, to_date=self.target_date, days=1, status="draft", timeslot=self.slot_1,
        )
        Booking.objects.create(allocation=a_zero, date=self.target_date, timeslot=self.slot_1, status="draft")

        ds = self.target_date.isoformat()
        # Test with a non-scheduling role (hr) to confirm NO 403 -> silent 0 bug
        hr_user = CustomUser.objects.create_user(
            username="hr_avail_viewer", password="testpassword123", role="hr"
        )
        req = self.rf.get(f"/sheduling/therapist-availability/api/required-summary/?date={ds}")
        req.user = hr_user
        resp = get_therapist_required_summary_api(req)
        self.assertEqual(resp.status_code, 200)
        data = json.loads(resp.content)
        self.assertTrue(data["success"])

        # Slot 06:30: ONLY 2 Male (failed/reschedule via allocation.timeslot fallback); scheduled 2 Female excluded!
        self.assertEqual(data["required_by_slot"]["06:30"], {"Female": 0, "Male": 2})
        # Slot 08:30: ONLY 1 Female (draft boy<5); completed 1 Male excluded!
        self.assertEqual(data["required_by_slot"]["08:30"], {"Female": 1, "Male": 0})
        self.assertEqual(data["required_totals"], {"Female": 1, "Male": 2})
        self.assertEqual(data["status_breakdown"]["scheduled"], {"Female": 0, "Male": 0})
        self.assertEqual(data["status_breakdown"]["failed"], {"Female": 0, "Male": 2})
        self.assertEqual(data["status_breakdown"]["draft"], {"Female": 1, "Male": 0})
        self.assertEqual(data["status_breakdown"]["completed"], {"Female": 0, "Male": 0})
        self.assertEqual(data["booking_counts"]["failed"], 1)
        self.assertEqual(data["booking_counts"]["draft"], 1)

    def test_inactive_patient_excluded_from_both_required_and_available_counts(self):
        """
        When a patient becomes inactive/discharged (even after already being scheduled):
        - Required count excludes their draft & failed bookings
        - Available count ignores their TherapistBooking(BOOKED) rows so assigned therapists
          become available again and those sessions do NOT count toward the 6-session daily limit.
        """
        TherapyMaster.objects.create(
            therapy_code="TM_INACT1", therapy_name="Lepam Inactive Test",
            therapy_category="Easy", therapy_duration="30",
            bathing_required="No", treatment_room_required="Yes",
            no_of_junior_therapist=1, total_no_of_therapist=1,
            patient_type="IP", is_active=True,
        )
        pat_active = PatientSnapshot.objects.create(
            pat_reg_no="410012026", pat_name="Active IP Patient", pat_sex="Female", pat_age="40"
        )
        pat_inactive = PatientSnapshot.objects.create(
            pat_reg_no="410022026", pat_name="Discharged IP Patient", pat_sex="Female", pat_age="50"
        )
        pat_op = PatientSnapshot.objects.create(
            pat_reg_no="20200", pat_name="Active OP Patient", pat_sex="Male", pat_age="35"
        )

        # Active IP scheduled at 08:30 with F2 (blocks F2 in Available; 0 in Required because already scheduled)
        a_act = TherapyAllocation.objects.create(
            patient=pat_active, therapy_code="TM_INACT1", therapy_name="Lepam Inactive Test",
            from_date=self.target_date, to_date=self.target_date, days=1, status="allocated", timeslot=self.slot_2,
        )
        Booking.objects.create(allocation=a_act, date=self.target_date, timeslot=self.slot_2, status="scheduled")
        TherapistBooking.objects.create(
            therapist=self.th_f2, date=self.target_date, time_slot=self.slot_2, status="BOOKED", visit=a_act
        )

        # Active IP draft at 08:30 -> counted in Required (1 Female)
        a_act_draft = TherapyAllocation.objects.create(
            patient=pat_active, therapy_code="TM_INACT1", therapy_name="Lepam Inactive Test",
            from_date=self.target_date, to_date=self.target_date, days=1, status="draft", timeslot=self.slot_2,
        )
        Booking.objects.create(allocation=a_act_draft, date=self.target_date, timeslot=self.slot_2, status="draft")

        # Inactive IP draft & failed at 08:30 -> MUST be excluded from Required!
        a_inact_draft = TherapyAllocation.objects.create(
            patient=pat_inactive, therapy_code="TM_INACT1", therapy_name="Lepam Inactive Test",
            from_date=self.target_date, to_date=self.target_date, days=1, status="draft", timeslot=self.slot_2,
        )
        Booking.objects.create(allocation=a_inact_draft, date=self.target_date, timeslot=self.slot_2, status="draft")
        a_inact_fail = TherapyAllocation.objects.create(
            patient=pat_inactive, therapy_code="TM_INACT1", therapy_name="Lepam Inactive Test",
            from_date=self.target_date, to_date=self.target_date, days=1, status="failed", timeslot=self.slot_2,
        )
        Booking.objects.create(
            allocation=a_inact_fail, date=self.target_date, timeslot=self.slot_2,
            status="failed", failure_reason="insufficient_therapists",
        )

        # Inactive IP scheduled at 08:30 with F1 -> MUST free F1 in Available!
        a_inact = TherapyAllocation.objects.create(
            patient=pat_inactive, therapy_code="TM_INACT1", therapy_name="Lepam Inactive Test",
            from_date=self.target_date, to_date=self.target_date, days=1, status="allocated", timeslot=self.slot_2,
        )
        Booking.objects.create(allocation=a_inact, date=self.target_date, timeslot=self.slot_2, status="scheduled")
        TherapistBooking.objects.create(
            therapist=self.th_f1, date=self.target_date, time_slot=self.slot_2, status="BOOKED", visit=a_inact
        )

        # Inactive IP also booked on M1 for 6 slots -> must NOT cap M1 at slot 7 (17:30)
        for sl in [self.slot_1, self.slot_2, self.slot_3, self.slot_4, self.slot_5, self.slot_6]:
            a_cap_inact = TherapyAllocation.objects.create(
                patient=pat_inactive, therapy_code="TM_INACT1", therapy_name="Lepam Inactive Test",
                from_date=self.target_date, to_date=self.target_date, days=1, status="allocated", timeslot=sl,
            )
            Booking.objects.create(allocation=a_cap_inact, date=self.target_date, timeslot=sl, status="scheduled")
            TherapistBooking.objects.create(
                therapist=self.th_m1, date=self.target_date, time_slot=sl, status="BOOKED", visit=a_cap_inact
            )

        # Active OP patient (5 digits) draft at 08:30 -> remains counted (1 Male)
        a_op = TherapyAllocation.objects.create(
            patient=pat_op, therapy_code="TM_INACT1", therapy_name="Lepam Inactive Test",
            from_date=self.target_date, to_date=self.target_date, days=1, status="draft", timeslot=self.slot_2,
        )
        Booking.objects.create(allocation=a_op, date=self.target_date, timeslot=self.slot_2, status="draft")

        ds = self.target_date.isoformat()
        with patch(
            "final_allocation.is_patient_active",
            side_effect=lambda reg: str(reg).strip() != "410022026",
        ):
            req_data = self._get(
                get_therapist_required_summary_api,
                f"/sheduling/therapist-availability/api/required-summary/?date={ds}",
            )
            # Only Active IP draft (1 Female) + OP draft (1 Male) counted; inactive IP draft/failed excluded
            self.assertEqual(req_data["required_totals"], {"Female": 1, "Male": 1})
            self.assertEqual(req_data["required_by_slot"], {"08:30": {"Female": 1, "Male": 1}})

            # At 08:30: F1 (assigned only to inactive patient) MUST be AVAILABLE; F2 (active patient) stays booked
            avail_f = self._get(
                get_available_therapists_api,
                f"/sheduling/therapist-availability/api/available-therapists/?date={ds}&gender=female&time=08:30",
            )
            self.assertEqual({t["id"] for t in avail_f["therapists"]}, {self.th_f1.pk, self.th_f3.pk})

            # At 17:30: M1 MUST remain AVAILABLE because all 6 booked sessions belong to the inactive patient
            avail_m = self._get(
                get_available_therapists_api,
                f"/sheduling/therapist-availability/api/available-therapists/?date={ds}&gender=male&time=17:30",
            )
            self.assertEqual({t["id"] for t in avail_m["therapists"]}, {self.th_m1.pk, self.th_m2.pk})

    def test_inactive_patient_local_fallback_and_non_numeric_reg_bulk_safety(self):
        """
        1. When external therapy_db is unreachable, a TherapyAllocation that already failed
           with 'Patient Inactive' on date <= target_date is excluded from Available counts on
           target_date (frees F1) and from Required counts on subsequent draft dates of that allocation.
           When all therapies on target_date are already scheduled, Required is 0.
        2. Non-numeric reg_no in get_active_patient_status_map must NOT crash the BigIntegerField
           bulk query or cause inactive IP patients in the same batch to fail-open as active.
        """
        TherapyMaster.objects.create(
            therapy_code="TM_INACT2", therapy_name="Lepam Offline Test",
            therapy_category="Easy", therapy_duration="30",
            bathing_required="No", treatment_room_required="Yes",
            no_of_junior_therapist=1, total_no_of_therapist=1,
            patient_type="IP", is_active=True,
        )
        pat_inact = PatientSnapshot.objects.create(
            pat_reg_no="419052026", pat_name="Offline Discharged IP", pat_sex="Female", pat_age="55"
        )
        pat_act = PatientSnapshot.objects.create(
            pat_reg_no="419062026", pat_name="Offline Active IP", pat_sex="Female", pat_age="42"
        )

        prev_day = self.target_date - timedelta(days=1)
        next_day = self.target_date + timedelta(days=1)

        a_inact = TherapyAllocation.objects.create(
            patient=pat_inact, therapy_code="TM_INACT2", therapy_name="Lepam Offline Test",
            from_date=prev_day, to_date=next_day, days=3, status="draft", timeslot=self.slot_2,
        )
        Booking.objects.create(
            allocation=a_inact, date=prev_day, timeslot=self.slot_2,
            status="failed", failure_reason="Patient Inactive",
        )
        Booking.objects.create(
            allocation=a_inact, date=self.target_date, timeslot=self.slot_2, status="scheduled"
        )
        Booking.objects.create(
            allocation=a_inact, date=next_day, timeslot=self.slot_2, status="draft"
        )
        TherapistBooking.objects.create(
            therapist=self.th_f1, date=self.target_date, time_slot=self.slot_2, status="BOOKED", visit=a_inact
        )

        a_act = TherapyAllocation.objects.create(
            patient=pat_act, therapy_code="TM_INACT2", therapy_name="Lepam Offline Test",
            from_date=prev_day, to_date=next_day, days=3, status="allocated", timeslot=self.slot_2,
        )
        Booking.objects.create(
            allocation=a_act, date=self.target_date, timeslot=self.slot_2, status="scheduled"
        )
        Booking.objects.create(
            allocation=a_act, date=next_day, timeslot=self.slot_2, status="draft"
        )
        TherapistBooking.objects.create(
            therapist=self.th_f2, date=self.target_date, time_slot=self.slot_2, status="BOOKED", visit=a_act
        )

        with patch("allocation_engine.core.primitives.patient_utils._can_connect_to_therapy_db", return_value=False):
            # Target date: all bookings already scheduled -> Required = 0; Available frees F1 (keeps F2 booked)
            req_t = self._get(
                get_therapist_required_summary_api,
                f"/sheduling/therapist-availability/api/required-summary/?date={self.target_date.isoformat()}",
            )
            self.assertEqual(req_t["required_totals"], {"Female": 0, "Male": 0})
            self.assertEqual(req_t["required_by_slot"], {})

            avail_t = self._get(
                get_available_therapists_api,
                f"/sheduling/therapist-availability/api/available-therapists/?date={self.target_date.isoformat()}&gender=female&time=08:30",
            )
            self.assertEqual({t["id"] for t in avail_t["therapists"]}, {self.th_f1.pk, self.th_f3.pk})

            # Next day draft: Required excludes a_inact (only counts active draft a_act -> 1 Female)
            req_n = self._get(
                get_therapist_required_summary_api,
                f"/sheduling/therapist-availability/api/required-summary/?date={next_day.isoformat()}",
            )
            self.assertEqual(req_n["required_totals"], {"Female": 1, "Male": 0})

        # Verify get_active_patient_status_map filters only integer keys when unmocked (BigIntegerField safety)
        from allocation_engine.core.primitives import patient_utils

        class _StrictIntQuerySet:
            def filter(self, pat_reg_no__in=None):
                for k in pat_reg_no__in or []:
                    if not isinstance(k, int):
                        raise ValueError(f"Expected int for BigIntegerField, got {k!r}")
                self._keys = set(pat_reg_no__in or [])
                return self

            def values(self, *fields):
                rows = [
                    {"pat_reg_no": 410022026, "pat_status": "N"},
                    {"pat_reg_no": 410012026, "pat_status": "Y"},
                ]
                return [r for r in rows if r["pat_reg_no"] in self._keys]

        class _StrictManager:
            def using(self, alias):
                return _StrictIntQuerySet()

        with patch("MySql_Data_pull.models.Registration.objects", _StrictManager()), \
             patch("allocation_engine.core.primitives.patient_utils._can_connect_to_therapy_db", return_value=True):
            status_map = patient_utils.get_active_patient_status_map(
                ["NON-DIGIT-ID", "410022026", "410012026"],
                bypass_cache=True,
                fail_open_default=None,
            )
            self.assertIsNone(status_map["NON-DIGIT-ID"])
            self.assertFalse(status_map["410022026"])
            self.assertTrue(status_map["410012026"])


@pytest.mark.django_db
class TestTherapistDistributionDashboardFixes(TestCase):
    def setUp(self):
        self.rf = RequestFactory()
        self.user = CustomUser.objects.create_superuser(
            username="dist_test_admin",
            email="dist_test_admin@example.com",
            password="testpassword123",
            role="super_admin",
        )
        self.target_date = date(2099, 10, 14)
        self.slot_1 = SlotMaster.objects.create(
            slot_number=1, slot_name="Slot 1", slot_time=time(6, 30), is_active=True
        )
        self.slot_2 = SlotMaster.objects.create(
            slot_number=2, slot_name="Slot 2", slot_time=time(8, 30), is_active=True
        )
        self.slot_3 = SlotMaster.objects.create(
            slot_number=3, slot_name="Slot 3", slot_time=time(10, 0), is_active=True
        )
        self.grade_sr = TherapistGrade.objects.create(
            name="Senior Therapist", display_order=2, is_active=True
        )
        self.grade_jr = TherapistGrade.objects.create(
            name="Junior Therapist", display_order=3, is_active=True
        )

        # Therapists (including one with blank gender to ensure no false 'Male' default)
        self.tm_1 = TherapistMaster.objects.create(
            therapist_code="DIST_T1", therapist_name="Senior One",
            therapist_gender="Female", therapist_grade=self.grade_sr,
            employee_code="ED1", is_active=True,
        )
        self.tm_2 = TherapistMaster.objects.create(
            therapist_code="DIST_T2", therapist_name="Junior Two",
            therapist_gender="Female", therapist_grade=self.grade_jr,
            employee_code="ED2", is_active=True,
        )
        self.tm_3 = TherapistMaster.objects.create(
            therapist_code="DIST_T3", therapist_name="Unknown Gender Three",
            therapist_gender="", therapist_grade=self.grade_jr,
            employee_code="ED3", is_active=True,
        )
        self.th_1 = Therapist.objects.create(therapist_code="DIST_T1", therapist_name="Senior One")
        self.th_2 = Therapist.objects.create(therapist_code="DIST_T2", therapist_name="Junior Two")
        self.th_3 = Therapist.objects.create(therapist_code="DIST_T3", therapist_name="Unknown Gender Three")

        # Therapies
        self.t_hard_2 = TherapyMaster.objects.create(
            therapy_code="DIST_HARD2", therapy_name="Dhara Standard",
            therapy_category="Hard", therapy_duration="45",
            bathing_required="No", treatment_room_required="Yes",
            no_of_senior_therapist=1, no_of_junior_therapist=1, total_no_of_therapist=2,
            patient_type="IP", is_active=True,
        )
        self.t_hard_3 = TherapyMaster.objects.create(
            therapy_code="DIST_HARD3", therapy_name="Dhara Special (3T)",
            therapy_category="Hard", therapy_duration="60",
            bathing_required="No", treatment_room_required="Yes",
            no_of_senior_therapist=1, no_of_junior_therapist=2, total_no_of_therapist=3,
            patient_type="IP", is_active=True,
        )
        self.t_easy_1 = TherapyMaster.objects.create(
            therapy_code="DIST_EASY1", therapy_name="Lepam",
            therapy_category="Easy", therapy_duration="30",
            bathing_required="Yes", treatment_room_required="Yes",
            no_of_junior_therapist=1, total_no_of_therapist=1,
            patient_type="IP", is_active=True,
        )
        self.t_zero = TherapyMaster.objects.create(
            therapy_code="DIST_ZERO", therapy_name="Kavalam Self",
            therapy_category="Easy", therapy_duration="15",
            bathing_required="No", treatment_room_required="No",
            total_no_of_therapist=0, patient_type="IP", is_active=True,
        )
        self.t_nurse_tm = TherapyMaster.objects.create(
            therapy_code="NT999", therapy_name="BP Check Nurse",
            therapy_category="Easy", therapy_duration="15",
            bathing_required="No", treatment_room_required="No",
            no_of_junior_therapist=1, total_no_of_therapist=1,
            patient_type="IP", is_active=True,
        )
        NurseTreatmentMaster.objects.create(
            treatment_code="NT999", name="BP Check Nurse", is_active=True
        )

        self.pat = PatientSnapshot.objects.create(
            pat_reg_no="77001", pat_name="Dist Patient", pat_sex="F", pat_age="40"
        )

    def _get_dist(self, query=""):
        ds = self.target_date.isoformat()
        req = self.rf.get(f"/sheduling/therapist-difficulty/api/data/?date={ds}{query}")
        req.user = self.user
        resp = get_therapist_difficulty_data(req)
        self.assertEqual(resp.status_code, 200)
        return json.loads(resp.content)

    def test_distribution_aligns_top_and_bottom_and_handles_edge_cases(self):
        # 1) Completed booking with STALE therapy_code (DIST_HARD2) but name='Dhara Special (3T)' (3T)
        alloc_stale = TherapyAllocation.objects.create(
            patient=self.pat, therapy_code="DIST_HARD2", therapy_name="Dhara Special (3T)",
            from_date=self.target_date, to_date=self.target_date, days=1, status="active",
        )
        bk_stale = Booking.objects.create(
            allocation=alloc_stale, date=self.target_date, timeslot=self.slot_1, status="completed"
        )
        for th in (self.th_1, self.th_2, self.th_3):
            BookingAssignment.objects.create(booking=bk_stale, therapist=th, status="assigned")

        # 2) Scheduled wheelchair booking for 1T Easy therapy with bathing_therapists_count=2
        alloc_wc = TherapyAllocation.objects.create(
            patient=self.pat, therapy_code="DIST_EASY1", therapy_name="Lepam",
            from_date=self.target_date, to_date=self.target_date, days=1, status="active",
            is_wheelchair=True, bathing_therapists_count=2,
        )
        bk_wc = Booking.objects.create(
            allocation=alloc_wc, date=self.target_date, timeslot=self.slot_2,
            status="scheduled", is_wheelchair=True, bathing_therapists_count=2,
        )
        BookingAssignment.objects.create(booking=bk_wc, therapist=self.th_1, status="assigned")
        BookingAssignment.objects.create(booking=bk_wc, therapist=self.th_2, status="assigned")

        # 3) Draft booking -> MUST be excluded from BOTH top and bottom
        alloc_draft = TherapyAllocation.objects.create(
            patient=self.pat, therapy_code="DIST_HARD2", therapy_name="Dhara Standard",
            from_date=self.target_date, to_date=self.target_date, days=1, status="active",
        )
        Booking.objects.create(
            allocation=alloc_draft, date=self.target_date, timeslot=self.slot_2, status="draft"
        )

        # 4) Cancelled allocation with stale scheduled booking -> MUST be excluded from BOTH
        alloc_canc = TherapyAllocation.objects.create(
            patient=self.pat, therapy_code="DIST_HARD2", therapy_name="Dhara Standard",
            from_date=self.target_date, to_date=self.target_date, days=1, status="cancelled",
        )
        bk_canc = Booking.objects.create(
            allocation=alloc_canc, date=self.target_date, timeslot=self.slot_3, status="scheduled"
        )
        BookingAssignment.objects.create(booking=bk_canc, therapist=self.th_1, status="assigned")

        # 5) 0-therapist & Nurse scheduled bookings -> MUST be excluded from bottom chart
        alloc_zero = TherapyAllocation.objects.create(
            patient=self.pat, therapy_code="DIST_ZERO", therapy_name="Kavalam Self",
            from_date=self.target_date, to_date=self.target_date, days=1, status="active",
        )
        Booking.objects.create(
            allocation=alloc_zero, date=self.target_date, timeslot=self.slot_1, status="scheduled"
        )
        alloc_nurse = TherapyAllocation.objects.create(
            patient=self.pat, therapy_code="NT999", therapy_name="BP Check Nurse",
            from_date=self.target_date, to_date=self.target_date, days=1, status="active",
        )
        Booking.objects.create(
            allocation=alloc_nurse, date=self.target_date, timeslot=self.slot_1, status="scheduled"
        )

        data = self._get_dist()
        summ = data["summary"]
        ts = summ["treatment_scheduling"]

        # Top: 3 assignments (completed Hard 3T) + 2 assignments (wheelchair Easy 2T) = 5 total
        self.assertEqual(summ["total_assignments"], 5)
        self.assertEqual(summ["difficulty_totals"], {"Hard": 3, "Easy": 2})

        # Bottom: ONLY 2 scheduled therapist treatments (1 Hard + 1 Easy), excluding draft/cancelled/0T/nurse
        self.assertEqual(ts["treatment_counts"]["Hard"], 1)
        self.assertEqual(ts["treatment_counts"]["Easy"], 1)
        self.assertEqual(ts["treatment_counts"]["Medium"], 0)

        # Bottom therapist requirements match top 1:1 (Hard=3, Easy=1 junior + 1 additional wheelchair bathing = 2)
        hard_req = ts["therapist_requirements"]["Hard"]
        self.assertEqual(hard_req["senior"], 1)
        self.assertEqual(hard_req["junior"], 2)
        self.assertEqual(sum(hard_req.values()), 3)

        easy_req = ts["therapist_requirements"]["Easy"]
        self.assertEqual(easy_req["junior"], 1)
        self.assertEqual(easy_req["additional"], 1)
        self.assertEqual(sum(easy_req.values()), 2)

        # Missing gender therapist (DIST_T3) must NOT default to 'Male'
        t3_row = next(r for r in data["therapists"] if r["therapist_code"] == "DIST_T3")
        self.assertEqual(t3_row["therapist_gender"], "")

        # Filtering gender=male must NOT include DIST_T3
        male_data = self._get_dist("&gender=male")
        self.assertEqual(male_data["summary"]["total_assignments"], 0)
