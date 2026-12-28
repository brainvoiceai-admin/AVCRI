import json
from datetime import date, datetime, timedelta
from decimal import Decimal
from unittest.mock import patch

import pytest
from django.contrib.auth import get_user_model
from django.test import Client, TestCase
from django.utils import timezone

from authentication.models import Module, Role
from Patient.models import PatientHistory, Therapist, TreatmentRoom
from Sheduling.models import (
    Booking,
    BookingAssignment,
    PatientSnapshot,
    PrescriptionAllocation,
    TherapyAllocation,
)


class _FakeCursor:
    def __init__(self, handler):
        self._handler = handler
        self.description = None
        self._rows = []

    def execute(self, sql, params=None):
        cols, rows = self._handler(sql, params or [])
        self.description = [(c,) for c in cols] if cols else None
        self._rows = list(rows)

    def fetchall(self):
        return list(self._rows)

    def fetchone(self):
        return self._rows[0] if self._rows else None

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        return False


class _FakeConnection:
    def __init__(self, handler):
        self._handler = handler

    def cursor(self):
        return _FakeCursor(self._handler)


class _FakeConnections:
    def __init__(self, handlers):
        from django.db import connections as real_connections
        self._real = real_connections
        self._handlers = handlers

    def __getitem__(self, key):
        if key in self._handlers:
            val = self._handlers[key]
            if isinstance(val, Exception):
                raise val
            return _FakeConnection(val)
        return self._real[key]

    def __getattr__(self, name):
        return getattr(self._real, name)


