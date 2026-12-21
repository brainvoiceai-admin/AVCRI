import json
from unittest.mock import MagicMock, patch

import pytest
from django.contrib.auth import get_user_model
from django.test import Client, TestCase

from MySql_Data_pull.models import OPMaster, Registration, Treatment, doctor_master
from Sheduling.models import DoctorPatientPreferenceAllowance


class _FakeDocMaster:
    def __init__(self, code, name):
        self.Doct_Code = code
        self.Doct_Name = name


class _FakeQS:
    def __init__(self, rows):
        self._rows = list(rows)

    def filter(self, **kwargs):
        rows = self._rows
        if "Doct_Code__in" in kwargs:
            allowed = {str(v).strip() for v in kwargs["Doct_Code__in"]}
            rows = [r for r in rows if str(getattr(r, "Doct_Code", "")).strip() in allowed]
        if "Pat_Reg_No__in" in kwargs:
            allowed = {str(v).strip() for v in kwargs["Pat_Reg_No__in"]}
            rows = [r for r in rows if str(getattr(r, "Pat_Reg_No", "")).strip() in allowed]
        if "Pat_Reg_No" in kwargs:
            target = str(kwargs["Pat_Reg_No"]).strip()
            rows = [r for r in rows if str(getattr(r, "Pat_Reg_No", "")).strip() == target]
        if "NPat_Reg_No" in kwargs:
            target = str(kwargs["NPat_Reg_No"]).strip()
            rows = [r for r in rows if str(getattr(r, "NPat_Reg_No", "")).strip() == target]
        if "pat_op_reg_no" in kwargs:
            target = kwargs["pat_op_reg_no"]
            rows = [r for r in rows if getattr(r, "pat_op_reg_no", None) == target]
        return _FakeQS(rows)

    def exclude(self, **kwargs):
        rows = self._rows
        if kwargs.get("DOA__isnull"):
            rows = [r for r in rows if getattr(r, "DOA", None) is not None]
        if kwargs.get("Treat_Doc_Code__isnull"):
            rows = [r for r in rows if getattr(r, "Treat_Doc_Code", None) is not None]
        if "Treat_Doc_Code" in kwargs:
            rows = [r for r in rows if getattr(r, "Treat_Doc_Code", None) != kwargs["Treat_Doc_Code"]]
        if kwargs.get("doctcode__isnull"):
            rows = [r for r in rows if getattr(r, "doctcode", None) is not None]
        if "doctcode" in kwargs:
            rows = [r for r in rows if getattr(r, "doctcode", None) != kwargs["doctcode"]]
        return _FakeQS(rows)

    def order_by(self, *args):
        return self

    def values(self, *fields):
        return _FakeQS([{f: getattr(r, f, None) for f in fields} for r in self._rows])

    def first(self):
        return self._rows[0] if self._rows else None

    def get(self, **kwargs):
        if "pat_reg_no" in kwargs:
            for r in self._rows:
                if str(getattr(r, "pat_reg_no", "")) == str(kwargs["pat_reg_no"]):
                    return r
        raise Registration.DoesNotExist()

    def __iter__(self):
        return iter(self._rows)


