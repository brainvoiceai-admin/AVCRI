"""
Scheduling Pass-3 Post-Allocation Continuity Repair (Layer 3A).

After Pass 1 (continuity priority) and Pass 2 (general allocation) finish
scheduling bookings for a target date, a continuity (first-day baseline)
therapist may still be free and eligible at a booking's final timeslot
(e.g., because the booking shifted timeslots in Pass 2, or another booking
failed and released the therapist, or Pass 2 load-balancing picked someone else).
In the Continuity Matrix, that shows up as a red mark ("Avoidable Break /
Unassigned: Previous therapist is free and available, but was not assigned").

`repair_continuity_red_marks_for_date` inspects scheduled bookings for the date
and replaces non-continuity, non-preferred therapists with available, eligible
continuity therapists before returning the final schedule.

Must NEVER import `allocation_engine.rescheduling`, `reshedule`, or `resheduleMorningandNight`.
"""

from datetime import datetime
from django.db import transaction
from django.db.models import Exists, OuterRef, Q

from allocation_engine.core.allocators.therapist_availability import (
    get_therapist_gender,
    is_therapist_reserved_for_vip,
)
from allocation_engine.core.primitives.booking_persistence import (
    create_therapist_booking_safe,
)
from allocation_engine.core.primitives.patient_utils import resolve_desired_gender
from allocation_engine.core.primitives.shift_utils import (
    _shift_eligibility_sets_for_slot,
    _shift_enforcement_enabled,
)
from allocation_engine.core.primitives.therapy_catalog import (
    get_therapist_grade_name,
    therapist_requirements,
    therapy_needs_bath,
)

_GRADE_RANK = {
    "Trainee Therapist": 1,
    "Junior Therapist": 2,
    "Senior Therapist": 3,
    "Super Senior Therapist": 4,
}


def _team_satisfies_grades(team, req):
    """Return True if `team` (list of TherapistMaster) satisfies `req` grade counts."""
    needed = [
        ("Super Senior Therapist", int(req.get("super_senior", 0) or 0)),
        ("Senior Therapist", int(req.get("senior", 0) or 0)),
        ("Junior Therapist", int(req.get("junior", 0) or 0)),
        ("Trainee Therapist", int(req.get("trainee", 0) or 0)),
    ]
    if sum(cnt for _, cnt in needed) == 0:
        return True

    # Sort available therapists from lowest to highest rank and greedily match
    # from lowest required rank? Better: highest required rank first using
    # lowest-sufficient rank, or highest-to-highest since higher covers lower.
    avail_ranks = sorted(
        (_GRADE_RANK.get(get_therapist_grade_name(t), 0) for t in team),
        reverse=True,
    )
    used = [False] * len(avail_ranks)
    for grade_name, cnt in needed:
        req_rank = _GRADE_RANK[grade_name]
        for _ in range(cnt):
            matched_idx = None
            # Prefer exact or lowest sufficient rank so higher-ranked therapists
            # remain available for stricter slots.
            for idx in range(len(avail_ranks) - 1, -1, -1):
                if not used[idx] and avail_ranks[idx] >= req_rank:
                    matched_idx = idx
                    break
            if matched_idx is None:
                return False
            used[matched_idx] = True
    return True


def _replacement_preserves_constraints(curr_team, old_t, new_t, req, needs_bath):
    """Check grade and bathing constraints when replacing `old_t` with `new_t`."""
    new_team = [new_t if t.id == old_t.id else t for t in curr_team]

    req_bath = int(req.get("bathing_therapists_count", 0) or 0)
    if req_bath == 0 and needs_bath:
        req_bath = 1
    if req_bath > 0:
        curr_bath = sum(1 for t in curr_team if getattr(t, "is_bathing_therapist", False))
        new_bath = sum(1 for t in new_team if getattr(t, "is_bathing_therapist", False))
        if new_bath < min(req_bath, curr_bath):
            return False

    if _team_satisfies_grades(new_team, req):
        return True
    if not _team_satisfies_grades(curr_team, req):
        # Current team already used downward substitution; don't downgrade further.
        return _GRADE_RANK.get(get_therapist_grade_name(new_t), 0) >= _GRADE_RANK.get(
            get_therapist_grade_name(old_t), 0
        )
    return False


