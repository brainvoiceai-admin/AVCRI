"""
Read-only Draft Schedule Conflict & Duplicate Checker (Layer 3A).

Analyzes all active draft bookings for a given date *before* Final Schedule runs
and identifies:
1. Duplicate entries (duplicate drafts or draft duplicating an already-scheduled therapy)
2. Slot conflicts (same-patient same-slot collisions, already-scheduled slot collisions,
   hard-treatment same-session conflicts, missing timeslot, slot-policy violations,
   and pre-assigned therapist slot collisions)
3. Room conflicts (explicit room collisions, Dhara & Pizhichil strict room contention,
   Cottage/Staying-room/Steam/Vamanam/OP room pool exhaustion after scheduling)

This module is strictly read-only and never mutates database state.
"""

from collections import defaultdict
from datetime import datetime
import re

from django.db.models import Q

from allocation_engine.core.allocators.prioritization import get_patient_category_priority
from allocation_engine.core.allocators.slot_policy import get_allowed_slot_values
from allocation_engine.core.primitives.patient_utils import is_patient_active
from allocation_engine.core.primitives.room_utils import get_treatment_rooms_for_staying_room
from allocation_engine.core.primitives.slot_utils import map_to_canonical_slot
from allocation_engine.core.primitives.therapy_catalog import (
    therapy_needs_room,
    therapist_requirements as _core_therapist_requirements,
)
from allocation_engine.rules.dhara_pizhichil import (
    get_dhara_pizhichil_assigned_room,
    is_dhara_pizhichil_treatment,
)
from allocation_engine.rules.hard_treatment import (
    get_slot_session,
    is_hard_treatment,
    patient_has_hard_treatment_in_session,
)
from allocation_engine.rules.steam import get_steam_therapy_rooms, is_steam_therapy_treatment
from allocation_engine.rules.lepam import (
    get_lepam_slot_restriction_message,
    is_lepam_treatment,
    is_slot_restricted_for_lepam,
)
from allocation_engine.rules.vamanam import (
    get_vamanam_rooms_by_tier,
    get_vamanam_slots,
    get_vamanam_timings,
    is_vamanam_treatment,
)
from allocation_engine.rules.vasthi import is_vasthi_treatment
from allocation_engine.rules.wheelchair import get_wheelchair_accessible_rooms


def _room_sort_key(room_no):
    """Match hospital room hierarchy: DS -> NR -> CT -> MG -> FG -> CB -> others."""
    if not room_no or room_no == "—":
        return (99, 999999, "")
    s = str(room_no).strip().upper()
    priorities = {"DS": 1, "NR": 2, "CT": 3, "MG": 4, "FG": 5, "CB": 6}
    prefix_match = re.search(r"([A-Z]{2,})", s)
    num_match = re.search(r"([0-9]+)", s)
    if prefix_match:
        prefix = prefix_match.group(1)
        return (priorities.get(prefix, 90), int(num_match.group(1)) if num_match else 0, s)
    single_match = re.search(r"([A-Z])", s)
    if single_match:
        prefix = single_match.group(1)
        return (priorities.get(prefix, 90), int(num_match.group(1)) if num_match else 0, s)
    return (95, 0, s)


def _slot_key(slot_obj):
    if not slot_obj:
        return None
    st = getattr(slot_obj, "slot_time", None) or getattr(slot_obj, "start_time", None)
    if st and hasattr(st, "strftime"):
        return st.strftime("%H:%M")
    if st:
        return str(st)[:5]
    return None


def _format_slot_12h(slot_obj):
    key = _slot_key(slot_obj)
    if not key:
        return "—"
    try:
        t = datetime.strptime(key, "%H:%M").time()
        return t.strftime("%I:%M %p").lstrip("0")
    except Exception:
        return key


def _patient_identity(patient, alloc=None):
    if patient:
        reg = (getattr(patient, "pat_reg_no", None) or "").strip()
        if reg:
            return f"reg:{reg.upper()}"
        if getattr(patient, "id", None):
            return f"id:{patient.id}"
    if alloc and getattr(alloc, "patient_id", None):
        return f"id:{alloc.patient_id}"
    return "unknown"


def _therapy_identity(alloc, booking=None):
    code = (getattr(alloc, "therapy_code", None) or "").strip().upper()
    if code:
        return f"code:{code}"
    name = (
        getattr(alloc, "therapy_name", None)
        or (getattr(booking, "snapshot_therapy_name", None) if booking else None)
        or ""
    )
    norm = " ".join(str(name).strip().lower().split())
    return f"name:{norm}"


def _is_op_patient(patient):
    if not patient:
        return False
    room_no = (getattr(patient, "pat_room_no", None) or "").strip().upper()
    if room_no.startswith("OP-"):
        return True
    if hasattr(patient, "is_op"):
        try:
            return bool(patient.is_op())
        except Exception:
            pass
    reg = str(getattr(patient, "pat_reg_no", "") or "")
    digits = "".join(ch for ch in reg if ch.isdigit())
    return len(digits) == 5


def _resolve_effective_slot(booking, alloc, is_nurse, is_zero_therapist, slot_by_time):
    """
    Mirror visit_allocator effective slot resolution (Vasthi -> 08:30, Vamanam -> 06:30).
    Returns (raw_slot, effective_slot, auto_note).
    """
    from masters.models import SlotMaster

    raw_slot = getattr(booking, "timeslot", None) or getattr(alloc, "timeslot", None)
    if is_nurse or is_zero_therapist:
        return raw_slot, raw_slot, None

    therapy_name = getattr(alloc, "therapy_name", None) or getattr(booking, "snapshot_therapy_name", None)
    therapy_code = getattr(alloc, "therapy_code", None)
    eff_slot = raw_slot
    auto_note = None

    try:
        if is_vasthi_treatment(therapy_name, therapy_code):
            is_cur_vasthi = bool(
                eff_slot
                and getattr(eff_slot, "is_vasthi_slot", False)
                and getattr(eff_slot, "is_active", True)
            )
            if not is_cur_vasthi:
                vasthi_slot = (
                    SlotMaster.objects.filter(is_vasthi_slot=True, is_active=True)
                    .order_by("slot_time")
                    .first()
                )
                if not vasthi_slot:
                    vasthi_slot = slot_by_time.get("08:30")
                if vasthi_slot:
                    eff_slot = vasthi_slot
                    auto_note = f"Vasthi rule auto-assigns slot to {_format_slot_12h(vasthi_slot)}"
    except Exception:
        pass

    try:
        if is_vamanam_treatment(therapy_name, therapy_code):
            is_cur_vam = bool(
                eff_slot
                and getattr(eff_slot, "is_vamanam_slot", False)
                and getattr(eff_slot, "is_active", True)
            )
            if not is_cur_vam:
                vam_slot = (
                    SlotMaster.objects.filter(is_vamanam_slot=True, is_active=True)
                    .order_by("slot_time")
                    .first()
                )
                if not vam_slot:
                    vam_slot = slot_by_time.get("06:30")
                if vam_slot:
                    eff_slot = vam_slot
                    auto_note = f"Vamanam rule auto-assigns slot to {_format_slot_12h(vam_slot)}"
    except Exception:
        pass

    if eff_slot is not None:
        try:
            canon = map_to_canonical_slot(eff_slot)
            if canon:
                eff_slot = canon
        except Exception:
            pass

    return raw_slot, eff_slot, auto_note


def _booking_priority_key(ctx):
    """Mirror bulk_allocator priority ordering so room simulation matches Final Schedule."""
    alloc = ctx["alloc"]
    booking = ctx["booking"]
    patient = ctx["patient"]

    from Sheduling.vip_service import is_patient_vip

    cat_rank = get_patient_category_priority(patient, allocation=alloc, bookings=[booking])
    is_vip = bool(
        is_patient_vip(patient)
        or getattr(booking, "is_vip", False)
        or getattr(alloc, "is_vip", False)
    )
    vip_rank = 0 if is_vip else 1

    has_roster = False
    for pid_check in [getattr(patient, "id", None), getattr(patient, "pat_reg_no", None)]:
        if pid_check:
            try:
                from Sheduling.preferred_therapist_service import get_active_preferred_roster

                if get_active_preferred_roster(pid_check):
                    has_roster = True
                    break
            except Exception:
                pass
    roster_rank = 0 if has_roster else 1
    op_rank = 1 if ctx["is_op"] else 0
    from_date = getattr(alloc, "from_date", None) or booking.date
    return (cat_rank, vip_rank, roster_rank, op_rank, from_date, booking.id)


