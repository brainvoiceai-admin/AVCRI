"""
Regression tests verifying that when a failed treatment's time is changed
(or a conflicting peer treatment's time is changed), failed bookings:
1. Automatically schedule with cleared `failure_reason` if now ready.
2. Automatically update `booking.failure_reason` to the exact new blocker if still blocked for a different reason.
"""
import json
from datetime import date, time

import pytest
from django.test import RequestFactory, TestCase

from authentication.models import CustomUser, Module
from masters.models import SlotMaster, TherapistGrade, TherapistMaster, TherapyMaster
from Patient.models import RoomBooking, RoomName, TherapistBooking, TreatmentRoom
from Sheduling.models import Booking, BookingItem, FinalScheduleRun, PatientSnapshot, TherapyAllocation
from Sheduling.views import reschedule_options_api, reschedule_therapy_api, therapy_entry


@pytest.mark.django_db
class TestFailedBookingTimeChangeRefresh(TestCase):
    def setUp(self):
        self.factory = RequestFactory()
        Module.objects.get_or_create(
            name="therapy_scheduling",
            defaults={"display_name": "Therapy Scheduling", "is_active": True},
        )
        self.admin_user = CustomUser.objects.create_user(
            username="admin_fail_refresh_test",
            role="super_admin",
        )
        self.target_date = date(2099, 12, 15)
        FinalScheduleRun.objects.create(run_date=self.target_date, status="success")

        self.slot_0830 = SlotMaster.objects.create(slot_number=2, slot_time=time(8, 30), is_active=True)
        self.slot_1000 = SlotMaster.objects.create(slot_number=3, slot_time=time(10, 0), is_active=True)
        self.slot_1430 = SlotMaster.objects.create(slot_number=5, slot_time=time(14, 30), is_active=True)
        self.slot_1600 = SlotMaster.objects.create(slot_number=6, slot_time=time(16, 0), is_active=True)

        self.grade_senior = TherapistGrade.objects.create(name="Senior Therapist", display_order=1, is_active=True)
        self.th1 = TherapistMaster.objects.create(
            therapist_code="FR_TH1",
            employee_code="FR_EMP1",
            therapist_name="FR Therapist One",
            therapist_grade=self.grade_senior,
            therapist_gender="male",
            is_active=True,
            is_bathing_therapist=True,
        )
        self.th2 = TherapistMaster.objects.create(
            therapist_code="FR_TH2",
            employee_code="FR_EMP2",
            therapist_name="FR Therapist Two",
            therapist_grade=self.grade_senior,
            therapist_gender="male",
            is_active=True,
            is_bathing_therapist=True,
        )

        rn1, _ = RoomName.objects.get_or_create(name="Room TR-1", defaults={"is_active": True})
        self.room1, _ = TreatmentRoom.objects.get_or_create(
            room_no="TR-1",
            defaults={"room_name": rn1, "is_active": True},
        )

        self.therapy_hard_1 = TherapyMaster.objects.create(
            therapy_code="FR_HARD_1",
            therapy_name="Abhyangam FR",
            therapy_category="Hard",
            therapy_duration="45",
            bathing_required="No",
            treatment_room_required="Yes",
            total_no_of_therapist=1,
            no_of_senior_therapist=1,
            patient_type="IP",
            is_active=True,
        )
        self.therapy_hard_2 = TherapyMaster.objects.create(
            therapy_code="FR_HARD_2",
            therapy_name="Pizhichil FR",
            therapy_category="Hard",
            therapy_duration="45",
            bathing_required="No",
            treatment_room_required="Yes",
            total_no_of_therapist=1,
            no_of_senior_therapist=1,
            patient_type="IP",
            is_active=True,
        )
        self.therapy_medium = TherapyMaster.objects.create(
            therapy_code="FR_MED_1",
            therapy_name="Shirodhara FR",
            therapy_category="Medium",
            therapy_duration="45",
            bathing_required="No",
            treatment_room_required="Yes",
            total_no_of_therapist=1,
            no_of_senior_therapist=0,
            patient_type="IP",
            is_active=True,
        )

        self.patient = PatientSnapshot.objects.create(
            pat_reg_no="FR1001",
            pat_name="Refresh Test Patient",
            pat_age="45",
            pat_sex="male",
            pat_room_no="DS-1",
        )
        self.other_patient = PatientSnapshot.objects.create(
            pat_reg_no="FR1002",
            pat_name="Blocker Patient",
            pat_age="50",
            pat_sex="male",
            pat_room_no="DS-2",
        )

    def _post_update_therapy(self, payload):
        req = self.factory.post(
            "/sheduling/therapy-entry/",
            data=json.dumps({"action": "update_therapy", **payload}),
            content_type="application/json",
        )
        req.user = self.admin_user
        return therapy_entry(req)

    def test_update_therapy_time_change_schedules_failed_booking_when_ready(self):
        # Room blocked at 08:30 -> booking failed with no_room_available
        RoomBooking.objects.create(
            room=self.room1,
            date=self.target_date,
            time_slot=self.slot_0830,
            therapy_name="Other",
            patient_id=self.other_patient.id,
            status="BOOKED",
        )
        alloc = TherapyAllocation.objects.create(
            patient=self.patient,
            therapy_code=self.therapy_medium.therapy_code,
            therapy_name=self.therapy_medium.therapy_name,
            from_date=self.target_date,
            to_date=self.target_date,
            days=1,
            timeslot=self.slot_0830,
            status="failed",
        )
        bk = Booking.objects.create(
            allocation=alloc,
            date=self.target_date,
            timeslot=self.slot_0830,
            status="failed",
            failure_reason="no_room_available",
            snapshot_therapy_name=alloc.therapy_name,
        )
        item = BookingItem.objects.create(booking=bk, item_name="Oil", status="failed")

        res = self._post_update_therapy({"allocation_id": alloc.id, "timeslot": "10:00"})
        assert res.status_code == 200, res.content

        scheduled_bk = Booking.objects.get(allocation=alloc, date=self.target_date)
        item_refreshed = BookingItem.objects.filter(booking=scheduled_bk).first()
        alloc.refresh_from_db()
        assert scheduled_bk.status == "scheduled"
        assert scheduled_bk.failure_reason == ""
        assert scheduled_bk.timeslot_id == self.slot_1000.id
        assert alloc.status == "allocated"
        assert item_refreshed is None or item_refreshed.status == "scheduled"

    def test_update_therapy_time_change_updates_exact_failure_reason_when_all_slots_blocked(self):
        # Block room in every slot except 10:00 where we test a new conflict -> actually
        # block room at 08:30 & 10:00 & 14:30 & 16:00 -> Wait: we want 10:00 blocked by patient_already_has_booking!
        # Give patient an already-scheduled medium treatment at 10:00 using the same single room.
        peer_alloc = TherapyAllocation.objects.create(
            patient=self.patient,
            therapy_code=self.therapy_medium.therapy_code,
            therapy_name=self.therapy_medium.therapy_name,
            from_date=self.target_date,
            to_date=self.target_date,
            days=1,
            timeslot=self.slot_1000,
            status="allocated",
        )
        Booking.objects.create(
            allocation=peer_alloc,
            date=self.target_date,
            timeslot=self.slot_1000,
            room=self.room1,
            status="scheduled",
            snapshot_therapy_name=peer_alloc.therapy_name,
        )
        RoomBooking.objects.create(
            room=self.room1,
            date=self.target_date,
            time_slot=self.slot_1000,
            therapy=peer_alloc,
            therapy_name=peer_alloc.therapy_name,
            patient_id=self.patient.id,
            status="BOOKED",
        )

        # Failed booking starts at 08:30 with a room blockage (different reason: no_room_available)
        RoomBooking.objects.create(
            room=self.room1,
            date=self.target_date,
            time_slot=self.slot_0830,
            therapy_name="Other",
            patient_id=self.other_patient.id,
            status="BOOKED",
        )
        alloc = TherapyAllocation.objects.create(
            patient=self.patient,
            therapy_code=self.therapy_hard_2.therapy_code,
            therapy_name=self.therapy_hard_2.therapy_name,
            from_date=self.target_date,
            to_date=self.target_date,
            days=1,
            timeslot=self.slot_0830,
            status="failed",
        )
        Booking.objects.create(
            allocation=alloc,
            date=self.target_date,
            timeslot=self.slot_0830,
            status="failed",
            failure_reason="no_room_available",
            snapshot_therapy_name=alloc.therapy_name,
        )

        # Change failed treatment time to 10:00 where patient already has peer_alloc booked
        res = self._post_update_therapy({"allocation_id": alloc.id, "timeslot": "10:00"})
        assert res.status_code == 200, res.content

        updated_bk = Booking.objects.get(allocation=alloc, date=self.target_date)
        assert updated_bk.status == "failed"
        assert "patient_already_has_booking" in (updated_bk.failure_reason or "")
        assert updated_bk.failure_reason != "no_room_available"

    def test_reschedule_therapy_api_target_slot_updates_exact_failure_reason(self):
        # Booking originally failed with no_room_available at 08:30
        RoomBooking.objects.create(
            room=self.room1,
            date=self.target_date,
            time_slot=self.slot_0830,
            therapy_name="Other",
            patient_id=self.other_patient.id,
            status="BOOKED",
        )
        alloc = TherapyAllocation.objects.create(
            patient=self.patient,
            therapy_code=self.therapy_medium.therapy_code,
            therapy_name=self.therapy_medium.therapy_name,
            from_date=self.target_date,
            to_date=self.target_date,
            days=1,
            timeslot=self.slot_0830,
            status="failed",
        )
        bk = Booking.objects.create(
            allocation=alloc,
            date=self.target_date,
            timeslot=self.slot_0830,
            status="failed",
            failure_reason="no_room_available",
            snapshot_therapy_name=alloc.therapy_name,
        )

        # Book BOTH therapists at 16:00 (room is free at 16:00, so blocker at 16:00 is therapist shortage!)
        for th in (self.th1, self.th2):
            TherapistBooking.objects.create(
                therapist=th,
                date=self.target_date,
                time_slot=self.slot_1600,
                therapy_name="Other",
                patient_id=self.other_patient.id,
                status="BOOKED",
            )

        req = self.factory.post(
            "/sheduling/scheduling/api/reschedule-therapy/",
            data=json.dumps({
                "allocation_id": alloc.id,
                "date": self.target_date.isoformat(),
                "target_slot_id": self.slot_1600.id,
            }),
            content_type="application/json",
        )
        req.user = self.admin_user
        res = reschedule_therapy_api(req)
        assert res.status_code == 200
        body = json.loads(res.content)
        assert body["success"] is False

        bk.refresh_from_db()
        assert bk.status == "failed"
        assert bk.timeslot_id == self.slot_1600.id
        assert "insufficient_therapists_available" in (bk.failure_reason or "")
        assert "insufficient_therapists_available" in (body.get("failure_reason") or "")

    def test_moving_peer_treatment_auto_schedules_unblocked_failed_booking(self):
        # Patient has Treatment A scheduled at 08:30 and Treatment B failed at 08:30 (patient_already_has_booking)
        alloc_a = TherapyAllocation.objects.create(
            patient=self.patient,
            therapy_code=self.therapy_medium.therapy_code,
            therapy_name=self.therapy_medium.therapy_name,
            from_date=self.target_date,
            to_date=self.target_date,
            days=1,
            timeslot=self.slot_0830,
            status="allocated",
        )
        Booking.objects.create(
            allocation=alloc_a,
            date=self.target_date,
            timeslot=self.slot_0830,
            room=self.room1,
            status="scheduled",
            snapshot_therapy_name=alloc_a.therapy_name,
        )
        RoomBooking.objects.create(
            room=self.room1,
            date=self.target_date,
            time_slot=self.slot_0830,
            therapy=alloc_a,
            therapy_name=alloc_a.therapy_name,
            patient_id=self.patient.id,
            status="BOOKED",
        )
        TherapistBooking.objects.create(
            therapist=self.th1,
            date=self.target_date,
            time_slot=self.slot_0830,
            visit=alloc_a,
            therapy_name=alloc_a.therapy_name,
            patient_id=self.patient.id,
            status="BOOKED",
        )

        alloc_b = TherapyAllocation.objects.create(
            patient=self.patient,
            therapy_code=self.therapy_hard_1.therapy_code,
            therapy_name=self.therapy_hard_1.therapy_name,
            from_date=self.target_date,
            to_date=self.target_date,
            days=1,
            timeslot=self.slot_0830,
            status="failed",
        )
        bk_b = Booking.objects.create(
            allocation=alloc_b,
            date=self.target_date,
            timeslot=self.slot_0830,
            status="failed",
            failure_reason="patient_already_has_booking",
            snapshot_therapy_name=alloc_b.therapy_name,
        )

        # Move Treatment A from 08:30 -> 10:00
        res = self._post_update_therapy({"allocation_id": alloc_a.id, "timeslot": "10:00"})
        assert res.status_code == 200, res.content

        bk_b.refresh_from_db()
        alloc_b.refresh_from_db()
        assert bk_b.status == "scheduled"
        assert bk_b.failure_reason == ""
        assert alloc_b.status == "allocated"

    def test_moving_peer_treatment_updates_exact_new_reason_when_another_blocker_remains(self):
        # Patient has Hard Treatment A at 08:30; Hard Treatment B at 10:00 failed with hard_treatment_same_session_conflict.
        # At 10:00, the room is ALSO booked by another patient (FR1002).
        alloc_a = TherapyAllocation.objects.create(
            patient=self.patient,
            therapy_code=self.therapy_hard_1.therapy_code,
            therapy_name=self.therapy_hard_1.therapy_name,
            from_date=self.target_date,
            to_date=self.target_date,
            days=1,
            timeslot=self.slot_0830,
            status="allocated",
        )
        Booking.objects.create(
            allocation=alloc_a,
            date=self.target_date,
            timeslot=self.slot_0830,
            room=self.room1,
            status="scheduled",
            snapshot_therapy_name=alloc_a.therapy_name,
        )
        RoomBooking.objects.create(
            room=self.room1,
            date=self.target_date,
            time_slot=self.slot_0830,
            therapy=alloc_a,
            therapy_name=alloc_a.therapy_name,
            patient_id=self.patient.id,
            status="BOOKED",
        )
        RoomBooking.objects.create(
            room=self.room1,
            date=self.target_date,
            time_slot=self.slot_1000,
            therapy_name="Blocker",
            patient_id=self.other_patient.id,
            status="BOOKED",
        )

        alloc_b = TherapyAllocation.objects.create(
            patient=self.patient,
            therapy_code=self.therapy_hard_2.therapy_code,
            therapy_name=self.therapy_hard_2.therapy_name,
            from_date=self.target_date,
            to_date=self.target_date,
            days=1,
            timeslot=self.slot_1000,
            status="failed",
        )
        bk_b = Booking.objects.create(
            allocation=alloc_b,
            date=self.target_date,
            timeslot=self.slot_1000,
            status="failed",
            failure_reason="hard_treatment_same_session_conflict",
            snapshot_therapy_name=alloc_b.therapy_name,
        )

        # Move Hard Treatment A from morning (08:30) to afternoon (14:30)
        res = self._post_update_therapy({"allocation_id": alloc_a.id, "timeslot": "14:30"})
        assert res.status_code == 200, res.content

        bk_b.refresh_from_db()
        assert bk_b.status == "failed"
        assert "no_room_available" in (bk_b.failure_reason or "")

    def test_reschedule_options_api_returns_live_failure_reason(self):
        # Patient has Hard A in morning (08:30), Hard B at 10:00 has stale shortage reason in DB.
        alloc_a = TherapyAllocation.objects.create(
            patient=self.patient,
            therapy_code=self.therapy_hard_1.therapy_code,
            therapy_name=self.therapy_hard_1.therapy_name,
            from_date=self.target_date,
            to_date=self.target_date,
            days=1,
            timeslot=self.slot_0830,
            status="allocated",
        )
        Booking.objects.create(
            allocation=alloc_a,
            date=self.target_date,
            timeslot=self.slot_0830,
            room=self.room1,
            status="scheduled",
            snapshot_therapy_name=alloc_a.therapy_name,
        )
        alloc_b = TherapyAllocation.objects.create(
            patient=self.patient,
            therapy_code=self.therapy_hard_2.therapy_code,
            therapy_name=self.therapy_hard_2.therapy_name,
            from_date=self.target_date,
            to_date=self.target_date,
            days=1,
            timeslot=self.slot_1000,
            status="failed",
        )
        Booking.objects.create(
            allocation=alloc_b,
            date=self.target_date,
            timeslot=self.slot_1000,
            status="failed",
            failure_reason="insufficient_therapists_available",
            snapshot_therapy_name=alloc_b.therapy_name,
        )

        req = self.factory.post(
            "/sheduling/scheduling/api/reschedule-options/",
            data=json.dumps({
                "allocation_id": alloc_b.id,
                "date": self.target_date.isoformat(),
            }),
            content_type="application/json",
        )
        req.user = self.admin_user
        res = reschedule_options_api(req)
        assert res.status_code == 200
        body = json.loads(res.content)
        assert body["failure_reason"] == "hard_treatment_same_session_conflict"
