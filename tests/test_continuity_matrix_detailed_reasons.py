import json
import pytest
from datetime import date, timedelta
from django.test import TestCase, RequestFactory

from Sheduling.matrix_views import continuity_matrix_api, ALL_SUB_REASONS, STATUS_LABELS, CORE_MEANINGS
from Sheduling.models import (
    PatientSnapshot, TherapyAllocation, Booking, BookingAssignment,
    DoctorPatientPreferenceAllowance, PatientPreferredTherapistRoster,
    TherapistPreferenceRequest, SchedulingAuditLog
)
from masters.models import (
    SlotMaster, TherapistGrade, TherapistMaster, TherapyMaster,
    TherapistLeaveMaster, EmergencyLeave, TherapistDeputation,
    TherapistTreatmentOmission, TherapistOnCallLog
)
from Patient.models import TherapistBooking, Repeated_Visitors, Therapist
from authentication.models import PatientProfile


class ContinuityMatrixDetailedReasonsTest(TestCase):
    def setUp(self):
        self.rf = RequestFactory()
        self.grade = TherapistGrade.objects.create(name="Senior Therapist", display_order=1)
        
        # Patient.Therapist records (required for foreign key on BookingAssignment)
        Therapist.objects.create(therapist_code="TH_GREEN", therapist_name="Green Therapist")
        Therapist.objects.create(therapist_code="TH_PURPLE", therapist_name="Purple Therapist")
        Therapist.objects.create(therapist_code="TH_RED", therapist_name="Red Therapist")
        Therapist.objects.create(therapist_code="TH_GRAY", therapist_name="Gray Therapist")
        Therapist.objects.create(therapist_code="TH_BLUE", therapist_name="Blue Therapist")

        # masters.TherapistMaster
        self.t_green = TherapistMaster.objects.create(
            therapist_code="TH_GREEN", therapist_name="Green Therapist",
            therapist_gender="Male", therapist_grade=self.grade, employee_code="EMP001",
            is_bathing_therapist=False, is_active=True
        )
        self.t_purple = TherapistMaster.objects.create(
            therapist_code="TH_PURPLE", therapist_name="Purple Therapist",
            therapist_gender="Male", therapist_grade=self.grade, employee_code="EMP002",
            is_bathing_therapist=False, is_active=True
        )
        self.t_red = TherapistMaster.objects.create(
            therapist_code="TH_RED", therapist_name="Red Therapist",
            therapist_gender="Male", therapist_grade=self.grade, employee_code="EMP003",
            is_bathing_therapist=False, is_active=True
        )
        self.t_gray = TherapistMaster.objects.create(
            therapist_code="TH_GRAY", therapist_name="Gray Therapist",
            therapist_gender="Male", therapist_grade=self.grade, employee_code="EMP004",
            is_bathing_therapist=False, is_active=True
        )
        self.t_blue = TherapistMaster.objects.create(
            therapist_code="TH_BLUE", therapist_name="Blue Therapist",
            therapist_gender="Male", therapist_grade=self.grade, employee_code="EMP005",
            is_bathing_therapist=False, is_active=True
        )

        # Slots & Therapy
        self.slot1 = SlotMaster.objects.create(
            slot_number=1, slot_time="09:00:00", is_active=True
        )
        self.slot2 = SlotMaster.objects.create(
            slot_number=2, slot_time="14:00:00", is_active=True
        )
        self.therapy = TherapyMaster.objects.create(
            therapy_code="THP01", therapy_name="Abhyanga", therapy_category="Medium",
            therapy_duration="45", bathing_required="No", treatment_room_required="No",
            is_active=True
        )

        # Patients
        self.patient_normal = PatientSnapshot.objects.create(
            pat_name="John Normal", pat_reg_no="REG_NORM_01", pat_room_no="101"
        )
        self.patient_vip = PatientSnapshot.objects.create(
            pat_name="VIP Lord", pat_reg_no="999901", pat_room_no="CT-01"
        )
        Repeated_Visitors.objects.create(
            register_number=999901, is_vip=True, total_visits=3
        )

    def test_constants_completeness(self):
        """Verify that ALL 5 status categories have complete labels, meanings, and sub-reasons."""
        expected_statuses = ['green', 'purple', 'red', 'gray', 'blue', 'preferred_reassigned']
        for st in expected_statuses:
            self.assertIn(st, STATUS_LABELS)
            self.assertIn(st, CORE_MEANINGS)
            self.assertIn(st, ALL_SUB_REASONS)
            self.assertGreater(len(ALL_SUB_REASONS[st]), 0)

        # Check Green
        self.assertEqual(STATUS_LABELS['green'], "Continuity Maintained")
        self.assertIn("100%", ALL_SUB_REASONS['green'][1])

        # Check Purple
        self.assertEqual(STATUS_LABELS['purple'], "Conflict / Assigned Elsewhere")
        self.assertTrue(any("Occupied as Primary" in s for s in ALL_SUB_REASONS['purple']))
        self.assertTrue(any("Occupied as Bathing" in s for s in ALL_SUB_REASONS['purple']))
        self.assertTrue(any("Assigned Newly" in s for s in ALL_SUB_REASONS['purple']))
        self.assertTrue(any("Assigned as Substitute" in s for s in ALL_SUB_REASONS['purple']))

        # Check Red
        self.assertEqual(STATUS_LABELS['red'], "Avoidable Break / Unassigned")
        self.assertTrue(any("Algorithm Slot Mismatch" in s for s in ALL_SUB_REASONS['red']))
        self.assertTrue(any("Manual Override" in s for s in ALL_SUB_REASONS['red']))
        self.assertTrue(any("Grade / Workload Cap" in s for s in ALL_SUB_REASONS['red']))

        # Check Gray
        self.assertEqual(STATUS_LABELS['gray'], "Unavailable / On Leave")
        self.assertTrue(any("Weekly Off" in s for s in ALL_SUB_REASONS['gray']))
        self.assertTrue(any("Emergency / Sick Leave" in s for s in ALL_SUB_REASONS['gray']))
        self.assertTrue(any("Deputed / On-Call" in s for s in ALL_SUB_REASONS['gray']))
        self.assertTrue(any("Treatment Omission" in s for s in ALL_SUB_REASONS['gray']))

        # Check Blue
        self.assertEqual(STATUS_LABELS['blue'], "Preference Allocation")
        self.assertTrue(any("Patient / VIP Preference" in s for s in ALL_SUB_REASONS['blue']))
        self.assertTrue(any("Doctor Preference" in s for s in ALL_SUB_REASONS['blue']))
        self.assertTrue(any("Language Match" in s for s in ALL_SUB_REASONS['blue']))

    def test_continuity_maintained_green(self):
        """When the same therapist is retained across sessions, status is green."""
        day1 = date(2026, 11, 1)
        day2 = date(2026, 11, 2)

        alloc = TherapyAllocation.objects.create(
            patient=self.patient_normal, therapy_name="Abhyanga",
            therapy_code="THP01", from_date=day1, to_date=day2, days=2,
            timeslot=self.slot1, status="scheduled"
        )
        b1 = Booking.objects.create(
            allocation=alloc, date=day1, timeslot=self.slot1, status="scheduled"
        )
        BookingAssignment.objects.create(
            booking=b1, therapist_id=self.t_green.therapist_code, status="assigned"
        )
        TherapistBooking.objects.create(
            therapist=self.t_green, visit=alloc, date=day1, time_slot=self.slot1,
            therapy_name="Abhyanga", status="BOOKED"
        )

        b2 = Booking.objects.create(
            allocation=alloc, date=day2, timeslot=self.slot1, status="scheduled"
        )
        BookingAssignment.objects.create(
            booking=b2, therapist_id=self.t_green.therapist_code, status="assigned"
        )
        TherapistBooking.objects.create(
            therapist=self.t_green, visit=alloc, date=day2, time_slot=self.slot1,
            therapy_name="Abhyanga", status="BOOKED"
        )

        req = self.rf.get(f'/sheduling/scheduling/api/continuity-matrix/?from_date={day1.isoformat()}&to_date={day2.isoformat()}')
        view_func = getattr(continuity_matrix_api, '__wrapped__', continuity_matrix_api)
        res = view_func(req)
        self.assertEqual(res.status_code, 200)

        data = json.loads(res.content)
        row = data['rows'][0]
        day2_cell = row['cells'][day2.isoformat()]
        t_info = day2_cell['therapists'][0]

        self.assertEqual(t_info['status'], 'green')
        self.assertEqual(t_info['status_label'], 'Continuity Maintained')
        self.assertEqual(t_info['core_meaning'], 'Correctly assigned to ongoing therapist.')
        self.assertEqual(t_info['sub_reason_code'], 'primary_retained')
        self.assertEqual(t_info['continuity_score'], '100%')

    def test_conflict_assigned_elsewhere_purple(self):
        """When previous therapist is occupied with another patient at this slot, status is purple."""
        day1 = date(2026, 11, 1)
        day2 = date(2026, 11, 2)

        # Patient 1 has t_green on day 1
        alloc1 = TherapyAllocation.objects.create(
            patient=self.patient_normal, therapy_name="Abhyanga",
            therapy_code="THP01", from_date=day1, to_date=day2, days=2,
            timeslot=self.slot1, status="scheduled"
        )
        b1 = Booking.objects.create(
            allocation=alloc1, date=day1, timeslot=self.slot1, status="scheduled"
        )
        BookingAssignment.objects.create(
            booking=b1, therapist_id=self.t_green.therapist_code, status="assigned"
        )
        TherapistBooking.objects.create(
            therapist=self.t_green, visit=alloc1, date=day1, time_slot=self.slot1,
            therapy_name="Abhyanga", status="BOOKED"
        )

        # On day 2, Patient 1 has t_red instead
        b2 = Booking.objects.create(
            allocation=alloc1, date=day2, timeslot=self.slot1, status="scheduled"
        )
        BookingAssignment.objects.create(
            booking=b2, therapist_id=self.t_red.therapist_code, status="assigned"
        )
        TherapistBooking.objects.create(
            therapist=self.t_red, visit=alloc1, date=day2, time_slot=self.slot1,
            therapy_name="Abhyanga", status="BOOKED"
        )

        # Meanwhile, t_green is occupied on day 2 at same slot with Patient 2
        p2 = PatientSnapshot.objects.create(pat_name="Other Patient", pat_reg_no="REG_OTHER_02")
        alloc2 = TherapyAllocation.objects.create(
            patient=p2, therapy_name="Abhyanga", therapy_code="THP01",
            from_date=day1, to_date=day2, days=2, timeslot=self.slot1, status="scheduled"
        )
        b_other = Booking.objects.create(
            allocation=alloc2, date=day2, timeslot=self.slot1, status="scheduled"
        )
        BookingAssignment.objects.create(
            booking=b_other, therapist_id=self.t_green.therapist_code, status="assigned"
        )
        TherapistBooking.objects.create(
            therapist=self.t_green, visit=alloc2, date=day2, time_slot=self.slot1,
            therapy_name="Abhyanga", status="BOOKED"
        )

        req = self.rf.get(f'/sheduling/scheduling/api/continuity-matrix/?from_date={day1.isoformat()}&to_date={day2.isoformat()}')
        view_func = getattr(continuity_matrix_api, '__wrapped__', continuity_matrix_api)
        res = view_func(req)
        self.assertEqual(res.status_code, 200)

        data = json.loads(res.content)
        row1 = [r for r in data['rows'] if r['patient']['name'] == self.patient_normal.pat_name][0]
        day2_cell = row1['cells'][day2.isoformat()]
        t_info = day2_cell['therapists'][0]

        self.assertEqual(t_info['status'], 'purple')
        self.assertEqual(t_info['status_label'], 'Conflict / Assigned Elsewhere')
        self.assertEqual(t_info['core_meaning'], 'Previous therapist is on duty, but occupied with another patient.')
        self.assertIn(t_info['sub_reason_title'], ['Occupied as Primary', 'Assigned Newly', 'Occupied as Bathing', 'Assigned as Substitute'])
        self.assertEqual(t_info['previous_therapist_name'], self.t_green.therapist_name)

    def test_conflict_occupied_as_primary_purple(self):
        """When previous therapist is occupied as primary continuity therapist for another patient."""
        day1 = date(2026, 11, 1)
        day2 = date(2026, 11, 2)

        # Patient 1 has t_green on day 1 at slot 1
        alloc1 = TherapyAllocation.objects.create(
            patient=self.patient_normal, therapy_name="Abhyanga",
            therapy_code="THP01", from_date=day1, to_date=day2, days=2,
            timeslot=self.slot1, status="scheduled"
        )
        b1 = Booking.objects.create(
            allocation=alloc1, date=day1, timeslot=self.slot1, status="scheduled"
        )
        BookingAssignment.objects.create(
            booking=b1, therapist_id=self.t_green.therapist_code, status="assigned"
        )
        TherapistBooking.objects.create(
            therapist=self.t_green, visit=alloc1, date=day1, time_slot=self.slot1,
            therapy_name="Abhyanga", status="BOOKED"
        )

        # On day 2, Patient 1 has t_red instead at slot 1
        b2 = Booking.objects.create(
            allocation=alloc1, date=day2, timeslot=self.slot1, status="scheduled"
        )
        BookingAssignment.objects.create(
            booking=b2, therapist_id=self.t_red.therapist_code, status="assigned"
        )
        TherapistBooking.objects.create(
            therapist=self.t_red, visit=alloc1, date=day2, time_slot=self.slot1,
            therapy_name="Abhyanga", status="BOOKED"
        )

        # Patient 2 had t_green on day 1 at slot 2 (different slot on day 1!), and has t_green on day 2 at slot 1
        p2 = PatientSnapshot.objects.create(pat_name="Other Patient", pat_reg_no="REG_OTHER_02")
        alloc2 = TherapyAllocation.objects.create(
            patient=p2, therapy_name="Abhyanga", therapy_code="THP01",
            from_date=day1, to_date=day2, days=2, timeslot=self.slot1, status="scheduled"
        )
        b_other1 = Booking.objects.create(
            allocation=alloc2, date=day1, timeslot=self.slot2, status="scheduled"
        )
        BookingAssignment.objects.create(
            booking=b_other1, therapist_id=self.t_green.therapist_code, status="assigned"
        )
        TherapistBooking.objects.create(
            therapist=self.t_green, visit=alloc2, date=day1, time_slot=self.slot2,
            therapy_name="Abhyanga", status="BOOKED"
        )

        b_other2 = Booking.objects.create(
            allocation=alloc2, date=day2, timeslot=self.slot1, status="scheduled"
        )
        BookingAssignment.objects.create(
            booking=b_other2, therapist_id=self.t_green.therapist_code, status="assigned"
        )
        TherapistBooking.objects.create(
            therapist=self.t_green, visit=alloc2, date=day2, time_slot=self.slot1,
            therapy_name="Abhyanga", status="BOOKED"
        )

        req = self.rf.get(f'/sheduling/scheduling/api/continuity-matrix/?from_date={day1.isoformat()}&to_date={day2.isoformat()}')
        view_func = getattr(continuity_matrix_api, '__wrapped__', continuity_matrix_api)
        res = view_func(req)
        self.assertEqual(res.status_code, 200)

        data = json.loads(res.content)
        row1 = [r for r in data['rows'] if r['patient']['name'] == self.patient_normal.pat_name][0]
        day2_cell = row1['cells'][day2.isoformat()]
        t_info = day2_cell['therapists'][0]

        self.assertEqual(t_info['status'], 'purple')
        self.assertEqual(t_info['sub_reason_code'], 'occupied_as_primary')
        self.assertEqual(t_info['sub_reason_title'], 'Occupied as Primary')

    def test_unavailable_on_leave_gray(self):
        """When previous therapist is on weekly off / leave, status is gray."""
        day1 = date(2026, 11, 1)
        day2 = date(2026, 11, 2)  # Monday, weekday=0

        # Mark t_green as weekly off on Monday (0)
        TherapistLeaveMaster.objects.create(
            therapist=self.t_green, leave_day=day2.weekday(), leave_day_name="Monday", is_active=True
        )

        alloc = TherapyAllocation.objects.create(
            patient=self.patient_normal, therapy_name="Abhyanga",
            therapy_code="THP01", from_date=day1, to_date=day2, days=2,
            timeslot=self.slot1, status="scheduled"
        )
        b1 = Booking.objects.create(
            allocation=alloc, date=day1, timeslot=self.slot1, status="scheduled"
        )
        BookingAssignment.objects.create(
            booking=b1, therapist_id=self.t_green.therapist_code, status="assigned"
        )
        TherapistBooking.objects.create(
            therapist=self.t_green, visit=alloc, date=day1, time_slot=self.slot1,
            therapy_name="Abhyanga", status="BOOKED"
        )

        # On day 2, replaced with t_red because t_green is on weekly off
        b2 = Booking.objects.create(
            allocation=alloc, date=day2, timeslot=self.slot1, status="scheduled"
        )
        BookingAssignment.objects.create(
            booking=b2, therapist_id=self.t_red.therapist_code, status="assigned"
        )
        TherapistBooking.objects.create(
            therapist=self.t_red, visit=alloc, date=day2, time_slot=self.slot1,
            therapy_name="Abhyanga", status="BOOKED"
        )

        req = self.rf.get(f'/sheduling/scheduling/api/continuity-matrix/?from_date={day1.isoformat()}&to_date={day2.isoformat()}&exclude_leave=false')
        view_func = getattr(continuity_matrix_api, '__wrapped__', continuity_matrix_api)
        res = view_func(req)
        self.assertEqual(res.status_code, 200)

        data = json.loads(res.content)
        row = data['rows'][0]
        day2_cell = row['cells'][day2.isoformat()]
        t_info = day2_cell['therapists'][0]

        self.assertEqual(t_info['status'], 'gray')
        self.assertEqual(t_info['status_label'], 'Unavailable / On Leave')
        self.assertEqual(t_info['core_meaning'], 'Previous therapist is legitimately not in the active pool.')
        self.assertEqual(t_info['sub_reason_code'], 'weekly_off')
        self.assertIn('Weekly Off', t_info['sub_reason_title'])
        self.assertEqual(t_info['previous_therapist_name'], self.t_green.therapist_name)

    def test_preference_allocation_blue(self):
        """When therapist is in an active preferred roster for a VIP/Cottage patient, status is blue."""
        day1 = date(2026, 11, 1)

        PatientPreferredTherapistRoster.objects.create(
            patient_reg_no=self.patient_vip.pat_reg_no,
            patient_name=self.patient_vip.pat_name,
            therapist_codes=[self.t_blue.therapist_code],
            is_active=True,
        )

        alloc = TherapyAllocation.objects.create(
            patient=self.patient_vip, therapy_name="Abhyanga",
            therapy_code="THP01", from_date=day1, to_date=day1, days=1,
            timeslot=self.slot1, status="scheduled"
        )
        b1 = Booking.objects.create(
            allocation=alloc, date=day1, timeslot=self.slot1, status="scheduled"
        )
        BookingAssignment.objects.create(
            booking=b1, therapist_id=self.t_blue.therapist_code, status="assigned"
        )
        TherapistBooking.objects.create(
            therapist=self.t_blue, visit=alloc, date=day1, time_slot=self.slot1,
            therapy_name="Abhyanga", status="BOOKED"
        )

        req = self.rf.get(f'/sheduling/scheduling/api/continuity-matrix/?from_date={day1.isoformat()}&to_date={day1.isoformat()}')
        view_func = getattr(continuity_matrix_api, '__wrapped__', continuity_matrix_api)
        res = view_func(req)
        self.assertEqual(res.status_code, 200)

        data = json.loads(res.content)
        row = data['rows'][0]
        day1_cell = row['cells'][day1.isoformat()]
        t_info = day1_cell['therapists'][0]

        self.assertEqual(t_info['status'], 'blue')
        self.assertEqual(t_info['status_label'], 'Preference Allocation')
        self.assertEqual(t_info['core_meaning'], 'Assigned specifically due to a registered preference.')
        self.assertIn('SCH_REQ_067', t_info['sub_reason_detail'])

    def test_cottage_patient_without_preference_not_marked_preference_allocation(self):
        """A Cottage/VIP patient without an active preferred therapist roster/request must show normal continuity (green), not Preference Allocation."""
        day1 = date(2026, 11, 1)
        day2 = date(2026, 11, 2)

        cottage_patient = PatientSnapshot.objects.create(
            pat_name="PRASANTHI ANAND", pat_reg_no="888801", pat_room_no="CT-3"
        )
        alloc = TherapyAllocation.objects.create(
            patient=cottage_patient, therapy_name="Full body Sudhikalpana Kizhi",
            therapy_code="THP01", from_date=day1, to_date=day2, days=2,
            timeslot=self.slot1, status="scheduled"
        )
        for d in (day1, day2):
            b = Booking.objects.create(
                allocation=alloc, date=d, timeslot=self.slot1, status="scheduled"
            )
            BookingAssignment.objects.create(
                booking=b, therapist_id=self.t_green.therapist_code, status="assigned"
            )
            TherapistBooking.objects.create(
                therapist=self.t_green, visit=alloc, date=d, time_slot=self.slot1,
                therapy_name="Full body Sudhikalpana Kizhi", status="BOOKED"
            )

        req = self.rf.get(f'/sheduling/scheduling/api/continuity-matrix/?from_date={day1.isoformat()}&to_date={day2.isoformat()}')
        view_func = getattr(continuity_matrix_api, '__wrapped__', continuity_matrix_api)
        res = view_func(req)
        self.assertEqual(res.status_code, 200)

        data = json.loads(res.content)
        row = [r for r in data['rows'] if r['patient']['reg_no'] == '888801'][0]
        for d in (day1, day2):
            t_info = row['cells'][d.isoformat()]['therapists'][0]
            self.assertEqual(t_info['status'], 'green')
            self.assertEqual(t_info['status_label'], 'Continuity Maintained')
            self.assertNotEqual(t_info['status'], 'blue')

    def test_normal_patient_replaced_when_therapist_assigned_as_vip_preferred_blue(self):
        """When P1 (VIP with preferred therapist T1) gets T1 on Day 2, normal patient P2 who had T1 on Day 1 shows blue preferred-therapist replacement reason."""
        day1 = date(2026, 11, 1)
        day2 = date(2026, 11, 2)

        # P1 is VIP with Pizhichil and preferred therapist t_blue (T1)
        PatientPreferredTherapistRoster.objects.create(
            patient_reg_no=self.patient_vip.pat_reg_no,
            patient_name=self.patient_vip.pat_name,
            therapist_codes=[self.t_blue.therapist_code],
            is_active=True,
        )

        # P2 (normal patient) had t_blue on Day 1
        alloc_p2 = TherapyAllocation.objects.create(
            patient=self.patient_normal, therapy_name="Abhyanga",
            therapy_code="THP01", from_date=day1, to_date=day2, days=2,
            timeslot=self.slot1, status="scheduled"
        )
        b_p2_d1 = Booking.objects.create(
            allocation=alloc_p2, date=day1, timeslot=self.slot1, status="scheduled"
        )
        BookingAssignment.objects.create(
            booking=b_p2_d1, therapist_id=self.t_blue.therapist_code, status="assigned"
        )
        TherapistBooking.objects.create(
            therapist=self.t_blue, visit=alloc_p2, date=day1, time_slot=self.slot1,
            therapy_name="Abhyanga", status="BOOKED"
        )

        # On Day 2, P1 (VIP) gets t_blue for Pizhichil at slot1
        alloc_p1 = TherapyAllocation.objects.create(
            patient=self.patient_vip, therapy_name="Pizhichil",
            therapy_code="THP_PIZ", from_date=day2, to_date=day2, days=1,
            timeslot=self.slot1, status="scheduled", is_vip=True
        )
        b_p1_d2 = Booking.objects.create(
            allocation=alloc_p1, date=day2, timeslot=self.slot1, status="scheduled", is_vip=True
        )
        BookingAssignment.objects.create(
            booking=b_p1_d2, therapist_id=self.t_blue.therapist_code, status="assigned"
        )
        TherapistBooking.objects.create(
            therapist=self.t_blue, visit=alloc_p1, date=day2, time_slot=self.slot1,
            therapy_name="Pizhichil", status="BOOKED"
        )

        # On Day 2, P2 (normal patient) receives replacement therapist t_red at slot1
        b_p2_d2 = Booking.objects.create(
            allocation=alloc_p2, date=day2, timeslot=self.slot1, status="scheduled"
        )
        BookingAssignment.objects.create(
            booking=b_p2_d2, therapist_id=self.t_red.therapist_code, status="assigned"
        )
        TherapistBooking.objects.create(
            therapist=self.t_red, visit=alloc_p2, date=day2, time_slot=self.slot1,
            therapy_name="Abhyanga", status="BOOKED"
        )

        req = self.rf.get(f'/sheduling/scheduling/api/continuity-matrix/?from_date={day1.isoformat()}&to_date={day2.isoformat()}')
        view_func = getattr(continuity_matrix_api, '__wrapped__', continuity_matrix_api)
        res = view_func(req)
        self.assertEqual(res.status_code, 200)

        data = json.loads(res.content)
        row_p2 = [r for r in data['rows'] if r['patient']['reg_no'] == self.patient_normal.pat_reg_no][0]
        p2_day2_cell = row_p2['cells'][day2.isoformat()]
        t_info = p2_day2_cell['therapists'][0]

        self.assertEqual(t_info['status'], 'preferred_reassigned')
        self.assertEqual(t_info['previous_therapist_name'], self.t_blue.therapist_name)
        self.assertIn('preferred therapist', t_info['sub_reason_detail'].lower())
        self.assertIn(self.patient_vip.pat_name, t_info['sub_reason_detail'])
        self.assertIn(self.t_red.therapist_name, t_info['sub_reason_detail'])
        self.assertEqual(p2_day2_cell.get('change_color'), 'blue')
        self.assertIn('preferred therapist', p2_day2_cell.get('change_reason', '').lower())
        self.assertIn(self.patient_vip.pat_name, p2_day2_cell.get('change_reason', ''))

        # P1 still retains Preference Allocation ('blue')
        row_p1 = [r for r in data['rows'] if r['patient']['reg_no'] == self.patient_vip.pat_reg_no][0]
        p1_day2_t = row_p1['cells'][day2.isoformat()]['therapists'][0]
        self.assertEqual(p1_day2_t['status'], 'blue')

    def test_vip_preemption_audit_log_uses_blue_preferred_reason(self):
        """When VIP preemption displacement is logged in SchedulingAuditLog, P2's continuity break uses blue preferred_reassigned status."""
        day1 = date(2026, 11, 1)
        day2 = date(2026, 11, 2)

        alloc_p2 = TherapyAllocation.objects.create(
            patient=self.patient_normal, therapy_name="Abhyanga",
            therapy_code="THP01", from_date=day1, to_date=day2, days=2,
            timeslot=self.slot1, status="scheduled"
        )
        b_p2_d1 = Booking.objects.create(
            allocation=alloc_p2, date=day1, timeslot=self.slot1, status="scheduled"
        )
        BookingAssignment.objects.create(
            booking=b_p2_d1, therapist_id=self.t_blue.therapist_code, status="assigned"
        )
        TherapistBooking.objects.create(
            therapist=self.t_blue, visit=alloc_p2, date=day1, time_slot=self.slot1,
            therapy_name="Abhyanga", status="BOOKED"
        )

        b_p2_d2 = Booking.objects.create(
            allocation=alloc_p2, date=day2, timeslot=self.slot1, status="scheduled"
        )
        BookingAssignment.objects.create(
            booking=b_p2_d2, therapist_id=self.t_red.therapist_code, status="assigned"
        )
        TherapistBooking.objects.create(
            therapist=self.t_red, visit=alloc_p2, date=day2, time_slot=self.slot1,
            therapy_name="Abhyanga", status="BOOKED"
        )

        SchedulingAuditLog.objects.create(
            booking=b_p2_d2,
            allocation=alloc_p2,
            change_type='allocation_change',
            patient_name=self.patient_normal.pat_name,
            patient_reg_no=self.patient_normal.pat_reg_no,
            therapy_name="Abhyanga",
            therapy_code="THP01",
            schedule_date=day2,
            time_slot_label="09:00 AM",
            replaced_therapist_code=self.t_blue.therapist_code,
            replaced_therapist_name=self.t_blue.therapist_name,
            replacement_therapist_code=self.t_red.therapist_code,
            replacement_therapist_name=self.t_red.therapist_name,
            before_state={
                'vip_preemption': True,
                'auto_rescheduled': False,
                'vip_patient_name': self.patient_vip.pat_name,
                'vip_patient_reg_no': self.patient_vip.pat_reg_no,
                'old_slot_id': self.slot1.id,
                'old_slot_label': '09:00 AM',
            },
            after_state={'vip_preemption': True},
            reason="VIP preferred therapist preemption",
        )

        req = self.rf.get(f'/sheduling/scheduling/api/continuity-matrix/?from_date={day1.isoformat()}&to_date={day2.isoformat()}')
        view_func = getattr(continuity_matrix_api, '__wrapped__', continuity_matrix_api)
        res = view_func(req)
        self.assertEqual(res.status_code, 200)

        data = json.loads(res.content)
        row_p2 = [r for r in data['rows'] if r['patient']['reg_no'] == self.patient_normal.pat_reg_no][0]
        p2_day2_cell = row_p2['cells'][day2.isoformat()]
        t_info = p2_day2_cell['therapists'][0]

        self.assertEqual(t_info['status'], 'preferred_reassigned')
        self.assertEqual(p2_day2_cell.get('change_color'), 'blue')
        self.assertIn('preferred therapist', t_info['sub_reason_detail'].lower())
        self.assertIn(self.t_red.therapist_name, t_info['sub_reason_detail'])

    def test_continuity_checks_first_day_not_previous_day(self):
        """
        Substitute assigned on Day 2 and retained on Day 3 must NOT become green/100%
        on Day 3 (compared strictly against Day 1 first-day therapist), and when the
        first-day therapist returns on Day 4 (after Day 3 substitute), Day 4 IS green/100%.
        Also querying a later window (from_date=day3 to day4) compares against Day 1,
        not Day 2 (the previous day before from_date).
        """
        day1 = date(2026, 11, 1)
        day2 = date(2026, 11, 2)
        day3 = date(2026, 11, 3)
        day4 = date(2026, 11, 4)

        alloc = TherapyAllocation.objects.create(
            patient=self.patient_normal,
            therapy_name="Abhyanga",
            therapy_code="THP01",
            from_date=day1,
            to_date=day4,
            days=4,
            timeslot=self.slot1,
            status="scheduled",
        )

        # Day 1 (first day): t_green
        # Day 2 & Day 3: substitute t_red
        # Day 4: first-day therapist t_green returns
        day_therapists = [
            (day1, self.t_green),
            (day2, self.t_red),
            (day3, self.t_red),
            (day4, self.t_green),
        ]
        for d, th in day_therapists:
            bk = Booking.objects.create(
                allocation=alloc, date=d, timeslot=self.slot1, status="scheduled"
            )
            BookingAssignment.objects.create(
                booking=bk, therapist_id=th.therapist_code, status="assigned"
            )
            TherapistBooking.objects.create(
                therapist=th,
                visit=alloc,
                date=d,
                time_slot=self.slot1,
                therapy_name="Abhyanga",
                status="BOOKED",
            )

        view_func = getattr(continuity_matrix_api, '__wrapped__', continuity_matrix_api)

        # Full 4-day window: Day 3 substitute (matching Day 2 only) must NOT be green/100%;
        # Day 4 returning first-day therapist MUST be green/100%.
        req_full = self.rf.get(
            f'/sheduling/scheduling/api/continuity-matrix/?from_date={day1.isoformat()}&to_date={day4.isoformat()}'
        )
        res_full = view_func(req_full)
        self.assertEqual(res_full.status_code, 200)
        row_full = json.loads(res_full.content)['rows'][0]

        day3_t = row_full['cells'][day3.isoformat()]['therapists'][0]
        self.assertNotEqual(day3_t['status'], 'green')
        self.assertEqual(day3_t['continuity_score'], '0%')

        day4_t = row_full['cells'][day4.isoformat()]['therapists'][0]
        self.assertEqual(day4_t['status'], 'green')
        self.assertEqual(day4_t['continuity_score'], '100%')

        # Sub-range starting on Day 3: baseline must still come from Day 1 (t_green),
        # NOT Day 2 (t_red, the previous day).
        req_sub = self.rf.get(
            f'/sheduling/scheduling/api/continuity-matrix/?from_date={day3.isoformat()}&to_date={day4.isoformat()}'
        )
        res_sub = view_func(req_sub)
        self.assertEqual(res_sub.status_code, 200)
        row_sub = json.loads(res_sub.content)['rows'][0]

        sub_day3_t = row_sub['cells'][day3.isoformat()]['therapists'][0]
        self.assertNotEqual(sub_day3_t['status'], 'green')
        self.assertEqual(sub_day3_t['continuity_score'], '0%')

        sub_day4_t = row_sub['cells'][day4.isoformat()]['therapists'][0]
        self.assertEqual(sub_day4_t['status'], 'green')
        self.assertEqual(sub_day4_t['continuity_score'], '100%')

    def test_conflict_occupied_as_primary_when_prior_session_before_from_date(self):
        """
        When querying a date range starting AFTER day1 (e.g., from_date=day2),
        if the previous therapist is with another patient whom they already treated
        before from_date, status must be 'occupied_as_primary' (NOT 'assigned_newly').
        """
        day1 = date(2026, 11, 1)
        day2 = date(2026, 11, 2)

        # Patient 1 had t_green on day1 at slot1
        alloc1 = TherapyAllocation.objects.create(
            patient=self.patient_normal, therapy_name="Abhyanga",
            therapy_code="THP01", from_date=day1, to_date=day2, days=2,
            timeslot=self.slot1, status="scheduled"
        )
        b1 = Booking.objects.create(
            allocation=alloc1, date=day1, timeslot=self.slot1, status="scheduled"
        )
        BookingAssignment.objects.create(
            booking=b1, therapist_id=self.t_green.therapist_code, status="assigned"
        )
        TherapistBooking.objects.create(
            therapist=self.t_green, visit=alloc1, date=day1, time_slot=self.slot1,
            therapy_name="Abhyanga", status="BOOKED"
        )

        # On day2, Patient 1 has t_red instead at slot1
        b2 = Booking.objects.create(
            allocation=alloc1, date=day2, timeslot=self.slot1, status="scheduled"
        )
        BookingAssignment.objects.create(
            booking=b2, therapist_id=self.t_red.therapist_code, status="assigned"
        )
        TherapistBooking.objects.create(
            therapist=self.t_red, visit=alloc1, date=day2, time_slot=self.slot1,
            therapy_name="Abhyanga", status="BOOKED"
        )

        # Patient 2 ALREADY had t_green on day1 (before from_date=day2), and continues with t_green on day2
        p2 = PatientSnapshot.objects.create(pat_name="Existing Other Patient", pat_reg_no="REG_EXIST_02")
        alloc2 = TherapyAllocation.objects.create(
            patient=p2, therapy_name="Abhyanga", therapy_code="THP01",
            from_date=day1, to_date=day2, days=2, timeslot=self.slot1, status="scheduled"
        )
        b_other1 = Booking.objects.create(
            allocation=alloc2, date=day1, timeslot=self.slot2, status="scheduled"
        )
        BookingAssignment.objects.create(
            booking=b_other1, therapist_id=self.t_green.therapist_code, status="assigned"
        )
        TherapistBooking.objects.create(
            therapist=self.t_green, visit=alloc2, date=day1, time_slot=self.slot2,
            therapy_name="Abhyanga", status="BOOKED"
        )

        b_other2 = Booking.objects.create(
            allocation=alloc2, date=day2, timeslot=self.slot1, status="scheduled"
        )
        BookingAssignment.objects.create(
            booking=b_other2, therapist_id=self.t_green.therapist_code, status="assigned"
        )
        TherapistBooking.objects.create(
            therapist=self.t_green, visit=alloc2, date=day2, time_slot=self.slot1,
            therapy_name="Abhyanga", status="BOOKED"
        )

        # Query ONLY day2 (day1 is outside from_date..to_date)
        req = self.rf.get(f'/sheduling/scheduling/api/continuity-matrix/?from_date={day2.isoformat()}&to_date={day2.isoformat()}')
        view_func = getattr(continuity_matrix_api, '__wrapped__', continuity_matrix_api)
        res = view_func(req)
        self.assertEqual(res.status_code, 200)

        data = json.loads(res.content)
        row1 = [r for r in data['rows'] if r['patient']['name'] == self.patient_normal.pat_name][0]
        day2_cell = row1['cells'][day2.isoformat()]
        t_info = day2_cell['therapists'][0]

        self.assertEqual(t_info['status'], 'purple')
        self.assertEqual(t_info['sub_reason_code'], 'occupied_as_primary')
        self.assertEqual(t_info['sub_reason_title'], 'Occupied as Primary')
