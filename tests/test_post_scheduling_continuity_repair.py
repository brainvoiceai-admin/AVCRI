"""
Tests for Pass-3 Post-Scheduling Continuity Repair (`repair_continuity_red_marks_for_date`
and its integration in `bulk_allocate_for_date`).

Validates that:
1. After Pass 1 & Pass 2 finish scheduling, if a first-day continuity therapist is
   free and eligible at the booking's final timeslot while a non-continuity therapist
   was assigned (an avoidable red mark), Pass 3 replaces the non-continuity therapist
   with the continuity therapist.
2. When the continuity therapist is on leave, already occupied at that slot, or
   incompatible with grade/gender/bathing constraints, or the current therapist is a
   preferred therapist, Pass 3 does NOT swap.
"""

from datetime import date, time, timedelta
from unittest.mock import patch

from django.test import TestCase

from Patient.models import RoomName, Therapist, TherapistBooking, TreatmentRoom
from Sheduling.models import (
    Booking,
    BookingAssignment,
    PatientPreferredTherapistRoster,
    PatientSnapshot,
    TherapyAllocation,
)
from allocation_engine.scheduling.continuity_repair import (
    repair_continuity_red_marks_for_date,
)
from final_allocation import bulk_allocate_for_date, therapy_cache
from masters.models import (
    EmergencyLeave,
    SlotMaster,
    TherapistGrade,
    TherapistMaster,
    TherapyMaster,
)

DAY1 = date(2099, 10, 10)
DAY2 = DAY1 + timedelta(days=1)


