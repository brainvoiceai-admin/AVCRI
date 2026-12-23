"""
Unified Excel (.xlsx) export builder for all 21 Master tables.
"""

from datetime import datetime
from io import BytesIO

import openpyxl
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter

from Patient.models import Floor, RoomName, TreatmentRoom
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
    SlotMaster,
    TherapistGrade,
    TherapistMaster,
    TherapyGroup,
    TherapyMaster,
    UnitNo,
    UsageType,
)


def _fmt_dt(val):
    if not val:
        return ""
    try:
        return val.strftime("%d/%m/%Y %H:%M:%S")
    except Exception:
        return str(val)


def _fmt_time(val):
    if not val:
        return ""
    try:
        return val.strftime("%I:%M %p")
    except Exception:
        return str(val)


def _fmt_bool(val):
    return "Yes" if val else "No"


def _fmt_status(val):
    return "Active" if val else "Inactive"


# Canonical alias map -> canonical export key
MASTER_EXPORT_ALIASES = {
    "therapy": "therapy",
    "therapymaster": "therapy",
    "therapy_group": "therapy_group",
    "therapygroup": "therapy_group",
    "item": "item",
    "itemmaster": "item",
    "item_group": "item_group",
    "itemgroup": "item_group",
    "slot": "slot",
    "slotmaster": "slot",
    "shift": "shift",
    "shiftmaster": "shift",
    "ingredient": "ingredient",
    "ingredientmaster": "ingredient",
    "treatment_room": "treatment_room",
    "treatmentroom": "treatment_room",
    "therapist": "therapist",
    "therapistmaster": "therapist",
    "therapist_grade": "therapist_grade",
    "therapistgrade": "therapist_grade",
    "nurse_treatment": "nurse_treatment",
    "nursetreatment": "nurse_treatment",
    "nurse_master": "nurse_master",
    "nursemaster": "nurse_master",
    "procured": "procured",
    "oil_class": "oil_class",
    "oilclass": "oil_class",
    "usage_type": "usage_type",
    "usagetype": "usage_type",
    "prescription_usage": "prescription_usage",
    "prescriptionusage": "prescription_usage",
    "prescription_time": "prescription_time",
    "prescriptiontime": "prescription_time",
    "prescription_scope": "prescription_scope",
    "prescriptionscope": "prescription_scope",
    "unit_no": "unit_no",
    "unitno": "unit_no",
    "room_name": "room_name",
    "roomname": "room_name",
    "floor": "floor",
}