def _get_candidate_room_pool(ctx, room_map):
    """
    Determine eligible room_no list (ordered) and pool label for a room-requiring booking.
    Mirrors allocation_engine.core.allocators.room_allocator.allocate_treatment_room.
    """
    alloc = ctx["alloc"]
    booking = ctx["booking"]
    patient = ctx["patient"]
    therapy_name = ctx["therapy_name"]
    therapy_code = ctx["therapy_code"]
    is_wc = ctx["is_wheelchair"]
    pat_room_no = ctx["patient_room_no"]
    is_op = ctx["is_op"]

    def _filter_valid(room_nos, exclude_trc=False):
        valid = []
        seen = set()
        for r_no in room_nos:
            if not r_no or r_no in seen:
                continue
            r_obj = room_map.get(r_no)
            if not r_obj or not getattr(r_obj, "is_active", False):
                continue
            if exclude_trc and r_no.upper().startswith("TRC"):
                continue
            if is_wc and not getattr(r_obj, "is_wheelchair_accessible", False):
                continue
            seen.add(r_no)
            valid.append(r_no)
        return valid

    # 1. Steam therapy
    if is_steam_therapy_treatment(therapy_name, therapy_code):
        steam_rooms = get_steam_therapy_rooms()
        return "steam", _filter_valid(steam_rooms), f"Steam therapy rooms ({', '.join(steam_rooms) or 'none configured'})"

    # 2. Vamanam therapy
    if is_vamanam_treatment(therapy_name, therapy_code):
        primary, secondary = get_vamanam_rooms_by_tier()
        v_rooms = list(primary) + list(secondary)
        return "vamanam", _filter_valid(v_rooms), f"Vamanam rooms ({', '.join(v_rooms) or 'none configured'})"

    # 3. Vasthi therapy
    if is_vasthi_treatment(therapy_name, therapy_code):
        staying_upper = (pat_room_no or "").strip().upper()
        if staying_upper.startswith("CT"):
            m = re.match(r"CT-?(\d+)", staying_upper)
            candidates = []
            if m:
                candidates.append(f"TRC-{m.group(1)}")
            vamanam_set = {r.room_no for r in room_map.values() if getattr(r, "is_vamanam_room", False)}
            steam_set = {r.room_no for r in room_map.values() if getattr(r, "is_steam_room", False)}
            for i in range(1, 17):
                cand = f"TR-{i}"
                if cand not in vamanam_set and cand not in steam_set:
                    candidates.append(cand)
            for r_no in sorted(room_map.keys()):
                if not r_no.upper().startswith("TRC") and r_no not in vamanam_set:
                    candidates.append(r_no)
            if is_wc:
                candidates.extend(get_wheelchair_accessible_rooms())
            return "vasthi_cottage", _filter_valid(candidates), f"Vasthi cottage & fallback rooms for {staying_upper}"

        mapped = get_treatment_rooms_for_staying_room(pat_room_no)
        if mapped:
            candidates = list(mapped)
            if is_wc:
                candidates.extend(get_wheelchair_accessible_rooms())
            return "vasthi_staying", _filter_valid(candidates), f"Vasthi staying room mapping for {pat_room_no} ({', '.join(mapped)})"

        op_vasthi = ["TR-9", "TR-10", "TR-11", "TR-12", "TR-13", "TR-14", "TR-5", "TR-6", "TR-7"]
        if is_wc:
            op_vasthi.extend(get_wheelchair_accessible_rooms())
        return "vasthi_op", _filter_valid(op_vasthi, exclude_trc=True), "Vasthi treatment rooms"

    # 4. Dhara & Pizhichil strict room continuity
    if is_dhara_pizhichil_treatment(therapy_name=therapy_name, therapy_code=therapy_code):
        assigned = get_dhara_pizhichil_assigned_room(
            patient_id=getattr(patient, "id", None),
            patient=patient,
            allocation=alloc,
        )
        if assigned and not (is_wc and not getattr(assigned, "is_wheelchair_accessible", False)):
            return (
                "dhara_strict",
                _filter_valid([assigned.room_no]),
                f"Strict Dhara & Pizhichil continuity room ({assigned.room_no})",
            )

    # 5. Standard Staying Room mapping
    staying_upper = (pat_room_no or "").strip().upper()
    is_op_prefix = staying_upper.startswith("OP-")
    if pat_room_no and not is_op_prefix:
        mapped = get_treatment_rooms_for_staying_room(pat_room_no)
        if mapped:
            candidates = list(mapped)
            if is_wc:
                candidates.extend(get_wheelchair_accessible_rooms())
            return (
                "staying_room",
                _filter_valid(candidates),
                f"Treatment rooms for staying room {pat_room_no} ({', '.join(mapped)})",
            )

    # 6. OP patient mapping
    if is_op:
        if staying_upper.startswith("CT"):
            m = re.match(r"CT-?(\d+)", staying_upper)
            if m:
                trc = f"TRC-{m.group(1)}"
                candidates = [trc]
                if is_wc:
                    candidates.extend(
                        r for r in get_wheelchair_accessible_rooms()
                        if not r.upper().startswith("TRC")
                    )
                return "op_cottage", _filter_valid(candidates), f"Cottage treatment room {trc} for {staying_upper}"
        op_rooms = [f"TR-{i}" for i in range(1, 17)]
        if is_wc:
            op_rooms.extend(get_wheelchair_accessible_rooms())
        return "op_standard", _filter_valid(op_rooms, exclude_trc=True), "OP treatment rooms (TR-1 to TR-16)"

    # 7. Fallback (no staying room and not OP)
    fallback_nos = sorted(
        r_no for r_no in room_map.keys() if not r_no.upper().startswith("TRC")
    )
    return "fallback", _filter_valid(fallback_nos, exclude_trc=True), "General treatment rooms"


