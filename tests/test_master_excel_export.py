from datetime import time
from decimal import Decimal
from io import BytesIO

import openpyxl
from django.test import TestCase
from django.urls import reverse

from Patient.models import Floor, RoomName, TreatmentRoom
from authentication.models import CustomUser, Module, Role
from masters.models import (
    IngredientMaster,
    ItemGroup,
    ItemMaster,
    NurseMaster,
    NurseTreatmentMaster,
    OilClass,
    PrescriptionScope,
    PrescriptionTime,
    PrescriptionUsage,
    Procured,
    ShiftMaster,
    ShiftSlotMapping,
    SlotMaster,
    TherapistGrade,
    TherapistMaster,
    TherapyGroup,
    TherapyMaster,
    UnitNo,
    UsageType,
)


XLSX_MIME = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"

ALL_MASTER_SPECS = [
    # (master_type, manage_url_name, expected_first_header, expected_sample_value)
    ("therapy", "therapy_master_manage", "Therapy Code", "THE001"),
    ("therapy_group", "therapy_group_manage", "Group Name", "Panchakarma"),
    ("item", "item_master_manage", "Item Code", "0001"),
    ("item_group", "item_group_manage", "Group Name", "Medicated Oils"),
    ("slot", "slot_master_manage", "Slot Number", 1),
    ("shift", "shift_master_manage", "Shift Name", "Morning Shift"),
    ("ingredient", "ingredient_master_manage", "Ingredient Code", "ING001"),
    ("treatment_room", "treatment_room_master_manage", "Room No", "TR-101"),
    ("therapist", "therapist_master_manage", "Therapist Code", "TH001"),
    ("therapist_grade", "therapistgrade_manage", "Grade Name", "Senior"),
    ("nurse_treatment", "nursetreatment_manage", "Treatment Code", "NT001"),
    ("nurse_master", "nursemaster_manage", "Nurse Code", "NUR001"),
    ("procured", "procured_manage", "Name", "IP Pharmacy"),
    ("oil_class", "oilclass_manage", "Name", "Sesame Oil"),
    ("usage_type", "usagetype_manage", "Name", "Internal"),
    ("prescription_usage", "prescriptionusage_manage", "Name", "Oral"),
    ("prescription_time", "prestime_manage", "Name", "Morning 8 AM"),
    ("prescription_scope", "prescope_manage", "Name", "Internal (IP)"),
    ("unit_no", "unit_list", "Unit Name", "ml"),
    ("room_name", "roomname_manage", "Room Name", "Therapy Room A"),
    ("floor", "floor_manage", "Floor Name", "Ground Floor"),
]


