"""
Automatic recovery for bookings that previously failed with
`hard_treatment_same_session_conflict` (Layer 3A).

Triggered when:
1. A TherapyMaster record is downgraded from Hard to a non-Hard category
   (e.g. Medium or Easy) via Therapy Master update / API / Excel import.
2. A patient's therapy is edited in Therapy Entry on a date where Final
   Schedule has already run (e.g. changed to a non-Hard treatment or moved
   to the opposite session).

Must NEVER import `allocation_engine.rescheduling`, `reshedule`, or
`resheduleMorningandNight`.
"""

from django.db.models import Q
from django.utils import timezone

from allocation_engine.core.primitives.booking_persistence import (
    cleanup_failed_booking_resources,
    get_booking_therapist_satisfaction,
)
from allocation_engine.scheduling.visit_allocator import expand_therapies_for_visit


def _norm_text(val):
    return " ".join(str(val or "").strip().lower().split())


def _matches_therapy(code_candidate, name_candidate, target_code_norm, target_name_norm):
    if target_code_norm and (code_candidate or "").strip().lower() == target_code_norm:
        return True
    if target_name_norm and _norm_text(name_candidate) == target_name_norm:
        return True
    return False


def build_single_booking_continuity_map(booking, alloc, target_date):
    """Build Pass-1 continuity/preferred map for a single booking before Pass-2 retry."""
    booking_continuity_map = {}
    try:
        from Sheduling.nurse_allocation import is_nurse_treatment
        if is_nurse_treatment(getattr(alloc, "therapy_code", None), getattr(alloc, "therapy_name", None)):
            return None
    except Exception:
        pass
    try:
        from allocation_engine.scheduling.bulk_allocator import (
            assign_continuity_therapists_pass1,
            therapist_requirements,
        )
        t_req = therapist_requirements(alloc)
        if int(t_req.get("total", 1) or 0) <= 0:
            return None
        locked_therapist_slots = set()
        cont_res = assign_continuity_therapists_pass1(
            booking, alloc, target_date, locked_therapist_slots
        )
        booking_continuity_map[booking.pk] = cont_res
    except Exception:
        return None
    return booking_continuity_map


def _retry_single_failed_booking(booking):
    """
    Re-attempt scheduling a single failed booking at its registered slot via
    `expand_therapies_for_visit`. Updates status/failure_reason accurately so
    a resolved conflict gets scheduled or reflects the true current blocker.

    Returns 'scheduled', 'failed', or 'skipped'.
    """
    from Sheduling.models import Booking, BookingItem

    if not booking or not getattr(booking, "pk", None):
        return "skipped"

    booking = (
        Booking.objects.filter(pk=booking.pk)
        .select_related("allocation", "allocation__patient", "timeslot")
        .first()
    )
    if not booking or booking.status != "failed":
        return "skipped"

    alloc = getattr(booking, "allocation", None)
    if not alloc or getattr(alloc, "status", "") == "cancelled":
        return "skipped"

    target_date = booking.date
    booking_continuity_map = build_single_booking_continuity_map(booking, alloc, target_date)
    tasks = expand_therapies_for_visit(
        alloc.id,
        target_date.strftime("%Y-%m-%d"),
        create_bookings=True,
        booking_continuity_map=booking_continuity_map,
    )

    if isinstance(tasks, dict) and "error" in tasks:
        err_reason = str(tasks.get("error") or "allocation_failed")[:512]
        booking.refresh_from_db()
        cleanup_failed_booking_resources(booking, failure_reason=err_reason)
        BookingItem.objects.filter(booking=booking).update(status="failed")
        return "failed"

    if not isinstance(tasks, list):
        booking.refresh_from_db()
        cleanup_failed_booking_resources(booking, failure_reason="allocation_failed")
        BookingItem.objects.filter(booking=booking).update(status="failed")
        return "failed"

    matching_task = None
    for t in tasks:
        if isinstance(t, dict) and t.get("booking_id") == booking.pk:
            matching_task = t
            break
    if matching_task is None and tasks and isinstance(tasks[0], dict):
        matching_task = tasks[0]

    booking.refresh_from_db()
    if matching_task and matching_task.get("status") == "BOOKED":
        satisfied, req_cnt, act_cnt = get_booking_therapist_satisfaction(booking)
        if satisfied:
            booking.status = "scheduled"
            booking.failure_reason = ""
            booking.save(update_fields=["status", "failure_reason", "updated_at"])
            BookingItem.objects.filter(booking=booking).update(status="scheduled")
            if alloc.status == "failed":
                alloc.status = "allocated"
                alloc.save(update_fields=["status"])
            return "scheduled"

        fail_msg = (
            f"insufficient_therapists_available: Assigned {act_cnt}/{req_cnt} required therapists"
        )
        cleanup_failed_booking_resources(booking, failure_reason=fail_msg)
        BookingItem.objects.filter(booking=booking).update(status="failed")
        return "failed"

    new_reason = (
        (matching_task.get("reason") if isinstance(matching_task, dict) else None)
        or "allocation_failed"
    )
    trimmed = str(new_reason)[:512]
    cleanup_failed_booking_resources(booking, failure_reason=trimmed)
    BookingItem.objects.filter(booking=booking).update(status="failed")
    return "failed"


