"""
Regression Test: Therapist Treatment Omission (Special Request & HR/Admin Approvals)

Specifications:
1. Therapists may omit particular treatments on special request.
2. In Therapist Master edit, user selects treatments to omit with a reason, submitted for approval (pending).
3. HR and Admin (GM) can approve or reject treatment omissions.
4. Once approved, the therapist must NOT be scheduled with those treatments in the scheduling list.
5. The therapist remains fully eligible for all other treatments they have not omitted.
6. If the request is pending or rejected, the therapist is NOT omitted from scheduling.
"""
import pytest
from datetime import date, time
from django.test import TestCase, RequestFactory
from django.utils import timezone

from masters.models import (
    SlotMaster, TherapistGrade, TherapistMaster, TherapyMaster,
    TherapistTreatmentOmission,
    is_therapist_omitted_for_treatment,
    get_omitted_therapist_ids_for_treatment,
    get_omitted_therapist_codes_for_treatment,
    can_approve_treatment_omission,
    TherapistOmissionRequestGroup, group_omissions_by_request
)
from authentication.models import CustomUser, Module, Role
from final_allocation import allocate_therapists, create_therapist_booking_safe
import reshedule
from Sheduling.availability_views import get_available_therapists_api
from masters.views import (
    approve_therapist_treatment_omission_api,
    reject_therapist_treatment_omission_api,
    approve_therapist_treatment_omission_batch_api,
    reject_therapist_treatment_omission_batch_api,
    delete_therapist_treatment_omission_batch_api,
    therapist_treatment_omission_approvals_view
)


