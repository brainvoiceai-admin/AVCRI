"""
Tests for strict Doctor Code matching (no name-based cross-doctor collisions)
and User Management Hospital Doctor Code assignment & uniqueness enforcement.
"""
import json
from datetime import date, time
from unittest.mock import patch, MagicMock

import pytest
from django.test import TestCase, Client, RequestFactory
from django.urls import reverse

from authentication.models import CustomUser, DoctorProfile
from masters.models import SlotMaster, TherapyMaster
from Patient.models import TreatmentRoom
from Sheduling.models import (
    Booking,
    DoctorPatientPreferenceAllowance,
    PatientSnapshot,
    TherapyAllocation,
)
from Sheduling.hospital_doctor_lookup import (
    get_doctor_codes_for_user,
    local_patient_reg_nos_for_doctor_user,
)
from Sheduling.preference_views import is_user_treating_doctor
from Sheduling.preferred_therapist_service import (
    find_doctor_user_by_code_or_name,
    is_user_patient_treating_doctor,
)
from Sheduling.views import doctor_patients_therapy_dashboard, get_therapy_data_api


class _FakeReg:
    def __init__(self, pat_reg_no, pat_name, pat_room_no, pat_age, pat_sex, doctcode, dct_team=""):
        self.pat_reg_no = pat_reg_no
        self.pat_name = pat_name
        self.pat_room_no = pat_room_no
        self.pat_age = pat_age
        self.pat_sex = pat_sex
        self.doctcode = doctcode
        self.dct_team = dct_team


class _FakeDocMaster:
    def __init__(self, code, name):
        self.Doct_Code = code
        self.Doct_Name = name


class _FakeQS:
    def __init__(self, rows):
        self._rows = list(rows)

    def filter(self, **kwargs):
        return self

    def all(self):
        return self

    def values(self, *fields):
        out = []
        for r in self._rows:
            out.append({f: getattr(r, f, None) for f in fields})
        return out

    def __iter__(self):
        return iter(self._rows)


