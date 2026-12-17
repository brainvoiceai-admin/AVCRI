from datetime import time
from decimal import Decimal
from urllib.parse import quote

from django.test import TestCase
from django.urls import reverse

from Patient.models import Floor, RoomName, TreatmentRoom
from authentication.models import CustomUser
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
    TherapistLeaveMaster,
    TherapistMaster,
    TherapistShiftMapping,
    TherapyGroup,
    TherapyMaster,
    UnitNo,
    UsageType,
)


ALL_MANAGE_URLS = [
    "therapy_master_manage",
    "therapy_group_manage",
    "item_master_manage",
    "item_group_manage",
    "slot_master_manage",
    "shift_master_manage",
    "ingredient_master_manage",
    "treatment_room_master_manage",
    "therapist_master_manage",
    "therapistgrade_manage",
    "nursetreatment_manage",
    "nursemaster_manage",
    "procured_manage",
    "oilclass_manage",
    "usagetype_manage",
    "prescriptionusage_manage",
    "prestime_manage",
    "prescope_manage",
    "unit_list",
    "roomname_manage",
    "floor_manage",
]


class MasterFiltersAndPaginationStateTests(TestCase):
    def setUp(self):
        self.admin = CustomUser.objects.create_user(
            username="master_filter_admin",
            email="master_filter_admin@example.com",
            password="Password@123",
            role="super_admin",
            is_staff=True,
            is_superuser=True,
        )
        self.client.force_login(self.admin)

    def test_all_21_masters_render_with_sort_and_per_page_controls(self):
        for url_name in ALL_MANAGE_URLS:
            with self.subTest(url_name=url_name):
                resp = self.client.get(reverse(url_name))
                self.assertEqual(resp.status_code, 200, f"{url_name} returned {resp.status_code}")
                self.assertContains(resp, 'name="sort"')
                self.assertContains(resp, 'name="per_page"')

    def test_therapy_master_new_filters(self):
        g_pancha = TherapyGroup.objects.create(name="Panchakarma", is_active=True)
        g_ext = TherapyGroup.objects.create(name="External", is_active=True)
        TherapyGroup.objects.create(name="Unused Group", is_active=True)

        TherapyMaster.objects.create(
            therapy_code="THE001",
            therapy_name="Vamanam Special",
            therapy_group=g_pancha,
            therapy_category="Hard",
            therapy_duration="60 min",
            bathing_required="Yes",
            treatment_room_required="Yes",
            cost_of_therapy=Decimal("1200.00"),
            patient_type="IP",
            is_vamanam=True,
            is_active=True,
        )
        TherapyMaster.objects.create(
            therapy_code="THE002",
            therapy_name="Simple Steam",
            therapy_group=g_ext,
            therapy_category="Easy",
            therapy_duration="30 min",
            bathing_required="No",
            treatment_room_required="Yes",
            cost_of_therapy=Decimal("400.00"),
            patient_type="OP",
            is_steam_therapy=True,
            is_active=True,
        )
        TherapyMaster.objects.create(
            therapy_code="THE003",
            therapy_name="Dhara Pizhichil Classic",
            therapy_group=g_pancha,
            therapy_category="Medium",
            therapy_duration="45 min",
            bathing_required="Yes",
            treatment_room_required="No",
            cost_of_therapy=Decimal("900.00"),
            patient_type="IP",
            is_dhara_pizhichil=True,
            is_active=True,
        )
        TherapyMaster.objects.create(
            therapy_code="THE004",
            therapy_name="Regular Abhyanga",
            therapy_group=None,
            therapy_category="Medium",
            therapy_duration="45 min",
            bathing_required="Yes",
            treatment_room_required="Yes",
            cost_of_therapy=Decimal("600.00"),
            patient_type="IP",
            is_active=True,
        )

        url = reverse("therapy_master_manage")
        # Group filter
        r = self.client.get(url, {"therapy_group": g_pancha.id})
        self.assertEqual([t.therapy_code for t in r.context["therapy_list"]], ["THE003", "THE001"])
        # No group filter
        r = self.client.get(url, {"therapy_group": "none"})
        self.assertEqual([t.therapy_code for t in r.context["therapy_list"]], ["THE004"])
        # Patient type OP
        r = self.client.get(url, {"patient_type": "OP"})
        self.assertEqual([t.therapy_code for t in r.context["therapy_list"]], ["THE002"])
        # Bathing = No
        r = self.client.get(url, {"bathing": "No"})
        self.assertEqual([t.therapy_code for t in r.context["therapy_list"]], ["THE002"])
        # Room required = No
        r = self.client.get(url, {"room_required": "No"})
        self.assertEqual([t.therapy_code for t in r.context["therapy_list"]], ["THE003"])
        # Special type = dhara_pizhichil
        r = self.client.get(url, {"special_type": "dhara_pizhichil"})
        self.assertEqual([t.therapy_code for t in r.context["therapy_list"]], ["THE003"])
        # Special type = regular
        r = self.client.get(url, {"special_type": "regular"})
        self.assertEqual([t.therapy_code for t in r.context["therapy_list"]], ["THE004"])
        # Sort by cost_desc
        r = self.client.get(url, {"sort": "cost_desc"})
        self.assertEqual(
            [t.therapy_code for t in r.context["therapy_list"]],
            ["THE001", "THE003", "THE004", "THE002"],
        )

        # TherapyGroup usage filter
        tg_url = reverse("therapy_group_manage")
        r_used = self.client.get(tg_url, {"usage": "used"})
        self.assertEqual([g.name for g in r_used.context["therapy_group_list"]], ["External", "Panchakarma"])
        r_unused = self.client.get(tg_url, {"usage": "unused"})
        self.assertEqual([g.name for g in r_unused.context["therapy_group_list"]], ["Unused Group"])

    def test_item_master_and_related_usage_filters(self):
        grp_oil = ItemGroup.objects.create(name="Oils", is_active=True)
        ItemGroup.objects.create(name="Unused Item Group", is_active=True)
        u_ml = UnitNo.objects.create(unit_name="ml", is_active=True)
        u_gm = UnitNo.objects.create(unit_name="gm", is_active=True)
        p_ip = Procured.objects.create(name="IP Pharmacy", is_active=True)
        p_kash = Procured.objects.create(name="Kashaya Room", is_active=True)

        i1 = ItemMaster.objects.create(
            item_name="Taila A", item_group=grp_oil, umo=u_ml, procured_from=p_ip, is_active=True
        )
        i2 = ItemMaster.objects.create(
            item_name="Choornam B", item_group=None, umo=u_gm, procured_from=None, is_active=True
        )

        url = reverse("item_master_manage")
        self.assertEqual([x.pk for x in self.client.get(url, {"umo": u_ml.id}).context["item_list"]], [i1.pk])
        self.assertEqual([x.pk for x in self.client.get(url, {"procured_from": p_ip.id}).context["item_list"]], [i1.pk])
        self.assertEqual([x.pk for x in self.client.get(url, {"procured_from": "none"}).context["item_list"]], [i2.pk])
        self.assertEqual([x.pk for x in self.client.get(url, {"group": "none"}).context["item_list"]], [i2.pk])

        # Usage filters on ItemGroup, UnitNo, Procured
        self.assertEqual(
            [g.name for g in self.client.get(reverse("item_group_manage"), {"usage": "unused"}).context["item_group_list"]],
            ["Unused Item Group"],
        )
        self.assertEqual(
            [p.name for p in self.client.get(reverse("procured_manage"), {"usage": "unused"}).context["procured_list"]],
            ["Kashaya Room"],
        )
        self.assertEqual(
            [u.unit_name for u in self.client.get(reverse("unit_list"), {"usage": "used"}).context["unitno_list"]],
            ["gm", "ml"],
        )

    def test_treatment_room_therapist_slot_shift_nurse_ingredient_filters(self):
        # Treatment Room filters (floor, room_name, vamanam_type)
        f1 = Floor.objects.create(name="Ground Floor", is_active=True)
        Floor.objects.create(name="Unused Floor", is_active=True)
        rn1 = RoomName.objects.create(name="Suite A", is_active=True)
        RoomName.objects.create(name="Unused Room Name", is_active=True)
        TreatmentRoom.objects.create(
            room_no="TR-01", room_name=rn1, floor_master=f1, is_vamanam_room=True, vamanam_room_type="primary", is_active=True
        )
        TreatmentRoom.objects.create(
            room_no="TR-02", room_name=None, floor_master=None, is_vamanam_room=True, vamanam_room_type="secondary", is_active=True
        )
        tr_url = reverse("treatment_room_master_manage")
        self.assertEqual(
            [r.room_no for r in self.client.get(tr_url, {"floor": f1.id}).context["treatment_room_list"]],
            ["TR-01"],
        )
        self.assertEqual(
            [r.room_no for r in self.client.get(tr_url, {"room_name": rn1.id}).context["treatment_room_list"]],
            ["TR-01"],
        )
        self.assertEqual(
            [r.room_no for r in self.client.get(tr_url, {"vamanam_type": "secondary"}).context["treatment_room_list"]],
            ["TR-02"],
        )
        self.assertEqual(
            [f.name for f in self.client.get(reverse("floor_manage"), {"usage": "unused"}).context["floor_list"]],
            ["Unused Floor"],
        )
        self.assertEqual(
            [rn.name for rn in self.client.get(reverse("roomname_manage"), {"usage": "unused"}).context["roomname_list"]],
            ["Unused Room Name"],
        )

        # Slot & Shift filters
        s_morn = SlotMaster.objects.create(
            slot_number=1, slot_time=time(8, 30), slot_name="8:30 AM", is_vasthi_slot=True, is_active=True
        )
        s_aft = SlotMaster.objects.create(
            slot_number=2, slot_time=time(14, 0), slot_name="2:00 PM", is_active=True
        )
        sl_url = reverse("slot_master_manage")
        self.assertEqual([s.slot_number for s in self.client.get(sl_url, {"slot_type": "vasthi"}).context["slot_list"]], [1])
        self.assertEqual([s.slot_number for s in self.client.get(sl_url, {"session": "afternoon"}).context["slot_list"]], [2])

        sh1 = ShiftMaster.objects.create(shift_name="Morning Shift", is_active=True)
        sh2 = ShiftMaster.objects.create(shift_name="Empty Shift", is_active=True)
        ShiftSlotMapping.objects.create(shift=sh1, slot=s_morn, is_active=True)
        sh_url = reverse("shift_master_manage")
        self.assertEqual([s.pk for s in self.client.get(sh_url, {"slot": s_morn.id}).context["shift_list"]], [sh1.pk])
        self.assertEqual([s.pk for s in self.client.get(sh_url, {"has_slots": "no"}).context["shift_list"]], [sh2.pk])

        # Therapist filters (bathing, shift, leave_day)
        g_sr = TherapistGrade.objects.create(name="Senior", display_order=1, is_active=True)
        TherapistGrade.objects.create(name="Unused Grade", display_order=2, is_active=True)
        t1 = TherapistMaster.objects.create(
            therapist_code="TH001", therapist_name="Anil", therapist_grade=g_sr,
            employee_code="E001", therapist_gender="Male", is_bathing_therapist=True, is_active=True
        )
        t2 = TherapistMaster.objects.create(
            therapist_code="TH002", therapist_name="Binu", therapist_grade=g_sr,
            employee_code="E002", therapist_gender="Male", is_bathing_therapist=False, is_active=True
        )
        TherapistShiftMapping.objects.create(therapist=t1, shift=sh1, is_active=True)
        TherapistLeaveMaster.objects.create(therapist=t1, leave_day=0, is_active=True)  # Monday

        th_url = reverse("therapist_master_manage")
        self.assertEqual([t.therapist_code for t in self.client.get(th_url, {"bathing": "no"}).context["therapist_list"]], ["TH002"])
        self.assertEqual([t.therapist_code for t in self.client.get(th_url, {"shift": sh1.id}).context["therapist_list"]], ["TH001"])
        self.assertEqual([t.therapist_code for t in self.client.get(th_url, {"shift": "unassigned"}).context["therapist_list"]], ["TH002"])
        self.assertEqual([t.therapist_code for t in self.client.get(th_url, {"leave_day": "0"}).context["therapist_list"]], ["TH001"])
        self.assertEqual([t.therapist_code for t in self.client.get(th_url, {"leave_day": "none"}).context["therapist_list"]], ["TH002"])
        self.assertEqual(
            [g.name for g in self.client.get(reverse("therapistgrade_manage"), {"usage": "unused"}).context["grade_list"]],
            ["Unused Grade"],
        )

        # Nurse, NurseTreatment, Ingredient filters
        NurseMaster.objects.create(nurse_code="101", nurse_name="Meera", designation="Head Nurse", is_active=True)
        NurseMaster.objects.create(nurse_code="102", nurse_name="Latha", designation="Staff Nurse", is_active=True)
        self.assertEqual(
            [n.nurse_code for n in self.client.get(reverse("nursemaster_manage"), {"designation": "Head Nurse"}).context["nursemaster_list"]],
            ["101"],
        )

        NurseTreatmentMaster.objects.create(treatment_code="NT001", name="Dressing", number_of_nurse_required=1, is_active=True)
        NurseTreatmentMaster.objects.create(treatment_code="NT002", name="Complex Care", number_of_nurse_required=3, is_active=True)
        self.assertEqual(
            [nt.treatment_code for nt in self.client.get(reverse("nursetreatment_manage"), {"nurses_required": "3"}).context["nursetreatment_list"]],
            ["NT002"],
        )

        IngredientMaster.objects.create(ingredient_code="ING001", ingredient_name="Ashwagandha", description="Root", is_active=True)
        IngredientMaster.objects.create(ingredient_code="ING002", ingredient_name="Brahmi", description="", is_active=True)
        self.assertEqual(
            [i.ingredient_code for i in self.client.get(reverse("ingredient_master_manage"), {"has_description": "no"}).context["ingredient_list"]],
            ["ING002"],
        )

    def test_edit_on_page_3_returns_to_page_3_with_filters_intact(self):
        """
        Core client UX bug regression:
        When a master has multiple pages of data and the user edits a record on page 3
        (with active filters + per_page=10), saving redirects back to page 3 with all
        filters intact instead of jumping back to page 1.
        """
        grp = ItemGroup.objects.create(name="Bulk Oils", is_active=True)
        items = []
        for idx in range(1, 26):
            items.append(
                ItemMaster.objects.create(
                    item_name=f"Herbal Item {idx:02d}",
                    item_group=grp,
                    is_active=True,
                )
            )

        page3_url = f"{reverse('item_master_manage')}?status=active&group={grp.id}&per_page=10&page=3"
        resp_p3 = self.client.get(page3_url)
        self.assertEqual(resp_p3.status_code, 200)
        self.assertEqual(resp_p3.context["page_obj"].number, 3)
        self.assertEqual(len(resp_p3.context["item_list"]), 5)

        # Pagination link for Previous page preserves ALL filter params (status, group, per_page)
        expected_qs_escaped = resp_p3.context["filter_querystring"].replace("&", "&amp;")
        self.assertContains(resp_p3, f'?page=2&{expected_qs_escaped}')
        self.assertIn("status=active", resp_p3.context["filter_querystring"])
        self.assertIn(f"group={grp.id}", resp_p3.context["filter_querystring"])
        self.assertIn("per_page=10", resp_p3.context["filter_querystring"])

        # Pick an item on page 3 and open its edit link carrying `?next=...`
        target_item = resp_p3.context["item_list"][0]
        encoded_next = quote(page3_url, safe="/")
        edit_url = f"{reverse('item_master_update', args=[target_item.pk])}?next={encoded_next}"
        self.assertContains(resp_p3, edit_url)

        edit_get = self.client.get(edit_url)
        self.assertEqual(edit_get.status_code, 200)
        self.assertEqual(edit_get.context["next_url"], page3_url)
        self.assertEqual(edit_get.context["return_url"], page3_url)
        self.assertContains(edit_get, f'name="next" value="{page3_url}"'.replace("&", "&amp;"))

        # Submit the edit -> MUST redirect directly back to page 3 with filters intact!
        edit_post = self.client.post(
            reverse("item_master_update", args=[target_item.pk]),
            {
                "item_name": f"{target_item.item_name} Updated",
                "item_group": grp.id,
                "is_active": "on",
                "next": page3_url,
            },
        )
        self.assertEqual(edit_post.status_code, 302)
        self.assertEqual(edit_post["Location"], page3_url)

        # Verify updated record is visible right on page 3!
        after_resp = self.client.get(edit_post["Location"])
        self.assertEqual(after_resp.status_code, 200)
        self.assertEqual(after_resp.context["page_obj"].number, 3)
        self.assertContains(after_resp, f"{target_item.item_name} Updated")

    def test_custom_form_valid_update_views_also_preserve_page_3(self):
        """
        TherapyMasterUpdateView and IngredientMasterUpdateView override form_valid()
        with explicit redirect() — ensure they ALSO honor `next` and return to page 3!
        """
        th = TherapyMaster.objects.create(
            therapy_code="THE050",
            therapy_name="Test Therapy",
            therapy_category="Medium",
            therapy_duration="45 min",
            bathing_required="Yes",
            treatment_room_required="Yes",
            cost_of_therapy=Decimal("500.00"),
            patient_type="IP",
            is_active=True,
        )
        th_next = f"{reverse('therapy_master_manage')}?status=active&patient_type=IP&page=3"
        resp_th = self.client.post(
            reverse("therapy_master_update", args=[th.pk]),
            {
                "therapy_name": "Test Therapy Edited",
                "therapy_category": "Hard",
                "therapy_duration": "60 min",
                "bathing_required": "Yes",
                "treatment_room_required": "Yes",
                "cost_of_therapy": "650.00",
                "patient_type": "IP",
                "no_of_super_senior_therapist": 0,
                "no_of_senior_therapist": 1,
                "no_of_junior_therapist": 0,
                "no_of_trainee_therapist": 0,
                "is_active": "on",
                "next": th_next,
            },
        )
        self.assertEqual(resp_th.status_code, 302)
        self.assertEqual(resp_th["Location"], th_next)

        ing = IngredientMaster.objects.create(
            ingredient_code="ING050",
            ingredient_name="Test Herb",
            description="Initial",
            is_active=True,
        )
        ing_next = f"{reverse('ingredient_master_manage')}?status=active&page=3"
        resp_ing = self.client.post(
            reverse("ingredient_master_update", args=[ing.pk]),
            {
                "ingredient_name": "Test Herb Edited",
                "description": "Updated",
                "is_active": "on",
                "next": ing_next,
            },
        )
        self.assertEqual(resp_ing.status_code, 302)
        self.assertEqual(resp_ing["Location"], ing_next)

    def test_enable_disable_delete_preserve_page_and_clamp_empty_last_page(self):
        """
        Disable/Enable/Delete on page 3 redirect back to page 3, and deleting the ONLY item
        on page 3 clamps gracefully to page 2 instead of raising 404.
        """
        units = [UnitNo.objects.create(unit_name=f"unit_{i:02d}", is_active=True) for i in range(1, 22)]
        # With per_page=10, 21 units => page 1 (10), page 2 (10), page 3 (1: unit_21)
        p3_url = f"{reverse('unit_list')}?per_page=10&page=3"
        last_unit = units[-1]

        # Disable returns to page 3
        dis_resp = self.client.get(
            f"{reverse('unit_disable', args=[last_unit.pk])}?next={quote(p3_url, safe='')}"
        )
        self.assertEqual(dis_resp.status_code, 302)
        self.assertEqual(dis_resp["Location"], p3_url)

        # Enable via HTTP_REFERER (even without explicit ?next) returns to page 3
        en_resp = self.client.get(
            reverse("unit_enable", args=[last_unit.pk]),
            HTTP_REFERER=f"http://testserver{p3_url}",
        )
        self.assertEqual(en_resp.status_code, 302)
        self.assertEqual(en_resp["Location"], p3_url)

        # Delete the sole item on page 3 -> redirects to page 3 -> clamps to page 2 cleanly (200, NOT 404!)
        del_resp = self.client.get(
            f"{reverse('unit_delete', args=[last_unit.pk])}?next={quote(p3_url, safe='')}"
        )
        self.assertEqual(del_resp.status_code, 302)
        self.assertEqual(del_resp["Location"], p3_url)

        clamped_resp = self.client.get(del_resp["Location"])
        self.assertEqual(clamped_resp.status_code, 200)
        self.assertEqual(clamped_resp.context["page_obj"].number, 2)
        self.assertEqual(clamped_resp.context["page_obj"].paginator.num_pages, 2)

    def test_open_redirect_protection_rejects_external_and_non_master_next(self):
        unit = UnitNo.objects.create(unit_name="ml", is_active=True)
        for bad_next in ("https://evil.example/Masters/units/", "//evil.example/Masters/units/", "/admin/", "/Masters/units/1/delete/"):
            with self.subTest(bad_next=bad_next):
                resp = self.client.post(
                    reverse("unit_update", args=[unit.pk]),
                    {"unit_name": "ml", "is_active": "on", "next": bad_next},
                )
                self.assertEqual(resp.status_code, 302)
                self.assertEqual(resp["Location"], reverse("unit_list"))

    def test_on_call_therapist_excludes_vamanam_5_and_530_slots(self):
        slot_0630 = SlotMaster.objects.create(
            slot_number=1, slot_time=time(6, 30), slot_name="Slot 1", is_vamanam_slot=True, is_active=True
        )
        slot_0830 = SlotMaster.objects.create(
            slot_number=2, slot_time=time(8, 30), slot_name="Slot 2", is_vamanam_slot=False, is_active=True
        )
        slot_0500 = SlotMaster.objects.create(
            slot_number=8, slot_time=time(5, 0), slot_name="Vamanam Slot (05:00 AM)", is_vamanam_slot=False, is_active=True
        )
        slot_0530 = SlotMaster.objects.create(
            slot_number=9, slot_time=time(5, 30), slot_name="Vamanam Slot (05:30 AM)", is_vamanam_slot=False, is_active=True
        )

        therapist = TherapistMaster.objects.create(
            therapist_code="THP9001",
            therapist_name="On Call Tester",
            is_on_call=True,
            on_call_status=True,
            is_active=True,
        )

        for resp in (
            self.client.get(reverse("therapist_master_add") + "?on_call=1"),
            self.client.get(reverse("therapist_master_update", args=[therapist.pk])),
            self.client.get(reverse("therapist_master_manage")),
        ):
            self.assertEqual(resp.status_code, 200)
            available_ids = list(resp.context["available_slots"].values_list("id", flat=True))
            self.assertIn(slot_0630.id, available_ids)
            self.assertIn(slot_0830.id, available_ids)
            self.assertNotIn(slot_0500.id, available_ids)
            self.assertNotIn(slot_0530.id, available_ids)
            html = resp.content.decode("utf-8")
            self.assertNotIn(f'id="id_on_call_slot_{slot_0500.id}"', html)
            self.assertNotIn(f'id="id_on_call_slot_{slot_0530.id}"', html)
            self.assertNotIn(f'id="modal_slot_{slot_0500.id}"', html)
            self.assertNotIn(f'id="modal_slot_{slot_0530.id}"', html)
            self.assertNotIn("05:00 AM", html)
            self.assertNotIn("05:30 AM", html)

        toggle_resp = self.client.post(
            reverse("therapist_master_toggle_on_call", args=[therapist.pk]),
            {
                "status": "on",
                "on_call_slot_ids": [str(slot_0630.id), str(slot_0500.id), str(slot_0530.id)],
            },
        )
        self.assertEqual(toggle_resp.status_code, 302)
        self.assertEqual(
            list(therapist.on_call_slots.values_list("id", flat=True)),
            [slot_0630.id],
        )

    def test_on_call_therapist_requires_grade_and_gender_and_enters_scheduling(self):
        from datetime import date, time
        from masters.models import SlotMaster, TherapistGrade, TherapistMaster, TherapyMaster
        from Patient.models import RoomName, TreatmentRoom
        from Sheduling.models import Booking, BookingAssignment, PatientSnapshot, TherapyAllocation
        from allocation_engine.scheduling.bulk_allocator import bulk_allocate_for_date

        grade_senior = TherapistGrade.objects.create(
            name="Senior Therapist", display_order=1, is_active=True
        )

        # GET on-call creation form must enforce HTML required on grade and gender
        import re
        get_resp = self.client.get(reverse("therapist_master_add") + "?on_call=1")
        self.assertEqual(get_resp.status_code, 200)
        form_html = get_resp.content.decode("utf-8")
        grade_tag = re.search(r'<select[^>]*id="id_therapist_grade"[^>]*>', form_html)
        gender_tag = re.search(r'<select[^>]*id="id_therapist_gender"[^>]*>', form_html)
        self.assertIsNotNone(grade_tag)
        self.assertIsNotNone(gender_tag)
        self.assertIn("required", grade_tag.group(0))
        self.assertIn("required", gender_tag.group(0))

        # POST without therapist_grade must fail validation and NOT create TherapistMaster
        missing_grade_resp = self.client.post(
            reverse("therapist_master_add") + "?on_call=1",
            {
                "therapist_name": "On Call Missing Grade",
                "therapist_grade": "",
                "therapist_gender": "Female",
                "employee_code": "",
                "is_on_call": "on",
                "on_call_status": "on",
                "is_active": "on",
            },
        )
        self.assertEqual(missing_grade_resp.status_code, 200)
        self.assertFalse(
            TherapistMaster.objects.filter(therapist_name="On Call Missing Grade").exists()
        )
        self.assertIn("Therapist grade is required for scheduling.", missing_grade_resp.content.decode("utf-8"))

        # POST without therapist_gender must also fail validation
        missing_gender_resp = self.client.post(
            reverse("therapist_master_add") + "?on_call=1",
            {
                "therapist_name": "On Call Missing Gender",
                "therapist_grade": str(grade_senior.pk),
                "therapist_gender": "",
                "employee_code": "",
                "is_on_call": "on",
                "on_call_status": "on",
                "is_active": "on",
            },
        )
        self.assertEqual(missing_gender_resp.status_code, 200)
        self.assertFalse(
            TherapistMaster.objects.filter(therapist_name="On Call Missing Gender").exists()
        )

        # POST with grade and gender (and optional blank employee_code) creates on-call therapist & gets scheduled
        target_date = date(2099, 12, 20)
        valid_resp = self.client.post(
            reverse("therapist_master_add") + "?on_call=1",
            {
                "therapist_name": "On Call Valid Graded",
                "therapist_grade": str(grade_senior.pk),
                "therapist_gender": "Female",
                "employee_code": "",
                "is_on_call": "on",
                "on_call_status": "on",
                "on_call_start_date": target_date.isoformat(),
                "is_active": "on",
            },
        )
        self.assertEqual(valid_resp.status_code, 302)
        created_th = TherapistMaster.objects.get(therapist_name="On Call Valid Graded")
        self.assertEqual(created_th.therapist_grade_id, grade_senior.pk)
        self.assertTrue(created_th.is_on_call)
        self.assertIsNone(created_th.employee_code)

        # Verify the newly created on-call therapist is picked up by scheduling
        slot_0830, _ = SlotMaster.objects.get_or_create(
            slot_number=2, slot_time=time(8, 30), defaults={"is_active": True}
        )
        rn, _ = RoomName.objects.get_or_create(name="TR-OC-1", defaults={"is_active": True})
        TreatmentRoom.objects.get_or_create(
            room_no="TR-1", defaults={"room_name": rn, "is_active": True}
        )
        TherapyMaster.objects.get_or_create(
            therapy_code="TH_OC_1",
            defaults={
                "therapy_name": "OnCall Therapy",
                "therapy_category": "Medium",
                "therapy_duration": "45",
                "bathing_required": "No",
                "treatment_room_required": "Yes",
                "total_no_of_therapist": 1,
                "no_of_senior_therapist": 1,
                "patient_type": "IP",
                "is_active": True,
            },
        )
        patient = PatientSnapshot.objects.create(
            pat_reg_no="OC9001", pat_name="OC Patient", pat_age="40", pat_sex="female", pat_room_no="DS-1"
        )
        alloc = TherapyAllocation.objects.create(
            patient=patient,
            therapy_code="TH_OC_1",
            therapy_name="OnCall Therapy",
            from_date=target_date,
            to_date=target_date,
            days=1,
            timeslot=slot_0830,
            status="draft",
        )
        bk = Booking.objects.create(
            allocation=alloc,
            date=target_date,
            timeslot=slot_0830,
            status="draft",
            snapshot_therapy_name="OnCall Therapy",
        )

        bulk_allocate_for_date(target_date.isoformat())
        bk.refresh_from_db()
        self.assertEqual(bk.status, "scheduled", f"Expected scheduled, got {bk.status} ({bk.failure_reason})")
        assigned_codes = list(
            BookingAssignment.objects.filter(booking=bk, status="assigned").values_list(
                "therapist__therapist_code", flat=True
            )
        )
        self.assertIn(created_th.therapist_code, assigned_codes)