def _retry_bookings_queryset(failed_qs):
    """Run `_retry_single_failed_booking` over a Booking queryset and return summary counts."""
    summary = {"retried": 0, "scheduled": 0, "still_failed": 0}
    for bk in list(failed_qs):
        outcome = _retry_single_failed_booking(bk)
        if outcome == "skipped":
            continue
        summary["retried"] += 1
        if outcome == "scheduled":
            summary["scheduled"] += 1
        else:
            summary["still_failed"] += 1
    return summary


def retry_failed_bookings_for_patient_date(
    patient_id,
    target_date,
    exclude_allocation_id=None,
    exclude_vip=False,
):
    """
    Re-attempt any failed bookings (excluding 'Patient Inactive') for `patient_id`
    on `target_date`. Automatically schedules bookings that are now ready, or updates
    `failure_reason` to the exact current blocker if the reason changed.
    """
    from Sheduling.models import Booking

    if not patient_id or not target_date:
        return {"retried": 0, "scheduled": 0, "still_failed": 0}

    failed_qs = (
        Booking.objects.filter(
            allocation__patient_id=patient_id,
            date=target_date,
            status="failed",
        )
        .exclude(failure_reason="Patient Inactive")
        .exclude(allocation__status="cancelled")
        .select_related("allocation", "timeslot")
        .order_by("timeslot_id", "id")
    )
    if exclude_vip:
        failed_qs = failed_qs.exclude(
            Q(is_vip=True) | Q(allocation__is_vip=True) | Q(allocation__patient__is_vip=True)
        )
    if exclude_allocation_id:
        failed_qs = failed_qs.exclude(allocation_id=exclude_allocation_id)

    return _retry_bookings_queryset(failed_qs)


def retry_hard_conflict_bookings_for_patient_date(patient_id, target_date, exclude_allocation_id=None):
    """
    Re-attempt any bookings for `patient_id` on `target_date` that failed due to
    `hard_treatment_same_session_conflict`.
    """
    from Sheduling.models import Booking

    if not patient_id or not target_date:
        return {"retried": 0, "scheduled": 0, "still_failed": 0}

    failed_qs = (
        Booking.objects.filter(
            allocation__patient_id=patient_id,
            date=target_date,
            status="failed",
            failure_reason__icontains="hard_treatment_same_session_conflict",
        )
        .exclude(allocation__status="cancelled")
        .select_related("allocation", "timeslot")
        .order_by("timeslot_id", "id")
    )
    if exclude_allocation_id:
        failed_qs = failed_qs.exclude(allocation_id=exclude_allocation_id)

    return _retry_bookings_queryset(failed_qs)


