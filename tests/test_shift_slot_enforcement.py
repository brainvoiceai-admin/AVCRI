"""
Shift Slot Enforcements Test Suite

Validates shift slot enforcements via ShiftSlotMapping & TherapistShiftMapping:
- Shift enforcement flag check (_shift_enforcement_enabled).
- _shift_eligibility_sets_for_slot accurately returns mapped_ids and eligible_ids.
- Therapists mapped to a shift are blocked from slots outside that shift.
- Therapists mapped to a shift are allowed for slots within that shift.
"""
import pytest
from datetime import date, time
from django.test import TestCase

from masters.models import (
    SlotMaster,
    TherapistGrade,
    TherapistMaster,
    ShiftMaster,
    ShiftSlotMapping,
    TherapistShiftMapping,
)
from Patient.models import TherapistBooking
from final_allocation import (
    allocate_therapists,
    _shift_enforcement_enabled,
    _shift_eligibility_sets_for_slot,
)

TARGET_DATE = date(2099, 9, 22)


def _ensure_slot(number, slot_time):
    obj, _ = SlotMaster.objects.get_or_create(
        slot_number=number,
        defaults={"slot_time": slot_time, "is_active": True},
    )
    if obj.slot_time != slot_time:
        obj.slot_time = slot_time
        obj.save(update_fields=["slot_time"])
    return obj


def _ensure_grade(name, order):
    obj, _ = TherapistGrade.objects.get_or_create(
        name=name,
        defaults={"display_order": order, "is_active": True},
    )
    return obj


def _ensure_therapist(code, name, gender, grade, emp_code, is_bathing=True, is_helping=False):
    obj, _ = TherapistMaster.objects.get_or_create(
        therapist_code=code,
        defaults={
            "therapist_name": name,
            "therapist_gender": gender,
            "therapist_grade": grade,
            "employee_code": emp_code,
            "is_bathing_therapist": is_bathing,
            "is_helping_therapist": is_helping,
            "is_active": True,
        },
    )
    return obj


@pytest.mark.django_db(transaction=True)
class TestShiftSlotEnforcement(TestCase):
    """
    Validates shift slot enforcements:
    - _shift_enforcement_enabled returns True when both ShiftSlotMapping and TherapistShiftMapping exist.
    - Therapists mapped to a shift are blocked from slots outside that shift.
    - Therapists mapped to a shift are allowed for slots inside that shift.
    """

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.slot_morning = _ensure_slot(121, time(6, 30))
        cls.slot_evening = _ensure_slot(122, time(16, 0))
        cls.grade = _ensure_grade("Senior Therapist", 2)

        cls.th_shift_morn = _ensure_therapist(
            "TH_SH_M", "Morning Shift Therapist", "Male", cls.grade, "EMP_SH_M"
        )
        cls.th_unmapped = _ensure_therapist(
            "TH_UNMAP", "Unmapped Therapist", "Male", cls.grade, "EMP_UNMAP"
        )

        # Create Shift Master
        cls.shift_morning, _ = ShiftMaster.objects.get_or_create(shift_name="Shift Morning Test")

        # Map Shift Morning to slot_morning
        ShiftSlotMapping.objects.get_or_create(
            shift=cls.shift_morning, slot=cls.slot_morning, defaults={"is_active": True}
        )

        # Map th_shift_morn to Shift Morning
        TherapistShiftMapping.objects.get_or_create(
            therapist=cls.th_shift_morn, shift=cls.shift_morning, defaults={"is_active": True}
        )

    def tearDown(self):
        TherapistBooking.objects.filter(date=TARGET_DATE).delete()

    def test_shift_enforcement_enabled_flag(self):
        """_shift_enforcement_enabled returns True when active mappings exist."""
        assert _shift_enforcement_enabled() is True

    def test_shift_eligibility_sets_for_slot(self):
        """_shift_eligibility_sets_for_slot accurately returns mapped_ids and eligible_ids."""
        mapped, eligible = _shift_eligibility_sets_for_slot(self.slot_morning)
        assert self.th_shift_morn.id in mapped
        assert self.th_shift_morn.id in eligible

        mapped_eve, eligible_eve = _shift_eligibility_sets_for_slot(self.slot_evening)
        assert self.th_shift_morn.id in mapped_eve
        assert self.th_shift_morn.id not in eligible_eve  # Not eligible for evening slot!

    def test_shift_enforcement_blocks_therapist_outside_assigned_shift_slots(self):
        """A therapist mapped to Morning Shift is BLOCKED from allocation at Evening slot."""
        reqs = {"senior": 1}
        # In evening slot, th_shift_morn is blocked because slot_evening is not in Morning Shift
        allocated = allocate_therapists(
            date=TARGET_DATE,
            time_slot=self.slot_evening,
            therapy_requirements=reqs,
            patient_gender="Male",
            patient_age="30",
            avoid_therapists=[self.th_unmapped.therapist_code],
        )
        assert len(allocated) == 0, f"Therapist outside shift slot should NOT be allocated: {allocated}"

    def test_shift_enforcement_allows_therapist_within_assigned_shift_slots(self):
        """A therapist mapped to Morning Shift CAN be allocated for Morning slot."""
        reqs = {"senior": 1}
        allocated = allocate_therapists(
            date=TARGET_DATE,
            time_slot=self.slot_morning,
            therapy_requirements=reqs,
            patient_gender="Male",
            patient_age="30",
            avoid_therapists=[self.th_unmapped.therapist_code],
        )
        assert len(allocated) == 1
        assert allocated[0].therapist_code == self.th_shift_morn.therapist_code


