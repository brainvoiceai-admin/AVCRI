import json
from datetime import date, timedelta, time
from django.test import TestCase, Client
from django.contrib.auth import get_user_model
from masters.models import (
    TherapyMaster,
    TherapistMaster,
    TherapistGrade,
    SlotMaster,
)
from Sheduling.models import (
    PatientSnapshot,
    TherapyAllocation,
    Booking,
    BookingAssignment,
)
from Patient.models import TherapistBooking, TreatmentRoom, RoomName
from final_allocation import (
    allocate_therapists,
    therapist_requirements,
    expand_therapies_for_visit,
)

User = get_user_model()


class TestWheelchairBathingTherapistsAllocation(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username="testuser", password="password")

        # Slot master
        self.slot, _ = SlotMaster.objects.get_or_create(
            slot_number=2,
            defaults={"slot_time": time(8, 30), "slot_name": "08:30 AM", "is_active": True}
        )
        self.slot.is_active = True
        self.slot.save()

        self.grade_super_senior, _ = TherapistGrade.objects.get_or_create(name="Super Senior Therapist")
        self.grade_senior, _ = TherapistGrade.objects.get_or_create(name="Senior Therapist")
        self.grade_junior, _ = TherapistGrade.objects.get_or_create(name="Junior Therapist")
        self.grade_trainee, _ = TherapistGrade.objects.get_or_create(name="Trainee Therapist")

        self.room_name, _ = RoomName.objects.get_or_create(name="Test Room A")
        self.room, _ = TreatmentRoom.objects.get_or_create(
            room_no="TR-101",
            defaults={"room_name": self.room_name, "is_active": True, "is_wheelchair_accessible": True}
        )

        self.patient, _ = PatientSnapshot.objects.get_or_create(
            pat_reg_no="PAT-WC-001",
            defaults={"pat_name": "Wheelchair Patient Test", "pat_sex": "Male", "pat_age": 45, "is_wheelchair": True}
        )

    def _create_therapist(self, code, name, grade, is_bathing=True, gender="Male"):
        t, _ = TherapistMaster.objects.get_or_create(
            therapist_code=code,
            defaults={
                "employee_code": f"EMP-{code}",
                "therapist_name": name,
                "therapist_grade": grade,
                "therapist_gender": gender,
                "is_bathing_therapist": is_bathing,
                "is_active": True,
                "is_helping_therapist": False
            }
        )
        t.therapist_grade = grade
        t.therapist_gender = gender
        t.is_bathing_therapist = is_bathing
        t.is_active = True
        t.save()
        return t

    def test_therapist_requirements_with_bathing_count(self):
        """Test therapist_requirements calculation when bathing_therapists_count is set."""
        th1, _ = TherapyMaster.objects.get_or_create(
            therapy_code="TH-TEST-1",
            defaults={
                "therapy_name": "Single Therapist Treatment",
                "no_of_junior_therapist": 1,
                "total_no_of_therapist": 1,
                "bathing_required": "No",
                "treatment_room_required": "Yes"
            }
        )

        alloc = TherapyAllocation(
            therapy_code="TH-TEST-1",
            therapy_name="Single Therapist Treatment",
            is_wheelchair=True,
            bathing_therapists_count=2
        )
        req = therapist_requirements(alloc)
        # Treatment normally requires 1, but bathing therapists required is 2 -> req_total is 2
        self.assertEqual(req["total"], 2)
        self.assertEqual(req["normal_total"], 1)
        self.assertEqual(req["bathing_therapists_count"], 2)

    def test_case1_six_therapists_three_bathing(self):
        """
        Case 1: If a treatment requires 6 therapists and the number of bathing therapists required is 3,
        the system should allocate 6 therapists, of whom 3 will be marked as bathing therapists.
        """
        th6, _ = TherapyMaster.objects.get_or_create(
            therapy_code="TH-TEST-6",
            defaults={
                "therapy_name": "Six Therapist Treatment",
                "no_of_super_senior_therapist": 2,
                "no_of_senior_therapist": 2,
                "no_of_junior_therapist": 2,
                "total_no_of_therapist": 6,
                "bathing_required": "Yes",
                "treatment_room_required": "Yes"
            }
        )

        # Create 2 super senior, 2 senior, 2 junior (3 with is_bathing_therapist=True, 3 with False)
        ss1 = self._create_therapist("T-SS-1", "SS 1", self.grade_super_senior, is_bathing=True)
        ss2 = self._create_therapist("T-SS-2", "SS 2", self.grade_super_senior, is_bathing=False)
        s1 = self._create_therapist("T-S-1", "S 1", self.grade_senior, is_bathing=True)
        s2 = self._create_therapist("T-S-2", "S 2", self.grade_senior, is_bathing=False)
        j1 = self._create_therapist("T-J-1", "J 1", self.grade_junior, is_bathing=True)
        j2 = self._create_therapist("T-J-2", "J 2", self.grade_junior, is_bathing=False)

        target_date = date.today() + timedelta(days=2)
        alloc = TherapyAllocation.objects.create(
            patient=self.patient,
            therapy_code="TH-TEST-6",
            therapy_name="Six Therapist Treatment",
            timeslot=self.slot,
            room=self.room,
            is_wheelchair=True,
            bathing_therapists_count=3,
            from_date=target_date,
            to_date=target_date,
            days=1,
            status="draft"
        )
        booking = Booking.objects.create(
            allocation=alloc,
            date=target_date,
            timeslot=self.slot,
            room=self.room,
            is_wheelchair=True,
            bathing_therapists_count=3,
            status="draft"
        )

        tasks = expand_therapies_for_visit(alloc.id, target_date, create_bookings=True)
        self.assertTrue(bool(tasks) and tasks[0].get("status") in ["BOOKED", "SUCCESS"], f"Failed with {tasks}")

        # Verify exactly 6 therapists were allocated
        assignments = BookingAssignment.objects.filter(booking=booking)
        self.assertEqual(assignments.count(), 6)

        # Verify exactly 3 are marked as bathing in TherapistBooking
        tb_list = TherapistBooking.objects.filter(visit=alloc, date=target_date, status="BOOKED")
        self.assertEqual(tb_list.count(), 6)
        bathing_tb = tb_list.filter(is_bathing=True)
        self.assertEqual(bathing_tb.count(), 3)

    def test_case2_one_normal_therapist_two_bathing(self):
        """
        Case 2: If a treatment normally requires only 1 therapist but the number of bathing therapists required is 2,
        the system should allocate 2 therapists, and both will be marked as bathing therapists.
        """
        th1, _ = TherapyMaster.objects.get_or_create(
            therapy_code="TH-TEST-1B",
            defaults={
                "therapy_name": "One Therapist Treatment",
                "no_of_junior_therapist": 1,
                "total_no_of_therapist": 1,
                "bathing_required": "No",
                "treatment_room_required": "Yes"
            }
        )

        j1 = self._create_therapist("T-J-10", "Junior Bathing 10", self.grade_junior, is_bathing=True)
        j2 = self._create_therapist("T-J-11", "Junior Bathing 11", self.grade_junior, is_bathing=True)

        target_date = date.today() + timedelta(days=3)
        alloc = TherapyAllocation.objects.create(
            patient=self.patient,
            therapy_code="TH-TEST-1B",
            therapy_name="One Therapist Treatment",
            timeslot=self.slot,
            room=self.room,
            is_wheelchair=True,
            bathing_therapists_count=2,
            from_date=target_date,
            to_date=target_date,
            days=1,
            status="draft"
        )
        booking = Booking.objects.create(
            allocation=alloc,
            date=target_date,
            timeslot=self.slot,
            room=self.room,
            is_wheelchair=True,
            bathing_therapists_count=2,
            status="draft"
        )

        tasks = expand_therapies_for_visit(alloc.id, target_date, create_bookings=True)
        self.assertTrue(bool(tasks) and tasks[0].get("status") in ["BOOKED", "SUCCESS"], f"Failed with {tasks}")

        # Verify exactly 2 therapists allocated
        assignments = BookingAssignment.objects.filter(booking=booking)
        self.assertEqual(assignments.count(), 2)

        # Verify BOTH are marked as bathing therapists
        tb_list = TherapistBooking.objects.filter(visit=alloc, date=target_date, status="BOOKED")
        self.assertEqual(tb_list.count(), 2)
        bathing_tb = tb_list.filter(is_bathing=True)
        self.assertEqual(bathing_tb.count(), 2)

    def test_case3_additional_bathing_therapist_grade_assigned_by_availability(self):
        """
        Case 3: In cases where additional bathing therapists are required,
        their grades should be assigned based on therapist availability.
        """
        th_avail, _ = TherapyMaster.objects.get_or_create(
            therapy_code="TH-TEST-AVAIL",
            defaults={
                "therapy_name": "Avail Treatment",
                "no_of_junior_therapist": 1,
                "total_no_of_therapist": 1,
                "bathing_required": "No",
                "treatment_room_required": "Yes"
            }
        )

        # Exactly 1 Junior is available
        j_main = self._create_therapist("T-J-20", "Junior Main", self.grade_junior, is_bathing=True)

        # For the additional therapist, Trainees are available in abundance (high availability)
        tr1 = self._create_therapist("T-TR-1", "Trainee 1", self.grade_trainee, is_bathing=True)
        tr2 = self._create_therapist("T-TR-2", "Trainee 2", self.grade_trainee, is_bathing=True)
        tr3 = self._create_therapist("T-TR-3", "Trainee 3", self.grade_trainee, is_bathing=True)

        target_date = date.today() + timedelta(days=4)
        req = {
            "junior": 1,
            "total": 2,  # 1 normal + 1 additional bathing therapist
            "normal_total": 1,
            "bathing_therapists_count": 2,
            "therapy_name": "Avail Treatment",
            "therapy_code": "TH-TEST-AVAIL"
        }

        allocated = allocate_therapists(
            date=target_date,
            time_slot=self.slot,
            therapy_requirements=req,
            needs_bathing=True,
            patient_gender="Male",
            patient_id=self.patient.pat_reg_no
        )

        # Both therapists should be allocated
        self.assertEqual(len(allocated), 2)
        allocated_codes = [t.therapist_code for t in allocated]
        self.assertIn("T-J-20", allocated_codes)
        # The additional therapist should be a Trainee due to highest availability
        trainee_codes = {"T-TR-1", "T-TR-2", "T-TR-3"}
        self.assertTrue(any(code in trainee_codes for code in allocated_codes))

    def test_api_allocate_and_update_with_bathing_therapists_count(self):
        """Test Add Therapy API and update_therapy API with bathing_therapists_count."""
        client = Client()
        client.force_login(self.user)

        start_date = (date.today() + timedelta(days=5)).isoformat()
        end_date = (date.today() + timedelta(days=6)).isoformat()

        # 1. Allocate action
        payload = {
            "patient_reg_no": self.patient.pat_reg_no,
            "patient_name": self.patient.pat_name,
            "therapy_code": "TH-TEST-1B",
            "therapy_name": "One Therapist Treatment",
            "slot": "08:30",
            "is_wheelchair": True,
            "bathing_therapists_count": 3,
            "from_date": start_date,
            "to_date": end_date,
            "items_groups": []
        }

        resp = client.post(
            "/sheduling/therapy-entry/?action=allocate",
            data=json.dumps(payload),
            content_type="application/json"
        )
        self.assertIn(resp.status_code, [200, 201], f"Error: {resp.status_code} - {resp.content.decode('utf-8')}")
        data = resp.json()
        self.assertEqual(data.get("status"), "ok")

        alloc_id = data.get("allocation_id")
        alloc = TherapyAllocation.objects.get(pk=alloc_id)
        self.assertTrue(alloc.is_wheelchair)
        self.assertEqual(alloc.bathing_therapists_count, 3)

        bookings = Booking.objects.filter(allocation=alloc)
        self.assertTrue(all(b.is_wheelchair for b in bookings))
        self.assertTrue(all(b.bathing_therapists_count == 3 for b in bookings))

        # 2. Verify patient_therapies API returns bathing_therapists_count
        resp_list = client.get(
            f"/sheduling/therapy-entry/?action=patient_therapies&patient_reg_no={self.patient.pat_reg_no}"
        )
        self.assertEqual(resp_list.status_code, 200)
        t_list = resp_list.json()
        saved_item = next(t for t in t_list if t["allocation_id"] == alloc_id)
        self.assertTrue(saved_item["is_wheelchair"])
        self.assertEqual(saved_item["bathing_therapists_count"], 3)

        # 3. Update therapy action
        update_payload = {
            "allocation_id": alloc_id,
            "is_wheelchair": True,
            "bathing_therapists_count": 4,
            "from_date": start_date,
            "to_date": end_date
        }
        resp_update = client.post(
            "/sheduling/therapy-entry/?action=update_therapy",
            data=json.dumps(update_payload),
            content_type="application/json"
        )
        self.assertEqual(resp_update.status_code, 200)
        alloc.refresh_from_db()
        self.assertEqual(alloc.bathing_therapists_count, 4)
        bookings = Booking.objects.filter(allocation=alloc, status="draft")
        self.assertTrue(all(b.bathing_therapists_count == 4 for b in bookings))

    def test_allocation_status_action_marks_all_bathing_therapists(self):
        """
        Verify that action=allocation_status returns is_bathing=True for all allocated bathing therapists,
        allowing the UI (formatStaffNames) to prefix each bathing therapist with '*'.
        """
        th, _ = TherapyMaster.objects.get_or_create(
            therapy_code="TH-STATUS-6T",
            defaults={
                "therapy_name": "Status 6 Therapist Treatment",
                "no_of_junior_therapist": 6,
                "total_no_of_therapist": 6,
                "bathing_required": "Yes",
                "treatment_room_required": "Yes"
            }
        )

        for i in range(1, 7):
            self._create_therapist(f"T-STAT-{i}", f"Status Therapist {i}", self.grade_junior, is_bathing=True)

        target_date = date.today() + timedelta(days=6)
        alloc = TherapyAllocation.objects.create(
            patient=self.patient,
            therapy_code="TH-STATUS-6T",
            therapy_name="Status 6 Therapist Treatment",
            timeslot=self.slot,
            room=self.room,
            is_wheelchair=True,
            bathing_therapists_count=3,
            from_date=target_date,
            to_date=target_date,
            days=1,
            status="draft"
        )
        booking = Booking.objects.create(
            allocation=alloc,
            date=target_date,
            timeslot=self.slot,
            room=self.room,
            is_wheelchair=True,
            bathing_therapists_count=3,
            status="draft"
        )

        tasks = expand_therapies_for_visit(alloc.id, target_date, create_bookings=True)
        self.assertTrue(bool(tasks) and tasks[0].get("status") in ["BOOKED", "SUCCESS"])

        client = Client()
        resp = client.get(f"/sheduling/therapy-entry/?action=allocation_status&allocation_id={alloc.id}")
        self.assertEqual(resp.status_code, 200)
        data = resp.json()

        bookings = data.get("bookings", [])
        self.assertEqual(len(bookings), 1)
        b_data = bookings[0]
        therapists = b_data.get("therapists", [])
        self.assertEqual(len(therapists), 6)

        bathing_list = [t for t in therapists if t.get("is_bathing") is True]
        non_bathing_list = [t for t in therapists if not t.get("is_bathing")]

        # All 3 required bathing therapists must have is_bathing = True
        self.assertEqual(len(bathing_list), 3)
        self.assertEqual(len(non_bathing_list), 3)


