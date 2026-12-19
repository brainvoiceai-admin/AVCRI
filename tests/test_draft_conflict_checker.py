"""
Tests for Draft Therapies Pre-Schedule Conflict & Duplicate Checker and Resolution APIs.
"""
import json
from datetime import date, time, timedelta
from unittest.mock import patch

import pytest
from django.test import Client, TestCase
from django.utils import timezone

from Patient.models import RoomBooking, RoomName, TreatmentRoom
from Sheduling.models import Booking, FinalScheduleRun, PatientSnapshot, TherapyAllocation
from allocation_engine.scheduling.draft_conflict_checker import (
    check_draft_schedule_conflicts,
    get_slot_options_for_draft_booking,
)
from authentication.models import CustomUser, Module, Role
from masters.models import SlotMaster, TherapyMaster


def _mk_room(room_no, *, floor="G", steam=False, vamanam=False, wc=False):
    rn, _ = RoomName.objects.get_or_create(name=f"Room {room_no}", defaults={"is_active": True})
    room, _ = TreatmentRoom.objects.get_or_create(
        room_no=room_no,
        defaults={
            "room_name": rn,
            "floor": floor,
            "is_active": True,
            "is_steam_room": steam,
            "is_vamanam_room": vamanam,
            "is_wheelchair_accessible": wc,
        },
    )
    room.is_active = True
    room.is_steam_room = steam
    room.is_vamanam_room = vamanam
    room.is_wheelchair_accessible = wc
    room.save()
    return room


