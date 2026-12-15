"""
Regression tests for dynamic Lepam Therapy toggle (TherapyMaster.is_lepam)
and Lepam Treatment Restriction toggle (SlotMaster.is_lepam_restricted).

Verifies end-to-end enforcement without affecting non-Lepam therapies:
1. Master toggles (therapy_master_toggle_lepam, slot_master_toggle_lepam_restricted)
2. Layer-2 rule helpers (is_lepam_treatment, get_lepam_restricted_slots, is_slot_restricted_for_lepam)
3. Slot policy (get_allowed_slot_values)
4. Therapy Entry APIs (search_therapies, slots, allocate, update) and draft_update_slot_api
5. Draft Conflict Checker (check_draft_conflicts & get_slot_options_for_draft_booking)
6. Final Schedule (Pass 1 continuity skip + Pass 2 rejection of pre-existing restricted draft)
7. Rescheduling (visit_rescheduler auto-moves away from restricted slot, senior_swap_rescheduler rejects it)
8. Turning either toggle OFF immediately removes the restriction; works dynamically on any slot (e.g. 06:30 or 16:00)
   and any therapy marked is_lepam=True (even if "lepam" is not in the therapy name, e.g. Upanagam).
"""
import json
from datetime import date, time
import pytest
from django.test import TestCase, RequestFactory

from authentication.models import CustomUser, Module
from masters.models import SlotMaster, TherapistGrade, TherapistMaster, TherapyMaster
from masters.views import slot_master_toggle_lepam_restricted, therapy_master_toggle_lepam
from Patient.models import TreatmentRoom
from Sheduling.models import Booking, PatientSnapshot, TherapyAllocation
from Sheduling.views import draft_update_slot_api, therapy_entry
from allocation_engine.core.allocators.continuity_pass1 import assign_continuity_therapists_pass1
from allocation_engine.core.allocators.slot_policy import get_allowed_slot_values
from allocation_engine.rescheduling.senior_swap_rescheduler import _check_slot_and_room_for_target
from allocation_engine.rescheduling.visit_rescheduler import (
    expand_therapies_for_visit as reschedule_therapy_visit,
)
from allocation_engine.rules.lepam import (
    get_lepam_restricted_slots,
    is_lepam_treatment,
    is_slot_restricted_for_lepam,
)
from allocation_engine.scheduling.draft_conflict_checker import (
    check_draft_schedule_conflicts as check_draft_conflicts,
    get_slot_options_for_draft_booking,
)
from allocation_engine.scheduling.visit_allocator import expand_therapies_for_visit


