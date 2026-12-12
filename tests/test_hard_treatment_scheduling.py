"""
Regression and Feature Test: Hard Treatment Scheduling Rule (Requirement 4)

Specifications:
1. Two hard treatments should not be scheduled in the same session (morning or evening) for the same patient on any given day.
   - Morning session: slots with slot_time < 13:00 (06:30, 08:30, 10:00, 11:30; slots 1-4).
   - Evening session: slots with slot_time >= 13:00 (14:30, 16:00, 17:30; slots 5-7).
2. Exception: Medium and Easy treatments can be assigned in the same session (e.g., Lepam).
3. For a patient with 4 treatments:
   - No two hard treatments should be scheduled in morning or evening session.
   - Other combinations (e.g., 1 Hard + 1 Medium in morning, 1 Hard + 1 Easy in evening) CAN be assigned.
4. Rescheduling and options APIs:
   - Preferred morning slot for second hard treatment falls back to evening slot.
   - Options API excludes slots from the conflicting session.
   - API endpoints (therapy_entry, allocate_therapy) return 400 with 'two_hard_treatments_same_session' if attempted.
"""
import json
import pytest
from datetime import date, time, timedelta
from django.test import TestCase, RequestFactory

from authentication.models import CustomUser
from masters.models import (
    SlotMaster, TherapistGrade, TherapistMaster, TherapyMaster
)
from Patient.models import TreatmentRoom, RoomName, TherapistBooking, RoomBooking
from Sheduling.models import PatientSnapshot, TherapyAllocation, Booking, BookingAssignment
import reshedule
from reshedule import (
    is_hard_treatment,
    get_slot_session,
    patient_has_hard_treatment_in_session,
    get_allowed_slot_values,
)
import final_allocation
from Sheduling.views import therapy_entry, allocate_therapy, reschedule_options_api