@pytest.mark.django_db
class TestTherapistTreatmentOmission(TestCase):
    def setUp(self):
        self.factory = RequestFactory()
        self.target_date = date(2099, 10, 15)

        # Slot
        self.slot = SlotMaster.objects.create(
            slot_number=1,
            slot_time=time(8, 30),
            is_active=True
        )

        # Grade
        self.senior_grade = TherapistGrade.objects.create(
            name="Senior Therapist",
            display_order=2,
            is_active=True
        )

        # Therapists
        self.therapist_1 = TherapistMaster.objects.create(
            therapist_code="TH_OMIT_01",
            therapist_name="Therapist One",
            therapist_gender="Male",
            therapist_grade=self.senior_grade,
            employee_code="EMP_OMIT_01",
            is_active=True
        )
        self.therapist_2 = TherapistMaster.objects.create(
            therapist_code="TH_NORM_02",
            therapist_name="Therapist Two",
            therapist_gender="Male",
            therapist_grade=self.senior_grade,
            employee_code="EMP_NORM_02",
            is_active=True
        )

        # Therapies
        self.therapy_a = TherapyMaster.objects.create(
            therapy_code="TH_A",
            therapy_name="Abhyanga",
            therapy_category="Medium",
            therapy_duration="45",
            bathing_required="No",
            treatment_room_required="Yes",
            no_of_senior_therapist=1,
            total_no_of_therapist=1,
            patient_type="IP",
            is_active=True
        )
        self.therapy_b = TherapyMaster.objects.create(
            therapy_code="TH_B",
            therapy_name="Shirodhara",
            therapy_category="Medium",
            therapy_duration="45",
            bathing_required="No",
            treatment_room_required="Yes",
            no_of_senior_therapist=1,
            total_no_of_therapist=1,
            patient_type="IP",
            is_active=True
        )

        # Users for permissions
        th_master_mod, _ = Module.objects.get_or_create(
            name="therapist_master_manage",
            defaults={
                "display_name": "Therapist Master",
                "url_name": "therapist_master_manage",
                "url_path": "/Masters/therapists/",
                "is_active": True,
            },
        )
        admin_role, _ = Role.objects.get_or_create(
            name="admin",
            defaults={"display_name": "Admin", "is_active": True},
        )
        admin_role.modules.add(th_master_mod)

        self.admin_user = CustomUser.objects.create_user(
            username="admin_gm",
            email="admin@hospital.com",
            password="password123",
            role="admin"
        )
        self.hr_user = CustomUser.objects.create_user(
            username="hr_officer",
            email="hr@hospital.com",
            password="password123",
            role="hr"
        )
        self.therapist_user = CustomUser.objects.create_user(
            username="regular_th",
            email="th@hospital.com",
            password="password123",
            role="therapist"
        )

    def test_permission_helper(self):
        """HR and Admin can approve treatment omissions, regular users cannot"""
        self.assertTrue(can_approve_treatment_omission(self.admin_user))
        self.assertTrue(can_approve_treatment_omission(self.hr_user))
        self.assertFalse(can_approve_treatment_omission(self.therapist_user))

    def test_omission_model_and_helper_functions(self):
        """Verify is_therapist_omitted_for_treatment behaves accurately across statuses"""
        # Create pending omission for therapy A
        omission = TherapistTreatmentOmission.objects.create(
            therapist=self.therapist_1,
            treatment=self.therapy_a,
            reason="Allergy to specific herbal oils used in Abhyanga",
            status="pending",
            requested_by=self.therapist_user
        )

        # While pending, should NOT be considered omitted for scheduling
        self.assertFalse(is_therapist_omitted_for_treatment(self.therapist_1, self.therapy_a))
        self.assertFalse(is_therapist_omitted_for_treatment(self.therapist_1, "Abhyanga"))
        self.assertFalse(is_therapist_omitted_for_treatment(self.therapist_1, "TH_A"))
        self.assertEqual(len(get_omitted_therapist_ids_for_treatment(self.therapy_a)), 0)

        # Approve omission
        omission.status = "approved"
        omission.approved_by = self.admin_user
        omission.approved_at = timezone.now()
        omission.save()

        # Now therapist_1 IS omitted for therapy A
        self.assertTrue(is_therapist_omitted_for_treatment(self.therapist_1, self.therapy_a))
        self.assertTrue(is_therapist_omitted_for_treatment(self.therapist_1, "Abhyanga"))
        self.assertTrue(is_therapist_omitted_for_treatment(self.therapist_1, "TH_A"))
        self.assertIn(self.therapist_1.pk, get_omitted_therapist_ids_for_treatment(self.therapy_a))
        self.assertIn(self.therapist_1.therapist_code, get_omitted_therapist_codes_for_treatment("Abhyanga"))

        # But therapist_1 is NOT omitted for therapy B
        self.assertFalse(is_therapist_omitted_for_treatment(self.therapist_1, self.therapy_b))
        self.assertFalse(is_therapist_omitted_for_treatment(self.therapist_1, "Shirodhara"))
        self.assertFalse(is_therapist_omitted_for_treatment(self.therapist_1, "TH_B"))

        # And therapist_2 is NOT omitted for therapy A or B
        self.assertFalse(is_therapist_omitted_for_treatment(self.therapist_2, self.therapy_a))
        self.assertFalse(is_therapist_omitted_for_treatment(self.therapist_2, self.therapy_b))

        # If rejected, should NOT be considered omitted
        omission.status = "rejected"
        omission.save()
        self.assertFalse(is_therapist_omitted_for_treatment(self.therapist_1, self.therapy_a))

    def test_final_allocation_excludes_therapist_for_omitted_treatment(self):
        """Therapist with approved omission is excluded when allocating that treatment, but included for others"""
        # Approve omission for therapist_1 on Therapy A
        TherapistTreatmentOmission.objects.create(
            therapist=self.therapist_1,
            treatment=self.therapy_a,
            reason="Medical condition",
            status="approved",
            approved_by=self.admin_user
        )

        req_a = {
            "senior": 1,
            "therapy_name": "Abhyanga",
            "therapy_code": "TH_A"
        }

        # Allocation for Therapy A: therapist_1 must be omitted, therapist_2 should be picked
        allocated_for_a = allocate_therapists(
            date=self.target_date,
            time_slot=self.slot,
            therapy_requirements=req_a,
            patient_gender="Male"
        )
        self.assertIn(self.therapist_2, allocated_for_a)
        self.assertNotIn(self.therapist_1, allocated_for_a)

        # Allocation for Therapy B: therapist_1 is NOT omitted, both are eligible
        req_b = {
            "senior": 1,
            "therapy_name": "Shirodhara",
            "therapy_code": "TH_B"
        }
        # Explicitly pass therapist_1 in last_therapists for continuity test
        allocated_for_b = allocate_therapists(
            date=self.target_date,
            time_slot=self.slot,
            therapy_requirements=req_b,
            last_therapists=[self.therapist_1.therapist_code],
            patient_gender="Male"
        )
        self.assertIn(self.therapist_1, allocated_for_b)

    def test_reschedule_excludes_therapist_for_omitted_treatment(self):
        """reshedule.py allocate_therapists respects treatment omissions"""
        TherapistTreatmentOmission.objects.create(
            therapist=self.therapist_1,
            treatment=self.therapy_a,
            reason="Shoulder injury",
            status="approved",
            approved_by=self.hr_user
        )

        req_a = {
            "senior": 1,
            "therapy_name": "Abhyanga",
            "therapy_code": "TH_A"
        }

        allocated = reshedule.allocate_therapists(
            date=self.target_date,
            time_slot=self.slot,
            therapy_requirements=req_a,
            patient_gender="Male"
        )
        self.assertIn(self.therapist_2, allocated)
        self.assertNotIn(self.therapist_1, allocated)

    def test_create_therapist_booking_safe_barrier(self):
        """create_therapist_booking_safe strictly prevents booking omitted therapist"""
        TherapistTreatmentOmission.objects.create(
            therapist=self.therapist_1,
            treatment=self.therapy_a,
            reason="Special Request Approved",
            status="approved",
            approved_by=self.admin_user
        )

        # Attempt to book therapist_1 for Abhyanga -> should fail (return None, False)
        tb, created = create_therapist_booking_safe(
            therapist=self.therapist_1,
            date=self.target_date,
            time_slot=self.slot,
            therapy_name="Abhyanga",
            patient_id=101,
            visit=None
        )
        self.assertIsNone(tb)
        self.assertFalse(created)

        # Attempt to book therapist_1 for Shirodhara -> should succeed
        tb2, created2 = create_therapist_booking_safe(
            therapist=self.therapist_1,
            date=self.target_date,
            time_slot=self.slot,
            therapy_name="Shirodhara",
            patient_id=101,
            visit=None
        )
        self.assertIsNotNone(tb2)
        self.assertTrue(created2)

    def test_availability_api_excludes_omitted_therapist_when_treatment_specified(self):
        """get_available_therapists_api excludes therapist only when treatment is specified and approved"""
        TherapistTreatmentOmission.objects.create(
            therapist=self.therapist_1,
            treatment=self.therapy_a,
            reason="Exclusion request",
            status="approved",
            approved_by=self.admin_user
        )

        # Query for Abhyanga
        request_a = self.factory.get('/sheduling/api/available-therapists/', {
            'date': self.target_date.isoformat(),
            'treatment': 'Abhyanga'
        })
        request_a.user = self.admin_user
        response_a = get_available_therapists_api(request_a)
        data_a = response_a.content.decode('utf-8')
        self.assertNotIn(self.therapist_1.therapist_code, data_a)
        self.assertIn(self.therapist_2.therapist_code, data_a)

        # Query for Shirodhara -> therapist_1 IS available
        request_b = self.factory.get('/sheduling/api/available-therapists/', {
            'date': self.target_date.isoformat(),
            'treatment': 'Shirodhara'
        })
        request_b.user = self.admin_user
        response_b = get_available_therapists_api(request_b)
        data_b = response_b.content.decode('utf-8')
        self.assertIn(self.therapist_1.therapist_code, data_b)
        self.assertIn(self.therapist_2.therapist_code, data_b)

    def test_approval_api_endpoints(self):
        """Admin/HR can approve/reject omission requests via API"""
        omission = TherapistTreatmentOmission.objects.create(
            therapist=self.therapist_1,
            treatment=self.therapy_a,
            reason="Request for exemption",
            status="pending",
            requested_by=self.therapist_user
        )

        # Non-HR/Admin attempt -> 403 Forbidden
        req_unauth = self.factory.post(
            f'/masters/api/therapist-treatment-omissions/{omission.pk}/approve/',
            content_type='application/json'
        )
        req_unauth.user = self.therapist_user
        resp_unauth = approve_therapist_treatment_omission_api(req_unauth, omission.pk)
        self.assertEqual(resp_unauth.status_code, 403)

        # Admin approval -> 200 OK
        req_admin = self.factory.post(
            f'/masters/api/therapist-treatment-omissions/{omission.pk}/approve/',
            data='{"remarks": "Approved by GM"}',
            content_type='application/json'
        )
        req_admin.user = self.admin_user
        resp_admin = approve_therapist_treatment_omission_api(req_admin, omission.pk)
        self.assertEqual(resp_admin.status_code, 200)

        omission.refresh_from_db()
        self.assertEqual(omission.status, 'approved')
        self.assertEqual(omission.approved_by, self.admin_user)
        self.assertEqual(omission.approval_remarks, 'Approved by GM')

        # Admin rejection
        req_reject = self.factory.post(
            f'/masters/api/therapist-treatment-omissions/{omission.pk}/reject/',
            data='{"remarks": "No longer needed"}',
            content_type='application/json'
        )
        req_reject.user = self.admin_user
        resp_reject = reject_therapist_treatment_omission_api(req_reject, omission.pk)
        self.assertEqual(resp_reject.status_code, 200)

        omission.refresh_from_db()
        self.assertEqual(omission.status, 'rejected')

    def test_therapist_update_view_submits_multiple_omissions(self):
        """Therapist update form renders quick action buttons and submits multiple omissions"""
        from django.urls import reverse
        self.client.force_login(self.admin_user)
        url = reverse('therapist_master_update', args=[self.therapist_1.pk])

        # GET form
        resp_get = self.client.get(url)
        self.assertEqual(resp_get.status_code, 200)
        content = resp_get.content.decode('utf-8')
        self.assertIn("Select All Hard", content)
        self.assertIn("Select All Medium", content)
        self.assertIn("Select All Easy", content)
        self.assertIn("Clear All", content)
        self.assertIn("treatment-checkbox", content)

        # POST multiple omit_treatment_ids
        post_data = {
            'therapist_name': self.therapist_1.therapist_name,
            'therapist_grade': self.senior_grade.pk,
            'employee_code': self.therapist_1.employee_code,
            'therapist_gender': 'Male',
            'is_active': 'on',
            'omit_treatment_ids': [self.therapy_a.pk, self.therapy_b.pk],
            'omit_reason': 'Request to omit hard and medium treatments due to arm strain'
        }
        resp_post = self.client.post(url, post_data)
        # Should redirect to manage page on success
        self.assertEqual(resp_post.status_code, 302)

        # Verify pending omissions created
        omissions = TherapistTreatmentOmission.objects.filter(
            therapist=self.therapist_1,
            status='pending'
        )
        self.assertEqual(omissions.count(), 2)
        treatment_ids = set(omissions.values_list('treatment_id', flat=True))
        self.assertIn(self.therapy_a.pk, treatment_ids)
        self.assertIn(self.therapy_b.pk, treatment_ids)
        self.assertEqual(
            omissions.first().reason,
            'Request to omit hard and medium treatments due to arm strain'
        )

    def test_batch_request_creation_and_batch_approval(self):
        """All treatments submitted in a single request share a batch_id and can be approved in one action"""
        from django.urls import reverse
        self.client.force_login(self.admin_user)
        url = reverse('therapist_master_update', args=[self.therapist_1.pk])

        post_data = {
            'therapist_name': self.therapist_1.therapist_name,
            'therapist_grade': self.senior_grade.pk,
            'employee_code': self.therapist_1.employee_code,
            'therapist_gender': 'Male',
            'is_active': 'on',
            'omit_treatment_ids': [self.therapy_a.pk, self.therapy_b.pk],
            'omit_reason': 'Combined batch omission request'
        }
        resp = self.client.post(url, post_data)
        self.assertEqual(resp.status_code, 302)

        omissions = TherapistTreatmentOmission.objects.filter(
            therapist=self.therapist_1,
            status='pending'
        )
        self.assertEqual(omissions.count(), 2)
        batch_id = omissions.first().batch_id
        self.assertTrue(bool(batch_id))
        self.assertTrue(batch_id.startswith('TOR-'))
        # Both omissions must share the exact same batch_id
        self.assertEqual(omissions[0].batch_id, omissions[1].batch_id)

        # Test grouping helper
        grouped = group_omissions_by_request(omissions)
        self.assertEqual(len(grouped), 1)
        req = grouped[0]
        self.assertEqual(req.total_count, 2)
        self.assertEqual(req.medium_count, 2)
        self.assertEqual(req.batch_id, batch_id)

        # Before approval, therapist is not omitted
        self.assertFalse(is_therapist_omitted_for_treatment(self.therapist_1, self.therapy_a))
        self.assertFalse(is_therapist_omitted_for_treatment(self.therapist_1, self.therapy_b))

        # Admin approves the whole batch in one single API call
        req_admin = self.factory.post(
            f'/masters/therapists/treatment-omissions/batch/{batch_id}/approve/',
            data='{"remarks": "Batch approved by Admin"}',
            content_type='application/json'
        )
        req_admin.user = self.admin_user
        resp_admin = approve_therapist_treatment_omission_batch_api(req_admin, batch_id)
        self.assertEqual(resp_admin.status_code, 200)

        # Verify all omissions in the batch are now approved
        omissions_after = TherapistTreatmentOmission.objects.filter(batch_id=batch_id)
        self.assertEqual(omissions_after.count(), 2)
        for om in omissions_after:
            self.assertEqual(om.status, 'approved')
            self.assertEqual(om.approved_by, self.admin_user)
            self.assertEqual(om.approval_remarks, 'Batch approved by Admin')

        # Now therapist_1 IS omitted for BOTH treatments
        self.assertTrue(is_therapist_omitted_for_treatment(self.therapist_1, self.therapy_a))
        self.assertTrue(is_therapist_omitted_for_treatment(self.therapist_1, self.therapy_b))

    def test_batch_request_rejection(self):
        """Admin/HR can reject an entire batch of treatments in one single action"""
        batch_id = "TOR-TEST-REJECT-001"
        TherapistTreatmentOmission.objects.create(
            therapist=self.therapist_1,
            treatment=self.therapy_a,
            reason="Exemption test",
            status="pending",
            batch_id=batch_id,
            requested_by=self.therapist_user
        )
        TherapistTreatmentOmission.objects.create(
            therapist=self.therapist_1,
            treatment=self.therapy_b,
            reason="Exemption test",
            status="pending",
            batch_id=batch_id,
            requested_by=self.therapist_user
        )

        req_reject = self.factory.post(
            f'/masters/therapists/treatment-omissions/batch/{batch_id}/reject/',
            data='{"remarks": "Not approved"}',
            content_type='application/json'
        )
        req_reject.user = self.hr_user
        resp_reject = reject_therapist_treatment_omission_batch_api(req_reject, batch_id)
        self.assertEqual(resp_reject.status_code, 200)

        omissions = TherapistTreatmentOmission.objects.filter(batch_id=batch_id)
        self.assertEqual(omissions.count(), 2)
        for om in omissions:
            self.assertEqual(om.status, 'rejected')
            self.assertEqual(om.approved_by, self.hr_user)

        self.assertFalse(is_therapist_omitted_for_treatment(self.therapist_1, self.therapy_a))
        self.assertFalse(is_therapist_omitted_for_treatment(self.therapist_1, self.therapy_b))

    def test_batch_request_delete_cancellation(self):
        """Cancelling a batch request deletes all associated omission records"""
        batch_id = "TOR-TEST-DELETE-001"
        TherapistTreatmentOmission.objects.create(
            therapist=self.therapist_1,
            treatment=self.therapy_a,
            reason="Delete test",
            status="pending",
            batch_id=batch_id
        )
        TherapistTreatmentOmission.objects.create(
            therapist=self.therapist_1,
            treatment=self.therapy_b,
            reason="Delete test",
            status="pending",
            batch_id=batch_id
        )

        req_del = self.factory.post(
            f'/masters/therapists/treatment-omissions/batch/{batch_id}/delete/',
            content_type='application/json'
        )
        req_del.user = self.admin_user
        resp_del = delete_therapist_treatment_omission_batch_api(req_del, batch_id)
        self.assertEqual(resp_del.status_code, 200)

        self.assertEqual(TherapistTreatmentOmission.objects.filter(batch_id=batch_id).count(), 0)

    def test_approvals_view_shows_single_request_for_multiple_treatments(self):
        """Dashboard groups all treatments into a single request row and displays total treatments"""
        batch_id = "TOR-TEST-DASHBOARD-001"
        TherapistTreatmentOmission.objects.create(
            therapist=self.therapist_1,
            treatment=self.therapy_a,
            reason="Special arm injury",
            status="pending",
            batch_id=batch_id,
            requested_by=self.admin_user
        )
        TherapistTreatmentOmission.objects.create(
            therapist=self.therapist_1,
            treatment=self.therapy_b,
            reason="Special arm injury",
            status="pending",
            batch_id=batch_id,
            requested_by=self.admin_user
        )

        self.client.force_login(self.admin_user)
        from django.urls import reverse
        resp = self.client.get(reverse('therapist_treatment_omission_approvals'))
        self.assertEqual(resp.status_code, 200)
        content = resp.content.decode('utf-8')

        # Context has 1 request and 2 treatments
        self.assertEqual(resp.context['pending_requests_count'], 1)
        self.assertEqual(resp.context['pending_treatments_count'], 2)
        self.assertEqual(len(resp.context['pending_requests']), 1)

        # Template displays the therapist and 2 Treatments badge
        self.assertIn("Therapist One", content)
        self.assertIn("2 Treatments", content)
        self.assertIn("Approve Request", content)
        self.assertIn("Reject Request", content)
        self.assertIn(batch_id, content)

    def test_is_therapist_omitted_with_patient_therapist_model(self):
        """Passing Patient.models.Therapist (with string pk) does not crash and correctly returns True"""
        from Patient.models import Therapist as PatientTherapist
        TherapistTreatmentOmission.objects.create(
            therapist=self.therapist_1,
            treatment=self.therapy_a,
            status='approved',
            is_active=True
        )
        pt = PatientTherapist.objects.create(
            therapist_code=self.therapist_1.therapist_code,
            therapist_name=self.therapist_1.therapist_name,
            therapist_grade=self.therapist_1.therapist_grade.name,
            is_bathing_therapist=False
        )
        # Must not raise ValueError: Field 'id' expected a number but got 'TH_OMIT_01'
        self.assertTrue(is_therapist_omitted_for_treatment(pt, self.therapy_a))
        self.assertTrue(is_therapist_omitted_for_treatment(pt, self.therapy_a.therapy_code))
        self.assertTrue(is_therapist_omitted_for_treatment(pt, self.therapy_a.therapy_name))
        self.assertFalse(is_therapist_omitted_for_treatment(pt, self.therapy_b))

    def test_omitted_helpers_with_therapy_allocation(self):
        """Passing TherapyAllocation object to omission query helpers correctly resolves omitted IDs and codes"""
        from Sheduling.models import TherapyAllocation, PatientSnapshot
        TherapistTreatmentOmission.objects.create(
            therapist=self.therapist_1,
            treatment=self.therapy_a,
            status='approved',
            is_active=True
        )
        patient_snap = PatientSnapshot.objects.create(
            pat_reg_no="PAT_TEST_OMIT_01",
            pat_name="Test Omit Patient",
            pat_sex="Male",
            pat_age=30
        )
        alloc = TherapyAllocation.objects.create(
            patient=patient_snap,
            therapy_code=self.therapy_a.therapy_code,
            therapy_name=self.therapy_a.therapy_name,
            timeslot=self.slot,
            from_date=self.target_date,
            to_date=self.target_date,
            days=1,
            status="draft"
        )
        omitted_ids = get_omitted_therapist_ids_for_treatment(alloc)
        omitted_codes = get_omitted_therapist_codes_for_treatment(alloc)
        self.assertIn(self.therapist_1.id, omitted_ids)
        self.assertIn(self.therapist_1.therapist_code, omitted_codes)
        self.assertTrue(is_therapist_omitted_for_treatment(self.therapist_1, alloc))

    def test_create_therapist_booking_safe_strictly_blocks_omitted_therapist(self):
        """create_therapist_booking_safe strictly returns (None, False) for therapist with approved omission"""
        from Patient.models import Therapist as PatientTherapist, TherapistBooking
        TherapistTreatmentOmission.objects.create(
            therapist=self.therapist_1,
            treatment=self.therapy_a,
            status='approved',
            is_active=True
        )
        pt = PatientTherapist.objects.create(
            therapist_code=self.therapist_1.therapist_code,
            therapist_name=self.therapist_1.therapist_name,
            therapist_grade=self.therapist_1.therapist_grade.name,
            is_bathing_therapist=False
        )
        # Attempt to create booking for therapist_1 on omitted therapy_a
        tb_obj, created = create_therapist_booking_safe(
            therapist=pt,
            date=self.target_date,
            time_slot=self.slot,
            therapy_name=self.therapy_a.therapy_name,
            patient_id="PAT_TEST_01",
            visit=None
        )
        self.assertIsNone(tb_obj)
        self.assertFalse(created)
        self.assertEqual(TherapistBooking.objects.filter(therapist__therapist_code=self.therapist_1.therapist_code).count(), 0)

    def test_pick_bathing_therapist_from_roster_strictly_excludes_omitted_therapist(self):
        """pick_bathing_therapist_from_roster rejects primary or pool bathing therapist who omitted the treatment"""
        from Sheduling.preferred_therapist_service import pick_bathing_therapist_from_roster
        # Set therapist_1 as bathing therapist and add approved omission for therapy_a
        self.therapist_1.is_bathing_therapist = True
        self.therapist_1.save()
        self.therapist_2.is_bathing_therapist = True
        self.therapist_2.save()

        TherapistTreatmentOmission.objects.create(
            therapist=self.therapist_1,
            treatment=self.therapy_a,
            status='approved',
            is_active=True
        )
        roster_info = {
            'primary_bathing_code': self.therapist_1.therapist_code,
            'secondary_bathing_code': self.therapist_2.therapist_code,
            'therapist_codes': [self.therapist_1.therapist_code, self.therapist_2.therapist_code]
        }
        picked, role = pick_bathing_therapist_from_roster(
            roster_info,
            target_date=self.target_date,
            slot=self.slot,
            therapy_name=self.therapy_a.therapy_name
        )
        # Primary was therapist_1, but therapist_1 omitted therapy_a, so secondary therapist_2 must be picked!
        self.assertEqual(picked.therapist_code, self.therapist_2.therapist_code)
        self.assertEqual(role, 'secondary')

    def test_revoke_all_therapist_treatment_omissions(self):
        """revoke_all_therapist_treatment_omissions_api revokes all active approved omissions for a therapist"""
        from masters.views import revoke_all_therapist_treatment_omissions_api
        TherapistTreatmentOmission.objects.create(
            therapist=self.therapist_1,
            treatment=self.therapy_a,
            status='approved',
            is_active=True
        )
        TherapistTreatmentOmission.objects.create(
            therapist=self.therapist_1,
            treatment=self.therapy_b,
            status='approved',
            is_active=True
        )
        self.assertEqual(TherapistTreatmentOmission.objects.filter(therapist=self.therapist_1, status='approved').count(), 2)
        self.assertTrue(is_therapist_omitted_for_treatment(self.therapist_1, self.therapy_a))
        self.assertTrue(is_therapist_omitted_for_treatment(self.therapist_1, self.therapy_b))

        req = self.factory.post(f'/masters/therapists/{self.therapist_1.pk}/treatment-omissions/revoke-all/')
        req.user = self.admin_user
        resp = revoke_all_therapist_treatment_omissions_api(req, self.therapist_1.pk)
        self.assertEqual(resp.status_code, 302)

        self.assertEqual(TherapistTreatmentOmission.objects.filter(therapist=self.therapist_1, status='approved').count(), 0)
        self.assertFalse(is_therapist_omitted_for_treatment(self.therapist_1, self.therapy_a))
        self.assertFalse(is_therapist_omitted_for_treatment(self.therapist_1, self.therapy_b))

    def test_batch_delete_cancellation_with_pk_fallback(self):
        """Cancelling using an omission pk resolves its batch and deletes all omissions in that batch"""
        batch_id = "TOR-TEST-PK-CANCEL-001"
        om1 = TherapistTreatmentOmission.objects.create(
            therapist=self.therapist_1,
            treatment=self.therapy_a,
            status='pending',
            batch_id=batch_id
        )
        om2 = TherapistTreatmentOmission.objects.create(
            therapist=self.therapist_1,
            treatment=self.therapy_b,
            status='pending',
            batch_id=batch_id
        )
        self.assertEqual(TherapistTreatmentOmission.objects.filter(batch_id=batch_id).count(), 2)

        # Call batch delete using om1.pk string (simulating action_identifier fallback)
        req_del = self.factory.post(
            f'/masters/therapists/treatment-omissions/batch/{om1.pk}/delete/',
            content_type='application/json'
        )
        req_del.user = self.admin_user
        resp_del = delete_therapist_treatment_omission_batch_api(req_del, str(om1.pk))
        self.assertEqual(resp_del.status_code, 200)

        # Both omissions in the batch must be deleted
        self.assertEqual(TherapistTreatmentOmission.objects.filter(batch_id=batch_id).count(), 0)

    def test_super_admin_can_access_and_approve_or_reject_treatment_omission(self):
        """Super Admin can access Treatment Omission Approvals and Deputation Approvals in nav and approve/reject omissions"""
        from django.contrib.auth import get_user_model
        from django.test import Client
        from django.urls import reverse
        from masters.models import can_approve_deputation, can_approve_treatment_omission

        User = get_user_model()
        super_admin_user = User.objects.create_user(
            username="super_admin_omission_test",
            password="testpassword123",
            role="super_admin",
        )

        # Permission helpers: both omission and deputation are allowed for super_admin
        self.assertTrue(can_approve_treatment_omission(super_admin_user))
        self.assertTrue(can_approve_deputation(super_admin_user))

        client = Client()
        client.force_login(super_admin_user)

        # Approvals page loads for super_admin and nav exposes both omission and deputation approvals
        resp = client.get(reverse('therapist_treatment_omission_approvals'))
        self.assertEqual(resp.status_code, 200)
        html = resp.content.decode('utf-8')
        self.assertIn(reverse('therapist_treatment_omission_approvals'), html)
        self.assertIn(reverse('therapist_deputation_approvals'), html)

        # Batch approve by super_admin
        app_batch = "TOR-SA-APPROVE-001"
        om_app = TherapistTreatmentOmission.objects.create(
            therapist=self.therapist_1,
            treatment=self.therapy_a,
            status='pending',
            batch_id=app_batch,
        )
        resp_approve = client.post(
            reverse('therapist_treatment_omission_batch_approve', args=[app_batch]),
            HTTP_X_REQUESTED_WITH='XMLHttpRequest',
        )
        self.assertEqual(resp_approve.status_code, 200)
        om_app.refresh_from_db()
        self.assertEqual(om_app.status, 'approved')
        self.assertTrue(om_app.is_active)
        self.assertEqual(om_app.approved_by, super_admin_user)

        # Batch reject by super_admin
        rej_batch = "TOR-SA-REJECT-001"
        om_rej = TherapistTreatmentOmission.objects.create(
            therapist=self.therapist_1,
            treatment=self.therapy_b,
            status='pending',
            batch_id=rej_batch,
        )
        resp_reject = client.post(
            reverse('therapist_treatment_omission_batch_reject', args=[rej_batch]),
            data={'approval_remarks': 'Denied by Super Admin'},
            HTTP_X_REQUESTED_WITH='XMLHttpRequest',
        )
        self.assertEqual(resp_reject.status_code, 200)
        om_rej.refresh_from_db()
        self.assertEqual(om_rej.status, 'rejected')
        self.assertEqual(om_rej.approved_by, super_admin_user)
        self.assertEqual(om_rej.approval_remarks, 'Denied by Super Admin')
        self.assertFalse(is_therapist_omitted_for_treatment(self.therapist_1, self.therapy_b))

    def test_super_admin_can_access_and_approve_or_reject_deputation(self):
        """Super Admin can view Therapist Deputation Approvals and approve/reject deputation requests."""
        import datetime
        from django.contrib.auth import get_user_model
        from django.test import Client
        from django.urls import reverse
        from masters.models import TherapistDeputation, can_approve_deputation

        User = get_user_model()
        super_admin_user = User.objects.create_user(
            username="super_admin_deputation_test",
            password="testpassword123",
            role="super_admin",
        )
        self.assertTrue(can_approve_deputation(super_admin_user))

        client = Client()
        client.force_login(super_admin_user)

        today = datetime.date.today()
        dep_approve = TherapistDeputation.objects.create(
            therapist=self.therapist_1,
            destination="External Camp A",
            start_date=today,
            duration_days=2,
            end_date=today + datetime.timedelta(days=1),
            status="pending",
        )
        dep_reject = TherapistDeputation.objects.create(
            therapist=self.therapist_2,
            destination="External Camp B",
            start_date=today,
            duration_days=2,
            end_date=today + datetime.timedelta(days=1),
            status="pending",
        )

        # Deputation approvals page loads and lists pending requests for super_admin
        resp = client.get(reverse('therapist_deputation_approvals'))
        self.assertEqual(resp.status_code, 200)
        html = resp.content.decode('utf-8')
        self.assertIn("Therapist Deputation Approvals", html)
        self.assertIn("External Camp A", html)
        self.assertIn("External Camp B", html)

        # Approve via API as super_admin
        resp_app = client.post(
            reverse('therapist_deputation_approve', args=[dep_approve.pk]),
            data={'approval_remarks': 'Approved by Super Admin'},
            HTTP_X_REQUESTED_WITH='XMLHttpRequest',
        )
        self.assertEqual(resp_app.status_code, 200)
        dep_approve.refresh_from_db()
        self.therapist_1.refresh_from_db()
        self.assertEqual(dep_approve.status, 'approved')
        self.assertEqual(dep_approve.approved_by, super_admin_user)
        self.assertTrue(self.therapist_1.is_deputed)

        # Reject via API as super_admin
        resp_rej = client.post(
            reverse('therapist_deputation_reject', args=[dep_reject.pk]),
            data={'approval_remarks': 'Rejected by Super Admin'},
            HTTP_X_REQUESTED_WITH='XMLHttpRequest',
        )
        self.assertEqual(resp_rej.status_code, 200)
        dep_reject.refresh_from_db()
        self.therapist_2.refresh_from_db()
        self.assertEqual(dep_reject.status, 'rejected')
        self.assertEqual(dep_reject.approved_by, super_admin_user)
        self.assertEqual(dep_reject.approval_remarks, 'Rejected by Super Admin')
        self.assertFalse(self.therapist_2.is_deputed)

    def test_rejected_omissions_shown_in_therapist_master_and_cleared_on_reapproval(self):
        """
        When HR or Admin rejects a therapist treatment omission request, the Therapist Master
        edit page and list view must visibly show the rejected request, HR/Admin remarks,
        and checklist badge while still allowing re-submission. Subsequent approval deactivates
        stale rejected rows for that therapist+treatment.
        """
        from django.contrib.auth import get_user_model
        from django.test import Client
        from django.urls import reverse

        User = get_user_model()
        client = Client()
        client.force_login(self.admin_user)

        rej_batch = "TOR-MASTER-REJ-001"
        om_rej = TherapistTreatmentOmission.objects.create(
            therapist=self.therapist_1,
            treatment=self.therapy_b,
            reason="Wrist strain",
            status='pending',
            requested_by=self.therapist_user,
            batch_id=rej_batch,
            is_active=True,
        )

        # HR/Admin rejects with remarks
        resp_reject = client.post(
            reverse('therapist_treatment_omission_batch_reject', args=[rej_batch]),
            data={'approval_remarks': 'Needed for morning rotation'},
            HTTP_X_REQUESTED_WITH='XMLHttpRequest',
        )
        self.assertEqual(resp_reject.status_code, 200)

        # Therapist Master Edit page renders Rejected Omission Requests card & badge
        resp_edit = client.get(reverse('therapist_master_update', args=[self.therapist_1.pk]))
        self.assertEqual(resp_edit.status_code, 200)
        edit_html = resp_edit.content.decode('utf-8')
        self.assertIn("Rejected Omission Requests (HR / Admin Decision)", edit_html)
        self.assertIn("Rejected by HR/Admin", edit_html)
        self.assertIn("Needed for morning rotation", edit_html)
        self.assertIn(self.therapy_b.therapy_name, edit_html)

        # Therapist Master List page renders Rejected badge in Omitted Treatments column without header omission button
        resp_list = client.get(reverse('therapist_master_manage'))
        self.assertEqual(resp_list.status_code, 200)
        list_html = resp_list.content.decode('utf-8')
        self.assertIn("1 Rejected", list_html)
        header_toolbar = list_html.split('main-content', 1)[1].split('Back to Dashboard', 1)[0]
        self.assertNotIn('Treatment Omission Approvals', header_toolbar)
        self.assertNotIn('Deputation Approvals', header_toolbar)
        self.assertIn('d-flex flex-wrap align-items-center gap-2', header_toolbar)

        # Re-requesting the same treatment and having HR approve it deactivates the old rejected row
        om_reapply = TherapistTreatmentOmission.objects.create(
            therapist=self.therapist_1,
            treatment=self.therapy_b,
            reason="Medical certificate attached",
            status='pending',
            requested_by=self.therapist_user,
            batch_id="TOR-MASTER-APP-002",
            is_active=True,
        )
        resp_approve = client.post(
            reverse('therapist_treatment_omission_approve', args=[om_reapply.pk]),
            data={'approval_remarks': 'Approved with note'},
            HTTP_X_REQUESTED_WITH='XMLHttpRequest',
        )
        self.assertEqual(resp_approve.status_code, 200)
        om_rej.refresh_from_db()
        om_reapply.refresh_from_db()
        self.assertEqual(om_reapply.status, 'approved')
        self.assertTrue(om_reapply.is_active)
        self.assertFalse(om_rej.is_active)
        self.assertEqual(self.therapist_1.rejected_omitted_treatments.count(), 0)
        self.assertEqual(self.therapist_1.approved_omitted_treatments.count(), 1)

        # Therapist Master Edit collapses Approved Omitted Treatments behind an on-click toggle
        resp_after_app = client.get(reverse('therapist_master_update', args=[self.therapist_1.pk]))
        self.assertEqual(resp_after_app.status_code, 200)
        after_app_html = resp_after_app.content.decode('utf-8')
        self.assertIn('id="collapseApprovedOmissions"', after_app_html)
        self.assertIn('class="collapse mt-3" id="collapseApprovedOmissions"', after_app_html)
        self.assertIn('View Omitted Treatments (1)', after_app_html)




