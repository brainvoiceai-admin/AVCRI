"""
Regression test suite for Helping Therapist creation, rescheduling fallback,
reschedule modal option reporting, and bulk reschedule recovery.
"""
import json
from datetime import date, time

import pytest
from django.contrib.auth import get_user_model
from django.test import Client, RequestFactory, TestCase

from allocation_engine.core.allocators.therapist_allocator import (
    RESCHEDULING_THERAPIST_CONFIG,
    allocate_therapists,
    allocate_therapists_with_grade_substitution,
)
from masters.models import (
    SlotMaster,
    TherapistGrade,
    TherapistMaster,
    TherapyMaster,
)
from Patient.models import (
    RoomName,
    Therapist as PatientTherapist,
    TherapistBooking,
    TreatmentRoom,
)
from Sheduling.models import (
    Booking,
    HelpingTherapistAllocationLog,
    PatientSnapshot,
    TherapyAllocation,
)
from Sheduling.views import (
    emergency_available_therapists_api,
    reschedule_all_failed_api,
    reschedule_options_api,
    reschedule_therapy_api,
)

User = get_user_model()
FUTURE_DATE = date(2099, 12, 15)


@pytest.mark.django_db(transaction=True)
class HelpingTherapistWorkflowRegressionTests(TestCase):
    def setUp(self):
        self.rf = RequestFactory()
        self.user, _ = User.objects.get_or_create(
            username="ht_reg_super_admin",
            defaults={
                "is_superuser": True,
                "is_staff": True,
                "role": "super_admin",
                "first_name": "Super",
                "last_name": "Admin",
            },
        )
        self.user.role = "super_admin"
        self.user.is_superuser = True
        self.user.is_staff = True
        self.user.save()
        self.user.has_module_access = lambda mod: True

        self.grade_senior, _ = TherapistGrade.objects.get_or_create(
            name="Senior Therapist",
            defaults={"display_order": 2, "is_active": True},
        )
        self.grade_junior, _ = TherapistGrade.objects.get_or_create(
            name="Junior Therapist",
            defaults={"display_order": 3, "is_active": True},
        )

        self.slot_0930, _ = SlotMaster.objects.get_or_create(
            slot_number=2,
            defaults={"slot_time": time(8, 30), "is_active": True},
        )
        if self.slot_0930.slot_time != time(8, 30):
            self.slot_0930.slot_time = time(8, 30)
            self.slot_0930.save(update_fields=["slot_time"])
        self.slot_1100, _ = SlotMaster.objects.get_or_create(
            slot_number=3,
            defaults={"slot_time": time(10, 0), "is_active": True},
        )
        if self.slot_1100.slot_time != time(10, 0):
            self.slot_1100.slot_time = time(10, 0)
            self.slot_1100.save(update_fields=["slot_time"])

        rn, _ = RoomName.objects.get_or_create(name="HT Room 1", defaults={"is_active": True})
        self.room1, _ = TreatmentRoom.objects.get_or_create(
            room_no="HTR-1",
            defaults={"room_name": rn, "floor": "G", "is_wheelchair_accessible": True, "is_active": True},
        )

        self.therapy_2th_bath, _ = TherapyMaster.objects.get_or_create(
            therapy_code="HT_TH_2B",
            defaults={
                "therapy_name": "Abhyanga Two Therapist",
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
        self.therapy_1th_nobath, _ = TherapyMaster.objects.get_or_create(
            therapy_code="HT_TH_1N",
            defaults={
                "therapy_name": "Udwarthanam Single",
                "therapy_category": "Easy",
                "therapy_duration": "45",
                "bathing_required": "No",
                "treatment_room_required": "Yes",
                "total_no_of_therapist": 1,
                "no_of_senior_therapist": 1,
                "is_active": True,
            },
        )

        self.patient_main = PatientSnapshot.objects.create(
            pat_reg_no="REG_HT_001",
            pat_name="Helping Test Patient",
            pat_sex="Male",
            pat_age="45",
        )
        self.patient_blocker = PatientSnapshot.objects.create(
            pat_reg_no="REG_HT_BLK",
            pat_name="Blocker Patient",
            pat_sex="Male",
            pat_age="40",
        )

    def tearDown(self):
        TherapistBooking.objects.filter(date=FUTURE_DATE).delete()
        HelpingTherapistAllocationLog.objects.filter(date=FUTURE_DATE).delete()
        Booking.objects.filter(date=FUTURE_DATE).delete()

    def _authed_post(self, view_fn, url, payload):
        req = self.rf.post(url, data=json.dumps(payload), content_type="application/json")
        req.user = self.user
        return view_fn(req)

    def _book_therapist(self, therapist, slot, reg_no=None):
        TherapistBooking.objects.create(
            therapist=therapist,
            patient_id=reg_no if reg_no is not None else self.patient_blocker.id,
            date=FUTURE_DATE,
            time_slot=slot,
            status="BOOKED",
        )

    def test_add_new_therapist_as_helping_creates_synced_patient_therapist_and_is_considered(self):
        """Adding a new therapist via TherapistMasterCreateView with is_helping_therapist checked
        saves the flag cleanly, syncs Patient.models.Therapist, and allows immediate fallback."""
        client = Client()
        client.force_login(self.user)

        resp = client.post(
            "/masters/therapists/add/",
            data={
                "therapist_name": "Newly Added Helper",
                "therapist_grade": self.grade_junior.pk,
                "employee_code": "EMP_NEW_HT_901",
                "therapist_gender": "Male",
                "is_bathing_therapist": "",
                "is_helping_therapist": "on",
                "is_active": "on",
            },
        )
        assert resp.status_code in (302, 200)

        new_tm = TherapistMaster.objects.filter(employee_code="EMP_NEW_HT_901").first()
        assert new_tm is not None
        assert new_tm.is_helping_therapist is True
        assert new_tm.is_bathing_therapist is False

        synced_pt = PatientTherapist.objects.filter(therapist_code=new_tm.therapist_code).first()
        assert synced_pt is not None
        assert synced_pt.therapist_name == "Newly Added Helper"

        reqs_exact = {
            "total": 1,
            "junior": 1,
            "therapy_name": self.therapy_1th_nobath.therapy_name,
            "therapy_code": self.therapy_1th_nobath.therapy_code,
        }
        # Without helping fallback -> cannot allocate the helping therapist
        none_res = allocate_therapists(
            FUTURE_DATE,
            self.slot_0930,
            reqs_exact,
            needs_bathing=False,
            patient_gender="Male",
            patient_id=self.patient_main.pat_reg_no,
            allow_helping_fallback=False,
        )
        assert len(none_res) == 0

        # With helping fallback -> newly added helping therapist is immediately considered
        help_res = allocate_therapists(
            FUTURE_DATE,
            self.slot_0930,
            reqs_exact,
            needs_bathing=False,
            patient_gender="Male",
            patient_id=self.patient_main.pat_reg_no,
            allow_helping_fallback=True,
        )
        assert [t.therapist_code for t in help_res] == [new_tm.therapist_code]

        # Even if treatment asks for Senior, rescheduling fallback picks the newly added Junior helper
        reqs_senior = {
            "total": 1,
            "senior": 1,
            "therapy_name": self.therapy_1th_nobath.therapy_name,
            "therapy_code": self.therapy_1th_nobath.therapy_code,
        }
        resched_help = allocate_therapists(
            FUTURE_DATE,
            self.slot_0930,
            reqs_senior,
            needs_bathing=False,
            patient_gender="Male",
            patient_id=self.patient_main.pat_reg_no,
            allow_helping_fallback=True,
            config=RESCHEDULING_THERAPIST_CONFIG,
        )
        assert [t.therapist_code for t in resched_help] == [new_tm.therapist_code]

    def test_non_bathing_helping_therapist_allowed_when_primary_covers_bathing(self):
        """For 2-therapist bathing therapy, when 1 primary bathing therapist is free and the second
        slot needs a helping therapist, a non-bathing helping therapist must still be eligible."""
        p_bath = TherapistMaster.objects.create(
            therapist_code="TH_P_BATH_1",
            therapist_name="Primary Bathing Senior",
            therapist_gender="Male",
            therapist_grade=self.grade_senior,
            employee_code="EMP_PB_1",
            is_bathing_therapist=True,
            is_helping_therapist=False,
            is_active=True,
        )
        ht_nobath = TherapistMaster.objects.create(
            therapist_code="TH_HT_NB_1",
            therapist_name="New Non-Bathing Helper",
            therapist_gender="Male",
            therapist_grade=self.grade_junior,
            employee_code="EMP_HTNB_1",
            is_bathing_therapist=False,
            is_helping_therapist=True,
            is_active=True,
        )

        reqs = {
            "total": 2,
            "senior": 1,
            "junior": 1,
            "bathing_therapists_count": 1,
            "therapy_name": self.therapy_2th_bath.therapy_name,
            "therapy_code": self.therapy_2th_bath.therapy_code,
        }
        res = allocate_therapists_with_grade_substitution(
            FUTURE_DATE,
            self.slot_0930,
            reqs,
            needs_bathing=True,
            patient_gender="Male",
            allow_helping_fallback=True,
            patient_id=self.patient_main.pat_reg_no,
            create_audit_logs=False,
        )
        codes = [t.therapist_code for t in res]
        assert len(codes) == 2
        assert p_bath.therapist_code in codes
        assert ht_nobath.therapist_code in codes

    def test_reschedule_options_shows_available_helping_and_non_helping_failure_reasons(self):
        """Failed booking with therapist_unavailable shows can_use_helping_in_registered_slot=True,
        lists available_helping_therapists, exposes helping-assisted alternate slots, and stays read-only."""
        p_bath = TherapistMaster.objects.create(
            therapist_code="TH_OPT_PB",
            therapist_name="Option Primary Bath",
            therapist_gender="Male",
            therapist_grade=self.grade_senior,
            employee_code="EMP_OPTPB",
            is_bathing_therapist=True,
            is_helping_therapist=False,
            is_active=True,
        )
        p_busy = TherapistMaster.objects.create(
            therapist_code="TH_OPT_BUSY",
            therapist_name="Option Busy Primary",
            therapist_gender="Male",
            therapist_grade=self.grade_junior,
            employee_code="EMP_OPTBSY",
            is_bathing_therapist=False,
            is_helping_therapist=False,
            is_active=True,
        )
        ht_free = TherapistMaster.objects.create(
            therapist_code="TH_OPT_HT",
            therapist_name="Option Free Helper",
            therapist_gender="Male",
            therapist_grade=self.grade_junior,
            employee_code="EMP_OPTHT",
            is_bathing_therapist=False,
            is_helping_therapist=True,
            is_active=True,
        )

        # Busy primary therapist is booked in BOTH slots so only helping therapist can complete the 2-therapist session
        self._book_therapist(p_busy, self.slot_0930)
        self._book_therapist(p_busy, self.slot_1100)

        alloc = TherapyAllocation.objects.create(
            patient=self.patient_main,
            therapy_name=self.therapy_2th_bath.therapy_name,
            therapy_code=self.therapy_2th_bath.therapy_code,
            from_date=FUTURE_DATE,
            to_date=FUTURE_DATE,
            days=1,
            timeslot=self.slot_0930,
            room=self.room1,
            status="failed",
        )
        booking = Booking.objects.create(
            allocation=alloc,
            date=FUTURE_DATE,
            timeslot=self.slot_0930,
            room=None,
            status="failed",
            failure_reason="therapist_unavailable",
            snapshot_therapy_name=alloc.therapy_name,
        )

        before_tb = TherapistBooking.objects.count()
        before_logs = HelpingTherapistAllocationLog.objects.count()

        resp = self._authed_post(
            reschedule_options_api,
            "/sheduling/api/reschedule-options/",
            {"allocation_id": alloc.id, "date": str(FUTURE_DATE)},
        )
        assert resp.status_code == 200
        payload = json.loads(resp.content)
        assert payload["success"] is True
        assert payload["is_shortage_failure"] is True
        assert payload["can_use_helping_in_registered_slot"] is True
        assert any(h["code"] == ht_free.therapist_code for h in payload["available_helping_therapists"])

        alt_1100 = [s for s in payload["available_slots"] if s["slot_id"] == self.slot_1100.id]
        assert len(alt_1100) == 1
        assert alt_1100[0]["uses_helping_therapist"] is True
        assert any(h["code"] == ht_free.therapist_code for h in alt_1100[0]["helping_therapists"])

        # Preview must stay strictly read-only
        assert TherapistBooking.objects.count() == before_tb
        assert HelpingTherapistAllocationLog.objects.count() == before_logs

        # Confirm Option B alternate slot WITH allow_helping_fallback=True actually schedules using helping therapist
        res_confirm = self._authed_post(
            reschedule_therapy_api,
            "/sheduling/api/reschedule-therapy/",
            {
                "allocation_id": alloc.id,
                "date": str(FUTURE_DATE),
                "target_slot_id": self.slot_1100.id,
                "use_registered_slot": False,
                "allow_helping_fallback": True,
            },
        )
        assert res_confirm.status_code == 200
        confirm_data = json.loads(res_confirm.content)
        assert confirm_data["success"] is True
        booking.refresh_from_db()
        assert booking.status == "scheduled"
        assigned_codes = set(booking.assignments.filter(status="assigned").values_list("therapist__therapist_code", flat=True))
        assert assigned_codes == {p_bath.therapist_code, ht_free.therapist_code}

    def test_reschedule_all_failed_recovers_with_helping_therapist(self):
        """reschedule_all_failed_api recovers therapist-unavailable failed treatments when helping
        therapists are available even if helping_allocation_ids was not explicitly pre-populated."""
        p_busy = TherapistMaster.objects.create(
            therapist_code="TH_RAF_BSY",
            therapist_name="RAF Busy Primary",
            therapist_gender="Male",
            therapist_grade=self.grade_senior,
            employee_code="EMP_RAF_BSY",
            is_bathing_therapist=True,
            is_helping_therapist=False,
            is_active=True,
        )
        ht_free = TherapistMaster.objects.create(
            therapist_code="TH_RAF_HT",
            therapist_name="RAF Free Helping",
            therapist_gender="Male",
            therapist_grade=self.grade_senior,
            employee_code="EMP_RAF_HT",
            is_bathing_therapist=True,
            is_helping_therapist=True,
            is_active=True,
        )

        # Busy primary is booked in all upcoming slots on FUTURE_DATE
        for sl in SlotMaster.objects.filter(is_active=True):
            self._book_therapist(p_busy, sl)

        alloc = TherapyAllocation.objects.create(
            patient=self.patient_main,
            therapy_name=self.therapy_1th_nobath.therapy_name,
            therapy_code=self.therapy_1th_nobath.therapy_code,
            from_date=FUTURE_DATE,
            to_date=FUTURE_DATE,
            days=1,
            timeslot=self.slot_0930,
            room=self.room1,
            status="failed",
        )
        booking = Booking.objects.create(
            allocation=alloc,
            date=FUTURE_DATE,
            timeslot=self.slot_0930,
            room=None,
            status="failed",
            failure_reason="insufficient_therapists_available",
            snapshot_therapy_name=alloc.therapy_name,
        )

        resp = self._authed_post(
            reschedule_all_failed_api,
            "/sheduling/api/reschedule-all-failed/",
            {"date": str(FUTURE_DATE)},
        )
        assert resp.status_code == 200
        payload = json.loads(resp.content)
        assert payload["success"] is True
        assert payload["stats"]["successful"] == 1
        assert payload["stats"]["failed"] == 0

        booking.refresh_from_db()
        assert booking.status == "scheduled"
        assigned_codes = list(booking.assignments.filter(status="assigned").values_list("therapist__therapist_code", flat=True))
        assert assigned_codes == [ht_free.therapist_code]

    def test_emergency_available_therapists_api_exposes_helping_flag(self):
        ht = TherapistMaster.objects.create(
            therapist_code="TH_EM_HT1",
            therapist_name="Emergency Helper",
            therapist_gender="Male",
            therapist_grade=self.grade_senior,
            employee_code="EMP_EM_HT1",
            is_bathing_therapist=False,
            is_helping_therapist=True,
            is_active=True,
        )
        alloc = TherapyAllocation.objects.create(
            patient=self.patient_main,
            therapy_name=self.therapy_1th_nobath.therapy_name,
            therapy_code=self.therapy_1th_nobath.therapy_code,
            from_date=FUTURE_DATE,
            to_date=FUTURE_DATE,
            days=1,
            timeslot=self.slot_0930,
            room=self.room1,
            status="allocated",
        )
        booking = Booking.objects.create(
            allocation=alloc,
            date=FUTURE_DATE,
            timeslot=self.slot_0930,
            room=self.room1,
            status="scheduled",
            snapshot_therapy_name=alloc.therapy_name,
        )
        req = self.rf.get(f"/sheduling/api/emergency-available-therapists/?booking_id={booking.id}")
        req.user = self.user
        resp = emergency_available_therapists_api(req)
        assert resp.status_code == 200
        data = json.loads(resp.content)
        found = [c for c in data["available_therapists"] if c["therapist_code"] == ht.therapist_code]
        assert len(found) == 1
        assert found[0]["is_helping_therapist"] is True

    def test_edit_therapist_can_reuse_orphaned_profile_employee_code_and_blocks_active_conflict(self):
        """An orphaned TherapistProfile (whose TherapistMaster was deleted) must not block editing
        another therapist's employee_code, while an active/existing therapist profile conflict still blocks."""
        from authentication.models import CustomUser, TherapistProfile

        client = Client()
        client.force_login(self.user)

        # Create Therapist A and delete it through view -> leaves no conflict
        client.post(
            "/masters/therapists/add/",
            data={
                "therapist_name": "Therapist Old",
                "therapist_grade": self.grade_junior.pk,
                "employee_code": "10843",
                "therapist_gender": "Female",
                "is_active": "on",
            },
        )
        old_tm = TherapistMaster.objects.get(employee_code="10843")
        old_code = old_tm.therapist_code
        client.get(f"/masters/therapists/{old_tm.pk}/delete/")

        # Also simulate an existing legacy orphaned TherapistProfile still holding "10843"
        orphan_user = CustomUser.objects.create_user(
            username="orphan_thp1320",
            email="orphan@avcri.local",
            password="pass",
            role="therapist",
        )
        orphan_prof = TherapistProfile.objects.create(
            user=orphan_user,
            therapist_code=f"{old_code}_ORPH",
            employee_code="10843",
            therapist_grade="Junior Therapist",
        )

        # Create Therapist B (like Manya) with another temporary employee code
        client.post(
            "/masters/therapists/add/",
            data={
                "therapist_name": "Manya",
                "therapist_grade": self.grade_junior.pk,
                "employee_code": "108435",
                "therapist_gender": "Female",
                "is_active": "on",
            },
        )
        manya = TherapistMaster.objects.get(employee_code="108435")

        # Update Manya to employee_code="10843" and mark helping -> succeeds & frees orphan
        resp_upd = client.post(
            f"/masters/therapists/{manya.pk}/update/",
            data={
                "therapist_name": "Manya",
                "therapist_grade": self.grade_junior.pk,
                "employee_code": "10843",
                "therapist_gender": "Female",
                "is_helping_therapist": "on",
                "is_active": "on",
            },
        )
        assert resp_upd.status_code in (302, 200)
        manya.refresh_from_db()
        orphan_prof.refresh_from_db()
        assert manya.employee_code == "10843"
        assert manya.is_helping_therapist is True
        assert manya.therapist_profile.employee_code == "10843"
        assert orphan_prof.employee_code is None

        # Active conflict: another existing TherapistMaster still owning an employee_code MUST block
        client.post(
            "/masters/therapists/add/",
            data={
                "therapist_name": "Another Therapist",
                "therapist_grade": self.grade_junior.pk,
                "employee_code": "77777",
                "therapist_gender": "Female",
                "is_active": "on",
            },
        )
        resp_conflict = client.post(
            f"/masters/therapists/{manya.pk}/update/",
            data={
                "therapist_name": "Manya",
                "therapist_grade": self.grade_junior.pk,
                "employee_code": "77777",
                "therapist_gender": "Female",
                "is_active": "on",
            },
        )
        assert resp_conflict.status_code == 200
        manya.refresh_from_db()
        assert manya.employee_code == "10843"

    def test_cancel_conflicting_treatment_auto_schedules_and_live_reason_updates_for_room_and_helping_therapist(self):
        """1. Deleting a conflicting treatment auto-schedules the previously conflicted failed booking.
        2. When both helping therapist and room are unavailable, both blockers are surfaced.
        3. Adding a new helping therapist and clearing the room updates failed therapy-data reason & reschedule options."""
        from Patient.models import RoomBooking
        from Sheduling.views import therapy_entry, get_therapy_data_api

        # Setup primary therapist + 1 room (restrict room1 to patient_main's staying room CT-1 -> TRC-1? Use single room)
        # Keep only self.room1 active by setting pat_room_no=None & using single room
        p_t1 = TherapistMaster.objects.create(
            therapist_code="TH_LIVE_P1",
            therapist_name="Live Primary One",
            therapist_gender="Male",
            therapist_grade=self.grade_senior,
            employee_code="EMP_LVP1",
            is_bathing_therapist=True,
            is_helping_therapist=False,
            is_active=True,
        )

        # Treatment 1 for patient_main scheduled at 08:30 with p_t1 & room1
        alloc1 = TherapyAllocation.objects.create(
            patient=self.patient_main,
            therapy_name=self.therapy_1th_nobath.therapy_name,
            therapy_code=self.therapy_1th_nobath.therapy_code,
            from_date=FUTURE_DATE,
            to_date=FUTURE_DATE,
            days=1,
            timeslot=self.slot_0930,
            room=self.room1,
            status="allocated",
        )
        bk1 = Booking.objects.create(
            allocation=alloc1,
            date=FUTURE_DATE,
            timeslot=self.slot_0930,
            room=self.room1,
            status="scheduled",
            snapshot_therapy_name=alloc1.therapy_name,
        )
        RoomBooking.objects.create(
            room=self.room1,
            date=FUTURE_DATE,
            time_slot=self.slot_0930,
            patient_id=self.patient_main.id,
            visit=bk1,
            therapy=alloc1,
            therapy_name=alloc1.therapy_name,
            status="BOOKED",
        )
        TherapistBooking.objects.create(
            therapist=p_t1,
            date=FUTURE_DATE,
            time_slot=self.slot_0930,
            patient_id=self.patient_main.id,
            visit=alloc1,
            therapy_name=alloc1.therapy_name,
            status="BOOKED",
        )

        # Treatment 2 for patient_main failed at 08:30 due to slot conflict (patient_already_has_booking)
        alloc2 = TherapyAllocation.objects.create(
            patient=self.patient_main,
            therapy_name=self.therapy_1th_nobath.therapy_name,
            therapy_code=self.therapy_1th_nobath.therapy_code,
            from_date=FUTURE_DATE,
            to_date=FUTURE_DATE,
            days=1,
            timeslot=self.slot_0930,
            status="failed",
        )
        bk2 = Booking.objects.create(
            allocation=alloc2,
            date=FUTURE_DATE,
            timeslot=self.slot_0930,
            room=None,
            status="failed",
            failure_reason="patient_already_has_booking",
            snapshot_therapy_name=alloc2.therapy_name,
        )

        # Delete / cancel Treatment 1 via cancel_therapy -> Treatment 2 auto-schedules!
        req_cancel = self.rf.post(
            "/sheduling/therapy-entry/?action=cancel_therapy",
            data=json.dumps({
                "allocation_id": alloc1.id,
                "cancel_from": str(FUTURE_DATE),
                "cancel_to": str(FUTURE_DATE),
                "reason": "Remove conflicting treatment",
            }),
            content_type="application/json",
        )
        req_cancel.user = self.user
        resp_cancel = therapy_entry(req_cancel)
        assert resp_cancel.status_code == 200
        bk2.refresh_from_db()
        assert bk2.status == "scheduled"
        assert bk2.failure_reason == ""

        # Now test Case B: blocker patient holds room1 AND p_t1 at 10:00, and NO helping therapist exists yet.
        # Ensure patient_blocker holds room1 + p_t1 at slot_1100 and any other active rooms/therapists are unavailable.
        alloc_blk = TherapyAllocation.objects.create(
            patient=self.patient_blocker,
            therapy_name=self.therapy_1th_nobath.therapy_name,
            therapy_code=self.therapy_1th_nobath.therapy_code,
            from_date=FUTURE_DATE,
            to_date=FUTURE_DATE,
            days=1,
            timeslot=self.slot_1100,
            room=self.room1,
            status="allocated",
        )
        bk_blk = Booking.objects.create(
            allocation=alloc_blk,
            date=FUTURE_DATE,
            timeslot=self.slot_1100,
            room=self.room1,
            status="scheduled",
            snapshot_therapy_name=alloc_blk.therapy_name,
        )
        rb_blk = RoomBooking.objects.create(
            room=self.room1,
            date=FUTURE_DATE,
            time_slot=self.slot_1100,
            patient_id=self.patient_blocker.id,
            visit=bk_blk,
            therapy=alloc_blk,
            therapy_name=alloc_blk.therapy_name,
            status="BOOKED",
        )
        self._book_therapist(p_t1, self.slot_1100)

        # Fail patient_main at 10:00 with stale old reason "patient_already_has_booking"
        alloc3 = TherapyAllocation.objects.create(
            patient=self.patient_main,
            therapy_name=self.therapy_1th_nobath.therapy_name,
            therapy_code=self.therapy_1th_nobath.therapy_code,
            from_date=FUTURE_DATE,
            to_date=FUTURE_DATE,
            days=1,
            timeslot=self.slot_1100,
            status="failed",
        )
        bk3 = Booking.objects.create(
            allocation=alloc3,
            date=FUTURE_DATE,
            timeslot=self.slot_1100,
            room=None,
            status="failed",
            failure_reason="patient_already_has_booking",
            snapshot_therapy_name=alloc3.therapy_name,
        )

        # Live Rescheduling page (therapy-data?status=failed) shows BOTH therapist AND room unavailable (not stale slot conflict)
        req_fd = self.rf.get(f"/sheduling/scheduling/api/therapy-data/?status=failed&date={FUTURE_DATE}")
        req_fd.user = self.user
        resp_fd = get_therapy_data_api(req_fd)
        assert resp_fd.status_code == 200
        rows = json.loads(resp_fd.content)["data"]
        row3 = [r for r in rows if r["booking_id"] == bk3.id][0]
        assert "insufficient_therapists_available" in row3["failure_reason"]
        assert "no_room_available" in row3["failure_reason"]

        # Modal options also show neither helping therapist nor room is available
        resp_opt1 = self._authed_post(
            reschedule_options_api,
            "/sheduling/api/reschedule-options/",
            {"allocation_id": alloc3.id, "date": str(FUTURE_DATE)},
        )
        opt1 = json.loads(resp_opt1.content)
        assert opt1["can_use_helping_in_registered_slot"] is False
        assert "neither helping therapist nor treatment room" in opt1["helping_unavailable_reason"].lower()

        # Now user adds a helping therapist AND clears room1 from patient_blocker!
        ht_new = TherapistMaster.objects.create(
            therapist_code="TH_LIVE_HT",
            therapist_name="Fresh Live Helper",
            therapist_gender="Male",
            therapist_grade=self.grade_senior,
            employee_code="EMP_LVHT",
            is_bathing_therapist=True,
            is_helping_therapist=True,
            is_active=True,
        )
        rb_blk.delete()
        bk_blk.room = None
        bk_blk.status = "cancelled"
        bk_blk.save(update_fields=["room", "status"])

        # Refreshing Rescheduling page immediately reflects Helping therapist available in registered slot!
        req_fd2 = self.rf.get(f"/sheduling/scheduling/api/therapy-data/?status=failed&date={FUTURE_DATE}")
        req_fd2.user = self.user
        resp_fd2 = get_therapy_data_api(req_fd2)
        rows2 = json.loads(resp_fd2.content)["data"]
        row3_2 = [r for r in rows2 if r["booking_id"] == bk3.id][0]
        assert "helping therapist available" in row3_2["failure_reason"].lower()

        # And reschedule modal enables Option A with the newly added helping therapist!
        resp_opt2 = self._authed_post(
            reschedule_options_api,
            "/sheduling/api/reschedule-options/",
            {"allocation_id": alloc3.id, "date": str(FUTURE_DATE)},
        )
        opt2 = json.loads(resp_opt2.content)
        assert opt2["can_use_helping_in_registered_slot"] is True
        assert any(h["code"] == ht_new.therapist_code for h in opt2["available_helping_therapists"])

    def test_three_therapist_treatment_reports_found_two_and_allows_one_helping_therapist(self):
        """When a 3-therapist treatment (Senior+Junior+Trainee) has 2 regular therapists free
        and 1 helping therapist free, live reason must report found=2 (not 0/1) with helping available,
        and reschedule_options_api / reschedule_therapy_api must complete 3/3 using the helping therapist."""
        grade_ss, _ = TherapistGrade.objects.get_or_create(
            name="Super Senior Therapist",
            defaults={"display_order": 1, "is_active": True},
        )
        therapy_3t = TherapyMaster.objects.create(
            therapy_code="HT_TH_3T",
            therapy_name="Dhanyamala Dhara Test 3T",
            therapy_category="Medium",
            therapy_duration="45",
            bathing_required="Yes",
            treatment_room_required="Yes",
            total_no_of_therapist=3,
            no_of_senior_therapist=1,
            no_of_junior_therapist=1,
            no_of_trainee_therapist=1,
            is_active=True,
        )
        p1 = TherapistMaster.objects.create(
            therapist_code="TH_3T_P1",
            therapist_name="Primary SS One",
            therapist_gender="Male",
            therapist_grade=grade_ss,
            employee_code="EMP_3TP1",
            is_bathing_therapist=True,
            is_helping_therapist=False,
            is_active=True,
        )
        p2 = TherapistMaster.objects.create(
            therapist_code="TH_3T_P2",
            therapist_name="Primary SS Two",
            therapist_gender="Male",
            therapist_grade=grade_ss,
            employee_code="EMP_3TP2",
            is_bathing_therapist=True,
            is_helping_therapist=False,
            is_active=True,
        )
        ht1 = TherapistMaster.objects.create(
            therapist_code="TH_3T_HT1",
            therapist_name="Helping SS One",
            therapist_gender="Male",
            therapist_grade=grade_ss,
            employee_code="EMP_3THT1",
            is_bathing_therapist=True,
            is_helping_therapist=True,
            is_active=True,
        )

        alloc = TherapyAllocation.objects.create(
            patient=self.patient_main,
            therapy_name=therapy_3t.therapy_name,
            therapy_code=therapy_3t.therapy_code,
            from_date=FUTURE_DATE,
            to_date=FUTURE_DATE,
            days=1,
            timeslot=self.slot_0930,
            room=self.room1,
            status="failed",
        )
        booking = Booking.objects.create(
            allocation=alloc,
            date=FUTURE_DATE,
            timeslot=self.slot_0930,
            room=None,
            status="failed",
            failure_reason="insufficient_therapists_available",
            snapshot_therapy_name=alloc.therapy_name,
        )

        from Sheduling.views import get_therapy_data_api

        req_fd = self.rf.get(f"/sheduling/scheduling/api/therapy-data/?status=failed&date={FUTURE_DATE}")
        req_fd.user = self.user
        resp_fd = get_therapy_data_api(req_fd)
        row = [r for r in json.loads(resp_fd.content)["data"] if r["booking_id"] == booking.id][0]
        assert "found=2" in row["failure_reason"]
        assert "helping therapist available" in row["failure_reason"].lower()

        resp_opt = self._authed_post(
            reschedule_options_api,
            "/sheduling/api/reschedule-options/",
            {"allocation_id": alloc.id, "date": str(FUTURE_DATE)},
        )
        opt = json.loads(resp_opt.content)
        assert "found=2" in opt["failure_reason"]
        assert opt["can_use_helping_in_registered_slot"] is True
        assert any(h["code"] == ht1.therapist_code for h in opt["available_helping_therapists"])
        # Registered slot needing helping therapist belongs in Option A, not duplicated in Option B dropdown
        assert not any(s.get("is_registered_slot") for s in opt.get("available_slots", []))

        # Confirming Option A completes 3/3 with p1 + p2 + ht1
        resp_conf = self._authed_post(
            reschedule_therapy_api,
            "/sheduling/api/reschedule-therapy/",
            {
                "allocation_id": alloc.id,
                "date": str(FUTURE_DATE),
                "use_registered_slot": True,
                "allow_helping_fallback": True,
            },
        )
        assert resp_conf.status_code == 200
        assert json.loads(resp_conf.content)["success"] is True
        booking.refresh_from_db()
        assert booking.status == "scheduled"
        assigned_codes = set(booking.assignments.filter(status="assigned").values_list("therapist__therapist_code", flat=True))
        assert assigned_codes == {p1.therapist_code, p2.therapist_code, ht1.therapist_code}

    def test_helping_bathing_preferred_over_non_bathing_matching_grade_and_continuity_retry(self):
        """
        1. When a bathing treatment needs a helping therapist and two helping therapists are available:
           - HT_NB (exact grade match, is_bathing=False)
           - HT_BATH (different grade, is_bathing=True)
           _pick_helping_therapist MUST pick HT_BATH so the booking doesn't fail bathing_therapist_unavailable.
        2. When Pass 1 continuity locks a non-bathing therapist for a 1-therapist bathing treatment,
           reschedule_therapy_api (force_slot_only=True, allow_helping_fallback=True) MUST retry
           without continuity on the registered slot and succeed with HT_BATH (matching reschedule_options_api).
        """
        from datetime import timedelta
        yesterday = FUTURE_DATE - timedelta(days=1)

        # Previous-day regular non-bathing therapist (Pass 1 continuity candidate)
        prev_nb = TherapistMaster.objects.create(
            therapist_code="TH_CONT_NB",
            therapist_name="Continuity NonBath",
            therapist_gender="Male",
            therapist_grade=self.grade_senior,
            employee_code="EMP_CNB",
            is_bathing_therapist=False,
            is_helping_therapist=False,
            is_active=True,
        )
        # Helping therapist 1: exact grade match (Senior) but NOT bathing
        ht_nb = TherapistMaster.objects.create(
            therapist_code="TH_HT_NB_SR",
            therapist_name="Helper NonBath Senior",
            therapist_gender="Male",
            therapist_grade=self.grade_senior,
            employee_code="EMP_HTNB",
            is_bathing_therapist=False,
            is_helping_therapist=True,
            is_active=True,
        )
        # Helping therapist 2: different grade (Junior) and IS bathing
        ht_bath = TherapistMaster.objects.create(
            therapist_code="TH_HT_BATH_JR",
            therapist_name="Helper Bathing Junior",
            therapist_gender="Male",
            therapist_grade=self.grade_junior,
            employee_code="EMP_HTB",
            is_bathing_therapist=True,
            is_helping_therapist=True,
            is_active=True,
        )

        # 1. Direct allocate_therapists with RESCHEDULING_THERAPIST_CONFIG picks ht_bath over ht_nb
        therapy_1b = TherapyMaster.objects.create(
            therapy_code="HT_TH_1B",
            therapy_name="Single Bathing Therapy",
            therapy_category="Easy",
            therapy_duration="45",
            bathing_required="Yes",
            treatment_room_required="Yes",
            total_no_of_therapist=1,
            no_of_senior_therapist=1,
            is_active=True,
        )
        picked = allocate_therapists(
            FUTURE_DATE,
            self.slot_0930,
            {
                "total": 1,
                "senior": 1,
                "therapy_name": therapy_1b.therapy_name,
                "therapy_code": therapy_1b.therapy_code,
            },
            needs_bathing=True,
            patient_gender="Male",
            patient_id=self.patient_main.pat_reg_no,
            allow_helping_fallback=True,
            config=RESCHEDULING_THERAPIST_CONFIG,
        )
        assert [t.therapist_code for t in picked] == [ht_bath.therapist_code]

        # 2. End-to-end reschedule_options_api + reschedule_therapy_api when yesterday's non-bathing therapist is free
        TherapistBooking.objects.create(
            therapist=prev_nb,
            patient_id=self.patient_main.id,
            date=yesterday,
            time_slot=self.slot_0930,
            therapy_name=therapy_1b.therapy_name,
            status="BOOKED",
        )
        alloc = TherapyAllocation.objects.create(
            patient=self.patient_main,
            therapy_name=therapy_1b.therapy_name,
            therapy_code=therapy_1b.therapy_code,
            from_date=yesterday,
            to_date=FUTURE_DATE,
            days=2,
            timeslot=self.slot_0930,
            room=self.room1,
            status="failed",
        )
        booking = Booking.objects.create(
            allocation=alloc,
            date=FUTURE_DATE,
            timeslot=self.slot_0930,
            room=None,
            status="failed",
            failure_reason="insufficient_therapists_available",
            snapshot_therapy_name=alloc.therapy_name,
        )

        resp_opt = self._authed_post(
            reschedule_options_api,
            "/sheduling/api/reschedule-options/",
            {"allocation_id": alloc.id, "date": str(FUTURE_DATE)},
        )
        opt = json.loads(resp_opt.content)
        assert opt["can_use_helping_in_registered_slot"] is True

        resp_resched = self._authed_post(
            reschedule_therapy_api,
            "/sheduling/api/reschedule-therapy/",
            {
                "allocation_id": alloc.id,
                "date": str(FUTURE_DATE),
                "use_registered_slot": True,
                "allow_helping_fallback": True,
            },
        )
        assert resp_resched.status_code == 200
        assert json.loads(resp_resched.content)["success"] is True
        booking.refresh_from_db()
        assert booking.status == "scheduled"
        assigned_codes = set(booking.assignments.filter(status="assigned").values_list("therapist__therapist_code", flat=True))
        assert assigned_codes == {ht_bath.therapist_code}
