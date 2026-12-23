"""
Shared treatment room allocator (Layer 1B).

Unifies `allocate_treatment_room` from `final_allocation.py` and `reshedule.py`
while preserving all behavioral differences via `RoomAllocationConfig`.
"""

from dataclasses import dataclass
from datetime import datetime
import re
from django.db.models import Q

from allocation_engine.core.primitives.room_utils import get_treatment_rooms_for_staying_room
from allocation_engine.rules.dhara_pizhichil import (
    get_dhara_pizhichil_assigned_room,
    is_dhara_pizhichil_treatment,
)
from allocation_engine.rules.steam import get_steam_therapy_rooms, is_steam_therapy_treatment
from allocation_engine.rules.vamanam import (
    allocate_vamanam_treatment_room,
    get_vamanam_treatment_rooms,
    is_vamanam_treatment,
)
from allocation_engine.rules.vasthi import allocate_vasthi_treatment_room, is_vasthi_treatment
from allocation_engine.rules.wheelchair import get_wheelchair_accessible_rooms


@dataclass(frozen=True)
class RoomAllocationConfig:
    """Configuration preserving exact scheduling vs rescheduling room-allocator behavior."""
    check_booking_table: bool = True
    exclude_cancelled_therapy_and_alloc: bool = False
    wheelchair_no_staying_room_fallback: bool = True
    use_reschedule_legacy_fallback: bool = True


SCHEDULING_ROOM_CONFIG = RoomAllocationConfig(
    check_booking_table=True,
    exclude_cancelled_therapy_and_alloc=True,
    wheelchair_no_staying_room_fallback=False,
    use_reschedule_legacy_fallback=False,
)

RESCHEDULING_ROOM_CONFIG = RoomAllocationConfig(
    check_booking_table=True,
    exclude_cancelled_therapy_and_alloc=False,
    wheelchair_no_staying_room_fallback=True,
    use_reschedule_legacy_fallback=True,
)


def _resolve_slot_master(time_slot):
    """Resolve SlotMaster instance from SlotMaster, slot-like object, or HH:MM string."""
    from masters.models import SlotMaster

    if time_slot is not None and not isinstance(time_slot, SlotMaster):
        if hasattr(time_slot, 'slot_time') and time_slot.slot_time:
            slot_candidate = SlotMaster.objects.filter(slot_time=time_slot.slot_time, is_active=True).first()
            if slot_candidate:
                return slot_candidate
        elif hasattr(time_slot, 'start_time') and time_slot.start_time:
            slot_candidate = SlotMaster.objects.filter(slot_time=time_slot.start_time, is_active=True).first()
            if slot_candidate:
                return slot_candidate
        else:
            time_str = str(time_slot).strip()
            if ":" in time_str:
                try:
                    p_time = datetime.strptime(time_str[:5], "%H:%M").time()
                    slot_candidate = SlotMaster.objects.filter(slot_time=p_time, is_active=True).first()
                    if slot_candidate:
                        return slot_candidate
                except Exception:
                    pass
    return time_slot


def _get_patient_priority_tuple(patient, allocation=None, booking=None):
    """Compute (vip_rank, roster_rank, vamanam_rank, wc_rank, vasthi_rank, cat_rank) for room displacement."""
    from allocation_engine.core.allocators.prioritization import (
        get_patient_category_priority,
        get_patient_priority_ranks,
    )

    cat_rank = get_patient_category_priority(
        patient,
        allocation=allocation,
        bookings=[booking] if booking else None,
    )

    is_vip = False
    try:
        from Sheduling.vip_service import is_patient_vip
        is_vip = bool(
            is_patient_vip(patient)
            or (booking and getattr(booking, 'is_vip', False))
            or (allocation and getattr(allocation, 'is_vip', False))
        )
    except Exception:
        is_vip = bool(
            (booking and getattr(booking, 'is_vip', False))
            or (allocation and getattr(allocation, 'is_vip', False))
        )

    has_pref = False
    for pid_check in (
        getattr(patient, 'id', None) if patient else None,
        getattr(patient, 'pat_reg_no', None) if patient else None,
    ):
        if not pid_check:
            continue
        try:
            from Sheduling.preferred_therapist_service import get_active_preferred_roster
            pr = get_active_preferred_roster(pid_check)
            if pr and pr.get('therapist_codes'):
                has_pref = True
                break
        except Exception:
            pass
        try:
            from Sheduling.preference_views import get_active_patient_therapist_preferences
            pp, _ = get_active_patient_therapist_preferences(pid_check)
            if pp:
                has_pref = True
                break
        except Exception:
            pass

    return get_patient_priority_ranks(
        cat_rank,
        has_preferred=has_pref,
        is_vip=is_vip,
        allocation=allocation,
        bookings=[booking] if booking else None,
    )