def check_draft_schedule_conflicts(target_date):
    """
    Read-only analysis of draft therapies on `target_date` to detect:
    - Duplicate entries
    - Slot conflicts (same-patient, hard-treatment session, missing slot, slot policy, pre-assigned therapist)
    - Room conflicts (explicit room & post-scheduling simulated room pool conflicts)
    """
    from Patient.models import RoomBooking, TherapistBooking, TreatmentRoom
    from Sheduling.models import Booking
    from Sheduling.nurse_allocation import is_nurse_treatment
    from masters.models import SlotMaster, get_staying_room_display_number

    if isinstance(target_date, str):
        try:
            target_date_obj = datetime.strptime(target_date.strip(), "%Y-%m-%d").date()
        except ValueError:
            return {"success": False, "error": f"Invalid date format: {target_date}. Expected YYYY-MM-DD."}
    else:
        target_date_obj = target_date

    date_iso = target_date_obj.isoformat()

    slot_by_time = {}
    for sm in SlotMaster.objects.filter(is_active=True):
        sk = _slot_key(sm)
        if sk and sk not in slot_by_time:
            slot_by_time[sk] = sm

    room_map = {r.room_no: r for r in TreatmentRoom.objects.all()}

    draft_qs = (
        Booking.objects.filter(date=target_date_obj, status="draft")
        .exclude(allocation__status="cancelled")
        .select_related("allocation", "allocation__patient", "timeslot", "room", "allocation__room")
        .prefetch_related("assignments__therapist")
        .order_by("allocation__patient__pat_name", "id")
    )

    active_cache = {}
    draft_contexts = []
    for bk in draft_qs:
        alloc = bk.allocation
        patient = getattr(alloc, "patient", None) if alloc else None
        pat_reg_no = (getattr(patient, "pat_reg_no", None) or "").strip() if patient else ""
        if pat_reg_no:
            if pat_reg_no not in active_cache:
                try:
                    active_cache[pat_reg_no] = bool(is_patient_active(pat_reg_no))
                except Exception:
                    active_cache[pat_reg_no] = True
            if not active_cache[pat_reg_no]:
                continue

        therapy_name = (getattr(alloc, "therapy_name", None) or bk.snapshot_therapy_name or "").strip()
        therapy_code = (getattr(alloc, "therapy_code", None) or "").strip()
        is_nurse = is_nurse_treatment(therapy_code, therapy_name) is not None
        try:
            req = _core_therapist_requirements(alloc, default_total_if_missing=1)
        except Exception:
            req = {"total": 1}
        is_zero_therapist = (not is_nurse) and (int(req.get("total", 1) or 0) == 0)

        raw_slot, eff_slot, auto_slot_note = _resolve_effective_slot(
            bk, alloc, is_nurse, is_zero_therapist, slot_by_time
        )

        needs_room = False
        if not is_nurse and not is_zero_therapist:
            try:
                needs_room = bool(therapy_needs_room(alloc)) or bool(getattr(bk, "room", None))
            except Exception:
                needs_room = bool(getattr(bk, "room", None))

        pat_room_no = (getattr(patient, "pat_room_no", None) or "").strip() if patient else ""
        pat_room_display = (get_staying_room_display_number(pat_room_no) or pat_room_no) if pat_room_no else ""
        is_wc = bool(getattr(bk, "is_wheelchair", False) or getattr(alloc, "is_wheelchair", False) or (patient and getattr(patient, "is_wheelchair", False)))

        draft_contexts.append({
            "booking": bk,
            "booking_id": bk.id,
            "alloc": alloc,
            "allocation_id": alloc.id if alloc else None,
            "patient": patient,
            "patient_id": getattr(patient, "id", None),
            "patient_name": (getattr(patient, "pat_name", None) or "Unknown Patient").strip(),
            "patient_reg_no": pat_reg_no or "—",
            "patient_key": _patient_identity(patient, alloc),
            "patient_room_no": pat_room_no,
            "patient_room_display": pat_room_display,
            "is_op": _is_op_patient(patient),
            "is_wheelchair": is_wc,
            "therapy_name": therapy_name,
            "therapy_code": therapy_code,
            "therapy_key": _therapy_identity(alloc, bk),
            "is_nurse": is_nurse,
            "is_zero_therapist": is_zero_therapist,
            "needs_room": needs_room,
            "therapy_category": (req.get("therapy_category") or "").strip(),
            "is_hard": (not is_nurse and not is_zero_therapist and is_hard_treatment(alloc, therapy_name=therapy_name, therapy_code=therapy_code)),
            "is_special": (not is_nurse and not is_zero_therapist and str(req.get("therapy_category") or "").strip().lower() == "special"),
            "raw_slot": raw_slot,
            "raw_slot_key": _slot_key(raw_slot),
            "raw_slot_display": _format_slot_12h(raw_slot),
            "eff_slot": eff_slot,
            "eff_slot_key": _slot_key(eff_slot),
            "eff_slot_display": _format_slot_12h(eff_slot),
            "auto_slot_note": auto_slot_note,
            "explicit_room": getattr(bk, "room", None),
            "preassigned_therapists": [
                a.therapist for a in bk.assignments.all() if getattr(a, "status", "assigned") == "assigned" and getattr(a, "therapist", None)
            ],
        })

    if not draft_contexts:
        return {
            "success": True,
            "date": date_iso,
            "has_conflicts": False,
            "total_draft_count": 0,
            "summary": {
                "total_issues": 0,
                "duplicate_count": 0,
                "slot_conflict_count": 0,
                "room_conflict_count": 0,
                "affected_booking_count": 0,
            },
            "conflicts": [],
            "booking_flags": {},
        }

    # Build lookup of existing active scheduled/booked entries on target_date
    sched_bookings = list(
        Booking.objects.filter(date=target_date_obj, status__in=["scheduled", "BOOKED"])
        .exclude(allocation__status="cancelled")
        .select_related("allocation", "allocation__patient", "timeslot", "room")
    )
    active_rbs = list(
        RoomBooking.objects.filter(date=target_date_obj, status="BOOKED")
        .exclude(Q(therapy__status="cancelled") | Q(visit__status="cancelled") | Q(visit__allocation__status="cancelled"))
        .select_related("room", "time_slot", "visit", "visit__allocation", "visit__allocation__patient")
    )
    active_tbs = list(
        TherapistBooking.objects.filter(date=target_date_obj, status="BOOKED")
        .exclude(visit__status="cancelled")
        .select_related("therapist", "time_slot", "visit", "visit__patient")
    )

    # Index scheduled entries by patient and by (room, slot)
    sched_by_patient_therapy = defaultdict(list)
    sched_by_patient_slot = defaultdict(list)
    sched_hard_by_patient_session = defaultdict(list)
    occupied_rooms_by_slot = defaultdict(dict)  # slot_key -> {room_no: info}
    sched_therapist_slots = defaultdict(list)  # (therapist_code, slot_key) -> [info]

    patient_snap_key_by_id = {}
    for ctx in draft_contexts:
        if ctx["patient_id"]:
            patient_snap_key_by_id[ctx["patient_id"]] = ctx["patient_key"]

    def _pat_key_from_id(pid, fallback_patient=None):
        if fallback_patient:
            return _patient_identity(fallback_patient)
        if pid in patient_snap_key_by_id:
            return patient_snap_key_by_id[pid]
        return f"id:{pid}" if pid else "unknown"

    for sb in sched_bookings:
        s_alloc = sb.allocation
        s_pat = getattr(s_alloc, "patient", None) if s_alloc else None
        s_pkey = _patient_identity(s_pat, s_alloc)
        s_tname = (getattr(s_alloc, "therapy_name", None) or sb.snapshot_therapy_name or "").strip()
        s_tkey = _therapy_identity(s_alloc, sb)
        s_slot_key = _slot_key(sb.timeslot)
        s_slot_disp = _format_slot_12h(sb.timeslot)
        s_room_no = sb.room.room_no if sb.room else None

        info = {
            "booking_id": sb.id,
            "patient_name": getattr(s_pat, "pat_name", None) or "Scheduled Patient",
            "patient_reg_no": getattr(s_pat, "pat_reg_no", None) or "—",
            "therapy_name": s_tname,
            "slot_display": s_slot_disp,
            "room_no": s_room_no,
            "status": "scheduled",
        }
        sched_by_patient_therapy[(s_pkey, s_tkey)].append(info)

        s_is_nurse = is_nurse_treatment(getattr(s_alloc, "therapy_code", None), s_tname) is not None
        try:
            s_req = _core_therapist_requirements(s_alloc, default_total_if_missing=1)
            s_zero = (not s_is_nurse) and (int(s_req.get("total", 1) or 0) == 0)
        except Exception:
            s_zero = False

        if s_slot_key and not s_is_nurse and not s_zero:
            sched_by_patient_slot[(s_pkey, s_slot_key)].append(info)
            if is_hard_treatment(s_alloc, therapy_name=s_tname, therapy_code=getattr(s_alloc, "therapy_code", None)):
                sess = get_slot_session(sb.timeslot)
                if sess:
                    sched_hard_by_patient_session[(s_pkey, sess)].append(info)

        if s_room_no and s_slot_key:
            occupied_rooms_by_slot[s_slot_key][s_room_no] = info

    for rb in active_rbs:
        r_no = rb.room.room_no if rb.room else None
        sk = _slot_key(rb.time_slot)
        v_alloc = getattr(rb.visit, "allocation", None) if rb.visit else rb.therapy
        v_pat = getattr(v_alloc, "patient", None) if v_alloc else None
        p_key = _pat_key_from_id(rb.patient_id, v_pat)
        info = {
            "booking_id": getattr(rb.visit, "id", None),
            "patient_name": getattr(v_pat, "pat_name", None) or f"Patient #{rb.patient_id or ''}".strip(),
            "patient_reg_no": getattr(v_pat, "pat_reg_no", None) or "—",
            "therapy_name": rb.therapy_name or (getattr(v_alloc, "therapy_name", None) or "Booked Therapy"),
            "slot_display": _format_slot_12h(rb.time_slot),
            "room_no": r_no,
            "status": "booked",
        }
        if r_no and sk and r_no not in occupied_rooms_by_slot[sk]:
            occupied_rooms_by_slot[sk][r_no] = info
        if sk and rb.patient_id:
            # Avoid duplicating same booking info if already recorded from sched_bookings
            existing_bids = {x.get("booking_id") for x in sched_by_patient_slot[(p_key, sk)] if x.get("booking_id")}
            if not info["booking_id"] or info["booking_id"] not in existing_bids:
                sched_by_patient_slot[(p_key, sk)].append(info)

    for tb in active_tbs:
        sk = _slot_key(tb.time_slot)
        t_code = getattr(tb.therapist, "therapist_code", None) if tb.therapist else None
        v_pat = getattr(tb.visit, "patient", None) if tb.visit else None
        p_key = _pat_key_from_id(tb.patient_id, v_pat)
        info = {
            "booking_id": None,
            "patient_name": getattr(v_pat, "pat_name", None) or f"Patient #{tb.patient_id or ''}".strip(),
            "patient_reg_no": getattr(v_pat, "pat_reg_no", None) or "—",
            "therapy_name": tb.therapy_name or (getattr(tb.visit, "therapy_name", None) or "Booked Therapy"),
            "slot_display": _format_slot_12h(tb.time_slot),
            "room_no": None,
            "status": "booked",
        }
        if t_code and sk:
            sched_therapist_slots[(t_code, sk)].append(info)
        if sk and tb.patient_id and not sched_by_patient_slot[(p_key, sk)]:
            sched_by_patient_slot[(p_key, sk)].append(info)

    conflicts = []
    booking_flags = defaultdict(lambda: {"categories": [], "badges": [], "highest_severity": "warning", "messages": []})
    badge_labels = {
        "duplicate_entry": "Duplicate",
        "slot_conflict": "Slot Conflict",
        "room_conflict": "Room Conflict",
    }

    def _add_booking_flag(bid, category, severity, msg):
        entry = booking_flags[str(bid)]
        if category not in entry["categories"]:
            entry["categories"].append(category)
        lbl = badge_labels.get(category, category)
        if lbl not in entry["badges"]:
            entry["badges"].append(lbl)
        if severity == "error":
            entry["highest_severity"] = "error"
        if msg not in entry["messages"]:
            entry["messages"].append(msg)

    def _ctx_brief(c):
        return {
            "booking_id": c["booking_id"],
            "patient_name": c["patient_name"],
            "patient_reg_no": c["patient_reg_no"],
            "therapy_name": c["therapy_name"],
            "slot_display": c["eff_slot_display"],
            "room_no": c["explicit_room"].room_no if c["explicit_room"] else (c["patient_room_no"] or None),
            "status": "draft",
        }

    def _emit_conflict(
        *,
        conflict_id,
        category,
        severity,
        code,
        title,
        message,
        recommendation,
        ctx,
        conflicting_with,
        actions,
        flag_peers=None,
    ):
        conflicts.append({
            "id": conflict_id,
            "category": category,
            "severity": severity,
            "code": code,
            "title": title,
            "message": message,
            "recommendation": recommendation,
            "booking_id": ctx["booking_id"],
            "allocation_id": ctx["allocation_id"],
            "patient_id": ctx["patient_id"],
            "patient_name": ctx["patient_name"],
            "patient_reg_no": ctx["patient_reg_no"],
            "patient_room_no": ctx["patient_room_display"] or ctx["patient_room_no"] or "—",
            "therapy_name": ctx["therapy_name"],
            "therapy_code": ctx["therapy_code"],
            "is_nurse_treatment": ctx["is_nurse"],
            "slot_id": ctx["raw_slot"].id if ctx["raw_slot"] else None,
            "slot_time": ctx["raw_slot_key"],
            "slot_display": ctx["raw_slot_display"],
            "effective_slot_id": ctx["eff_slot"].id if ctx["eff_slot"] else None,
            "effective_slot_time": ctx["eff_slot_key"],
            "effective_slot_display": ctx["eff_slot_display"],
            "from_date": getattr(ctx["alloc"], "from_date", None).strftime("%d/%m/%Y") if getattr(ctx["alloc"], "from_date", None) else "—",
            "to_date": getattr(ctx["alloc"], "to_date", None).strftime("%d/%m/%Y") if getattr(ctx["alloc"], "to_date", None) else "—",
            "auto_slot_note": ctx["auto_slot_note"],
            "room_no": ctx["explicit_room"].room_no if ctx["explicit_room"] else None,
            "conflicting_with": conflicting_with,
            "actions": actions,
        })
        _add_booking_flag(ctx["booking_id"], category, severity, message)
        for peer in (flag_peers or []):
            _add_booking_flag(peer["booking_id"], category, severity, message)

    # ------------------------------------------------------------------
    # 1. DUPLICATE ENTRIES CHECK (All draft therapies: Therapist + Nurse)
    #    Group all duplicates for the same (patient, therapy) together!
    # ------------------------------------------------------------------
    drafts_by_pat_therapy = defaultdict(list)
    for ctx in draft_contexts:
        drafts_by_pat_therapy[(ctx["patient_key"], ctx["therapy_key"])].append(ctx)

    duplicate_redundant_booking_ids = set()
    vamanam_slots_list = get_vamanam_slots()

    def _slot_constraint_info(c):
        if c["is_nurse"] or c["is_zero_therapist"]:
            return False, None
        if is_vasthi_treatment(c["therapy_name"], c["therapy_code"]):
            note = "Vasthi (8:30 AM Only)"
            if c.get("auto_slot_note"):
                note = f"Vasthi (8:30 AM Only • entered {c['raw_slot_display']})"
            return True, note
        if is_vamanam_treatment(c["therapy_name"], c["therapy_code"]) and len(vamanam_slots_list) <= 1:
            return True, f"Vamanam ({c['eff_slot_display']} Only)"
        return False, None

    def _build_entry_row(c):
        is_fixed, constraint_label = _slot_constraint_info(c)
        can_change = (not c["is_nurse"]) and (not c["is_zero_therapist"]) and (not is_fixed)
        return {
            "booking_id": c["booking_id"],
            "allocation_id": c["allocation_id"],
            "therapy_name": c["therapy_name"],
            "slot_display": c["eff_slot_display"],
            "slot_time": c["eff_slot_key"] or "23:59",
            "from_date": getattr(c["alloc"], "from_date", None).strftime("%d/%m/%Y") if getattr(c["alloc"], "from_date", None) else "—",
            "to_date": getattr(c["alloc"], "to_date", None).strftime("%d/%m/%Y") if getattr(c["alloc"], "to_date", None) else "—",
            "status": "draft",
            "is_fixed_slot": is_fixed,
            "constraint_label": constraint_label,
            "can_change_slot": can_change,
            "can_remove": True,
        }

    def _build_sched_entry_row(s):
        return {
            "booking_id": s.get("booking_id"),
            "allocation_id": None,
            "therapy_name": s.get("therapy_name") or "Scheduled Therapy",
            "slot_display": s.get("slot_display") or "—",
            "slot_time": "00:00",
            "from_date": "—",
            "to_date": "—",
            "status": "scheduled",
            "is_fixed_slot": True,
            "constraint_label": "Already Scheduled",
            "can_change_slot": False,
            "can_remove": False,
        }

    for (pkey, tkey), group in drafts_by_pat_therapy.items():
        existing_sched = sched_by_patient_therapy.get((pkey, tkey), [])
        if len(group) <= 1 and not existing_sched:
            continue

        sorted_group = sorted(
            group,
            key=lambda c: (c["eff_slot_key"] or "23:59", c["booking_id"]),
        )
        primary_priority = sorted(group, key=_booking_priority_key)[0]

        if existing_sched:
            # All drafts in this group duplicate an already-scheduled therapy
            for c in sorted_group:
                duplicate_redundant_booking_ids.add(c["booking_id"])
            entries = [_build_sched_entry_row(s) for s in existing_sched] + [_build_entry_row(c) for c in sorted_group]
            slot_summary = ", ".join(c["eff_slot_display"] for c in sorted_group)
            rep = sorted_group[0]
            msg = (
                f"Duplicate of scheduled therapy: {rep['patient_name']} ({rep['patient_reg_no']}) already has "
                f"'{rep['therapy_name']}' scheduled ({existing_sched[0]['slot_display']}) and {len(sorted_group)} draft entry(ies) ({slot_summary}) on {date_iso}."
            )
            _emit_conflict(
                conflict_id=f"dup_sched_{rep['booking_id']}",
                category="duplicate_entry",
                severity="error",
                code="duplicate_scheduled_therapy",
                title=f"Already Scheduled Therapy ({len(entries)} entries)",
                message=msg,
                recommendation="Remove the duplicate draft entry(ies) before running Final Schedule.",
                ctx=rep,
                conflicting_with=existing_sched[:3],
                actions=["remove_draft"],
                flag_peers=sorted_group[1:],
            )
            conflicts[-1]["entries"] = entries
        else:
            # Multiple draft entries for the same patient + same therapy
            for c in sorted_group:
                if c["booking_id"] != primary_priority["booking_id"]:
                    duplicate_redundant_booking_ids.add(c["booking_id"])

            entries = [_build_entry_row(c) for c in sorted_group]
            rep = sorted_group[-1] if len(sorted_group) > 1 else sorted_group[0]
            slot_summary = ", ".join(c["eff_slot_display"] for c in sorted_group)
            msg = (
                f"Duplicate draft entries ({len(sorted_group)}): {rep['patient_name']} ({rep['patient_reg_no']}) has "
                f"'{rep['therapy_name']}' entered {len(sorted_group)} times on {date_iso} ({slot_summary})."
            )
            _emit_conflict(
                conflict_id=f"dup_draft_grp_{sorted_group[0]['booking_id']}",
                category="duplicate_entry",
                severity="error",
                code="duplicate_draft_therapy",
                title=f"Duplicate Draft Entries ({len(sorted_group)})",
                message=msg,
                recommendation="Keep only one entry and remove the extra duplicate(s), or change slot if a different therapy was intended.",
                ctx=rep,
                conflicting_with=[_ctx_brief(c) for c in sorted_group if c["booking_id"] != rep["booking_id"]],
                actions=["remove_draft"] + ([] if rep["is_nurse"] or rep["is_zero_therapist"] else ["change_slot"]),
                flag_peers=sorted_group,
            )
            conflicts[-1]["entries"] = entries

    # ------------------------------------------------------------------
    # 2. SLOT CONFLICTS CHECK (Therapist-requiring non-nurse therapies)
    #    Skip redundant duplicate copies so they are not misreported as
    #    separate Hard-treatment / self-slot conflicts.
    # ------------------------------------------------------------------
    therapist_drafts = [c for c in draft_contexts if not c["is_nurse"] and not c["is_zero_therapist"]]
    active_therapist_drafts = [c for c in therapist_drafts if c["booking_id"] not in duplicate_redundant_booking_ids]
    slot_blocked_booking_ids = set(duplicate_redundant_booking_ids)

    # 2a. Missing time slot
    for ctx in active_therapist_drafts:
        if not ctx["eff_slot"]:
            slot_blocked_booking_ids.add(ctx["booking_id"])
            msg = (
                f"No time slot assigned for {ctx['patient_name']} ({ctx['patient_reg_no']}) - "
                f"'{ctx['therapy_name']}'. Final Schedule requires a valid time slot."
            )
            _emit_conflict(
                conflict_id=f"slot_missing_{ctx['booking_id']}",
                category="slot_conflict",
                severity="error",
                code="missing_timeslot",
                title="Missing Time Slot",
                message=msg,
                recommendation="Assign an available time slot to this draft therapy before scheduling.",
                ctx=ctx,
                conflicting_with=[],
                actions=["change_slot", "remove_draft"],
            )

    # 2b. Vamanam slot exclusivity & capacity check
    # Regular therapies CAN use 06:30 AM if NO Vamanam treatment is scheduled/drafted in that slot on target_date.
    # Exclusive early timings (05:00, 05:30) are always reserved for Vamanam.
    vamanam_slots = set(get_vamanam_slots())
    exclusive_early_vamanam_slots = {"05:00", "05:30"}
    vamanam_drafts = []
    vamanam_active_slots = defaultdict(list)  # slot_key -> [brief info]

    for sb in sched_bookings:
        s_alloc = sb.allocation
        s_tname = getattr(s_alloc, "therapy_name", None) or sb.snapshot_therapy_name
        s_tcode = getattr(s_alloc, "therapy_code", None)
        if is_vamanam_treatment(s_tname, s_tcode):
            s_sk = _slot_key(sb.timeslot)
            if s_sk:
                s_pat = getattr(s_alloc, "patient", None) if s_alloc else None
                vamanam_active_slots[s_sk].append({
                    "booking_id": sb.id,
                    "patient_name": getattr(s_pat, "pat_name", None) or "Scheduled Patient",
                    "patient_reg_no": getattr(s_pat, "pat_reg_no", None) or "—",
                    "therapy_name": s_tname,
                    "slot_display": _format_slot_12h(sb.timeslot),
                    "room_no": sb.room.room_no if sb.room else None,
                    "status": "scheduled",
                })

    for ctx in active_therapist_drafts:
        if not ctx["eff_slot"]:
            continue
        if is_vamanam_treatment(ctx["therapy_name"], ctx["therapy_code"]):
            vamanam_drafts.append(ctx)
            if ctx["eff_slot_key"]:
                vamanam_active_slots[ctx["eff_slot_key"]].append(_ctx_brief(ctx))

    for ctx in active_therapist_drafts:
        if not ctx["eff_slot"]:
            continue
        is_vam = is_vamanam_treatment(ctx["therapy_name"], ctx["therapy_code"])
        if is_vam:
            continue
        sk = ctx["eff_slot_key"]
        is_vam_slot = bool(getattr(ctx["eff_slot"], "is_vamanam_slot", False)) or (sk in vamanam_slots)

        if sk in exclusive_early_vamanam_slots:
            slot_blocked_booking_ids.add(ctx["booking_id"])
            msg = (
                f"Slot {ctx['eff_slot_display']} is an exclusive Vamanam timing and cannot be used for "
                f"'{ctx['therapy_name']}'."
            )
            _emit_conflict(
                conflict_id=f"slot_vam_excl_{ctx['booking_id']}",
                category="slot_conflict",
                severity="error",
                code="slot_policy_violation",
                title="Vamanam-Only Slot Conflict",
                message=msg,
                recommendation="Change the time slot to a regular treatment slot.",
                ctx=ctx,
                conflicting_with=[],
                actions=["change_slot", "remove_draft"],
            )
            continue

        if is_vam_slot and sk in vamanam_active_slots:
            slot_blocked_booking_ids.add(ctx["booking_id"])
            vam_peers = vamanam_active_slots[sk]
            msg = (
                f"Vamanam conflict at {ctx['eff_slot_display']}: A Vamanam treatment ({vam_peers[0]['patient_name']}) "
                f"is active in this slot on {date_iso}, so regular therapy '{ctx['therapy_name']}' cannot be scheduled here."
            )
            _emit_conflict(
                conflict_id=f"slot_vam_excl_{ctx['booking_id']}",
                category="slot_conflict",
                severity="error",
                code="slot_policy_violation",
                title="Vamanam Slot Conflict",
                message=msg,
                recommendation="Change the time slot to another slot because Vamanam is scheduled in 6:30 AM on this date.",
                ctx=ctx,
                conflicting_with=vam_peers[:3],
                actions=["change_slot", "remove_draft"],
            )
            continue

        # Hard / Special treatment restriction: 11:30 AM and 5:30 PM (17:30) are not allowed
        if (ctx["is_hard"] or ctx["is_special"]) and sk in ("11:30", "17:30"):
            slot_blocked_booking_ids.add(ctx["booking_id"])
            cat_lbl = "Special" if ctx["is_special"] else "Hard"
            msg = (
                f"{cat_lbl} treatment slot restriction: '{ctx['therapy_name']}' for {ctx['patient_name']} "
                f"({ctx['patient_reg_no']}) cannot be scheduled in the {ctx['eff_slot_display']} slot (11:30 AM and 5:30 PM are restricted for {cat_lbl} treatments)."
            )
            _emit_conflict(
                conflict_id=f"slot_hard_restrict_{ctx['booking_id']}",
                category="slot_conflict",
                severity="error",
                code="slot_policy_violation",
                title=f"{cat_lbl} Treatment Slot Restriction",
                message=msg,
                recommendation="Move this treatment to an allowed slot (6:30 AM, 8:30 AM, 10:00 AM, 2:30 PM, or 4:00 PM).",
                ctx=ctx,
                conflicting_with=[],
                actions=["change_slot", "remove_draft"],
            )
            continue

        # Lepam treatment restriction: dynamic SlotMaster.is_lepam_restricted check
        if is_lepam_treatment(ctx.get("therapy_name"), ctx.get("therapy_code")) and is_slot_restricted_for_lepam(sk):
            slot_blocked_booking_ids.add(ctx["booking_id"])
            msg = (
                f"Lepam slot restriction: {get_lepam_slot_restriction_message(sk, ctx['therapy_name'])} "
                f"(Patient: {ctx['patient_name']})"
            )
            _emit_conflict(
                conflict_id=f"slot_lepam_restrict_{ctx['booking_id']}",
                category="slot_conflict",
                severity="error",
                code="slot_policy_violation",
                title="Lepam Slot Restriction",
                message=msg,
                recommendation="Move this Lepam treatment to another allowed slot.",
                ctx=ctx,
                conflicting_with=[],
                actions=["change_slot", "remove_draft"],
            )

    if vamanam_drafts:
        try:
            configured_vam_timings = get_vamanam_timings()
            max_vam = len(configured_vam_timings)
            sched_vam_count = sum(
                1
                for sb in sched_bookings
                if is_vamanam_treatment(
                    getattr(sb.allocation, "therapy_name", None) or sb.snapshot_therapy_name,
                    getattr(sb.allocation, "therapy_code", None),
                )
            )
            if max_vam == 0 or (sched_vam_count + len(vamanam_drafts)) > max_vam:
                overflow_start = max(0, max_vam - sched_vam_count)
                for extra_vam in vamanam_drafts[overflow_start:]:
                    msg = (
                        f"Vamanam timing capacity exceeded on {date_iso}: maximum {max_vam} Vamanam slot(s) configured "
                        f"({sched_vam_count} scheduled, {len(vamanam_drafts)} in draft)."
                    )
                    _emit_conflict(
                        conflict_id=f"slot_vam_cap_{extra_vam['booking_id']}",
                        category="slot_conflict",
                        severity="warning",
                        code="slot_policy_violation",
                        title="Vamanam Timing Capacity Exceeded",
                        message=msg,
                        recommendation="Review Vamanam bookings for this date and remove or reschedule the excess Vamanam entry.",
                        ctx=extra_vam,
                        conflicting_with=[_ctx_brief(v) for v in vamanam_drafts if v["booking_id"] != extra_vam["booking_id"]],
                        actions=["remove_draft"],
                        flag_peers=[v for v in vamanam_drafts if v["booking_id"] != extra_vam["booking_id"]],
                    )
        except Exception:
            pass

    # 2c. Draft vs Already-Scheduled same patient + same slot
    for ctx in active_therapist_drafts:
        sk = ctx["eff_slot_key"]
        if not sk:
            continue
        existing_in_slot = sched_by_patient_slot.get((ctx["patient_key"], sk), [])
        if existing_in_slot:
            slot_blocked_booking_ids.add(ctx["booking_id"])
            conflict_names = ", ".join(f"{x['therapy_name']} ({x['slot_display']})" for x in existing_in_slot[:2])
            draft_entry = _build_entry_row(ctx)
            msg = (
                f"Slot conflict at {ctx['eff_slot_display']}: {ctx['patient_name']} ({ctx['patient_reg_no']}) "
                f"already has a scheduled booking [{conflict_names}] in this slot."
            )
            rec = (
                f"'{ctx['therapy_name']}' is fixed to {ctx['eff_slot_display']} and cannot be moved to another slot; remove this draft if conflicting."
                if draft_entry["is_fixed_slot"]
                else "Move this draft therapy to an available time slot or remove it if duplicated."
            )
            _emit_conflict(
                conflict_id=f"slot_sched_{ctx['booking_id']}",
                category="slot_conflict",
                severity="error",
                code="patient_already_scheduled_in_slot",
                title="Patient Already Scheduled in Slot",
                message=msg,
                recommendation=rec,
                ctx=ctx,
                conflicting_with=existing_in_slot[:3],
                actions=(["remove_draft"] if draft_entry["is_fixed_slot"] else ["change_slot", "remove_draft"]),
            )
            conflicts[-1]["entries"] = [_build_sched_entry_row(s) for s in existing_in_slot[:2]] + [draft_entry]

    # 2d. Draft vs Draft same patient + same slot (show all conflicting therapies together)
    drafts_by_pat_slot = defaultdict(list)
    for ctx in active_therapist_drafts:
        if ctx["eff_slot_key"]:
            drafts_by_pat_slot[(ctx["patient_key"], ctx["eff_slot_key"])].append(ctx)

    for (pkey, sk), group in drafts_by_pat_slot.items():
        if len(group) > 1:
            # Keep fixed-slot therapies (e.g. Vasthi 8:30 AM) first as anchor; mark movable ones for correction
            sorted_grp = sorted(
                group,
                key=lambda c: (0 if _slot_constraint_info(c)[0] else 1, _booking_priority_key(c)),
            )
            primary = sorted_grp[0]
            for extra in sorted_grp[1:]:
                slot_blocked_booking_ids.add(extra["booking_id"])

            entries = [_build_entry_row(c) for c in sorted_grp]
            fixed_names = [e["therapy_name"] for e in entries if e["is_fixed_slot"]]
            movable_names = [e["therapy_name"] for e in entries if e["can_change_slot"]]
            therapy_list_str = " and ".join(f"'{c['therapy_name']}'" for c in sorted_grp)
            notes = [c["auto_slot_note"] for c in sorted_grp if c["auto_slot_note"]]
            note_suffix = f" ({'; '.join(notes)})" if notes else ""
            msg = (
                f"Slot conflict at {primary['eff_slot_display']}: {primary['patient_name']} ({primary['patient_reg_no']}) "
                f"has {len(sorted_grp)} therapies ({therapy_list_str}) in the same slot{note_suffix}."
            )
            if fixed_names and movable_names:
                rec = (
                    f"Change the time slot of {', '.join(repr(n) for n in movable_names)} — "
                    f"{', '.join(repr(n) for n in fixed_names)} cannot be scheduled outside {primary['eff_slot_display']}."
                )
            elif fixed_names and not movable_names:
                rec = f"Both therapies are restricted to {primary['eff_slot_display']}; remove one draft entry before scheduling."
            else:
                rec = "Change the time slot of one of the conflicting therapies so the patient has only one therapy per slot."

            rep = next((c for c in reversed(sorted_grp) if not _slot_constraint_info(c)[0]), sorted_grp[-1])
            _emit_conflict(
                conflict_id=f"slot_draft_grp_{primary['booking_id']}",
                category="slot_conflict",
                severity="error",
                code="same_patient_same_slot",
                title=f"Same-Patient Slot Conflict ({len(sorted_grp)} therapies)",
                message=msg,
                recommendation=rec,
                ctx=rep,
                conflicting_with=[_ctx_brief(c) for c in sorted_grp if c["booking_id"] != rep["booking_id"]],
                actions=(["remove_draft"] if _slot_constraint_info(rep)[0] else ["change_slot", "remove_draft"]),
                flag_peers=sorted_grp,
            )
            conflicts[-1]["entries"] = entries

    # 2e. Hard-treatment same-session conflict (Morning < 13:00 vs Evening >= 13:00)
    hard_by_pat_session = defaultdict(list)
    for ctx in active_therapist_drafts:
        if not ctx["is_hard"] or not ctx["eff_slot"]:
            continue
        sess = get_slot_session(ctx["eff_slot"])
        if not sess:
            continue
        sched_hard = sched_hard_by_patient_session.get((ctx["patient_key"], sess), [])
        if sched_hard:
            slot_blocked_booking_ids.add(ctx["booking_id"])
            sess_label = "Morning" if sess == "morning" else "Afternoon/Evening"
            draft_entry = _build_entry_row(ctx)
            msg = (
                f"Hard-treatment session conflict ({sess_label}): {ctx['patient_name']} ({ctx['patient_reg_no']}) "
                f"already has a scheduled Hard treatment ('{sched_hard[0]['therapy_name']}' at {sched_hard[0]['slot_display']}) in the same session."
            )
            _emit_conflict(
                conflict_id=f"slot_hard_sched_{ctx['booking_id']}",
                category="slot_conflict",
                severity="error",
                code="hard_treatment_same_session",
                title=f"Hard Treatment Conflict ({sess_label} Session)",
                message=msg,
                recommendation=(
                    f"'{ctx['therapy_name']}' is fixed to {ctx['eff_slot_display']}; remove this draft if conflicting."
                    if draft_entry["is_fixed_slot"]
                    else f"Move '{ctx['therapy_name']}' to the opposite session ({'Afternoon/Evening' if sess == 'morning' else 'Morning'}) or another date."
                ),
                ctx=ctx,
                conflicting_with=sched_hard[:3],
                actions=(["remove_draft"] if draft_entry["is_fixed_slot"] else ["change_slot", "remove_draft"]),
            )
            conflicts[-1]["entries"] = [_build_sched_entry_row(s) for s in sched_hard[:2]] + [draft_entry]
        else:
            hard_by_pat_session[(ctx["patient_key"], sess)].append(ctx)

    for (pkey, sess), group in hard_by_pat_session.items():
        if len(group) > 1:
            sorted_grp = sorted(
                group,
                key=lambda c: (0 if _slot_constraint_info(c)[0] else 1, _booking_priority_key(c)),
            )
            # Only group if there are at least 2 distinct slots (exact same-slot pairs are already shown in 2d)
            distinct_slots = {c["eff_slot_key"] for c in sorted_grp}
            if len(distinct_slots) <= 1:
                continue
            primary = sorted_grp[0]
            sess_label = "Morning" if sess == "morning" else "Afternoon/Evening"
            for extra in sorted_grp[1:]:
                if extra["eff_slot_key"] != primary["eff_slot_key"]:
                    slot_blocked_booking_ids.add(extra["booking_id"])
            entries = [_build_entry_row(c) for c in sorted_grp]
            rep = next((c for c in reversed(sorted_grp) if not _slot_constraint_info(c)[0]), sorted_grp[-1])
            therapy_list_str = " and ".join(f"'{c['therapy_name']}' ({c['eff_slot_display']})" for c in sorted_grp)
            msg = (
                f"Hard-treatment session conflict ({sess_label}): {primary['patient_name']} ({primary['patient_reg_no']}) "
                f"has multiple Hard treatments ({therapy_list_str}) in the same session."
            )
            _emit_conflict(
                conflict_id=f"slot_hard_draft_grp_{primary['booking_id']}",
                category="slot_conflict",
                severity="error",
                code="hard_treatment_same_session",
                title=f"Hard Treatment Conflict ({sess_label} Session)",
                message=msg,
                recommendation=f"Move one Hard treatment to the {'Afternoon/Evening' if sess == 'morning' else 'Morning'} session.",
                ctx=rep,
                conflicting_with=[_ctx_brief(c) for c in sorted_grp if c["booking_id"] != rep["booking_id"]],
                actions=(["remove_draft"] if _slot_constraint_info(rep)[0] else ["change_slot", "remove_draft"]),
                flag_peers=sorted_grp,
            )
            conflicts[-1]["entries"] = entries

    # 2f. Pre-assigned therapist slot conflict (when BookingAssignment already exists on drafts)
    draft_preassigned_therapist = {}  # (t_code, slot_key) -> first ctx
    for ctx in sorted(active_therapist_drafts, key=_booking_priority_key):
        sk = ctx["eff_slot_key"]
        if not sk or not ctx["preassigned_therapists"]:
            continue
        for th in ctx["preassigned_therapists"]:
            t_code = getattr(th, "therapist_code", None)
            if not t_code:
                continue
            t_name = getattr(th, "therapist_name", None) or t_code
            sched_th_conf = sched_therapist_slots.get((t_code, sk), [])
            if sched_th_conf:
                msg = (
                    f"Pre-assigned therapist {t_name} ({t_code}) is already booked at {ctx['eff_slot_display']} "
                    f"for {sched_th_conf[0]['patient_name']} ({sched_th_conf[0]['therapy_name']})."
                )
                _emit_conflict(
                    conflict_id=f"slot_th_sched_{ctx['booking_id']}_{t_code}",
                    category="slot_conflict",
                    severity="warning",
                    code="therapist_slot_conflict",
                    title="Pre-Assigned Therapist Conflict",
                    message=msg,
                    recommendation="Change the time slot or allow Final Schedule to assign an available therapist.",
                    ctx=ctx,
                    conflicting_with=sched_th_conf[:2],
                    actions=["change_slot", "remove_draft"],
                )
            elif (t_code, sk) in draft_preassigned_therapist:
                peer = draft_preassigned_therapist[(t_code, sk)]
                if peer["booking_id"] != ctx["booking_id"]:
                    msg = (
                        f"Pre-assigned therapist {t_name} ({t_code}) is assigned to multiple drafts at {ctx['eff_slot_display']} "
                        f"({peer['patient_name']} and {ctx['patient_name']})."
                    )
                    _emit_conflict(
                        conflict_id=f"slot_th_draft_{ctx['booking_id']}_{t_code}",
                        category="slot_conflict",
                        severity="warning",
                        code="therapist_slot_conflict",
                        title="Pre-Assigned Therapist Conflict",
                        message=msg,
                        recommendation="Change the time slot for one of the conflicting bookings.",
                        ctx=ctx,
                        conflicting_with=[_ctx_brief(peer)],
                        actions=["change_slot", "remove_draft"],
                        flag_peers=[peer],
                    )
            else:
                draft_preassigned_therapist[(t_code, sk)] = ctx

    # ------------------------------------------------------------------
    # 3. ROOM CONFLICTS CHECK (Post-scheduling room allocation simulation)
    # ------------------------------------------------------------------
    room_needing_drafts = sorted(
        [c for c in active_therapist_drafts if c["needs_room"] and c["eff_slot_key"]],
        key=_booking_priority_key,
    )

    for ctx in room_needing_drafts:
        sk = ctx["eff_slot_key"]
        slot_occ = occupied_rooms_by_slot[sk]
        exp_room = ctx["explicit_room"]

        # Check explicit pre-assigned room validity (mirrors visit_allocator lines 1802-1814)
        exp_room_valid = False
        if exp_room and getattr(exp_room, "is_active", True):
            exp_room_valid = True
            if ctx["is_wheelchair"] and not getattr(exp_room, "is_wheelchair_accessible", False):
                exp_room_valid = False
            elif is_steam_therapy_treatment(ctx["therapy_name"], ctx["therapy_code"]) and not getattr(exp_room, "is_steam_room", False):
                exp_room_valid = False
            elif is_vamanam_treatment(ctx["therapy_name"], ctx["therapy_code"]) and not getattr(exp_room, "is_vamanam_room", False):
                exp_room_valid = False

        if exp_room_valid:
            r_no = exp_room.room_no
            if r_no in slot_occ:
                occ = slot_occ[r_no]
                msg = (
                    f"Room conflict at {ctx['eff_slot_display']}: Room {r_no} assigned to {ctx['patient_name']} "
                    f"('{ctx['therapy_name']}') is already occupied by {occ['patient_name']} ('{occ['therapy_name']}')."
                )
                _emit_conflict(
                    conflict_id=f"room_exp_{ctx['booking_id']}",
                    category="room_conflict",
                    severity="error",
                    code="explicit_room_conflict",
                    title=f"Room {r_no} Conflict",
                    message=msg,
                    recommendation=f"Change the time slot for {ctx['patient_name']} or remove the duplicate/conflicting booking.",
                    ctx=ctx,
                    conflicting_with=[occ],
                    actions=["change_slot", "remove_draft"],
                    flag_peers=([{"booking_id": occ["booking_id"]}] if occ.get("status") == "draft" and occ.get("booking_id") else None),
                )
            elif ctx["booking_id"] not in slot_blocked_booking_ids:
                slot_occ[r_no] = _ctx_brief(ctx)
            continue

        # If already blocked by a same-patient slot collision, do not consume a room
        if ctx["booking_id"] in slot_blocked_booking_ids:
            continue

        pool_kind, candidate_rooms, pool_desc = _get_candidate_room_pool(ctx, room_map)
        allocated_room_no = None
        for cand in candidate_rooms:
            if cand not in slot_occ:
                allocated_room_no = cand
                break

        if allocated_room_no:
            slot_occ[allocated_room_no] = _ctx_brief(ctx)
        else:
            occupants = []
            seen_occ = set()
            flag_peers = []
            for cand in candidate_rooms:
                occ = slot_occ.get(cand)
                if occ:
                    occ_key = (occ.get("booking_id"), occ.get("patient_reg_no"), cand)
                    if occ_key not in seen_occ:
                        seen_occ.add(occ_key)
                        occupants.append(occ)
                    if occ.get("status") == "draft" and occ.get("booking_id"):
                        flag_peers.append({"booking_id": occ["booking_id"]})

            if not candidate_rooms:
                msg = (
                    f"Room unavailability at {ctx['eff_slot_display']}: No active eligible room found for "
                    f"{ctx['patient_name']} ({ctx['patient_reg_no']}) — {pool_desc}."
                )
            else:
                occ_summary = ", ".join(
                    f"{o['room_no'] or '?'} ({o['patient_name']})" for o in occupants[:3]
                )
                msg = (
                    f"Room conflict at {ctx['eff_slot_display']}: All eligible {pool_desc} are occupied/contended "
                    f"[{occ_summary}]. Scheduling will fail with 'no_room_available'."
                )

            _emit_conflict(
                conflict_id=f"room_pool_{ctx['booking_id']}",
                category="room_conflict",
                severity="error",
                code="dhara_room_conflict" if pool_kind == "dhara_strict" else "room_pool_exhausted",
                title="Treatment Room Conflict" if candidate_rooms else "No Eligible Treatment Room",
                message=msg,
                recommendation="Move one of the conflicting therapies to another time slot where an eligible treatment room is free.",
                ctx=ctx,
                conflicting_with=occupants[:4],
                actions=["change_slot", "remove_draft"],
                flag_peers=flag_peers,
            )

    conflicts.sort(key=lambda c: (
        _room_sort_key(c.get("patient_room_no")),
        str(c.get("patient_reg_no") or ""),
        (c.get("patient_name") or "").lower(),
        c.get("effective_slot_time") or "23:59",
        (c.get("therapy_name") or "").lower(),
    ))

    dup_count = sum(1 for c in conflicts if c["category"] == "duplicate_entry")
    slot_count = sum(1 for c in conflicts if c["category"] == "slot_conflict")
    room_count = sum(1 for c in conflicts if c["category"] == "room_conflict")

    return {
        "success": True,
        "date": date_iso,
        "has_conflicts": len(conflicts) > 0,
        "total_draft_count": len(draft_contexts),
        "summary": {
            "total_issues": len(conflicts),
            "duplicate_count": dup_count,
            "slot_conflict_count": slot_count,
            "room_conflict_count": room_count,
            "affected_booking_count": len(booking_flags),
        },
        "conflicts": conflicts,
        "booking_flags": dict(booking_flags),
    }


