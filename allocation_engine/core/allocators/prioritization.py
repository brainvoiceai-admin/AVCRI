"""
Patient category prioritization for allocation ordering (Layer 1B).

Priority tiers:
  0 = Wheelchair patients (highest - requires scarce accessible rooms)
  1 = Dhara Pizhichil patients (second - requires strict room continuity)
  2 = Normal treatment patients (flexible room allocation)
"""

from allocation_engine.rules.dhara_pizhichil import is_dhara_pizhichil_treatment
from allocation_engine.rules.vamanam import is_vamanam_treatment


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


def is_vamanam_patient(allocation=None, bookings=None):
    """Return True if the allocation or any booking in the list is a Vamanam treatment."""
    if allocation and is_vamanam_treatment(
        therapy_name=getattr(allocation, 'therapy_name', None),
        therapy_code=getattr(allocation, 'therapy_code', None),
    ):
        return True
    if bookings:
        for b in bookings:
            th_name = getattr(b, 'snapshot_therapy_name', None) or (
                b.allocation.therapy_name if getattr(b, 'allocation', None) else None
            )
            th_code = b.allocation.therapy_code if getattr(b, 'allocation', None) else None
            if is_vamanam_treatment(therapy_name=th_name, therapy_code=th_code):
                return True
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
      1. Wheelchair (wc_rank=0)
      2. Preferred Therapist (roster_rank=0)
      3. VIP (vip_rank=0)
      4. Vamanam (vamanam_rank=0)
      5. Category tier (cat_rank: 0=Wheelchair, 1=Dhara & Pizhichil, 2=Normal)
    """
    wc_rank = 0 if cat_rank == 0 else 1
    roster_rank = 0 if has_preferred else 1
    vip_rank = 0 if is_vip else 1
    vamanam_rank = 0 if is_vamanam_patient(allocation=allocation, bookings=bookings) else 1
    return (wc_rank, roster_rank, vip_rank, vamanam_rank, cat_rank)