@pytest.mark.django_db(transaction=True)
class DraftConflictCheckerAndApiTests(TestCase):
    def setUp(self):
        self.test_date = timezone.localdate() + timedelta(days=5)
        self.date_str = self.test_date.isoformat()

        self.slot_0830, _ = SlotMaster.objects.get_or_create(
            slot_number=301, defaults={"slot_time": time(8, 30), "is_active": True, "is_vasthi_slot": True}
        )
        self.slot_0830.slot_time = time(8, 30)
        self.slot_0830.is_active = True
        self.slot_0830.is_vasthi_slot = True
        self.slot_0830.save()

        self.slot_1000, _ = SlotMaster.objects.get_or_create(
            slot_number=302, defaults={"slot_time": time(10, 0), "is_active": True}
        )
        self.slot_1000.slot_time = time(10, 0)
        self.slot_1000.is_active = True
        self.slot_1000.save()

        self.slot_1430, _ = SlotMaster.objects.get_or_create(
            slot_number=303, defaults={"slot_time": time(14, 30), "is_active": True}
        )
        self.slot_1430.slot_time = time(14, 30)
        self.slot_1430.is_active = True
        self.slot_1430.save()

        self.tr1 = _mk_room("TR-1", floor="G")
        self.tr2 = _mk_room("TR-2", floor="G")
        self.trc1 = _mk_room("TRC-1", floor="C")

        self.th_easy = TherapyMaster.objects.create(
            therapy_code="THEB_DC_EASY",
            therapy_name="DC Easy Lepam",
            therapy_category="Easy",
            therapy_duration="30",
            bathing_required="No",
            treatment_room_required="Yes",
            total_no_of_therapist=1,
            no_of_senior_therapist=1,
            is_active=True,
        )
        self.th_easy2 = TherapyMaster.objects.create(
            therapy_code="THEB_DC_EASY2",
            therapy_name="DC Easy Shiroabhyanga",
            therapy_category="Easy",
            therapy_duration="30",
            bathing_required="No",
            treatment_room_required="Yes",
            total_no_of_therapist=1,
            no_of_senior_therapist=1,
            is_active=True,
        )
        self.th_hard1 = TherapyMaster.objects.create(
            therapy_code="THEB_DC_HARD1",
            therapy_name="DC Hard Abhyanga",
            therapy_category="Hard",
            therapy_duration="60",
            bathing_required="Yes",
            treatment_room_required="Yes",
            total_no_of_therapist=2,
            no_of_senior_therapist=1,
            no_of_junior_therapist=1,
            is_active=True,
        )
        self.th_hard2 = TherapyMaster.objects.create(
            therapy_code="THEB_DC_HARD2",
            therapy_name="DC Hard Navarakizhi",
            therapy_category="Hard",
            therapy_duration="60",
            bathing_required="Yes",
            treatment_room_required="Yes",
            total_no_of_therapist=2,
            no_of_senior_therapist=1,
            no_of_junior_therapist=1,
            is_active=True,
        )
        self.th_dp = TherapyMaster.objects.create(
            therapy_code="THEB_DC_DP",
            therapy_name="DC Dhara Pizhichil",
            therapy_category="Hard",
            therapy_duration="60",
            bathing_required="Yes",
            treatment_room_required="Yes",
            total_no_of_therapist=2,
            no_of_senior_therapist=1,
            no_of_junior_therapist=1,
            is_dhara_pizhichil=True,
            is_active=True,
        )

        self.pat_ds1 = PatientSnapshot.objects.create(
            pat_reg_no="990101",
            pat_name="DS1 Test Patient",
            pat_sex="Female",
            pat_age="40",
            pat_room_no="DS-1",
        )
        self.pat_ct1_a = PatientSnapshot.objects.create(
            pat_reg_no="990102",
            pat_name="Cottage Patient A",
            pat_sex="Female",
            pat_age="45",
            pat_room_no="CT-1",
        )
        self.pat_ct1_b = PatientSnapshot.objects.create(
            pat_reg_no="990103",
            pat_name="Cottage Patient B",
            pat_sex="Female",
            pat_age="48",
            pat_room_no="CT-1",
        )

        mod, _ = Module.objects.get_or_create(
            name="therapy_scheduling",
            defaults={"display_name": "Therapy Scheduling", "url_name": "Sheduling:scheduling_dashboard", "is_active": True},
        )
        role_obj, _ = Role.objects.get_or_create(
            name="super_admin",
            defaults={"display_name": "Super Admin", "is_active": True},
        )
        role_obj.modules.add(mod)

        self.admin_user, _ = CustomUser.objects.get_or_create(
            username="dc_admin_user",
            defaults={"role": "super_admin", "custom_role": role_obj, "is_staff": True, "is_superuser": True},
        )
        if self.admin_user.custom_role_id != role_obj.id:
            self.admin_user.custom_role = role_obj
            self.admin_user.save(update_fields=["custom_role"])
        self.client = Client()
        self.client.force_login(self.admin_user)

    def _mk_booking(self, patient, therapy, slot, *, status="draft", room=None, booking_date=None):
        d = booking_date or self.test_date
        alloc = TherapyAllocation.objects.create(
            patient=patient,
            therapy_code=therapy.therapy_code,
            therapy_name=therapy.therapy_name,
            timeslot=slot,
            room=room,
            from_date=d,
            to_date=d,
            days=1,
            status="draft" if status == "draft" else "allocated",
        )
        bk = Booking.objects.create(
            allocation=alloc,
            date=d,
            timeslot=slot,
            room=room,
            status=status,
            snapshot_therapy_name=therapy.therapy_name,
        )
        return alloc, bk

    def test_clean_drafts_return_no_conflicts_and_readonly(self):
        _, bk1 = self._mk_booking(self.pat_ds1, self.th_easy, self.slot_0830)
        _, bk2 = self._mk_booking(self.pat_ct1_a, self.th_easy2, self.slot_1000)

        with patch("allocation_engine.scheduling.draft_conflict_checker.is_patient_active", return_value=True):
            resp = self.client.get(f"/sheduling/scheduling/api/draft-conflicts/?date={self.date_str}")

        self.assertEqual(resp.status_code, 200)
        payload = resp.json()
        self.assertTrue(payload["success"])
        self.assertFalse(payload["has_conflicts"])
        self.assertEqual(payload["total_draft_count"], 2)
        self.assertEqual(payload["summary"]["total_issues"], 0)

        # Strictly read-only
        bk1.refresh_from_db()
        bk2.refresh_from_db()
        self.assertEqual(bk1.status, "draft")
        self.assertEqual(bk2.status, "draft")
        self.assertFalse(FinalScheduleRun.objects.filter(run_date=self.test_date).exists())

    def test_duplicate_draft_detected_and_resolved_via_cancel_api(self):
        _, bk1 = self._mk_booking(self.pat_ds1, self.th_easy, self.slot_0830)
        _, bk2 = self._mk_booking(self.pat_ds1, self.th_easy, self.slot_1000)

        with patch("allocation_engine.scheduling.draft_conflict_checker.is_patient_active", return_value=True):
            res = check_draft_schedule_conflicts(self.test_date)

        self.assertTrue(res["has_conflicts"])
        self.assertEqual(res["summary"]["duplicate_count"], 1)
        dup_conflict = res["conflicts"][0]
        self.assertEqual(dup_conflict["category"], "duplicate_entry")
        self.assertEqual(dup_conflict["booking_id"], bk2.id)
        self.assertEqual(len(dup_conflict["entries"]), 2)
        self.assertIn(str(bk1.id), res["booking_flags"])
        self.assertIn(str(bk2.id), res["booking_flags"])

        # Remove duplicate via API
        del_resp = self.client.post(
            "/sheduling/scheduling/api/draft-cancel-booking/",
            data=json.dumps({"booking_id": bk2.id, "scope": "single_date"}),
            content_type="application/json",
        )
        self.assertEqual(del_resp.status_code, 200)
        self.assertTrue(del_resp.json()["success"])
        bk2.refresh_from_db()
        self.assertEqual(bk2.status, "cancelled")

        with patch("allocation_engine.scheduling.draft_conflict_checker.is_patient_active", return_value=True):
            res_after = check_draft_schedule_conflicts(self.test_date)
        self.assertFalse(res_after["has_conflicts"])

    def test_same_patient_slot_conflict_detected_and_resolved_via_slot_update_api(self):
        _, bk1 = self._mk_booking(self.pat_ds1, self.th_easy, self.slot_1000)
        _, bk2 = self._mk_booking(self.pat_ds1, self.th_easy2, self.slot_1000)

        with patch("allocation_engine.scheduling.draft_conflict_checker.is_patient_active", return_value=True):
            res = check_draft_schedule_conflicts(self.test_date)

        self.assertTrue(res["has_conflicts"])
        self.assertEqual(res["summary"]["slot_conflict_count"], 1)
        self.assertEqual(res["conflicts"][0]["code"], "same_patient_same_slot")

        # Preview slots for bk2 -> 10:00 AM should be marked patient_busy, 14:30 should be available
        slots_preview = get_slot_options_for_draft_booking(bk2.id)
        self.assertTrue(slots_preview["success"])
        by_time = {s["slot_time"]: s for s in slots_preview["slots"]}
        self.assertTrue(by_time["10:00"]["patient_busy"])
        self.assertTrue(by_time["14:30"]["is_recommended"])

        # Fix conflict by moving bk2 to 14:30
        upd_resp = self.client.post(
            "/sheduling/scheduling/api/draft-update-slot/",
            data=json.dumps({"booking_id": bk2.id, "timeslot_id": self.slot_1430.id, "apply_to": "single_date"}),
            content_type="application/json",
        )
        self.assertEqual(upd_resp.status_code, 200)
        self.assertTrue(upd_resp.json()["success"])

        with patch("allocation_engine.scheduling.draft_conflict_checker.is_patient_active", return_value=True):
            res_after = check_draft_schedule_conflicts(self.test_date)
        self.assertFalse(res_after["has_conflicts"])

    def test_hard_treatment_same_session_conflict_detected(self):
        _, bk1 = self._mk_booking(self.pat_ds1, self.th_hard1, self.slot_0830)
        _, bk2 = self._mk_booking(self.pat_ds1, self.th_hard2, self.slot_1000)

        with patch("allocation_engine.scheduling.draft_conflict_checker.is_patient_active", return_value=True):
            res = check_draft_schedule_conflicts(self.test_date)

        self.assertTrue(res["has_conflicts"])
        self.assertEqual(res["summary"]["slot_conflict_count"], 1)
        self.assertEqual(res["conflicts"][0]["code"], "hard_treatment_same_session")
        self.assertEqual(res["conflicts"][0]["booking_id"], bk2.id)

    def test_room_pool_exhaustion_conflict_for_cottage_patients_detected(self):
        # Two CT-1 patients both scheduled in 10:00 AM -> only 1 TRC-1 room exists!
        _, bk_a = self._mk_booking(self.pat_ct1_a, self.th_easy, self.slot_1000)
        _, bk_b = self._mk_booking(self.pat_ct1_b, self.th_easy2, self.slot_1000)

        with patch("allocation_engine.scheduling.draft_conflict_checker.is_patient_active", return_value=True):
            res = check_draft_schedule_conflicts(self.test_date)

        self.assertTrue(res["has_conflicts"])
        self.assertEqual(res["summary"]["room_conflict_count"], 1)
        room_conf = [c for c in res["conflicts"] if c["category"] == "room_conflict"][0]
        self.assertEqual(room_conf["code"], "room_pool_exhausted")
        self.assertEqual(room_conf["booking_id"], bk_b.id)
        self.assertEqual(room_conf["conflicting_with"][0]["booking_id"], bk_a.id)

    def test_dhara_pizhichil_strict_room_conflict_against_scheduled_booking(self):
        # Prior day Dhara booking locked TR-1 for pat_ds1
        prev_date = self.test_date - timedelta(days=1)
        self._mk_booking(self.pat_ds1, self.th_dp, self.slot_0830, status="scheduled", room=self.tr1, booking_date=prev_date)

        # On test_date, TR-1 is already occupied at 08:30 by pat_ct1_a
        _, sched_occ = self._mk_booking(self.pat_ct1_a, self.th_easy, self.slot_0830, status="scheduled", room=self.tr1)
        RoomBooking.objects.create(
            room=self.tr1,
            date=self.test_date,
            time_slot=self.slot_0830,
            therapy_name=self.th_easy.therapy_name,
            patient_id=self.pat_ct1_a.id,
            visit=sched_occ,
            status="BOOKED",
        )

        # Draft Dhara booking for pat_ds1 at 08:30 -> must report dhara_room_conflict
        _, draft_dp = self._mk_booking(self.pat_ds1, self.th_dp, self.slot_0830, status="draft")

        with patch("allocation_engine.scheduling.draft_conflict_checker.is_patient_active", return_value=True):
            res = check_draft_schedule_conflicts(self.test_date)

        self.assertTrue(res["has_conflicts"])
        room_confs = [c for c in res["conflicts"] if c["category"] == "room_conflict"]
        self.assertEqual(len(room_confs), 1)
        self.assertEqual(room_confs[0]["code"], "dhara_room_conflict")
        self.assertEqual(room_confs[0]["booking_id"], draft_dp.id)

    def test_draft_conflicts_against_already_scheduled_same_slot_and_therapy(self):
        self._mk_booking(self.pat_ds1, self.th_easy, self.slot_1000, status="scheduled", room=self.tr1)
        _, dup_draft = self._mk_booking(self.pat_ds1, self.th_easy, self.slot_1000, status="draft")
        _, diff_slot_draft = self._mk_booking(self.pat_ds1, self.th_easy2, self.slot_1000, status="draft")

        with patch("allocation_engine.scheduling.draft_conflict_checker.is_patient_active", return_value=True):
            res = check_draft_schedule_conflicts(self.test_date)

        self.assertTrue(res["has_conflicts"])
        codes = {c["code"] for c in res["conflicts"]}
        self.assertIn("duplicate_scheduled_therapy", codes)
        self.assertIn("patient_already_scheduled_in_slot", codes)
        self.assertIn(str(dup_draft.id), res["booking_flags"])
        self.assertIn(str(diff_slot_draft.id), res["booking_flags"])

    def test_explicit_room_conflict_and_draft_slots_api(self):
        RoomBooking.objects.create(
            room=self.tr1,
            date=self.test_date,
            time_slot=self.slot_1000,
            therapy_name=self.th_easy.therapy_name,
            patient_id=self.pat_ds1.id,
            status="BOOKED",
        )
        _, draft_exp = self._mk_booking(self.pat_ct1_a, self.th_easy2, self.slot_1000, status="draft", room=self.tr1)

        with patch("allocation_engine.scheduling.draft_conflict_checker.is_patient_active", return_value=True):
            res = check_draft_schedule_conflicts(self.test_date)
        self.assertTrue(res["has_conflicts"])
        self.assertEqual(res["conflicts"][0]["code"], "explicit_room_conflict")

        slots_resp = self.client.get(f"/sheduling/scheduling/api/draft-slots/?booking_id={draft_exp.id}")
        self.assertEqual(slots_resp.status_code, 200)
        slots_payload = slots_resp.json()
        self.assertTrue(slots_payload["success"])
        self.assertTrue(any(s["slot_time"] == "10:00" and s["is_current"] for s in slots_payload["slots"]))

    def test_conflicts_sorted_by_patient_room_hierarchy(self):
        # Create duplicates for CT-1 (order 3) and DS-1 (order 1) -> DS-1 must come before CT-1
        self._mk_booking(self.pat_ct1_a, self.th_easy, self.slot_0830)
        self._mk_booking(self.pat_ct1_a, self.th_easy, self.slot_1000)
        self._mk_booking(self.pat_ds1, self.th_easy2, self.slot_0830)
        self._mk_booking(self.pat_ds1, self.th_easy2, self.slot_1000)

        with patch("allocation_engine.scheduling.draft_conflict_checker.is_patient_active", return_value=True):
            res = check_draft_schedule_conflicts(self.test_date)

        rooms_in_order = [c["patient_room_no"] for c in res["conflicts"]]
        self.assertEqual(rooms_in_order, ["DS-1", "CT-1"])

    def test_duplicate_hard_therapies_grouped_without_false_vamanam_or_hard_alerts(self):
        slot_0630, _ = SlotMaster.objects.get_or_create(
            slot_number=300, defaults={"slot_time": time(6, 30), "is_active": True, "is_vamanam_slot": True}
        )
        slot_0630.slot_time = time(6, 30)
        slot_0630.is_active = True
        slot_0630.is_vamanam_slot = True
        slot_0630.save()

        # 3 duplicate entries of Dhara & Pizhichil (Hard) at 06:30, 08:30, 14:30 with NO Vamanam on date
        self._mk_booking(self.pat_ct1_a, self.th_dp, slot_0630)
        self._mk_booking(self.pat_ct1_a, self.th_dp, self.slot_0830)
        self._mk_booking(self.pat_ct1_a, self.th_dp, self.slot_1430)

        with patch("allocation_engine.scheduling.draft_conflict_checker.is_patient_active", return_value=True):
            res = check_draft_schedule_conflicts(self.test_date)

        self.assertTrue(res["has_conflicts"])
        self.assertEqual(len(res["conflicts"]), 1)
        c = res["conflicts"][0]
        self.assertEqual(c["category"], "duplicate_entry")
        self.assertEqual(len(c["entries"]), 3)
        self.assertEqual([e["slot_time"] for e in c["entries"]], ["06:30", "08:30", "14:30"])
        self.assertEqual(res["summary"]["slot_conflict_count"], 0)

    def test_vamanam_slot_0630_allows_other_patients_and_blocks_same_patient_or_exclusive_timings(self):
        slot_0630, _ = SlotMaster.objects.get_or_create(
            slot_number=300, defaults={"slot_time": time(6, 30), "is_active": True, "is_vamanam_slot": True}
        )
        slot_0630.slot_time = time(6, 30)
        slot_0630.is_active = True
        slot_0630.is_vamanam_slot = True
        slot_0630.save()

        _, reg_bk = self._mk_booking(self.pat_ds1, self.th_easy2, slot_0630)

        # No Vamanam on date -> 06:30 is allowed for regular non-Lepam therapy!
        with patch("allocation_engine.scheduling.draft_conflict_checker.is_patient_active", return_value=True):
            res_clear = check_draft_schedule_conflicts(self.test_date)
        self.assertFalse(res_clear["has_conflicts"])

        _mk_room("TR-VAM", floor="G", vamanam=True)
        # Add a Vamanam therapy for another patient on the same date at 06:30 -> other patients' 06:30 regular therapies remain valid!
        th_vam = TherapyMaster.objects.create(
            therapy_code="THEB126",
            therapy_name="Vamanam",
            therapy_category="Hard",
            therapy_duration="60",
            bathing_required="No",
            treatment_room_required="Yes",
            total_no_of_therapist=1,
            no_of_senior_therapist=1,
            is_vamanam=True,
            is_active=True,
        )
        self._mk_booking(self.pat_ct1_a, th_vam, slot_0630)

        with patch("allocation_engine.scheduling.draft_conflict_checker.is_patient_active", return_value=True):
            res_vam = check_draft_schedule_conflicts(self.test_date)
        self.assertFalse(res_vam["has_conflicts"])
        self.assertEqual([c for c in res_vam["conflicts"] if c["booking_id"] == reg_bk.id], [])

        # Same patient having Vamanam and another therapy in 06:30 IS still a conflict
        _, same_pat_bk = self._mk_booking(self.pat_ct1_a, self.th_easy2, slot_0630)
        with patch("allocation_engine.scheduling.draft_conflict_checker.is_patient_active", return_value=True):
            res_same_pat = check_draft_schedule_conflicts(self.test_date)
        self.assertTrue(res_same_pat["has_conflicts"])
        self.assertTrue(
            any(
                c.get("booking_id") == same_pat_bk.id
                or any(p.get("booking_id") == same_pat_bk.id for p in c.get("conflicting_with", []))
                for c in res_same_pat["conflicts"]
            )
        )

        # Exclusive early Vamanam timing (05:00) IS blocked for non-Vamanam therapies
        slot_0500, _ = SlotMaster.objects.get_or_create(
            slot_number=304, defaults={"slot_time": time(5, 0), "is_active": True, "is_vamanam_slot": False}
        )
        slot_0500.slot_time = time(5, 0)
        slot_0500.is_active = True
        slot_0500.save()
        _, early_bk = self._mk_booking(self.pat_ct1_b, self.th_easy2, slot_0500)
        with patch("allocation_engine.scheduling.draft_conflict_checker.is_patient_active", return_value=True):
            res_early = check_draft_schedule_conflicts(self.test_date)
        early_confs = [c for c in res_early["conflicts"] if c["booking_id"] == early_bk.id]
        self.assertEqual(len(early_confs), 1)
        self.assertEqual(early_confs[0]["code"], "slot_policy_violation")

    def test_vasthi_and_regular_same_slot_shows_both_and_marks_vasthi_fixed(self):
        th_pizh = TherapyMaster.objects.create(
            therapy_code="THEB_DC_PIZ",
            therapy_name="*pizhichil(4)",
            therapy_category="Easy",
            therapy_duration="60",
            bathing_required="Yes",
            treatment_room_required="Yes",
            total_no_of_therapist=1,
            no_of_senior_therapist=1,
            is_active=True,
        )
        th_vasthi = TherapyMaster.objects.create(
            therapy_code="THEB_DC_VAS",
            therapy_name="ksheera vasthi",
            therapy_category="Easy",
            therapy_duration="30",
            bathing_required="No",
            treatment_room_required="Yes",
            total_no_of_therapist=1,
            no_of_senior_therapist=1,
            is_vasthi=True,
            is_active=True,
        )
        _, bk_pizh = self._mk_booking(self.pat_ds1, th_pizh, self.slot_0830)
        _, bk_vas = self._mk_booking(self.pat_ds1, th_vasthi, self.slot_0830)

        with patch("allocation_engine.scheduling.draft_conflict_checker.is_patient_active", return_value=True):
            res = check_draft_schedule_conflicts(self.test_date)

        self.assertTrue(res["has_conflicts"])
        slot_confs = [c for c in res["conflicts"] if c["code"] == "same_patient_same_slot"]
        self.assertEqual(len(slot_confs), 1)
        entries = slot_confs[0]["entries"]
        self.assertEqual(len(entries), 2)
        by_bid = {e["booking_id"]: e for e in entries}
        self.assertTrue(by_bid[bk_vas.id]["is_fixed_slot"])
        self.assertFalse(by_bid[bk_vas.id]["can_change_slot"])
        self.assertFalse(by_bid[bk_pizh.id]["is_fixed_slot"])
        self.assertTrue(by_bid[bk_pizh.id]["can_change_slot"])
        self.assertEqual(slot_confs[0]["booking_id"], bk_pizh.id)

    def test_hard_treatment_slot_policy_and_vamanam_only_slots_hidden(self):
        # Set up 05:00, 05:30, 11:30, 14:30, 17:30 SlotMaster records
        slot_0500, _ = SlotMaster.objects.get_or_create(
            slot_number=310, defaults={"slot_time": time(5, 0), "is_active": True, "is_vamanam_slot": True}
        )
        slot_0500.slot_time = time(5, 0)
        slot_0500.is_active = True
        slot_0500.is_vamanam_slot = True
        slot_0500.save()

        slot_0530, _ = SlotMaster.objects.get_or_create(
            slot_number=311, defaults={"slot_time": time(5, 30), "is_active": True, "is_vamanam_slot": True}
        )
        slot_0530.slot_time = time(5, 30)
        slot_0530.is_active = True
        slot_0530.is_vamanam_slot = True
        slot_0530.save()

        slot_1130, _ = SlotMaster.objects.get_or_create(
            slot_number=312, defaults={"slot_time": time(11, 30), "is_active": True}
        )
        slot_1130.slot_time = time(11, 30)
        slot_1130.is_active = True
        slot_1130.save()

        slot_1730, _ = SlotMaster.objects.get_or_create(
            slot_number=313, defaults={"slot_time": time(17, 30), "is_active": True}
        )
        slot_1730.slot_time = time(17, 30)
        slot_1730.is_active = True
        slot_1730.save()

        _, bk_hard = self._mk_booking(self.pat_ds1, self.th_hard1, self.slot_0830)
        # Put a second Hard treatment in 11:30 to verify check_draft_schedule_conflicts flags 11:30
        _, bk_hard_1130 = self._mk_booking(self.pat_ct1_a, self.th_hard2, slot_1130)
        # Put an Easy non-Vamanam treatment in 05:00 to verify 05:00 is rejected for non-Vamanam
        _, bk_non_vam_0500 = self._mk_booking(self.pat_ct1_b, self.th_easy2, slot_0500)

        with patch("allocation_engine.scheduling.draft_conflict_checker.is_patient_active", return_value=True):
            slots_payload = get_slot_options_for_draft_booking(bk_hard.id)
            res = check_draft_schedule_conflicts(self.test_date)

        self.assertTrue(slots_payload["success"])
        slot_keys = [s["slot_time"] for s in slots_payload["slots"]]
        # 5:00 AM and 5:30 AM are Vamanam-only and must NOT be shown for non-Vamanam
        self.assertNotIn("05:00", slot_keys)
        self.assertNotIn("05:30", slot_keys)

        by_key = {s["slot_time"]: s for s in slots_payload["slots"]}
        # 11:30 AM and 5:30 PM are restricted for Hard/Special treatments
        self.assertIn("11:30", by_key)
        self.assertIn("17:30", by_key)
        self.assertFalse(by_key["11:30"]["allowed"])
        self.assertFalse(by_key["17:30"]["allowed"])
        # 14:30 should be allowed (since evening session has no Hard conflict and rooms are free)
        self.assertTrue(by_key["14:30"]["allowed"])

        # check_draft_schedule_conflicts flags 11:30 Hard violation and 05:00 non-Vamanam violation
        violations = [c for c in res["conflicts"] if c["code"] == "slot_policy_violation"]
        viol_bids = {c["booking_id"] for c in violations}
        self.assertIn(bk_hard_1130.id, viol_bids)
        self.assertIn(bk_non_vam_0500.id, viol_bids)

        # API draft-update-slot rejects 11:30, 17:30, 05:00, 05:30 for Hard treatment, accepts 14:30
        with patch("allocation_engine.scheduling.draft_conflict_checker.is_patient_active", return_value=True):
            for forbidden_slot in (slot_1130, slot_1730, slot_0500, slot_0530):
                resp = self.client.post(
                    "/sheduling/scheduling/api/draft-update-slot/",
                    data=json.dumps({"booking_id": bk_hard.id, "timeslot_id": forbidden_slot.id}),
                    content_type="application/json",
                )
                self.assertEqual(resp.status_code, 400, f"Expected 400 for slot {forbidden_slot.slot_time}")
                err_msg = (resp.json().get("error") or "").lower()
                self.assertNotIn("required", err_msg)

            ok_resp = self.client.post(
                "/sheduling/scheduling/api/draft-update-slot/",
                data=json.dumps({"booking_id": bk_hard.id, "timeslot_id": self.slot_1430.id}),
                content_type="application/json",
            )
            self.assertEqual(ok_resp.status_code, 200)
            bk_hard.refresh_from_db()
            self.assertEqual(bk_hard.timeslot_id, self.slot_1430.id)

    def test_check_conflicts_button_is_separate_from_final_schedule(self):
        from pathlib import Path

        page_resp = self.client.get("/sheduling/scheduling/")
        self.assertEqual(page_resp.status_code, 200)
        html = page_resp.content.decode("utf-8")
        self.assertIn('id="check-conflicts-btn"', html)
        self.assertIn("Check Conflicts", html)
        self.assertIn('id="final-schedule-btn"', html)

        js_path = Path(__file__).resolve().parent.parent / "static" / "js" / "scheduling.js"
        js_src = js_path.read_text(encoding="utf-8")
        self.assertIn("_bindClick('check-conflicts-btn', triggerCheckDraftConflicts)", js_src)

        fn_start = js_src.index("function triggerFinalSchedule()")
        fn_end = js_src.index("function confirmAndRunFinalSchedule(")
        trigger_fn_body = js_src[fn_start:fn_end]
        self.assertNotIn("draft-conflicts", trigger_fn_body)
        self.assertNotIn("openDraftConflictReviewModal", trigger_fn_body)
        self.assertIn("confirmAndRunFinalSchedule(selectedDate)", trigger_fn_body)

