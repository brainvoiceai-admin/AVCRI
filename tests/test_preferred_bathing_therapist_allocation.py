import pytest
from datetime import date, time
from django.test import TestCase

from masters.models import TherapistMaster, TherapistGrade, SlotMaster, EmergencyLeave, TherapistLeaveMaster, TherapyMaster
from Sheduling.models import (
    PatientSnapshot,
    TherapyAllocation,
    Booking,
    BookingAssignment,
    PatientPreferredTherapistRoster,
    DoctorPatientPreferenceAllowance,
    TreatmentRoom
)
from Patient.models import TherapistBooking
from final_allocation import assign_continuity_therapists_pass1, allocate_therapists, expand_therapies_for_visit, therapist_requirements
from Sheduling.preferred_therapist_service import get_active_preferred_roster, pick_bathing_therapist_from_roster


class PreferredBathingTherapistAllocationTest(TestCase):
    def setUp(self):
        # Create therapy master
        self.therapy_master, _ = TherapyMaster.objects.get_or_create(
            therapy_code="THEB017",
            defaults={
                'therapy_name': 'Dhanyamala Dhara (3)',
                'bathing_required': 'Yes',
                'no_of_super_senior_therapist': 0,
                'no_of_senior_therapist': 1,
                'no_of_junior_therapist': 1,
                'no_of_trainee_therapist': 1,
                'total_no_of_therapist': 3,
                'is_active': True,
            }
        )

        # Create grades
        self.grade_ss, _ = TherapistGrade.objects.get_or_create(name="Super Senior Therapist")
        self.grade_sr, _ = TherapistGrade.objects.get_or_create(name="Senior Therapist")
        self.grade_jr, _ = TherapistGrade.objects.get_or_create(name="Junior Therapist")
        self.grade_tr, _ = TherapistGrade.objects.get_or_create(name="Trainee Therapist")

        # Create slots
        self.slot1, _ = SlotMaster.objects.get_or_create(slot_name="Slot 1: 08:00 AM", defaults={'slot_number': 1, 'slot_time': time(8, 0), 'is_active': True})
        self.slot2, _ = SlotMaster.objects.get_or_create(slot_name="Slot 2: 09:00 AM", defaults={'slot_number': 2, 'slot_time': time(9, 0), 'is_active': True})
        self.slot3, _ = SlotMaster.objects.get_or_create(slot_name="Slot 3: 10:00 AM", defaults={'slot_number': 3, 'slot_time': time(10, 0), 'is_active': True})

        # Create treatment room
        self.room, _ = TreatmentRoom.objects.get_or_create(room_no="TR-TEST")

        # Create 7 preferred female therapists
        # 1. Primary Bathing: Trainee, Bathing=True, Helping=False
        self.th_primary, _ = TherapistMaster.objects.get_or_create(
            therapist_code="THP_PRIM",
            defaults={
                'therapist_name': 'Primary Bathing',
                'therapist_gender': 'Female',
                'therapist_grade': self.grade_tr,
                'is_bathing_therapist': True,
                'is_helping_therapist': False,
                'is_active': True,
            }
        )
        # 2. Secondary Bathing: Trainee, Bathing=True, Helping=True (like Aishwarya THP1317)
        self.th_secondary, _ = TherapistMaster.objects.get_or_create(
            therapist_code="THP_SEC",
            defaults={
                'therapist_name': 'Secondary Bathing',
                'therapist_gender': 'Female',
                'therapist_grade': self.grade_tr,
                'is_bathing_therapist': True,
                'is_helping_therapist': True,
                'is_active': True,
            }
        )
        # 3. Senior 1: Bathing=True, Helping=False
        self.th_sr1, _ = TherapistMaster.objects.get_or_create(
            therapist_code="THP_SR1",
            defaults={
                'therapist_name': 'Senior One',
                'therapist_gender': 'Female',
                'therapist_grade': self.grade_sr,
                'is_bathing_therapist': True,
                'is_helping_therapist': False,
                'is_active': True,
            }
        )
        # 4. Senior 2: Bathing=True, Helping=False
        self.th_sr2, _ = TherapistMaster.objects.get_or_create(
            therapist_code="THP_SR2",
            defaults={
                'therapist_name': 'Senior Two',
                'therapist_gender': 'Female',
                'therapist_grade': self.grade_sr,
                'is_bathing_therapist': True,
                'is_helping_therapist': False,
                'is_active': True,
            }
        )
        # 5. Trainee 3: Bathing=True, Helping=False
        self.th_tr3, _ = TherapistMaster.objects.get_or_create(
            therapist_code="THP_TR3",
            defaults={
                'therapist_name': 'Trainee Three',
                'therapist_gender': 'Female',
                'therapist_grade': self.grade_tr,
                'is_bathing_therapist': True,
                'is_helping_therapist': False,
                'is_active': True,
            }
        )
        # 6. Trainee 4: Bathing=False, Helping=False
        self.th_tr4, _ = TherapistMaster.objects.get_or_create(
            therapist_code="THP_TR4",
            defaults={
                'therapist_name': 'Trainee Four',
                'therapist_gender': 'Female',
                'therapist_grade': self.grade_tr,
                'is_bathing_therapist': False,
                'is_helping_therapist': False,
                'is_active': True,
            }
        )
        # 7. Super Senior: Bathing=True, Helping=False
        self.th_ss, _ = TherapistMaster.objects.get_or_create(
            therapist_code="THP_SS",
            defaults={
                'therapist_name': 'Super Senior',
                'therapist_gender': 'Female',
                'therapist_grade': self.grade_ss,
                'is_bathing_therapist': True,
                'is_helping_therapist': False,
                'is_active': True,
            }
        )

        self.pref_codes = [
            "THP_PRIM", "THP_SEC", "THP_SR1", "THP_SR2", "THP_TR3", "THP_TR4", "THP_SS"
        ]

        # Create patient
        self.patient, _ = PatientSnapshot.objects.get_or_create(
            pat_reg_no="999082022",
            defaults={
                'pat_name': 'Preferred Patient Test',
                'pat_age': '45',
                'pat_sex': 'Female',
                'pat_room_no': 'NR-10',
                'is_vip': True,
            }
        )

        # Setup Preferred Roster
        self.roster, _ = PatientPreferredTherapistRoster.objects.get_or_create(
            patient_reg_no=self.patient.pat_reg_no,
            defaults={
                'therapist_codes': self.pref_codes,
                'primary_bathing_code': "THP_PRIM",
                'secondary_bathing_code': "THP_SEC",
                'is_active': True,
            }
        )

        # Setup Therapy Allocation (needs bathing, requires 3 therapists: Senior, Junior, Trainee)
        self.target_date = date(2026, 11, 17)  # Tuesday
        self.allocation, _ = TherapyAllocation.objects.get_or_create(
            patient=self.patient,
            therapy_code="THEB017",
            defaults={
                'therapy_name': 'Dhanyamala Dhara (3)',
                'from_date': self.target_date,
                'to_date': self.target_date,
                'days': 1,
                'timeslot': self.slot3,
                'room': self.room,
                'items_groups': [],
            }
        )

        self.booking, _ = Booking.objects.get_or_create(
            allocation=self.allocation,
            date=self.target_date,
            defaults={
                'timeslot': self.slot3,
                'room': self.room,
                'status': 'draft',
            }
        )

    def test_secondary_bathing_allocated_when_primary_on_leave(self):
        """
        When Primary Bathing Therapist is on emergency leave,
        Secondary Bathing Therapist (even if is_helping_therapist=True)
        MUST be allocated as the bathing therapist (*).
        """
        # Put Primary on Emergency Leave for target date
        EmergencyLeave.objects.create(
            therapist=self.th_primary,
            from_date=self.target_date,
            to_date=self.target_date,
            leave_type="emergency",
        )

        # Check pick_bathing_therapist_from_roster
        roster_info = get_active_preferred_roster(self.patient.pat_reg_no)
        picked_bath, role = pick_bathing_therapist_from_roster(roster_info, self.target_date, self.slot3)
        self.assertEqual(picked_bath, self.th_secondary)
        self.assertEqual(role, 'secondary')

        # Run Pass 1
        locked_slots = set()
        p1 = assign_continuity_therapists_pass1(self.booking, self.allocation, self.target_date, locked_slots)
        self.assertTrue(p1['success'])
        self.assertIn(self.th_secondary, p1['assigned_therapists'])
        self.assertEqual(p1['bath_assigned'], self.th_secondary)

        # Run allocate_therapists directly when free
        TherapistBooking.objects.filter(visit=self.allocation, date=self.target_date).delete()
        cand = allocate_therapists(
            self.target_date,
            self.slot3,
            therapist_requirements(self.allocation),
            needs_bathing=True,
            patient_gender="Female",
            patient_id=self.patient.pat_reg_no,
            patient_age="45",
        )
        cand_codes = [t.therapist_code for t in cand]
        self.assertIn("THP_SEC", cand_codes)
        # All allocated therapists must be from the preferred pool
        for code in cand_codes:
            self.assertIn(code, self.pref_codes)

    def test_primary_bathing_allocated_when_available(self):
        """
        When Primary Bathing Therapist is available,
        Primary Bathing Therapist MUST be allocated as the bathing therapist.
        """
        # Ensure no leaves
        EmergencyLeave.objects.filter(therapist=self.th_primary).delete()

        roster_info = get_active_preferred_roster(self.patient.pat_reg_no)
        picked_bath, role = pick_bathing_therapist_from_roster(roster_info, self.target_date, self.slot3)
        self.assertEqual(picked_bath, self.th_primary)
        self.assertEqual(role, 'primary')

        locked_slots = set()
        p1 = assign_continuity_therapists_pass1(self.booking, self.allocation, self.target_date, locked_slots)
        self.assertTrue(p1['success'])
        self.assertIn(self.th_primary, p1['assigned_therapists'])
        self.assertEqual(p1['bath_assigned'], self.th_primary)

    def test_end_to_end_expand_therapies_with_secondary_bathing(self):
        """
        End-to-end test with Primary on Emergency Leave:
        Pass 1 locks Secondary Bathing, Pass 2 fills remaining slots,
        and verifies that Secondary Bathing (Aishwarya-equivalent) is assigned
        with is_bathing=True in TherapistBooking.
        """
        EmergencyLeave.objects.create(
            therapist=self.th_primary,
            from_date=self.target_date,
            to_date=self.target_date,
            leave_type="emergency",
        )
        TherapistBooking.objects.filter(visit=self.allocation, date=self.target_date).delete()

        locked_slots = set()
        p1 = assign_continuity_therapists_pass1(self.booking, self.allocation, self.target_date, locked_slots)
        self.assertTrue(p1['success'])
        booking_continuity_map = {self.booking.pk: p1}

        tasks = expand_therapies_for_visit(
            self.allocation.id,
            self.target_date.strftime('%Y-%m-%d'),
            create_bookings=True,
            booking_continuity_map=booking_continuity_map,
        )
        self.assertIsInstance(tasks, list)
        self.assertEqual(len(tasks), 1)
        self.assertEqual(tasks[0]['status'], 'BOOKED')

        # Check therapists assigned in TherapistBooking
        tbs = list(TherapistBooking.objects.filter(
            visit=self.allocation,
            date=self.target_date,
            status='BOOKED'
        ))
        self.assertEqual(len(tbs), 3)
        assigned_codes = [tb.therapist.therapist_code for tb in tbs]
        self.assertIn("THP_SEC", assigned_codes)
        for code in assigned_codes:
            self.assertIn(code, self.pref_codes)

        # Ensure THP_SEC has is_bathing=True
        sec_tb = TherapistBooking.objects.get(
            visit=self.allocation,
            date=self.target_date,
            therapist__therapist_code="THP_SEC",
            status='BOOKED'
        )
        self.assertTrue(sec_tb.is_bathing)

        # Other therapists must have is_bathing=False
        other_tbs = TherapistBooking.objects.filter(
            visit=self.allocation,
            date=self.target_date,
            status='BOOKED'
        ).exclude(therapist__therapist_code="THP_SEC")
        for tb in other_tbs:
            self.assertFalse(tb.is_bathing)

    def test_wheelchair_two_bathing_assigns_both_primary_and_secondary_first(self):
        """
        Wheelchair patient needing 2 bathing therapists with BOTH Primary and Secondary available
        (even when another bathing-qualified preferred therapist THP_SR1 appears earlier in roster):
        Primary and Secondary MUST both be assigned with is_bathing=True, and THP_SR1 must have is_bathing=False.
        """
        EmergencyLeave.objects.filter(therapist__in=[self.th_primary, self.th_secondary]).delete()
        # Put THP_SR1 (Senior, bathing=True) first in therapist_codes, and Primary/Secondary later
        self.roster.therapist_codes = ["THP_SR1", "THP_SR2", "THP_TR3", "THP_TR4", "THP_SS", "THP_PRIM", "THP_SEC"]
        self.roster.save()

        self.patient.is_wheelchair = True
        self.patient.save()

        wc_date = date(2026, 11, 18)
        wc_alloc = TherapyAllocation.objects.create(
            patient=self.patient,
            therapy_code="THEB017",
            therapy_name="Dhanyamala Dhara (3)",
            from_date=wc_date,
            to_date=wc_date,
            days=1,
            timeslot=self.slot3,
            room=self.room,
            is_wheelchair=True,
            bathing_therapists_count=2,
            items_groups=[],
        )
        wc_booking = Booking.objects.create(
            allocation=wc_alloc,
            date=wc_date,
            timeslot=self.slot3,
            room=self.room,
            is_wheelchair=True,
            bathing_therapists_count=2,
            status='draft',
        )

        # Direct allocate_therapists check
        cand = allocate_therapists(
            wc_date,
            self.slot3,
            therapist_requirements(wc_alloc),
            needs_bathing=True,
            patient_gender="Female",
            patient_id=self.patient.pat_reg_no,
            patient_age="45",
        )
        cand_codes = [t.therapist_code for t in cand]
        self.assertIn("THP_PRIM", cand_codes)
        self.assertIn("THP_SEC", cand_codes)

        # End-to-end expand_therapies_for_visit (with Pass 0 / Pass 1)
        p1 = assign_continuity_therapists_pass1(wc_booking, wc_alloc, wc_date, set())
        self.assertTrue(p1['success'])
        tasks = expand_therapies_for_visit(
            wc_alloc.id,
            wc_date.strftime('%Y-%m-%d'),
            create_bookings=True,
            booking_continuity_map={wc_booking.pk: p1},
        )
        self.assertEqual(tasks[0]['status'], 'BOOKED')

        tbs = list(TherapistBooking.objects.filter(visit=wc_alloc, date=wc_date, status='BOOKED'))
        self.assertEqual(len(tbs), 3)
        bathing_codes = {tb.therapist.therapist_code for tb in tbs if tb.is_bathing}
        non_bathing_codes = {tb.therapist.therapist_code for tb in tbs if not tb.is_bathing}
        self.assertEqual(bathing_codes, {"THP_PRIM", "THP_SEC"})
        self.assertEqual(len(non_bathing_codes), 1)
        self.assertNotIn("THP_SEC", non_bathing_codes)

    def test_wheelchair_two_bathing_falls_back_to_pool_only_when_secondary_on_leave(self):
        """
        Wheelchair patient needing 2 bathing therapists when Primary is available and Secondary is on leave:
        Primary + another bathing-qualified preferred therapist get is_bathing=True.
        """
        EmergencyLeave.objects.create(
            therapist=self.th_secondary,
            from_date=date(2026, 11, 19),
            to_date=date(2026, 11, 19),
            leave_type="emergency",
        )
        self.patient.is_wheelchair = True
        self.patient.save()

        wc_date = date(2026, 11, 19)
        wc_alloc = TherapyAllocation.objects.create(
            patient=self.patient,
            therapy_code="THEB017",
            therapy_name="Dhanyamala Dhara (3)",
            from_date=wc_date,
            to_date=wc_date,
            days=1,
            timeslot=self.slot3,
            room=self.room,
            is_wheelchair=True,
            bathing_therapists_count=2,
            items_groups=[],
        )
        wc_booking = Booking.objects.create(
            allocation=wc_alloc,
            date=wc_date,
            timeslot=self.slot3,
            room=self.room,
            is_wheelchair=True,
            bathing_therapists_count=2,
            status='draft',
        )

        p1 = assign_continuity_therapists_pass1(wc_booking, wc_alloc, wc_date, set())
        self.assertTrue(p1['success'])
        tasks = expand_therapies_for_visit(
            wc_alloc.id,
            wc_date.strftime('%Y-%m-%d'),
            create_bookings=True,
            booking_continuity_map={wc_booking.pk: p1},
        )
        self.assertEqual(tasks[0]['status'], 'BOOKED')

        tbs = list(TherapistBooking.objects.filter(visit=wc_alloc, date=wc_date, status='BOOKED'))
        bathing_codes = {tb.therapist.therapist_code for tb in tbs if tb.is_bathing}
        self.assertEqual(len(bathing_codes), 2)
        self.assertIn("THP_PRIM", bathing_codes)
        self.assertNotIn("THP_SEC", bathing_codes)
        for code in bathing_codes:
            self.assertIn(code, self.pref_codes)

    def _create_other_scheduled_patient(self, reg_no, target_date, slot, therapists, bath_codes=None):
        """Helper to create an already-scheduled non-VIP, non-preferred patient holding specific therapists."""
        bath_codes = set(bath_codes or [])
        other_pat = PatientSnapshot.objects.create(
            pat_reg_no=reg_no,
            pat_name=f"Normal Patient {reg_no}",
            pat_age="40",
            pat_sex="Female",
            pat_room_no="NR-20",
            is_vip=False,
        )
        other_room, _ = TreatmentRoom.objects.get_or_create(room_no=f"TR-{reg_no}")
        other_therapy_code = "THEB_NORM_2" if len(therapists) == 2 else "THEB_NORM_1"
        other_therapy_name = f"Normal Therapy {len(therapists)}"
        TherapyMaster.objects.get_or_create(
            therapy_code=other_therapy_code,
            defaults={
                'therapy_name': other_therapy_name,
                'bathing_required': 'Yes' if bath_codes else 'No',
                'no_of_senior_therapist': len(therapists),
                'total_no_of_therapist': len(therapists),
                'treatment_room_required': 'Yes',
                'is_active': True,
            },
        )
        other_alloc = TherapyAllocation.objects.create(
            patient=other_pat,
            therapy_code=other_therapy_code,
            therapy_name=other_therapy_name,
            from_date=target_date,
            to_date=target_date,
            days=1,
            timeslot=slot,
            room=other_room,
            status='allocated',
            items_groups=[],
        )
        other_bk = Booking.objects.create(
            allocation=other_alloc,
            date=target_date,
            timeslot=slot,
            room=other_room,
            status='scheduled',
        )
        from Patient.models import Therapist as PatientTherapist
        for t in therapists:
            is_b = t.therapist_code in bath_codes
            TherapistBooking.objects.create(
                therapist=t,
                date=target_date,
                time_slot=slot,
                therapy_name=other_therapy_name,
                patient_id=other_pat.id,
                visit=other_alloc,
                is_bathing=is_b,
                status='BOOKED',
            )
            pt, _ = PatientTherapist.objects.get_or_create(
                therapist_code=t.therapist_code,
                defaults={
                    'therapist_name': t.therapist_name,
                    'therapist_grade': t.therapist_grade.name if t.therapist_grade else 'Therapist',
                    'is_bathing_therapist': t.is_bathing_therapist,
                },
            )
            BookingAssignment.objects.create(
                booking=other_bk,
                therapist=pt,
                role='Bathing' if is_b else 'Assistant',
                status='assigned',
                booking_date=target_date,
                booking_timeslot=slot,
            )
        return other_pat, other_alloc, other_bk

    def test_wheelchair_two_bathing_preempts_primary_secondary_and_other_pref_on_already_scheduled_date(self):
        """
        Already-scheduled date (FinalScheduleRun exists):
        - Non-VIP patient A holds Primary Bathing (THP_PRIM) and Secondary Bathing (THP_SEC).
        - Non-VIP patient B holds another preferred therapist (THP_SR1).
        - Alternative outside therapists exist and are free.
        - Wheelchair preferred-roster patient (non-VIP!) adds a new 3-therapist treatment
          needing 2 bathing therapists via POST /sheduling/therapy-entry/?action=allocate.
        Expected:
        - Wheelchair patient gets THP_PRIM and THP_SEC as is_bathing=True, plus a 3rd therapist
          from the preferred roster as is_bathing=False.
        - Both non-VIP patients A and B are kept scheduled and reassigned to alternative available therapists!
        """
        import json
        from datetime import timedelta
        from unittest.mock import patch
        from django.contrib.auth import get_user_model
        from django.test import Client
        from Sheduling.models import FinalScheduleRun

        wc_date = date.today() + timedelta(days=2)
        FinalScheduleRun.objects.get_or_create(run_date=wc_date, defaults={'status': 'success'})

        self.patient.is_vip = False
        self.patient.is_wheelchair = True
        self.patient.save()
        self.room.is_wheelchair_accessible = True
        self.room.is_active = True
        self.room.save()

        # Put other preferred therapists THP_SR2, THP_TR3, THP_TR4, THP_SS on leave so THP_SR1 is the ONLY other available preferred therapist
        for th_off in (self.th_sr2, self.th_tr3, self.th_tr4, self.th_ss):
            EmergencyLeave.objects.create(
                therapist=th_off, from_date=wc_date, to_date=wc_date, leave_type='emergency'
            )

        # Create 3 free outside female therapists (2 bathing-qualified + 1 regular) for displaced patients
        ext_b1 = TherapistMaster.objects.create(
            therapist_code="THP_EXT_B1", therapist_name="Ext Bath 1", therapist_gender="Female",
            therapist_grade=self.grade_sr, is_bathing_therapist=True, is_active=True,
        )
        ext_b2 = TherapistMaster.objects.create(
            therapist_code="THP_EXT_B2", therapist_name="Ext Bath 2", therapist_gender="Female",
            therapist_grade=self.grade_jr, is_bathing_therapist=True, is_active=True,
        )
        ext_r1 = TherapistMaster.objects.create(
            therapist_code="THP_EXT_R1", therapist_name="Ext Reg 1", therapist_gender="Female",
            therapist_grade=self.grade_tr, is_bathing_therapist=False, is_active=True,
        )

        # Already-scheduled normal patients occupying Primary, Secondary, and THP_SR1 at slot3
        _, alloc_a, bk_a = self._create_other_scheduled_patient(
            "NORM_WC_A", wc_date, self.slot3, [self.th_primary, self.th_secondary], bath_codes=["THP_PRIM"]
        )
        _, alloc_b, bk_b = self._create_other_scheduled_patient(
            "NORM_WC_B", wc_date, self.slot3, [self.th_sr1], bath_codes=[]
        )

        user = get_user_model().objects.create_user(
            username="wc_pref_sched", password="pw", role="super_admin", is_superuser=True, is_staff=True
        )
        client = Client()
        client.force_login(user)

        payload = {
            "patient_reg_no": self.patient.pat_reg_no,
            "patient_name": self.patient.pat_name,
            "patient_sex": "Female",
            "patient_age": "45",
            "therapy_code": "THEB017",
            "therapy_name": "Dhanyamala Dhara (3)",
            "slot": self.slot3.slot_time.strftime("%H:%M"),
            "is_wheelchair": True,
            "bathing_therapists_count": 2,
            "from_date": wc_date.isoformat(),
            "to_date": wc_date.isoformat(),
            "items_groups": [],
        }
        with patch("final_allocation.is_patient_active", return_value=True), \
             patch("allocation_engine.core.primitives.patient_utils.is_patient_active", return_value=True):
            resp = client.post(
                "/sheduling/therapy-entry/?action=allocate",
                data=json.dumps(payload),
                content_type="application/json",
            )
        self.assertIn(resp.status_code, (200, 201), resp.content.decode("utf-8"))
        new_alloc_id = resp.json()["allocation_id"]

        wc_tbs = list(TherapistBooking.objects.filter(visit_id=new_alloc_id, date=wc_date, status='BOOKED'))
        self.assertEqual(len(wc_tbs), 3)
        wc_codes = {tb.therapist.therapist_code for tb in wc_tbs}
        wc_bath_codes = {tb.therapist.therapist_code for tb in wc_tbs if tb.is_bathing}
        self.assertEqual(wc_bath_codes, {"THP_PRIM", "THP_SEC"})
        self.assertEqual(wc_codes, {"THP_PRIM", "THP_SEC", "THP_SR1"})

        # Both displaced non-VIP patients must still have their required therapists from outside pool
        bk_a.refresh_from_db()
        bk_b.refresh_from_db()
        self.assertEqual(bk_a.status, "scheduled")
        self.assertEqual(bk_b.status, "scheduled")
        a_codes = {tb.therapist.therapist_code for tb in TherapistBooking.objects.filter(visit=alloc_a, date=wc_date, status='BOOKED')}
        b_codes = {tb.therapist.therapist_code for tb in TherapistBooking.objects.filter(visit=alloc_b, date=wc_date, status='BOOKED')}
        self.assertEqual(len(a_codes), 2)
        self.assertEqual(len(b_codes), 1)
        self.assertTrue(a_codes.isdisjoint({"THP_PRIM", "THP_SEC", "THP_SR1"}))
        self.assertTrue(b_codes.isdisjoint({"THP_PRIM", "THP_SEC", "THP_SR1"}))
        self.assertTrue(a_codes.isdisjoint(b_codes))
        self.assertTrue((a_codes | b_codes).issubset({ext_b1.therapist_code, ext_b2.therapist_code, ext_r1.therapist_code}))

    def test_wheelchair_two_bathing_reassign_upcoming_replaces_pool_with_secondary_even_when_displacing(self):
        """
        In reassign_patient_upcoming_bookings_with_roster:
        When a wheelchair preferred patient needing 2 bathing therapists currently has
        [THP_PRIM (bathing), THP_SR1 (bathing), THP_SR2 (non-bathing)] and THP_SEC is held
        by a non-VIP patient, already_optimal MUST be False, THP_SEC must be displaced from
        the non-VIP patient and assigned as the 2nd bathing therapist, and the non-VIP patient
        must receive an alternative available therapist.
        """
        from datetime import timedelta
        from unittest.mock import patch
        from Sheduling.models import FinalScheduleRun
        from Sheduling.preferred_therapist_service import reassign_patient_upcoming_bookings_with_roster

        wc_date = date.today() + timedelta(days=3)
        FinalScheduleRun.objects.get_or_create(run_date=wc_date, defaults={'status': 'success'})
        self.patient.is_vip = False
        self.patient.is_wheelchair = True
        self.patient.save()

        # Free outside therapist for displaced non-VIP patient
        ext_t = TherapistMaster.objects.create(
            therapist_code="THP_EXT_REASS", therapist_name="Ext Reassign", therapist_gender="Female",
            therapist_grade=self.grade_tr, is_bathing_therapist=True, is_active=True,
        )

        # Non-VIP patient holds Secondary Bathing Therapist THP_SEC
        _, other_alloc, other_bk = self._create_other_scheduled_patient(
            "NORM_REASS", wc_date, self.slot3, [self.th_secondary], bath_codes=["THP_SEC"]
        )

        # Wheelchair preferred patient currently scheduled with [THP_PRIM*, THP_SR1*, THP_SR2]
        wc_alloc = TherapyAllocation.objects.create(
            patient=self.patient,
            therapy_code="THEB017",
            therapy_name="Dhanyamala Dhara (3)",
            from_date=wc_date,
            to_date=wc_date,
            days=1,
            timeslot=self.slot3,
            room=self.room,
            is_wheelchair=True,
            bathing_therapists_count=2,
            status='allocated',
            items_groups=[],
        )
        wc_bk = Booking.objects.create(
            allocation=wc_alloc,
            date=wc_date,
            timeslot=self.slot3,
            room=self.room,
            is_wheelchair=True,
            bathing_therapists_count=2,
            status='scheduled',
        )
        from Patient.models import Therapist as PatientTherapist
        for t, is_b in ((self.th_primary, True), (self.th_sr1, True), (self.th_sr2, False)):
            TherapistBooking.objects.create(
                therapist=t, date=wc_date, time_slot=self.slot3,
                therapy_name="Dhanyamala Dhara (3)", patient_id=self.patient.id,
                visit=wc_alloc, is_bathing=is_b, status='BOOKED',
            )
            pt, _ = PatientTherapist.objects.get_or_create(
                therapist_code=t.therapist_code,
                defaults={
                    'therapist_name': t.therapist_name,
                    'therapist_grade': t.therapist_grade.name if t.therapist_grade else 'Therapist',
                    'is_bathing_therapist': t.is_bathing_therapist,
                },
            )
            BookingAssignment.objects.create(
                booking=wc_bk, therapist=pt, role='Bathing' if is_b else 'Assistant',
                status='assigned', booking_date=wc_date, booking_timeslot=self.slot3,
            )

        with patch("allocation_engine.core.primitives.patient_utils.is_patient_active", return_value=True):
            reassigned = reassign_patient_upcoming_bookings_with_roster(self.patient.pat_reg_no, from_date=wc_date)

        self.assertGreaterEqual(reassigned, 1)
        wc_tbs = list(TherapistBooking.objects.filter(visit=wc_alloc, date=wc_date, status='BOOKED'))
        self.assertEqual(len(wc_tbs), 3)
        wc_bath = {tb.therapist.therapist_code for tb in wc_tbs if tb.is_bathing}
        self.assertEqual(wc_bath, {"THP_PRIM", "THP_SEC"})

        other_bk.refresh_from_db()
        self.assertEqual(other_bk.status, "scheduled")
        other_codes = {tb.therapist.therapist_code for tb in TherapistBooking.objects.filter(visit=other_alloc, date=wc_date, status='BOOKED')}
        self.assertEqual(other_codes, {ext_t.therapist_code})

    def test_wheelchair_two_bathing_pass2_requests_second_bathing_when_pass1_only_locked_primary(self):
        """
        If Pass 1 only locked Primary Bathing (1 of 2 needed bathing therapists), Pass 2 MUST
        still request the 2nd bathing therapist (remaining_bath_needed=1) so Secondary Bathing
        is prioritized over non-secondary preferred therapists even if grade order differs.
        """
        from unittest.mock import patch

        wc_date = date(2026, 11, 20)
        self.patient.is_vip = False
        self.patient.is_wheelchair = True
        self.patient.save()

        # Make THP_SR1 appear first in roster_codes; THP_SEC is Trainee (different from Senior)
        self.roster.therapist_codes = ["THP_SR1", "THP_SR2", "THP_TR4", "THP_PRIM", "THP_SEC"]
        self.roster.save()

        wc_alloc = TherapyAllocation.objects.create(
            patient=self.patient,
            therapy_code="THEB017",
            therapy_name="Dhanyamala Dhara (3)",
            from_date=wc_date,
            to_date=wc_date,
            days=1,
            timeslot=self.slot3,
            room=self.room,
            is_wheelchair=True,
            bathing_therapists_count=2,
            items_groups=[],
        )
        wc_bk = Booking.objects.create(
            allocation=wc_alloc,
            date=wc_date,
            timeslot=self.slot3,
            room=self.room,
            is_wheelchair=True,
            bathing_therapists_count=2,
            status='draft',
        )
        # Simulate Pass 1 locking ONLY THP_PRIM (e.g., partial continuity result)
        TherapistBooking.objects.create(
            therapist=self.th_primary, date=wc_date, time_slot=self.slot3,
            therapy_name="Dhanyamala Dhara (3)", patient_id=self.patient.id,
            visit=wc_alloc, is_bathing=True, status='BOOKED',
        )
        p1_partial = {
            'assigned_therapists': [self.th_primary],
            'bath_assigned': self.th_primary,
            'bath_assigned_list': [self.th_primary],
            'senior_therapist': None,
            'remaining_requirements': {
                'super_senior': 0,
                'senior': 1,
                'junior': 1,
                'trainee': 0,
                'total': 2,
                'therapy_code': 'THEB017',
                'therapy_name': 'Dhanyamala Dhara (3)',
                'bathing_therapists_count': 2,  # Deliberately stale to test Pass-2 recalculation
            },
            'success': True,
        }

        with patch("final_allocation.is_patient_active", return_value=True):
            tasks = expand_therapies_for_visit(
                wc_alloc.id,
                wc_date.strftime('%Y-%m-%d'),
                create_bookings=True,
                booking_continuity_map={wc_bk.pk: p1_partial},
            )
        self.assertEqual(tasks[0]['status'], 'BOOKED')
        tbs = list(TherapistBooking.objects.filter(visit=wc_alloc, date=wc_date, status='BOOKED'))
        self.assertEqual(len(tbs), 3)
        bath_codes = {tb.therapist.therapist_code for tb in tbs if tb.is_bathing}
        self.assertEqual(bath_codes, {"THP_PRIM", "THP_SEC"})

    def test_wheelchair_two_bathing_fallback_outside_when_all_preferred_on_leave(self):
        """
        When Primary, Secondary, and all other preferred therapists are on leave,
        wheelchair preferred-roster patient falls back to outside available therapists.
        """
        wc_date = date(2026, 11, 21)
        self.patient.is_vip = False
        self.patient.is_wheelchair = True
        self.patient.save()

        # Put ALL 7 preferred therapists on emergency leave
        for t in (self.th_primary, self.th_secondary, self.th_sr1, self.th_sr2, self.th_tr3, self.th_tr4, self.th_ss):
            EmergencyLeave.objects.create(
                therapist=t, from_date=wc_date, to_date=wc_date, leave_type='emergency'
            )

        ext_b1 = TherapistMaster.objects.create(
            therapist_code="THP_FB_B1", therapist_name="FB Bath 1", therapist_gender="Female",
            therapist_grade=self.grade_sr, is_bathing_therapist=True, is_active=True,
        )
        ext_b2 = TherapistMaster.objects.create(
            therapist_code="THP_FB_B2", therapist_name="FB Bath 2", therapist_gender="Female",
            therapist_grade=self.grade_jr, is_bathing_therapist=True, is_active=True,
        )
        ext_r1 = TherapistMaster.objects.create(
            therapist_code="THP_FB_R1", therapist_name="FB Reg 1", therapist_gender="Female",
            therapist_grade=self.grade_tr, is_bathing_therapist=False, is_active=True,
        )

        wc_alloc = TherapyAllocation.objects.create(
            patient=self.patient,
            therapy_code="THEB017",
            therapy_name="Dhanyamala Dhara (3)",
            from_date=wc_date,
            to_date=wc_date,
            days=1,
            timeslot=self.slot3,
            room=self.room,
            is_wheelchair=True,
            bathing_therapists_count=2,
            items_groups=[],
        )
        wc_bk = Booking.objects.create(
            allocation=wc_alloc,
            date=wc_date,
            timeslot=self.slot3,
            room=self.room,
            is_wheelchair=True,
            bathing_therapists_count=2,
            status='draft',
        )

        p1 = assign_continuity_therapists_pass1(wc_bk, wc_alloc, wc_date, set())
        self.assertFalse(p1['success'])
        tasks = expand_therapies_for_visit(
            wc_alloc.id, wc_date.strftime('%Y-%m-%d'), create_bookings=True, booking_continuity_map={wc_bk.pk: p1}
        )
        self.assertEqual(tasks[0]['status'], 'BOOKED')
        tbs = list(TherapistBooking.objects.filter(visit=wc_alloc, date=wc_date, status='BOOKED'))
        self.assertEqual({tb.therapist.therapist_code for tb in tbs}, {ext_b1.therapist_code, ext_b2.therapist_code, ext_r1.therapist_code})
        self.assertEqual({tb.therapist.therapist_code for tb in tbs if tb.is_bathing}, {ext_b1.therapist_code, ext_b2.therapist_code})

    def test_cancel_before_schedule_edit_bathing_1_to_2_then_resume_assigns_two_bathing(self):
        """
        Regression:
        1. Allocate wheelchair preferred-roster treatment with bathing_therapists_count=1 (draft).
        2. Cancel the treatment before scheduling (Booking.status becomes 'cancelled').
        3. Edit the cancelled treatment to bathing_therapists_count=2 via update_therapy.
        4. Resume the treatment (both when FinalScheduleRun exists and when scheduled afterwards).
        Expected:
        - Booking.bathing_therapists_count is synced to 2.
        - Both Primary (THP_PRIM) and Secondary (THP_SEC) bathing therapists are assigned with is_bathing=True.
        """
        import json
        from datetime import timedelta
        from unittest.mock import patch
        from django.contrib.auth import get_user_model
        from django.test import Client
        from Sheduling.models import FinalScheduleRun

        wc_date = date.today() + timedelta(days=4)
        self.patient.is_vip = False
        self.patient.is_wheelchair = True
        self.patient.save()
        self.room.is_wheelchair_accessible = True
        self.room.is_active = True
        self.room.save()

        user = get_user_model().objects.create_user(
            username="wc_resume_user", password="pw", role="super_admin", is_superuser=True, is_staff=True
        )
        client = Client()
        client.force_login(user)

        # 1. Allocate with 1 bathing therapist (no FinalScheduleRun yet -> draft)
        alloc_payload = {
            "patient_reg_no": self.patient.pat_reg_no,
            "patient_name": self.patient.pat_name,
            "patient_sex": "Female",
            "patient_age": "45",
            "therapy_code": "THEB017",
            "therapy_name": "Dhanyamala Dhara (3)",
            "slot": self.slot3.slot_time.strftime("%H:%M"),
            "is_wheelchair": True,
            "bathing_therapists_count": 1,
            "from_date": wc_date.isoformat(),
            "to_date": wc_date.isoformat(),
            "items_groups": [],
        }
        resp_alloc = client.post(
            "/sheduling/therapy-entry/?action=allocate",
            data=json.dumps(alloc_payload),
            content_type="application/json",
        )
        self.assertIn(resp_alloc.status_code, (200, 201), resp_alloc.content.decode("utf-8"))
        alloc_id = resp_alloc.json()["allocation_id"]
        bk = Booking.objects.get(allocation_id=alloc_id, date=wc_date)
        self.assertEqual(bk.status, "draft")
        self.assertEqual(bk.bathing_therapists_count, 1)

        # 2. Cancel before scheduling
        resp_cancel = client.post(
            "/sheduling/therapy-entry/?action=cancel_therapy",
            data=json.dumps({
                "allocation_id": alloc_id,
                "cancel_from": wc_date.isoformat(),
                "cancel_to": wc_date.isoformat(),
                "reason": "test cancel",
            }),
            content_type="application/json",
        )
        self.assertEqual(resp_cancel.status_code, 200, resp_cancel.content.decode("utf-8"))
        bk.refresh_from_db()
        self.assertEqual(bk.status, "cancelled")

        # 3. Edit cancelled treatment to bathing_therapists_count=2
        resp_upd = client.post(
            "/sheduling/therapy-entry/?action=update_therapy",
            data=json.dumps({
                "allocation_id": alloc_id,
                "is_wheelchair": True,
                "bathing_therapists_count": 2,
                "from_date": wc_date.isoformat(),
                "to_date": wc_date.isoformat(),
            }),
            content_type="application/json",
        )
        self.assertEqual(resp_upd.status_code, 200, resp_upd.content.decode("utf-8"))
        bk.refresh_from_db()
        self.assertEqual(bk.bathing_therapists_count, 2)

        # Simulate stale cancelled Booking row as well to verify resume_therapy syncs defensively
        Booking.objects.filter(pk=bk.pk).update(bathing_therapists_count=1)

        # 4. FinalScheduleRun exists now -> resume should sync count=2 and schedule with 2 bathing therapists
        FinalScheduleRun.objects.get_or_create(run_date=wc_date, defaults={"status": "success"})
        with patch("final_allocation.is_patient_active", return_value=True), \
             patch("allocation_engine.core.primitives.patient_utils.is_patient_active", return_value=True):
            resp_resume = client.post(
                "/sheduling/therapy-entry/?action=resume_therapy",
                data=json.dumps({
                    "allocation_id": alloc_id,
                    "resume_date": wc_date.isoformat(),
                }),
                content_type="application/json",
            )
        self.assertEqual(resp_resume.status_code, 200, resp_resume.content.decode("utf-8"))
        bk.refresh_from_db()
        self.assertEqual(bk.status, "scheduled")
        self.assertEqual(bk.bathing_therapists_count, 2)

        tbs = list(TherapistBooking.objects.filter(visit_id=alloc_id, date=wc_date, status="BOOKED"))
        self.assertEqual(len(tbs), 3)
        bath_codes = {tb.therapist.therapist_code for tb in tbs if tb.is_bathing}
        self.assertEqual(bath_codes, {"THP_PRIM", "THP_SEC"})
        for tb in tbs:
            self.assertIn(tb.therapist.therapist_code, self.pref_codes)

    def test_preferred_roster_allows_fallback_when_unassigned_preferred_is_shift_blocked(self):
        """
        If an unassigned preferred therapist is mapped to a different shift (not working this slot),
        scheduling MUST fall back to an available outside therapist instead of failing with
        'Preferred therapist is not on leave and is unavailable at this slot'.
        """
        from unittest.mock import patch
        from allocation_engine.core.allocators.therapist_allocator import _can_fallback_outside_preferred_pool
        from allocation_engine.core.allocators.therapist_availability import TherapistAvailabilityContext

        target_date = date(2026, 12, 23)
        roster_info = get_active_preferred_roster(self.patient.pat_reg_no)
        req = therapist_requirements(self.allocation)

        # Simulate THP_PRIM & THP_SEC free, all other preferred therapists shift-blocked at slot3
        ctx = TherapistAvailabilityContext(target_date, self.slot3, req)
        blocked_ids = {
            t.id for t in (self.th_sr1, self.th_sr2, self.th_tr3, self.th_tr4, self.th_ss)
        }
        ctx.shift_filter_enabled = True
        ctx.mapped_ids = blocked_ids
        ctx.eligible_ids = set()

        can_fb = _can_fallback_outside_preferred_pool(
            roster_info,
            [self.th_primary, self.th_secondary],
            ctx,
            target_date,
            self.slot3,
            self.patient.pat_reg_no,
            desired_gender="female",
            total_required=3,
            num_bathing_needed=2,
        )
        self.assertTrue(can_fb)

    def test_displace_cleans_up_ghost_therapist_booking_after_booking_moved_slot(self):
        """
        If a TherapistBooking still sits on slot3 while its allocation's Booking on that date
        has moved to slot1 (no active booking on slot3), displace_non_vip_therapist_for_slot
        MUST delete the ghost row and free the therapist instead of returning False.
        """
        from Sheduling.preferred_therapist_service import displace_non_vip_therapist_for_slot

        target_date = date(2026, 12, 23)
        # Create a booking on slot1 for self.patient's allocation, plus a stale ghost TB on slot3
        moved_alloc = TherapyAllocation.objects.create(
            patient=self.patient,
            therapy_code="THEB017",
            therapy_name="Dhanyamala Dhara (3)",
            from_date=target_date,
            to_date=target_date,
            days=1,
            timeslot=self.slot1,
            room=self.room,
            items_groups=[],
        )
        Booking.objects.create(
            allocation=moved_alloc,
            date=target_date,
            timeslot=self.slot1,
            room=self.room,
            status="scheduled",
        )
        ghost_tb = TherapistBooking.objects.create(
            therapist=self.th_primary,
            date=target_date,
            time_slot=self.slot3,
            therapy_name="Dhanyamala Dhara (3)",
            patient_id=self.patient.id,
            visit=moved_alloc,
            is_bathing=True,
            status="BOOKED",
        )

        freed = displace_non_vip_therapist_for_slot(
            self.th_primary, target_date, self.slot3, vip_patient=self.patient.pat_reg_no
        )
        self.assertTrue(freed)
        self.assertFalse(TherapistBooking.objects.filter(pk=ghost_tb.pk).exists())