def _get_reference_therapist_ids(allocation, target_date, slot_master):
    """
    Return ordered list of TherapistMaster IDs from the first-day baseline
    session for `allocation` before `target_date` (matching Continuity Matrix).
    Checks the earliest overall session first (even if the treatment shifted
    slots on later days), then any same-slot first session as secondary.
    """
    from Patient.models import TherapistBooking
    from Sheduling.models import BookingAssignment

    base_qs = (
        TherapistBooking.objects.filter(
            visit_id=allocation.id,
            date__lt=target_date,
        )
        .exclude(status__icontains="cancel")
        .exclude(status__icontains="fail")
    )

    valid_ba_sub = (
        BookingAssignment.objects.filter(
            booking__allocation_id=OuterRef("visit_id"),
            booking__date=OuterRef("date"),
            booking__timeslot_id=OuterRef("time_slot_id"),
            therapist__therapist_code=OuterRef("therapist__therapist_code"),
            status="assigned",
        )
        .exclude(booking__status__icontains="cancel")
        .exclude(booking__status__icontains="fail")
    )

    def _ids_for_anchor(anchor):
        if not anchor:
            return []
        day_qs = (
            TherapistBooking.objects.filter(
                visit_id=anchor.visit_id,
                date=anchor.date,
                time_slot_id=anchor.time_slot_id,
            )
            .exclude(status__icontains="cancel")
            .exclude(status__icontains="fail")
        )
        ids = list(
            day_qs.annotate(has_valid_assignment=Exists(valid_ba_sub))
            .filter(has_valid_assignment=True)
            .order_by("id")
            .values_list("therapist_id", flat=True)
        )
        if not ids:
            ids = list(day_qs.order_by("id").values_list("therapist_id", flat=True))
        return ids

    earliest_overall = base_qs.order_by("date", "id").first()
    if not earliest_overall:
        return []

    ref_ids = _ids_for_anchor(earliest_overall)

    seen = set()
    ordered = []
    for tid in ref_ids:
        if tid and tid not in seen:
            seen.add(tid)
            ordered.append(tid)
    return ordered


def _is_therapist_available_for_slot(
    therapist,
    *,
    target_date,
    day_of_week,
    slot_master,
    therapy_name,
    therapy_code,
    patient_id,
    pat_reg_no,
    desired_gender,
    is_vip,
    preferred_codes_set,
    unpreferred_codes_set,
    full_leave_ids,
    full_leave_codes,
    half_day_leaves,
    shift_filter_enabled,
    mapped_ids,
    eligible_ids,
):
    """Return True if `therapist` is free, not on leave/omitted/unpreferred, and eligible."""
    from Patient.models import TherapistBooking
    from Sheduling.models import BookingAssignment
    from masters.models import (
        TherapistLeaveMaster,
        is_therapist_deputed,
        is_therapist_omitted_for_treatment,
        is_therapist_on_call_active,
    )

    if not therapist or not getattr(therapist, "is_active", True):
        return False

    t_id = therapist.id
    t_code = getattr(therapist, "therapist_code", None)
    emp_code = getattr(therapist, "employee_code", None)

    if t_code and t_code in unpreferred_codes_set:
        return False

    if desired_gender and get_therapist_gender(therapist) != desired_gender:
        return False

    # Leave / deputation / omission / on-call checks
    if TherapistLeaveMaster.objects.filter(therapist=therapist, leave_day=day_of_week).exists():
        return False
    if t_id in full_leave_ids or (emp_code and emp_code in full_leave_codes):
        return False
    for el in half_day_leaves:
        if (t_id and el.therapist_id == t_id) or (emp_code and el.employee_code == emp_code):
            if el.is_slot_on_leave(target_date, slot_master):
                return False
    if is_therapist_deputed(therapist, target_date):
        return False

    treatment_check = therapy_name or therapy_code
    if treatment_check and is_therapist_omitted_for_treatment(therapist, treatment_check):
        return False

    if not is_therapist_on_call_active(therapist, target_date, slot_master):
        return False

    if shift_filter_enabled and t_id in mapped_ids and t_id not in eligible_ids:
        return False

    # VIP reservation check (unless this patient is VIP or has this therapist in preferred roster)
    if not is_vip and not (t_code and t_code in preferred_codes_set):
        try:
            if is_therapist_reserved_for_vip(therapist, target_date, slot_master):
                return False
        except Exception:
            pass

    # Must be free at (target_date, slot_master)
    if (
        TherapistBooking.objects.filter(
            therapist=therapist,
            date=target_date,
            time_slot=slot_master,
            status="BOOKED",
        )
        .exclude(visit__status="cancelled")
        .exists()
    ):
        return False

    if t_code and (
        BookingAssignment.objects.filter(
            booking_date=target_date,
            booking_timeslot=slot_master,
            therapist__therapist_code=t_code,
            status="assigned",
        )
        .exclude(booking__status__in=["cancelled", "failed"])
        .exclude(booking__allocation__status="cancelled")
        .exists()
    ):
        return False

    # Daily session cap (matches create_therapist_booking_safe max 6)
    daily_count = (
        TherapistBooking.objects.filter(
            therapist=therapist,
            date=target_date,
            status="BOOKED",
        )
        .exclude(visit__status="cancelled")
        .count()
    )
    if daily_count >= 6:
        return False

    return True


