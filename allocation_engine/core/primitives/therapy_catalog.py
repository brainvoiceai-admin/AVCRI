"""TherapyMaster lookup, caching, and requirement calculation helpers."""

therapy_cache = {}


def clear_therapy_cache():
    """Clear the in-memory TherapyMaster lookup cache."""
    therapy_cache.clear()


def get_therapy_details(therapy_name=None, therapy_code=None):
    """
    Robust therapy lookup that resolves by therapy_code first (when provided),
    then exact iexact on therapy_name, then whitespace-normalized therapy_name.
    Always prefers active (is_active=True) TherapyMaster rows over inactive ones.
    """
    from masters.models import TherapyMaster

    code = (therapy_code or "").strip()
    raw = (therapy_name or "").strip()
    norm_key = " ".join(raw.lower().split()) if raw else ""

    code_details = None
    if code:
        code_details = (
            TherapyMaster.objects.filter(therapy_code__iexact=code, is_active=True)
            .order_by("id")
            .first()
        )
        if code_details is None:
            code_details = (
                TherapyMaster.objects.filter(therapy_code__iexact=code)
                .order_by("id")
                .first()
            )
        if code_details is not None:
            # Guard against stale therapy_code on edited allocations:
            # if therapy_name was also passed and differs from code_details.therapy_name,
            # prefer an exact TherapyMaster match on therapy_name when one exists.
            if norm_key:
                code_norm = " ".join((getattr(code_details, "therapy_name", "") or "").lower().split())
                if code_norm == norm_key:
                    return code_details
                name_match = (
                    TherapyMaster.objects.filter(therapy_name__iexact=raw, is_active=True)
                    .order_by("id")
                    .first()
                    or TherapyMaster.objects.filter(therapy_name__iexact=raw)
                    .order_by("id")
                    .first()
                )
                if name_match is not None:
                    return name_match
            return code_details

    if not raw:
        return None

    details = (
        TherapyMaster.objects.filter(therapy_name__iexact=raw, is_active=True)
        .order_by("id")
        .first()
    )
    if details is None:
        details = (
            TherapyMaster.objects.filter(therapy_name__iexact=raw)
            .order_by("id")
            .first()
        )

    if details is None:
        try:
            candidates = list(TherapyMaster.objects.all().order_by("id"))
            best_active = None
            best_any = None
            for tm in candidates:
                tname = getattr(tm, "therapy_name", "") or ""
                t_norm = " ".join(tname.lower().split())
                if t_norm == norm_key:
                    if getattr(tm, "is_active", True) and best_active is None:
                        best_active = tm
                        break
                    if best_any is None:
                        best_any = tm
            details = best_active or best_any
        except Exception:
            details = None

    return details


def therapy_needs_room(allocation_or_booking):
    booking_alloc = getattr(allocation_or_booking, 'allocation', None)
    th_code = getattr(allocation_or_booking, 'therapy_code', None) or (
        getattr(booking_alloc, 'therapy_code', None) if booking_alloc else None
    )
    th_name = (
        getattr(allocation_or_booking, 'therapy_name', None)
        or (getattr(booking_alloc, 'therapy_name', None) if booking_alloc else None)
        or getattr(allocation_or_booking, 'therapy', None)
    )
    details = get_therapy_details(th_name, therapy_code=th_code) if (th_code or th_name) else None
    if not details:
        return False
    val = getattr(details, 'treatment_room_required', '')
    return str(val).strip().lower() == 'yes'


def therapy_needs_bath(allocation_or_booking):
    if getattr(allocation_or_booking, 'bathing_therapists_count', 0) > 0:
        return True
    booking_alloc = getattr(allocation_or_booking, 'allocation', None)
    if booking_alloc and getattr(booking_alloc, 'bathing_therapists_count', 0) > 0:
        return True
    th_code = getattr(allocation_or_booking, 'therapy_code', None) or (
        getattr(booking_alloc, 'therapy_code', None) if booking_alloc else None
    )
    th_name = (
        getattr(allocation_or_booking, 'therapy_name', None)
        or (getattr(booking_alloc, 'therapy_name', None) if booking_alloc else None)
        or getattr(allocation_or_booking, 'therapy', None)
    )
    details = get_therapy_details(th_name, therapy_code=th_code) if (th_code or th_name) else None
    if not details:
        return False
    val = getattr(details, 'bathing_required', '')
    return str(val).strip().lower() == 'yes'


def get_therapist_grade_name(therapist):
    """Helper function to get therapist grade name from TherapistGrade FK."""
    if not therapist:
        return ''
    if hasattr(therapist, 'therapist_grade') and therapist.therapist_grade:
        if hasattr(therapist.therapist_grade, 'name'):
            return therapist.therapist_grade.name
    return ''


def therapist_requirements(allocation_or_therapy_obj, *, default_total_if_missing=1):
    """
    Compute therapist grade & total requirements for an allocation or therapy object.

    Args:
        allocation_or_therapy_obj: TherapyAllocation, Booking, or TherapyMaster-like object.
        default_total_if_missing: Total therapists to require when TherapyMaster row is not found.
            - final_allocation uses 1 (prevents unknown therapies auto-scheduling with 0 therapists).
            - reshedule historically used 0.
    """
    booking_alloc = getattr(allocation_or_therapy_obj, 'allocation', None)
    code = getattr(allocation_or_therapy_obj, 'therapy_code', None) or (
        getattr(booking_alloc, 'therapy_code', None) if booking_alloc else None
    )
    name = getattr(allocation_or_therapy_obj, 'therapy_name', None) or (
        getattr(booking_alloc, 'therapy_name', None) if booking_alloc else None
    )
    details = get_therapy_details(name, therapy_code=code) if (code or name) else None
    bathing_therapists_count = getattr(allocation_or_therapy_obj, 'bathing_therapists_count', 0) or 0
    if not bathing_therapists_count:
        if booking_alloc:
            bathing_therapists_count = getattr(booking_alloc, 'bathing_therapists_count', 0) or 0

    if not details:
        base_total = int(default_total_if_missing)
        req_total = max(base_total, bathing_therapists_count)
        return {
            "super_senior": 0,
            "senior": 0,
            "junior": 0,
            "trainee": 0,
            "total": req_total,
            "normal_total": base_total,
            "bathing_therapists_count": bathing_therapists_count,
            "therapy_code": getattr(allocation_or_therapy_obj, 'therapy_code', None),
            "therapy_category": None,
            "therapy_name": name,
        }

    base_total = int(getattr(details, 'total_no_of_therapist', 0) or 0)
    req_total = max(base_total, bathing_therapists_count)
    return {
        "super_senior": int(getattr(details, 'no_of_super_senior_therapist', 0) or 0),
        "senior": int(getattr(details, 'no_of_senior_therapist', 0) or 0),
        "junior": int(getattr(details, 'no_of_junior_therapist', 0) or 0),
        "trainee": int(getattr(details, 'no_of_trainee_therapist', 0) or 0),
        "total": req_total,
        "normal_total": base_total,
        "bathing_therapists_count": bathing_therapists_count,
        "therapy_code": getattr(details, 'therapy_code', getattr(allocation_or_therapy_obj, 'therapy_code', None)),
        "therapy_category": getattr(details, 'therapy_category', None),
        "therapy_name": getattr(details, 'therapy_name', name),
    }