def _try_displace_lower_priority_room(
    date,
    time_slot,
    therapy_name=None,
    patient_id=None,
    patient_staying_room=None,
    patient=None,
    booking_id=None,
    is_wheelchair=False,
    therapy_code=None,
    excluded_rooms=None,
    create_bookings=True,
    config: RoomAllocationConfig = RESCHEDULING_ROOM_CONFIG,
):
    """
    When no free room is available for a priority patient (Wheelchair, Preferred Therapist,
    VIP, or Vamanam), try to displace a strictly lower-priority booking from an eligible room
    (moving it to an alternative free room if possible, otherwise marking it for reschedule).
    In read-only mode (create_bookings=False), performs zero DB writes.
    """
    from Patient.models import RoomBooking, TherapistBooking, TreatmentRoom
    from Sheduling.models import Booking, BookingAssignment

    time_slot = _resolve_slot_master(time_slot)
    caller_booking = None
    caller_alloc = None
    if booking_id:
        caller_booking = Booking.objects.select_related('allocation', 'allocation__patient').filter(pk=booking_id).first()
        if caller_booking:
            caller_alloc = caller_booking.allocation
            if not patient:
                patient = getattr(caller_alloc, 'patient', None)
    if not is_wheelchair:
        if caller_booking:
            is_wheelchair = bool(
                getattr(caller_booking, 'is_wheelchair', False)
                or (caller_alloc and getattr(caller_alloc, 'is_wheelchair', False))
            )
        elif patient and getattr(patient, 'is_wheelchair', False):
            is_wheelchair = True

    caller_ranks = _get_patient_priority_tuple(patient, allocation=caller_alloc, booking=caller_booking)
    if caller_ranks[:5] == (1, 1, 1, 1, 1):
        return None

    effective_code = therapy_code or getattr(caller_alloc, 'therapy_code', None)
    effective_name = therapy_name or getattr(caller_alloc, 'therapy_name', None)
    is_steam = is_steam_therapy_treatment(effective_name, therapy_code=effective_code)
    is_vam = is_vamanam_treatment(effective_name, therapy_code=effective_code)

    effective_staying_room = patient_staying_room or (getattr(patient, 'pat_room_no', None) if patient else None)
    if effective_staying_room:
        try:
            from masters.models import get_staying_room_display_number
            resolved_staying = get_staying_room_display_number(effective_staying_room)
            if resolved_staying:
                effective_staying_room = resolved_staying
        except Exception:
            pass

    if is_steam:
        candidate_room_nos = get_steam_therapy_rooms()
    elif is_vam:
        candidate_room_nos = get_vamanam_treatment_rooms()
    elif is_wheelchair:
        candidate_room_nos = get_wheelchair_accessible_rooms()
    elif effective_staying_room and not str(effective_staying_room).strip().upper().startswith('OP-'):
        candidate_room_nos = get_treatment_rooms_for_staying_room(effective_staying_room) or []
    else:
        candidate_room_nos = []

    if not candidate_room_nos:
        return None

    excluded_set = set()
    for er in (excluded_rooms or []):
        er_no = er if isinstance(er, str) else getattr(er, 'room_no', None)
        if er_no:
            excluded_set.add(str(er_no).strip().upper())

    for r_no in candidate_room_nos:
        if not r_no or str(r_no).strip().upper() in excluded_set:
            continue
        room = TreatmentRoom.objects.filter(room_no=r_no, is_active=True).first()
        if not room:
            continue
        if is_wheelchair and not getattr(room, 'is_wheelchair_accessible', False):
            continue
        if is_steam and not getattr(room, 'is_steam_room', False):
            continue
        if is_vam and not getattr(room, 'is_vamanam_room', False):
            continue

        occ_bk = Booking.objects.filter(
            room=room,
            date=date,
            timeslot=time_slot,
            status__in=['scheduled', 'BOOKED'],
        ).exclude(status__in=['cancelled', 'failed']).exclude(allocation__status='cancelled')
        if booking_id:
            occ_bk = occ_bk.exclude(pk=booking_id)
        occ_bk = occ_bk.select_related('allocation', 'allocation__patient').first()

        if not occ_bk:
            rb_occ = RoomBooking.objects.filter(
                room=room,
                date=date,
                time_slot=time_slot,
                status='BOOKED',
            ).exclude(visit__status__in=['cancelled', 'failed']).select_related('visit', 'visit__allocation', 'visit__allocation__patient').first()
            occ_bk = getattr(rb_occ, 'visit', None) if rb_occ else None
            if not occ_bk and rb_occ:
                continue

        if not occ_bk:
            return room

        occ_alloc = getattr(occ_bk, 'allocation', None)
        occ_pat = getattr(occ_alloc, 'patient', None) if occ_alloc else None
        occ_th_name = getattr(occ_alloc, 'therapy_name', None) or getattr(occ_bk, 'snapshot_therapy_name', None)
        occ_th_code = getattr(occ_alloc, 'therapy_code', None)
        if is_steam_therapy_treatment(occ_th_name, therapy_code=occ_th_code) and getattr(room, 'is_steam_room', False):
            continue
        if is_vamanam_treatment(occ_th_name, therapy_code=occ_th_code) and getattr(room, 'is_vamanam_room', False):
            continue
        occ_ranks = _get_patient_priority_tuple(occ_pat, allocation=occ_alloc, booking=occ_bk)
        if tuple(caller_ranks) >= tuple(occ_ranks):
            continue

        if not create_bookings:
            return room

        occ_staying = getattr(occ_pat, 'pat_room_no', None) if occ_pat else None
        alt_room = _find_available_treatment_room(
            date=date,
            time_slot=time_slot,
            last_room=None,
            therapy_name=getattr(occ_alloc, 'therapy_name', None) or getattr(occ_bk, 'snapshot_therapy_name', None),
            patient_id=getattr(occ_pat, 'id', None),
            patient_staying_room=occ_staying,
            patient=occ_pat,
            booking_id=occ_bk.pk,
            is_wheelchair=bool(getattr(occ_bk, 'is_wheelchair', False) or (occ_alloc and getattr(occ_alloc, 'is_wheelchair', False))),
            therapy_code=getattr(occ_alloc, 'therapy_code', None),
            excluded_rooms=excluded_set | {room.room_no},
            config=config,
        )
        if alt_room:
            occ_bk.room = alt_room
            occ_bk.save(update_fields=['room', 'updated_at'])
            RoomBooking.objects.filter(
                visit=occ_bk,
                date=date,
                time_slot=time_slot,
                status='BOOKED',
            ).update(room=alt_room)
            print(f"[ROOM DISPLACEMENT] Moved booking {occ_bk.pk} from {room.room_no} to {alt_room.room_no} for priority booking {booking_id}")
            return room

        RoomBooking.objects.filter(
            visit=occ_bk,
            date=date,
            time_slot=time_slot,
            status='BOOKED',
        ).delete()
        if occ_alloc:
            TherapistBooking.objects.filter(
                visit=occ_alloc,
                date=date,
                time_slot=time_slot,
                status='BOOKED',
            ).delete()
        BookingAssignment.objects.filter(
            booking=occ_bk,
            status='assigned',
        ).update(status='cancelled')
        occ_bk.room = None
        occ_bk.status = 'failed'
        occ_bk.failure_reason = 'Displaced for higher-priority patient'
        occ_bk.save(update_fields=['room', 'status', 'failure_reason', 'updated_at'])
        print(f"[ROOM DISPLACEMENT] Freed {room.room_no} by marking lower-priority booking {occ_bk.pk} for reschedule")
        return room

    return None


