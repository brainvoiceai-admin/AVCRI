"""Vasthi therapy identification, slot rules, and cottage-preferred room allocation."""
import re
from allocation_engine.core.primitives.room_utils import get_treatment_rooms_for_staying_room

# Mathra Vasthi (THEB037) is exempt from the Vasthi therapy-group 08:30-only rule.
GROUP_VASTHI_MATHRA_THERAPY_CODE = "THEB037"
# masters.TherapyGroup.name (normalized) for therapies that may use only the 08:30 slot
VASTHI_THERAPY_GROUP_NAME_NORMALIZED = "vasthi"


def is_vasthi_treatment(therapy_name=None, therapy_code=None):
    """
    True when therapy is marked as Vasthi Therapy in TherapyMaster (is_vasthi=True)
    or belongs to the Vasthi therapy group in masters (except Mathra Vasthi THEB037).
    """
    code = (therapy_code or "").strip().upper()
    if code == GROUP_VASTHI_MATHRA_THERAPY_CODE:
        return False
    try:
        from masters.models import TherapyMaster

        tm = None
        if therapy_code:
            tm = (
                TherapyMaster.objects.filter(therapy_code=str(therapy_code).strip())
                .select_related("therapy_group")
                .first()
            )
        if not tm and therapy_name:
            tm = (
                TherapyMaster.objects.filter(therapy_name__iexact=str(therapy_name).strip())
                .select_related("therapy_group")
                .first()
            )
        if tm:
            if getattr(tm, "is_vasthi", False):
                return True
            if getattr(tm, "therapy_group_id", None) and tm.therapy_group:
                gname = (tm.therapy_group.name or "").strip().lower()
                if gname == VASTHI_THERAPY_GROUP_NAME_NORMALIZED:
                    return True
    except Exception:
        pass

    t_str = str(therapy_name or "").strip().lower()
    if "vasthi" in t_str and "mathra" not in t_str:
        return True
    return False


def is_group_vasthi_0830_only(therapy_name, therapy_code=None):
    """Backward-compatible alias: True when therapy is a Vasthi treatment restricted to 08:30 slot."""
    return is_vasthi_treatment(therapy_name, therapy_code)


def get_vasthi_slots():
    """
    Return list of slot times (HH:MM strings) designated for Vasthi treatments.
    Checks SlotMaster.is_vasthi_slot=True; falls back to ['08:30'].
    """
    try:
        from masters.models import SlotMaster
        slots = list(
            SlotMaster.objects.filter(is_active=True, is_vasthi_slot=True).values_list("slot_time", flat=True)
        )
        if slots:
            return [s.strftime("%H:%M") if hasattr(s, "strftime") else str(s)[:5] for s in slots]
    except Exception:
        pass
    return ["08:30"]


def get_vasthi_slot_names():
    """
    Return list of formatted slot names / times for Vasthi treatments.
    Uses slot_name if provided; includes formatted time for clarity.
    """
    try:
        from masters.models import SlotMaster
        slots = SlotMaster.objects.filter(is_active=True, is_vasthi_slot=True).order_by("slot_time")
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
        if names:
            return names
    except Exception:
        pass
    return ["08:30 AM"]


