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
from allocation_engine.rules.vamanam import allocate_vamanam_treatment_room, is_vamanam_treatment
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

    # Auto-detect wheelchair requirement from booking or patient if not explicitly passed
    if not is_wheelchair:
        if booking_id:
            try:
                from Sheduling.models import Booking
                b = Booking.objects.filter(pk=booking_id).first()
                if b and (
                    getattr(b, 'is_wheelchair', False)
                    or (b.allocation and getattr(b.allocation, 'is_wheelchair', False))
                ):
                    is_wheelchair = True
            except Exception:
                pass
        if not is_wheelchair and patient:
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
