"""
Regression Test Suite: Role-Based Module Access for Masters & Features.

Verifies the client-reported bug fix:
When a Super Admin enables Master modules (e.g. Treatment Room Master, Slot Master,
Therapy Master, Shift Master, Therapist Master, Nurse/RoomName/Floor Masters,
Master Management Dashboard) or Feature modules (Therapist Distribution, Therapy
Audit Log, Audit Log, Demand Prediction) on the Scheduling Team role (`sheduling team`
or `scheduling_staff`), Scheduling Team users can immediately access those pages and
perform CRUD/toggle/export/template/API actions WITHOUT being promoted to `super_admin`
and WITHOUT receiving "Access Denied: Super admin privileges required.".

Also verifies:
- Granular least-privilege enforcement (unassigned masters/features return 403).
- Super Admin System Settings (Role Management, User Role Assignment, Module Management)
  remain strictly restricted to `super_admin`.
- `Patient_dashboard` is no longer blocked by an orphaned `@super_admin_required`.
"""

import json
from datetime import time
from django.contrib.auth import get_user_model
from django.test import TestCase, Client
from django.urls import reverse

from authentication.models import Module, NavSection, Role
from masters.models import (
    SlotMaster,
    ShiftMaster,
    TherapistGrade,
    TherapistMaster,
    TherapyMaster,
    OilClass,
    Procured,
    NurseTreatmentMaster,
)
from Patient.models import TreatmentRoom, RoomName, Floor

User = get_user_model()


