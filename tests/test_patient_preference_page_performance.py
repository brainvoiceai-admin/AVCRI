"""
Performance & Query-Budget Regression Scenarios for Patient Preference Pages.

Covers both preference pages under "Doctor & Scheduling Preferences":
1. Doctor "My Patients (VIP & Quota)" page:
   - HTML page: /sheduling/doctor-patients-vip-repeated/
   - Data API:  /sheduling/api/doctor-patients-vip-repeated/ (get_doctor_patients_vip_repeated_api)
2. Scheduling "Therapist Preference Assignment" page:
   - HTML page: /sheduling/scheduling/preferred-therapists/
   - Allowed Patients API: /sheduling/scheduling/api/allowed-patients-preferred-therapists/
   - Therapists + Leaves API: /sheduling/scheduling/api/therapists-with-leaves/

Why these scenarios exist:
- Loading the patient preference pages currently triggers N+1 queries and per-patient
  external DB / treating-doctor lookups (before pagination and inside loops), causing
  excessive waiting/loading time as patient and therapist counts grow.
- These tests seed realistic multi-patient / multi-therapist data and assert strict
  SQL query budgets, bounded external DB calls, and response-time SLAs.
"""
import time
from datetime import timedelta
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.db import connection
from django.test import Client, TestCase
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone

from authentication.models import DoctorProfile
from masters.models import (
    StayingRoom,
    TherapistGrade,
    TherapistLeaveMaster,
    TherapistMaster,
)
from Patient.models import Repeated_Visitors
from Sheduling.models import (
    DoctorPatientPreferenceAllowance,
    PatientPreferredTherapistRoster,
    PatientSnapshot,
    TherapyAllocation,
)

User = get_user_model()


class _FakeQuerySet:
    """Lightweight mock QuerySet supporting filter/exclude/values/first/iteration."""

    def __init__(self, rows):
        self._rows = list(rows)

    def filter(self, *args, **kwargs):
        rows = self._rows
        if "pat_status" in kwargs:
            rows = [r for r in rows if getattr(r, "pat_status", None) == kwargs["pat_status"]]
        if "pat_reg_no" in kwargs:
            target = str(kwargs["pat_reg_no"])
            rows = [r for r in rows if str(getattr(r, "pat_reg_no", "")) == target]
        if "Doct_Code__in" in kwargs:
            targets = {str(c) for c in kwargs["Doct_Code__in"]}
            rows = [r for r in rows if str(getattr(r, "Doct_Code", "")) in targets]
        if "Doct_Code" in kwargs:
            target = str(kwargs["Doct_Code"])
            rows = [r for r in rows if str(getattr(r, "Doct_Code", "")) == target]
        return _FakeQuerySet(rows)

    def exclude(self, *args, **kwargs):
        return self

    def order_by(self, *args):
        return self

    def values(self, *fields):
        return [
            {f: getattr(r, f, None) for f in fields}
            for r in self._rows
        ]

    def first(self):
        return self._rows[0] if self._rows else None

    def __iter__(self):
        return iter(self._rows)

    def __len__(self):
        return len(self._rows)


class _FakeRegistration:
    def __init__(self, pat_reg_no, pat_name, pat_room_no, pat_age, pat_sex, doctcode):
        self.pat_reg_no = pat_reg_no
        self.pat_name = pat_name
        self.pat_room_no = pat_room_no
        self.pat_age = pat_age
        self.pat_sex = pat_sex
        self.doctcode = doctcode
        self.dct_team = "Team A"
        self.pat_status = "Y"


class _FakeDoctorMaster:
    def __init__(self, code, name):
        self.Doct_Code = code
        self.Doct_Name = name