def allocate_vasthi_treatment_room(
    date,
    time_slot,
    last_room=None,
    therapy_name=None,
    patient_id=None,
    patient_staying_room=None,
    patient=None,
    booking_id=None,
    is_wheelchair=False,
    excluded_rooms=None,
):
    """
    Dedicated room allocation function for Vasthi treatments:
    1. Cottage patients (CT-*) preferably receive their matching TRC-* Cottage Room.
    2. If multiple patients share a Cottage Room, only one gets TRC-*; others receive
       suitable standard treatment rooms (TR-1..TR-16, excluding Vamanam/Steam rooms).
    3. Non-Cottage patients follow standard staying-room mapping, then OP fallback.
    4. Wheelchair patients (is_wheelchair=True) are strictly restricted to active
       wheelchair-accessible rooms only, falling back to any available wheelchair-accessible
       room when their mapped/cottage rooms are not accessible.
    """
    from django.db.models import Q
    from Patient.models import RoomBooking, TreatmentRoom

    from Sheduling.models import Booking

    excluded_room_nos = set()
    if excluded_rooms:
        for er in excluded_rooms:
            er_no = er if isinstance(er, str) else getattr(er, "room_no", None)
            if er_no:
                excluded_room_nos.add(str(er_no).strip().upper())

    def check_room_availability(room_no, exclude_trc=False):
        try:
            if room_no and str(room_no).strip().upper() in excluded_room_nos:
                return None
            room = TreatmentRoom.objects.get(room_no=room_no)
            if not room.is_active:
                return None
            if is_wheelchair and not getattr(room, "is_wheelchair_accessible", False):
                return None
            if exclude_trc and room_no.upper().startswith("TRC"):
                return None
            rb_qs = RoomBooking.objects.filter(
                room=room,
                date=date,
                time_slot=time_slot,
                status="BOOKED",
            ).exclude(
                Q(visit__status__in=["cancelled", "failed"])
                | Q(visit__isnull=True, therapy__status="cancelled")
            )
            if booking_id:
                rb_qs = rb_qs.exclude(visit_id=booking_id)
            if rb_qs.exists():
                return None
            b_conflict = Booking.objects.filter(
                room=room,
                date=date,
                timeslot=time_slot,
                status__in=["scheduled", "BOOKED"],
            ).exclude(status__in=["cancelled", "failed"]).exclude(allocation__status="cancelled")
            if booking_id:
                b_conflict = b_conflict.exclude(pk=booking_id)
            if not b_conflict.exists():
                return room
        except TreatmentRoom.DoesNotExist:
            pass
        return None

    def _fallback_wheelchair_room(exclude_trc=False):
        wc_qs = TreatmentRoom.objects.filter(
            is_active=True, is_wheelchair_accessible=True
        ).order_by("room_no")
        for wc_room in wc_qs:
            if exclude_trc and wc_room.room_no.upper().startswith("TRC"):
                continue
            cand = check_room_availability(wc_room.room_no, exclude_trc=exclude_trc)
            if cand:
                return cand
        return None

    # 0. Vasthi room continuity: reuse last_room or patient's previous Vasthi room if available
    continuity_room_nos = []
    if last_room:
        lr_no = last_room if isinstance(last_room, str) else getattr(last_room, "room_no", None)
        if lr_no:
            continuity_room_nos.append(str(lr_no).strip())
    pid = patient_id or (getattr(patient, "id", None) if patient else None)
    if pid:
        try:
            prev_vasthi_bks = (
                Booking.objects.filter(
                    allocation__patient_id=pid,
                    room__isnull=False,
                    room__is_active=True,
                )
                .exclude(status="cancelled")
                .exclude(allocation__status="cancelled")
                .select_related("room", "allocation")
                .order_by("-date", "-id")
            )
            if date:
                prev_vasthi_bks = prev_vasthi_bks.filter(date__lt=date)
            for pbk in prev_vasthi_bks:
                th_name = pbk.snapshot_therapy_name or (pbk.allocation.therapy_name if pbk.allocation else None)
                th_code = pbk.allocation.therapy_code if pbk.allocation else None
                if is_vasthi_treatment(therapy_name=th_name, therapy_code=th_code):
                    r_no = pbk.room.room_no
                    if r_no and r_no not in continuity_room_nos:
                        continuity_room_nos.append(r_no)
                    break
        except Exception:
            pass
    for cont_rno in continuity_room_nos:
        cont_room = check_room_availability(cont_rno)
        if cont_room:
            print(f"[VASTHI ROOM CONTINUITY] Reusing previous Vasthi room {cont_room.room_no} for patient {pid}.")
            return cont_room

    staying_room_str = str(patient_staying_room or "").strip().upper()
    is_cottage = staying_room_str.startswith("CT")

    if is_cottage:
        match = re.match(r"CT-?(\d+)", staying_room_str)
        cottage_room_no = f"TRC-{match.group(1)}" if match else None

        if cottage_room_no:
            c_room = check_room_availability(cottage_room_no)
            if c_room:
                print(f"[VASTHI ROOM ALLOCATION] Cottage patient {staying_room_str} assigned preferred Cottage Room {c_room.room_no}.")
                return c_room

        print(f"[VASTHI ROOM ALLOCATION] Cottage Room {cottage_room_no} unavailable/already assigned for another patient in {staying_room_str}. Assigning to other suitable treatment room...")

        standard_rooms = [f"TR-{i}" for i in range(1, 17)]
        vamanam_rooms = set(TreatmentRoom.objects.filter(is_vamanam_room=True).values_list("room_no", flat=True))
        steam_rooms = set(TreatmentRoom.objects.filter(is_steam_room=True).values_list("room_no", flat=True))

        for cand_room_no in standard_rooms:
            if cand_room_no in vamanam_rooms or cand_room_no in steam_rooms:
                continue
            alt_room = check_room_availability(cand_room_no)
            if alt_room:
                print(f"[VASTHI ROOM ALLOCATION] Cottage patient {staying_room_str} successfully assigned alternative suitable room {alt_room.room_no}.")
                return alt_room

        fallback_rooms = TreatmentRoom.objects.filter(is_active=True).exclude(room_no__startswith="TRC").exclude(room_no__in=vamanam_rooms).order_by("room_no")
        for f_room in fallback_rooms:
            room = check_room_availability(f_room.room_no)
            if room:
                print(f"[VASTHI ROOM ALLOCATION] Cottage patient {staying_room_str} assigned fallback room {room.room_no}.")
                return room

        if is_wheelchair:
            wc_room = _fallback_wheelchair_room(exclude_trc=False)
            if wc_room:
                return wc_room

        print(f"[VASTHI ROOM ALLOCATION] No suitable room available for Cottage patient {staying_room_str} on {date} at {time_slot}.")
        return None

    treatment_rooms = get_treatment_rooms_for_staying_room(patient_staying_room)
    if treatment_rooms:
        for room_no in treatment_rooms:
            room = check_room_availability(room_no)
            if room:
                return room
        if is_wheelchair:
            return _fallback_wheelchair_room(exclude_trc=False)
        return None

    op_rooms = ["TR-9", "TR-10", "TR-11", "TR-12", "TR-13", "TR-14", "TR-5", "TR-6", "TR-7"]
    for room_no in op_rooms:
        room = check_room_availability(room_no, exclude_trc=True)
        if room:
            return room
    if is_wheelchair:
        return _fallback_wheelchair_room(exclude_trc=True)
    return None