def get_slot_options_for_draft_booking(booking_id):
    """
    Return all active time slots annotated with conflict/availability preview
    for correcting a specific draft booking on its date.
    """
    from Patient.models import RoomBooking, TherapistBooking, TreatmentRoom
    from Sheduling.models import Booking
    from Sheduling.nurse_allocation import is_nurse_treatment
    from masters.models import SlotMaster, get_staying_room_display_number

    booking = (
        Booking.objects.filter(pk=booking_id, status="draft")
        .select_related("allocation", "allocation__patient", "timeslot", "room")
        .first()
    )
    if not booking:
        return {"success": False, "error": "Draft booking not found"}

    alloc = booking.allocation
    patient = getattr(alloc, "patient", None) if alloc else None
    therapy_name = (getattr(alloc, "therapy_name", None) or booking.snapshot_therapy_name or "").strip()
    therapy_code = (getattr(alloc, "therapy_code", None) or "").strip()
    target_date = booking.date
    pat_key = _patient_identity(patient, alloc)
    is_nurse = is_nurse_treatment(therapy_code, therapy_name) is not None
    try:
        req = _core_therapist_requirements(alloc, default_total_if_missing=1)
    except Exception:
        req = {"total": 1, "therapy_category": None}
    therapy_category = (req.get("therapy_category") or "").strip()
    is_special = (not is_nurse) and (therapy_category.lower() == "special")
    is_hard = (not is_nurse) and is_hard_treatment(alloc, therapy_name=therapy_name, therapy_code=therapy_code, category=therapy_category)
    is_vam = is_vamanam_treatment(therapy_name, therapy_code)
    is_vasthi = is_vasthi_treatment(therapy_name, therapy_code)
    is_op = _is_op_patient(patient)
    vamanam_slots = set(get_vamanam_slots())
    exclusive_early_vamanam_slots = {"05:00", "05:30"}

    # Canonical slot policy allowed slots for this patient type + therapy category
    effective_category = therapy_category or ("Hard" if is_hard else None)
    policy_allowed_values = set(
        get_allowed_slot_values(
            patient_type="OP" if is_op else "IP",
            therapy_category=effective_category,
            used_slots=[],
            therapy_name=therapy_name,
            therapy_code=therapy_code,
            patient_id=None,
            target_date=target_date,
        )
    )

    needs_room = False
    if not is_nurse:
        try:
            needs_room = bool(therapy_needs_room(alloc)) or bool(getattr(booking, "room", None))
        except Exception:
            needs_room = bool(getattr(booking, "room", None))

    room_map = {r.room_no: r for r in TreatmentRoom.objects.all()}
    pat_room_no = (getattr(patient, "pat_room_no", None) or "").strip() if patient else ""
    is_wc = bool(getattr(booking, "is_wheelchair", False) or getattr(alloc, "is_wheelchair", False) or (patient and getattr(patient, "is_wheelchair", False)))

    ctx_for_room = {
        "alloc": alloc,
        "booking": booking,
        "patient": patient,
        "therapy_name": therapy_name,
        "therapy_code": therapy_code,
        "is_wheelchair": is_wc,
        "patient_room_no": pat_room_no,
        "is_op": _is_op_patient(patient),
    }
    _, candidate_rooms, _ = _get_candidate_room_pool(ctx_for_room, room_map)

    # Other bookings for same patient on target_date
    other_bookings = (
        Booking.objects.filter(date=target_date, status__in=["draft", "scheduled", "BOOKED"])
        .exclude(pk=booking.id)
        .exclude(allocation__status="cancelled")
        .select_related("allocation", "allocation__patient", "timeslot", "room")
    )

    patient_busy_slots = set()
    patient_hard_sessions = set()
    occupied_rooms_by_slot = defaultdict(set)
    vamanam_active_slots_on_date = set()

    for ob in other_bookings:
        ob_alloc = ob.allocation
        ob_pat = getattr(ob_alloc, "patient", None) if ob_alloc else None
        ob_pkey = _patient_identity(ob_pat, ob_alloc)
        sk = _slot_key(ob.timeslot)
        if not sk:
            continue
        if is_vamanam_treatment(getattr(ob_alloc, "therapy_name", None) or ob.snapshot_therapy_name, getattr(ob_alloc, "therapy_code", None)):
            vamanam_active_slots_on_date.add(sk)
        if ob.room and ob.status in ("scheduled", "BOOKED"):
            occupied_rooms_by_slot[sk].add(ob.room.room_no)
        if ob_pkey == pat_key:
            patient_busy_slots.add(sk)
            if is_hard_treatment(ob_alloc, therapy_name=getattr(ob_alloc, "therapy_name", None), therapy_code=getattr(ob_alloc, "therapy_code", None)):
                sess = get_slot_session(ob.timeslot)
                if sess:
                    patient_hard_sessions.add(sess)

    for rb in RoomBooking.objects.filter(date=target_date, status="BOOKED").exclude(
        Q(therapy__status="cancelled") | Q(visit__status="cancelled") | Q(visit__allocation__status="cancelled")
    ).select_related("room", "time_slot"):
        sk = _slot_key(rb.time_slot)
        if sk and rb.room:
            occupied_rooms_by_slot[sk].add(rb.room.room_no)
        if sk and rb.patient_id and patient and rb.patient_id == patient.id:
            patient_busy_slots.add(sk)

    for tb in TherapistBooking.objects.filter(date=target_date, status="BOOKED").exclude(
        visit__status="cancelled"
    ).select_related("time_slot"):
        sk = _slot_key(tb.time_slot)
        if sk and tb.patient_id and patient and tb.patient_id == patient.id:
            patient_busy_slots.add(sk)

    if is_hard and patient:
        for sess_name in ("morning", "evening"):
            if sess_name not in patient_hard_sessions and patient_has_hard_treatment_in_session(
                patient_id=patient.id,
                target_date=target_date,
                session=sess_name,
                exclude_booking_id=booking.id,
                exclude_allocation_id=alloc.id if alloc else None,
            ):
                patient_hard_sessions.add(sess_name)

    # Also account for draft room demand on same date by higher/other drafts in each slot
    slot_draft_demand = defaultdict(int)
    for ob in other_bookings:
        if ob.status == "draft" and ob.timeslot:
            sk = _slot_key(ob.timeslot)
            if not sk:
                continue
            ob_alloc = ob.allocation
            ob_pat = getattr(ob_alloc, "patient", None) if ob_alloc else None
            ob_room = (getattr(ob_pat, "pat_room_no", None) or "").strip() if ob_pat else ""
            if candidate_rooms:
                ob_ctx = {
                    "alloc": ob_alloc,
                    "booking": ob,
                    "patient": ob_pat,
                    "therapy_name": getattr(ob_alloc, "therapy_name", None) or "",
                    "therapy_code": getattr(ob_alloc, "therapy_code", None) or "",
                    "is_wheelchair": bool(getattr(ob, "is_wheelchair", False) or getattr(ob_alloc, "is_wheelchair", False)),
                    "patient_room_no": ob_room,
                    "is_op": _is_op_patient(ob_pat),
                }
                _, ob_cands, _ = _get_candidate_room_pool(ob_ctx, room_map)
                if set(ob_cands) & set(candidate_rooms):
                    # If pools share rooms, check if that draft would reduce free rooms in candidate_rooms
                    if len(ob_cands) == 1 and ob_cands[0] in candidate_rooms:
                        occupied_rooms_by_slot[sk].add(ob_cands[0])
                    else:
                        slot_draft_demand[sk] += 1

    slots_out = []
    for sm in SlotMaster.objects.filter(is_active=True).order_by("slot_time"):
        sk = _slot_key(sm)
        if not sk:
            continue
        is_current = bool(booking.timeslot_id == sm.id)
        is_vam_slot = bool(getattr(sm, "is_vamanam_slot", False)) or (sk in vamanam_slots) or (sk in exclusive_early_vamanam_slots)

        # 5:00 AM and 5:30 AM are ONLY for Vamanam — do not show them for non-Vamanam therapies
        if not is_vam and sk in exclusive_early_vamanam_slots:
            continue
        # For Vamanam, only show Vamanam slots
        if is_vam and not is_vam_slot:
            continue

        allowed = True
        disallow_reason = ""
        if not is_nurse and sk not in policy_allowed_values:
            allowed = False
            if is_vam:
                disallow_reason = "Vamanam requires a Vamanam slot"
            elif is_vasthi:
                disallow_reason = "Vasthi requires 8:30 AM Vasthi slot"
            elif (is_hard or is_special) and sk in ("11:30", "17:30"):
                disallow_reason = "Restricted: Hard/Special treatments cannot use 11:30 AM / 5:30 PM"
            elif is_lepam_treatment(therapy_name, therapy_code) and is_slot_restricted_for_lepam(sm):
                disallow_reason = f"Restricted: Lepam cannot use {sm.slot_time.strftime('%I:%M %p').lstrip('0')}"
            elif is_op:
                disallow_reason = "Restricted: OP patients use 11:30 AM / 5:30 PM"
            else:
                disallow_reason = "Not allowed by slot policy"
        elif not is_vam and is_vam_slot and sk in vamanam_active_slots_on_date:
            allowed = False
            disallow_reason = "Vamanam active in this slot"

        patient_busy = sk in patient_busy_slots
        sess = get_slot_session(sm)
        hard_conflict = bool(is_hard and sess and sess in patient_hard_sessions)

        room_available = True
        if needs_room:
            free_rooms = [r for r in candidate_rooms if r not in occupied_rooms_by_slot[sk]]
            if not free_rooms:
                room_available = False
            elif len(candidate_rooms) <= slot_draft_demand[sk] and len(free_rooms) <= slot_draft_demand[sk]:
                # Note when exact pool capacity is contended
                room_available = len(free_rooms) > slot_draft_demand[sk]

        if not allowed:
            status_label = disallow_reason
            is_recommended = False
        elif patient_busy:
            status_label = "Patient already has booking in this slot"
            is_recommended = False
        elif hard_conflict:
            status_label = "Hard treatment already in this session"
            is_recommended = False
        elif not room_available:
            status_label = "No eligible treatment room free"
            is_recommended = False
        else:
            status_label = "Available"
            is_recommended = True

        slots_out.append({
            "slot_id": sm.id,
            "slot_number": sm.slot_number,
            "slot_time": sk,
            "display": _format_slot_12h(sm),
            "is_current": is_current,
            "allowed": allowed,
            "patient_busy": patient_busy,
            "hard_conflict": hard_conflict,
            "room_available": room_available,
            "is_recommended": is_recommended,
            "status_label": status_label,
        })

    return {
        "success": True,
        "booking_id": booking.id,
        "date": target_date.isoformat(),
        "patient_name": getattr(patient, "pat_name", None) or "Patient",
        "patient_reg_no": getattr(patient, "pat_reg_no", None) or "—",
        "therapy_name": therapy_name,
        "current_slot_id": booking.timeslot_id,
        "current_slot_display": _format_slot_12h(booking.timeslot),
        "slots": slots_out,
    }