class TestMultipleBathingTherapistsQAScenarios(TestCase):
    """
    QA scenarios for Disabled, Stroke, and Wheelchair patients requiring multiple bathing therapists:
    1. 2 bathing therapist requirement -> 2 eligible bathing therapists assigned.
    2. 3 bathing therapist requirement -> 3 eligible bathing therapists allocated.
    3. Scheduled Therapy page displays the '*' symbol for EVERY assigned bathing therapist
       (verified via Scheduled Therapy HTML page, get_therapist_bathing_flag tag, and
       /sheduling/scheduling/api/therapy-data/?status=scheduled&date=...).
    """

    def setUp(self):
        from authentication.models import Module
        from Patient.models import Therapist as PatientTherapist

        Module.objects.get_or_create(
            name="therapy_scheduling",
            defaults={"display_name": "Therapy Scheduling", "is_active": True},
        )
        self.admin_user, _ = User.objects.get_or_create(
            username="mbath_qa_admin",
            defaults={"is_superuser": True, "is_staff": True, "role": "super_admin"},
        )
        self.admin_user.role = "super_admin"
        self.admin_user.is_superuser = True
        self.admin_user.is_staff = True
        self.admin_user.save()

        self.target_date = date.today() + timedelta(days=2)

        self.slot_0830, _ = SlotMaster.objects.get_or_create(
            slot_number=701,
            defaults={"slot_time": time(8, 30), "slot_name": "08:30 AM", "is_active": True},
        )
        self.slot_0830.slot_time = time(8, 30)
        self.slot_0830.is_active = True
        self.slot_0830.save()

        self.grade_sr, _ = TherapistGrade.objects.get_or_create(
            name="Senior Therapist", defaults={"display_order": 2, "is_active": True}
        )
        self.grade_jr, _ = TherapistGrade.objects.get_or_create(
            name="Junior Therapist", defaults={"display_order": 3, "is_active": True}
        )

        rn, _ = RoomName.objects.get_or_create(name="Room TR-WC-BATH", defaults={"is_active": True})
        self.wc_room, _ = TreatmentRoom.objects.get_or_create(
            room_no="TR-202",
            defaults={"room_name": rn, "floor": "G", "is_active": True, "is_wheelchair_accessible": True},
        )
        self.wc_room.is_active = True
        self.wc_room.is_wheelchair_accessible = True
        self.wc_room.save()

        self.disabled_patient = PatientSnapshot.objects.create(
            pat_reg_no="770001",
            pat_name="Disabled Stroke Patient",
            pat_sex="Male",
            pat_age="58",
            pat_room_no="DS-1",
            is_wheelchair=True,
        )

        # Create 3 eligible bathing therapists + 2 non-bathing therapists (Male)
        self.bathing_therapists = []
        self.non_bathing_therapists = []
        for idx in range(1, 4):
            t = TherapistMaster.objects.create(
                therapist_code=f"TH_MB_B{idx}",
                employee_code=f"EMP_MB_B{idx}",
                therapist_name=f"Bathing Specialist {idx}",
                therapist_gender="Male",
                therapist_grade=self.grade_sr,
                is_bathing_therapist=True,
                is_helping_therapist=False,
                is_active=True,
            )
            PatientTherapist.objects.get_or_create(
                therapist_code=t.therapist_code,
                defaults={
                    "therapist_name": t.therapist_name,
                    "therapist_grade": "Senior Therapist",
                    "is_bathing_therapist": True,
                },
            )
            self.bathing_therapists.append(t)

        for idx in range(1, 3):
            t = TherapistMaster.objects.create(
                therapist_code=f"TH_MB_NB{idx}",
                employee_code=f"EMP_MB_NB{idx}",
                therapist_name=f"Regular Therapist {idx}",
                therapist_gender="Male",
                therapist_grade=self.grade_sr,
                is_bathing_therapist=False,
                is_helping_therapist=False,
                is_active=True,
            )
            PatientTherapist.objects.get_or_create(
                therapist_code=t.therapist_code,
                defaults={
                    "therapist_name": t.therapist_name,
                    "therapist_grade": "Senior Therapist",
                    "is_bathing_therapist": False,
                },
            )
            self.non_bathing_therapists.append(t)

        self.therapy_1t = TherapyMaster.objects.create(
            therapy_code="THEB_MB_1T",
            therapy_name="MB Single Therapist Care",
            therapy_category="Medium",
            therapy_duration="45 mins",
            bathing_required="Yes",
            treatment_room_required="Yes",
            cost_of_therapy=1200,
            patient_type="IP",
            no_of_senior_therapist=1,
            total_no_of_therapist=1,
            is_active=True,
        )

        self.therapy_3t = TherapyMaster.objects.create(
            therapy_code="THEB_MB_3T",
            therapy_name="MB Three Therapist Care",
            therapy_category="Medium",
            therapy_duration="60 mins",
            bathing_required="Yes",
            treatment_room_required="Yes",
            cost_of_therapy=2000,
            patient_type="IP",
            no_of_senior_therapist=3,
            total_no_of_therapist=3,
            is_active=True,
        )

    # ------------------------------------------------------------------
    # Scenario 1: Disabled patient requiring 2 bathing therapists
    # ------------------------------------------------------------------
    def test_multi_bathing_1_disabled_patient_two_bathing_therapists_assigned(self):
        """Scenario 1: With 2 bathing therapists required, exactly 2 eligible bathing therapists are assigned and flagged."""
        from unittest.mock import patch

        alloc = TherapyAllocation.objects.create(
            patient=self.disabled_patient,
            therapy_code=self.therapy_3t.therapy_code,
            therapy_name=self.therapy_3t.therapy_name,
            timeslot=self.slot_0830,
            room=self.wc_room,
            is_wheelchair=True,
            bathing_therapists_count=2,
            from_date=self.target_date,
            to_date=self.target_date,
            days=1,
            status="draft",
        )
        booking = Booking.objects.create(
            allocation=alloc,
            date=self.target_date,
            timeslot=self.slot_0830,
            room=self.wc_room,
            is_wheelchair=True,
            bathing_therapists_count=2,
            status="draft",
            snapshot_therapy_name=self.therapy_3t.therapy_name,
        )

        with patch("final_allocation.is_patient_active", return_value=True):
            tasks = expand_therapies_for_visit(alloc.id, self.target_date, create_bookings=True)

        self.assertEqual(len(tasks), 1)
        self.assertEqual(tasks[0]["status"], "BOOKED", f"Allocation failed: {tasks[0]}")
        self.assertEqual(BookingAssignment.objects.filter(booking=booking, status="assigned").count(), 3)

        tbs = TherapistBooking.objects.filter(visit=alloc, date=self.target_date, time_slot=self.slot_0830, status="BOOKED")
        self.assertEqual(tbs.count(), 3)

        bathing_tbs = list(tbs.filter(is_bathing=True).select_related("therapist"))
        self.assertEqual(len(bathing_tbs), 2, "Exactly 2 therapists must be marked is_bathing=True")
        for tb in bathing_tbs:
            self.assertTrue(
                tb.therapist.is_bathing_therapist,
                f"Therapist {tb.therapist.therapist_code} marked bathing must be bathing-eligible",
            )
        self.assertEqual(tbs.filter(is_bathing=False).count(), 1)

    # ------------------------------------------------------------------
    # Scenario 2: Patient requiring 3 bathing therapists
    # ------------------------------------------------------------------
    def test_multi_bathing_2_three_eligible_bathing_therapists_allocated(self):
        """Scenario 2: With 3 bathing therapists required (even on a 1-therapist treatment), 3 eligible bathing therapists are allocated."""
        from unittest.mock import patch

        alloc = TherapyAllocation.objects.create(
            patient=self.disabled_patient,
            therapy_code=self.therapy_1t.therapy_code,
            therapy_name=self.therapy_1t.therapy_name,
            timeslot=self.slot_0830,
            room=self.wc_room,
            is_wheelchair=True,
            bathing_therapists_count=3,
            from_date=self.target_date,
            to_date=self.target_date,
            days=1,
            status="draft",
        )
        booking = Booking.objects.create(
            allocation=alloc,
            date=self.target_date,
            timeslot=self.slot_0830,
            room=self.wc_room,
            is_wheelchair=True,
            bathing_therapists_count=3,
            status="draft",
            snapshot_therapy_name=self.therapy_1t.therapy_name,
        )

        with patch("final_allocation.is_patient_active", return_value=True):
            tasks = expand_therapies_for_visit(alloc.id, self.target_date, create_bookings=True)

        self.assertEqual(len(tasks), 1)
        self.assertEqual(tasks[0]["status"], "BOOKED", f"3-bathing allocation failed: {tasks[0]}")
        self.assertEqual(BookingAssignment.objects.filter(booking=booking, status="assigned").count(), 3)

        tbs = TherapistBooking.objects.filter(visit=alloc, date=self.target_date, time_slot=self.slot_0830, status="BOOKED")
        self.assertEqual(tbs.count(), 3)
        bathing_tbs = list(tbs.filter(is_bathing=True).select_related("therapist"))
        self.assertEqual(len(bathing_tbs), 3, "All 3 therapists must be marked is_bathing=True")

        assigned_codes = {tb.therapist.therapist_code for tb in bathing_tbs}
        expected_bathing_codes = {t.therapist_code for t in self.bathing_therapists}
        self.assertEqual(
            assigned_codes,
            expected_bathing_codes,
            f"All 3 allocated therapists must be eligible bathing therapists, got {assigned_codes}",
        )

    # ------------------------------------------------------------------
    # Scenario 3: Multiple bathing therapist '*' symbol on Scheduled Therapy page
    # ------------------------------------------------------------------
    def test_multi_bathing_3_scheduled_therapy_page_shows_star_symbol_for_all_bathing_therapists(self):
        """
        Scenario 3: When 2 bathing therapists are assigned on a scheduled therapy:
        - /sheduling/scheduling/api/therapy-data/?status=scheduled&date=... returns is_bathing=True
          for BOTH bathing therapists (and False for any non-bathing therapist), which scheduling.js
          renders with '*' prefix for each bathing therapist.
        - The Scheduled Therapy page template (scheduling.html + get_therapist_bathing_flag)
          renders '*<Therapist Name>' with class 'bathing-therapist' for BOTH bathing therapists
          and WITHOUT '*' for the non-bathing therapist.
        """
        from unittest.mock import patch
        from django.template import Context, Template
        from MySql_Data_pull.templatetags.custom_tags import get_therapist_bathing_flag

        alloc = TherapyAllocation.objects.create(
            patient=self.disabled_patient,
            therapy_code=self.therapy_3t.therapy_code,
            therapy_name=self.therapy_3t.therapy_name,
            timeslot=self.slot_0830,
            room=self.wc_room,
            is_wheelchair=True,
            bathing_therapists_count=2,
            from_date=self.target_date,
            to_date=self.target_date,
            days=1,
            status="draft",
        )
        booking = Booking.objects.create(
            allocation=alloc,
            date=self.target_date,
            timeslot=self.slot_0830,
            room=self.wc_room,
            is_wheelchair=True,
            bathing_therapists_count=2,
            status="draft",
            snapshot_therapy_name=self.therapy_3t.therapy_name,
        )

        with patch("final_allocation.is_patient_active", return_value=True):
            tasks = expand_therapies_for_visit(alloc.id, self.target_date, create_bookings=True)
        self.assertEqual(tasks[0]["status"], "BOOKED")
        booking.refresh_from_db()
        self.assertEqual(booking.status, "scheduled")

        # 1) Verify Scheduled Therapy page API (/sheduling/scheduling/api/therapy-data/)
        client = Client()
        client.force_login(self.admin_user)
        api_resp = client.get(
            f"/sheduling/scheduling/api/therapy-data/?status=scheduled&date={self.target_date.isoformat()}"
        )
        self.assertEqual(api_resp.status_code, 200)
        rows = api_resp.json().get("data", [])
        matching = [r for r in rows if r.get("booking_id") == booking.id or r.get("allocation_id") == alloc.id]
        self.assertEqual(len(matching), 1, f"Expected scheduled booking in therapy-data API, got: {rows}")

        api_therapists = matching[0].get("therapists", [])
        self.assertEqual(len(api_therapists), 3)
        api_bathing = [t for t in api_therapists if t.get("is_bathing") is True]
        api_non_bathing = [t for t in api_therapists if not t.get("is_bathing")]
        self.assertEqual(
            len(api_bathing),
            2,
            f"Scheduled Therapy API must flag BOTH bathing therapists with is_bathing=True: {api_therapists}",
        )
        self.assertEqual(len(api_non_bathing), 1)

        # 2) Verify template filter get_therapist_bathing_flag & '*' rendering from scheduling.html
        assignments = list(booking.assignments.select_related("therapist").all())
        self.assertEqual(len(assignments), 3)
        bathing_flags = [bool(get_therapist_bathing_flag(a, booking)) for a in assignments]
        self.assertEqual(bathing_flags.count(True), 2)
        self.assertEqual(bathing_flags.count(False), 1)

        # Render the exact Scheduled Therapies therapist badge snippet from scheduling.html
        tpl = Template(
            "{% load custom_tags %}"
            "{% for assignment in booking.assignments.all %}"
            "{% with is_bathing=assignment|get_therapist_bathing_flag:booking %}"
            '<span class="therapist-badge{% if is_bathing %} bathing-therapist{% endif %}">'
            "{% if is_bathing %}*{% endif %}{{ assignment.therapist.therapist_name }}"
            "</span>"
            "{% endwith %}"
            "{% endfor %}"
        )
        rendered_html = tpl.render(Context({"booking": booking}))

        for t in api_bathing:
            self.assertIn(
                f"*{t['name']}",
                rendered_html,
                f"Bathing therapist {t['name']} missing '*' symbol in rendered Scheduled Therapy HTML: {rendered_html}",
            )
        for t in api_non_bathing:
            self.assertNotIn(
                f"*{t['name']}",
                rendered_html,
                f"Non-bathing therapist {t['name']} should NOT have '*' symbol: {rendered_html}",
            )
        self.assertEqual(rendered_html.count("bathing-therapist"), 2)

        # 3) Also check full /sheduling/scheduling/ page loads cleanly (200) and renders '*' for both
        page_resp = client.get(f"/sheduling/scheduling/?date={self.target_date.isoformat()}")
        self.assertEqual(page_resp.status_code, 200)
        page_html = page_resp.content.decode("utf-8")
        # If the dashboard renders the requested date's scheduled bookings server-side, both '*' names appear
        if self.therapy_3t.therapy_name in page_html:
            for t in api_bathing:
                self.assertIn(f"*{t['name']}", page_html)

    def test_update_therapy_bathing_count_3_to_2_reallocates_scheduled_booking(self):
        """
        Regression: When a wheelchair patient's treatment is already scheduled with 3 bathing
        therapists on a FinalScheduleRun date and the user updates bathing_therapists_count
        from 3 to 2 (without changing therapy name/slot/items), update_therapy must re-allocate
        the scheduled booking so the Therapy Schedule reflects 2 bathing therapists.
        """
        from Sheduling.models import FinalScheduleRun

        client = Client()
        client.force_login(self.admin_user)

        target_d = date.today() + timedelta(days=7)
        target_str = target_d.isoformat()
        FinalScheduleRun.objects.get_or_create(run_date=target_d, defaults={"status": "success"})

        # 1. Allocate with 3 bathing therapists on a FinalScheduleRun date -> auto-schedules with 3
        alloc_payload = {
            "patient_reg_no": self.disabled_patient.pat_reg_no,
            "patient_name": self.disabled_patient.pat_name,
            "therapy_code": self.therapy_1t.therapy_code,
            "therapy_name": self.therapy_1t.therapy_name,
            "slot": "08:30",
            "is_wheelchair": True,
            "bathing_therapists_count": 3,
            "from_date": target_str,
            "to_date": target_str,
            "items_groups": [],
        }
        resp_alloc = client.post(
            "/sheduling/therapy-entry/?action=allocate",
            data=json.dumps(alloc_payload),
            content_type="application/json",
        )
        self.assertIn(resp_alloc.status_code, [200, 201], resp_alloc.content.decode("utf-8"))
        alloc_id = resp_alloc.json()["allocation_id"]
        alloc = TherapyAllocation.objects.get(pk=alloc_id)

        bk_before = Booking.objects.get(allocation=alloc, date=target_d)
        self.assertEqual(bk_before.status, "scheduled")
        self.assertEqual(bk_before.bathing_therapists_count, 3)
        self.assertEqual(bk_before.assignments.filter(status="assigned").count(), 3)
        self.assertEqual(
            TherapistBooking.objects.filter(
                visit=alloc, date=target_d, status="BOOKED", is_bathing=True
            ).count(),
            3,
        )

        # 2. Update ONLY bathing_therapists_count from 3 -> 2
        update_payload = {
            "allocation_id": alloc_id,
            "therapy_name": self.therapy_1t.therapy_name,
            "slot": "08:30",
            "is_wheelchair": True,
            "bathing_therapists_count": 2,
            "from_date": target_str,
            "to_date": target_str,
        }
        resp_upd = client.post(
            "/sheduling/therapy-entry/?action=update_therapy",
            data=json.dumps(update_payload),
            content_type="application/json",
        )
        self.assertEqual(resp_upd.status_code, 200, resp_upd.content.decode("utf-8"))

        alloc.refresh_from_db()
        self.assertEqual(alloc.bathing_therapists_count, 2)

        bk_after = Booking.objects.get(allocation=alloc, date=target_d)
        self.assertEqual(bk_after.status, "scheduled")
        self.assertEqual(bk_after.bathing_therapists_count, 2)
        self.assertEqual(bk_after.assignments.filter(status="assigned").count(), 2)
        self.assertEqual(
            TherapistBooking.objects.filter(
                visit=alloc, date=target_d, status="BOOKED", is_bathing=True
            ).count(),
            2,
        )

        # 3. Verify Therapy Schedule API reflects the updated count (2 bathing therapists)
        api_resp = client.get(f"/sheduling/scheduling/api/therapy-data/?status=scheduled&date={target_str}")
        self.assertEqual(api_resp.status_code, 200)
        rows = api_resp.json().get("data", [])
        row = next(
            (r for r in rows if r.get("allocation_id") == alloc_id or r.get("booking_id") == bk_after.id),
            None,
        )
        self.assertIsNotNone(row, f"Updated booking missing from scheduled API: {rows}")
        self.assertEqual(row["bathing_therapists_count"], 2)
        self.assertEqual(len(row["therapists"]), 2)
        self.assertEqual(sum(1 for t in row["therapists"] if t.get("is_bathing")), 2)

    def test_update_therapy_bathing_count_3_to_2_on_multi_therapist_treatment_reduces_bathing_flags(self):
        """
        Regression: On a 3-therapist treatment scheduled with 3 bathing therapists, changing
        bathing_therapists_count from 3 to 2 keeps 3 total therapists but reduces bathing
        therapists (is_bathing=True) from 3 to 2.
        """
        from Sheduling.models import FinalScheduleRun

        client = Client()
        client.force_login(self.admin_user)

        target_d = date.today() + timedelta(days=8)
        target_str = target_d.isoformat()
        FinalScheduleRun.objects.get_or_create(run_date=target_d, defaults={"status": "success"})

        alloc_payload = {
            "patient_reg_no": self.disabled_patient.pat_reg_no,
            "patient_name": self.disabled_patient.pat_name,
            "therapy_code": self.therapy_3t.therapy_code,
            "therapy_name": self.therapy_3t.therapy_name,
            "slot": "08:30",
            "is_wheelchair": True,
            "bathing_therapists_count": 3,
            "from_date": target_str,
            "to_date": target_str,
            "items_groups": [],
        }
        resp_alloc = client.post(
            "/sheduling/therapy-entry/?action=allocate",
            data=json.dumps(alloc_payload),
            content_type="application/json",
        )
        self.assertIn(resp_alloc.status_code, [200, 201], resp_alloc.content.decode("utf-8"))
        alloc_id = resp_alloc.json()["allocation_id"]
        alloc = TherapyAllocation.objects.get(pk=alloc_id)

        self.assertEqual(
            TherapistBooking.objects.filter(
                visit=alloc, date=target_d, status="BOOKED", is_bathing=True
            ).count(),
            3,
        )

        # Reduce bathing count from 3 -> 2
        update_payload = {
            "allocation_id": alloc_id,
            "therapy_name": self.therapy_3t.therapy_name,
            "slot": "08:30",
            "is_wheelchair": True,
            "bathing_therapists_count": 2,
            "from_date": target_str,
            "to_date": target_str,
        }
        resp_upd = client.post(
            "/sheduling/therapy-entry/?action=update_therapy",
            data=json.dumps(update_payload),
            content_type="application/json",
        )
        self.assertEqual(resp_upd.status_code, 200, resp_upd.content.decode("utf-8"))

        bk_after = Booking.objects.get(allocation=alloc, date=target_d)
        self.assertEqual(bk_after.status, "scheduled")
        self.assertEqual(bk_after.bathing_therapists_count, 2)
        self.assertEqual(bk_after.assignments.filter(status="assigned").count(), 3)
        self.assertEqual(
            TherapistBooking.objects.filter(
                visit=alloc, date=target_d, status="BOOKED", is_bathing=True
            ).count(),
            2,
        )
        self.assertEqual(
            TherapistBooking.objects.filter(
                visit=alloc, date=target_d, status="BOOKED", is_bathing=False
            ).count(),
            1,
        )

        api_resp = client.get(f"/sheduling/scheduling/api/therapy-data/?status=scheduled&date={target_str}")
        self.assertEqual(api_resp.status_code, 200)
        rows = api_resp.json().get("data", [])
        row = next(
            (r for r in rows if r.get("allocation_id") == alloc_id or r.get("booking_id") == bk_after.id),
            None,
        )
        self.assertIsNotNone(row, f"Updated booking missing from scheduled API: {rows}")
        self.assertEqual(row["bathing_therapists_count"], 2)
        self.assertEqual(len(row["therapists"]), 3)
        self.assertEqual(sum(1 for t in row["therapists"] if t.get("is_bathing")), 2)

    def test_wheelchair_non_bathing_treatment_forces_zero_and_exposes_bathing_flag(self):
        """
        When a wheelchair patient is paired with a treatment whose master has
        bathing_required='No' (e.g., Lepam), search_therapies/patient_therapies
        must expose bathing_required='No' and allocate/update_therapy must save
        bathing_therapists_count=0.
        """
        non_bathing_therapy = TherapyMaster.objects.create(
            therapy_code="THEB_LEPAM_NB",
            therapy_name="Lepam Test",
            therapy_category="Simple",
            therapy_duration="30 mins",
            bathing_required="No",
            treatment_room_required="Yes",
            cost_of_therapy=600,
            patient_type="IP",
            no_of_senior_therapist=1,
            total_no_of_therapist=1,
            is_active=True,
        )

        client = Client()
        client.force_login(self.admin_user)

        # 1) search_therapies includes bathing_required flag
        search_resp = client.get("/sheduling/therapy-entry/?action=search_therapies&q=Lepam")
        self.assertEqual(search_resp.status_code, 200)
        search_items = search_resp.json()
        lepam_item = next((i for i in search_items if i.get("therapy_code") == non_bathing_therapy.therapy_code), None)
        self.assertIsNotNone(lepam_item)
        self.assertEqual(lepam_item.get("bathing_required"), "No")

        search_bath_resp = client.get(f"/sheduling/therapy-entry/?action=search_therapies&q={self.therapy_1t.therapy_code}")
        self.assertEqual(search_bath_resp.status_code, 200)
        bath_item = next((i for i in search_bath_resp.json() if i.get("therapy_code") == self.therapy_1t.therapy_code), None)
        self.assertIsNotNone(bath_item)
        self.assertEqual(bath_item.get("bathing_required"), "Yes")

        target_d = (date.today() + timedelta(days=8)).isoformat()

        # 2) allocate with is_wheelchair=True + non-bathing therapy forces bathing_therapists_count=0
        alloc_resp = client.post(
            "/sheduling/therapy-entry/?action=allocate",
            data=json.dumps({
                "patient_reg_no": self.disabled_patient.pat_reg_no,
                "patient_name": self.disabled_patient.pat_name,
                "therapy_code": non_bathing_therapy.therapy_code,
                "therapy_name": non_bathing_therapy.therapy_name,
                "slot": "08:30",
                "is_wheelchair": True,
                "bathing_therapists_count": 3,
                "from_date": target_d,
                "to_date": target_d,
                "items_groups": [],
            }),
            content_type="application/json",
        )
        self.assertIn(alloc_resp.status_code, [200, 201], alloc_resp.content.decode("utf-8"))
        alloc_id = alloc_resp.json()["allocation_id"]
        alloc = TherapyAllocation.objects.get(pk=alloc_id)
        self.assertTrue(alloc.is_wheelchair)
        self.assertEqual(alloc.bathing_therapists_count, 0)
        self.assertEqual(Booking.objects.get(allocation=alloc).bathing_therapists_count, 0)

        # patient_therapies includes bathing_required='No'
        pt_resp = client.get(
            f"/sheduling/therapy-entry/?action=patient_therapies&patient_reg_no={self.disabled_patient.pat_reg_no}"
        )
        self.assertEqual(pt_resp.status_code, 200)
        pt_row = next(r for r in pt_resp.json() if r["allocation_id"] == alloc_id)
        self.assertEqual(pt_row.get("bathing_required"), "No")
        self.assertEqual(pt_row.get("bathing_therapists_count"), 0)

        # 3) Switching a bathing allocation to non-bathing resets bathing_therapists_count to 0
        target_d2 = (date.today() + timedelta(days=9)).isoformat()
        alloc_bath_resp = client.post(
            "/sheduling/therapy-entry/?action=allocate",
            data=json.dumps({
                "patient_reg_no": self.disabled_patient.pat_reg_no,
                "patient_name": self.disabled_patient.pat_name,
                "therapy_code": self.therapy_1t.therapy_code,
                "therapy_name": self.therapy_1t.therapy_name,
                "slot": "08:30",
                "is_wheelchair": True,
                "bathing_therapists_count": 3,
                "from_date": target_d2,
                "to_date": target_d2,
                "items_groups": [],
            }),
            content_type="application/json",
        )
        self.assertIn(alloc_bath_resp.status_code, [200, 201], alloc_bath_resp.content.decode("utf-8"))
        bath_alloc_id = alloc_bath_resp.json()["allocation_id"]
        self.assertEqual(TherapyAllocation.objects.get(pk=bath_alloc_id).bathing_therapists_count, 3)

        upd_resp = client.post(
            "/sheduling/therapy-entry/?action=update_therapy",
            data=json.dumps({
                "allocation_id": bath_alloc_id,
                "therapy_code": non_bathing_therapy.therapy_code,
                "therapy_name": non_bathing_therapy.therapy_name,
                "slot": "08:30",
                "is_wheelchair": True,
                "bathing_therapists_count": 3,
                "from_date": target_d2,
                "to_date": target_d2,
            }),
            content_type="application/json",
        )
        self.assertEqual(upd_resp.status_code, 200, upd_resp.content.decode("utf-8"))
        upd_alloc = TherapyAllocation.objects.get(pk=bath_alloc_id)
        self.assertEqual(upd_alloc.bathing_therapists_count, 0)
        self.assertEqual(Booking.objects.get(allocation=upd_alloc).bathing_therapists_count, 0)

        # 4) Verify UI template + JS include the disabling guard
        page_resp = client.get("/sheduling/therapy-entry/")
        self.assertEqual(page_resp.status_code, 200)
        html = page_resp.content.decode("utf-8")
        self.assertIn("bathing-therapists-disabled-note", html)
        self.assertIn("updated_dash_therapy_entry.js?v=", html)

        from django.conf import settings
        js_path = settings.BASE_DIR / "static" / "js" / "updated_dash_therapy_entry.js"
        js_text = js_path.read_text(encoding="utf-8")
        self.assertIn("syncBathingTherapistsField", js_text)
        self.assertIn("getSelectedTherapyRequiresBathing", js_text)