@pytest.mark.django_db
class TestStrictDoctorCodeLookup(TestCase):
    def setUp(self):
        self.rf = RequestFactory()

        # Two doctors who share the EXACT same first name ("Vinitha") but have distinct hospital codes
        self.doc_vinitha_a = CustomUser.objects.create_user(
            username="VINITHA_A",
            password="pass1234",
            role="doctor",
            first_name="Dr. Vinitha",
            last_name="Nair",
        )
        DoctorProfile.objects.create(
            user=self.doc_vinitha_a,
            doctor_id="1095",
            specialization="Ayurveda",
            department="Medical",
            qualification="MD(Ayu)",
            experience_years=8,
        )

        self.doc_vinitha_b = CustomUser.objects.create_user(
            username="VINITHA_B",
            password="pass1234",
            role="doctor",
            first_name="Dr. Vinitha",
            last_name="Menon",
        )
        DoctorProfile.objects.create(
            user=self.doc_vinitha_b,
            doctor_id="1066",
            specialization="Ayurveda",
            department="Medical",
            qualification="BAMS",
            experience_years=5,
        )

        # Doctor whose hospital name starts with initials ("Dr.G.K. Tara Jayasri") — works cleanly by code 1011
        self.doc_tara = CustomUser.objects.create_user(
            username="TARA_TEST",
            password="pass1234",
            role="doctor",
            first_name="Dr. Tara",
            last_name="Jayasri",
        )
        DoctorProfile.objects.create(
            user=self.doc_tara,
            doctor_id="1011",
            specialization="Ayurveda",
            department="Medical",
            qualification="MD(Ayu)",
            experience_years=12,
        )

        self.admin_user = CustomUser.objects.create_user(
            username="super_doc_admin",
            password="pass1234",
            role="super_admin",
            is_superuser=True,
            is_staff=True,
        )

    def test_get_doctor_codes_strictly_uses_doctor_profile_id_no_name_collision(self):
        codes_a = set(get_doctor_codes_for_user(self.doc_vinitha_a))
        codes_b = set(get_doctor_codes_for_user(self.doc_vinitha_b))
        self.assertIn("1095", codes_a)
        self.assertNotIn("1066", codes_a)
        self.assertIn("1066", codes_b)
        self.assertNotIn("1095", codes_b)

    def test_same_name_doctors_never_see_each_others_patients_in_vip_api(self):
        fake_regs = [
            _FakeReg(910001, "Patient Of 1095", "CT-1", "45", "Female", "1095"),
            _FakeReg(910002, "Patient Of 1066", "CT-2", "50", "Female", "1066"),
            _FakeReg(910003, "Patient Of 1011", "CT-3", "60", "Male", "1011"),
        ]
        fake_docs = [
            _FakeDocMaster("1095", "Dr.Vinitha Nair MD(Ayu)"),
            _FakeDocMaster("1066", "Dr. Vinitha"),
            _FakeDocMaster("1011", "Dr.G.K. Tara Jayasri, MD (Ayu)"),
        ]

        client = Client()
        with patch("MySql_Data_pull.models.Registration.objects.using", return_value=_FakeQS(fake_regs)), \
             patch("MySql_Data_pull.models.doctor_master.objects.using", return_value=_FakeQS(fake_docs)), \
             patch("allocation_engine.core.primitives.patient_utils.is_patient_active", return_value=True), \
             patch("final_allocation.is_patient_active", return_value=True):

            # Vinitha A (1095) sees ONLY 910001
            client.force_login(self.doc_vinitha_a)
            res_a = client.get(reverse("doctor_patients_vip_repeated_api") + "?filter=ALL")
            self.assertEqual(res_a.status_code, 200)
            regs_a = [p["patient_reg_no"] for p in res_a.json()["patients"]]
            self.assertEqual(regs_a, ["910001"])

            # Vinitha B (1066) sees ONLY 910002
            client.force_login(self.doc_vinitha_b)
            res_b = client.get(reverse("doctor_patients_vip_repeated_api") + "?filter=ALL")
            self.assertEqual(res_b.status_code, 200)
            regs_b = [p["patient_reg_no"] for p in res_b.json()["patients"]]
            self.assertEqual(regs_b, ["910002"])

            # Tara (1011) sees ONLY 910003 despite initials "G.K." in Doctor_Master_New
            client.force_login(self.doc_tara)
            res_t = client.get(reverse("doctor_patients_vip_repeated_api") + "?filter=ALL")
            self.assertEqual(res_t.status_code, 200)
            regs_t = [p["patient_reg_no"] for p in res_t.json()["patients"]]
            self.assertEqual(regs_t, ["910003"])

    def test_treating_doctor_checks_strict_code_only_no_name_leak(self):
        with patch("Sheduling.preference_views.get_patient_treating_doctor", return_value=("1095", "Dr. Vinitha Nair")):
            self.assertTrue(is_user_treating_doctor(self.doc_vinitha_a, "910001"))
            self.assertFalse(is_user_treating_doctor(self.doc_vinitha_b, "910001"))

        with patch("Sheduling.preferred_therapist_service.resolve_treating_doctor_for_patient", return_value=(None, "1095", "Dr. Vinitha Nair")), \
             patch("Sheduling.hospital_doctor_lookup.pat_reg_nos_for_hospital_doctor", return_value=[]):
            self.assertTrue(is_user_patient_treating_doctor(self.doc_vinitha_a, "910001"))
            self.assertFalse(is_user_patient_treating_doctor(self.doc_vinitha_b, "910001"))

        # find_doctor_user_by_code_or_name matches strictly by code
        self.assertEqual(find_doctor_user_by_code_or_name("1095", "Dr. Vinitha"), self.doc_vinitha_a)
        self.assertEqual(find_doctor_user_by_code_or_name("1066", "Dr. Vinitha"), self.doc_vinitha_b)
        self.assertIsNone(find_doctor_user_by_code_or_name("9999", "Dr. Vinitha Nair"))

    def test_scope_doctor_patients_api_unions_hospital_and_local_patients(self):
        target_date = date(2027, 2, 10)
        slot, _ = SlotMaster.objects.get_or_create(slot_number=31, defaults={"slot_time": time(9, 0), "is_active": True})
        room1, _ = TreatmentRoom.objects.get_or_create(room_no="STRICT_R1", defaults={"is_active": True})
        room2, _ = TreatmentRoom.objects.get_or_create(room_no="STRICT_R2", defaults={"is_active": True})
        room3, _ = TreatmentRoom.objects.get_or_create(room_no="STRICT_R3", defaults={"is_active": True})
        therapy, _ = TherapyMaster.objects.get_or_create(
            therapy_code="TH_STRICT", defaults={"therapy_name": "Abhyangam", "is_active": True}
        )

        # Patient 1: matched via hospital doctor code (allocated by scheduling staff, NOT by doctor)
        p_hosp = PatientSnapshot.objects.create(pat_reg_no="880001", pat_name="Hospital Matched Patient", pat_room_no="CT-10")
        alloc1 = TherapyAllocation.objects.create(
            patient=p_hosp,
            therapy_code=therapy.therapy_code,
            therapy_name=therapy.therapy_name,
            from_date=target_date,
            to_date=target_date,
            days=1,
            timeslot=slot,
            room=room1,
            allocated_by=self.admin_user,
            status="draft",
        )
        Booking.objects.create(allocation=alloc1, date=target_date, timeslot=slot, room=room1, status="draft")

        # Patient 2: matched via local allocation by doctor (even if hospital DB doesn't list it)
        p_local = PatientSnapshot.objects.create(pat_reg_no="880002", pat_name="Local Doctor Patient", pat_room_no="CT-11")
        alloc2 = TherapyAllocation.objects.create(
            patient=p_local,
            therapy_code=therapy.therapy_code,
            therapy_name=therapy.therapy_name,
            from_date=target_date,
            to_date=target_date,
            days=1,
            timeslot=slot,
            room=room2,
            allocated_by=self.doc_vinitha_a,
            status="draft",
        )
        Booking.objects.create(allocation=alloc2, date=target_date, timeslot=slot, room=room2, status="draft")

        # Patient 3: another doctor's patient (must NOT appear)
        p_other = PatientSnapshot.objects.create(pat_reg_no="880003", pat_name="Other Doctor Patient", pat_room_no="CT-12")
        alloc3 = TherapyAllocation.objects.create(
            patient=p_other,
            therapy_code=therapy.therapy_code,
            therapy_name=therapy.therapy_name,
            from_date=target_date,
            to_date=target_date,
            days=1,
            timeslot=slot,
            room=room3,
            allocated_by=self.doc_vinitha_b,
            status="draft",
        )
        Booking.objects.create(allocation=alloc3, date=target_date, timeslot=slot, room=room3, status="draft")

        self.assertEqual(local_patient_reg_nos_for_doctor_user(self.doc_vinitha_a), {"880002"})

        with patch("Sheduling.views._pat_reg_nos_for_hospital_doctor", return_value=["880001"]), \
             patch("allocation_engine.core.primitives.patient_utils.get_active_patient_status_map", return_value={"880001": True, "880002": True, "880003": True}):
            req = self.rf.get("/sheduling/api/therapy-data/", {
                "date": target_date.isoformat(),
                "status": "draft",
                "scope": "doctor_patients",
            })
            req.user = self.doc_vinitha_a
            resp = get_therapy_data_api(req)
            self.assertEqual(resp.status_code, 200)
            payload = json.loads(resp.content.decode("utf-8"))
            rows = payload.get("data") or payload.get("bookings") or []
            returned_regs = {str(r.get("patient_reg_no") or r.get("pat_reg_no") or "") for r in rows}
            self.assertIn("880001", returned_regs)
            self.assertIn("880002", returned_regs)
            self.assertNotIn("880003", returned_regs)

    def test_manage_user_hospital_doctor_catalog_and_unique_doctor_id_validation(self):
        client = Client()
        client.force_login(self.admin_user)

        fake_catalog = [
            {"code": "1027", "name": "Dr. Deleep Kumar M, BAMS"},
            {"code": "1095", "name": "Dr.Vinitha Nair MD(Ayu)"},
        ]
        with patch("authentication.views._get_hospital_doctors_catalog", return_value=(fake_catalog, True)):
            # 1. GET Manage_user renders hospital-doctors-data JSON payload
            resp = client.get(reverse("authentication:Manage_user"))
            self.assertEqual(resp.status_code, 200)
            self.assertContains(resp, 'id="hospital-doctors-data"')
            self.assertContains(resp, "Dr. Deleep Kumar M, BAMS")

            # 2. AJAX uniqueness check reports existing code and excludes self
            chk_dup = client.get(reverse("authentication:Manage_user") + "?action=check_doctor_id_exists&doctor_id=1095")
            self.assertEqual(chk_dup.status_code, 200)
            self.assertTrue(chk_dup.json()["exists"])
            self.assertEqual(chk_dup.json()["assigned_username"], "VINITHA_A")

            chk_self = client.get(
                reverse("authentication:Manage_user")
                + f"?action=check_doctor_id_exists&doctor_id=1095&exclude_user_id={self.doc_vinitha_a.id}"
            )
            self.assertFalse(chk_self.json()["exists"])

            chk_free = client.get(reverse("authentication:Manage_user") + "?action=check_doctor_id_exists&doctor_id=1027")
            self.assertFalse(chk_free.json()["exists"])

            # 3. Editing doc_vinitha_b to use doc_vinitha_a's doctor_id (1095) is rejected
            resp_edit_dup = client.post(reverse("authentication:Manage_user"), {
                "action": "update_user",
                "user_id": self.doc_vinitha_b.id,
                "username": self.doc_vinitha_b.username,
                "email": "vinitha_b@example.com",
                "first_name": "Dr. Vinitha",
                "last_name": "Menon",
                "role": "doctor",
                "is_active": "on",
                "doctor_id": "1095",
                "specialization": "Ayurveda",
                "doctor_department": "Medical",
                "qualification": "BAMS",
                "experience_years": "5",
            })
            self.assertEqual(resp_edit_dup.status_code, 302)
            self.doc_vinitha_b.doctor_profile.refresh_from_db()
            self.assertEqual(self.doc_vinitha_b.doctor_profile.doctor_id, "1066")

            # 4. Editing doc_vinitha_b to an unused hospital code (1027) succeeds
            resp_edit_ok = client.post(reverse("authentication:Manage_user"), {
                "action": "update_user",
                "user_id": self.doc_vinitha_b.id,
                "username": self.doc_vinitha_b.username,
                "email": "vinitha_b@example.com",
                "first_name": "Dr. Vinitha",
                "last_name": "Menon",
                "role": "doctor",
                "is_active": "on",
                "doctor_id": "1027",
                "specialization": "Ayurveda",
                "doctor_department": "Medical",
                "qualification": "BAMS",
                "experience_years": "5",
            })
            self.assertEqual(resp_edit_ok.status_code, 302)
            self.doc_vinitha_b.doctor_profile.refresh_from_db()
            self.assertEqual(self.doc_vinitha_b.doctor_profile.doctor_id, "1027")

    def test_hospital_doctors_catalog_returns_only_active_yes_doctors(self):
        from types import SimpleNamespace
        from authentication.views import _get_hospital_doctors_catalog

        fake_master_rows = [
            SimpleNamespace(Doct_Code="1010", Doct_Name="Dr. Active Y", Doct_Active="Y"),
            SimpleNamespace(Doct_Code="1011", Doct_Name="Dr. Active Yes", Doct_Active=" Yes "),
            SimpleNamespace(Doct_Code="1012", Doct_Name="Dr. Active Lower", Doct_Active="yes"),
            SimpleNamespace(Doct_Code="1013", Doct_Name="Dr. Inactive N", Doct_Active="N"),
            SimpleNamespace(Doct_Code="1014", Doct_Name="Dr. Inactive No", Doct_Active="No"),
            SimpleNamespace(Doct_Code="1015", Doct_Name="Dr. Blank Status", Doct_Active=""),
            SimpleNamespace(Doct_Code="1016", Doct_Name="Dr. Null Status", Doct_Active=None),
        ]

        class _AllQS:
            def all(self):
                return fake_master_rows

        with patch("MySql_Data_pull.models.doctor_master.objects.using", return_value=_AllQS()):
            doctors, online = _get_hospital_doctors_catalog(force_refresh=True)

        self.assertTrue(online)
        returned_codes = {d["code"] for d in doctors}
        self.assertEqual(returned_codes, {"1010", "1011", "1012"})