class TestRoleModuleMasterAndFeatureAccess(TestCase):
    def setUp(self):
        # Create all relevant Module records
        module_specs = [
            ("master_management_dashboard", "Master Management", "master_management_dashboard", "/Masters/dashboard/"),
            ("therapy_master_manage", "Therapy Master", "therapy_master_manage", "/Masters/therapy/"),
            ("item_master_manage", "Item Master", "item_master_manage", "/Masters/items/"),
            ("slot_master_manage", "Slot Master", "slot_master_manage", "/Masters/slots/"),
            ("shift_master_manage", "Shift Master", "shift_master_manage", "/Masters/shifts/"),
            ("therapist_master_manage", "Therapist Master", "therapist_master_manage", "/Masters/therapists/"),
            ("treatment_room_master_manage", "Treatment Room Master", "treatment_room_master_manage", "/Masters/treatment-rooms/"),
            ("nursetreatment_manage", "Nurse Treatment Master", "nursetreatment_manage", "/Masters/nurse-treatments/"),
            ("nursemaster_manage", "Nurse Master", "nursemaster_manage", "/Masters/nurses/"),
            ("roomname_manage", "Room Name Master", "roomname_manage", "/Masters/room-names/"),
            ("floor_manage", "Floor Master", "floor_manage", "/Masters/floors/"),
            ("oilclass_manage", "Oil Classes", "oilclass_manage", "/Masters/oils/"),
            ("procured_manage", "Procurement Sources", "procured_manage", "/Masters/procured"),
            ("therapist_difficulty_dashboard", "Therapist Distribution", "therapist_difficulty_dashboard", "/sheduling/therapist-difficulty/"),
            ("Therapy_Audit_Log", "Therapy Audit Log", "Therapy_Audit_Log", "/authentication/Therapy_Audit_Log/dashboard/"),
            ("audit_log", "Audit Log", "Audit_Log", "/authentication/Audit_Log/dashboard/"),
            ("user_management", "User Management", "Manage_user", "/authentication/Manage_user/dashboard/"),
            ("demand_prediction", "Demand Prediction", "predictor:prediction_dashboard", "/predictor/dashboard/"),
            ("therapy_scheduling", "Therapy Scheduling", "scheduling_dashboard", "/sheduling/scheduling/"),
        ]
        self.modules = {}
        for name, display, url_name, url_path in module_specs:
            mod, _ = Module.objects.get_or_create(
                name=name,
                defaults={
                    "display_name": display,
                    "url_name": url_name,
                    "url_path": url_path,
                    "is_active": True,
                },
            )
            mod.is_active = True
            mod.save()
            self.modules[name] = mod

        # Roles
        self.sched_team_role, _ = Role.objects.get_or_create(
            name="sheduling team",
            defaults={"display_name": "Scheduling Team", "is_active": True},
        )
        self.sched_team_role.is_active = True
        self.sched_team_role.save()
        self.sched_team_role.modules.set([self.modules["therapy_scheduling"]])

        self.default_sched_role, _ = Role.objects.get_or_create(
            name="scheduling_staff",
            defaults={"display_name": "Scheduling Staff", "is_active": True},
        )
        self.default_sched_role.is_active = True
        self.default_sched_role.save()
        self.default_sched_role.modules.set([self.modules["therapy_scheduling"]])

        # Users
        self.super_admin = User.objects.create_user(
            username="rbac_super_admin",
            password="pass123",
            role="super_admin",
            is_staff=True,
            is_superuser=True,
        )
        self.sched_user = User.objects.create_user(
            username="rbac_sched_team_user",
            password="pass123",
            role="scheduling_staff",
            custom_role=self.sched_team_role,
        )
        self.sched_default_user = User.objects.create_user(
            username="rbac_sched_default_user",
            password="pass123",
            role="scheduling_staff",
            custom_role=None,
        )
        self.patient_user = User.objects.create_user(
            username="rbac_patient_user",
            password="pass123",
            role="patient",
        )

        # Master fixtures for toggle / enable / disable / export tests
        self.slot = SlotMaster.objects.create(
            slot_number=77,
            slot_time=time(8, 30),
            slot_name="08:30 AM Test",
            is_active=True,
            is_vasthi_slot=False,
            is_vamanam_slot=False,
        )
        self.shift = ShiftMaster.objects.create(
            shift_name="RBAC Morning Shift",
            is_active=True,
        )
        self.therapy = TherapyMaster.objects.create(
            therapy_code="THEB_RBAC_1",
            therapy_name="RBAC Test Therapy",
            therapy_category="Medium",
            therapy_duration="45",
            bathing_required="No",
            treatment_room_required="Yes",
            no_of_senior_therapist=1,
            total_no_of_therapist=1,
            is_vasthi=False,
            is_dhara_pizhichil=False,
            is_active=True,
        )
        self.room_name = RoomName.objects.create(name="RBAC Room 1", is_active=True)
        self.floor = Floor.objects.create(name="RBAC Floor G", is_active=True)
        self.room = TreatmentRoom.objects.create(
            room_no="TR-RBAC-1",
            room_name=self.room_name,
            floor="G",
            is_active=True,
            is_steam_room=False,
            is_vamanam_room=False,
            is_wheelchair_accessible=False,
        )
        self.grade, _ = TherapistGrade.objects.get_or_create(
            name="Senior Therapist", defaults={"display_order": 1, "is_active": True}
        )
        self.therapist = TherapistMaster.objects.create(
            therapist_code="TH_RBAC_1",
            therapist_name="RBAC Therapist",
            therapist_gender="Male",
            therapist_grade=self.grade,
            employee_code="EMP_RBAC_1",
            is_helping_therapist=False,
            is_active=True,
        )
        self.oil = OilClass.objects.create(name="RBAC Oil", is_active=True)
        self.procured = Procured.objects.create(name="RBAC Source", is_active=True)
        self.nurse_tx = NurseTreatmentMaster.objects.create(
            treatment_code="NT_RBAC_1",
            name="RBAC Nurse Tx",
            is_active=True,
        )

        self.admin_client = Client()
        self.admin_client.force_login(self.super_admin)

        self.sched_client = Client()
        self.sched_client.force_login(self.sched_user)

    def _assign_modules_via_edit_role(self, role, module_names):
        """Use the real Super Admin edit_role endpoint to enable modules on a role."""
        mod_ids = [str(self.modules[name].id) for name in module_names]
        resp = self.admin_client.post(
            reverse("authentication:edit_role", args=[role.id]),
            {
                "name": role.name,
                "display_name": role.display_name,
                "description": role.description,
                "is_active": "on",
                "modules": mod_ids,
            },
        )
        self.assertEqual(resp.status_code, 302, "edit_role should succeed and redirect")

    def test_unassigned_masters_and_features_are_denied_for_scheduling_team(self):
        """Before enabling masters/features on the Scheduling Team role, access is denied (403)."""
        denied_urls = [
            reverse("treatment_room_master_manage"),
            reverse("slot_master_manage"),
            reverse("therapy_master_manage"),
            reverse("shift_master_manage"),
            reverse("therapist_master_manage"),
            reverse("nursetreatment_manage"),
            reverse("nursemaster_manage"),
            reverse("roomname_manage"),
            reverse("floor_manage"),
            reverse("master_management_dashboard"),
            reverse("therapist_difficulty_dashboard"),
            reverse("therapist_difficulty_data"),
            reverse("authentication:Therapy_Audit_Log"),
            reverse("authentication:Audit_Log"),
            reverse("predictor:prediction_dashboard"),
            reverse("download_master_template", args=["therapy"]),
        ]
        for url in denied_urls:
            resp = self.sched_client.get(url)
            self.assertEqual(resp.status_code, 403, f"Expected 403 for unassigned URL {url}, got {resp.status_code}")
            self.assertNotIn(
                b"Super admin privileges required",
                resp.content,
                f"URL {url} must enforce module permission, not hardcoded super_admin_required",
            )

    def test_enabling_masters_on_scheduling_team_grants_full_master_access_without_super_admin(self):
        """
        Core client bug regression:
        Super Admin enables specific masters via Role Management (`edit_role`) for
        `sheduling team`. Scheduling Team user immediately gets full access to list,
        enable/disable, toggle, export, template download, and API actions on those
        masters WITHOUT needing `super_admin` role.
        """
        enabled_masters = [
            "therapy_scheduling",
            "treatment_room_master_manage",
            "slot_master_manage",
            "therapy_master_manage",
            "shift_master_manage",
            "therapist_master_manage",
            "nursetreatment_manage",
            "nursemaster_manage",
            "roomname_manage",
            "floor_manage",
            "oilclass_manage",
            "procured_manage",
        ]
        self._assign_modules_via_edit_role(self.sched_team_role, enabled_masters)

        # Confirm user is STILL scheduling_staff (NOT super_admin)
        self.sched_user.refresh_from_db()
        self.assertEqual(self.sched_user.role, "scheduling_staff")

        # 1. All enabled master list pages return 200
        for url_name in (
            "treatment_room_master_manage",
            "slot_master_manage",
            "therapy_master_manage",
            "shift_master_manage",
            "therapist_master_manage",
            "nursetreatment_manage",
            "nursemaster_manage",
            "roomname_manage",
            "floor_manage",
            "oilclass_manage",
            "procured_manage",
        ):
            resp = self.sched_client.get(reverse(url_name))
            self.assertEqual(resp.status_code, 200, f"Enabled master {url_name} returned {resp.status_code}")

        # 2. All previously @super_admin_required toggles & actions now work (200 / 302)
        resp_steam = self.sched_client.post(
            reverse("treatment_room_master_toggle_steam", args=[self.room.pk]),
            HTTP_X_REQUESTED_WITH="XMLHttpRequest",
        )
        self.assertEqual(resp_steam.status_code, 200)
        self.room.refresh_from_db()
        self.assertTrue(self.room.is_steam_room)

        resp_wc = self.sched_client.post(
            reverse("treatment_room_master_toggle_wheelchair", args=[self.room.pk]),
            HTTP_X_REQUESTED_WITH="XMLHttpRequest",
        )
        self.assertEqual(resp_wc.status_code, 200)
        self.room.refresh_from_db()
        self.assertTrue(self.room.is_wheelchair_accessible)

        resp_vasthi_slot = self.sched_client.post(
            reverse("slot_master_toggle_vasthi", args=[self.slot.pk]),
            HTTP_X_REQUESTED_WITH="XMLHttpRequest",
        )
        self.assertEqual(resp_vasthi_slot.status_code, 200)
        self.slot.refresh_from_db()
        self.assertTrue(self.slot.is_vasthi_slot)

        resp_dp = self.sched_client.post(
            reverse("therapy_master_toggle_dhara_pizhichil", args=[self.therapy.pk]),
            HTTP_X_REQUESTED_WITH="XMLHttpRequest",
        )
        self.assertEqual(resp_dp.status_code, 200)
        self.therapy.refresh_from_db()
        self.assertTrue(self.therapy.is_dhara_pizhichil)

        resp_shift_dis = self.sched_client.get(reverse("shift_master_disable", args=[self.shift.pk]))
        self.assertEqual(resp_shift_dis.status_code, 302)
        self.shift.refresh_from_db()
        self.assertFalse(self.shift.is_active)

        resp_shift_en = self.sched_client.get(reverse("shift_master_enable", args=[self.shift.pk]))
        self.assertEqual(resp_shift_en.status_code, 302)
        self.shift.refresh_from_db()
        self.assertTrue(self.shift.is_active)

        resp_helping = self.sched_client.post(
            reverse("therapist_master_toggle_helping", args=[self.therapist.pk]),
            HTTP_X_REQUESTED_WITH="XMLHttpRequest",
        )
        self.assertEqual(resp_helping.status_code, 200)
        self.therapist.refresh_from_db()
        self.assertTrue(self.therapist.is_helping_therapist)

        resp_export = self.sched_client.get(reverse("therapist_master_export_excel"))
        self.assertEqual(resp_export.status_code, 200)

        resp_tpl = self.sched_client.get(reverse("download_master_template", args=["treatment_room"]))
        self.assertEqual(resp_tpl.status_code, 200)

        resp_oil_dis = self.sched_client.get(reverse("oilclass_disable", args=[self.oil.pk]))
        self.assertEqual(resp_oil_dis.status_code, 302)
        self.oil.refresh_from_db()
        self.assertFalse(self.oil.is_active)

        resp_nt_dis = self.sched_client.get(reverse("nursetreatment_disable", args=[self.nurse_tx.pk]))
        self.assertEqual(resp_nt_dis.status_code, 302)

        # 3. Granular RBAC: item_master_manage was NOT enabled -> still 403!
        self.assertEqual(self.sched_client.get(reverse("item_master_manage")).status_code, 403)
        self.assertEqual(
            self.sched_client.get(reverse("download_master_template", args=["item"])).status_code,
            403,
        )
        resp_create_item = self.sched_client.post(
            reverse("create_master_item"),
            data=json.dumps({"type": "item", "item_name": "Unauthorized Oil"}),
            content_type="application/json",
        )
        self.assertEqual(resp_create_item.status_code, 403)

        # 4. Super Admin System Settings MUST remain locked to super_admin only!
        for admin_only_url in (
            reverse("authentication:role_management"),
            reverse("authentication:user_role_assignment"),
            reverse("authentication:module_management"),
            reverse("authentication:nav_section_management"),
        ):
            r = self.sched_client.get(admin_only_url)
            self.assertEqual(r.status_code, 403, f"System Settings {admin_only_url} must remain super_admin only")

    def test_enabling_features_on_scheduling_team_grants_access_without_super_admin(self):
        """
        Enabling feature modules (Therapist Distribution, Therapy Audit Log,
        Audit Log, Demand Prediction, Master Management Dashboard) reflects
        immediately for Scheduling Team users.
        """
        self._assign_modules_via_edit_role(
            self.sched_team_role,
            [
                "therapy_scheduling",
                "therapist_difficulty_dashboard",
                "Therapy_Audit_Log",
                "audit_log",
                "demand_prediction",
                "master_management_dashboard",
            ],
        )

        # Therapist Distribution dashboard + JSON data API
        self.assertEqual(self.sched_client.get(reverse("therapist_difficulty_dashboard")).status_code, 200)
        resp_diff_api = self.sched_client.get(reverse("therapist_difficulty_data"))
        self.assertEqual(resp_diff_api.status_code, 200)

        # Audit Logs + APIs
        self.assertEqual(self.sched_client.get(reverse("authentication:Therapy_Audit_Log")).status_code, 200)
        self.assertEqual(self.sched_client.get(reverse("authentication:therapy_audit_log_api")).status_code, 200)
        self.assertEqual(self.sched_client.get(reverse("authentication:Audit_Log")).status_code, 200)
        self.assertEqual(self.sched_client.get(reverse("authentication:audit_log_api")).status_code, 200)

        # Demand Prediction
        self.assertEqual(self.sched_client.get(reverse("predictor:prediction_dashboard")).status_code, 200)

        # Master Management Dashboard + navigating to master pages under it
        dash_resp = self.sched_client.get(reverse("master_management_dashboard"))
        self.assertEqual(dash_resp.status_code, 200)
        self.assertNotIn(b"Django Admin", dash_resp.content)
        self.assertEqual(self.sched_client.get(reverse("treatment_room_master_manage")).status_code, 200)

        # Still cannot open Role Management (super_admin only)
        self.assertEqual(self.sched_client.get(reverse("authentication:role_management")).status_code, 403)

    def test_default_scheduling_staff_role_without_custom_role_reflects_enabled_modules(self):
        """
        Users with role='scheduling_staff' and custom_role=None use Role(name='scheduling_staff').
        Enabling a master on that Role immediately grants access.
        """
        default_client = Client()
        default_client.force_login(self.sched_default_user)

        self.assertEqual(default_client.get(reverse("treatment_room_master_manage")).status_code, 403)

        self._assign_modules_via_edit_role(
            self.default_sched_role,
            ["therapy_scheduling", "treatment_room_master_manage"],
        )

        self.assertEqual(default_client.get(reverse("treatment_room_master_manage")).status_code, 200)

    def test_patient_dashboard_accessible_to_patient_role(self):
        """Regression check: orphaned @super_admin_required no longer blocks Patient_dashboard."""
        pat_client = Client()
        pat_client.force_login(self.patient_user)
        resp = pat_client.get(reverse("authentication:patientdash"))
        self.assertEqual(resp.status_code, 200)

    def test_super_admin_retains_full_access(self):
        """Super Admin continues to have unrestricted access to masters, features, and System Settings."""
        for url in (
            reverse("master_management_dashboard"),
            reverse("treatment_room_master_manage"),
            reverse("therapist_difficulty_dashboard"),
            reverse("authentication:role_management"),
            reverse("authentication:Audit_Log"),
            reverse("scheduling_audit_logs"),
            reverse("doctor_patients_vip_repeated"),
            reverse("scheduling_preferred_therapists"),
        ):
            self.assertEqual(self.admin_client.get(url).status_code, 200, f"Super admin failed on {url}")

    def test_doctor_scheduling_audit_logs_module_and_dynamic_nav_access(self):
        """
        Regression check:
        1. `scheduling_audit_logs` and `scheduling_audits` NavSection are seeded by migration.
        2. A Doctor role without `scheduling_audit_logs` (or `therapy_scheduling`) gets 403
           on page + API and does NOT see `Scheduling Audits` in sidebar nav.
        3. Enabling `scheduling_audit_logs` on the Doctor role grants 200 on both page and JSON API
           WITHOUT needing `therapy_scheduling`, renders `Scheduling Audits` dynamically in the
           sidebar, and hides the `Back to Scheduling` link when the user lacks `therapy_scheduling`.
        4. Scheduling staff with `therapy_scheduling` also keep access to `scheduling_audit_logs`.
        """
        # Run data migration 0021 explicitly (pytest.ini uses --no-migrations)
        import importlib
        from django.apps import apps as django_apps

        mig = importlib.import_module(
            "authentication.migrations.0021_add_scheduling_audit_and_preference_modules"
        )
        mig.seed_scheduling_audit_and_preference_modules(django_apps, None)

        self.assertTrue(NavSection.objects.filter(name="scheduling_audits", is_active=True).exists())
        audit_mod = Module.objects.get(name="scheduling_audit_logs")
        self.assertEqual(audit_mod.nav_section.name, "scheduling_audits")

        doctor_role = Role.objects.create(name="doctor team", display_name="Doctor Team", is_active=True)
        doc_user = User.objects.create_user(
            username="doc_audit_test",
            password="Password@123",
            role="doctor",
            custom_role=doctor_role,
        )
        doc_client = Client()
        doc_client.force_login(doc_user)

        # Without module assigned -> denied on page and API, hidden from sidebar
        self.assertEqual(doc_client.get(reverse("scheduling_audit_logs")).status_code, 403)
        api_denied = doc_client.get(reverse("scheduling_audit_logs_data_api"))
        self.assertEqual(api_denied.status_code, 403)
        self.assertEqual(api_denied.json().get("error"), "Access denied")

        profile_before = doc_client.get(reverse("authentication:user_profile"))
        self.assertEqual(profile_before.status_code, 200)
        self.assertNotContains(profile_before, "Scheduling Audits")
        self.assertNotContains(profile_before, "Scheduling Change Logs")

        # Enable ONLY `scheduling_audit_logs` (NOT `therapy_scheduling`) on Doctor role
        doctor_role.modules.add(audit_mod)
        self.assertFalse(doc_user.has_module_access("therapy_scheduling"))
        self.assertTrue(doc_user.has_module_access("scheduling_audit_logs"))

        page_resp = doc_client.get(reverse("scheduling_audit_logs"))
        self.assertEqual(page_resp.status_code, 200)
        self.assertContains(page_resp, "Scheduling Audits")
        self.assertContains(page_resp, "Scheduling Change Logs")
        self.assertNotContains(page_resp, "Back to Scheduling")

        api_ok = doc_client.get(reverse("scheduling_audit_logs_data_api"))
        self.assertEqual(api_ok.status_code, 200)
        self.assertTrue(api_ok.json().get("success"))

        # Scheduling team with `therapy_scheduling` can still access and sees Back to Scheduling
        sched_page = self.sched_client.get(reverse("scheduling_audit_logs"))
        self.assertEqual(sched_page.status_code, 200)
        self.assertContains(sched_page, "Back to Scheduling")
        self.assertEqual(self.sched_client.get(reverse("scheduling_audit_logs_data_api")).status_code, 200)

    def test_doctor_and_scheduling_preference_modules_dynamic_rbac(self):
        """
        `doctor_patients_vip_repeated` and `scheduling_preferred_therapists` are registered
        under `doctor_scheduling_preferences` NavSection and dynamically controlled via Role Management.
        """
        # Run data migration 0021 explicitly (pytest.ini uses --no-migrations)
        import importlib
        from django.apps import apps as django_apps

        mig = importlib.import_module(
            "authentication.migrations.0021_add_scheduling_audit_and_preference_modules"
        )
        mig.seed_scheduling_audit_and_preference_modules(django_apps, None)

        self.assertTrue(NavSection.objects.filter(name="doctor_scheduling_preferences", is_active=True).exists())
        mod_vip = Module.objects.get(name="doctor_patients_vip_repeated")
        mod_pref = Module.objects.get(name="scheduling_preferred_therapists")
        self.assertEqual(mod_vip.nav_section.name, "doctor_scheduling_preferences")
        self.assertEqual(mod_pref.nav_section.name, "doctor_scheduling_preferences")

        custom_doc_role = Role.objects.create(name="custom_doc_pref_role", display_name="Custom Doc Role", is_active=True)
        doc_user = User.objects.create_user(
            username="doc_pref_test",
            password="Password@123",
            role="doctor",
            custom_role=custom_doc_role,
        )
        doc_client = Client()
        doc_client.force_login(doc_user)

        # Denied before assignment
        self.assertEqual(doc_client.get(reverse("doctor_patients_vip_repeated")).status_code, 403)
        self.assertEqual(doc_client.get(reverse("scheduling_preferred_therapists")).status_code, 403)

        # Grant both modules via role
        custom_doc_role.modules.add(mod_vip, mod_pref)
        vip_resp = doc_client.get(reverse("doctor_patients_vip_repeated"))
        self.assertEqual(vip_resp.status_code, 200)
        self.assertContains(vip_resp, "Doctor &amp; Scheduling Preferences")
        self.assertContains(vip_resp, "My Patients (VIP &amp; Quota)")
        self.assertContains(vip_resp, "Therapist Preference Assignment")

        pref_resp = doc_client.get(reverse("scheduling_preferred_therapists"))
        self.assertEqual(pref_resp.status_code, 200)
