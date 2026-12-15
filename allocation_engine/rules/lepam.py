"""Lepam therapy identification and dynamic slot-restriction rules (Layer 2)."""


def _normalize_slot_time_hhmm(slot_or_time) -> str:
    """Normalize a SlotMaster, TimeSlot, datetime.time, or 'H:MM'/'HH:MM' string to 'HH:MM'."""
    if slot_or_time is None:
        return ""
    if hasattr(slot_or_time, "slot_time") and slot_or_time.slot_time is not None:
        val = slot_or_time.slot_time
    elif hasattr(slot_or_time, "start_time") and slot_or_time.start_time is not None:
        val = slot_or_time.start_time
    else:
        val = slot_or_time

    if hasattr(val, "strftime"):
        try:
            return val.strftime("%H:%M")
        except Exception:
            pass

    s = str(val or "").strip()
    if not s:
        return ""
    if ":" in s:
        parts = s.split(":")
        if len(parts) >= 2 and parts[0].strip().isdigit() and parts[1].strip()[:2].isdigit():
            return f"{int(parts[0].strip()):02d}:{parts[1].strip()[:2]}"
    return s[:5]


def _format_slot_time_12h(slot_or_time) -> str:
    """Format a SlotMaster / time / 'HH:MM' string into 12-hour display (e.g., '6:30 AM')."""
    from datetime import datetime

    if slot_or_time is None:
        return ""
    if hasattr(slot_or_time, "slot_time") and slot_or_time.slot_time is not None:
        t_val = slot_or_time.slot_time
        if hasattr(t_val, "strftime"):
            return t_val.strftime("%I:%M %p").lstrip("0")
    if hasattr(slot_or_time, "start_time") and slot_or_time.start_time is not None:
        t_val = slot_or_time.start_time
        if hasattr(t_val, "strftime"):
            return t_val.strftime("%I:%M %p").lstrip("0")
    if hasattr(slot_or_time, "strftime"):
        return slot_or_time.strftime("%I:%M %p").lstrip("0")

    hm = _normalize_slot_time_hhmm(slot_or_time)
    try:
        return datetime.strptime(hm, "%H:%M").strftime("%I:%M %p").lstrip("0")
    except Exception:
        return hm


def is_lepam_treatment(therapy_name=None, therapy_code=None) -> bool:
    """
    True when the therapy is marked as Lepam Therapy in TherapyMaster (`is_lepam=True`).
    Handles stale `therapy_code` when `therapy_name` was edited without syncing code.
    Falls back to checking `'lepam'` in `therapy_name` ONLY when no matching TherapyMaster
    record exists in the database (e.g. unit tests without TherapyMaster rows).
    """
    code_str = str(therapy_code).strip() if therapy_code else ""
    name_str = str(therapy_name).strip() if therapy_name else ""

    try:
        from masters.models import TherapyMaster

        def _find_by_name(raw_name):
            hit = (
                TherapyMaster.objects.filter(therapy_name__iexact=raw_name, is_active=True)
                .order_by("-is_lepam", "id")
                .first()
            )
            if hit:
                return hit
            return (
                TherapyMaster.objects.filter(therapy_name__iexact=raw_name)
                .order_by("-is_lepam", "id")
                .first()
            )

        tm_code = None
        if code_str:
            tm_code = (
                TherapyMaster.objects.filter(therapy_code__iexact=code_str, is_active=True)
                .order_by("id")
                .first()
                or TherapyMaster.objects.filter(therapy_code__iexact=code_str)
                .order_by("id")
                .first()
            )

        tm = tm_code
        if tm_code and name_str:
            code_name_norm = " ".join((getattr(tm_code, "therapy_name", "") or "").lower().split())
            passed_name_norm = " ".join(name_str.lower().split())
            if code_name_norm != passed_name_norm:
                tm_name = _find_by_name(name_str)
                if tm_name is not None:
                    tm = tm_name
        elif not tm and name_str:
            tm = _find_by_name(name_str)

        if tm is not None:
            return bool(getattr(tm, "is_lepam", False))
    except Exception:
        pass

    return bool(name_str and "lepam" in name_str.lower())


def get_lepam_restricted_slots() -> list:
    """
    Return ordered list of 'HH:MM' slot strings marked `is_lepam_restricted=True`
    in active SlotMaster rows.
    Returns `[]` when active SlotMaster records exist and none are marked restricted
    (so disabling the toggle in Slot Master removes the restriction cleanly).
    Falls back to `['06:30']` only when SlotMaster has no active rows or is unreadable.
    """
    try:
        from masters.models import SlotMaster

        restricted = list(
            SlotMaster.objects.filter(is_active=True, is_lepam_restricted=True)
            .order_by("slot_time")
            .values_list("slot_time", flat=True)
        )
        if restricted:
            return [
                s.strftime("%H:%M") if hasattr(s, "strftime") else str(s)[:5]
                for s in restricted
            ]
        if SlotMaster.objects.filter(is_active=True).exists():
            return []
    except Exception:
        pass
    return ["06:30"]


def get_lepam_restricted_slot_names() -> list:
    """Return formatted 12-hour names for slots marked `is_lepam_restricted=True`."""
    try:
        from masters.models import SlotMaster

        slots = SlotMaster.objects.filter(is_active=True, is_lepam_restricted=True).order_by("slot_time")
        names = []
        for s in slots:
            time_formatted = s.slot_time.strftime("%I:%M %p").lstrip("0")
            if s.slot_name and s.slot_name.strip():
                s_name = s.slot_name.strip()
                if time_formatted.lower() in s_name.lower() or "am" in s_name.lower() or "pm" in s_name.lower():
                    names.append(s_name)
                else:
                    names.append(f"{s_name} ({time_formatted})")
            else:
                names.append(time_formatted)
        return names
    except Exception:
        return []


def is_slot_restricted_for_lepam(slot_or_time) -> bool:
    """
    Return True if `slot_or_time` is restricted for Lepam treatments according to SlotMaster.
    Checks `slot.is_lepam_restricted` directly for SlotMaster objects, or resolves via
    `get_lepam_restricted_slots()` for strings / time objects / legacy TimeSlot objects.
    """
    if slot_or_time is None:
        return False
    flag = getattr(slot_or_time, "is_lepam_restricted", None)
    if flag is not None:
        return bool(flag)
    slot_hm = _normalize_slot_time_hhmm(slot_or_time)
    if not slot_hm:
        return False
    return slot_hm in set(get_lepam_restricted_slots())


def get_lepam_slot_restriction_message(slot_or_time, therapy_name=None) -> str:
    """Build a consistent human-readable error message when a Lepam therapy hits a restricted slot."""
    label = _format_slot_time_12h(slot_or_time) or _normalize_slot_time_hhmm(slot_or_time) or "this"
    if therapy_name:
        return f"Lepam treatment '{therapy_name}' cannot be scheduled in the {label} slot."
    return f"Lepam treatments cannot be scheduled in the {label} slot."