def _collect_master_rows(canonical_key):
    """
    Return `(sheet_title, file_prefix, headers, rows)` for a canonical master key.
    """
    if canonical_key == "therapy":
        qs = TherapyMaster.objects.select_related("therapy_group").all().order_by("therapy_name")
        headers = [
            "Therapy Code",
            "Therapy Name",
            "Therapy Group",
            "Category",
            "Duration",
            "Bathing Required",
            "Treatment Room Required",
            "Cost",
            "Patient Type",
            "Super Senior Therapists",
            "Senior Therapists",
            "Junior Therapists",
            "Trainee Therapists",
            "Total Therapists",
            "Steam Therapy",
            "Vamanam",
            "Vasthi",
            "Dhara & Pizhichil",
            "Lepam",
            "Status",
            "Created At",
            "Updated At",
        ]
        rows = [
            [
                obj.therapy_code,
                obj.therapy_name,
                obj.therapy_group.name if obj.therapy_group else "",
                obj.therapy_category or "",
                obj.therapy_duration or "",
                obj.bathing_required or "",
                obj.treatment_room_required or "",
                float(obj.cost_of_therapy) if obj.cost_of_therapy is not None else 0.0,
                obj.patient_type or "",
                obj.no_of_super_senior_therapist,
                obj.no_of_senior_therapist,
                obj.no_of_junior_therapist,
                obj.no_of_trainee_therapist,
                obj.total_no_of_therapist,
                _fmt_bool(obj.is_steam_therapy),
                _fmt_bool(obj.is_vamanam),
                _fmt_bool(obj.is_vasthi),
                _fmt_bool(obj.is_dhara_pizhichil),
                _fmt_bool(obj.is_lepam),
                _fmt_status(obj.is_active),
                _fmt_dt(obj.created_at),
                _fmt_dt(obj.updated_at),
            ]
            for obj in qs
        ]
        return "Therapy Master", "therapy_master", headers, rows

    if canonical_key == "therapy_group":
        qs = TherapyGroup.objects.all().order_by("name")
        headers = ["Group Name", "Status", "Created At", "Updated At"]
        rows = [[o.name, _fmt_status(o.is_active), _fmt_dt(o.created_at), _fmt_dt(o.updated_at)] for o in qs]
        return "Therapy Group Master", "therapy_group_master", headers, rows

    if canonical_key == "item":
        qs = (
            ItemMaster.objects.select_related("item_group", "umo", "procured_from")
            .all()
            .order_by("item_name")
        )
        headers = [
            "Item Code",
            "Item Name",
            "Item Group",
            "UOM",
            "Min Quantity",
            "Max Quantity",
            "Procured From",
            "Status",
            "Created At",
            "Updated At",
        ]
        rows = [
            [
                o.item_code,
                o.item_name,
                o.item_group.name if o.item_group else "",
                o.umo.unit_name if o.umo else "",
                o.min_quantity if o.min_quantity is not None else "",
                o.max_quantity if o.max_quantity is not None else "",
                o.procured_from.name if o.procured_from else "",
                _fmt_status(o.is_active),
                _fmt_dt(o.created_at),
                _fmt_dt(o.updated_at),
            ]
            for o in qs
        ]
        return "Item Master", "item_master", headers, rows

    if canonical_key == "item_group":
        qs = ItemGroup.objects.all().order_by("name")
        headers = ["Group Name", "Status", "Created At", "Updated At"]
        rows = [[o.name, _fmt_status(o.is_active), _fmt_dt(o.created_at), _fmt_dt(o.updated_at)] for o in qs]
        return "Item Group Master", "item_group_master", headers, rows

    if canonical_key == "slot":
        qs = SlotMaster.objects.all().order_by("slot_number", "slot_time")
        headers = [
            "Slot Number",
            "Slot Time",
            "Slot Name",
            "Vamanam Slot",
            "Vasthi Slot",
            "Lepam Restricted",
            "Status",
            "Created At",
            "Updated At",
        ]
        rows = [
            [
                o.slot_number,
                _fmt_time(o.slot_time),
                o.slot_name or "",
                _fmt_bool(o.is_vamanam_slot),
                _fmt_bool(o.is_vasthi_slot),
                _fmt_bool(o.is_lepam_restricted),
                _fmt_status(o.is_active),
                _fmt_dt(o.created_at),
                _fmt_dt(o.updated_at),
            ]
            for o in qs
        ]
        return "Slot Master", "slot_master", headers, rows

    if canonical_key == "shift":
        from datetime import time as dt_time
        qs = ShiftMaster.objects.prefetch_related("shift_slots__slot").all().order_by("shift_name")
        headers = ["Shift Name", "Assigned Slots", "Status", "Created At", "Updated At"]
        rows = []
        for o in qs:
            active_slots = [
                f"Slot {m.slot.slot_number} ({_fmt_time(m.slot.slot_time)})"
                for m in sorted(
                    o.shift_slots.all(),
                    key=lambda x: (getattr(x.slot, "slot_time", dt_time(0, 0)), getattr(x.slot, "slot_number", 0)),
                )
                if m.is_active
                and m.slot_id
                and m.slot.slot_time >= dt_time(6, 30)
                and "vamanam" not in (m.slot.slot_name or "").lower()
                and not (m.slot.is_vamanam_slot and m.slot.slot_time > dt_time(6, 30))
            ]
            rows.append([
                o.shift_name,
                ", ".join(active_slots) if active_slots else "None",
                _fmt_status(o.is_active),
                _fmt_dt(o.created_at),
                _fmt_dt(o.updated_at),
            ])
        return "Shift Master", "shift_master", headers, rows

    if canonical_key == "ingredient":
        qs = IngredientMaster.objects.all().order_by("ingredient_name")
        headers = ["Ingredient Code", "Ingredient Name", "Description", "Status", "Created At", "Updated At"]
        rows = [
            [
                o.ingredient_code,
                o.ingredient_name,
                o.description or "",
                _fmt_status(o.is_active),
                _fmt_dt(o.created_at),
                _fmt_dt(o.updated_at),
            ]
            for o in qs
        ]
        return "Ingredient Master", "ingredient_master", headers, rows

    if canonical_key == "treatment_room":
        qs = TreatmentRoom.objects.select_related("room_name", "floor_master").all().order_by("room_no")
        headers = [
            "Room No",
            "Room Name",
            "Floor",
            "TR Code",
            "Description",
            "Steam Room",
            "Vamanam Room",
            "Vamanam Room Type",
            "Wheelchair Accessible",
            "Status",
            "Created At",
            "Updated At",
        ]
        rows = [
            [
                o.room_no,
                o.room_name.name if o.room_name else "",
                o.floor_master.name if o.floor_master else (o.floor or ""),
                o.tr_code or "",
                o.description or "",
                _fmt_bool(o.is_steam_room),
                _fmt_bool(o.is_vamanam_room),
                o.vamanam_room_type or "",
                _fmt_bool(o.is_wheelchair_accessible),
                _fmt_status(o.is_active),
                _fmt_dt(o.created_at),
                _fmt_dt(o.updated_at),
            ]
            for o in qs
        ]
        return "Treatment Room Master", "treatment_room_master", headers, rows

    if canonical_key == "therapist":
        qs = (
            TherapistMaster.objects.select_related("therapist_grade", "user", "therapist_profile")
            .prefetch_related("leaves", "shift_mappings__shift")
            .all()
            .order_by("therapist_name")
        )
        headers = [
            "Therapist Code",
            "Therapist Name",
            "Grade",
            "Employee Code",
            "Gender",
            "Bathing Therapist",
            "Helping Therapist",
            "On-Call",
            "On-Call Status",
            "Deputed",
            "Leave Days",
            "Shift",
            "Status",
            "Username",
            "Email",
            "Created At",
            "Updated At",
        ]
        rows = []
        for t in qs:
            leaves = list(t.leaves.all())
            leave_days = ", ".join(l.leave_day_name for l in leaves) if leaves else "None"
            active_shifts = sorted(
                {
                    sm.shift.shift_name
                    for sm in t.shift_mappings.all()
                    if sm.is_active and sm.shift and sm.shift.is_active
                }
            )
            shift_str = ", ".join(active_shifts) if active_shifts else "None"
            rows.append([
                t.therapist_code,
                t.therapist_name,
                t.therapist_grade.name if t.therapist_grade else "N/A",
                t.employee_code or "",
                t.therapist_gender or "N/A",
                _fmt_bool(t.is_bathing_therapist),
                _fmt_bool(t.is_helping_therapist),
                _fmt_bool(t.is_on_call),
                ("ON" if t.on_call_status else "OFF") if t.is_on_call else "N/A",
                _fmt_bool(t.is_deputed),
                leave_days,
                shift_str,
                _fmt_status(t.is_active),
                t.user.username if t.user else "N/A",
                t.user.email if t.user else "N/A",
                _fmt_dt(t.created_at),
                _fmt_dt(t.updated_at),
            ])
        return "Therapist Master", "therapist_master", headers, rows

    if canonical_key == "therapist_grade":
        qs = TherapistGrade.objects.all().order_by("display_order", "name")
        headers = ["Grade Name", "Display Order", "Status", "Created At", "Updated At"]
        rows = [
            [o.name, o.display_order, _fmt_status(o.is_active), _fmt_dt(o.created_at), _fmt_dt(o.updated_at)]
            for o in qs
        ]
        return "Therapist Grades", "therapist_grade_master", headers, rows

    if canonical_key == "nurse_treatment":
        qs = NurseTreatmentMaster.objects.all().order_by("name")
        headers = ["Treatment Code", "Treatment Name", "Nurses Required", "Status", "Created At", "Updated At"]
        rows = [
            [
                o.treatment_code,
                o.name,
                o.number_of_nurse_required,
                _fmt_status(o.is_active),
                _fmt_dt(o.created_at),
                _fmt_dt(o.updated_at),
            ]
            for o in qs
        ]
        return "Nurse Treatment Master", "nurse_treatment_master", headers, rows

    if canonical_key == "nurse_master":
        qs = NurseMaster.objects.all().order_by("nurse_name")
        headers = ["Nurse Code", "Nurse Name", "Designation", "Status", "Created At", "Updated At"]
        rows = [
            [
                o.nurse_code,
                o.nurse_name,
                o.designation or "",
                _fmt_status(o.is_active),
                _fmt_dt(o.created_at),
                _fmt_dt(o.updated_at),
            ]
            for o in qs
        ]
        return "Nurse Master", "nurse_master", headers, rows

    if canonical_key == "procured":
        qs = Procured.objects.all().order_by("name")
        headers = ["Name", "Status", "Created At", "Updated At"]
        rows = [[o.name, _fmt_status(o.is_active), _fmt_dt(o.created_at), _fmt_dt(o.updated_at)] for o in qs]
        return "Procurement Sources", "procured_master", headers, rows

    if canonical_key == "oil_class":
        qs = OilClass.objects.all().order_by("name")
        headers = ["Name", "Status", "Created At", "Updated At"]
        rows = [[o.name, _fmt_status(o.is_active), _fmt_dt(o.created_at), _fmt_dt(o.updated_at)] for o in qs]
        return "Oil Classes", "oil_class_master", headers, rows

    if canonical_key == "usage_type":
        qs = UsageType.objects.all().order_by("name")
        headers = ["Name", "Status", "Created At", "Updated At"]
        rows = [[o.name, _fmt_status(o.is_active), _fmt_dt(o.created_at), _fmt_dt(o.updated_at)] for o in qs]
        return "Usage Types", "usage_type_master", headers, rows

    if canonical_key == "prescription_usage":
        qs = PrescriptionUsage.objects.all().order_by("order_no", "name")
        headers = ["Name", "Order No", "Status", "Created At", "Updated At"]
        rows = [
            [o.name, o.order_no if o.order_no is not None else "", _fmt_status(o.is_active), _fmt_dt(o.created_at), _fmt_dt(o.updated_at)]
            for o in qs
        ]
        return "Prescription Usages", "prescription_usage_master", headers, rows

    if canonical_key == "prescription_time":
        qs = PrescriptionTime.objects.all().order_by("order_no", "name")
        headers = ["Name", "Order No", "Status", "Created At", "Updated At"]
        rows = [
            [o.name, o.order_no if o.order_no is not None else "", _fmt_status(o.is_active), _fmt_dt(o.created_at), _fmt_dt(o.updated_at)]
            for o in qs
        ]
        return "Prescription Times", "prescription_time_master", headers, rows

    if canonical_key == "prescription_scope":
        qs = PrescriptionScope.objects.all().order_by("name")
        headers = ["Name", "Status", "Created At", "Updated At"]
        rows = [[o.name, _fmt_status(o.is_active), _fmt_dt(o.created_at), _fmt_dt(o.updated_at)] for o in qs]
        return "Prescription Scopes", "prescription_scope_master", headers, rows

    if canonical_key == "unit_no":
        qs = UnitNo.objects.all().order_by("unit_name")
        headers = ["Unit Name", "Status", "Created At", "Updated At"]
        rows = [[o.unit_name, _fmt_status(o.is_active), _fmt_dt(o.created_at), _fmt_dt(o.updated_at)] for o in qs]
        return "Unit Numbers", "unit_no_master", headers, rows

    if canonical_key == "room_name":
        qs = RoomName.objects.all().order_by("name")
        headers = ["Room Name", "Status", "Created At", "Updated At"]
        rows = [[o.name, _fmt_status(o.is_active), _fmt_dt(o.created_at), _fmt_dt(o.updated_at)] for o in qs]
        return "Room Name Master", "room_name_master", headers, rows

    if canonical_key == "floor":
        qs = Floor.objects.all().order_by("name")
        headers = ["Floor Name", "Status", "Created At", "Updated At"]
        rows = [[o.name, _fmt_status(o.is_active), _fmt_dt(o.created_at), _fmt_dt(o.updated_at)] for o in qs]
        return "Floor Master", "floor_master", headers, rows

    raise ValueError(f"Unsupported master_type for Excel export: {canonical_key!r}")