def retry_hard_conflict_bookings_for_therapy_downgrade(
    therapy_code=None,
    therapy_name=None,
    from_date=None,
):
    """
    When a TherapyMaster record is downgraded from Hard to a non-Hard category
    (Medium/Easy/etc.), re-attempt any active (today or future) bookings that
    previously failed with `hard_treatment_same_session_conflict` and involve
    this therapy—either directly or via a peer scheduled booking for the same
    patient on the same date.
    """
    from Patient.models import RoomBooking, TherapistBooking
    from Sheduling.models import Booking, PatientSnapshot

    summary = {"retried": 0, "scheduled": 0, "still_failed": 0}
    target_code_norm = (therapy_code or "").strip().lower()
    target_name_norm = _norm_text(therapy_name)
    if not target_code_norm and not target_name_norm:
        return summary

    min_date = from_date or timezone.localdate()

    failed_bookings = list(
        Booking.objects.filter(
            date__gte=min_date,
            status="failed",
            failure_reason__icontains="hard_treatment_same_session_conflict",
        )
        .exclude(allocation__status="cancelled")
        .select_related("allocation", "allocation__patient", "timeslot")
        .order_by("date", "timeslot_id", "id")
    )
    if not failed_bookings:
        return summary

    def _patient_has_peer_downgraded_booking(patient, target_date, exclude_bk_id):
        if not patient:
            return False
        pat_ids = {patient.id}
        pat_reg = (getattr(patient, "pat_reg_no", None) or "").strip()
        if pat_reg:
            pat_ids.update(
                PatientSnapshot.objects.filter(pat_reg_no=pat_reg).values_list("id", flat=True)
            )

        peer_bookings = (
            Booking.objects.filter(
                date=target_date,
                status__in=["scheduled", "allocated", "BOOKED"],
                allocation__patient_id__in=pat_ids,
            )
            .exclude(pk=exclude_bk_id)
            .exclude(allocation__status="cancelled")
            .select_related("allocation")
        )
        for pb in peer_bookings:
            p_alloc = pb.allocation
            if _matches_therapy(
                getattr(p_alloc, "therapy_code", None),
                getattr(p_alloc, "therapy_name", None) or pb.snapshot_therapy_name,
                target_code_norm,
                target_name_norm,
            ):
                return True

        peer_tbs = (
            TherapistBooking.objects.filter(
                date=target_date,
                status="BOOKED",
                patient_id__in=pat_ids,
            )
            .exclude(visit__status="cancelled")
            .select_related("therapy", "visit")
        )
        for tb in peer_tbs:
            if _matches_therapy(
                getattr(tb.visit, "therapy_code", None) or getattr(tb.therapy, "therapy_code", None),
                getattr(tb.visit, "therapy_name", None) or tb.therapy_name,
                target_code_norm,
                target_name_norm,
            ):
                return True

        peer_rbs = (
            RoomBooking.objects.filter(
                date=target_date,
                status__in=["BOOKED", "scheduled"],
                patient_id__in=pat_ids,
            )
            .exclude(
                Q(therapy__status="cancelled")
                | Q(visit__status="cancelled")
                | Q(visit__allocation__status="cancelled")
            )
            .select_related("therapy", "visit", "visit__allocation")
        )
        for rb in peer_rbs:
            rb_alloc = rb.therapy or (rb.visit.allocation if rb.visit else None)
            if _matches_therapy(
                getattr(rb_alloc, "therapy_code", None),
                getattr(rb_alloc, "therapy_name", None) or rb.therapy_name,
                target_code_norm,
                target_name_norm,
            ):
                return True

        return False

    for bk in failed_bookings:
        alloc = bk.allocation
        if not alloc:
            continue
        is_direct = _matches_therapy(
            getattr(alloc, "therapy_code", None),
            getattr(alloc, "therapy_name", None) or bk.snapshot_therapy_name,
            target_code_norm,
            target_name_norm,
        )
        is_peer = (not is_direct) and _patient_has_peer_downgraded_booking(
            getattr(alloc, "patient", None), bk.date, bk.pk
        )
        if not (is_direct or is_peer):
            continue

        outcome = _retry_single_failed_booking(bk)
        if outcome == "skipped":
            continue
        summary["retried"] += 1
        if outcome == "scheduled":
            summary["scheduled"] += 1
        else:
            summary["still_failed"] += 1

    return summary