def _swap_booking_therapist(booking, allocation, target_date, old_ba, old_t, new_t, is_bathing):
    """Atomically replace `old_t` with `new_t` on `booking` (TherapistBooking + BookingAssignment)."""
    from Patient.models import Therapist, TherapistBooking
    from Sheduling.models import BookingAssignment

    slot_master = booking.timeslot
    patient = getattr(allocation, "patient", None)
    patient_id = getattr(patient, "id", None)
    therapy_name = allocation.therapy_name

    with transaction.atomic():
        # 1. Release old TherapistBooking at this slot for this allocation/patient
        tb_qs = TherapistBooking.objects.filter(
            therapist=old_t,
            date=target_date,
            time_slot=slot_master,
            status="BOOKED",
        ).filter(Q(visit=allocation) | Q(visit__isnull=True, patient_id=patient_id))
        tb_qs.delete()

        # 2. Delete old BookingAssignment so unique constraint stays clean
        old_ba_role = old_ba.role
        old_ba_assigned_for = old_ba.assigned_for
        old_ba_booking_item = old_ba.booking_item
        old_ba.delete()

        # 3. Create TherapistBooking for the continuity therapist
        new_tb, _ = create_therapist_booking_safe(
            new_t,
            target_date,
            slot_master,
            therapy_name,
            patient_id,
            allocation,
            is_bathing=bool(is_bathing),
            use_atomic=False,
        )
        if new_tb is None:
            raise RuntimeError(f"create_therapist_booking_safe returned None for {new_t.therapist_code}")

        # 4. Create/overwrite BookingAssignment for the continuity therapist
        therapist_obj, _ = Therapist.objects.get_or_create(
            therapist_code=new_t.therapist_code,
            defaults={
                "therapist_name": getattr(new_t, "therapist_name", new_t.therapist_code),
                "therapist_grade": get_therapist_grade_name(new_t),
                "is_bathing_therapist": getattr(new_t, "is_bathing_therapist", False),
            },
        )

        stale = (
            BookingAssignment.objects.filter(
                therapist=therapist_obj,
                booking_date=target_date,
                booking_timeslot=slot_master,
            )
            .filter(
                Q(booking__status__in=["cancelled", "failed"])
                | Q(booking__allocation__status="cancelled")
            )
            .exclude(booking=booking)
            .first()
        )
        if stale:
            stale.booking = booking
            stale.booking_item = old_ba_booking_item
            stale.role = get_therapist_grade_name(new_t) or old_ba_role
            stale.assigned_for = old_ba_assigned_for
            stale.status = "assigned"
            stale.save()
        else:
            BookingAssignment.objects.create(
                booking=booking,
                therapist=therapist_obj,
                booking_item=old_ba_booking_item,
                booking_date=target_date,
                booking_timeslot=slot_master,
                role=get_therapist_grade_name(new_t) or old_ba_role,
                assigned_for=old_ba_assigned_for,
                status="assigned",
            )