@pytest.mark.django_db
class TestShiftMasterSlotFormattingAndVamanamExclusion(TestCase):
    """
    Validates Shift Master UI, POST filtering, and Excel export:
    - Time slots render in 12-hour format (e.g. 06:30 AM, 02:30 PM), not 24-hour (14:30).
    - Vamanam slots (05:00 AM, 05:30 AM, or explicitly named Vamanam slots) are excluded
      from Shift Master, while standard 06:30 AM (Slot 1) remains selectable.
    """

    def setUp(self):
        from authentication.models import CustomUser
        self.admin = CustomUser.objects.create_user(
            username="shift_ui_admin",
            password="Password@123",
            role="super_admin",
            is_staff=True,
            is_superuser=True,
        )
        self.client.force_login(self.admin)

        self.slot_vam_500 = SlotMaster.objects.create(
            slot_number=901,
            slot_time=time(5, 0),
            slot_name="Vamanam Slot (05:00 AM)",
            is_vamanam_slot=False,
            is_active=True,
        )
        self.slot_vam_530 = SlotMaster.objects.create(
            slot_number=902,
            slot_time=time(5, 30),
            slot_name="Vamanam Slot (05:30 AM)",
            is_vamanam_slot=True,
            is_active=True,
        )
        self.slot_0630 = SlotMaster.objects.create(
            slot_number=903,
            slot_time=time(6, 30),
            slot_name="Slot 1",
            is_vamanam_slot=True,
            is_active=True,
        )
        self.slot_1430 = SlotMaster.objects.create(
            slot_number=904,
            slot_time=time(14, 30),
            slot_name="Slot 5",
            is_vamanam_slot=False,
            is_active=True,
        )
        self.shift = ShiftMaster.objects.create(shift_name="Day Shift UI", is_active=True)

    def test_shift_assign_slots_12hr_format_and_excludes_vamanam_slots(self):
        from django.urls import reverse

        url = reverse("shift_assign_slots", args=[self.shift.pk])
        resp = self.client.get(url)
        assert resp.status_code == 200
        html = resp.content.decode("utf-8")

        # 12-hour format rendered (not 24-hour 14:30)
        assert "06:30 AM" in html
        assert "02:30 PM" in html
        assert "14:30" not in html

        # Vamanam slots excluded from slot_list and HTML
        slot_pks = [s.pk for s in resp.context["slot_list"]]
        assert self.slot_0630.pk in slot_pks
        assert self.slot_1430.pk in slot_pks
        assert self.slot_vam_500.pk not in slot_pks
        assert self.slot_vam_530.pk not in slot_pks
        assert "Vamanam Slot" not in html

        # POST with Vamanam slot IDs must ignore Vamanam slots and only map eligible slots
        post_resp = self.client.post(
            url,
            {"slot_ids": [str(self.slot_vam_500.pk), str(self.slot_vam_530.pk), str(self.slot_1430.pk)]},
        )
        assert post_resp.status_code == 302
        active_mapped = set(
            ShiftSlotMapping.objects.filter(shift=self.shift, is_active=True).values_list("slot_id", flat=True)
        )
        assert active_mapped == {self.slot_1430.pk}

        # ShiftSlotMapping.__str__ uses 12-hour format
        mapping = ShiftSlotMapping.objects.get(shift=self.shift, slot=self.slot_1430)
        assert "02:30 PM" in str(mapping)

    def test_shift_master_manage_and_excel_exclude_vamanam_and_use_12hr(self):
        from io import BytesIO
        import openpyxl
        from django.urls import reverse

        ShiftSlotMapping.objects.create(shift=self.shift, slot=self.slot_vam_500, is_active=True)
        ShiftSlotMapping.objects.create(shift=self.shift, slot=self.slot_1430, is_active=True)

        # Manage page filter dropdown excludes Vamanam slots & count excludes legacy Vamanam mappings
        manage_resp = self.client.get(reverse("shift_master_manage"))
        assert manage_resp.status_code == 200
        all_slot_pks = [s.pk for s in manage_resp.context["all_slots"]]
        assert self.slot_vam_500.pk not in all_slot_pks
        assert self.slot_vam_530.pk not in all_slot_pks
        assert self.slot_0630.pk in all_slot_pks
        assert self.slot_1430.pk in all_slot_pks

        shift_row = next(s for s in manage_resp.context["shift_list"] if s.pk == self.shift.pk)
        assert shift_row.active_slot_count == 1

        # Excel export uses 12-hour format and excludes Vamanam slots
        export_resp = self.client.get(reverse("export_master_excel", args=["shift"]))
        assert export_resp.status_code == 200
        ws = openpyxl.load_workbook(BytesIO(export_resp.content)).active
        assigned_vals = [ws.cell(row=r, column=2).value for r in range(2, ws.max_row + 1)]
        joined = " ".join(str(v or "") for v in assigned_vals)
        assert "02:30 PM" in joined
        assert "05:00 AM" not in joined
        assert "14:30" not in joined