@pytest.mark.django_db
class TestHardTreatmentScheduling(TestCase):
    def setUp(self):
        self.factory = RequestFactory()
        from authentication.models import Module
        Module.objects.get_or_create(name="therapy_scheduling", defaults={"display_name": "Therapy Scheduling", "is_active": True})
        self.admin_user = CustomUser.objects.create_user(username="admin_hard_test", role="super_admin")
        self.target_date = date(2099, 11, 10)

        # Create Standard 7 Slots:
        # Morning: 06:30 (1), 08:30 (2), 10:00 (3), 11:30 (4)
        # Evening: 14:30 (5), 16:00 (6), 17:30 (7)
        self.slot_0630 = SlotMaster.objects.create(slot_number=1, slot_time=time(6, 30), is_active=True)
        self.slot_0830 = SlotMaster.objects.create(slot_number=2, slot_time=time(8, 30), is_active=True)
        self.slot_1000 = SlotMaster.objects.create(slot_number=3, slot_time=time(10, 0), is_active=True)
        self.slot_1130 = SlotMaster.objects.create(slot_number=4, slot_time=time(11, 30), is_active=True)
        self.slot_1430 = SlotMaster.objects.create(slot_number=5, slot_time=time(14, 30), is_active=True)
        self.slot_1600 = SlotMaster.objects.create(slot_number=6, slot_time=time(16, 0), is_active=True)
        self.slot_1730 = SlotMaster.objects.create(slot_number=7, slot_time=time(17, 30), is_active=True)

        # Therapist Grades
        self.grade_senior = TherapistGrade.objects.create(name="Senior Therapist", display_order=1, is_active=True)
        self.grade_junior = TherapistGrade.objects.create(name="Junior Therapist", display_order=2, is_active=True)

        # Therapists
        self.th1 = TherapistMaster.objects.create(
            therapist_code="TH001",
            employee_code="EMP001",
            therapist_name="Therapist One",
            therapist_grade=self.grade_senior,
            therapist_gender="male",
            is_active=True,
            is_bathing_therapist=True,
        )
        self.th2 = TherapistMaster.objects.create(
            therapist_code="TH002",
            employee_code="EMP002",
            therapist_name="Therapist Two",
            therapist_grade=self.grade_junior,
            therapist_gender="male",
            is_active=True,
            is_bathing_therapist=False,
        )
        self.th3 = TherapistMaster.objects.create(
            therapist_code="TH003",
            employee_code="EMP003",
            therapist_name="Therapist Three",
            therapist_grade=self.grade_junior,
            therapist_gender="male",
            is_active=True,
            is_bathing_therapist=False,
        )
        self.th4 = TherapistMaster.objects.create(
            therapist_code="TH004",
            employee_code="EMP004",
            therapist_name="Therapist Four",
            therapist_grade=self.grade_senior,
            therapist_gender="male",
            is_active=True,
            is_bathing_therapist=True,
        )

        # Treatment Rooms
        rn1, _ = RoomName.objects.get_or_create(name="Room TR-1", defaults={"is_active": True})
        self.room1, _ = TreatmentRoom.objects.get_or_create(room_no="TR-1", defaults={"room_name": rn1, "is_active": True})
        rn2, _ = RoomName.objects.get_or_create(name="Room TR-2", defaults={"is_active": True})
        self.room2, _ = TreatmentRoom.objects.get_or_create(room_no="TR-2", defaults={"room_name": rn2, "is_active": True})

        # Therapy Masters
        self.therapy_hard_1 = TherapyMaster.objects.create(
            therapy_code="TH_HARD_1",
            therapy_name="Abhyangam Hard",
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
            therapy_code="TH_HARD_2",
            therapy_name="Pizhichil Hard",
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
            therapy_code="TH_MED_1",
            therapy_name="Shirodhara Medium",
            therapy_category="Medium",
            therapy_duration="45",
            bathing_required="No",
            treatment_room_required="Yes",
            total_no_of_therapist=1,
            no_of_senior_therapist=0,
            patient_type="IP",
            is_active=True,
        )
        self.therapy_easy = TherapyMaster.objects.create(
            therapy_code="TH_EASY_1",
            therapy_name="Lepam Easy",
            therapy_category="Easy",
            therapy_duration="45",
            bathing_required="No",
            treatment_room_required="Yes",
            total_no_of_therapist=1,
            no_of_senior_therapist=0,
            patient_type="IP",
            is_active=True,
        )

        # Patient Snapshot
        self.patient = PatientSnapshot.objects.create(
            pat_reg_no="10001",
            pat_name="John Doe",
            pat_age="45",
            pat_sex="male",
            pat_room_no="DS-1"
        )

    def test_helpers_identification_and_session_mapping(self):
        """Verify is_hard_treatment and get_slot_session return expected values."""
        # is_hard_treatment
        assert is_hard_treatment(therapy_obj=self.therapy_hard_1) is True
        assert is_hard_treatment(therapy_code="TH_HARD_2") is True
        assert is_hard_treatment(therapy_name="Abhyangam Hard") is True
        assert is_hard_treatment(category="Hard") is True
        assert is_hard_treatment(category="hard") is True

        # Medium and Easy are NOT hard treatments
        assert is_hard_treatment(therapy_obj=self.therapy_medium) is False
        assert is_hard_treatment(therapy_code="TH_MED_1") is False
        assert is_hard_treatment(therapy_obj=self.therapy_easy) is False
        assert is_hard_treatment(therapy_code="TH_EASY_1") is False
        assert is_hard_treatment(category="Medium") is False
        assert is_hard_treatment(category="Easy") is False

        # get_slot_session
        assert get_slot_session(self.slot_0630) == "morning"
        assert get_slot_session(self.slot_0830) == "morning"
        assert get_slot_session(self.slot_1000) == "morning"
        assert get_slot_session(self.slot_1130) == "morning"
        assert get_slot_session("08:30") == "morning"
        assert get_slot_session(time(11, 30)) == "morning"
        assert get_slot_session(1) == "morning"

        assert get_slot_session(self.slot_1430) == "evening"
        assert get_slot_session(self.slot_1600) == "evening"
        assert get_slot_session(self.slot_1730) == "evening"
        assert get_slot_session("14:30") == "evening"
        assert get_slot_session(time(16, 0)) == "evening"
        assert get_slot_session(5) == "evening"

    def test_patient_has_hard_treatment_in_session(self):
        """Verify detection of existing hard treatment in morning or evening session."""
        # Initially, patient has no treatments
        assert not patient_has_hard_treatment_in_session(self.patient.id, self.target_date, "morning")
        assert not patient_has_hard_treatment_in_session(self.patient.id, self.target_date, "evening")

        # Create a hard treatment booking in morning (08:30)
        alloc_hard = TherapyAllocation.objects.create(
            patient=self.patient,
            therapy_code=self.therapy_hard_1.therapy_code,
            therapy_name=self.therapy_hard_1.therapy_name,
            from_date=self.target_date,
            to_date=self.target_date,
            days=1,
            timeslot=self.slot_0830,
            status="scheduled",
        )
        b_hard = Booking.objects.create(
            allocation=alloc_hard,
            date=self.target_date,
            timeslot=self.slot_0830,
            status="scheduled",
            snapshot_therapy_name=self.therapy_hard_1.therapy_name,
        )

        # Now morning session must report True, while evening must report False
        assert patient_has_hard_treatment_in_session(self.patient.id, self.target_date, "morning") is True
        assert patient_has_hard_treatment_in_session(self.patient.id, self.target_date, "evening") is False

        # Exclude this booking -> should report False
        assert patient_has_hard_treatment_in_session(
            self.patient.id, self.target_date, "morning", exclude_booking_id=b_hard.id
        ) is False

    def test_get_allowed_slot_values_filters_conflicting_session(self):
        """When patient has a hard treatment in morning, get_allowed_slot_values for another hard excludes morning."""
        # Create an active morning hard treatment
        alloc_morning_hard = TherapyAllocation.objects.create(
            patient=self.patient,
            therapy_code=self.therapy_hard_1.therapy_code,
            therapy_name=self.therapy_hard_1.therapy_name,
            from_date=self.target_date,
            to_date=self.target_date,
            days=1,
            timeslot=self.slot_0830,
            status="scheduled",
        )
        Booking.objects.create(
            allocation=alloc_morning_hard,
            date=self.target_date,
            timeslot=self.slot_0830,
            status="scheduled",
            snapshot_therapy_name=self.therapy_hard_1.therapy_name,
        )

        # For another Hard treatment, allowed slots must exclude morning (06:30, 08:30, 10:00)
        # IP Hard slots without restriction: ["06:30", "08:30", "10:00", "14:30", "16:00"]
        allowed_for_hard = get_allowed_slot_values(
            patient_type="IP",
            therapy_category="Hard",
            therapy_name=self.therapy_hard_2.therapy_name,
            therapy_code=self.therapy_hard_2.therapy_code,
            patient_id=self.patient.id,
            target_date=self.target_date,
        )
        # Only evening slots remaining
        assert allowed_for_hard == ["14:30", "16:00"]
        assert "06:30" not in allowed_for_hard
        assert "08:30" not in allowed_for_hard
        assert "10:00" not in allowed_for_hard

        # EXCEPTION VERIFIED: For an Easy/Medium treatment (e.g. Lepam), morning slots are NOT excluded!
        allowed_for_easy = get_allowed_slot_values(
            patient_type="IP",
            therapy_category="Easy",
            therapy_name=self.therapy_easy.therapy_name,
            therapy_code=self.therapy_easy.therapy_code,
            patient_id=self.patient.id,
            target_date=self.target_date,
        )
        # Morning slots must still be present for Easy/Medium (e.g. 08:30, 10:00)
        assert "08:30" in allowed_for_easy
        assert "10:00" in allowed_for_easy

    def test_four_treatments_same_patient_scheduling(self):
        """
        User Requirement:
        For a patient with 4 treatments, no two hard treatments should be scheduled
        at mrng or evening session, but other combinations can be assigned.
        E.g.: 2 Hard (1 morning, 1 evening), 1 Medium (morning), 1 Easy (evening).
        """
        # 1. First Hard Treatment in Morning (08:30)
        alloc_h1 = TherapyAllocation.objects.create(
            patient=self.patient,
            therapy_code=self.therapy_hard_1.therapy_code,
            therapy_name=self.therapy_hard_1.therapy_name,
            from_date=self.target_date,
            to_date=self.target_date,
            days=1,
            timeslot=self.slot_0830,
            room=self.room1,
            status="scheduled",
        )
        b_h1 = Booking.objects.create(
            allocation=alloc_h1,
            date=self.target_date,
            timeslot=self.slot_0830,
            room=self.room1,
            status="scheduled",
            snapshot_therapy_name=self.therapy_hard_1.therapy_name,
        )

        # 2. Medium Treatment in Morning (10:00) -> Allowed in the SAME morning session as Hard 1!
        alloc_m = TherapyAllocation.objects.create(
            patient=self.patient,
            therapy_code=self.therapy_medium.therapy_code,
            therapy_name=self.therapy_medium.therapy_name,
            from_date=self.target_date,
            to_date=self.target_date,
            days=1,
            timeslot=self.slot_1000,
            room=self.room2,
            status="scheduled",
        )
        b_m = Booking.objects.create(
            allocation=alloc_m,
            date=self.target_date,
            timeslot=self.slot_1000,
            room=self.room2,
            status="scheduled",
            snapshot_therapy_name=self.therapy_medium.therapy_name,
        )

        # 3. Second Hard Treatment -> Preferred slot is morning (06:30), but should be rejected and fall back to evening!
        alloc_h2 = TherapyAllocation.objects.create(
            patient=self.patient,
            therapy_code=self.therapy_hard_2.therapy_code,
            therapy_name=self.therapy_hard_2.therapy_name,
            from_date=self.target_date,
            to_date=self.target_date,
            days=1,
            timeslot=self.slot_0630,  # Morning slot requested
            room=self.room1,
            status="draft",
        )
        b_h2 = Booking.objects.create(
            allocation=alloc_h2,
            date=self.target_date,
            timeslot=self.slot_0630,
            room=self.room1,
            status="draft",
            snapshot_therapy_name=self.therapy_hard_2.therapy_name,
        )

        # Run reschedule expansion for alloc_h2
        tasks_h2 = reshedule.expand_therapies_for_visit(
            alloc_h2.id,
            self.target_date,
            create_bookings=True,
            force_slot_only=False,
        )
        # Reschedule should NOT place Hard 2 in morning; it must be placed in evening (14:30 or 16:00)!
        b_h2.refresh_from_db()
        assert b_h2.status in ("BOOKED", "scheduled")
        assert get_slot_session(b_h2.timeslot) == "evening", (
            f"Hard treatment 2 was scheduled in {b_h2.timeslot}, but must be in evening session!"
        )

        # 4. Easy Treatment (Lepam) in Evening (16:00) -> Allowed in the SAME evening session as Hard 2!
        alloc_e = TherapyAllocation.objects.create(
            patient=self.patient,
            therapy_code=self.therapy_easy.therapy_code,
            therapy_name=self.therapy_easy.therapy_name,
            from_date=self.target_date,
            to_date=self.target_date,
            days=1,
            timeslot=self.slot_1600,
            room=self.room2,
            status="draft",
        )
        b_e = Booking.objects.create(
            allocation=alloc_e,
            date=self.target_date,
            timeslot=self.slot_1600,
            room=self.room2,
            status="draft",
            snapshot_therapy_name=self.therapy_easy.therapy_name,
        )
        tasks_e = reshedule.expand_therapies_for_visit(
            alloc_e.id,
            self.target_date,
            create_bookings=True,
            force_slot_only=True,
        )
        b_e.refresh_from_db()
        assert b_e.status in ("BOOKED", "scheduled")
        assert get_slot_session(b_e.timeslot) == "evening"

        # Verification of complete 4-treatment plan:
        # Morning session: 1 Hard (08:30) + 1 Medium (10:00)
        # Evening session: 1 Hard (14:30) + 1 Easy (16:00)
        # Exactly 0 sessions with multiple hard treatments.
        all_bookings = Booking.objects.filter(
            allocation__patient=self.patient,
            date=self.target_date,
            status__in=["BOOKED", "scheduled"]
        )
        morning_hard_count = sum(
            1 for b in all_bookings
            if get_slot_session(b.timeslot) == "morning" and is_hard_treatment(therapy_name=b.snapshot_therapy_name)
        )
        evening_hard_count = sum(
            1 for b in all_bookings
            if get_slot_session(b.timeslot) == "evening" and is_hard_treatment(therapy_name=b.snapshot_therapy_name)
        )
        assert morning_hard_count == 1
        assert evening_hard_count == 1

    def test_force_two_hard_treatments_same_session_fails(self):
        """If user forces a second hard treatment into the same session, it must fail."""
        # Hard 1 booked at 08:30
        alloc_h1 = TherapyAllocation.objects.create(
            patient=self.patient,
            therapy_code=self.therapy_hard_1.therapy_code,
            therapy_name=self.therapy_hard_1.therapy_name,
            from_date=self.target_date,
            to_date=self.target_date,
            days=1,
            timeslot=self.slot_0830,
            status="scheduled",
        )
        Booking.objects.create(
            allocation=alloc_h1,
            date=self.target_date,
            timeslot=self.slot_0830,
            status="scheduled",
            snapshot_therapy_name=self.therapy_hard_1.therapy_name,
        )

        # Hard 2 forced to 10:00 (also morning)
        alloc_h2 = TherapyAllocation.objects.create(
            patient=self.patient,
            therapy_code=self.therapy_hard_2.therapy_code,
            therapy_name=self.therapy_hard_2.therapy_name,
            from_date=self.target_date,
            to_date=self.target_date,
            days=1,
            timeslot=self.slot_1000,
            status="draft",
        )
        b_h2 = Booking.objects.create(
            allocation=alloc_h2,
            date=self.target_date,
            timeslot=self.slot_1000,
            status="draft",
            snapshot_therapy_name=self.therapy_hard_2.therapy_name,
        )

        # Reschedule with force_slot_only=True
        tasks = reshedule.expand_therapies_for_visit(
            alloc_h2.id,
            self.target_date,
            create_bookings=True,
            force_slot_only=True,
        )
        b_h2.refresh_from_db()
        assert b_h2.status == "failed"
        assert b_h2.failure_reason == "hard_treatment_same_session_conflict"

    def test_final_allocation_pass2_fails_second_hard_in_same_session(self):
        """In final_allocation.py PASS 2, a booking violating the hard treatment rule is marked failed."""
        # Morning hard booking already scheduled
        alloc_h1 = TherapyAllocation.objects.create(
            patient=self.patient,
            therapy_code=self.therapy_hard_1.therapy_code,
            therapy_name=self.therapy_hard_1.therapy_name,
            from_date=self.target_date,
            to_date=self.target_date,
            days=1,
            timeslot=self.slot_0830,
            status="scheduled",
        )
        Booking.objects.create(
            allocation=alloc_h1,
            date=self.target_date,
            timeslot=self.slot_0830,
            status="scheduled",
            snapshot_therapy_name=self.therapy_hard_1.therapy_name,
        )

        # Second morning hard booking to be scheduled by final allocation
        alloc_h2 = TherapyAllocation.objects.create(
            patient=self.patient,
            therapy_code=self.therapy_hard_2.therapy_code,
            therapy_name=self.therapy_hard_2.therapy_name,
            from_date=self.target_date,
            to_date=self.target_date,
            days=1,
            timeslot=self.slot_1000,
            status="draft",
        )
        b_h2 = Booking.objects.create(
            allocation=alloc_h2,
            date=self.target_date,
            timeslot=self.slot_1000,
            status="draft",
            snapshot_therapy_name=self.therapy_hard_2.therapy_name,
        )

        tasks = final_allocation.expand_therapies_for_visit(
            alloc_h2.id,
            self.target_date,
            create_bookings=True,
        )
        b_h2.refresh_from_db()
        assert b_h2.status == "failed"
        assert b_h2.failure_reason == "hard_treatment_same_session_conflict" 

    def test_api_therapy_entry_allows_selection_and_saves_draft(self):
        """therapy_entry action='allocate' allows selecting morning slot without error and saves as draft."""
        # 1. Allocate first Hard treatment in morning (08:30)
        payload1 = {
            "action": "allocate",
            "patient_reg_no": self.patient.pat_reg_no,
            "patient_name": self.patient.pat_name,
            "patient_age": self.patient.pat_age,
            "patient_sex": self.patient.pat_sex,
            "therapy_code": self.therapy_hard_1.therapy_code,
            "therapy_name": self.therapy_hard_1.therapy_name,
            "from_date": self.target_date.strftime("%Y-%m-%d"),
            "to_date": self.target_date.strftime("%Y-%m-%d"),
            "timeslot": "08:30",
        }
        req1 = self.factory.post(
            "/scheduling/therapy-entry/",
            data=json.dumps(payload1),
            content_type="application/json",
        )
        res1 = therapy_entry(req1)
        assert res1.status_code in (200, 201), res1.content

        # Mark its booking as scheduled / BOOKED
        Booking.objects.filter(
            allocation__patient=self.patient,
            date=self.target_date,
        ).update(status="scheduled")

        # 2. Allocate second Hard treatment in morning (10:00) -> Allowed without error!
        payload2 = {
            "action": "allocate",
            "patient_reg_no": self.patient.pat_reg_no,
            "patient_name": self.patient.pat_name,
            "patient_age": self.patient.pat_age,
            "patient_sex": self.patient.pat_sex,
            "therapy_code": self.therapy_hard_2.therapy_code,
            "therapy_name": self.therapy_hard_2.therapy_name,
            "from_date": self.target_date.strftime("%Y-%m-%d"),
            "to_date": self.target_date.strftime("%Y-%m-%d"),
            "timeslot": "10:00",
        }
        req2 = self.factory.post(
            "/scheduling/therapy-entry/",
            data=json.dumps(payload2),
            content_type="application/json",
        )
        res2 = therapy_entry(req2)
        assert res2.status_code in (200, 201), res2.content
        data2 = json.loads(res2.content.decode("utf-8"))
        assert data2.get("status") == "ok"

    def test_api_allocate_therapy_allows_selection_and_saves_draft(self):
        """allocate_therapy view allows selecting morning slot without error and saves as draft."""
        # Create active morning hard booking
        alloc_h1 = TherapyAllocation.objects.create(
            patient=self.patient,
            therapy_code=self.therapy_hard_1.therapy_code,
            therapy_name=self.therapy_hard_1.therapy_name,
            from_date=self.target_date,
            to_date=self.target_date,
            days=1,
            timeslot=self.slot_0830,
            status="scheduled",
        )
        Booking.objects.create(
            allocation=alloc_h1,
            date=self.target_date,
            timeslot=self.slot_0830,
            status="scheduled",
            snapshot_therapy_name=self.therapy_hard_1.therapy_name,
        )

        # Allocate second Hard treatment via allocate_therapy API at 10:00 -> Allowed!
        payload = {
            "patient_reg_no": self.patient.pat_reg_no,
            "patient_name": self.patient.pat_name,
            "therapy_code": self.therapy_hard_2.therapy_code,
            "therapy_name": self.therapy_hard_2.therapy_name,
            "from_date": self.target_date.strftime("%Y-%m-%d"),
            "to_date": self.target_date.strftime("%Y-%m-%d"),
            "timeslot": "10:00",
            "items_groups": [],
        }
        req = self.factory.post(
            "/scheduling/allocate-therapy/",
            data=json.dumps(payload),
            content_type="application/json",
        )
        res = allocate_therapy(req)
        assert res.status_code in (200, 201), res.content
        data = json.loads(res.content.decode("utf-8"))
        assert data.get("status") in ("ok", "success")

    def test_api_update_therapy_allows_timeslot_update(self):
        """therapy_entry action='update_therapy' allows changing timeslot without entry restriction."""
        # 1. Existing morning hard treatment
        alloc_h1 = TherapyAllocation.objects.create(
            patient=self.patient,
            therapy_code=self.therapy_hard_1.therapy_code,
            therapy_name=self.therapy_hard_1.therapy_name,
            from_date=self.target_date,
            to_date=self.target_date,
            days=1,
            timeslot=self.slot_0830,
            status="scheduled",
        )
        Booking.objects.create(
            allocation=alloc_h1,
            date=self.target_date,
            timeslot=self.slot_0830,
            status="scheduled",
            snapshot_therapy_name=self.therapy_hard_1.therapy_name,
        )

        # 2. Existing evening hard treatment (14:30)
        alloc_h2 = TherapyAllocation.objects.create(
            patient=self.patient,
            therapy_code=self.therapy_hard_2.therapy_code,
            therapy_name=self.therapy_hard_2.therapy_name,
            from_date=self.target_date,
            to_date=self.target_date,
            days=1,
            timeslot=self.slot_1430,
            status="scheduled",
        )
        Booking.objects.create(
            allocation=alloc_h2,
            date=self.target_date,
            timeslot=self.slot_1430,
            status="scheduled",
            snapshot_therapy_name=self.therapy_hard_2.therapy_name,
        )

        # 3. Update alloc_h2 timeslot from 14:30 to 10:00 -> Allowed!
        update_payload = {
            "action": "update_therapy",
            "allocation_id": alloc_h2.id,
            "timeslot": "10:00",
        }
        req_update = self.factory.post(
            "/scheduling/therapy-entry/",
            data=json.dumps(update_payload),
            content_type="application/json",
        )
        req_update.user = self.admin_user
        res_update = therapy_entry(req_update)
        assert res_update.status_code == 200, res_update.content
        data_update = json.loads(res_update.content.decode("utf-8"))
        assert data_update.get("status") == "ok"

    def test_reschedule_options_api_excludes_conflicting_session(self):
        """reschedule_options_api excludes slots in morning session when patient already has a morning hard treatment."""
        # Morning hard booking
        alloc_h1 = TherapyAllocation.objects.create(
            patient=self.patient,
            therapy_code=self.therapy_hard_1.therapy_code,
            therapy_name=self.therapy_hard_1.therapy_name,
            from_date=self.target_date,
            to_date=self.target_date,
            days=1,
            timeslot=self.slot_0830,
            status="scheduled",
        )
        Booking.objects.create(
            allocation=alloc_h1,
            date=self.target_date,
            timeslot=self.slot_0830,
            status="scheduled",
            snapshot_therapy_name=self.therapy_hard_1.therapy_name,
        )

        # Second hard treatment (failed booking)
        alloc_h2 = TherapyAllocation.objects.create(
            patient=self.patient,
            therapy_code=self.therapy_hard_2.therapy_code,
            therapy_name=self.therapy_hard_2.therapy_name,
            from_date=self.target_date,
            to_date=self.target_date,
            days=1,
            timeslot=self.slot_1000,
            status="draft",
        )
        b_h2 = Booking.objects.create(
            allocation=alloc_h2,
            date=self.target_date,
            timeslot=self.slot_1000,
            status="failed",
            failure_reason="hard_treatment_same_session_conflict",
            snapshot_therapy_name=self.therapy_hard_2.therapy_name,
        )

        # Call reschedule_options_api (POST with allocation_id and date)
        req = self.factory.post(
            "/scheduling/reschedule-options/",
            data=json.dumps({
                "allocation_id": alloc_h2.id,
                "date": self.target_date.strftime("%Y-%m-%d"),
            }),
            content_type="application/json",
        )
        req.user = self.admin_user
        res = reschedule_options_api(req)
        assert res.status_code == 200, res.content
        data = json.loads(res.content.decode("utf-8"))
        # All available slots in available_slots list must be in evening session
        available_slots = data.get("available_slots", [])
        assert len(available_slots) > 0, "Expected at least one available evening slot"
        for slot_info in available_slots:
            slot_val = slot_info.get("slot_time") or slot_info.get("slot_id")
            assert get_slot_session(slot_val) == "evening", (
                f"Expected only evening slots in reschedule options, but got {slot_val}"
            )

    def _make_ip_patient(self, reg_no="200001", name="IP Hard Patient"):
        return PatientSnapshot.objects.create(
            pat_reg_no=reg_no,
            pat_name=name,
            pat_age="45",
            pat_sex="male",
            pat_room_no="DS-1",
        )

    def test_duplicate_therapy_master_name_downgraded_by_code_allows_reschedule(self):
        """
        Regression: When two TherapyMaster rows share the same therapy_name (e.g. OP + IP)
        and the IP row matching allocation.therapy_code is changed from Hard to Medium,
        therapist_requirements, reschedule_options_api, and rescheduling must honor the
        matching therapy_code (not the lower-id Hard duplicate).
        """
        from allocation_engine.core.primitives.therapy_catalog import therapist_requirements as core_req
        from Sheduling.views import reschedule_therapy_api

        ip_patient = self._make_ip_patient("200001")

        # Lower-id OP duplicate remains Hard
        TherapyMaster.objects.create(
            therapy_code="TH_DUP_OP",
            therapy_name="Elakizhi Shared",
            therapy_category="Hard",
            therapy_duration="45",
            bathing_required="No",
            treatment_room_required="Yes",
            total_no_of_therapist=1,
            no_of_senior_therapist=1,
            patient_type="OP",
            is_active=True,
        )
        # Higher-id IP row used by allocation is downgraded to Medium
        tm_ip = TherapyMaster.objects.create(
            therapy_code="TH_DUP_IP",
            therapy_name="Elakizhi Shared",
            therapy_category="Medium",
            therapy_duration="45",
            bathing_required="No",
            treatment_room_required="Yes",
            total_no_of_therapist=1,
            no_of_senior_therapist=0,
            no_of_junior_therapist=1,
            patient_type="IP",
            is_active=True,
        )

        # Scheduled afternoon Hard booking at 14:30
        alloc_h1 = TherapyAllocation.objects.create(
            patient=ip_patient,
            therapy_code=self.therapy_hard_1.therapy_code,
            therapy_name=self.therapy_hard_1.therapy_name,
            from_date=self.target_date,
            to_date=self.target_date,
            days=1,
            timeslot=self.slot_1430,
            status="allocated",
        )
        Booking.objects.create(
            allocation=alloc_h1,
            date=self.target_date,
            timeslot=self.slot_1430,
            room=self.room1,
            status="scheduled",
            snapshot_therapy_name=self.therapy_hard_1.therapy_name,
        )

        # Failed afternoon booking at 16:00 referencing TH_DUP_IP (now Medium)
        alloc_ip = TherapyAllocation.objects.create(
            patient=ip_patient,
            therapy_code=tm_ip.therapy_code,
            therapy_name=tm_ip.therapy_name,
            from_date=self.target_date,
            to_date=self.target_date,
            days=1,
            timeslot=self.slot_1600,
            status="failed",
        )
        b_ip = Booking.objects.create(
            allocation=alloc_ip,
            date=self.target_date,
            timeslot=self.slot_1600,
            status="failed",
            failure_reason="hard_treatment_same_session_conflict",
            snapshot_therapy_name=tm_ip.therapy_name,
        )

        # 1. therapist_requirements must resolve TH_DUP_IP -> Medium
        req_info = core_req(alloc_ip)
        assert req_info["therapy_code"] == "TH_DUP_IP"
        assert req_info["therapy_category"] == "Medium"

        # 2. reschedule_options_api must include the registered 16:00 afternoon slot
        opt_req = self.factory.post(
            "/sheduling/scheduling/api/reschedule-options/",
            data=json.dumps({
                "allocation_id": alloc_ip.id,
                "date": self.target_date.strftime("%Y-%m-%d"),
            }),
            content_type="application/json",
        )
        opt_req.user = self.admin_user
        opt_res = reschedule_options_api(opt_req)
        assert opt_res.status_code == 200, opt_res.content
        opt_data = json.loads(opt_res.content.decode("utf-8"))
        avail_ids = [s["slot_id"] for s in opt_data.get("available_slots", [])]
        assert self.slot_1600.id in avail_ids, (
            f"Expected registered afternoon slot 16:00 to be available after downgrade, got {opt_data}"
        )

        # 3. Rescheduling into 16:00 must succeed and clear failure_reason
        resched_req = self.factory.post(
            "/sheduling/scheduling/api/reschedule-therapy/",
            data=json.dumps({
                "allocation_id": alloc_ip.id,
                "date": self.target_date.strftime("%Y-%m-%d"),
                "target_slot_id": self.slot_1600.id,
            }),
            content_type="application/json",
        )
        resched_req.user = self.admin_user
        resched_res = reschedule_therapy_api(resched_req)
        assert resched_res.status_code == 200, resched_res.content
        resched_data = json.loads(resched_res.content.decode("utf-8"))
        assert resched_data.get("success") is True, resched_data
        b_ip.refresh_from_db()
        assert b_ip.status == "scheduled"
        assert b_ip.failure_reason == ""

    def test_therapy_master_downgrade_failed_afternoon_auto_schedules_booking(self):
        """
        Exact user scenario: Afternoon Hard booking failed with hard_treatment_same_session_conflict;
        changing that treatment from Hard to Medium via TherapyMasterUpdateView automatically
        schedules the previously conflicted booking.
        """
        from django.contrib.messages.storage.fallback import FallbackStorage
        from django.contrib.sessions.middleware import SessionMiddleware
        from masters.views import TherapyMasterUpdateView

        ip_patient = self._make_ip_patient("200002")

        # 14:30 afternoon Hard booking (scheduled)
        alloc_h1 = TherapyAllocation.objects.create(
            patient=ip_patient,
            therapy_code=self.therapy_hard_1.therapy_code,
            therapy_name=self.therapy_hard_1.therapy_name,
            from_date=self.target_date,
            to_date=self.target_date,
            days=1,
            timeslot=self.slot_1430,
            status="allocated",
        )
        Booking.objects.create(
            allocation=alloc_h1,
            date=self.target_date,
            timeslot=self.slot_1430,
            room=self.room1,
            status="scheduled",
            snapshot_therapy_name=self.therapy_hard_1.therapy_name,
        )

        # 16:00 afternoon Hard booking (failed due to same-session hard conflict)
        alloc_h2 = TherapyAllocation.objects.create(
            patient=ip_patient,
            therapy_code=self.therapy_hard_2.therapy_code,
            therapy_name=self.therapy_hard_2.therapy_name,
            from_date=self.target_date,
            to_date=self.target_date,
            days=1,
            timeslot=self.slot_1600,
            status="failed",
        )
        b_h2 = Booking.objects.create(
            allocation=alloc_h2,
            date=self.target_date,
            timeslot=self.slot_1600,
            status="failed",
            failure_reason="hard_treatment_same_session_conflict",
            snapshot_therapy_name=self.therapy_hard_2.therapy_name,
        )

        # Change therapy_hard_2 from Hard -> Medium via TherapyMasterUpdateView
        post_data = {
            "therapy_name": self.therapy_hard_2.therapy_name,
            "therapy_category": "Medium",
            "therapy_duration": self.therapy_hard_2.therapy_duration,
            "bathing_required": self.therapy_hard_2.bathing_required,
            "treatment_room_required": self.therapy_hard_2.treatment_room_required,
            "cost_of_therapy": "0.00",
            "patient_type": "IP",
            "no_of_super_senior_therapist": 0,
            "no_of_senior_therapist": 1,
            "no_of_junior_therapist": 0,
            "no_of_trainee_therapist": 0,
            "is_active": "on",
        }
        req = self.factory.post(f"/masters/therapy/{self.therapy_hard_2.pk}/update/", data=post_data)
        req.user = self.admin_user
        SessionMiddleware(lambda r: None).process_request(req)
        req.session.save()
        setattr(req, "_messages", FallbackStorage(req))

        view = TherapyMasterUpdateView.as_view()
        resp = view(req, pk=self.therapy_hard_2.pk)
        assert resp.status_code == 302

        self.therapy_hard_2.refresh_from_db()
        assert self.therapy_hard_2.therapy_category == "Medium"
        b_h2.refresh_from_db()
        assert b_h2.status == "scheduled"
        assert b_h2.failure_reason == ""
        assert b_h2.assignments.filter(status="assigned").count() == 1

    def test_therapy_master_downgrade_peer_scheduled_afternoon_auto_schedules_failed_booking(self):
        """
        Exact user scenario (peer treatment downgraded): 14:30 (scheduled) and 16:00 (failed)
        are both Hard in the afternoon; changing the scheduled 14:30 treatment from Hard to Medium
        automatically schedules the failed 16:00 Hard booking.
        """
        from allocation_engine.scheduling.hard_conflict_recovery import (
            retry_hard_conflict_bookings_for_therapy_downgrade,
        )

        ip_patient = self._make_ip_patient("200003")

        alloc_h1 = TherapyAllocation.objects.create(
            patient=ip_patient,
            therapy_code=self.therapy_hard_1.therapy_code,
            therapy_name=self.therapy_hard_1.therapy_name,
            from_date=self.target_date,
            to_date=self.target_date,
            days=1,
            timeslot=self.slot_1430,
            status="allocated",
        )
        Booking.objects.create(
            allocation=alloc_h1,
            date=self.target_date,
            timeslot=self.slot_1430,
            room=self.room1,
            status="scheduled",
            snapshot_therapy_name=self.therapy_hard_1.therapy_name,
        )

        alloc_h2 = TherapyAllocation.objects.create(
            patient=ip_patient,
            therapy_code=self.therapy_hard_2.therapy_code,
            therapy_name=self.therapy_hard_2.therapy_name,
            from_date=self.target_date,
            to_date=self.target_date,
            days=1,
            timeslot=self.slot_1600,
            status="failed",
        )
        b_h2 = Booking.objects.create(
            allocation=alloc_h2,
            date=self.target_date,
            timeslot=self.slot_1600,
            status="failed",
            failure_reason="hard_treatment_same_session_conflict",
            snapshot_therapy_name=self.therapy_hard_2.therapy_name,
        )

        # Downgrade the already-scheduled 14:30 therapy (therapy_hard_1) to Medium
        self.therapy_hard_1.therapy_category = "Medium"
        self.therapy_hard_1.save(update_fields=["therapy_category"])

        summary = retry_hard_conflict_bookings_for_therapy_downgrade(
            therapy_code=self.therapy_hard_1.therapy_code,
            therapy_name=self.therapy_hard_1.therapy_name,
        )
        assert summary["scheduled"] == 1
        b_h2.refresh_from_db()
        assert b_h2.status == "scheduled"
        assert b_h2.failure_reason == ""

    def test_therapy_master_downgrade_updates_stale_failure_reason_when_other_blocker_exists(self):
        """
        When a treatment is downgraded from Hard to Medium but another blocker prevents
        scheduling (e.g. no room available at 16:00), booking.failure_reason must update
        from stale 'hard_treatment_same_session_conflict' to the real blocker.
        """
        from allocation_engine.scheduling.hard_conflict_recovery import (
            retry_hard_conflict_bookings_for_therapy_downgrade,
        )

        ip_patient = self._make_ip_patient("200004")

        # Occupy ALL active rooms at 16:00 so room allocation fails
        for r in TreatmentRoom.objects.filter(is_active=True):
            RoomBooking.objects.create(
                room=r,
                date=self.target_date,
                time_slot=self.slot_1600,
                therapy_name="Other Therapy",
                patient_id=999999,
                status="BOOKED",
            )

        alloc_h1 = TherapyAllocation.objects.create(
            patient=ip_patient,
            therapy_code=self.therapy_hard_1.therapy_code,
            therapy_name=self.therapy_hard_1.therapy_name,
            from_date=self.target_date,
            to_date=self.target_date,
            days=1,
            timeslot=self.slot_1430,
            status="allocated",
        )
        Booking.objects.create(
            allocation=alloc_h1,
            date=self.target_date,
            timeslot=self.slot_1430,
            room=self.room1,
            status="scheduled",
            snapshot_therapy_name=self.therapy_hard_1.therapy_name,
        )

        alloc_h2 = TherapyAllocation.objects.create(
            patient=ip_patient,
            therapy_code=self.therapy_hard_2.therapy_code,
            therapy_name=self.therapy_hard_2.therapy_name,
            from_date=self.target_date,
            to_date=self.target_date,
            days=1,
            timeslot=self.slot_1600,
            status="failed",
        )
        b_h2 = Booking.objects.create(
            allocation=alloc_h2,
            date=self.target_date,
            timeslot=self.slot_1600,
            status="failed",
            failure_reason="hard_treatment_same_session_conflict",
            snapshot_therapy_name=self.therapy_hard_2.therapy_name,
        )

        self.therapy_hard_2.therapy_category = "Medium"
        self.therapy_hard_2.save(update_fields=["therapy_category"])

        summary = retry_hard_conflict_bookings_for_therapy_downgrade(
            therapy_code=self.therapy_hard_2.therapy_code,
            therapy_name=self.therapy_hard_2.therapy_name,
        )
        assert summary["retried"] == 1
        assert summary["scheduled"] == 0
        b_h2.refresh_from_db()
        assert b_h2.status == "failed"
        assert b_h2.failure_reason != "hard_treatment_same_session_conflict"
        assert "room" in b_h2.failure_reason.lower()

    def test_cancelled_therapist_and_room_bookings_do_not_trigger_hard_session_conflict(self):
        """
        Cancelled allocations/bookings with leftover BOOKED TherapistBooking or RoomBooking rows,
        or a RoomBooking belonging to exclude_booking_id, must not trigger false Hard conflicts.
        """
        ip_patient = self._make_ip_patient("200005")

        # Cancelled allocation with leftover BOOKED TherapistBooking and RoomBooking
        cancelled_alloc = TherapyAllocation.objects.create(
            patient=ip_patient,
            therapy_code=self.therapy_hard_1.therapy_code,
            therapy_name=self.therapy_hard_1.therapy_name,
            from_date=self.target_date,
            to_date=self.target_date,
            days=1,
            timeslot=self.slot_1430,
            status="cancelled",
        )
        cancelled_bk = Booking.objects.create(
            allocation=cancelled_alloc,
            date=self.target_date,
            timeslot=self.slot_1430,
            status="cancelled",
            snapshot_therapy_name=self.therapy_hard_1.therapy_name,
        )
        TherapistBooking.objects.create(
            therapist=self.th1,
            date=self.target_date,
            time_slot=self.slot_1430,
            therapy_name=self.therapy_hard_1.therapy_name,
            patient_id=ip_patient.id,
            visit=cancelled_alloc,
            therapy=self.therapy_hard_1,
            status="BOOKED",
        )
        RoomBooking.objects.create(
            room=self.room1,
            date=self.target_date,
            time_slot=self.slot_1430,
            therapy_name=self.therapy_hard_1.therapy_name,
            patient_id=ip_patient.id,
            visit=cancelled_bk,
            therapy=cancelled_alloc,
            status="BOOKED",
        )

        assert patient_has_hard_treatment_in_session(
            ip_patient.id, self.target_date, "evening"
        ) is False

        # Active booking excluded via exclude_booking_id (even when RoomBooking.therapy is None)
        active_alloc = TherapyAllocation.objects.create(
            patient=ip_patient,
            therapy_code=self.therapy_hard_2.therapy_code,
            therapy_name=self.therapy_hard_2.therapy_name,
            from_date=self.target_date,
            to_date=self.target_date,
            days=1,
            timeslot=self.slot_1600,
            status="allocated",
        )
        active_bk = Booking.objects.create(
            allocation=active_alloc,
            date=self.target_date,
            timeslot=self.slot_1600,
            room=self.room2,
            status="scheduled",
            snapshot_therapy_name=self.therapy_hard_2.therapy_name,
        )
        RoomBooking.objects.create(
            room=self.room2,
            date=self.target_date,
            time_slot=self.slot_1600,
            therapy_name=self.therapy_hard_2.therapy_name,
            patient_id=ip_patient.id,
            visit=active_bk,
            therapy=None,
            status="BOOKED",
        )

        assert patient_has_hard_treatment_in_session(
            ip_patient.id,
            self.target_date,
            "evening",
            exclude_booking_id=active_bk.id,
        ) is False

    def test_visit_rescheduler_handles_prepopulated_continuity_map_and_both_sessions_hard(self):
        """
        Regression for visit_rescheduler.py:
        1. Does not raise UnboundLocalError on `therapy_req` when booking_continuity_map is passed.
        2. Never appends None to tasks when canonical_pref is rejected and no alternate slots exist.
        """
        ip_patient = self._make_ip_patient("200006")

        # Existing Hard in morning (08:30) and Hard in evening (14:30)
        for slot_obj, tm_obj in ((self.slot_0830, self.therapy_hard_1), (self.slot_1430, self.therapy_hard_2)):
            a = TherapyAllocation.objects.create(
                patient=ip_patient,
                therapy_code=tm_obj.therapy_code,
                therapy_name=tm_obj.therapy_name,
                from_date=self.target_date,
                to_date=self.target_date,
                days=1,
                timeslot=slot_obj,
                status="allocated",
            )
            Booking.objects.create(
                allocation=a,
                date=self.target_date,
                timeslot=slot_obj,
                status="scheduled",
                snapshot_therapy_name=tm_obj.therapy_name,
            )

        # Third Hard treatment at 16:00 -> blocked in BOTH morning and evening
        alloc_h3 = TherapyAllocation.objects.create(
            patient=ip_patient,
            therapy_code=self.therapy_hard_1.therapy_code,
            therapy_name=self.therapy_hard_1.therapy_name,
            from_date=self.target_date,
            to_date=self.target_date,
            days=1,
            timeslot=self.slot_1600,
            status="failed",
        )
        b_h3 = Booking.objects.create(
            allocation=alloc_h3,
            date=self.target_date,
            timeslot=self.slot_1600,
            status="failed",
            failure_reason="hard_treatment_same_session_conflict",
            snapshot_therapy_name=self.therapy_hard_1.therapy_name,
        )

        tasks = reshedule.expand_therapies_for_visit(
            alloc_h3.id,
            self.target_date,
            create_bookings=True,
            booking_continuity_map={b_h3.id: {}},
            force_slot_only=False,
        )
        assert isinstance(tasks, list) and len(tasks) == 1
        assert isinstance(tasks[0], dict), f"Expected dict task, got {tasks[0]!r}"
        assert tasks[0]["status"] == "FAILED"
        assert tasks[0]["reason"] == "hard_treatment_same_session_conflict"

    def test_update_therapy_to_medium_auto_retries_peer_hard_conflict_booking(self):
        """
        When FinalScheduleRun exists on a date and the user edits the scheduled afternoon
        Hard treatment to a Medium therapy via Therapy Entry (`update_therapy`), the patient's
        other afternoon booking that had failed with `hard_treatment_same_session_conflict`
        is automatically re-attempted and scheduled.
        """
        from Sheduling.models import FinalScheduleRun

        ip_patient = self._make_ip_patient("200007")
        FinalScheduleRun.objects.create(run_date=self.target_date, status="success")

        alloc_h1 = TherapyAllocation.objects.create(
            patient=ip_patient,
            therapy_code=self.therapy_hard_1.therapy_code,
            therapy_name=self.therapy_hard_1.therapy_name,
            from_date=self.target_date,
            to_date=self.target_date,
            days=1,
            timeslot=self.slot_1430,
            status="allocated",
        )
        Booking.objects.create(
            allocation=alloc_h1,
            date=self.target_date,
            timeslot=self.slot_1430,
            room=self.room1,
            status="scheduled",
            snapshot_therapy_name=self.therapy_hard_1.therapy_name,
        )

        alloc_h2 = TherapyAllocation.objects.create(
            patient=ip_patient,
            therapy_code=self.therapy_hard_2.therapy_code,
            therapy_name=self.therapy_hard_2.therapy_name,
            from_date=self.target_date,
            to_date=self.target_date,
            days=1,
            timeslot=self.slot_1600,
            status="failed",
        )
        b_h2 = Booking.objects.create(
            allocation=alloc_h2,
            date=self.target_date,
            timeslot=self.slot_1600,
            status="failed",
            failure_reason="hard_treatment_same_session_conflict",
            snapshot_therapy_name=self.therapy_hard_2.therapy_name,
        )

        update_payload = {
            "action": "update_therapy",
            "allocation_id": alloc_h1.id,
            "therapy_code": self.therapy_medium.therapy_code,
            "therapy_name": self.therapy_medium.therapy_name,
            "timeslot": "14:30",
        }
        req = self.factory.post(
            "/sheduling/therapy-entry/",
            data=json.dumps(update_payload),
            content_type="application/json",
        )
        req.user = self.admin_user
        res = therapy_entry(req)
        assert res.status_code == 200, res.content

        b_h2.refresh_from_db()
        assert b_h2.status == "scheduled"
        assert b_h2.failure_reason == ""