def repair_continuity_red_marks_for_date(target_date, booking_ids=None, priority_order_map=None):
    """
    Post-scheduling Pass 3: check scheduled bookings for `target_date` and replace
    non-continuity therapists whenever an eligible first-day continuity therapist
    is free and available at the scheduled slot.

    Returns:
        int: number of therapist reassignments performed.
    """
    from Patient.models import TherapistBooking
    from Sheduling.models import Booking, BookingAssignment
    from Sheduling.nurse_allocation import is_nurse_treatment
    from Sheduling.preference_views import get_active_patient_therapist_preferences
    from Sheduling.preferred_therapist_service import get_active_preferred_roster
    from Sheduling.vip_service import is_patient_vip
    from masters.models import EmergencyLeave, TherapistMaster

    if isinstance(target_date, str):
        target_date = datetime.strptime(target_date, "%Y-%m-%d").date()

    qs = (
        Booking.objects.filter(date=target_date, status="scheduled")
        .exclude(allocation__status="cancelled")
        .select_related("allocation", "allocation__patient", "timeslot")
    )
    if booking_ids is not None:
        if not booking_ids:
            return 0
        qs = qs.filter(id__in=booking_ids)

    bookings = list(qs)
    if not bookings:
        return 0

    if priority_order_map:
        bookings.sort(key=lambda b: (priority_order_map.get(b.allocation_id, 999999), b.id))
    else:
        bookings.sort(key=lambda b: b.id)

    day_of_week = target_date.weekday()
    shift_filter_enabled = _shift_enforcement_enabled()
    shift_cache = {}

    # Preload emergency leaves once for target_date
    full_leave_ids = set()
    full_leave_codes = set()
    half_day_leaves = []
    try:
        active_leaves = EmergencyLeave.objects.filter(
            status="approved",
            from_date__lte=target_date,
            to_date__gte=target_date,
        )
        for el in active_leaves:
            if el.is_half_day and el.half_day_session:
                half_day_leaves.append(el)
            else:
                if el.therapist_id:
                    full_leave_ids.add(el.therapist_id)
                if el.employee_code:
                    full_leave_codes.add(el.employee_code)
    except Exception:
        pass

    repaired_count = 0

    for booking in bookings:
        allocation = booking.allocation
        slot_master = booking.timeslot
        if not allocation or not slot_master:
            continue

        if is_nurse_treatment(allocation.therapy_code, allocation.therapy_name):
            continue

        req = therapist_requirements(allocation, default_total_if_missing=1)
        if req.get("total", 1) == 0:
            continue

        ref_ids = _get_reference_therapist_ids(allocation, target_date, slot_master)
        if not ref_ids:
            continue

        ref_id_set = set(ref_ids)
        assignments = list(
            BookingAssignment.objects.filter(booking=booking, status="assigned")
            .select_related("therapist")
            .order_by("id")
        )
        if not assignments:
            continue

        # Map each BookingAssignment to its TherapistMaster
        ba_to_tm = []
        for ba in assignments:
            tm = TherapistMaster.objects.filter(therapist_code=ba.therapist.therapist_code).first()
            if tm:
                ba_to_tm.append((ba, tm))
        if not ba_to_tm:
            continue

        curr_tm_ids = {tm.id for _, tm in ba_to_tm}
        missing_ref_ids = [rid for rid in ref_ids if rid not in curr_tm_ids]
        if not missing_ref_ids:
            continue

        patient = getattr(allocation, "patient", None)
        patient_id = getattr(patient, "id", None)
        pat_reg_no = getattr(patient, "pat_reg_no", None)
        desired_gender = resolve_desired_gender(
            getattr(patient, "pat_sex", None) or getattr(patient, "pat_gender", None),
            getattr(patient, "pat_age", None),
        )
        is_vip = bool(is_patient_vip(patient)) if patient else False

        preferred_codes_set = set()
        unpreferred_codes_set = set()
        try:
            for pid_check in (patient_id, pat_reg_no):
                if not pid_check:
                    continue
                roster = get_active_preferred_roster(pid_check)
                if roster:
                    preferred_codes_set.update(roster.get("therapist_codes_set", set()))
                    unpreferred_codes_set.update(roster.get("unpreferred_codes_set", set()))
                    break
        except Exception:
            pass
        try:
            pat_ref = pat_reg_no or patient_id
            if pat_ref:
                pref_s, unpref_s = get_active_patient_therapist_preferences(pat_ref)
                preferred_codes_set.update(pref_s or set())
                unpreferred_codes_set.update(unpref_s or set())
        except Exception:
            pass

        if shift_filter_enabled:
            if slot_master.id not in shift_cache:
                shift_cache[slot_master.id] = _shift_eligibility_sets_for_slot(slot_master)
            mapped_ids, eligible_ids = shift_cache[slot_master.id]
        else:
            mapped_ids, eligible_ids = set(), set()

        needs_bath = therapy_needs_bath(allocation)

        for m_id in missing_ref_ids:
            # Find replaceable therapists (not in reference_set and not preferred)
            replaceable = [
                (ba, tm)
                for ba, tm in ba_to_tm
                if tm.id not in ref_id_set and tm.therapist_code not in preferred_codes_set
            ]
            if not replaceable:
                break

            m_t = TherapistMaster.objects.filter(id=m_id, is_active=True).first()
            if not m_t:
                continue

            if not _is_therapist_available_for_slot(
                m_t,
                target_date=target_date,
                day_of_week=day_of_week,
                slot_master=slot_master,
                therapy_name=allocation.therapy_name,
                therapy_code=allocation.therapy_code,
                patient_id=patient_id,
                pat_reg_no=pat_reg_no,
                desired_gender=desired_gender,
                is_vip=is_vip,
                preferred_codes_set=preferred_codes_set,
                unpreferred_codes_set=unpreferred_codes_set,
                full_leave_ids=full_leave_ids,
                full_leave_codes=full_leave_codes,
                half_day_leaves=half_day_leaves,
                shift_filter_enabled=shift_filter_enabled,
                mapped_ids=mapped_ids,
                eligible_ids=eligible_ids,
            ):
                continue

            curr_team = [tm for _, tm in ba_to_tm]
            # Prefer replacing a therapist whose bathing/grade profile matches `m_t`
            m_is_bath = bool(getattr(m_t, "is_bathing_therapist", False))
            m_rank = _GRADE_RANK.get(get_therapist_grade_name(m_t), 0)
            replaceable.sort(
                key=lambda pair: (
                    0 if bool(getattr(pair[1], "is_bathing_therapist", False)) == m_is_bath else 1,
                    abs(_GRADE_RANK.get(get_therapist_grade_name(pair[1]), 0) - m_rank),
                    pair[0].id,
                )
            )

            chosen = None
            for old_ba, old_t in replaceable:
                if _replacement_preserves_constraints(curr_team, old_t, m_t, req, needs_bath):
                    chosen = (old_ba, old_t)
                    break

            if not chosen:
                continue

            old_ba, old_t = chosen
            old_tb = TherapistBooking.objects.filter(
                therapist=old_t,
                date=target_date,
                time_slot=slot_master,
                visit=allocation,
                status="BOOKED",
            ).first()
            is_bath_flag = bool(getattr(old_tb, "is_bathing", False)) if old_tb else (
                m_is_bath and needs_bath
            )

            try:
                _swap_booking_therapist(
                    booking,
                    allocation,
                    target_date,
                    old_ba,
                    old_t,
                    m_t,
                    is_bathing=is_bath_flag,
                )
                repaired_count += 1
                print(
                    f"[CONTINUITY PASS3] Booking {booking.pk} (alloc={allocation.id}): "
                    f"Replaced {old_t.therapist_code} with continuity therapist {m_t.therapist_code} "
                    f"at slot {slot_master} on {target_date}"
                )
                # Refresh ba_to_tm with updated BookingAssignment for subsequent missing_ref_ids
                new_ba = BookingAssignment.objects.filter(
                    booking=booking,
                    therapist__therapist_code=m_t.therapist_code,
                    status="assigned",
                ).select_related("therapist").first()
                ba_to_tm = [
                    (new_ba, m_t) if ba.id == old_ba.id and new_ba else (ba, tm)
                    for ba, tm in ba_to_tm
                    if ba.id != old_ba.id or new_ba is not None
                ]
            except Exception as exc:
                print(
                    f"[CONTINUITY PASS3] Failed swapping {old_t.therapist_code} -> "
                    f"{m_t.therapist_code} on booking {booking.pk}: {exc}"
                )

    return repaired_count