@pytest.mark.django_db
class TestTreatingDoctorEntryHeaders(TestCase):
    def setUp(self):
        User = get_user_model()
        self.user, _ = User.objects.get_or_create(
            username="treating_doc_header_tester",
            defaults={"is_superuser": True, "is_staff": True, "role": "super_admin"},
        )
        self.client = Client()
        self.client.force_login(self.user)

    def test_therapy_and_prescription_entry_pages_render_treating_dr_near_type(self):
        for url in ("/sheduling/therapy-entry/", "/sheduling/prescriptions/"):
            res = self.client.get(url)
            self.assertEqual(res.status_code, 200)
            html = res.content.decode("utf-8")
            self.assertIn('id="hdr-pat-type"', html)
            self.assertIn('id="hdr-pat-doctor"', html)
            self.assertIn("Treating Dr:", html)
            self.assertLess(html.index('id="hdr-pat-type"'), html.index('id="hdr-pat-doctor"'))

    def test_preference_allowance_modal_places_revoke_before_cancel_button(self):
        res = self.client.get("/sheduling/doctor-patients-vip-repeated/")
        self.assertEqual(res.status_code, 200)
        html = res.content.decode("utf-8")
        revoke_marker = 'class="btn btn-outline-danger me-auto d-none" id="btn-modal-revoke"'
        cancel_marker = 'class="btn btn-secondary" data-bs-dismiss="modal">Cancel</button>'
        save_marker = 'id="btn-modal-save"'
        self.assertIn(revoke_marker, html)
        self.assertIn(cancel_marker, html)
        self.assertIn(save_marker, html)
        self.assertLess(html.index(revoke_marker), html.index(cancel_marker))
        self.assertLess(html.index(cancel_marker), html.index(save_marker))
        self.assertIn("isPreferredQuotaReached()", html)
        self.assertIn("getQuotaWarningMessage()", html)

    def test_allowance_does_not_minus_quota_until_therapist_assigned_and_scheduling_returns_quota(self):
        from datetime import date, timedelta
        from django.utils import timezone
        from masters.models import TherapistMaster
        from Sheduling.models import PatientSnapshot, TherapyAllocation
        from Sheduling.preferred_therapist_service import toggle_doctor_patient_allowance

        User = get_user_model()
        doc_user, _ = User.objects.get_or_create(
            username="quota_alloc_doc_1",
            defaults={"role": "doctor", "first_name": "Kiran", "last_name": "Rao"},
        )
        now = timezone.now()

        # 1. Doctor gives allowance to 6 patients (none assigned therapists yet) -> quota stays 0 used, 5 remaining
        for i in range(1, 7):
            reg = f"ALLOC_PAT_{i}"
            ps = PatientSnapshot.objects.create(pat_reg_no=reg, pat_name=f"Alloc Pat {i}", pat_sex="Female")
            TherapyAllocation.objects.create(
                patient=ps,
                therapy_name="Abhyangam",
                from_date=date.today(),
                to_date=date.today() + timedelta(days=3),
                days=4,
                allocated_by=doc_user,
            )
            res = toggle_doctor_patient_allowance(doc_user, reg, allow_preferred=True, allow_unpreferred=False)
            self.assertEqual(res["status"], "allowed")
            self.assertEqual(res["quota"]["used"], 0)
            self.assertEqual(res["quota"]["remaining"], 5)

        # 2. Scheduling assigns therapists to 5 patients via API -> each assignment minuses 1 and returns remaining quota
        for i in range(1, 6):
            t1, _ = TherapistMaster.objects.get_or_create(
                therapist_code=f"QT_T{i}_1",
                defaults={"therapist_name": f"Therapist {i}A", "therapist_gender": "Female", "is_bathing_therapist": True, "is_active": True},
            )
            t2, _ = TherapistMaster.objects.get_or_create(
                therapist_code=f"QT_T{i}_2",
                defaults={"therapist_name": f"Therapist {i}B", "therapist_gender": "Female", "is_bathing_therapist": True, "is_active": True},
            )
            save_res = self.client.post(
                "/sheduling/scheduling/api/save-preferred-therapist-roster/",
                data=json.dumps({
                    "patient_reg_no": f"ALLOC_PAT_{i}",
                    "therapist_codes": [t1.therapist_code, t2.therapist_code],
                    "primary_bathing_code": t1.therapist_code,
                    "secondary_bathing_code": t2.therapist_code,
                }),
                content_type="application/json",
            )
            self.assertEqual(save_res.status_code, 200)
            payload = save_res.json()
            self.assertEqual(payload["status"], "success")
            self.assertEqual(payload["quota"]["used"], i)
            self.assertEqual(payload["quota"]["remaining"], 5 - i)

        # 3. After all 5 quota is finished, 6th assignment via Scheduling API is restricted
        t6a, _ = TherapistMaster.objects.get_or_create(
            therapist_code="QT_T6_1",
            defaults={"therapist_name": "Therapist 6A", "therapist_gender": "Female", "is_bathing_therapist": True, "is_active": True},
        )
        t6b, _ = TherapistMaster.objects.get_or_create(
            therapist_code="QT_T6_2",
            defaults={"therapist_name": "Therapist 6B", "therapist_gender": "Female", "is_bathing_therapist": True, "is_active": True},
        )
        save_res6 = self.client.post(
            "/sheduling/scheduling/api/save-preferred-therapist-roster/",
            data=json.dumps({
                "patient_reg_no": "ALLOC_PAT_6",
                "therapist_codes": [t6a.therapist_code, t6b.therapist_code],
                "primary_bathing_code": t6a.therapist_code,
                "secondary_bathing_code": t6b.therapist_code,
            }),
            content_type="application/json",
        )
        self.assertEqual(save_res6.status_code, 400)
        self.assertEqual(save_res6.json()["quota"]["remaining"], 0)

        # 4. Scheduling page and API expose quota + Quota Left / Restricted UI elements
        api_res = self.client.get("/sheduling/scheduling/api/allowed-patients-preferred-therapists/")
        self.assertEqual(api_res.status_code, 200)
        self.assertEqual(api_res.json()["quota"]["remaining"], 0)

        page_res = self.client.get("/sheduling/scheduling/preferred-therapists/")
        self.assertEqual(page_res.status_code, 200)
        page_html = page_res.content.decode("utf-8")
        self.assertIn('id="stat-quota-left"', page_html)
        self.assertIn('id="quotaStatusModal"', page_html)
        self.assertIn("handleRestrictedAssignClick", page_html)
        self.assertIn("Assign Therapists (Restricted)", page_html)
        self.assertIn('id="btn-revoke-roster"', page_html)
        self.assertIn("Revoke Preference", page_html)
        self.assertIn("revokeRoster()", page_html)
        self.assertIn("modal-dialog-scrollable", page_html)
        self.assertNotIn('data-bs-dismiss="modal">Cancel</button>', page_html)

        # 5. Revoking preference for ALLOC_PAT_1 frees quota slot & allows assigning ALLOC_PAT_6
        revoke_res = self.client.post(
            "/sheduling/scheduling/api/save-preferred-therapist-roster/",
            data=json.dumps({
                "patient_reg_no": "ALLOC_PAT_1",
                "action": "revoke",
            }),
            content_type="application/json",
        )
        self.assertEqual(revoke_res.status_code, 200)
        revoke_payload = revoke_res.json()
        self.assertEqual(revoke_payload["status"], "success")
        self.assertEqual(revoke_payload["action"], "revoked")
        self.assertEqual(revoke_payload["quota"]["used"], 4)
        self.assertEqual(revoke_payload["quota"]["remaining"], 1)

        save_res6_after = self.client.post(
            "/sheduling/scheduling/api/save-preferred-therapist-roster/",
            data=json.dumps({
                "patient_reg_no": "ALLOC_PAT_6",
                "therapist_codes": [t6a.therapist_code, t6b.therapist_code],
                "primary_bathing_code": t6a.therapist_code,
                "secondary_bathing_code": t6b.therapist_code,
            }),
            content_type="application/json",
        )
        self.assertEqual(save_res6_after.status_code, 200)
        self.assertEqual(save_res6_after.json()["quota"]["used"], 5)
        self.assertEqual(save_res6_after.json()["quota"]["remaining"], 0)

    def test_get_patient_details_api_ip_resolves_padded_and_float_doctcode(self):
        reg = MagicMock()
        reg.pat_reg_no = 900101
        reg.pat_name = "Test IP Patient"
        reg.pat_age = "40"
        reg.pat_sex = "Female"
        reg.pat_op_reg_no = ""
        reg.pat_room_no = "101"
        reg.pat_ref_id = ""
        reg.dct_team = "Team A"
        reg.doctcode = "45.0"
        reg.pat_reg_date = None

        docs = [_FakeDocMaster("0045", "Ananya Menon")]

        with patch.object(Registration.objects, "using", return_value=_FakeQS([reg])), \
             patch.object(doctor_master.objects, "using", return_value=_FakeQS(docs)), \
             patch.object(Treatment.objects, "using", return_value=_FakeQS([])):
            res = self.client.get("/get-patient-details/?pat_reg_no=900101")
            self.assertEqual(res.status_code, 200)
            data = res.json()
            self.assertEqual(data["patient_type"], "IP")
            self.assertEqual(data["doctor_name"], "Dr. Ananya Menon")

    def test_get_patient_details_api_op_resolves_treat_doc_code_even_when_doa_null(self):
        op_pat = MagicMock()
        op_pat.NPat_Reg_No = 55123
        op_pat.NPat_Name = "Test OP Patient"
        op_pat.NPat_Sex = "Male"

        treat_row = MagicMock()
        treat_row.Pat_Reg_No = "55123"
        treat_row.Pat_Room_No = ""
        treat_row.Pat_Age = "34"
        treat_row.DOA = None
        treat_row.Treat_Doc_Code = "1095"

        docs = [_FakeDocMaster("1095", "Dr.Vinitha Nair MD(Ayu)")]

        with patch.object(Registration.objects, "using", return_value=_FakeQS([])), \
             patch.object(OPMaster.objects, "using", return_value=_FakeQS([op_pat])), \
             patch.object(Treatment.objects, "using", return_value=_FakeQS([treat_row])), \
             patch.object(doctor_master.objects, "using", return_value=_FakeQS(docs)):
            res = self.client.get("/get-patient-details/?pat_reg_no=55123")
            self.assertEqual(res.status_code, 200)
            data = res.json()
            self.assertEqual(data["patient_type"], "OP")
            self.assertEqual(data["doctor_name"], "Dr.Vinitha Nair MD(Ayu)")

    def test_get_patient_details_api_falls_back_to_local_doctor_allowance(self):
        User = get_user_model()
        doc_user, _ = User.objects.get_or_create(
            username="local_doc_fallback_900",
            defaults={"role": "doctor", "first_name": "Meera", "last_name": "Das"},
        )
        DoctorPatientPreferenceAllowance.objects.create(
            doctor=doc_user,
            doctor_code="1088",
            doctor_name="Dr. Meera Das",
            patient_reg_no="900202",
            patient_name="Fallback Patient",
            year=2026,
            month=12,
            is_active=True,
        )

        reg = MagicMock()
        reg.pat_reg_no = 900202
        reg.pat_name = "Fallback Patient"
        reg.pat_age = "52"
        reg.pat_sex = "Male"
        reg.pat_op_reg_no = ""
        reg.pat_room_no = "202"
        reg.pat_ref_id = ""
        reg.dct_team = ""
        reg.doctcode = ""
        reg.pat_reg_date = None

        with patch.object(Registration.objects, "using", return_value=_FakeQS([reg])), \
             patch.object(Treatment.objects, "using", return_value=_FakeQS([])), \
             patch.object(doctor_master.objects, "using", return_value=_FakeQS([])):
            res = self.client.get("/get-patient-details/?pat_reg_no=900202")
            self.assertEqual(res.status_code, 200)
            self.assertEqual(res.json()["doctor_name"], "Dr. Meera Das")