class PatientPreferencePagePerformanceTests(TestCase):
    """
    Reproduces and guards against high loading/waiting times on both
    patient preference pages (Doctor VIP/Quota page & Scheduling Assignment page).
    """

    NUM_PATIENTS = 40
    NUM_ALLOWED = 20
    NUM_THERAPISTS = 30

    @classmethod
    def setUpTestData(cls):
        now = timezone.now()
        today = now.date()

        # Users
        cls.doc_user = User.objects.create_user(
            username="dr_perf_test",
            password="password123",
            role="doctor",
            first_name="Ananya",
            last_name="Menon",
        )
        DoctorProfile.objects.create(
            user=cls.doc_user,
            doctor_id="DOC100",
            specialization="Ayurveda",
            department="Panchakarma",
            qualification="BAMS, MD",
            experience_years=8,
        )

        cls.other_doc_user = User.objects.create_user(
            username="dr_perf_other",
            password="password123",
            role="doctor",
            first_name="Vikram",
            last_name="Rao",
        )
        DoctorProfile.objects.create(
            user=cls.other_doc_user,
            doctor_id="DOC999",
            specialization="Ayurveda",
            department="Kayachikitsa",
            qualification="BAMS",
            experience_years=5,
        )

        cls.admin_user = User.objects.create_user(
            username="admin_perf_test",
            password="password123",
            role="admin",
            first_name="Admin",
            last_name="User",
        )

        cls.staff_user = User.objects.create_user(
            username="sched_perf_test",
            password="password123",
            role="scheduling_staff",
            first_name="Scheduling",
            last_name="Staff",
        )

        # Therapist Grade & 30 Active Therapists with weekly leaves
        cls.grade_senior, _ = TherapistGrade.objects.get_or_create(
            name="Senior Therapist",
            defaults={"display_order": 1, "is_active": True},
        )
        cls.female_therapists = []
        cls.male_therapists = []
        for idx in range(1, cls.NUM_THERAPISTS + 1):
            gender = "Female" if idx <= cls.NUM_THERAPISTS // 2 else "Male"
            t = TherapistMaster.objects.create(
                therapist_code=f"PERF_TH_{idx:02d}",
                therapist_name=f"Perf Therapist {idx:02d}",
                therapist_gender=gender,
                therapist_grade=cls.grade_senior,
                employee_code=f"EMP_PERF_{idx:02d}",
                is_bathing_therapist=(idx % 2 == 1),
                is_active=True,
            )
            TherapistLeaveMaster.objects.create(
                therapist=t,
                leave_day=(idx % 7),
                is_active=True,
            )
            if gender == "Female":
                cls.female_therapists.append(t)
            else:
                cls.male_therapists.append(t)

        # Staying Rooms, Patients, Repeated_Visitors, TherapyAllocations
        cls.patient_regs = []
        cls.hospital_regs = []
        for idx in range(1, cls.NUM_PATIENTS + 1):
            reg_no = f"80{idx:04d}"  # 6-digit IP patient registration number
            room_code = f"RM{idx:02d}"
            room_display = f"CT-{idx:02d}" if idx <= 15 else f"DLX-{idx:02d}"
            StayingRoom.objects.create(
                number=room_code,
                room_desc="Cottage" if idx <= 15 else "Deluxe",
                room_no=room_display,
                is_active=True,
            )

            gender = "Female" if idx % 2 == 0 else "Male"
            is_vip = (idx % 3 == 0)
            visits = 3 if idx % 2 == 0 else 1

            snap = PatientSnapshot.objects.create(
                pat_reg_no=reg_no,
                pat_name=f"Perf Patient {idx:02d}",
                pat_room_no=room_code,
                pat_age=str(30 + (idx % 40)),
                pat_sex=gender,
                is_vip=is_vip,
            )
            Repeated_Visitors.objects.create(
                register_number=int(reg_no),
                patient_name=snap.pat_name,
                total_visits=visits,
                is_vip=is_vip,
            )

            # First half belong to doc_user (DOC100), second half to other_doc_user (DOC999)
            is_primary_doc = idx <= cls.NUM_PATIENTS // 2
            TherapyAllocation.objects.create(
                patient=snap,
                therapy_code="TH_PERF",
                therapy_name="Abhyangam",
                from_date=today,
                to_date=today + timedelta(days=7),
                days=8,
                status="allocated",
                allocated_by=cls.doc_user if is_primary_doc else cls.other_doc_user,
            )

            cls.patient_regs.append(reg_no)
            cls.hospital_regs.append(
                _FakeRegistration(
                    pat_reg_no=int(reg_no),
                    pat_name=snap.pat_name,
                    pat_room_no=room_code,
                    pat_age=snap.pat_age,
                    pat_sex=gender,
                    doctcode="DOC100" if is_primary_doc else "DOC999",
                )
            )

        # Seed 20 active allowances + rosters for the Scheduling Preferred Therapists page
        # (5 with allow_preferred=True within team quota + 15 with allow_unpreferred=True)
        for idx in range(1, cls.NUM_ALLOWED + 1):
            reg_no = cls.patient_regs[idx - 1]
            allow_pref = idx <= 5
            al = DoctorPatientPreferenceAllowance.objects.create(
                doctor=cls.doc_user,
                doctor_code="DOC100",
                doctor_name="Dr. Ananya Menon",
                patient_reg_no=reg_no,
                patient_name=f"Perf Patient {idx:02d}",
                year=now.year,
                month=now.month,
                is_active=True,
                allow_preferred=allow_pref,
                allow_unpreferred=True,
            )

            pool = cls.female_therapists if idx % 2 == 0 else cls.male_therapists
            pref_pool = pool[:5] if allow_pref else []
            unpref_pool = pool[5:7]
            roster = PatientPreferredTherapistRoster.objects.create(
                patient_reg_no=reg_no,
                patient_name=f"Perf Patient {idx:02d}",
                allowance=al,
                therapist_codes=[t.therapist_code for t in pref_pool],
                unpreferred_therapist_codes=[t.therapist_code for t in unpref_pool],
                primary_bathing_therapist=pref_pool[0] if pref_pool else None,
                primary_bathing_code=pref_pool[0].therapist_code if pref_pool else None,
                secondary_bathing_therapist=pref_pool[2] if len(pref_pool) > 2 else None,
                secondary_bathing_code=pref_pool[2].therapist_code if len(pref_pool) > 2 else None,
                is_active=True,
                configured_by=cls.staff_user,
            )
            if pref_pool:
                roster.therapists.set(pref_pool)
            if unpref_pool:
                roster.unpreferred_therapists.set(unpref_pool)

    # ------------------------------------------------------------------
    # Page 1: Doctor "My Patients (VIP & Quota)" Page
    # ------------------------------------------------------------------

    def test_doctor_patients_vip_repeated_page_html_load_queries_and_latency(self):
        """
        Scenario 1: Initial HTML load of /sheduling/doctor-patients-vip-repeated/
        must execute bounded queries and render within 0.5s.
        """
        client = Client()
        client.force_login(self.doc_user)

        with patch("allocation_engine.core.primitives.patient_utils.is_patient_active", return_value=True), \
             patch("final_allocation.is_patient_active", return_value=True):
            start = time.perf_counter()
            with CaptureQueriesContext(connection) as queries:
                response = client.get(reverse("doctor_patients_vip_repeated"))
            elapsed = time.perf_counter() - start

        self.assertEqual(response.status_code, 200)
        self.assertLessEqual(
            len(queries),
            15,
            f"Doctor My Patients HTML view ran too many queries ({len(queries)} > 15).",
        )
        self.assertLess(
            elapsed,
            0.5,
            f"Doctor My Patients HTML view took too long: {elapsed:.3f}s",
        )

    def test_doctor_patients_vip_repeated_api_local_fallback_no_n_plus_one(self):
        """
        Scenario 2: Loading /sheduling/api/doctor-patients-vip-repeated/?filter=ALL&page=1&page_size=25
        with 40 active patients (offline/fallback hospital DB) must NOT trigger N+1 queries
        per patient across Repeated_Visitors, StayingRoom, PatientProfile, or treating-doctor
        lookups before pagination.
        """
        client = Client()
        client.force_login(self.admin_user)

        empty_qs = _FakeQuerySet([])
        with patch("allocation_engine.core.primitives.patient_utils.is_patient_active", return_value=True), \
             patch("final_allocation.is_patient_active", return_value=True), \
             patch("MySql_Data_pull.models.Registration.objects.using", return_value=empty_qs) as mock_reg_using, \
             patch("MySql_Data_pull.models.Treatment.objects.using", return_value=empty_qs) as mock_treat_using:
            start = time.perf_counter()
            with CaptureQueriesContext(connection) as queries:
                response = client.get(
                    f"{reverse('doctor_patients_vip_repeated_api')}?filter=ALL&page=1&page_size=25"
                )
            elapsed = time.perf_counter() - start

        self.assertEqual(response.status_code, 200)
        data = response.json()
        self.assertEqual(data["status"], "success")
        self.assertEqual(data["total"], self.NUM_PATIENTS)
        self.assertEqual(len(data["patients"]), 25)

        # Assert O(1) / bounded queries instead of O(N) per-patient queries (currently ~200+ queries)
        self.assertLessEqual(
            len(queries),
            25,
            f"get_doctor_patients_vip_repeated_api executed {len(queries)} SQL queries for "
            f"{self.NUM_PATIENTS} patients (N+1 query bottleneck detected).",
        )
        # External hospital DB lookups must not be repeated once per patient
        self.assertLessEqual(
            mock_reg_using.call_count + mock_treat_using.call_count,
            4,
            f"External DB .using() was called {mock_reg_using.call_count + mock_treat_using.call_count} "
            f"times (per-patient external lookup bottleneck).",
        )
        self.assertLess(
            elapsed,
            1.0,
            f"get_doctor_patients_vip_repeated_api took {elapsed:.3f}s (expected < 1.0s).",
        )

    def test_doctor_patients_vip_repeated_api_hospital_db_bulk_no_per_patient_lookups(self):
        """
        Scenario 3: Loading /sheduling/api/doctor-patients-vip-repeated/ when hospital DB
        returns 40 active IP patients (20 belonging to DOC100 and 20 to DOC999) must filter
        and enrich in bulk without calling per-patient treating-doctor resolution or
        pat_reg_nos_for_hospital_doctor for every patient.
        """
        client = Client()
        client.force_login(self.doc_user)

        reg_qs = _FakeQuerySet(self.hospital_regs)
        doc_qs = _FakeQuerySet([
            _FakeDoctorMaster("DOC100", "Ananya Menon"),
            _FakeDoctorMaster("DOC999", "Vikram Rao"),
        ])

        with patch("allocation_engine.core.primitives.patient_utils.is_patient_active", return_value=True), \
             patch("final_allocation.is_patient_active", return_value=True), \
             patch("MySql_Data_pull.models.Registration.objects.using", return_value=reg_qs), \
             patch("MySql_Data_pull.models.doctor_master.objects.using", return_value=doc_qs), \
             patch("MySql_Data_pull.models.Treatment.objects.using", return_value=_FakeQuerySet([])), \
             patch(
                 "Sheduling.preferred_therapist_service.resolve_treating_doctor_for_patient",
                 return_value=(self.other_doc_user, "DOC999", "Dr. Vikram Rao"),
             ) as mock_resolve_doc, \
             patch(
                 "Sheduling.hospital_doctor_lookup.pat_reg_nos_for_hospital_doctor",
                 return_value=[],
             ) as mock_pat_regs:
            start = time.perf_counter()
            with CaptureQueriesContext(connection) as queries:
                response = client.get(
                    f"{reverse('doctor_patients_vip_repeated_api')}?filter=ALL&page=1&page_size=25"
                )
            elapsed = time.perf_counter() - start

        self.assertEqual(response.status_code, 200)
        data = response.json()
        self.assertEqual(data["status"], "success")
        self.assertEqual(data["total"], self.NUM_PATIENTS // 2)

        # Must not call per-patient hospital lookups for the 20 other-doctor patients
        self.assertLessEqual(
            mock_resolve_doc.call_count,
            2,
            f"resolve_treating_doctor_for_patient called {mock_resolve_doc.call_count} times "
            f"even though doctcode was already bulk-fetched from Registration.",
        )
        self.assertLessEqual(
            mock_pat_regs.call_count,
            2,
            f"pat_reg_nos_for_hospital_doctor called {mock_pat_regs.call_count} times "
            f"inside per-patient loop.",
        )
        self.assertLessEqual(
            len(queries),
            25,
            f"get_doctor_patients_vip_repeated_api executed {len(queries)} SQL queries in hospital-DB mode.",
        )
        self.assertLess(
            elapsed,
            1.0,
            f"get_doctor_patients_vip_repeated_api (hospital DB mode) took {elapsed:.3f}s.",
        )

    # ------------------------------------------------------------------
    # Page 2: Scheduling "Therapist Preference Assignment" Page
    # ------------------------------------------------------------------

    def test_scheduling_preferred_therapists_page_html_load_queries_and_latency(self):
        """
        Scenario 4: Initial HTML load of /sheduling/scheduling/preferred-therapists/
        must execute bounded queries and render within 0.5s.
        """
        client = Client()
        client.force_login(self.staff_user)

        start = time.perf_counter()
        with CaptureQueriesContext(connection) as queries:
            response = client.get(reverse("scheduling_preferred_therapists"))
        elapsed = time.perf_counter() - start

        self.assertEqual(response.status_code, 200)
        self.assertLessEqual(
            len(queries),
            15,
            f"Scheduling Preferred Therapists HTML view ran {len(queries)} queries (> 15).",
        )
        self.assertLess(
            elapsed,
            0.5,
            f"Scheduling Preferred Therapists HTML view took {elapsed:.3f}s.",
        )

    def test_allowed_patients_preferred_therapists_api_no_n_plus_one_queries(self):
        """
        Scenario 5: Loading /sheduling/scheduling/api/allowed-patients-preferred-therapists/
        with 20 allowed patients (and rosters containing up to 5 preferred + 2 unpreferred
        therapists with leaves) must prefetch snapshots, rooms, VIP/repeated flags, rosters,
        therapists, and leaves in bulk instead of running O(patients * therapists) queries.
        """
        client = Client()
        client.force_login(self.staff_user)

        url = reverse("get_allowed_patients_preferred_therapists_api")
        empty_qs = _FakeQuerySet([])
        with patch("allocation_engine.core.primitives.patient_utils.is_patient_active", return_value=True), \
             patch("final_allocation.is_patient_active", return_value=True), \
             patch("MySql_Data_pull.models.Registration.objects.using", return_value=empty_qs):
            start = time.perf_counter()
            with CaptureQueriesContext(connection) as queries:
                response = client.get(url)
            elapsed = time.perf_counter() - start

        self.assertEqual(response.status_code, 200)
        data = response.json()
        self.assertEqual(data["status"], "success")
        self.assertEqual(len(data["patients"]), self.NUM_ALLOWED)

        # Currently runs ~200+ queries due to per-patient Snapshot/StayingRoom/Repeated_Visitors/
        # Roster/TherapistMaster queries and .leaves.filter(is_active=True) inside loops.
        self.assertLessEqual(
            len(queries),
            25,
            f"get_allowed_patients_preferred_therapists_api executed {len(queries)} SQL queries "
            f"for {self.NUM_ALLOWED} allowed patients (N+1 query bottleneck detected).",
        )
        self.assertLess(
            elapsed,
            2.0,
            f"get_allowed_patients_preferred_therapists_api took {elapsed:.3f}s (expected < 2.0s).",
        )

    def test_therapists_with_leaves_api_no_n_plus_one_leave_or_active_checks(self):
        """
        Scenario 6: Loading /sheduling/scheduling/api/therapists-with-leaves/ (called on
        initial load of the Scheduling Preferred Therapists page) with 30 therapists and 20
        active rosters must use prefetched leaves in memory (not t.leaves.filter(is_active=True))
        and avoid per-roster is_patient_active() loops.
        """
        client = Client()
        client.force_login(self.staff_user)

        with patch(
            "allocation_engine.core.primitives.patient_utils.is_patient_active",
            return_value=True,
        ) as mock_active:
            start = time.perf_counter()
            with CaptureQueriesContext(connection) as queries:
                response = client.get(
                    f"{reverse('get_therapists_with_leaves_api')}?patient_reg_no={self.patient_regs[0]}"
                )
            elapsed = time.perf_counter() - start

        self.assertEqual(response.status_code, 200)
        data = response.json()
        self.assertEqual(data["status"], "success")
        self.assertGreaterEqual(data["total"], self.NUM_THERAPISTS // 2)

        # Currently t.leaves.filter(is_active=True) executes 1 SQL query per therapist!
        self.assertLessEqual(
            len(queries),
            15,
            f"get_therapists_with_leaves_api executed {len(queries)} SQL queries for "
            f"{self.NUM_THERAPISTS} therapists (defeated prefetch_related via .leaves.filter).",
        )
        # Should bulk-check or avoid N separate active checks across rosters
        self.assertLessEqual(
            mock_active.call_count,
            1,
            f"is_patient_active called {mock_active.call_count} times in get_therapists_with_schedule_info.",
        )
        self.assertLess(
            elapsed,
            0.5,
            f"get_therapists_with_leaves_api took {elapsed:.3f}s (expected < 0.5s).",
        )