@pytest.mark.django_db
class TestPatientPastHistoryAPIs(TestCase):
    def setUp(self):
        User = get_user_model()
        self.admin_user, _ = User.objects.get_or_create(
            username="past_hist_admin",
            defaults={"is_superuser": True, "is_staff": True, "role": "super_admin"},
        )
        self.client = Client()
        self.client.force_login(self.admin_user)

    # ------------------------------------------------------------------
    # Add Therapy -> /patient-history/
    # ------------------------------------------------------------------
    def test_therapy_history_loads_from_live_scheduling_excluding_current_visit_and_inactive(self):
        today = timezone.localdate()
        current_visit = today - timedelta(days=2)
        past_admit = date(2026, 6, 25)
        past_tdate = date(2026, 7, 20)

        def iptherapy_handler(sql, params):
            assert "[dbo].[Scheduling]" in sql
            # Returned rows: one from current visit (must be excluded),
            # two from previous visit (one bathing with trailing * on therapist name)
            return (
                ["TDate", "Therapy_Name", "Therapist_Name", "Therapist_Code", "Pat_Room_No", "TRoom_No", "Admit_Date", "Pat_Name"],
                [
                    (datetime.combine(today, datetime.min.time()), "*Manjal Kizhi", "Current Th*", "THP999", "CT-5", "TRC-5", datetime.combine(current_visit, datetime.min.time()), "KAVYA KESAVAN"),
                    (datetime.combine(past_tdate, datetime.min.time()), "*Navaradhara", "Sujatha*", "THP1301", "CT-19", "TRC-19", datetime.combine(past_admit, datetime.min.time()), "KAVYA KESAVAN"),
                    (datetime.combine(past_tdate, datetime.min.time()), "Navaradhara", "Janaki", "THP1339", "CT-19", "TRC-19", datetime.combine(past_admit, datetime.min.time()), "KAVYA KESAVAN"),
                ],
            )

        fake_conns = _FakeConnections({"iptherapy_db": iptherapy_handler})

        with (
            patch("Patient.views._get_patient_current_visit_info", return_value=(current_visit, "KAVYA KESAVAN")),
            patch("django.db.connections", fake_conns),
        ):
            res = self.client.get("/patient-history/?pat_reg_no=525062026")

        self.assertEqual(res.status_code, 200)
        body = res.json()
        self.assertEqual(body["previous_doa"], "25/06/2026")
        self.assertEqual(len(body["history"]), 2)
        dates = {row["date"] for row in body["history"]}
        self.assertEqual(dates, {past_tdate.isoformat()})
        # Trailing '*' on therapist_name stripped cleanly while treatment keeps '*' bathing marker
        sujatha = [r for r in body["history"] if r["therapist_code"] == "THP1301"][0]
        self.assertEqual(sujatha["therapist_name"], "Sujatha")
        self.assertTrue(sujatha["treatment"].startswith("*"))

    def test_therapy_history_falls_back_to_local_bookings_and_excludes_current_visit(self):
        today = timezone.localdate()
        current_visit = today - timedelta(days=1)
        past_date = today - timedelta(days=90)

        ps = PatientSnapshot.objects.create(pat_reg_no="7770012026", pat_name="LOCAL PAST PAT", pat_room_no="NR-10")
        room = TreatmentRoom.objects.create(room_no="TR-99")
        th = Therapist.objects.create(therapist_code="THP9001", therapist_name="Anitha", therapist_grade="Senior Therapist")

        past_alloc = TherapyAllocation.objects.create(
            patient=ps,
            therapy_code="TRY01",
            therapy_name="Abhyangam(1)",
            from_date=past_date,
            to_date=past_date,
            days=1,
            status="allocated",
        )
        past_booking = Booking.objects.create(
            allocation=past_alloc,
            date=past_date,
            room=room,
            status="scheduled",
            snapshot_therapy_name="Abhyangam(1)",
        )
        BookingAssignment.objects.create(
            booking=past_booking,
            therapist=th,
            role="Senior Therapist",
            status="assigned",
        )

        # Cancelled booking on past date should be ignored
        Booking.objects.create(
            allocation=past_alloc,
            date=past_date - timedelta(days=1),
            room=room,
            status="cancelled",
            snapshot_therapy_name="Cancelled Therapy",
        )

        # Current-visit allocation should be excluded from past history
        cur_alloc = TherapyAllocation.objects.create(
            patient=ps,
            therapy_code="TRY02",
            therapy_name="Current Visit Therapy",
            from_date=current_visit,
            to_date=today,
            days=2,
            status="allocated",
        )
        Booking.objects.create(
            allocation=cur_alloc,
            date=current_visit,
            room=room,
            status="scheduled",
            snapshot_therapy_name="Current Visit Therapy",
        )

        # Simulate iptherapy_db offline
        fake_conns = _FakeConnections({"iptherapy_db": RuntimeError("DB down")})

        with (
            patch("Patient.views._get_patient_current_visit_info", return_value=(current_visit, "LOCAL PAST PAT")),
            patch("django.db.connections", fake_conns),
        ):
            res = self.client.get("/patient-history/?pat_reg_no=7770012026")

        self.assertEqual(res.status_code, 200)
        body = res.json()
        self.assertEqual(len(body["history"]), 1)
        row = body["history"][0]
        self.assertEqual(row["date"], past_date.isoformat())
        self.assertEqual(row["treatment"], "Abhyangam(1)")
        self.assertEqual(row["therapist_name"], "Anitha")
        self.assertEqual(row["therapist_code"], "THP9001")
        self.assertEqual(row["t_room"], "TR-99")

    def test_therapy_history_deduplicates_patient_history_on_dates_covered_by_scheduling(self):
        today = timezone.localdate()
        current_visit = today
        same_past_date = date(2024, 12, 20)
        older_only_ph_date = date(2023, 5, 10)

        PatientHistory.objects.create(
            preg_no="428062019",
            pat_name="MEENAKSHI",
            date=same_past_date,
            treatment="*MK (1)both knees",
            therapist_name="VIJAYA",
            therapist_code="THP1190",
            room_no="NR-33",
            t_room="TR-15",
        )
        PatientHistory.objects.create(
            preg_no="428062019",
            pat_name="MEENAKSHI",
            date=older_only_ph_date,
            treatment="Old Legacy Treatment",
            therapist_name="LEELA",
            therapist_code="THP1001",
            room_no="NR-33",
            t_room="TR-12",
        )

        def iptherapy_handler(sql, params):
            return (
                ["TDate", "Therapy_Name", "Therapist_Name", "Therapist_Code", "Pat_Room_No", "TRoom_No", "Admit_Date", "Pat_Name"],
                [
                    (datetime.combine(same_past_date, datetime.min.time()), "*Manjal Kizhi (1)both knees", "Vijaya.M*", "THP1054", "NR-33", "TR-15", datetime(2024, 12, 6), "MEENAKSHI"),
                ],
            )

        fake_conns = _FakeConnections({"iptherapy_db": iptherapy_handler})

        with (
            patch("Patient.views._get_patient_current_visit_info", return_value=(current_visit, "MEENAKSHI")),
            patch("django.db.connections", fake_conns),
        ):
            res = self.client.get("/patient-history/?pat_reg_no=428062019")

        self.assertEqual(res.status_code, 200)
        body = res.json()
        # Same date from PatientHistory is NOT duplicated; older unique date IS preserved
        self.assertEqual(len(body["history"]), 2)
        treatments_by_date = {r["date"]: r["treatment"] for r in body["history"]}
        self.assertEqual(treatments_by_date[same_past_date.isoformat()], "*Manjal Kizhi (1)both knees")
        self.assertEqual(treatments_by_date[older_only_ph_date.isoformat()], "Old Legacy Treatment")

    # ------------------------------------------------------------------
    # Add Prescription -> /sheduling/prescription/api/previous-history/
    # ------------------------------------------------------------------
    def test_prescription_history_day1_returning_ip_with_single_past_doa_loads(self):
        """
        Returning IP patient admitted today (no rows yet for current visit in legacy DB)
        who has 1 previous visit in iptherapy_db.[dbo].[Prescription] MUST load that visit
        instead of returning empty.
        """
        today = timezone.localdate()
        past_doa = date(2025, 6, 16)
        past_rdate = date(2025, 6, 17)

        def therapy_handler(sql, params):
            if "[dbo].[Registration]" in sql:
                return ["pat_visit_date", "pat_name", "doctcode"], [(datetime.combine(today, datetime.min.time()), "LAKSHMY", "0012")]
            if "Doctor_Master" in sql or "doctor_master" in sql:
                return ["Doct_Code", "Doct_Name"], [("0012", "Dr. Naga Tanuja")]
            return [], []

        def iptherapy_handler(sql, params):
            if "[dbo].[Prescription]" in sql:
                # Verify string parameter is used (not int) so varchar column never overflows
                assert all(isinstance(p, str) for p in params)
                return (
                    ["Rdate", "Pat_Reg_No", "DOA", "Pres_Item_Seq", "Pres_Item_Seq1", "Pres_Item_Code",
                     "Pres_Item_Dosage", "Pres_Item_Uom", "Pres_Item_Usage", "Pres_Int_Ext",
                     "Pres_Time_Period", "Pres_Doc_Code", "Ingred", "Pat_Name"],
                    [
                        (datetime.combine(past_rdate, datetime.min.time()), "6113022019", datetime.combine(past_doa, datetime.min.time()),
                         Decimal("1"), Decimal("1"), Decimal("6015"), "15", "ml", "M/E", "Internal  ",
                         "7", "0012", "", "LAKSHMY"),
                    ],
                )
            if "[dbo].[item_Master]" in sql:
                return ["item_code", "item_name"], [("6015", "Drakshadi Kashayam   ")]
            return [], []

        fake_conns = _FakeConnections({"therapy_db": therapy_handler, "iptherapy_db": iptherapy_handler})

        with patch("django.db.connections", fake_conns):
            res = self.client.get("/sheduling/prescription/api/previous-history/?registration_no=6113022019")

        self.assertEqual(res.status_code, 200)
        body = res.json()
        self.assertTrue(body["success"])
        self.assertEqual(body["previous_doa"], "16/06/2025")
        self.assertEqual(body["doctor_name"], "Dr. Naga Tanuja")
        self.assertEqual(body["count"], 1)
        item = body["data"][0]["prescriptions"][0]["items"][0]
        self.assertEqual(item["item_name"], "Drakshadi Kashayam")
        self.assertEqual(item["int_ext"], "Internal")

    def test_prescription_history_day1_returning_ip_with_two_past_doas_picks_latest_past(self):
        """
        Returning IP patient with 2 past DOAs (2025-11-21 and 2024-07-30) and NO current-visit
        rows yet in legacy DB must pick 2025-11-21 (NOT skip to 2024-07-30).
        """
        today = timezone.localdate()

        def therapy_handler(sql, params):
            if "[dbo].[Registration]" in sql:
                return ["pat_visit_date", "pat_name", "doctcode"], [(datetime.combine(today, datetime.min.time()), "MEENAKSHI", "")]
            return [], []

        def iptherapy_handler(sql, params):
            if "[dbo].[Prescription]" in sql:
                return (
                    ["Rdate", "Pat_Reg_No", "DOA", "Pres_Item_Seq", "Pres_Item_Seq1", "Pres_Item_Code",
                     "Pres_Item_Dosage", "Pres_Item_Uom", "Pres_Item_Usage", "Pres_Int_Ext", "Ingred"],
                    [
                        (datetime(2025, 11, 22), "428062019", datetime(2025, 11, 21), 1, 1, 6015, "15", "ml", "M", "Internal", ""),
                        (datetime(2024, 7, 31), "428062019", datetime(2024, 7, 30), 1, 1, 6001, "10", "ml", "E", "Internal", ""),
                    ],
                )
            if "[dbo].[item_Master]" in sql:
                return ["item_code", "item_name"], [("6015", "Newer Visit Med"), ("6001", "Older Visit Med")]
            return [], []

        fake_conns = _FakeConnections({"therapy_db": therapy_handler, "iptherapy_db": iptherapy_handler})
        with patch("django.db.connections", fake_conns):
            res = self.client.get("/sheduling/prescription/api/previous-history/?registration_no=428062019")

        self.assertEqual(res.status_code, 200)
        body = res.json()
        self.assertEqual(body["previous_doa"], "21/11/2025")
        self.assertEqual(body["data"][0]["prescriptions"][0]["items"][0]["item_name"], "Newer Visit Med")

    def test_prescription_history_falls_back_to_local_prescription_allocations(self):
        today = timezone.localdate()
        current_visit = today - timedelta(days=1)
        past_visit_start = today - timedelta(days=120)
        past_visit_end = today - timedelta(days=100)

        ps = PatientSnapshot.objects.create(pat_reg_no="8880012026", pat_name="LOCAL RX PAT")
        # Previous visit allocation
        PrescriptionAllocation.objects.create(
            patient=ps,
            prescription_name="Prescription",
            items_groups=[
                {
                    "items": [
                        {"item_code": "6015", "item_name": "Drakshadi Kashayam"},
                        {"item_code": "6045", "item_name": "Maharasnadi Kashayam"},
                    ],
                    "dosage": "15",
                    "uno": "ml",
                    "ingredients": ["Ginger"],
                    "medication_usage": "Before food",
                }
            ],
            usage="M/E",
            scope="Internal",
            from_date=past_visit_start,
            to_date=past_visit_end,
            days=21,
            allocated_by=self.admin_user,
            status="draft",
        )
        # Current visit allocation (must be excluded)
        PrescriptionAllocation.objects.create(
            patient=ps,
            prescription_name="Prescription",
            items_groups=[{"items": [{"item_code": "9999", "item_name": "Current Med"}], "dosage": "1", "uno": "tab"}],
            usage="BT",
            scope="Internal",
            from_date=current_visit,
            to_date=today + timedelta(days=5),
            days=7,
            allocated_by=self.admin_user,
            status="draft",
        )

        def therapy_handler(sql, params):
            if "[dbo].[Registration]" in sql:
                return ["pat_visit_date", "pat_name", "doctcode"], [(datetime.combine(current_visit, datetime.min.time()), "LOCAL RX PAT", "")]
            return [], []

        fake_conns = _FakeConnections({
            "therapy_db": therapy_handler,
            "iptherapy_db": RuntimeError("iptherapy_db offline"),
        })

        with patch("django.db.connections", fake_conns):
            res = self.client.get("/sheduling/prescription/api/previous-history/?registration_no=8880012026")
            pdf_res = self.client.get("/sheduling/prescription/api/download-history/?registration_no=8880012026&format=pdf")
            xls_res = self.client.get("/sheduling/prescription/api/download-history/?registration_no=8880012026&format=excel")

        self.assertEqual(res.status_code, 200)
        body = res.json()
        self.assertTrue(body["success"])
        self.assertEqual(body["previous_doa"], past_visit_start.strftime("%d/%m/%Y"))
        self.assertEqual(body["count"], 1)
        items = body["data"][0]["prescriptions"][0]["items"]
        self.assertEqual([i["item_name"] for i in items], ["Drakshadi Kashayam", "Maharasnadi Kashayam"])
        self.assertEqual(items[0]["ingred"], "Ginger")
        self.assertIn("M/E", items[0]["usage"])
        self.assertEqual(items[0]["int_ext"], "Internal")

        # PDF and Excel downloads also work seamlessly for local-only history
        self.assertEqual(pdf_res.status_code, 200)
        self.assertEqual(pdf_res["Content-Type"], "application/pdf")
        self.assertEqual(xls_res.status_code, 200)
        self.assertIn("spreadsheetml", xls_res["Content-Type"])

    def test_prescription_history_loads_for_op_patient_with_single_past_doa(self):
        today = timezone.localdate()
        past_doa = today - timedelta(days=60)
        past_rdate = today - timedelta(days=55)

        def therapy_handler(sql, params):
            return [], []  # OP patient not in IP Registration table

        def iptherapy_handler(sql, params):
            if "[dbo].[Prescription]" in sql:
                return (
                    ["Rdate", "Pat_Reg_No", "DOA", "Pres_Item_Seq", "Pres_Item_Seq1", "Pres_Item_Code",
                     "Pres_Item_Dosage", "Pres_Item_Uom", "Pres_Item_Usage", "Pres_Int_Ext", "Ingred"],
                    [
                        (datetime.combine(today, datetime.min.time()), "20051", datetime.combine(past_doa, datetime.min.time()), 1, 1, 9001, "1", "tab", "BT", "Internal", ""),
                        (datetime.combine(past_rdate, datetime.min.time()), "20051", datetime.combine(past_doa, datetime.min.time()), 1, 1, 6015, "15", "ml", "M", "Internal", ""),
                    ],
                )
            if "[dbo].[item_Master]" in sql:
                return ["item_code", "item_name"], [("6015", "OP Past Kashayam"), ("9001", "Today OP Med")]
            return [], []

        fake_conns = _FakeConnections({"therapy_db": therapy_handler, "iptherapy_db": iptherapy_handler})
        with patch("django.db.connections", fake_conns):
            res = self.client.get("/sheduling/prescription/api/previous-history/?registration_no=20051")

        self.assertEqual(res.status_code, 200)
        body = res.json()
        self.assertTrue(body["success"])
        self.assertEqual(body["count"], 1)
        self.assertEqual(body["data"][0]["date"], past_rdate.isoformat())
        self.assertEqual(body["data"][0]["prescriptions"][0]["items"][0]["item_name"], "OP Past Kashayam")

    def test_prescription_history_permissions_allow_add_prescription_custom_role_and_return_json_errors(self):
        User = get_user_model()

        # 1. Unauthenticated returns JSON 401 (not HTML redirect)
        anon_client = Client()
        res_unauth = anon_client.get("/sheduling/prescription/api/previous-history/?registration_no=525062026")
        self.assertEqual(res_unauth.status_code, 401)
        self.assertFalse(res_unauth.json()["success"])

        # 2. Custom role granting ONLY add_prescription (base role='therapist') is allowed
        add_rx_mod, _ = Module.objects.get_or_create(
            name="add_prescription",
            defaults={"display_name": "Add Prescription", "url_name": "prescription_entry_page"},
        )
        custom_role, _ = Role.objects.get_or_create(
            name="test_rx_entry_only",
            defaults={"display_name": "Test Rx Entry Only"},
        )
        custom_role.modules.set([add_rx_mod])

        custom_user = User.objects.create_user(
            username="custom_rx_only_user",
            password="pw",
            role="therapist",
            custom_role=custom_role,
        )
        custom_client = Client()
        custom_client.force_login(custom_user)

        fake_conns = _FakeConnections({"therapy_db": RuntimeError("offline"), "iptherapy_db": RuntimeError("offline")})
        with patch("django.db.connections", fake_conns):
            res_ok = custom_client.get("/sheduling/prescription/api/previous-history/?registration_no=123456789")
        self.assertEqual(res_ok.status_code, 200)
        self.assertTrue(res_ok.json()["success"])

        # 3. User with neither role nor module gets JSON 403 (not HTML redirect)
        plain_therapist = User.objects.create_user(username="plain_th_no_rx", password="pw", role="therapist")
        th_client = Client()
        th_client.force_login(plain_therapist)
        res_forbid = th_client.get("/sheduling/prescription/api/previous-history/?registration_no=525062026")
        self.assertEqual(res_forbid.status_code, 403)
        self.assertFalse(res_forbid.json()["success"])

    def test_prescription_history_offline_fallback_excludes_ongoing_current_visit_cluster(self):
        today = timezone.localdate()
        past_start = today - timedelta(days=150)
        past_end = today - timedelta(days=120)
        ongoing_start = today - timedelta(days=4)
        ongoing_end = today + timedelta(days=15)

        ps = PatientSnapshot.objects.create(pat_reg_no="9990022026", pat_name="OFFLINE RETURNING PAT")
        PrescriptionAllocation.objects.create(
            patient=ps,
            prescription_name="Prescription",
            items_groups=[{"items": [{"item_code": "1001", "item_name": "Previous Visit Med"}], "dosage": "10", "uno": "ml"}],
            usage="M",
            scope="Internal",
            from_date=past_start,
            to_date=past_end,
            days=31,
            allocated_by=self.admin_user,
            status="draft",
        )
        PrescriptionAllocation.objects.create(
            patient=ps,
            prescription_name="Prescription",
            items_groups=[{"items": [{"item_code": "2002", "item_name": "Ongoing Current Med"}], "dosage": "1", "uno": "tab"}],
            usage="BT",
            scope="Internal",
            from_date=ongoing_start,
            to_date=ongoing_end,
            days=20,
            allocated_by=self.admin_user,
            status="draft",
        )

        # Both external DBs offline (so current_visit_date is None)
        fake_conns = _FakeConnections({
            "therapy_db": RuntimeError("offline"),
            "iptherapy_db": RuntimeError("offline"),
        })
        with patch("django.db.connections", fake_conns):
            res = self.client.get("/sheduling/prescription/api/previous-history/?registration_no=9990022026")

        self.assertEqual(res.status_code, 200)
        body = res.json()
        self.assertTrue(body["success"])
        self.assertEqual(body["previous_doa"], past_start.strftime("%d/%m/%Y"))
        self.assertEqual(body["count"], 1)
        self.assertEqual(body["data"][0]["prescriptions"][0]["items"][0]["item_name"], "Previous Visit Med")

    def test_entry_pages_render_history_modals_and_updated_scripts(self):
        r_th = self.client.get("/sheduling/therapy-entry/")
        self.assertEqual(r_th.status_code, 200)
        html_th = r_th.content.decode("utf-8")
        self.assertIn('id="view-history-btn"', html_th)
        self.assertIn('id="patient-history-modal-backdrop"', html_th)
        self.assertIn("updated_dash_therapy_entry.js?v=4.16", html_th)

        r_rx = self.client.get("/sheduling/prescriptions/")
        self.assertEqual(r_rx.status_code, 200)
        html_rx = r_rx.content.decode("utf-8")
        self.assertIn('id="past-history-btn"', html_rx)
        self.assertIn('id="history-modal-backdrop"', html_rx)
        self.assertIn("updated_dash_prescription_entry.js?v=11.12", html_rx)