class MasterExcelExportTests(TestCase):
    def setUp(self):
        self.super_admin = CustomUser.objects.create_user(
            username="export_superadmin",
            email="export_superadmin@example.com",
            password="Password@123",
            role="super_admin",
            is_staff=True,
            is_superuser=True,
        )
        self.scheduling_role, _ = Role.objects.get_or_create(
            name="scheduling_staff",
            defaults={"display_name": "Scheduling Team", "is_active": True},
        )
        self.scheduling_user = CustomUser.objects.create_user(
            username="export_scheduler",
            email="export_scheduler@example.com",
            password="Password@123",
            role="scheduling_staff",
        )

    def _seed_all_masters(self):
        t_group = TherapyGroup.objects.create(name="Panchakarma", is_active=True)
        TherapyMaster.objects.create(
            therapy_code="THE001",
            therapy_name="Abhyanga",
            therapy_group=t_group,
            therapy_category="Medium",
            therapy_duration="45 min",
            bathing_required="Yes",
            treatment_room_required="Yes",
            cost_of_therapy=Decimal("750.00"),
            patient_type="IP",
            no_of_senior_therapist=1,
            is_active=True,
        )

        unit_ml = UnitNo.objects.create(unit_name="ml", is_active=True)
        procured_ip = Procured.objects.create(name="IP Pharmacy", is_active=True)

        i_group = ItemGroup.objects.create(name="Medicated Oils", is_active=True)
        ItemMaster.objects.create(
            item_name="Dhanwantharam Thailam",
            item_group=i_group,
            umo=unit_ml,
            min_quantity=10,
            max_quantity=100,
            procured_from=procured_ip,
            is_active=True,
        )

        slot = SlotMaster.objects.create(
            slot_number=1,
            slot_time=time(8, 30),
            slot_name="Slot 1",
            is_vasthi_slot=True,
            is_active=True,
        )
        shift = ShiftMaster.objects.create(shift_name="Morning Shift", is_active=True)
        ShiftSlotMapping.objects.create(shift=shift, slot=slot, is_active=True)

        IngredientMaster.objects.create(
            ingredient_code="ING001",
            ingredient_name="Ashwagandha",
            description="Root extract",
            is_active=True,
        )

        floor = Floor.objects.create(name="Ground Floor", is_active=True)
        room_name = RoomName.objects.create(name="Therapy Room A", is_active=True)
        TreatmentRoom.objects.create(
            room_no="TR-101",
            room_name=room_name,
            floor_master=floor,
            floor="Ground Floor",
            tr_code="TR101",
            description="Main room",
            is_steam_room=True,
            is_wheelchair_accessible=True,
            is_active=True,
        )

        grade = TherapistGrade.objects.create(name="Senior", display_order=1, is_active=True)
        therapist = TherapistMaster.objects.create(
            therapist_code="TH001",
            therapist_name="Arjun Kumar",
            therapist_grade=grade,
            employee_code="EMP001",
            therapist_gender="Male",
            is_bathing_therapist=True,
            is_active=True,
        )
        from masters.models import TherapistShiftMapping
        TherapistShiftMapping.objects.create(therapist=therapist, shift=shift, is_active=True)

        NurseTreatmentMaster.objects.create(
            treatment_code="NT001",
            name="Dressing",
            number_of_nurse_required=1,
            is_active=True,
        )
        NurseMaster.objects.create(
            nurse_code="NUR001",
            nurse_name="Meera Nair",
            designation="Staff Nurse",
            is_active=True,
        )

        OilClass.objects.create(name="Sesame Oil", is_active=True)
        UsageType.objects.create(name="Internal", is_active=True)
        PrescriptionUsage.objects.create(name="Oral", order_no=1, is_active=True)
        PrescriptionTime.objects.create(name="Morning 8 AM", order_no=1, is_active=True)
        PrescriptionScope.objects.create(name="Internal (IP)", is_active=True)

    def _load_workbook_from_response(self, response):
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response["Content-Type"], XLSX_MIME)
        disposition = response.get("Content-Disposition", "")
        self.assertIn("attachment;", disposition)
        self.assertIn(".xlsx", disposition)
        wb = openpyxl.load_workbook(BytesIO(response.content))
        return wb.active

    def test_all_21_masters_export_cleanly_when_empty(self):
        self.client.force_login(self.super_admin)
        for master_type, _, expected_first_header, _ in ALL_MASTER_SPECS:
            with self.subTest(master_type=master_type):
                url = reverse("export_master_excel", args=[master_type])
                response = self.client.get(url)
                ws = self._load_workbook_from_response(response)
                self.assertEqual(ws.cell(row=1, column=1).value, expected_first_header)
                self.assertEqual(ws.max_row, 1)
                self.assertEqual(ws.freeze_panes, "A2")

    def test_all_21_masters_export_populated_data(self):
        self._seed_all_masters()
        self.client.force_login(self.super_admin)

        for master_type, _, expected_first_header, expected_sample_value in ALL_MASTER_SPECS:
            with self.subTest(master_type=master_type):
                url = reverse("export_master_excel", args=[master_type])
                response = self.client.get(url)
                ws = self._load_workbook_from_response(response)
                self.assertEqual(ws.cell(row=1, column=1).value, expected_first_header)
                self.assertGreaterEqual(ws.max_row, 2)
                first_col_values = [ws.cell(row=r, column=1).value for r in range(2, ws.max_row + 1)]
                self.assertIn(expected_sample_value, first_col_values)

    def test_therapist_legacy_export_endpoint_backward_compatible(self):
        self.client.force_login(self.super_admin)
        url = reverse("therapist_master_export_excel")

        # Empty table should not crash
        ws_empty = self._load_workbook_from_response(self.client.get(url))
        self.assertEqual(ws_empty.cell(row=1, column=1).value, "Therapist Code")
        self.assertEqual(ws_empty.max_row, 1)

        # Populated table
        self._seed_all_masters()
        ws_full = self._load_workbook_from_response(self.client.get(url))
        self.assertEqual(ws_full.cell(row=2, column=1).value, "TH001")
        self.assertEqual(ws_full.cell(row=2, column=2).value, "Arjun Kumar")
        headers = [ws_full.cell(row=1, column=c).value for c in range(1, ws_full.max_column + 1)]
        self.assertIn("Shift", headers)
        shift_col = headers.index("Shift") + 1
        self.assertEqual(ws_full.cell(row=2, column=shift_col).value, "Morning Shift")

    def test_aliases_export_valid_workbooks(self):
        self._seed_all_masters()
        self.client.force_login(self.super_admin)
        for alias, expected_header in [
            ("therapymaster", "Therapy Code"),
            ("treatmentroom", "Room No"),
            ("unitno", "Unit Name"),
            ("roomname", "Room Name"),
        ]:
            with self.subTest(alias=alias):
                ws = self._load_workbook_from_response(
                    self.client.get(reverse("export_master_excel", args=[alias]))
                )
                self.assertEqual(ws.cell(row=1, column=1).value, expected_header)

    def test_all_master_manage_pages_and_dashboard_render_excel_download_button(self):
        self.client.force_login(self.super_admin)
        for master_type, manage_url_name, _, _ in ALL_MASTER_SPECS:
            with self.subTest(manage_url_name=manage_url_name):
                response = self.client.get(reverse(manage_url_name))
                self.assertEqual(response.status_code, 200)
                if master_type == "therapist":
                    expected_href = reverse("therapist_master_export_excel")
                else:
                    expected_href = reverse("export_master_excel", args=[master_type])
                self.assertContains(response, expected_href)

        dashboard_resp = self.client.get(reverse("master_management_dashboard"))
        self.assertEqual(dashboard_resp.status_code, 200)
        self.assertContains(dashboard_resp, reverse("export_master_excel", args=["therapy"]))
        self.assertContains(dashboard_resp, reverse("export_master_excel", args=["treatment_room"]))

    def test_rbac_enforcement_for_scheduling_team(self):
        self._seed_all_masters()
        therapy_export_url = reverse("export_master_excel", args=["therapy"])
        item_export_url = reverse("export_master_excel", args=["item"])
        procured_export_url = reverse("export_master_excel", args=["procured"])

        # Unauthenticated redirects to login
        anon_resp = self.client.get(therapy_export_url)
        self.assertEqual(anon_resp.status_code, 302)

        # Scheduling Team without any module assigned -> 403
        self.client.force_login(self.scheduling_user)
        self.assertEqual(self.client.get(therapy_export_url).status_code, 403)
        self.assertEqual(self.client.get(item_export_url).status_code, 403)

        # Grant only therapy_master_manage -> therapy export succeeds, item export still 403
        therapy_mod, _ = Module.objects.get_or_create(
            name="therapy_master_manage",
            defaults={"display_name": "Therapy Master", "is_active": True},
        )
        self.scheduling_role.modules.add(therapy_mod)

        ws = self._load_workbook_from_response(self.client.get(therapy_export_url))
        self.assertEqual(ws.cell(row=2, column=1).value, "THE001")
        self.assertEqual(self.client.get(item_export_url).status_code, 403)

        # Grant master_tables -> procured export succeeds
        mt_mod, _ = Module.objects.get_or_create(
            name="master_tables",
            defaults={"display_name": "Master Tables", "is_active": True},
        )
        self.scheduling_role.modules.add(mt_mod)
        ws_proc = self._load_workbook_from_response(self.client.get(procured_export_url))
        self.assertEqual(ws_proc.cell(row=2, column=1).value, "IP Pharmacy")

        # Grant master_management_dashboard -> all master exports succeed
        dash_mod, _ = Module.objects.get_or_create(
            name="master_management_dashboard",
            defaults={"display_name": "Master Dashboard", "is_active": True},
        )
        self.scheduling_role.modules.add(dash_mod)
        ws_item = self._load_workbook_from_response(self.client.get(item_export_url))
        self.assertEqual(ws_item.cell(row=2, column=1).value, "0001")
        self.assertEqual(ws_item.cell(row=2, column=4).value, "ml")
        self.assertEqual(ws_item.cell(row=2, column=7).value, "IP Pharmacy")

    def test_invalid_master_type_returns_400_or_403(self):
        bad_url = reverse("export_master_excel", args=["nonexistent_master"])

        self.client.force_login(self.scheduling_user)
        self.assertEqual(self.client.get(bad_url).status_code, 403)

        self.client.force_login(self.super_admin)
        self.assertEqual(self.client.get(bad_url).status_code, 400)