def build_master_excel(master_type):
    """
    Generate a styled `.xlsx` workbook for any supported master_type.

    Returns:
        tuple[str, bytes, int]: `(filename, xlsx_bytes, row_count)`
    """
    key = MASTER_EXPORT_ALIASES.get((master_type or "").strip().lower())
    if not key:
        raise ValueError(f"Unknown master_type: {master_type!r}")

    sheet_title, file_prefix, headers, rows = _collect_master_rows(key)

    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = sheet_title[:31]  # Excel sheet title limit

    header_font = Font(name="Calibri", size=11, bold=True, color="FFFFFF")
    header_fill = PatternFill(start_color="1F497D", end_color="1F497D", fill_type="solid")
    header_align = Alignment(horizontal="center", vertical="center", wrap_text=True)
    thin_side = Side(style="thin", color="D9D9D9")
    cell_border = Border(left=thin_side, right=thin_side, top=thin_side, bottom=thin_side)

    ws.append(headers)
    ws.row_dimensions[1].height = 24
    for col_idx in range(1, len(headers) + 1):
        cell = ws.cell(row=1, column=col_idx)
        cell.font = header_font
        cell.fill = header_fill
        cell.alignment = header_align
        cell.border = cell_border

    for row in rows:
        ws.append(row)

    # Apply subtle borders and calculate auto-adjusted column widths
    col_widths = [len(str(h)) for h in headers]
    for row_idx in range(2, len(rows) + 2):
        for col_idx in range(1, len(headers) + 1):
            cell = ws.cell(row=row_idx, column=col_idx)
            cell.border = cell_border
            val_len = len(str(cell.value)) if cell.value is not None else 0
            if val_len > col_widths[col_idx - 1]:
                col_widths[col_idx - 1] = val_len

    for col_idx, width in enumerate(col_widths, 1):
        ws.column_dimensions[get_column_letter(col_idx)].width = min(max(width + 3, 12), 50)

    ws.freeze_panes = "A2"
    if headers:
        last_col = get_column_letter(len(headers))
        last_row = max(len(rows) + 1, 1)
        ws.auto_filter.ref = f"A1:{last_col}{last_row}"

    buf = BytesIO()
    wb.save(buf)
    buf.seek(0)
    filename = f"{file_prefix}_export_{datetime.now().strftime('%Y%m%d_%H%M%S')}.xlsx"
    return filename, buf.getvalue(), len(rows)