def allocate_treatment_room(
    date,
    time_slot,
    last_room=None,
    therapy_name=None,
    patient_id=None,
    patient_staying_room=None,
    patient=None,
    booking_id=None,
    is_wheelchair=False,
    therapy_code=None,
    excluded_rooms=None,
    allow_room_displacement=False,
    create_bookings=True,
    *,
    config: RoomAllocationConfig = RESCHEDULING_ROOM_CONFIG,
):
    """
    Allocate treatment room based on therapy-specific restrictions, patient staying room rules,
    Dhara Pizhichil continuity, and wheelchair accessibility requirements.
    """
    room = _find_available_treatment_room(
        date=date,
        time_slot=time_slot,
        last_room=last_room,
        therapy_name=therapy_name,
        patient_id=patient_id,
        patient_staying_room=patient_staying_room,
        patient=patient,
        booking_id=booking_id,
        is_wheelchair=is_wheelchair,
        therapy_code=therapy_code,
        excluded_rooms=excluded_rooms,
        config=config,
    )
    if room is not None:
        return room
    if allow_room_displacement:
        return _try_displace_lower_priority_room(
            date=date,
            time_slot=time_slot,
            therapy_name=therapy_name,
            patient_id=patient_id,
            patient_staying_room=patient_staying_room,
            patient=patient,
            booking_id=booking_id,
            is_wheelchair=is_wheelchair,
            therapy_code=therapy_code,
            excluded_rooms=excluded_rooms,
            create_bookings=create_bookings,
            config=config,
        )
    return None