@pytest.mark.django_db
class TestLepamDynamicSlotRestriction(TestCase):
    def setUp(self):
        self.rf = RequestFactory()
        self.user = CustomUser.objects.create_superuser(
            username="lepam_admin",
            email="lepam_admin@example.com",
            password="testpassword123",
            role="super_admin",
        )
        for mod_name in ("therapy_master_manage", "slot_master_manage", "therapy_scheduling"):
            Module.objects.get_or_create(
                name=mod_name,
                defaults={
                    "display_name": mod_name,
                    "url_name": mod_name,
                    "url_path": f"/{mod_name}/",
                    "is_active": True,
                },
            )

        self.target_date = date(2099, 11, 10)
        self.slot_0630 = SlotMaster.objects.create(
            slot_number=1, slot_name="Slot 1", slot_time=time(6, 30),
            is_vamanam_slot=True, is_lepam_restricted=True, is_active=True,
        )
        self.slot_0830 = SlotMaster.objects.create(
            slot_number=2, slot_name="Slot 2", slot_time=time(8, 30),
            is_vasthi_slot=True, is_lepam_restricted=False, is_active=True,
        )
        self.slot_1000 = SlotMaster.objects.create(
            slot_number=3, slot_name="Slot 3", slot_time=time(10, 0),
            is_lepam_restricted=False, is_active=True,
        )
        self.slot_1600 = SlotMaster.objects.create(
            slot_number=6, slot_name="Slot 6", slot_time=time(16, 0),
            is_lepam_restricted=False, is_active=True,
        )

        # Lepam-marked therapy (even without 'lepam' in its name, e.g. Upanagam!)
        self.th_lepam = TherapyMaster.objects.create(
            therapy_code="LP_001", therapy_name="Lepam",
            therapy_category="Easy", therapy_duration="30",
            bathing_required="No", treatment_room_required="Yes",
            no_of_senior_therapist=1, total_no_of_therapist=1,
            patient_type="IP", is_lepam=True, is_active=True,
        )
        self.th_upanagam = TherapyMaster.objects.create(
            therapy_code="LP_002", therapy_name="Upanagam",
            therapy_category="Easy", therapy_duration="30",
            bathing_required="No", treatment_room_required="Yes",
            no_of_senior_therapist=1, total_no_of_therapist=1,
            patient_type="IP", is_lepam=True, is_active=True,
        )
        # Regular non-Lepam therapy (must still be allowed at 06:30!)
        self.th_regular = TherapyMaster.objects.create(
            therapy_code="REG_001", therapy_name="Abhyangam",
            therapy_category="Medium", therapy_duration="45",
            bathing_required="No", treatment_room_required="Yes",
            no_of_senior_therapist=1, total_no_of_therapist=1,
            patient_type="IP", is_lepam=False, is_active=True,
        )

        self.grade_sr = TherapistGrade.objects.create(
            name="Senior Therapist", display_order=2, is_active=True
        )
        self.therapist = TherapistMaster.objects.create(
            therapist_code="LP_TH1", therapist_name="Senior Female 1",
            therapist_gender="Female", therapist_grade=self.grade_sr,
            employee_code="EMP_LP1", is_active=True, is_helping_therapist=False,
        )
        self.room = TreatmentRoom.objects.create(
            room_no="TR-1", floor="G", is_active=True
        )
        self.patient = PatientSnapshot.objects.create(
            pat_reg_no="910001", pat_name="Test Lepam Patient",
            pat_sex="Female", pat_age="35", pat_room_no="DS-1",
        )

    def test_master_toggle_endpoints_and_dynamic_rules(self):
        # Initially: LP_001 & LP_002 are Lepam, REG_001 is not; 06:30 is restricted, 16:00 is not
        self.assertTrue(is_lepam_treatment("Lepam", "LP_001"))
        self.assertTrue(is_lepam_treatment("Upanagam", "LP_002"))
        self.assertFalse(is_lepam_treatment("Abhyangam", "REG_001"))
        self.assertEqual(get_lepam_restricted_slots(), ["06:30"])
        self.assertTrue(is_slot_restricted_for_lepam(self.slot_0630))
        self.assertFalse(is_slot_restricted_for_lepam(self.slot_1600))

        # Toggle 16:00 ON via slot_master_toggle_lepam_restricted AJAX
        req = self.rf.post(
            f"/Masters/slots/{self.slot_1600.pk}/toggle-lepam-restricted/",
            HTTP_X_REQUESTED_WITH="XMLHttpRequest",
        )
        req.user = self.user
        resp = slot_master_toggle_lepam_restricted(req, self.slot_1600.pk)
        self.assertEqual(resp.status_code, 200)
        self.assertTrue(json.loads(resp.content)["is_lepam_restricted"])
        self.assertEqual(get_lepam_restricted_slots(), ["06:30", "16:00"])

        # Slot policy excludes BOTH 06:30 and 16:00 for Upanagam (is_lepam=True), NOT for Abhyangam
        allowed_upanagam = get_allowed_slot_values("IP", "Easy", therapy_name="Upanagam", therapy_code="LP_002")
        self.assertNotIn("06:30", allowed_upanagam)
        self.assertNotIn("16:00", allowed_upanagam)
        self.assertIn("08:30", allowed_upanagam)

        allowed_reg = get_allowed_slot_values("IP", "Medium", therapy_name="Abhyangam", therapy_code="REG_001")
        self.assertIn("06:30", allowed_reg)
        self.assertIn("16:00", allowed_reg)

        # Toggle LP_001 OFF via therapy_master_toggle_lepam AJAX -> 06:30 becomes allowed again!
        req_t = self.rf.post(
            f"/Masters/therapy/{self.th_lepam.pk}/toggle-lepam/",
            HTTP_X_REQUESTED_WITH="XMLHttpRequest",
        )
        req_t.user = self.user
        resp_t = therapy_master_toggle_lepam(req_t, self.th_lepam.pk)
        self.assertEqual(resp_t.status_code, 200)
        self.assertFalse(json.loads(resp_t.content)["is_lepam"])
        self.assertFalse(is_lepam_treatment("Lepam", "LP_001"))
        allowed_after_off = get_allowed_slot_values("IP", "Easy", therapy_name="Lepam", therapy_code="LP_001")
        self.assertIn("06:30", allowed_after_off)

    def test_therapy_entry_search_slots_allocate_update_and_draft_slot_api(self):
        # 1) search_therapies returns is_lepam accurately
        req_s = self.rf.get("/sheduling/therapy-entry/?action=search_therapies&q=Upanagam")
        req_s.user = self.user
        s_data = json.loads(therapy_entry(req_s).content)
        self.assertEqual(len(s_data), 1)
        self.assertTrue(s_data[0]["is_lepam"])

        # 2) action=slots with is_lepam=1 excludes 06:30; without it includes 06:30 with is_lepam_restricted=True
        req_sl_lp = self.rf.get("/sheduling/therapy-entry/?action=slots&filter_type=regular_only&is_lepam=1")
        req_sl_lp.user = self.user
        sl_lp = json.loads(therapy_entry(req_sl_lp).content)["slots"]
        self.assertNotIn("06:30", [x["start_time"] for x in sl_lp])
        self.assertIn("08:30", [x["start_time"] for x in sl_lp])

        req_sl_reg = self.rf.get("/sheduling/therapy-entry/?action=slots&filter_type=regular_only")
        req_sl_reg.user = self.user
        sl_reg = json.loads(therapy_entry(req_sl_reg).content)["slots"]
        slot_0630_item = next(x for x in sl_reg if x["start_time"] == "06:30")
        self.assertTrue(slot_0630_item["is_lepam_restricted"])

        # 3) action=allocate rejects Upanagam (is_lepam=True) at 06:30 with 400
        payload_bad = {
            "patient_reg_no": self.patient.pat_reg_no,
            "patient_name": self.patient.pat_name,
            "patient_sex": "Female",
            "patient_age": "35",
            "therapy_code": "LP_002",
            "therapy_name": "Upanagam",
            "from_date": self.target_date.isoformat(),
            "to_date": self.target_date.isoformat(),
            "days": 1,
            "slot": "06:30",
        }
        req_alloc_bad = self.rf.post(
            "/sheduling/therapy-entry/?action=allocate",
            data=json.dumps(payload_bad),
            content_type="application/json",
        )
        req_alloc_bad.user = self.user
        resp_bad = therapy_entry(req_alloc_bad)
        self.assertEqual(resp_bad.status_code, 400)
        self.assertEqual(json.loads(resp_bad.content)["error"], "lepam_restricted_slot")

        # 4) action=allocate allows Upanagam at 08:30 -> 200
        payload_ok = dict(payload_bad, slot="08:30")
        req_alloc_ok = self.rf.post(
            "/sheduling/therapy-entry/?action=allocate",
            data=json.dumps(payload_ok),
            content_type="application/json",
        )
        req_alloc_ok.user = self.user
        resp_ok = therapy_entry(req_alloc_ok)
        self.assertIn(resp_ok.status_code, (200, 201))
        alloc_id = json.loads(resp_ok.content).get("allocation_id") or json.loads(resp_ok.content).get("id")

        # 5) action=update_therapy rejects changing Upanagam's slot from 08:30 to 06:30
        req_upd_bad = self.rf.post(
            "/sheduling/therapy-entry/?action=update_therapy",
            data=json.dumps({"allocation_id": alloc_id, "slot": "06:30"}),
            content_type="application/json",
        )
        req_upd_bad.user = self.user
        resp_upd_bad = therapy_entry(req_upd_bad)
        self.assertEqual(resp_upd_bad.status_code, 400)
        self.assertEqual(json.loads(resp_upd_bad.content)["error"], "lepam_restricted_slot")

        # 6) draft_update_slot_api rejects moving Upanagam draft to 06:30
        bk = Booking.objects.get(allocation_id=alloc_id, date=self.target_date)
        req_du = self.rf.post(
            "/sheduling/api/draft/update-slot/",
            data=json.dumps({"booking_id": bk.id, "timeslot_id": self.slot_0630.id}),
            content_type="application/json",
        )
        req_du.user = self.user
        resp_du = draft_update_slot_api(req_du)
        self.assertEqual(resp_du.status_code, 400)
        self.assertIn("6:30 AM", json.loads(resp_du.content)["error"])

    def test_draft_conflict_checker_final_schedule_and_reschedule_enforce_lepam_toggle(self):
        # Create a pre-existing draft for Upanagam (is_lepam=True) sitting in restricted 06:30 slot
        alloc = TherapyAllocation.objects.create(
            patient=self.patient, therapy_code="LP_002", therapy_name="Upanagam",
            timeslot=self.slot_0630, from_date=self.target_date, to_date=self.target_date,
            days=1, status="active",
        )
        bk = Booking.objects.create(
            allocation=alloc, date=self.target_date, timeslot=self.slot_0630, status="draft",
        )

        # 1) Draft Conflict Checker flags it and marks 06:30 disallowed in slot picker
        conflict_res = check_draft_conflicts(self.target_date)
        conflict_ids = [c["id"] for c in conflict_res["conflicts"]]
        self.assertIn(f"slot_lepam_restrict_{bk.id}", conflict_ids)

        slot_opts = get_slot_options_for_draft_booking(bk.id)
        opt_0630 = next(s for s in slot_opts["slots"] if s["slot_time"] == "06:30")
        self.assertFalse(opt_0630["allowed"])
        self.assertIn("Lepam", opt_0630["status_label"])

        # 2) Pass 1 continuity skips locking for Lepam at restricted 06:30
        p1 = assign_continuity_therapists_pass1(bk, alloc, self.target_date, set(), create_bookings=True)
        self.assertFalse(p1["success"])
        self.assertEqual(p1["assigned_therapists"], [])

        # 3) Final Schedule (Pass 2) refuses to schedule Lepam at 06:30 and marks it failed
        tasks = expand_therapies_for_visit(alloc.id, self.target_date, create_bookings=True)
        bk.refresh_from_db()
        self.assertEqual(bk.status, "failed")
        self.assertIn("6:30 AM", bk.failure_reason)
        self.assertEqual(tasks[0]["status"], "FAILED")

        # 4) senior_swap_rescheduler rejects 06:30 for Upanagam
        ok_swap, _, err_swap = _check_slot_and_room_for_target(
            alloc, bk, self.target_date, self.slot_0630, {"total": 1}, True
        )
        self.assertFalse(ok_swap)
        self.assertIn("6:30 AM", err_swap)

        # 5) visit_rescheduler rejects preferred 06:30 and reschedules into an allowed slot (e.g. 08:30 / 10:00)
        resched_tasks = reschedule_therapy_visit(alloc.id, self.target_date, create_bookings=True)
        bk.refresh_from_db()
        self.assertEqual(bk.status, "scheduled")
        self.assertNotEqual(bk.timeslot_id, self.slot_0630.id)
        self.assertEqual(resched_tasks[0]["status"], "BOOKED")

        # 6) Meanwhile, a regular non-Lepam therapy at 06:30 schedules normally!
        alloc_reg = TherapyAllocation.objects.create(
            patient=self.patient, therapy_code="REG_001", therapy_name="Abhyangam",
            timeslot=self.slot_0630, from_date=self.target_date, to_date=self.target_date,
            days=1, status="active",
        )
        bk_reg = Booking.objects.create(
            allocation=alloc_reg, date=self.target_date, timeslot=self.slot_0630, status="draft",
        )
        expand_therapies_for_visit(alloc_reg.id, self.target_date, create_bookings=True)
        bk_reg.refresh_from_db()
        self.assertEqual(bk_reg.status, "scheduled")
        self.assertEqual(bk_reg.timeslot_id, self.slot_0630.id)