class PostSchedulingContinuityRepairTests(TestCase):
    def setUp(self):
        therapy_cache.clear()
        self.slot1, _ = SlotMaster.objects.get_or_create(
            slot_number=91,
            defaults={"slot_time": time(9, 0), "is_active": True},
        )
        self.slot2, _ = SlotMaster.objects.get_or_create(
            slot_number=92,
            defaults={"slot_time": time(10, 0), "is_active": True},
        )
        self.senior_grade, _ = TherapistGrade.objects.get_or_create(
            name="Senior Therapist",
            defaults={"display_order": 2, "is_active": True},
        )
        self.junior_grade, _ = TherapistGrade.objects.get_or_create(
            name="Junior Therapist",
            defaults={"display_order": 3, "is_active": True},
        )

        self.t_cont = TherapistMaster.objects.create(
            therapist_code="CONT_R1",
            therapist_name="Continuity Therapist",
            therapist_gender="Female",
            therapist_grade=self.junior_grade,
            employee_code="EMP_CR1",
            is_bathing_therapist=True,
            is_active=True,
        )
        self.t_other = TherapistMaster.objects.create(
            therapist_code="OTHER_R2",
            therapist_name="Other Therapist",
            therapist_gender="Female",
            therapist_grade=self.junior_grade,
            employee_code="EMP_CR2",
            is_bathing_therapist=True,
            is_active=True,
        )
        self.t_senior = TherapistMaster.objects.create(
            therapist_code="SEN_R3",
            therapist_name="Senior Therapist",
            therapist_gender="Female",
            therapist_grade=self.senior_grade,
            employee_code="EMP_CR3",
            is_bathing_therapist=True,
            is_active=True,
        )

        for tm in (self.t_cont, self.t_other, self.t_senior):
            Therapist.objects.get_or_create(
                therapist_code=tm.therapist_code,
                defaults={
                    "therapist_name": tm.therapist_name,
                    "therapist_grade": tm.therapist_grade.name,
                    "is_bathing_therapist": tm.is_bathing_therapist,
                },
            )

        room_name, _ = RoomName.objects.get_or_create(name="Repair Room", defaults={"is_active": True})
        self.room, _ = TreatmentRoom.objects.get_or_create(
            room_no="RR-101",
            defaults={"room_name": room_name, "floor": "G", "is_active": True},
        )

        self.therapy, _ = TherapyMaster.objects.get_or_create(
            therapy_code="REPAIR_TH1",
            defaults={
                "therapy_name": "Repair Abhyangam",
                "total_no_of_therapist": 1,
                "no_of_junior_therapist": 1,
                "treatment_room_required": "No",
                "bathing_required": "No",
                "is_active": True,
            },
        )

        self.patient = PatientSnapshot.objects.create(
            pat_reg_no="REG_REPAIR_1",
            pat_name="Repair Patient",
            pat_sex="Female",
            pat_age="40",
        )
        self.alloc = TherapyAllocation.objects.create(
            patient=self.patient,
            therapy_code=self.therapy.therapy_code,
            therapy_name=self.therapy.therapy_name,
            from_date=DAY1,
            to_date=DAY2,
            days=2,
            timeslot=self.slot1,
            status="scheduled",
        )

    def _seed_day1_continuity(self, therapist_master):
        bk1 = Booking.objects.create(
            allocation=self.alloc,
            date=DAY1,
            timeslot=self.slot1,
            status="scheduled",
        )
        TherapistBooking.objects.create(
            therapist=therapist_master,
            date=DAY1,
            time_slot=self.slot1,
            therapy_name=self.therapy.therapy_name,
            patient_id=self.patient.id,
            visit=self.alloc,
            status="BOOKED",
        )
        t_obj = Therapist.objects.get(therapist_code=therapist_master.therapist_code)
        BookingAssignment.objects.create(
            booking=bk1,
            therapist=t_obj,
            booking_date=DAY1,
            booking_timeslot=self.slot1,
            role=therapist_master.therapist_grade.name,
            assigned_for="booking",
            status="assigned",
        )
        return bk1

    def _seed_day2_scheduled(self, therapist_master, slot=None):
        use_slot = slot or self.slot1
        bk2 = Booking.objects.create(
            allocation=self.alloc,
            date=DAY2,
            timeslot=use_slot,
            status="scheduled",
        )
        TherapistBooking.objects.create(
            therapist=therapist_master,
            date=DAY2,
            time_slot=use_slot,
            therapy_name=self.therapy.therapy_name,
            patient_id=self.patient.id,
            visit=self.alloc,
            status="BOOKED",
        )
        t_obj = Therapist.objects.get(therapist_code=therapist_master.therapist_code)
        BookingAssignment.objects.create(
            booking=bk2,
            therapist=t_obj,
            booking_date=DAY2,
            booking_timeslot=use_slot,
            role=therapist_master.therapist_grade.name,
            assigned_for="booking",
            status="assigned",
        )
        return bk2

    def test_bulk_allocate_pass3_repairs_free_continuity_therapist(self):
        """
        Simulate Pass 2 scheduling Day 2 with `t_other` while Day 1's `t_cont` is free
        at the final slot; Pass 3 in `bulk_allocate_for_date` must swap `t_other` -> `t_cont`.
        """
        self._seed_day1_continuity(self.t_cont)
        draft_bk2 = Booking.objects.create(
            allocation=self.alloc,
            date=DAY2,
            timeslot=self.slot1,
            status="draft",
        )

        def fake_expand(allocation_id, target_date_str, **kwargs):
            # Simulate Pass 2 picking t_other instead of t_cont (e.g., due to slot shift)
            TherapistBooking.objects.filter(
                visit_id=allocation_id, date=DAY2, status="BOOKED"
            ).delete()
            TherapistBooking.objects.create(
                therapist=self.t_other,
                date=DAY2,
                time_slot=self.slot1,
                therapy_name=self.therapy.therapy_name,
                patient_id=self.patient.id,
                visit=self.alloc,
                status="BOOKED",
            )
            t_other_obj = Therapist.objects.get(therapist_code=self.t_other.therapist_code)
            BookingAssignment.objects.create(
                booking=draft_bk2,
                therapist=t_other_obj,
                booking_date=DAY2,
                booking_timeslot=self.slot1,
                role=self.junior_grade.name,
                assigned_for="booking",
                status="assigned",
            )
            return [{"booking_id": draft_bk2.id, "status": "BOOKED"}]

        with patch("allocation_engine.scheduling.bulk_allocator.is_patient_active", return_value=True), \
             patch("allocation_engine.scheduling.bulk_allocator.expand_therapies_for_visit", side_effect=fake_expand):
            res = bulk_allocate_for_date(DAY2.isoformat())

        self.assertTrue(res["success"])
        self.assertEqual(res.get("continuity_repairs"), 1)

        assigned_codes = list(
            BookingAssignment.objects.filter(booking=draft_bk2, status="assigned")
            .values_list("therapist__therapist_code", flat=True)
        )
        self.assertEqual(assigned_codes, [self.t_cont.therapist_code])
        self.assertTrue(
            TherapistBooking.objects.filter(
                therapist=self.t_cont, date=DAY2, time_slot=self.slot1, status="BOOKED"
            ).exists()
        )
        self.assertFalse(
            TherapistBooking.objects.filter(
                therapist=self.t_other, date=DAY2, time_slot=self.slot1, status="BOOKED"
            ).exists()
        )

    def test_does_not_swap_when_continuity_therapist_on_leave(self):
        self._seed_day1_continuity(self.t_cont)
        bk2 = self._seed_day2_scheduled(self.t_other)

        EmergencyLeave.objects.create(
            therapist=self.t_cont,
            employee_code=self.t_cont.employee_code,
            from_date=DAY2,
            to_date=DAY2,
            status="approved",
        )

        repaired = repair_continuity_red_marks_for_date(DAY2, booking_ids=[bk2.id])
        self.assertEqual(repaired, 0)
        assigned_codes = list(
            BookingAssignment.objects.filter(booking=bk2, status="assigned")
            .values_list("therapist__therapist_code", flat=True)
        )
        self.assertEqual(assigned_codes, [self.t_other.therapist_code])

    def test_repairs_from_earliest_day1_baseline_even_after_intermediate_slot_shift(self):
        """
        Day 1 (slot2) had t_cont, Day 2 (slot1) had t_senior, Day 3 (slot1) has t_other.
        Pass 3 must still detect Day 1's t_cont as the baseline and assign t_cont on Day 3.
        """
        day3 = DAY2 + timedelta(days=1)
        self.alloc.to_date = day3
        self.alloc.days = 3
        self.alloc.save(update_fields=["to_date", "days"])

        # Day 1 at slot2 with t_cont
        bk1 = Booking.objects.create(
            allocation=self.alloc, date=DAY1, timeslot=self.slot2, status="scheduled"
        )
        TherapistBooking.objects.create(
            therapist=self.t_cont, date=DAY1, time_slot=self.slot2,
            therapy_name=self.therapy.therapy_name, patient_id=self.patient.id,
            visit=self.alloc, status="BOOKED",
        )
        BookingAssignment.objects.create(
            booking=bk1,
            therapist=Therapist.objects.get(therapist_code=self.t_cont.therapist_code),
            booking_date=DAY1, booking_timeslot=self.slot2,
            role=self.junior_grade.name, assigned_for="booking", status="assigned",
        )

        # Day 2 shifted to slot1 with t_senior
        bk2 = Booking.objects.create(
            allocation=self.alloc, date=DAY2, timeslot=self.slot1, status="scheduled"
        )
        TherapistBooking.objects.create(
            therapist=self.t_senior, date=DAY2, time_slot=self.slot1,
            therapy_name=self.therapy.therapy_name, patient_id=self.patient.id,
            visit=self.alloc, status="BOOKED",
        )
        BookingAssignment.objects.create(
            booking=bk2,
            therapist=Therapist.objects.get(therapist_code=self.t_senior.therapist_code),
            booking_date=DAY2, booking_timeslot=self.slot1,
            role=self.senior_grade.name, assigned_for="booking", status="assigned",
        )

        # Day 3 at slot1 scheduled with t_other while t_cont is free
        bk3 = Booking.objects.create(
            allocation=self.alloc, date=day3, timeslot=self.slot1, status="scheduled"
        )
        TherapistBooking.objects.create(
            therapist=self.t_other, date=day3, time_slot=self.slot1,
            therapy_name=self.therapy.therapy_name, patient_id=self.patient.id,
            visit=self.alloc, status="BOOKED",
        )
        BookingAssignment.objects.create(
            booking=bk3,
            therapist=Therapist.objects.get(therapist_code=self.t_other.therapist_code),
            booking_date=day3, booking_timeslot=self.slot1,
            role=self.junior_grade.name, assigned_for="booking", status="assigned",
        )

        repaired = repair_continuity_red_marks_for_date(day3, booking_ids=[bk3.id])
        self.assertEqual(repaired, 1)
        assigned_codes = list(
            BookingAssignment.objects.filter(booking=bk3, status="assigned")
            .values_list("therapist__therapist_code", flat=True)
        )
        self.assertEqual(assigned_codes, [self.t_cont.therapist_code])

    def test_does_not_swap_when_continuity_therapist_already_booked_at_slot(self):
        self._seed_day1_continuity(self.t_cont)
        bk2 = self._seed_day2_scheduled(self.t_other)

        other_patient = PatientSnapshot.objects.create(
            pat_reg_no="REG_REPAIR_2",
            pat_name="Other Patient",
            pat_sex="Female",
        )
        other_alloc = TherapyAllocation.objects.create(
            patient=other_patient,
            therapy_code=self.therapy.therapy_code,
            therapy_name=self.therapy.therapy_name,
            from_date=DAY2,
            to_date=DAY2,
            days=1,
            timeslot=self.slot1,
            status="scheduled",
        )
        TherapistBooking.objects.create(
            therapist=self.t_cont,
            date=DAY2,
            time_slot=self.slot1,
            therapy_name=self.therapy.therapy_name,
            patient_id=other_patient.id,
            visit=other_alloc,
            status="BOOKED",
        )

        repaired = repair_continuity_red_marks_for_date(DAY2, booking_ids=[bk2.id])
        self.assertEqual(repaired, 0)
        assigned_codes = list(
            BookingAssignment.objects.filter(booking=bk2, status="assigned")
            .values_list("therapist__therapist_code", flat=True)
        )
        self.assertEqual(assigned_codes, [self.t_other.therapist_code])

    def test_repairs_from_earliest_day1_baseline_even_after_intermediate_slot_shift(self):
        """
        Day 1 (slot2) had t_cont, Day 2 (slot1) had t_senior, Day 3 (slot1) has t_other.
        Pass 3 must still detect Day 1's t_cont as the baseline and assign t_cont on Day 3.
        """
        day3 = DAY2 + timedelta(days=1)
        self.alloc.to_date = day3
        self.alloc.days = 3
        self.alloc.save(update_fields=["to_date", "days"])

        # Day 1 at slot2 with t_cont
        bk1 = Booking.objects.create(
            allocation=self.alloc, date=DAY1, timeslot=self.slot2, status="scheduled"
        )
        TherapistBooking.objects.create(
            therapist=self.t_cont, date=DAY1, time_slot=self.slot2,
            therapy_name=self.therapy.therapy_name, patient_id=self.patient.id,
            visit=self.alloc, status="BOOKED",
        )
        BookingAssignment.objects.create(
            booking=bk1,
            therapist=Therapist.objects.get(therapist_code=self.t_cont.therapist_code),
            booking_date=DAY1, booking_timeslot=self.slot2,
            role=self.junior_grade.name, assigned_for="booking", status="assigned",
        )

        # Day 2 shifted to slot1 with t_senior
        bk2 = Booking.objects.create(
            allocation=self.alloc, date=DAY2, timeslot=self.slot1, status="scheduled"
        )
        TherapistBooking.objects.create(
            therapist=self.t_senior, date=DAY2, time_slot=self.slot1,
            therapy_name=self.therapy.therapy_name, patient_id=self.patient.id,
            visit=self.alloc, status="BOOKED",
        )
        BookingAssignment.objects.create(
            booking=bk2,
            therapist=Therapist.objects.get(therapist_code=self.t_senior.therapist_code),
            booking_date=DAY2, booking_timeslot=self.slot1,
            role=self.senior_grade.name, assigned_for="booking", status="assigned",
        )

        # Day 3 at slot1 scheduled with t_other while t_cont is free
        bk3 = Booking.objects.create(
            allocation=self.alloc, date=day3, timeslot=self.slot1, status="scheduled"
        )
        TherapistBooking.objects.create(
            therapist=self.t_other, date=day3, time_slot=self.slot1,
            therapy_name=self.therapy.therapy_name, patient_id=self.patient.id,
            visit=self.alloc, status="BOOKED",
        )
        BookingAssignment.objects.create(
            booking=bk3,
            therapist=Therapist.objects.get(therapist_code=self.t_other.therapist_code),
            booking_date=day3, booking_timeslot=self.slot1,
            role=self.junior_grade.name, assigned_for="booking", status="assigned",
        )

        repaired = repair_continuity_red_marks_for_date(day3, booking_ids=[bk3.id])
        self.assertEqual(repaired, 1)
        assigned_codes = list(
            BookingAssignment.objects.filter(booking=bk3, status="assigned")
            .values_list("therapist__therapist_code", flat=True)
        )
        self.assertEqual(assigned_codes, [self.t_cont.therapist_code])

    def test_does_not_downgrade_required_senior_grade(self):
        senior_therapy, _ = TherapyMaster.objects.get_or_create(
            therapy_code="REPAIR_SEN1",
            defaults={
                "therapy_name": "Repair Senior Dhara",
                "total_no_of_therapist": 1,
                "no_of_senior_therapist": 1,
                "treatment_room_required": "No",
                "bathing_required": "No",
                "is_active": True,
            },
        )
        self.alloc.therapy_code = senior_therapy.therapy_code
        self.alloc.therapy_name = senior_therapy.therapy_name
        self.alloc.save(update_fields=["therapy_code", "therapy_name"])

        # Day 1 had junior t_cont (e.g., via fallback), Day 2 has t_senior.
        self._seed_day1_continuity(self.t_cont)
        bk2 = self._seed_day2_scheduled(self.t_senior)

        repaired = repair_continuity_red_marks_for_date(DAY2, booking_ids=[bk2.id])
        self.assertEqual(repaired, 0)
        assigned_codes = list(
            BookingAssignment.objects.filter(booking=bk2, status="assigned")
            .values_list("therapist__therapist_code", flat=True)
        )
        self.assertEqual(assigned_codes, [self.t_senior.therapist_code])

    def test_does_not_replace_preferred_therapist(self):
        self._seed_day1_continuity(self.t_cont)
        bk2 = self._seed_day2_scheduled(self.t_other)

        PatientPreferredTherapistRoster.objects.create(
            patient_reg_no=self.patient.pat_reg_no,
            patient_name=self.patient.pat_name,
            therapist_codes=[self.t_other.therapist_code],
            is_active=True,
        )

        repaired = repair_continuity_red_marks_for_date(DAY2, booking_ids=[bk2.id])
        self.assertEqual(repaired, 0)
        assigned_codes = list(
            BookingAssignment.objects.filter(booking=bk2, status="assigned")
            .values_list("therapist__therapist_code", flat=True)
        )
        self.assertEqual(assigned_codes, [self.t_other.therapist_code])

    def test_repairs_from_earliest_day1_baseline_even_after_intermediate_slot_shift(self):
        """
        Day 1 (slot2) had t_cont, Day 2 (slot1) had t_senior, Day 3 (slot1) has t_other.
        Pass 3 must still detect Day 1's t_cont as the baseline and assign t_cont on Day 3.
        """
        day3 = DAY2 + timedelta(days=1)
        self.alloc.to_date = day3
        self.alloc.days = 3
        self.alloc.save(update_fields=["to_date", "days"])

        # Day 1 at slot2 with t_cont
        bk1 = Booking.objects.create(
            allocation=self.alloc, date=DAY1, timeslot=self.slot2, status="scheduled"
        )
        TherapistBooking.objects.create(
            therapist=self.t_cont, date=DAY1, time_slot=self.slot2,
            therapy_name=self.therapy.therapy_name, patient_id=self.patient.id,
            visit=self.alloc, status="BOOKED",
        )
        BookingAssignment.objects.create(
            booking=bk1,
            therapist=Therapist.objects.get(therapist_code=self.t_cont.therapist_code),
            booking_date=DAY1, booking_timeslot=self.slot2,
            role=self.junior_grade.name, assigned_for="booking", status="assigned",
        )

        # Day 2 shifted to slot1 with t_senior
        bk2 = Booking.objects.create(
            allocation=self.alloc, date=DAY2, timeslot=self.slot1, status="scheduled"
        )
        TherapistBooking.objects.create(
            therapist=self.t_senior, date=DAY2, time_slot=self.slot1,
            therapy_name=self.therapy.therapy_name, patient_id=self.patient.id,
            visit=self.alloc, status="BOOKED",
        )
        BookingAssignment.objects.create(
            booking=bk2,
            therapist=Therapist.objects.get(therapist_code=self.t_senior.therapist_code),
            booking_date=DAY2, booking_timeslot=self.slot1,
            role=self.senior_grade.name, assigned_for="booking", status="assigned",
        )

        # Day 3 at slot1 scheduled with t_other while t_cont is free
        bk3 = Booking.objects.create(
            allocation=self.alloc, date=day3, timeslot=self.slot1, status="scheduled"
        )
        TherapistBooking.objects.create(
            therapist=self.t_other, date=day3, time_slot=self.slot1,
            therapy_name=self.therapy.therapy_name, patient_id=self.patient.id,
            visit=self.alloc, status="BOOKED",
        )
        BookingAssignment.objects.create(
            booking=bk3,
            therapist=Therapist.objects.get(therapist_code=self.t_other.therapist_code),
            booking_date=day3, booking_timeslot=self.slot1,
            role=self.junior_grade.name, assigned_for="booking", status="assigned",
        )

        repaired = repair_continuity_red_marks_for_date(day3, booking_ids=[bk3.id])
        self.assertEqual(repaired, 1)
        assigned_codes = list(
            BookingAssignment.objects.filter(booking=bk3, status="assigned")
            .values_list("therapist__therapist_code", flat=True)
        )
        self.assertEqual(assigned_codes, [self.t_cont.therapist_code])