def _find_available_treatment_room(
    date,
    time_slot,
    last_room=None,
    therapy_name=None,
    patient_id=None,
    patient_staying_room=None,
    patient=None,
    booking_id=None,
    is_wheelchair=False,
    therapy_code=None,
    excluded_rooms=None,
    *,
    config: RoomAllocationConfig = RESCHEDULING_ROOM_CONFIG,
):
    """
    Allocate treatment room based on therapy-specific restrictions, patient staying room rules,
    Dhara Pizhichil continuity, and wheelchair accessibility requirements.
    """
    from Patient.models import RoomBooking, TreatmentRoom
    from masters.models import SlotMaster

    # Ensure time_slot is resolved to a SlotMaster instance if string or time object was passed
    if time_slot is not None and not isinstance(time_slot, SlotMaster):
        if hasattr(time_slot, 'slot_time') and time_slot.slot_time:
            slot_candidate = SlotMaster.objects.filter(slot_time=time_slot.slot_time, is_active=True).first()
            if slot_candidate:
                time_slot = slot_candidate
        elif hasattr(time_slot, 'start_time') and time_slot.start_time:
            slot_candidate = SlotMaster.objects.filter(slot_time=time_slot.start_time, is_active=True).first()
            if slot_candidate:
                time_slot = slot_candidate
        else:
            time_str = str(time_slot).strip()
            if ":" in time_str:
                try:
                    p_time = datetime.strptime(time_str[:5], "%H:%M").time()
                    slot_candidate = SlotMaster.objects.filter(slot_time=p_time, is_active=True).first()
                    if slot_candidate:
                        time_slot = slot_candidate
                except Exception:
                    pass

    # Auto-detect wheelchair requirement from booking/allocation; only fall back to patient
    # when no booking record is present (so unchecking wheelchair on a therapy is respected).
    if not is_wheelchair:
        found_booking = None
        if booking_id:
            try:
                from Sheduling.models import Booking
                found_booking = Booking.objects.select_related('allocation').filter(pk=booking_id).first()
                if found_booking and (
                    getattr(found_booking, 'is_wheelchair', False)
                    or (found_booking.allocation and getattr(found_booking.allocation, 'is_wheelchair', False))
                ):
                    is_wheelchair = True
            except Exception:
                pass
        if not is_wheelchair and found_booking is None and patient:
            if getattr(patient, 'is_wheelchair', False):
                is_wheelchair = True

    excluded_room_nos = set()
    if excluded_rooms:
        for er in excluded_rooms:
            er_no = er if isinstance(er, str) else getattr(er, 'room_no', None)
            if er_no:
                excluded_room_nos.add(str(er_no).strip().upper())

    def _is_room_occupied(room):
        room_no_val = getattr(room, 'room_no', None)
        if room_no_val and str(room_no_val).strip().upper() in excluded_room_nos:
            return True

        rb_qs = RoomBooking.objects.filter(
            room=room,
            date=date,
            time_slot=time_slot,
            status='BOOKED',
        )
        if config.exclude_cancelled_therapy_and_alloc:
            # Respect per-day visit status first: partial-date cancellation can mark
            # TherapyAllocation/RoomBooking.therapy as 'cancelled' while keeping other
            # dates' Bookings actively 'scheduled' on ux_booking_room_date_timeslot.
            rb_qs = rb_qs.exclude(
                Q(visit__status__in=['cancelled', 'failed'])
                | Q(visit__isnull=True, therapy__status='cancelled')
            )
        else:
            rb_qs = rb_qs.exclude(visit__status__in=['cancelled', 'failed'])

        if booking_id:
            rb_qs = rb_qs.exclude(visit_id=booking_id)

        if rb_qs.exists():
            return True

        if config.check_booking_table:
            from Sheduling.models import Booking
            b_conflict = Booking.objects.filter(
                room=room,
                date=date,
                timeslot=time_slot,
                status__in=['scheduled', 'BOOKED'],
            ).exclude(status__in=['cancelled', 'failed']).exclude(allocation__status='cancelled')
            if booking_id:
                b_conflict = b_conflict.exclude(pk=booking_id)
            if b_conflict.exists():
                return True

        return False

    # Helper function to check room availability
    def check_room_availability(room_no, exclude_trc=False):
        try:
            room = TreatmentRoom.objects.get(room_no=room_no)
            if not room.is_active:
                return None
            # Wheelchair requirement: Wheelchair patients require accessible rooms.
            if is_wheelchair and not getattr(room, 'is_wheelchair_accessible', False):
                return None
            # Strictly exclude TRC rooms for OP patients
            if exclude_trc and room_no.upper().startswith('TRC'):
                return None

            if _is_room_occupied(room):
                return None

            return room
        except TreatmentRoom.DoesNotExist:
            pass
        return None

    effective_therapy_code = therapy_code
    effective_therapy_name = therapy_name
    if booking_id and (not effective_therapy_code or not effective_therapy_name):
        try:
            from Sheduling.models import Booking
            b_meta = Booking.objects.select_related('allocation').filter(pk=booking_id).first()
            if b_meta and b_meta.allocation:
                if not effective_therapy_code:
                    effective_therapy_code = getattr(b_meta.allocation, 'therapy_code', None)
                if not effective_therapy_name:
                    effective_therapy_name = (
                        getattr(b_meta.allocation, 'therapy_name', None)
                        or getattr(b_meta, 'snapshot_therapy_name', None)
                    )
        except Exception:
            pass
    if not effective_therapy_code and patient:
        effective_therapy_code = getattr(patient, 'therapy_code', None)

    # STEAM THERAPY RESTRICTION: Always allocate strictly to designated steam therapy rooms (dynamic from Room Master)
    try:
        if is_steam_therapy_treatment(effective_therapy_name, therapy_code=effective_therapy_code):
            steam_rooms = get_steam_therapy_rooms()
            for candidate_room_no in steam_rooms:
                steam_room = check_room_availability(candidate_room_no)
                if steam_room and getattr(steam_room, 'is_steam_room', False):
                    print(f"[ROOM RESTRICTION] Steam therapy detected - assigned {candidate_room_no} room.")
                    return steam_room
            rooms_label = ', '.join(steam_rooms) if steam_rooms else 'none configured'
            print(
                f"[ROOM RESTRICTION] Steam therapy detected - all steam rooms ({rooms_label}) are unavailable on {date} at {time_slot}."
            )
            return None
    except Exception as _st_err:
        print(f"[ROOM RESTRICTION] Error checking steam therapy room: {_st_err}")

    # VAMANAM THERAPY RESTRICTION: Dedicated Vamanam room allocation (Primary first: TR-11/TR-12, then Secondary: TR-9)
    try:
        if is_vamanam_treatment(effective_therapy_name, therapy_code=effective_therapy_code):
            v_room = allocate_vamanam_treatment_room(
                date, time_slot, check_room_availability, booking_id=booking_id
            )
            if v_room:
                return v_room
            return None
    except Exception as _vm_err:
        print(f"[ROOM RESTRICTION] Error checking Vamanam room: {_vm_err}")

    # Normalize raw StayingRoom numeric IDs (e.g. '1' -> 'DS-1', '15' -> 'NR-15', '95' -> 'CT-21')
    effective_staying_room = patient_staying_room
    if effective_staying_room:
        try:
            from masters.models import get_staying_room_display_number
            resolved_staying = get_staying_room_display_number(effective_staying_room)
            if resolved_staying:
                effective_staying_room = resolved_staying
        except Exception:
            pass

    # VASTHI THERAPY RESTRICTION: Dedicated room allocation function for Vasthi treatments
    try:
        if is_vasthi_treatment(effective_therapy_name, effective_therapy_code):
            return allocate_vasthi_treatment_room(
                date,
                time_slot,
                last_room=last_room,
                therapy_name=effective_therapy_name,
                patient_id=patient_id,
                patient_staying_room=effective_staying_room,
                patient=patient,
                booking_id=booking_id,
                is_wheelchair=is_wheelchair,
                excluded_rooms=excluded_room_nos,
            )
    except Exception as _vsth_err:
        print(f"[ROOM RESTRICTION] Error in Vasthi room allocation: {_vsth_err}")

    # DHARA PIZHICHIL STRICT ROOM CONTINUITY:
    # If this therapy is marked as Dhara & Pizhichil in Therapy Master:
    # Maintain the same room until patient discharge, even across cancellations or rescheduling.
    try:
        if is_dhara_pizhichil_treatment(therapy_name=effective_therapy_name, therapy_code=effective_therapy_code):
            assigned_room = get_dhara_pizhichil_assigned_room(patient_id=patient_id, patient=patient)
            if assigned_room:
                if is_wheelchair and not getattr(assigned_room, 'is_wheelchair_accessible', False):
                    # Wheelchair patient cannot be locked to a non-accessible previous room; allocate an accessible room.
                    pass
                else:
                    room_obj = check_room_availability(assigned_room.room_no)
                    if room_obj:
                        return room_obj
                    # STRICT: If the assigned room is unavailable at this timeslot, do NOT switch rooms!
                    return None
    except Exception as _dp_err:
        print(f"[ROOM RESTRICTION] Error checking Dhara Pizhichil room: {_dp_err}")

    # Primary logic - allocate based on patient staying room
    # Special handling: If patient_staying_room starts with "OP-", treat it as if there's no staying room
    staying_room_upper = None
    is_op_prefix = False
    if effective_staying_room:
        staying_room_upper = str(effective_staying_room).strip().upper()
        is_op_prefix = staying_room_upper.startswith('OP-')

    if effective_staying_room and not is_op_prefix:
        treatment_rooms = get_treatment_rooms_for_staying_room(effective_staying_room)

        if treatment_rooms:
            for room_no in treatment_rooms:
                room = check_room_availability(room_no)
                if room:
                    return room

            # If wheelchair patient and staying room rooms didn't yield an accessible room,
            # fallback to any available wheelchair accessible rooms in facility
            if is_wheelchair:
                for wc_room_no in get_wheelchair_accessible_rooms():
                    room = check_room_availability(wc_room_no)
                    if room:
                        return room
                return None

            # None of the assigned rooms are available
            return None

        # Unmapped staying room (e.g. DS-7, NR-34, SC-1..4, AK-1..6, AL-1..3):
        # if wheelchair patient, still allocate strictly from available wheelchair-accessible rooms
        if is_wheelchair:
            for wc_room_no in get_wheelchair_accessible_rooms():
                room = check_room_availability(wc_room_no)
                if room:
                    return room
            return None

    # OP patient fallback logic
    is_op_patient = False
    if (not effective_staying_room or is_op_prefix) and patient:
        try:
            if hasattr(patient, 'is_op'):
                is_op_patient = patient.is_op()
            elif hasattr(patient, 'pat_reg_no'):
                digits = ''.join(ch for ch in str(patient.pat_reg_no or '') if ch.isdigit())
                is_op_patient = len(digits) == 5
        except Exception:
            pass

    if is_op_prefix:
        is_op_patient = True

    # For OP patients, check if they have a CT room from Treatment model
    if is_op_patient and patient:
        try:
            op_staying_room = getattr(patient, 'pat_room_no', None)
            if op_staying_room:
                try:
                    from masters.models import get_staying_room_display_number
                    op_staying_room = get_staying_room_display_number(op_staying_room) or op_staying_room
                except Exception:
                    pass
                op_room_upper = str(op_staying_room).strip().upper()
                if op_room_upper.startswith('CT'):
                    match = re.match(r'CT-?(\d+)', op_room_upper)
                    if match:
                        try:
                            ct_room_num = int(match.group(1))
                            trc_room_no = f'TRC-{ct_room_num}'
                            room = check_room_availability(trc_room_no)
                            if room:
                                return room
                            if is_wheelchair:
                                for wc_room_no in get_wheelchair_accessible_rooms():
                                    if wc_room_no.upper().startswith('TRC'):
                                        continue
                                    wc_room = check_room_availability(wc_room_no, exclude_trc=True)
                                    if wc_room:
                                        return wc_room
                            return None
                        except (ValueError, AttributeError):
                            pass
        except Exception:
            pass

    # OP patients with no room or non-CT room: Try TR-1 to TR-16 in order
    if is_op_patient:
        op_rooms = [
            'TR-1', 'TR-2', 'TR-3', 'TR-4', 'TR-5', 'TR-6', 'TR-7', 'TR-8',
            'TR-9', 'TR-10', 'TR-11', 'TR-12', 'TR-13', 'TR-14', 'TR-15', 'TR-16',
        ]
        for room_no in op_rooms:
            if room_no.upper().startswith('TRC'):
                continue
            room = check_room_availability(room_no, exclude_trc=True)
            if room:
                return room

        if is_wheelchair:
            for wc_room_no in get_wheelchair_accessible_rooms():
                if wc_room_no.upper().startswith('TRC'):
                    continue
                room = check_room_availability(wc_room_no, exclude_trc=True)
                if room:
                    return room

        # No room available for OP patient - DO NOT fall through to legacy logic
        return None

    # Wheelchair patient with no/unmapped staying room: strictly allocate ONLY active wheelchair-accessible rooms
    if is_wheelchair:
        for wc_room_no in get_wheelchair_accessible_rooms():
            if wc_room_no.upper().startswith('TRC'):
                continue
            room = check_room_availability(wc_room_no, exclude_trc=True)
            if room:
                return room
        for wc_room_no in get_wheelchair_accessible_rooms():
            room = check_room_availability(wc_room_no)
            if room:
                return room
        return None

    # FALLBACK: Legacy logic if patient_staying_room is not provided and not OP
    is_dhara_pizichil = (
        is_dhara_pizhichil_treatment(therapy_name=therapy_name, therapy_code=effective_therapy_code)
        if (therapy_name or effective_therapy_code)
        else False
    )

    if config.use_reschedule_legacy_fallback:
        previous_room_no = None
        if is_dhara_pizichil and patient_id:
            try:
                previous_bookings = (
                    RoomBooking.objects.filter(patient_id=patient_id, status='BOOKED')
                    .exclude(date=date, time_slot=time_slot)
                    .order_by('-date', '-time_slot')
                    .select_related('room')
                )
                for booking in previous_bookings:
                    if is_dhara_pizhichil_treatment(therapy_name=booking.therapy_name):
                        if booking.room:
                            previous_room_no = booking.room.room_no
                            break
            except Exception as e:
                print(f"[DEBUG allocate_treatment_room] Error finding previous room: {e}")
                previous_room_no = None

        if is_dhara_pizichil and previous_room_no:
            try:
                previous_room = TreatmentRoom.objects.get(room_no=previous_room_no)
                if not getattr(previous_room, 'is_active', True):
                    pass
                elif is_wheelchair and not getattr(previous_room, 'is_wheelchair_accessible', False):
                    pass
                elif not _is_room_occupied(previous_room):
                    print(f"[DEBUG allocate_treatment_room] Using previous Dhara & Pizhichil room: {previous_room_no}")
                    return previous_room
            except TreatmentRoom.DoesNotExist:
                pass

        if last_room:
            last_room_no = last_room if isinstance(last_room, str) else getattr(last_room, 'room_no', None)
            if last_room_no:
                room = check_room_availability(last_room_no)
                if room:
                    return room
        if last_room:
            try:
                if isinstance(last_room, str):
                    last_room_obj = TreatmentRoom.objects.get(room_no=last_room)
                else:
                    last_room_obj = last_room
                same_floor = TreatmentRoom.objects.filter(floor=last_room_obj.floor, is_active=True)
                for r in same_floor:
                    room = check_room_availability(r.room_no)
                    if room:
                        return room
            except TreatmentRoom.DoesNotExist:
                pass
        if not patient_staying_room and not is_op_patient:
            for r in TreatmentRoom.objects.filter(is_active=True):
                if r.room_no and r.room_no.upper().startswith('TRC'):
                    continue
                room = check_room_availability(r.room_no)
                if room:
                    return room
        return None

    # Scheduling legacy fallback
    previous_room_no = None
    if is_dhara_pizichil and patient_id:
        prev_room = get_dhara_pizhichil_assigned_room(patient_id=patient_id, patient=patient)
        if prev_room:
            previous_room_no = prev_room.room_no

    if is_dhara_pizichil and previous_room_no:
        if is_op_patient and previous_room_no.upper().startswith('TRC'):
            pass
        else:
            try:
                previous_room = TreatmentRoom.objects.get(room_no=previous_room_no)
                if is_wheelchair and not getattr(previous_room, 'is_wheelchair_accessible', False):
                    pass
                elif not _is_room_occupied(previous_room):
                    return previous_room
            except TreatmentRoom.DoesNotExist:
                pass

    if last_room and not is_op_patient:
        try:
            room_no = last_room if isinstance(last_room, str) else getattr(last_room, 'room_no', None)
            if room_no and not room_no.upper().startswith('TRC'):
                room = TreatmentRoom.objects.get(room_no=room_no)
                if is_wheelchair and not getattr(room, 'is_wheelchair_accessible', False):
                    pass
                elif not _is_room_occupied(room):
                    return room
        except TreatmentRoom.DoesNotExist:
            pass

    if last_room and not is_op_patient:
        try:
            if isinstance(last_room, str):
                last_room_obj = TreatmentRoom.objects.get(room_no=last_room)
            else:
                last_room_obj = last_room
            same_floor = TreatmentRoom.objects.filter(floor=last_room_obj.floor, is_active=True)
            for r in same_floor:
                if r.room_no and r.room_no.upper().startswith('TRC'):
                    continue
                if is_wheelchair and not getattr(r, 'is_wheelchair_accessible', False):
                    continue
                if not _is_room_occupied(r):
                    return r
        except TreatmentRoom.DoesNotExist:
            pass

    if not effective_staying_room and not is_op_patient:
        for r in TreatmentRoom.objects.filter(is_active=True):
            if r.room_no and r.room_no.upper().startswith('TRC'):
                continue
            if is_wheelchair and not getattr(r, 'is_wheelchair_accessible', False):
                continue
            if not _is_room_occupied(r):
                return r

    return None
