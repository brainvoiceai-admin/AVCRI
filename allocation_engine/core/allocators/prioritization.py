"""
Patient category prioritization for allocation ordering (Layer 1B).

Priority tiers:
  0 = Wheelchair patients (highest - requires scarce accessible rooms)
  1 = Dhara Pizhichil patients (second - requires strict room continuity)
  2 = Normal treatment patients (flexible room allocation)
"""

from allocation_engine.rules.dhara_pizhichil import is_dhara_pizhichil_treatment
from allocation_engine.rules.vamanam import is_vamanam_treatment
from allocation_engine.rules.vasthi import is_vasthi_treatment


def get_patient_category_priority(patient, allocation=None, bookings=None):
    """
    Returns priority tier:
      0 = Wheelchair patients (Highest - requires scarce accessible rooms)
      1 = Dhara Pizhichil patients (Second - requires room continuity)
      2 = Normal treatment patients (Flexible room allocation)
    """
    is_wc = False
    if patient and getattr(patient, 'is_wheelchair', False):
        is_wc = True
    elif allocation and getattr(allocation, 'is_wheelchair', False):
        is_wc = True
    elif bookings:
        is_wc = any(
            getattr(b, 'is_wheelchair', False)
            or (b.allocation and getattr(b.allocation, 'is_wheelchair', False))
            for b in bookings
        )
    if is_wc:
        return 0

    is_dp = False
    if allocation and is_dhara_pizhichil_treatment(
        therapy_name=getattr(allocation, 'therapy_name', None),
        therapy_code=getattr(allocation, 'therapy_code', None),
    ):
        is_dp = True
    elif bookings:
        for b in bookings:
            th_name = getattr(b, 'snapshot_therapy_name', None) or (
                b.allocation.therapy_name if b.allocation else None
            )
            th_code = b.allocation.therapy_code if b.allocation else None
            if is_dhara_pizhichil_treatment(therapy_name=th_name, therapy_code=th_code):
                is_dp = True
                break
    if is_dp:
        return 1

    return 2


def _slot_time_hhmm(slot_obj):
    if not slot_obj:
        return None
    st = getattr(slot_obj, 'slot_time', None) or getattr(slot_obj, 'start_time', None)
    if st and hasattr(st, 'strftime'):
        return st.strftime('%H:%M')
    return None


def _matches_slot_list(slot_hhmm, allowed_slots):
    if not slot_hhmm:
        return True
    return slot_hhmm in set(allowed_slots or ())


def is_vamanam_patient(allocation=None, bookings=None):
    """Return True if the allocation or any booking is a 6:30 (Vamanam-slot) Vamanam treatment."""
    from allocation_engine.rules.vamanam import get_vamanam_slots
    v_slots = get_vamanam_slots() if (
        (allocation and getattr(allocation, 'timeslot', None))
        or (bookings and any(getattr(b, 'timeslot', None) or getattr(getattr(b, 'allocation', None), 'timeslot', None) for b in bookings))
    ) else None

    if allocation and is_vamanam_treatment(
        therapy_name=getattr(allocation, 'therapy_name', None),
        therapy_code=getattr(allocation, 'therapy_code', None),
    ):
        slot_hhmm = _slot_time_hhmm(getattr(allocation, 'timeslot', None))
        if _matches_slot_list(slot_hhmm, v_slots):
            return True
    if bookings:
        for b in bookings:
            th_name = getattr(b, 'snapshot_therapy_name', None) or (
                b.allocation.therapy_name if getattr(b, 'allocation', None) else None
            )
            th_code = b.allocation.therapy_code if getattr(b, 'allocation', None) else None
            if is_vamanam_treatment(therapy_name=th_name, therapy_code=th_code):
                slot_obj = getattr(b, 'timeslot', None) or (getattr(b.allocation, 'timeslot', None) if getattr(b, 'allocation', None) else None)
                if _matches_slot_list(_slot_time_hhmm(slot_obj), v_slots):
                    return True
    return False


def is_vasthi_patient(allocation=None, bookings=None):
    """Return True if the allocation or any booking is an 8:30 (Vasthi-slot) Vasthi treatment."""
    from allocation_engine.rules.vasthi import get_vasthi_slots
    va_slots = get_vasthi_slots() if (
        (allocation and getattr(allocation, 'timeslot', None))
        or (bookings and any(getattr(b, 'timeslot', None) or getattr(getattr(b, 'allocation', None), 'timeslot', None) for b in bookings))
    ) else None

    if allocation and is_vasthi_treatment(
        therapy_name=getattr(allocation, 'therapy_name', None),
        therapy_code=getattr(allocation, 'therapy_code', None),
    ):
        slot_hhmm = _slot_time_hhmm(getattr(allocation, 'timeslot', None))
        if _matches_slot_list(slot_hhmm, va_slots):
            return True
    if bookings:
        for b in bookings:
            th_name = getattr(b, 'snapshot_therapy_name', None) or (
                b.allocation.therapy_name if getattr(b, 'allocation', None) else None
            )
            th_code = b.allocation.therapy_code if getattr(b, 'allocation', None) else None
            if is_vasthi_treatment(therapy_name=th_name, therapy_code=th_code):
                slot_obj = getattr(b, 'timeslot', None) or (getattr(b.allocation, 'timeslot', None) if getattr(b, 'allocation', None) else None)
                if _matches_slot_list(_slot_time_hhmm(slot_obj), va_slots):
                    return True
    return False


def has_patient_preferred_therapist(patient, pid_hint=None):
    """Return True if patient has an active preferred therapist roster or preference request."""
    candidate_pids = []
    for val in (
        pid_hint,
        getattr(patient, 'id', None) if patient else None,
        getattr(patient, 'pat_reg_no', None) if patient else None,
    ):
        if val and val not in candidate_pids:
            candidate_pids.append(val)
    for pid_check in candidate_pids:
        try:
            from Sheduling.preferred_therapist_service import get_active_preferred_roster
            pref_roster = get_active_preferred_roster(pid_check)
            if pref_roster and pref_roster.get('therapist_codes'):
                return True
        except Exception:
            pass
        try:
            from Sheduling.preference_views import get_active_patient_therapist_preferences
            pref_p, _ = get_active_patient_therapist_preferences(pid_check)
            if pref_p:
                return True
        except Exception:
            pass
    return False


def get_patient_priority_ranks(
    cat_rank,
    has_preferred=False,
    is_vip=False,
    allocation=None,
    bookings=None,
):
    """
    Return priority tuple in strict scheduling order:
      1. VIP (vip_rank=0)
      2. Preferred Therapist (roster_rank=0)
      3. 6:30 Vamanam (vamanam_rank=0)
      4. Wheelchair (wc_rank=0)
      5. 8:30 Vasthi (vasthi_rank=0)
      6. Category tier (cat_rank: 0=Wheelchair, 1=Dhara & Pizhichil, 2=Normal)
    """
    wc_rank = 0 if cat_rank == 0 else 1
    roster_rank = 0 if has_preferred else 1
    vip_rank = 0 if is_vip else 1
    vamanam_rank = 0 if is_vamanam_patient(allocation=allocation, bookings=bookings) else 1
    vasthi_rank = 0 if is_vasthi_patient(allocation=allocation, bookings=bookings) else 1
    return (vip_rank, roster_rank, vamanam_rank, wc_rank, vasthi_rank, cat_rank)
