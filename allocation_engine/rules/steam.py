"""Steam therapy identification and dedicated room rules."""


def is_steam_therapy_treatment(therapy_name=None, therapy_code=None):
    """
    True when therapy is marked as Steam Therapy in TherapyMaster (is_steam_therapy=True).
    Such therapy is strictly allocated to designated steam rooms (e.g. TR-12, TR-9).
    """
    try:
        from masters.models import TherapyMaster

        code_str = str(therapy_code).strip() if therapy_code else ""
        name_str = str(therapy_name).strip() if therapy_name else ""

        def _find_by_name(raw_name):
            hit = (
                TherapyMaster.objects.filter(
                    therapy_name__iexact=raw_name, is_active=True
                )
                .order_by("-is_steam_therapy", "id")
                .first()
            )
            if hit:
                return hit
            return (
                TherapyMaster.objects.filter(therapy_name__iexact=raw_name)
                .order_by("-is_steam_therapy", "id")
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
            # Handle stale therapy_code when an allocation's therapy_name was edited without syncing code
            code_name_norm = " ".join((getattr(tm_code, "therapy_name", "") or "").lower().split())
            passed_name_norm = " ".join(name_str.lower().split())
            if code_name_norm != passed_name_norm:
                tm_name = _find_by_name(name_str)
                if tm_name is not None:
                    tm = tm_name
        elif not tm and name_str:
            tm = _find_by_name(name_str)

        if tm and getattr(tm, "is_steam_therapy", False):
            return True
        return False
    except Exception:
        return False


# Backward compatibility alias
is_steam_therapy_530_tr12_only = is_steam_therapy_treatment


def get_steam_therapy_rooms():
    """
    Returns an ordered list of room numbers (str) designated as steam therapy rooms.
    Dynamically fetched from TreatmentRoom where is_steam_room=True and is_active=True.
    Returns [] if Room Master has rooms configured but none are active Steam Rooms.
    Falls back to ['TR-12', 'TR-9'] only when Room Master is empty or unreadable.
    Ensures TR-12 and TR-9 are prioritized first if present.
    """
    try:
        from Patient.models import TreatmentRoom
        rooms = list(
            TreatmentRoom.objects.filter(is_steam_room=True, is_active=True)
            .values_list('room_no', flat=True)
        )
        if rooms:
            def steam_priority(r):
                if r == 'TR-12':
                    return (0, r)
                if r == 'TR-9':
                    return (1, r)
                return (2, r)
            rooms.sort(key=steam_priority)
            return rooms
        if TreatmentRoom.objects.exists():
            return []
    except Exception as e:
        print(f"[STEAM ROOM] Error querying dynamic steam rooms: {e}")
    return ['TR-12', 'TR-9']
