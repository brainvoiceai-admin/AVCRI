"""
Available-Grade (Mandatory Senior) & Senior-Swap Rescheduler (Layer 3B).

Supports rescheduling a failed therapy on a target date by:
1. Direct Available Grades Mode:
   Assigning at least 1 directly available Senior Therapist (Senior Therapist or
   Super Senior Therapist) plus remaining required therapists of any available
   grade (primary or helping therapists allowed) across any allowed slot with
   an available room and within daily session limits (<= 6).
2. Senior Swap Mode:
   When no Senior Therapist is directly free (or a senior-tag/bathing conflict
   blocks direct scheduling), finding eligible already-scheduled donor bookings
   on the same date that have >= 2 Senior Therapists assigned (excluding VIP
   bookings and Preferred Therapist bookings), swapping out 1 Senior Therapist
   for an available lower-grade therapist (Junior / Trainee / non-Senior,
   primary or helping), and rescheduling the failed therapy with the freed
   Senior Therapist plus any available-grade therapist(s).
   Supports both:
   - Same-slot swaps (freeing a Senior booked at the target slot; net daily sessions unchanged)
   - Cross-slot swaps (freeing a Senior at the 6-session daily limit from another slot so
     they can take the target slot while staying within the 6-session daily limit).

Architecture boundary guarantee (Layer 3B):
- Must NEVER import `allocation_engine.scheduling` or `final_allocation`.
- Preview functions MUST remain strictly read-only (zero DB writes).
"""

from datetime import datetime
import sys
from django.db import transaction
from django.db.models import Count, Q

from allocation_engine.core.allocators.room_allocator import (
    RESCHEDULING_ROOM_CONFIG,
    allocate_treatment_room as _allocate_treatment_room_core,
)
from allocation_engine.core.allocators.slot_policy import get_allowed_slot_values
from allocation_engine.core.allocators.therapist_availability import (
    TherapistAvailabilityContext,
    get_therapist_gender,
)
from allocation_engine.core.primitives.booking_persistence import (
    create_room_booking_safe,
    create_therapist_booking_safe,
    get_booking_therapist_satisfaction,
    safe_cancel_patient_bookings,
)
from allocation_engine.core.primitives.patient_utils import (
    is_patient_active,
    resolve_desired_gender,
)
from allocation_engine.core.primitives.slot_utils import map_to_canonical_slot
from allocation_engine.core.primitives.therapy_catalog import (
    get_therapist_grade_name,
    therapist_requirements as _core_therapist_requirements,
    therapy_needs_bath,
    therapy_needs_room,
)
from allocation_engine.rules import (
    get_senior_tag_count_for_therapist,
    get_slot_session,
    is_group_vasthi_0830_only,
    is_hard_treatment,
    is_treatment_requiring_senior_tag,
    patient_has_hard_treatment_in_session,
)

MAX_DAILY_SESSIONS = 6


class _RescheduleValidationError(Exception):
    """Raised inside transaction.atomic() to ensure full rollback on validation errors."""

    def __init__(self, message: str, status_code: int = 400):
        super().__init__(message)
        self.message = message
        self.status_code = status_code


def _is_patient_active_compat(pat_reg_no):
    legacy_mod = sys.modules.get("reshedule")
    if legacy_mod is not None:
        patched = getattr(legacy_mod, "is_patient_active", None)
        if patched is not None and patched is not is_patient_active:
            return patched(pat_reg_no)
    return is_patient_active(pat_reg_no)


# ---------------------------------------------------------------------------
# Grade classification helpers
# ---------------------------------------------------------------------------

def is_senior_grade_name(grade_name) -> bool:
    """Return True if grade_name represents Senior Therapist or Super Senior Therapist."""
    if not grade_name:
        return False
    return "senior" in str(grade_name).strip().lower()


def is_senior_therapist(therapist) -> bool:
    """Return True if therapist has Senior Therapist or Super Senior Therapist grade."""
    return is_senior_grade_name(get_therapist_grade_name(therapist))


def is_lower_grade_therapist(therapist) -> bool:
    """Return True if therapist has a non-Senior grade (e.g. Junior, Trainee)."""
    return not is_senior_therapist(therapist)


def _grade_sort_rank(grade_name: str) -> int:
    g = str(grade_name or "").strip().lower()
    if "super senior" in g:
        return 0
    if "senior" in g:
        return 1
    if "junior" in g:
        return 2
    if "trainee" in g:
        return 3
    return 4


def _format_slot_12h(slot_obj) -> str:
    if not slot_obj:
        return "—"
    st = getattr(slot_obj, "slot_time", None) or getattr(slot_obj, "start_time", None)
    if not st:
        return str(slot_obj)
    try:
        return st.strftime("%I:%M %p").lstrip("0")
    except Exception:
        return str(st)


# ---------------------------------------------------------------------------
# Strictly read-only VIP & Preferred / Unpreferred patient helpers
# ---------------------------------------------------------------------------

def _candidate_patient_keys(patient_obj):
    keys = []
    if not patient_obj:
        return keys
    reg = str(getattr(patient_obj, "pat_reg_no", None) or "").strip()
    if reg:
        keys.append(reg)
        digits = "".join(ch for ch in reg if ch.isdigit())
        if digits and digits not in keys:
            keys.append(digits)
    pid = getattr(patient_obj, "id", None)
    if pid is not None:
        pid_str = str(pid).strip()
        if pid_str and pid_str not in keys:
            keys.append(pid_str)
    return keys


def _get_patient_preferences_readonly(patient_obj):
    """
    Strictly read-only lookup of a patient's preferred & unpreferred therapist configuration.
    NEVER calls write paths (such as auto-deactivation inside preference_views).
    Returns:
        (has_preferred_booking: bool, unpreferred_codes: set[str])
    """
    from Sheduling.models import (
        PatientPreferredTherapistRoster,
        TherapistPreferenceRequest,
    )

    keys = _candidate_patient_keys(patient_obj)
    if not keys:
        return False, set()

    has_preferred = False
    unpreferred = set()

    # 1. PatientPreferredTherapistRoster (VIP & Repeated patients preferred roster)
    rosters = list(
        PatientPreferredTherapistRoster.objects.filter(
            patient_reg_no__in=keys,
            is_active=True,
        ).prefetch_related("therapists", "unpreferred_therapists")
    )
    for roster in rosters:
        r_codes = [str(c).strip() for c in (roster.therapist_codes or []) if str(c).strip()]
        if r_codes or roster.therapists.exists():
            has_preferred = True
        for c in (roster.unpreferred_therapist_codes or []):
            if str(c).strip():
                unpreferred.add(str(c).strip())
        for ut in roster.unpreferred_therapists.all():
            if getattr(ut, "therapist_code", None):
                unpreferred.add(str(ut.therapist_code).strip())

    # 2. Doctor-approved TherapistPreferenceRequest
    pref_reqs = list(
        TherapistPreferenceRequest.objects.filter(
            patient_id__in=keys,
            status="APPROVED",
            is_active=True,
        ).prefetch_related("preferred_therapists", "unpreferred_therapists")
    )
    for req in pref_reqs:
        p_codes = [str(c).strip() for c in (req.preferred_therapist_codes or []) if str(c).strip()]
        if p_codes or req.preferred_therapists.exists():
            has_preferred = True
        for c in (req.unpreferred_therapist_codes or []):
            if str(c).strip():
                unpreferred.add(str(c).strip())
        for ut in req.unpreferred_therapists.all():
            if getattr(ut, "therapist_code", None):
                unpreferred.add(str(ut.therapist_code).strip())

    return has_preferred, unpreferred


def is_donor_booking_excluded(booking, allocation=None) -> tuple[bool, str]:
    """
    Return (excluded: bool, reason: str) for whether a scheduled booking is excluded
    from acting as a donor treatment for Senior Therapist swap.
    Excludes:
    - VIP patients (across Booking, Allocation, PatientSnapshot, Repeated_Visitors, PatientProfile)
    - Preferred Therapist bookings (active PatientPreferredTherapistRoster or active
      approved TherapistPreferenceRequest with preferred therapists)
    """
    from Sheduling.vip_service import is_patient_vip

    alloc = allocation or getattr(booking, "allocation", None)
    patient = getattr(alloc, "patient", None) if alloc else None

    if (
        getattr(booking, "is_vip", False)
        or (alloc and getattr(alloc, "is_vip", False))
        or (patient and getattr(patient, "is_vip", False))
        or is_patient_vip(booking)
        or (patient and is_patient_vip(patient))
    ):
        return True, "VIP patient treatments are excluded from Senior Therapist swap."

    has_pref, _ = _get_patient_preferences_readonly(patient)
    if has_pref:
        return True, "Preferred therapist bookings are excluded from Senior Therapist swap."

    return False, ""


# ---------------------------------------------------------------------------
# Slot, Room, Bathing & Senior-Tag validation helpers
# ---------------------------------------------------------------------------

def _is_patient_booked_at_slot(patient_id, target_date, canonical_slot, exclude_allocation_id=None, exclude_booking_id=None) -> bool:
    from Patient.models import RoomBooking, TherapistBooking

    if not patient_id or not canonical_slot:
        return False

    rb_qs = RoomBooking.objects.filter(
        patient_id=patient_id,
        date=target_date,
        time_slot=canonical_slot,
        status__in=["BOOKED", "scheduled"],
    ).exclude(visit__status="cancelled")
    if exclude_booking_id:
        rb_qs = rb_qs.exclude(pk=exclude_booking_id).exclude(visit_id=exclude_booking_id)
    if exclude_allocation_id:
        rb_qs = rb_qs.exclude(therapy_id=exclude_allocation_id).exclude(visit__allocation_id=exclude_allocation_id)

    tb_qs = TherapistBooking.objects.filter(
        patient_id=patient_id,
        date=target_date,
        time_slot=canonical_slot,
        status="BOOKED",
    ).exclude(visit__status="cancelled")
    if exclude_allocation_id:
        tb_qs = tb_qs.exclude(visit_id=exclude_allocation_id)

    return rb_qs.exists() or tb_qs.exists()


def _check_slot_and_room_for_target(allocation, booking, target_date, canonical_slot, therapy_req, needs_room_flag):
    """
    Strictly read-only check of whether `canonical_slot` is valid for `allocation`/`booking`
    (patient conflict, Lepam/Vasthi rules, hard-treatment session restriction, room availability).
    Returns `(ok: bool, room_candidate, error_reason: str)`.
    """
    therapy_name = getattr(allocation, "therapy_name", "") or ""
    therapy_code = getattr(allocation, "therapy_code", None)
    patient_obj = getattr(allocation, "patient", None)
    patient_id = getattr(patient_obj, "id", None)
    booking_id = getattr(booking, "pk", None) if booking else None

    slot_time = getattr(canonical_slot, "slot_time", None) or getattr(canonical_slot, "start_time", None)
    slot_hm = slot_time.strftime("%H:%M") if hasattr(slot_time, "strftime") else None

    from allocation_engine.rules.lepam import (
        is_lepam_treatment,
        is_slot_restricted_for_lepam,
        get_lepam_slot_restriction_message,
    )
    if is_lepam_treatment(therapy_name, therapy_code) and is_slot_restricted_for_lepam(canonical_slot):
        return False, None, get_lepam_slot_restriction_message(canonical_slot)

    if is_group_vasthi_0830_only(therapy_name, therapy_code) and slot_hm != "08:30":
        return False, None, "Vasthi treatments must be scheduled in the 8:30 AM slot."

    if _is_patient_booked_at_slot(
        patient_id,
        target_date,
        canonical_slot,
        exclude_allocation_id=getattr(allocation, "id", None),
        exclude_booking_id=booking_id,
    ):
        return False, None, "Patient already has another booking in this time slot."

    if is_hard_treatment(
        allocation,
        therapy_name=therapy_name,
        therapy_code=therapy_code,
        category=((therapy_req or {}).get("therapy_category")),
    ):
        slot_session = get_slot_session(canonical_slot)
        if slot_session and patient_id and patient_has_hard_treatment_in_session(
            patient_id=patient_id,
            target_date=target_date,
            session=slot_session,
            exclude_booking_id=booking_id,
            exclude_allocation_id=getattr(allocation, "id", None),
        ):
            return False, None, f"Patient already has a Hard treatment in the {slot_session} session."

    room_candidate = None
    if needs_room_flag:
        patient_staying_room = getattr(patient_obj, "pat_room_no", None) if patient_obj else None
        is_wc = bool(getattr(allocation, "is_wheelchair", False) or (booking and getattr(booking, "is_wheelchair", False)))
        try:
            room_candidate = _allocate_treatment_room_core(
                date=target_date,
                time_slot=canonical_slot,
                last_room=None,
                therapy_name=therapy_name,
                patient_id=patient_id,
                patient_staying_room=patient_staying_room,
                patient=patient_obj,
                booking_id=booking_id,
                is_wheelchair=is_wc,
                therapy_code=therapy_code,
                config=RESCHEDULING_ROOM_CONFIG,
            )
        except Exception:
            room_candidate = None

        if not room_candidate:
            return False, None, "No eligible treatment room is available in this time slot."

    return True, room_candidate, ""


def _validate_team_composition(
    team,
    target_date,
    *,
    needs_bath_flag: bool,
    req_bath_count: int,
    requires_senior_tag: bool,
    mandatory_senior: bool = True,
    senior_tag_count_cache=None,
):
    """
    Validate that `team` (list of TherapistMaster) satisfies:
    - At least 1 Senior Therapist (Senior or Super Senior) if `mandatory_senior=True`
    - Bathing capability (`req_bath_count` therapists with `is_bathing_therapist=True`)
    - Special Dhara/Thakradhara/Pizhichil senior-tag rule: senior-tag therapist
      cannot also be assigned as bathing therapist when `requires_senior_tag` and
      `needs_bath_flag` both apply.
    Returns `(ok: bool, bathing_set: set, senior_tag_therapist, error_msg: str)`.
    """
    if not team:
        return False, set(), None, "No therapists selected."

    seniors = [t for t in team if is_senior_therapist(t)]
    if mandatory_senior and not seniors:
        return False, set(), None, "At least one Senior or Super Senior therapist is mandatory."

    effective_bath_count = req_bath_count if req_bath_count > 0 else (1 if needs_bath_flag else 0)

    def _get_tag_count(th):
        if senior_tag_count_cache is not None and th.id in senior_tag_count_cache:
            return senior_tag_count_cache[th.id]
        cnt = get_senior_tag_count_for_therapist(th, target_date)
        if senior_tag_count_cache is not None:
            senior_tag_count_cache[th.id] = cnt
        return cnt

    senior_tag_therapist = None
    if requires_senior_tag and seniors:
        # Prefer seniors with < 2 senior tags; among them, prefer a choice that still
        # leaves >= effective_bath_count bathing-capable therapists in the team.
        eligible_tag_seniors = [s for s in seniors if _get_tag_count(s) < 2]
        if eligible_tag_seniors:
            eligible_tag_seniors.sort(key=lambda s: (_get_tag_count(s), 0 if not getattr(s, "is_bathing_therapist", False) else 1, s.id))
            if effective_bath_count > 0:
                chosen = None
                for cand_s in eligible_tag_seniors:
                    other_bathers = [t for t in team if t.id != cand_s.id and getattr(t, "is_bathing_therapist", False)]
                    if len(other_bathers) >= effective_bath_count:
                        chosen = cand_s
                        break
                if chosen is None:
                    # Only if total team size > 1 is senior-not-bathing strictly violated
                    if len(team) > 1:
                        return (
                            False,
                            set(),
                            None,
                            "For this Dhara/Pizhichil treatment, the Senior therapist cannot also be the bathing therapist; choose at least one other bathing-capable therapist.",
                        )
                    chosen = eligible_tag_seniors[0]
                senior_tag_therapist = chosen
            else:
                senior_tag_therapist = eligible_tag_seniors[0]

    bathing_set = set()
    if effective_bath_count > 0:
        if requires_senior_tag and senior_tag_therapist is not None and len(team) > 1:
            bath_pool = [t for t in team if t.id != senior_tag_therapist.id and getattr(t, "is_bathing_therapist", False)]
        else:
            bath_pool = [t for t in team if getattr(t, "is_bathing_therapist", False)]

        # Prefer non-senior for bathing when available
        bath_pool.sort(key=lambda t: (1 if is_senior_therapist(t) else 0, getattr(t, "id", 0)))
        if len(bath_pool) < effective_bath_count:
            return (
                False,
                set(),
                senior_tag_therapist,
                f"This therapy requires {effective_bath_count} bathing-capable therapist(s), but the selected team does not satisfy bathing requirements.",
            )
        bathing_set = set(bath_pool[:effective_bath_count])

    return True, bathing_set, senior_tag_therapist, ""


def _pick_best_valid_team(
    fixed_senior,
    candidate_pool,
    req_total: int,
    target_date,
    *,
    needs_bath_flag: bool,
    req_bath_count: int,
    requires_senior_tag: bool,
    senior_tag_count_cache=None,
):
    """
    Given a mandatory `fixed_senior` and an ordered `candidate_pool` of other eligible
    therapists (not containing `fixed_senior`), return a valid team of size `req_total`
    or None if no valid combination exists.
    """
    needed_others = max(0, int(req_total) - 1)
    others = [t for t in candidate_pool if t.id != fixed_senior.id]
    if len(others) < needed_others:
        return None

    if needed_others == 0:
        ok, _, _, _ = _validate_team_composition(
            [fixed_senior],
            target_date,
            needs_bath_flag=needs_bath_flag,
            req_bath_count=req_bath_count,
            requires_senior_tag=requires_senior_tag,
            mandatory_senior=True,
            senior_tag_count_cache=senior_tag_count_cache,
        )
        return [fixed_senior] if ok else None

    effective_bath_count = req_bath_count if req_bath_count > 0 else (1 if needs_bath_flag else 0)

    # First try simple greedy pick (already sorted by primary, fewest sessions, etc.)
    greedy_team = [fixed_senior] + others[:needed_others]
    ok, _, _, _ = _validate_team_composition(
        greedy_team,
        target_date,
        needs_bath_flag=needs_bath_flag,
        req_bath_count=req_bath_count,
        requires_senior_tag=requires_senior_tag,
        mandatory_senior=True,
        senior_tag_count_cache=senior_tag_count_cache,
    )
    if ok:
        return greedy_team

    # If greedy failed because of bathing requirement, prioritize bathing-capable therapists from `others`
    if effective_bath_count > 0:
        bathers = [t for t in others if getattr(t, "is_bathing_therapist", False)]
        non_bathers = [t for t in others if not getattr(t, "is_bathing_therapist", False)]
        bath_first = (bathers + non_bathers)[:needed_others]
        bath_team = [fixed_senior] + bath_first
        ok2, _, _, _ = _validate_team_composition(
            bath_team,
            target_date,
            needs_bath_flag=needs_bath_flag,
            req_bath_count=req_bath_count,
            requires_senior_tag=requires_senior_tag,
            mandatory_senior=True,
            senior_tag_count_cache=senior_tag_count_cache,
        )
        if ok2:
            return bath_team

    return None


def _grade_bucket(grade_name: str) -> str:
    g = str(grade_name or "").strip().lower()
    if "super senior" in g:
        return "super_senior"
    if "senior" in g:
        return "senior"
    if "junior" in g:
        return "junior"
    if "trainee" in g:
        return "trainee"
    return "other"


def _summarize_available_grades(therapist_pairs):
    counts = {
        "super_senior": 0,
        "senior": 0,
        "junior": 0,
        "trainee": 0,
        "other": 0,
        "total": len(therapist_pairs),
        "primary_seniors": 0,
        "helping_seniors": 0,
        "primary_lower": 0,
        "helping_lower": 0,
    }
    for t, _cnt in therapist_pairs:
        gname = get_therapist_grade_name(t)
        bucket = _grade_bucket(gname)
        counts[bucket] += 1
        is_sr = is_senior_grade_name(gname)
        is_help = bool(getattr(t, "is_helping_therapist", False))
        if is_sr:
            if is_help:
                counts["helping_seniors"] += 1
            else:
                counts["primary_seniors"] += 1
        else:
            if is_help:
                counts["helping_lower"] += 1
            else:
                counts["primary_lower"] += 1
    return counts


def _serialize_therapist(t, daily_sessions: int = 0, is_bathing: bool = False):
    grade_name = get_therapist_grade_name(t) or "General"
    return {
        "code": t.therapist_code,
        "name": t.therapist_name or t.therapist_code,
        "grade": grade_name,
        "is_senior": is_senior_grade_name(grade_name),
        "is_bathing": bool(is_bathing),
        "is_bathing_therapist": bool(getattr(t, "is_bathing_therapist", False)),
        "is_helping": bool(getattr(t, "is_helping_therapist", False)),
        "daily_sessions": int(daily_sessions),
    }


def _get_slot_assigned_codes(target_date, slot_id, exclude_booking_id=None, exclude_allocation_id=None):
    """Return therapist codes currently booked in `slot_id` via TherapistBooking OR BookingAssignment."""
    from Patient.models import TherapistBooking
    from Sheduling.models import BookingAssignment

    tb_qs = TherapistBooking.objects.filter(
        date=target_date,
        time_slot_id=slot_id,
        status="BOOKED",
    )
    if exclude_allocation_id:
        tb_qs = tb_qs.exclude(visit_id=exclude_allocation_id)
    booked_codes = set(tb_qs.values_list("therapist__therapist_code", flat=True))

    ba_qs = BookingAssignment.objects.filter(
        booking_date=target_date,
        booking_timeslot_id=slot_id,
        status="assigned",
    )
    if exclude_booking_id:
        ba_qs = ba_qs.exclude(booking_id=exclude_booking_id)
    booked_codes.update(ba_qs.values_list("therapist__therapist_code", flat=True))
    booked_codes.discard(None)
    return booked_codes


# ---------------------------------------------------------------------------
# Read-only Preview Service
# ---------------------------------------------------------------------------

def preview_available_grade_and_swap_options(allocation, booking, target_date):
    """
    Strictly READ-ONLY preview of Option C ("Reschedule with Available Grades —
    1 Senior Mandatory / Senior Swap") across ALL allowed time slots on `target_date`.

    Never performs any INSERT/UPDATE/DELETE queries.
    """
    from masters.models import SlotMaster, TherapistMaster
    from Patient.models import TherapistBooking
    from Sheduling.models import Booking, BookingAssignment

    patient = getattr(allocation, "patient", None)
    patient_id = getattr(patient, "id", None)
    patient_type = "OP" if (patient and hasattr(patient, "is_op") and patient.is_op()) else "IP"
    pat_sex = getattr(patient, "pat_sex", None) if patient else None
    pat_age = getattr(patient, "pat_age", None) if patient else None
    desired_gender = resolve_desired_gender(pat_sex, pat_age)

    therapy_req = _core_therapist_requirements(allocation, default_total_if_missing=1)
    req_total = int(therapy_req.get("total", 1) or 0)
    needs_room_flag = therapy_needs_room(allocation)
    needs_bath_flag = therapy_needs_bath(allocation)
    req_bath_count = (
        getattr(booking, "bathing_therapists_count", 0)
        or getattr(allocation, "bathing_therapists_count", 0)
        or (1 if needs_bath_flag else 0)
    )
    requires_senior_tag = is_treatment_requiring_senior_tag(getattr(allocation, "therapy_name", ""))

    if req_total <= 0:
        return {
            "applicable": False,
            "reason": "This therapy does not require therapists.",
            "req_total": 0,
            "req_bathing_count": 0,
            "needs_room": needs_room_flag,
            "desired_gender": desired_gender,
            "requires_senior_tag": False,
            "slots": [],
        }

    # Skip nurse treatments
    try:
        from Sheduling.nurse_allocation import is_nurse_treatment
        if is_nurse_treatment(getattr(allocation, "therapy_code", None), getattr(allocation, "therapy_name", None)) is not None:
            return {
                "applicable": False,
                "reason": "Nurse treatments do not use therapist grade rescheduling.",
                "req_total": 0,
                "req_bathing_count": 0,
                "needs_room": needs_room_flag,
                "desired_gender": desired_gender,
                "requires_senior_tag": False,
                "slots": [],
            }
    except Exception:
        pass

    _, unpreferred_target = _get_patient_preferences_readonly(patient)

    # Resolve registered slot & allowed slots (ordered: registered slot first, then chronological)
    reg_slot = getattr(booking, "timeslot", None) or getattr(allocation, "timeslot", None)
    canonical_reg_slot = map_to_canonical_slot(reg_slot) if reg_slot else None
    reg_slot_id = getattr(canonical_reg_slot, "id", None)

    from allocation_engine.rules.upcoming_slot import (
        filter_upcoming_slot_values,
        is_slot_upcoming_for_reschedule,
    )

    allowed_slot_values = get_allowed_slot_values(
        patient_type=patient_type,
        therapy_category=therapy_req.get("therapy_category"),
        used_slots=[],
        therapy_name=getattr(allocation, "therapy_name", None),
        therapy_code=getattr(allocation, "therapy_code", None),
        patient_id=patient_id,
        target_date=target_date,
        exclude_allocation_id=getattr(allocation, "id", None),
        exclude_booking_id=getattr(booking, "id", None) if booking else None,
    )
    allowed_slot_values = filter_upcoming_slot_values(target_date, allowed_slot_values)

    all_slots_by_time = {
        s.slot_time.strftime("%H:%M"): s
        for s in SlotMaster.objects.filter(is_active=True).exclude(slot_time__isnull=True)
    }

    candidate_slots = []
    seen_slot_ids = set()
    # Registered slot first if allowed and still upcoming
    if (
        canonical_reg_slot
        and canonical_reg_slot.slot_time
        and is_slot_upcoming_for_reschedule(target_date, canonical_reg_slot)
    ):
        reg_hm = canonical_reg_slot.slot_time.strftime("%H:%M")
        if reg_hm in allowed_slot_values:
            candidate_slots.append(canonical_reg_slot)
            seen_slot_ids.add(canonical_reg_slot.id)

    for sv in allowed_slot_values:
        s_obj = all_slots_by_time.get(sv)
        if not s_obj:
            try:
                parsed_t = datetime.strptime(sv, "%H:%M").time()
                s_obj = SlotMaster.objects.filter(slot_time=parsed_t).first()
            except Exception:
                s_obj = None
        if s_obj and s_obj.id not in seen_slot_ids:
            candidate_slots.append(s_obj)
            seen_slot_ids.add(s_obj.id)

    # Bulk preload active therapists, daily session counts, and slot-level bookings (read-only)
    all_active_therapists = list(
        TherapistMaster.objects.filter(is_active=True).select_related("therapist_grade")
    )
    tm_by_code = {t.therapist_code: t for t in all_active_therapists}

    # Preload daily BOOKED session counts (excluding stale bookings of current failed allocation)
    tb_day_qs = TherapistBooking.objects.filter(date=target_date, status="BOOKED")
    if getattr(allocation, "id", None):
        tb_day_qs = tb_day_qs.exclude(visit_id=allocation.id)
    daily_counts_by_id = {
        row["therapist_id"]: row["cnt"]
        for row in tb_day_qs.values("therapist_id").annotate(cnt=Count("id"))
        if row["therapist_id"]
    }

    # Preload per-slot booked therapist codes (TherapistBooking + BookingAssignment)
    booked_codes_by_slot = {}
    for tb_row in tb_day_qs.values("time_slot_id", "therapist__therapist_code"):
        sid = tb_row["time_slot_id"]
        tc = tb_row["therapist__therapist_code"]
        if sid and tc:
            booked_codes_by_slot.setdefault(sid, set()).add(tc)

    ba_day_qs = BookingAssignment.objects.filter(
        booking_date=target_date,
        status="assigned",
    )
    if booking and getattr(booking, "id", None):
        ba_day_qs = ba_day_qs.exclude(booking_id=booking.id)
    for ba_row in ba_day_qs.values("booking_timeslot_id", "therapist__therapist_code"):
        sid = ba_row["booking_timeslot_id"]
        tc = ba_row["therapist__therapist_code"]
        if sid and tc:
            booked_codes_by_slot.setdefault(sid, set()).add(tc)

    # Preload all scheduled donor candidate bookings on `target_date`
    donor_bookings_qs = (
        Booking.objects.filter(date=target_date, status="scheduled")
        .exclude(allocation_id=getattr(allocation, "id", None))
        .select_related("allocation", "allocation__patient", "room", "timeslot")
        .prefetch_related("assignments__therapist")
    )
    if booking and getattr(booking, "id", None):
        donor_bookings_qs = donor_bookings_qs.exclude(pk=booking.id)

    # Map (visit_id, slot_id, therapist_code) -> is_bathing for scheduled bookings
    tb_bath_map = {}
    for tb in TherapistBooking.objects.filter(date=target_date, status="BOOKED").select_related("therapist"):
        if tb.therapist and tb.visit_id:
            tb_bath_map[(tb.visit_id, tb.time_slot_id, tb.therapist.therapist_code)] = bool(tb.is_bathing)

    # Filter eligible donor bookings (>= 2 Seniors, non-VIP, non-Preferred, non-Nurse)
    # Also track excluded/unswappable multi-Senior bookings so UI can explain *why* a slot has 0 swaps.
    eligible_donors = []
    excluded_multi_senior_donors = []  # {"slot_id": int, "reason_kind": "vip"|"preferred", "desired_gender": str|None}
    no_lower_multi_senior_donors = []  # {"slot_id": int, "desired_gender": str|None, "seniors": [...]}
    avail_ctx_cache = {}  # (slot_id, therapy_code, therapy_name) -> TherapistAvailabilityContext
    senior_tag_count_cache = {}

    def _get_avail_ctx(slot_obj, req_dict):
        key = (
            getattr(slot_obj, "id", None),
            (req_dict or {}).get("therapy_code") or "",
            (req_dict or {}).get("therapy_name") or "",
        )
        ctx = avail_ctx_cache.get(key)
        if ctx is None:
            ctx = TherapistAvailabilityContext(target_date, slot_obj, req_dict)
            avail_ctx_cache[key] = ctx
        return ctx

    for d_bk in donor_bookings_qs:
        d_alloc = d_bk.allocation
        if not d_alloc or not d_bk.timeslot:
            continue

        # Exclude nurse / zero-therapist treatments
        try:
            from Sheduling.nurse_allocation import is_nurse_treatment
            if is_nurse_treatment(getattr(d_alloc, "therapy_code", None), getattr(d_alloc, "therapy_name", None)) is not None:
                continue
        except Exception:
            pass

        d_req = _core_therapist_requirements(d_alloc, default_total_if_missing=1)
        if int(d_req.get("total", 0) or 0) == 0:
            continue

        # Resolve assigned therapists on donor booking first so diagnostics know if it had >= 2 Seniors
        d_assigned = []
        d_bathing_codes = set()
        seen_d_codes = set()
        for asgn in d_bk.assignments.all():
            if getattr(asgn, "status", None) != "assigned":
                continue
            tc = getattr(getattr(asgn, "therapist", None), "therapist_code", None)
            if not tc or tc in seen_d_codes:
                continue
            tm = tm_by_code.get(tc)
            if not tm:
                tm = TherapistMaster.objects.filter(therapist_code=tc).select_related("therapist_grade").first()
            if not tm:
                continue
            seen_d_codes.add(tc)
            d_assigned.append(tm)
            if tb_bath_map.get((d_alloc.id, d_bk.timeslot_id, tc), False):
                d_bathing_codes.add(tc)

        d_seniors = [t for t in d_assigned if is_senior_therapist(t)]
        if len(d_seniors) < 2:
            continue

        d_pat = getattr(d_alloc, "patient", None)
        d_desired_gender = resolve_desired_gender(
            getattr(d_pat, "pat_sex", None) if d_pat else None,
            getattr(d_pat, "pat_age", None) if d_pat else None,
        )

        # Exclude VIP & Preferred Therapist bookings (Client Rule #4)
        excluded, excl_reason = is_donor_booking_excluded(d_bk, d_alloc)
        if excluded:
            reason_kind = "vip" if "vip" in (excl_reason or "").lower() else "preferred"
            excluded_multi_senior_donors.append(
                {
                    "slot_id": d_bk.timeslot_id,
                    "reason_kind": reason_kind,
                    "desired_gender": d_desired_gender,
                }
            )
            continue

        _, d_unpreferred = _get_patient_preferences_readonly(d_pat)
        d_needs_bath = therapy_needs_bath(d_alloc)
        d_req_bath = (
            getattr(d_bk, "bathing_therapists_count", 0)
            or getattr(d_alloc, "bathing_therapists_count", 0)
            or (1 if d_needs_bath else 0)
        )
        d_requires_senior_tag = is_treatment_requiring_senior_tag(getattr(d_alloc, "therapy_name", ""))

        # Precompute available lower-grade replacements at donor slot
        d_ctx = _get_avail_ctx(d_bk.timeslot, d_req)
        d_slot_booked = booked_codes_by_slot.get(d_bk.timeslot_id, set())
        d_lower_pool = []
        for cand in all_active_therapists:
            if not is_lower_grade_therapist(cand):
                continue
            if cand.therapist_code in seen_d_codes:
                continue
            if cand.therapist_code in d_unpreferred:
                continue
            if cand.therapist_code in d_slot_booked:
                continue
            if d_desired_gender and get_therapist_gender(cand) != d_desired_gender:
                continue
            if d_ctx.is_on_leave(cand) or d_ctx.is_shift_blocked(cand):
                continue
            c_sessions = daily_counts_by_id.get(cand.id, 0)
            if c_sessions >= MAX_DAILY_SESSIONS:
                continue
            d_lower_pool.append((cand, c_sessions))

        if not d_lower_pool:
            no_lower_multi_senior_donors.append(
                {
                    "slot_id": d_bk.timeslot_id,
                    "desired_gender": d_desired_gender,
                    "seniors": d_seniors,
                }
            )
            continue

        d_lower_pool.sort(
            key=lambda x: (
                1 if getattr(x[0], "is_helping_therapist", False) else 0,
                0 if (d_needs_bath and getattr(x[0], "is_bathing_therapist", False)) else 1,
                x[1],
                _grade_sort_rank(get_therapist_grade_name(x[0])),
                (x[0].therapist_name or "").lower(),
            )
        )

        eligible_donors.append(
            {
                "booking": d_bk,
                "allocation": d_alloc,
                "patient": d_pat,
                "req": d_req,
                "desired_gender": d_desired_gender,
                "assigned": d_assigned,
                "seniors": d_seniors,
                "bathing_codes": d_bathing_codes,
                "needs_bath": d_needs_bath,
                "req_bath": d_req_bath,
                "requires_senior_tag": d_requires_senior_tag,
                "lower_pool": d_lower_pool,
            }
        )

    required_grades_summary = {
        "super_senior": int(therapy_req.get("super_senior", 0) or 0),
        "senior": int(therapy_req.get("senior", 0) or 0),
        "junior": int(therapy_req.get("junior", 0) or 0),
        "trainee": int(therapy_req.get("trainee", 0) or 0),
        "total": req_total,
    }

    # Evaluate every candidate target slot
    result_slots = []
    slot_diagnostics = []
    for slot_obj in candidate_slots:
        is_reg = bool(reg_slot_id and slot_obj.id == reg_slot_id)
        st_12h = _format_slot_12h(slot_obj)

        ok_slot, room_cand, slot_err = _check_slot_and_room_for_target(
            allocation, booking, target_date, slot_obj, therapy_req, needs_room_flag
        )
        if not ok_slot:
            slot_diagnostics.append(
                {
                    "slot_id": slot_obj.id,
                    "slot_time": st_12h,
                    "is_registered_slot": is_reg,
                    "available": False,
                    "reason": slot_err or "Slot or treatment room unavailable.",
                }
            )
            continue

        t_ctx = _get_avail_ctx(slot_obj, therapy_req)
        slot_booked = booked_codes_by_slot.get(slot_obj.id, set())

        # Collect directly available therapists (both primary & helping, all grades)
        direct_available = []
        for cand in all_active_therapists:
            if cand.therapist_code in unpreferred_target:
                continue
            if cand.therapist_code in slot_booked:
                continue
            if desired_gender and get_therapist_gender(cand) != desired_gender:
                continue
            if t_ctx.is_on_leave(cand) or t_ctx.is_shift_blocked(cand):
                continue
            c_sessions = daily_counts_by_id.get(cand.id, 0)
            if c_sessions >= MAX_DAILY_SESSIONS:
                continue
            direct_available.append((cand, c_sessions))

        direct_available.sort(
            key=lambda x: (
                1 if getattr(x[0], "is_helping_therapist", False) else 0,
                0 if (needs_bath_flag and getattr(x[0], "is_bathing_therapist", False)) else 1,
                x[1],
                _grade_sort_rank(get_therapist_grade_name(x[0])),
                (x[0].therapist_name or "").lower(),
            )
        )

        available_grades_summary = _summarize_available_grades(direct_available)
        direct_seniors = [(t, cnt) for (t, cnt) in direct_available if is_senior_therapist(t)]
        all_direct_objs = [t for (t, _) in direct_available]

        # Check Direct Available-Grade feasibility (mandatory >= 1 Senior + any available grades)
        can_direct = False
        suggested_direct_codes = []
        valid_direct_seniors = []
        for s_obj, s_cnt in direct_seniors:
            team = _pick_best_valid_team(
                s_obj,
                all_direct_objs,
                req_total,
                target_date,
                needs_bath_flag=needs_bath_flag,
                req_bath_count=req_bath_count,
                requires_senior_tag=requires_senior_tag,
                senior_tag_count_cache=senior_tag_count_cache,
            )
            if team is not None:
                valid_direct_seniors.append((s_obj, s_cnt))
                if not can_direct:
                    can_direct = True
                    suggested_direct_codes = [x.therapist_code for x in team]

        direct_unavailable_reason = ""
        if not can_direct:
            if len(direct_seniors) == 0:
                direct_unavailable_reason = (
                    f"0 Senior / Super Senior therapists are free in {st_12h} "
                    f"({available_grades_summary['total']} lower-grade therapist(s) free). Use Senior Swap instead."
                )
            elif len(direct_available) < req_total:
                direct_unavailable_reason = (
                    f"Only {len(direct_available)} of {req_total} required therapist(s) are free in {st_12h}."
                )
            else:
                direct_unavailable_reason = (
                    f"Free Senior therapist(s) exist in {st_12h}, but bathing / Dhara senior-not-bathing rules cannot be met directly."
                )

        # Evaluate Senior Swap options for this slot AND collect precise diagnostics
        swap_options = []
        grouped_donors_map = {}  # donor_booking_id -> grouped donor dict
        diag_same_slot_donors_seen = 0
        diag_blocked_headcount = 0
        diag_blocked_bathing = 0
        diag_blocked_target_senior_ineligible = 0

        for donor in eligible_donors:
            d_bk = donor["booking"]
            d_alloc = donor["allocation"]
            d_pat = donor["patient"]
            is_same_slot = d_bk.timeslot_id == slot_obj.id
            if is_same_slot and (not desired_gender or donor.get("desired_gender") == desired_gender):
                diag_same_slot_donors_seen += 1

            for d_senior in donor["seniors"]:
                # Check if d_senior is eligible for the target failed therapy at `slot_obj`
                if d_senior.therapist_code in unpreferred_target:
                    if is_same_slot:
                        diag_blocked_target_senior_ineligible += 1
                    continue
                if desired_gender and get_therapist_gender(d_senior) != desired_gender:
                    continue
                if t_ctx.is_on_leave(d_senior) or t_ctx.is_shift_blocked(d_senior):
                    if is_same_slot:
                        diag_blocked_target_senior_ineligible += 1
                    continue

                s_daily = daily_counts_by_id.get(d_senior.id, 0)
                if is_same_slot:
                    if s_daily > MAX_DAILY_SESSIONS:
                        continue
                    swap_type = "same_slot"
                else:
                    # Cross-slot swap (daily limit relief): only meaningful if d_senior is NOT
                    # booked at `slot_obj` AND is currently blocked by reaching MAX_DAILY_SESSIONS.
                    if d_senior.therapist_code in slot_booked:
                        continue
                    if s_daily < MAX_DAILY_SESSIONS:
                        continue
                    if s_daily > MAX_DAILY_SESSIONS:
                        continue
                    swap_type = "daily_limit_relief"

                # Filter lower-grade replacements that keep donor booking valid AND allow target
                # booking to still assemble a valid team of size `req_total`.
                remaining_donor = [t for t in donor["assigned"] if t.id != d_senior.id]
                valid_replacements = []
                for repl_tm, repl_sessions in donor["lower_pool"]:
                    donor_new_team = remaining_donor + [repl_tm]
                    d_ok, _, _, _ = _validate_team_composition(
                        donor_new_team,
                        target_date,
                        needs_bath_flag=donor["needs_bath"],
                        req_bath_count=donor["req_bath"],
                        requires_senior_tag=donor["requires_senior_tag"],
                        mandatory_senior=True,
                        senior_tag_count_cache=senior_tag_count_cache,
                    )
                    if not d_ok:
                        diag_blocked_bathing += 1
                        continue

                    if is_same_slot:
                        target_other_pool = [t for t in all_direct_objs if t.id != d_senior.id and t.id != repl_tm.id]
                    else:
                        target_other_pool = [
                            t for t in all_direct_objs
                            if t.id != d_senior.id
                            and (t.id != repl_tm.id or (repl_sessions + 2 <= MAX_DAILY_SESSIONS))
                        ]

                    if len(target_other_pool) < max(0, req_total - 1):
                        diag_blocked_headcount += 1
                        continue

                    target_team = _pick_best_valid_team(
                        d_senior,
                        target_other_pool,
                        req_total,
                        target_date,
                        needs_bath_flag=needs_bath_flag,
                        req_bath_count=req_bath_count,
                        requires_senior_tag=requires_senior_tag,
                        senior_tag_count_cache=senior_tag_count_cache,
                    )
                    if target_team is None:
                        diag_blocked_bathing += 1
                        continue

                    valid_replacements.append((repl_tm, repl_sessions))

                if not valid_replacements:
                    continue

                donor_therapists_serialized = [
                    _serialize_therapist(
                        t,
                        daily_sessions=daily_counts_by_id.get(t.id, 0),
                        is_bathing=(t.therapist_code in donor["bathing_codes"]),
                    )
                    for t in donor["assigned"]
                ]
                senior_serialized = _serialize_therapist(
                    d_senior,
                    daily_sessions=s_daily,
                    is_bathing=(d_senior.therapist_code in donor["bathing_codes"]),
                )
                repls_serialized = [
                    _serialize_therapist(rt, daily_sessions=rc)
                    for (rt, rc) in valid_replacements
                ]

                swap_options.append(
                    {
                        "donor_booking_id": d_bk.id,
                        "donor_allocation_id": d_alloc.id,
                        "donor_patient_name": getattr(d_pat, "pat_name", "") or "Patient",
                        "donor_patient_reg_no": getattr(d_pat, "pat_reg_no", "") or "",
                        "donor_therapy_name": d_alloc.therapy_name or "",
                        "donor_slot_id": d_bk.timeslot_id,
                        "donor_slot_time": _format_slot_12h(d_bk.timeslot),
                        "donor_room_no": d_bk.room.room_no if d_bk.room else "—",
                        "donor_senior_count": len(donor["seniors"]),
                        "swap_type": swap_type,
                        "donor_current_therapists": donor_therapists_serialized,
                        "donor_senior": senior_serialized,
                        "eligible_lower_replacements": repls_serialized,
                    }
                )

                grp = grouped_donors_map.get(d_bk.id)
                if grp is None:
                    grp = {
                        "donor_booking_id": d_bk.id,
                        "donor_allocation_id": d_alloc.id,
                        "donor_patient_name": getattr(d_pat, "pat_name", "") or "Patient",
                        "donor_patient_reg_no": getattr(d_pat, "pat_reg_no", "") or "",
                        "donor_therapy_name": d_alloc.therapy_name or "",
                        "donor_slot_id": d_bk.timeslot_id,
                        "donor_slot_time": _format_slot_12h(d_bk.timeslot),
                        "donor_room_no": d_bk.room.room_no if d_bk.room else "—",
                        "donor_senior_count": len(donor["seniors"]),
                        "swap_type": swap_type,
                        "donor_current_therapists": donor_therapists_serialized,
                        "pullable_seniors": [],
                    }
                    grouped_donors_map[d_bk.id] = grp
                grp["pullable_seniors"].append(
                    {
                        "senior": senior_serialized,
                        "eligible_lower_replacements": repls_serialized,
                    }
                )

        # Prefer same-slot swaps over cross-slot swaps, then donor with most seniors
        swap_options.sort(
            key=lambda opt: (
                0 if opt["swap_type"] == "same_slot" else 1,
                -opt["donor_senior_count"],
                opt["donor_slot_time"],
                opt["donor_patient_name"].lower(),
            )
        )
        grouped_donor_treatments = sorted(
            grouped_donors_map.values(),
            key=lambda grp: (
                0 if grp["swap_type"] == "same_slot" else 1,
                -grp["donor_senior_count"],
                grp["donor_slot_time"],
                grp["donor_patient_name"].lower(),
            ),
        )

        can_swap = len(grouped_donor_treatments) > 0
        swap_unavailable_reason = ""
        if not can_swap:
            # Build a truthful, actionable explanation of WHY no Senior Swap is possible in this slot
            slot_excl_vip = sum(
                1 for e in excluded_multi_senior_donors
                if e["slot_id"] == slot_obj.id and e["reason_kind"] == "vip"
                and (not desired_gender or e["desired_gender"] == desired_gender)
            )
            slot_excl_pref = sum(
                1 for e in excluded_multi_senior_donors
                if e["slot_id"] == slot_obj.id and e["reason_kind"] == "preferred"
                and (not desired_gender or e["desired_gender"] == desired_gender)
            )
            slot_no_lower = sum(
                1 for e in no_lower_multi_senior_donors
                if e["slot_id"] == slot_obj.id
                and (not desired_gender or e["desired_gender"] == desired_gender)
            )

            if diag_blocked_headcount > 0:
                swap_unavailable_reason = (
                    f"Multi-Senior donor treatment(s) exist in {st_12h}, but this therapy requires {req_total} therapists "
                    f"(needs {req_total} free therapists in {st_12h}: 1 lower-grade for donor swap + {max(0, req_total - 1)} for failed therapy; "
                    f"only {len(direct_available)} free)."
                )
            elif slot_no_lower > 0:
                swap_unavailable_reason = (
                    f"{slot_no_lower} multi-Senior treatment(s) exist in {st_12h}, but 0 eligible lower-grade (Junior/Trainee) "
                    f"therapists are free to swap into them."
                )
            elif diag_blocked_bathing > 0:
                swap_unavailable_reason = (
                    f"Multi-Senior donor treatment(s) exist in {st_12h}, but bathing / Dhara senior-not-bathing rules prevent swapping."
                )
            elif diag_blocked_target_senior_ineligible > 0:
                swap_unavailable_reason = (
                    f"Multi-Senior donor treatment(s) exist in {st_12h}, but their Senior therapists are omitted/unpreferred or shift-blocked for this treatment."
                )
            elif slot_excl_vip > 0 or slot_excl_pref > 0:
                parts = []
                if slot_excl_vip > 0:
                    parts.append(f"{slot_excl_vip} VIP")
                if slot_excl_pref > 0:
                    parts.append(f"{slot_excl_pref} Preferred Therapist")
                swap_unavailable_reason = (
                    f"Only {' and '.join(parts)} multi-Senior booking(s) exist in {st_12h}, which are excluded from Senior Swap."
                )
            else:
                swap_unavailable_reason = (
                    f"No scheduled non-VIP, non-Preferred treatments with 2 or more Senior therapists are available to swap for {st_12h}."
                )

        if not can_direct and not can_swap:
            combined_reason = swap_unavailable_reason or direct_unavailable_reason or "No eligible Senior or swap option."
            slot_diagnostics.append(
                {
                    "slot_id": slot_obj.id,
                    "slot_time": st_12h,
                    "is_registered_slot": is_reg,
                    "available": False,
                    "room_no": getattr(room_cand, "room_no", None) if room_cand else "—",
                    "available_grades": available_grades_summary,
                    "reason": combined_reason,
                }
            )
            continue

        room_no = getattr(room_cand, "room_no", None) if room_cand else "—"
        reg_suffix = " (Registered Slot)" if is_reg else ""
        room_suffix = f" (Room: {room_no})" if needs_room_flag and room_no and room_no != "—" else ""

        donor_cnt = len(grouped_donor_treatments)
        sr_cnt = len(valid_direct_seniors)
        if can_direct and can_swap:
            sr_label = (
                f"Helping Senior ({available_grades_summary['helping_seniors']})"
                if available_grades_summary["primary_seniors"] == 0 and available_grades_summary["helping_seniors"] > 0
                else f"Free Senior ({sr_cnt})"
            )
            mode_tag = f"{sr_label} & Swap ({donor_cnt} donor{'s' if donor_cnt != 1 else ''})"
        elif can_direct:
            mode_tag = (
                f"Helping Senior ({available_grades_summary['helping_seniors']})"
                if available_grades_summary["primary_seniors"] == 0 and available_grades_summary["helping_seniors"] > 0
                else f"Free Senior ({sr_cnt})"
            )
        else:
            mode_tag = f"Senior Swap ({donor_cnt} donor treatment{'s' if donor_cnt != 1 else ''})"

        display = f"{st_12h}{reg_suffix}{room_suffix} — {mode_tag}"

        result_slots.append(
            {
                "slot_id": slot_obj.id,
                "slot_time": st_12h,
                "room_no": room_no or "—",
                "is_registered_slot": is_reg,
                "display": display,
                "can_direct_reschedule": can_direct,
                "can_swap_reschedule": can_swap,
                "direct_unavailable_reason": direct_unavailable_reason,
                "swap_unavailable_reason": swap_unavailable_reason,
                "available_grades": available_grades_summary,
                "direct_seniors": [
                    _serialize_therapist(s, daily_sessions=cnt)
                    for (s, cnt) in valid_direct_seniors
                ],
                "direct_available_therapists": [
                    _serialize_therapist(t, daily_sessions=cnt)
                    for (t, cnt) in direct_available
                ],
                "suggested_direct_codes": suggested_direct_codes,
                "grouped_donor_treatments": grouped_donor_treatments,
                "swap_options": swap_options,
            }
        )

    return {
        "applicable": True,
        "req_total": req_total,
        "req_bathing_count": req_bath_count,
        "required_grades": required_grades_summary,
        "needs_room": needs_room_flag,
        "needs_bath": needs_bath_flag,
        "desired_gender": desired_gender,
        "requires_senior_tag": requires_senior_tag,
        "has_any_option": len(result_slots) > 0,
        "slots": result_slots,
        "slot_diagnostics": slot_diagnostics,
    }


# ---------------------------------------------------------------------------
# Atomic Execution Service
# ---------------------------------------------------------------------------

def _ensure_patient_therapist_row(tm):
    from Patient.models import Therapist as PatientTherapist

    grade_name = get_therapist_grade_name(tm) or ""
    pt, _ = PatientTherapist.objects.get_or_create(
        therapist_code=tm.therapist_code,
        defaults={
            "therapist_name": tm.therapist_name or tm.therapist_code,
            "therapist_grade": grade_name,
            "is_bathing_therapist": bool(getattr(tm, "is_bathing_therapist", False)),
        },
    )
    return pt


def _snapshot_booking_therapists(booking, allocation):
    from masters.models import TherapistMaster
    from Patient.models import TherapistBooking

    if not booking or not getattr(booking, "pk", None):
        return []
    items = []
    for asgn in booking.assignments.filter(status="assigned").select_related("therapist"):
        tc = asgn.therapist.therapist_code
        tm = TherapistMaster.objects.filter(therapist_code=tc).select_related("therapist_grade").first()
        tb = TherapistBooking.objects.filter(
            visit=allocation,
            date=booking.date,
            time_slot=booking.timeslot,
            therapist__therapist_code=tc,
            status="BOOKED",
        ).first()
        items.append(
            {
                "code": tc,
                "name": tm.therapist_name if tm else (asgn.therapist.therapist_name or tc),
                "grade": get_therapist_grade_name(tm) if tm else getattr(asgn.therapist, "therapist_grade", ""),
                "is_bathing": bool(tb.is_bathing) if tb else False,
                "is_helping": bool(getattr(tm, "is_helping_therapist", False)) if tm else False,
            }
        )
    return items


def _log_helping_usage(patient_id, therapist, target_date, slot_obj, therapy_name, reason_text):
    if not getattr(therapist, "is_helping_therapist", False):
        return
    try:
        from Sheduling.models import HelpingTherapistAllocationLog

        HelpingTherapistAllocationLog.objects.create(
            patient_id=str(patient_id or ""),
            helping_therapist=therapist,
            date=target_date,
            time_slot=str(getattr(slot_obj, "slot_number", slot_obj) or ""),
            therapy_name=str(therapy_name or ""),
            reason_for_fallback=reason_text[:255],
            shortage_condition=reason_text,
            is_supporting_backup=True,
        )
    except Exception as exc:
        print(f"[WARN HelpingTherapistAllocationLog senior-swap]: {exc}")


def execute_available_grade_or_swap_reschedule(
    *,
    allocation,
    booking,
    target_date,
    target_slot_id: int,
    mode: str,
    selected_senior_code: str = "",
    selected_additional_codes=None,
    donor_booking_id=None,
    donor_senior_code: str = "",
    donor_replacement_code: str = "",
    reason: str = "",
    user=None,
):
    """
    Atomically execute either:
    - `mode == "direct_available_grades"`:
      Reschedule the failed booking at `target_slot_id` using 1 mandatory Senior Therapist
      plus `req_total - 1` therapists of any available grade (primary or helping).
    - `mode == "senior_swap"`:
      Swap `donor_senior_code` out of scheduled `donor_booking_id` (replacing with
      `donor_replacement_code` of lower grade), and reschedule the failed booking at
      `target_slot_id` using `donor_senior_code` plus `req_total - 1` therapists of any
      available grade (primary or helping).

    Returns `(success: bool, payload: dict, http_status: int)`.
    """
    from masters.models import SlotMaster, TherapistMaster, TherapyMaster, get_staying_room_display_number
    from Patient.models import TherapistBooking
    from Sheduling.models import (
        AuditLog,
        Booking,
        BookingAssignment,
        BookingItem,
        BookingRescheduleHistory,
        SchedulingAuditLog,
    )

    if mode not in ("direct_available_grades", "senior_swap"):
        return False, {"success": False, "error": f"Invalid reschedule mode: {mode}"}, 400

    if not target_slot_id:
        return False, {"success": False, "error": "target_slot_id is required."}, 400

    try:
        target_slot = SlotMaster.objects.get(id=int(target_slot_id))
    except (SlotMaster.DoesNotExist, ValueError, TypeError):
        return False, {"success": False, "error": "Selected time slot was not found."}, 404

    from allocation_engine.rules.upcoming_slot import (
        PAST_SLOT_ERROR_MESSAGE,
        is_slot_upcoming_for_reschedule,
    )
    if not is_slot_upcoming_for_reschedule(target_date, target_slot):
        return False, {"success": False, "error": PAST_SLOT_ERROR_MESSAGE}, 400

    patient = getattr(allocation, "patient", None)
    pat_reg_no = getattr(patient, "pat_reg_no", None) if patient else None
    patient_id = getattr(patient, "id", None) if patient else None
    if pat_reg_no and not _is_patient_active_compat(pat_reg_no):
        return False, {"success": False, "error": "Patient is inactive and cannot be rescheduled."}, 400

    therapy_req = _core_therapist_requirements(allocation, default_total_if_missing=1)
    req_total = int(therapy_req.get("total", 1) or 0)
    if req_total <= 0:
        return False, {"success": False, "error": "This therapy does not require therapists."}, 400

    needs_room_flag = therapy_needs_room(allocation)
    needs_bath_flag = therapy_needs_bath(allocation)
    req_bath_count = (
        getattr(booking, "bathing_therapists_count", 0)
        or getattr(allocation, "bathing_therapists_count", 0)
        or (1 if needs_bath_flag else 0)
    )
    requires_senior_tag = is_treatment_requiring_senior_tag(getattr(allocation, "therapy_name", ""))
    desired_gender = resolve_desired_gender(
        getattr(patient, "pat_sex", None) if patient else None,
        getattr(patient, "pat_age", None) if patient else None,
    )
    _, unpreferred_target = _get_patient_preferences_readonly(patient)

    additional_codes = [
        str(c).strip()
        for c in (selected_additional_codes or [])
        if str(c).strip()
    ]
    user_reason = (reason or "").strip()

    try:
        with transaction.atomic():
            # Re-fetch or create target Booking inside transaction
            if booking is None:
                booking = Booking.objects.create(
                    allocation=allocation,
                    date=target_date,
                    timeslot=target_slot,
                    room=None,
                    status="draft",
                    snapshot_therapy_name=(allocation.therapy_name or "")[:255],
                )
            else:
                booking = Booking.objects.select_for_update().select_related(
                    "allocation", "allocation__patient", "timeslot", "room"
                ).get(pk=booking.pk)

            target_before_slot = booking.timeslot
            target_before_room = booking.room
            target_before_therapists = _snapshot_booking_therapists(booking, allocation)

            # Validate target slot + room availability
            ok_slot, room_candidate, slot_err = _check_slot_and_room_for_target(
                allocation, booking, target_date, target_slot, therapy_req, needs_room_flag
            )
            if not ok_slot:
                raise _RescheduleValidationError(slot_err, 400)

            target_ctx = TherapistAvailabilityContext(target_date, target_slot, therapy_req)
            target_slot_booked_codes = _get_slot_assigned_codes(
                target_date,
                target_slot.id,
                exclude_booking_id=booking.pk,
                exclude_allocation_id=allocation.id,
            )

            donor_audit_summary = None
            senior_tm = None
            donor_bk = None
            donor_alloc = None
            donor_slot = None
            donor_repl_tm = None

            if mode == "senior_swap":
                if not donor_booking_id or not donor_senior_code or not donor_replacement_code:
                    raise _RescheduleValidationError(
                        "donor_booking_id, donor_senior_code, and donor_replacement_code are required for Senior Swap.",
                        400,
                    )

                donor_senior_code = str(donor_senior_code).strip()
                donor_replacement_code = str(donor_replacement_code).strip()
                if donor_senior_code == donor_replacement_code:
                    raise _RescheduleValidationError("Donor senior and replacement therapist cannot be the same.", 400)

                try:
                    donor_bk = (
                        Booking.objects.select_for_update()
                        .select_related("allocation", "allocation__patient", "timeslot", "room")
                        .get(pk=int(donor_booking_id))
                    )
                except (Booking.DoesNotExist, ValueError, TypeError):
                    raise _RescheduleValidationError("Selected donor booking was not found.", 404)

                if donor_bk.status != "scheduled" or donor_bk.date != target_date:
                    raise _RescheduleValidationError("Donor booking must be a scheduled treatment on the same date.", 400)
                if donor_bk.pk == booking.pk or donor_bk.allocation_id == allocation.id:
                    raise _RescheduleValidationError("Cannot swap from the same booking/allocation.", 400)

                donor_alloc = donor_bk.allocation
                donor_pat = getattr(donor_alloc, "patient", None) if donor_alloc else None
                donor_slot = donor_bk.timeslot
                if not donor_alloc or not donor_slot:
                    raise _RescheduleValidationError("Donor booking is missing allocation or timeslot.", 400)

                # Enforce VIP & Preferred Therapist exclusion (Client Rule #4)
                excluded, excl_reason = is_donor_booking_excluded(donor_bk, donor_alloc)
                if excluded:
                    raise _RescheduleValidationError(excl_reason, 400)

                # Fetch currently assigned therapists on donor booking
                donor_assigned_codes = list(
                    donor_bk.assignments.filter(status="assigned").values_list("therapist__therapist_code", flat=True)
                )
                donor_assigned_tms = list(
                    TherapistMaster.objects.filter(therapist_code__in=donor_assigned_codes).select_related("therapist_grade")
                )
                donor_tm_map = {t.therapist_code: t for t in donor_assigned_tms}

                if donor_senior_code not in donor_tm_map:
                    raise _RescheduleValidationError(f"Therapist {donor_senior_code} is not currently assigned to the donor booking.", 400)

                senior_tm = donor_tm_map[donor_senior_code]
                if not is_senior_therapist(senior_tm):
                    raise _RescheduleValidationError(f"Selected donor therapist {senior_tm.therapist_name} is not a Senior/Super Senior therapist.", 400)

                donor_seniors = [t for t in donor_assigned_tms if is_senior_therapist(t)]
                if len(donor_seniors) < 2:
                    raise _RescheduleValidationError("Donor treatment must have more than one Senior Therapist assigned to allow a swap.", 400)

                # Fetch & validate lower-grade replacement therapist for donor
                donor_repl_tm = (
                    TherapistMaster.objects.filter(therapist_code=donor_replacement_code, is_active=True)
                    .select_related("therapist_grade")
                    .first()
                )
                if not donor_repl_tm:
                    raise _RescheduleValidationError(f"Replacement therapist {donor_replacement_code} not found or inactive.", 404)
                if not is_lower_grade_therapist(donor_repl_tm):
                    raise _RescheduleValidationError(f"Donor replacement therapist {donor_repl_tm.therapist_name} must be a lower-grade (non-Senior) therapist.", 400)
                if donor_replacement_code in donor_tm_map:
                    raise _RescheduleValidationError(f"Therapist {donor_repl_tm.therapist_name} is already assigned to the donor booking.", 400)

                donor_req = _core_therapist_requirements(donor_alloc, default_total_if_missing=1)
                donor_ctx = TherapistAvailabilityContext(target_date, donor_slot, donor_req)
                donor_desired_gender = resolve_desired_gender(
                    getattr(donor_pat, "pat_sex", None) if donor_pat else None,
                    getattr(donor_pat, "pat_age", None) if donor_pat else None,
                )
                _, donor_unpreferred = _get_patient_preferences_readonly(donor_pat)

                if donor_replacement_code in donor_unpreferred:
                    raise _RescheduleValidationError(f"Therapist {donor_repl_tm.therapist_name} is unpreferred for the donor patient.", 400)
                if donor_desired_gender and get_therapist_gender(donor_repl_tm) != donor_desired_gender:
                    raise _RescheduleValidationError(f"Therapist {donor_repl_tm.therapist_name} does not match donor patient's required gender ({donor_desired_gender}).", 400)
                if donor_ctx.is_on_leave(donor_repl_tm):
                    raise _RescheduleValidationError(f"Therapist {donor_repl_tm.therapist_name} is on leave, deputed, omitted for donor treatment, or not active on-call.", 400)
                if donor_ctx.is_shift_blocked(donor_repl_tm):
                    raise _RescheduleValidationError(f"Therapist {donor_repl_tm.therapist_name} is shift-blocked for the donor slot.", 400)

                donor_slot_booked = _get_slot_assigned_codes(
                    target_date, donor_slot.id, exclude_booking_id=donor_bk.pk, exclude_allocation_id=donor_alloc.id
                )
                if donor_replacement_code in donor_slot_booked:
                    raise _RescheduleValidationError(f"Therapist {donor_repl_tm.therapist_name} is already booked in the donor slot.", 400)

                repl_daily_sessions = TherapistBooking.objects.filter(
                    therapist=donor_repl_tm, date=target_date, status="BOOKED"
                ).count()
                if repl_daily_sessions >= MAX_DAILY_SESSIONS:
                    raise _RescheduleValidationError(f"Therapist {donor_repl_tm.therapist_name} has reached the daily limit ({MAX_DAILY_SESSIONS} sessions).", 400)

                # Validate donor team composition after swap (keeps >= 1 Senior, valid bathing & senior-tag)
                donor_needs_bath = therapy_needs_bath(donor_alloc)
                donor_req_bath = (
                    getattr(donor_bk, "bathing_therapists_count", 0)
                    or getattr(donor_alloc, "bathing_therapists_count", 0)
                    or (1 if donor_needs_bath else 0)
                )
                donor_requires_senior_tag = is_treatment_requiring_senior_tag(getattr(donor_alloc, "therapy_name", ""))
                donor_new_team = [t for t in donor_assigned_tms if t.therapist_code != donor_senior_code] + [donor_repl_tm]
                d_ok, donor_new_bath_set, _, d_team_err = _validate_team_composition(
                    donor_new_team,
                    target_date,
                    needs_bath_flag=donor_needs_bath,
                    req_bath_count=donor_req_bath,
                    requires_senior_tag=donor_requires_senior_tag,
                    mandatory_senior=True,
                )
                if not d_ok:
                    raise _RescheduleValidationError(f"Donor treatment constraint failed: {d_team_err}", 400)

                # Validate pulled senior eligibility for target failed booking at `target_slot`
                is_same_slot = donor_slot.id == target_slot.id
                if donor_senior_code in unpreferred_target:
                    raise _RescheduleValidationError(f"Senior therapist {senior_tm.therapist_name} is unpreferred for the target patient.", 400)
                if desired_gender and get_therapist_gender(senior_tm) != desired_gender:
                    raise _RescheduleValidationError(f"Senior therapist {senior_tm.therapist_name} does not match target patient's required gender ({desired_gender}).", 400)
                if target_ctx.is_on_leave(senior_tm):
                    raise _RescheduleValidationError(f"Senior therapist {senior_tm.therapist_name} is unavailable/omitted for the target therapy at this slot.", 400)
                if target_ctx.is_shift_blocked(senior_tm):
                    raise _RescheduleValidationError(f"Senior therapist {senior_tm.therapist_name} is shift-blocked for the target slot.", 400)
                if not is_same_slot and donor_senior_code in target_slot_booked_codes:
                    raise _RescheduleValidationError(f"Senior therapist {senior_tm.therapist_name} is already booked in the target slot.", 400)

                senior_daily_before = TherapistBooking.objects.filter(
                    therapist=senior_tm, date=target_date, status="BOOKED"
                ).exclude(visit_id=allocation.id).count()
                if senior_daily_before - 1 >= MAX_DAILY_SESSIONS:
                    raise _RescheduleValidationError(f"Senior therapist {senior_tm.therapist_name} would exceed the daily session limit ({MAX_DAILY_SESSIONS}).", 400)

                # --- Execute Donor Swap (remove senior FIRST to free unique constraints) ---
                donor_before_therapists = _snapshot_booking_therapists(donor_bk, donor_alloc)
                donor_old_bath_codes = {
                    t["code"] for t in donor_before_therapists if t.get("is_bathing")
                }

                # Preserve existing donor bathing assignments if still valid & senior wasn't bathing
                if donor_needs_bath and donor_old_bath_codes and donor_senior_code not in donor_old_bath_codes:
                    donor_final_bath_codes = set(donor_old_bath_codes)
                else:
                    donor_final_bath_codes = {t.therapist_code for t in donor_new_bath_set}

                # 1a. Remove senior from donor BookingAssignment & TherapistBooking
                donor_bk.assignments.filter(therapist__therapist_code=donor_senior_code).delete()
                TherapistBooking.objects.filter(
                    therapist=senior_tm,
                    date=target_date,
                    time_slot=donor_slot,
                ).filter(Q(visit=donor_alloc) | Q(visit__isnull=True)).delete()

                # 1b. Add lower-grade replacement to donor BookingAssignment & TherapistBooking
                repl_pt = _ensure_patient_therapist_row(donor_repl_tm)
                BookingAssignment.objects.filter(
                    therapist=repl_pt,
                    booking_date=target_date,
                    booking_timeslot=donor_slot,
                ).delete()
                BookingAssignment.objects.create(
                    booking=donor_bk,
                    therapist=repl_pt,
                    booking_date=target_date,
                    booking_timeslot=donor_slot,
                    role=get_therapist_grade_name(donor_repl_tm) or "",
                    assigned_for="booking",
                    status="assigned",
                )

                donor_pat_id_val = getattr(donor_pat, "id", None)
                repl_is_bath = donor_replacement_code in donor_final_bath_codes

                tb_repl, created_repl = create_therapist_booking_safe(
                    donor_repl_tm,
                    target_date,
                    donor_slot,
                    donor_alloc.therapy_name or "",
                    donor_pat_id_val,
                    donor_alloc,
                    is_bathing=repl_is_bath,
                    use_atomic=False,
                    resolve_therapy_fk=True,
                    refresh=True,
                )
                if tb_repl is None or not created_repl:
                    raise _RescheduleValidationError(
                        f"Could not book replacement therapist {donor_repl_tm.therapist_name} into donor booking.",
                        400,
                    )

                # Synchronize is_bathing flags across donor booking
                for asgn in donor_bk.assignments.filter(status="assigned").select_related("therapist"):
                    tc = asgn.therapist.therapist_code
                    TherapistBooking.objects.filter(
                        visit=donor_alloc,
                        date=target_date,
                        time_slot=donor_slot,
                        therapist__therapist_code=tc,
                        status="BOOKED",
                    ).update(is_bathing=(tc in donor_final_bath_codes))

                d_sat, d_req_c, d_act_c = get_booking_therapist_satisfaction(donor_bk)
                if not d_sat:
                    raise _RescheduleValidationError(
                        f"Donor booking therapist assignment incomplete after swap ({d_act_c}/{d_req_c}).",
                        400,
                    )

                _log_helping_usage(
                    getattr(donor_pat, "pat_reg_no", None) or donor_pat_id_val,
                    donor_repl_tm,
                    target_date,
                    donor_slot,
                    donor_alloc.therapy_name,
                    f"Senior Therapist swap replacement on donor booking #{donor_bk.pk} to free Senior {senior_tm.therapist_code}",
                )

                donor_after_therapists = _snapshot_booking_therapists(donor_bk, donor_alloc)
                donor_swap_reason = (
                    f"Senior Therapist Swap for Failed Therapy ({getattr(patient, 'pat_name', '')} - {allocation.therapy_name}): "
                    f"Swapped {senior_tm.therapist_name} ({get_therapist_grade_name(senior_tm)}) "
                    f"with {donor_repl_tm.therapist_name} ({get_therapist_grade_name(donor_repl_tm)})"
                )
                if user_reason:
                    donor_swap_reason += f" | Note: {user_reason}"

                donor_audit_summary = {
                    "donor_booking": donor_bk,
                    "donor_allocation": donor_alloc,
                    "donor_patient": donor_pat,
                    "before_therapists": donor_before_therapists,
                    "after_therapists": donor_after_therapists,
                    "replaced_tm": senior_tm,
                    "replaced_was_bathing": donor_senior_code in donor_old_bath_codes,
                    "replacement_tm": donor_repl_tm,
                    "replacement_is_bathing": repl_is_bath,
                    "reason": donor_swap_reason,
                }

                # Refresh target slot booked codes after donor swap
                target_slot_booked_codes = _get_slot_assigned_codes(
                    target_date,
                    target_slot.id,
                    exclude_booking_id=booking.pk,
                    exclude_allocation_id=allocation.id,
                )
                target_ctx.refresh_bookings()

            else:
                # mode == "direct_available_grades"
                selected_senior_code = str(selected_senior_code or "").strip()
                if not selected_senior_code:
                    raise _RescheduleValidationError("Please select a mandatory Senior or Super Senior therapist.", 400)

                senior_tm = (
                    TherapistMaster.objects.filter(therapist_code=selected_senior_code, is_active=True)
                    .select_related("therapist_grade")
                    .first()
                )
                if not senior_tm:
                    raise _RescheduleValidationError(f"Senior therapist {selected_senior_code} not found or inactive.", 404)
                if not is_senior_therapist(senior_tm):
                    raise _RescheduleValidationError(f"{senior_tm.therapist_name} is not a Senior or Super Senior therapist. At least one Senior Therapist is mandatory.", 400)

                # Validate direct senior availability at target_slot
                if selected_senior_code in unpreferred_target:
                    raise _RescheduleValidationError(f"{senior_tm.therapist_name} is unpreferred for this patient.", 400)
                if desired_gender and get_therapist_gender(senior_tm) != desired_gender:
                    raise _RescheduleValidationError(f"{senior_tm.therapist_name} does not match required gender ({desired_gender}).", 400)
                if target_ctx.is_on_leave(senior_tm) or target_ctx.is_shift_blocked(senior_tm):
                    raise _RescheduleValidationError(f"{senior_tm.therapist_name} is unavailable in the selected slot.", 400)
                if selected_senior_code in target_slot_booked_codes:
                    raise _RescheduleValidationError(f"{senior_tm.therapist_name} is already booked in the selected slot.", 400)
                s_cnt = TherapistBooking.objects.filter(
                    therapist=senior_tm, date=target_date, status="BOOKED"
                ).exclude(visit_id=allocation.id).count()
                if s_cnt >= MAX_DAILY_SESSIONS:
                    raise _RescheduleValidationError(f"{senior_tm.therapist_name} has reached the daily session limit ({MAX_DAILY_SESSIONS}).", 400)

            # --- Assemble & validate remaining (req_total - 1) therapists for target booking ---
            needed_additional = max(0, req_total - 1)
            # Filter out senior_tm if frontend accidentally included them in additional_codes
            additional_codes = [c for c in additional_codes if c != senior_tm.therapist_code]
            # Deduplicate preserving order
            dedup_add_codes = []
            seen_add = {senior_tm.therapist_code}
            for c in additional_codes:
                if c not in seen_add:
                    seen_add.add(c)
                    dedup_add_codes.append(c)

            additional_tms = []
            if needed_additional > 0:
                if dedup_add_codes:
                    if len(dedup_add_codes) != needed_additional:
                        raise _RescheduleValidationError(
                            f"Please select exactly {needed_additional} additional therapist(s) (total required: {req_total}).",
                            400,
                        )
                    for code in dedup_add_codes:
                        cand = (
                            TherapistMaster.objects.filter(therapist_code=code, is_active=True)
                            .select_related("therapist_grade")
                            .first()
                        )
                        if not cand:
                            raise _RescheduleValidationError(f"Therapist {code} not found or inactive.", 404)
                        if code in unpreferred_target:
                            raise _RescheduleValidationError(f"Therapist {cand.therapist_name} is unpreferred for this patient.", 400)
                        if desired_gender and get_therapist_gender(cand) != desired_gender:
                            raise _RescheduleValidationError(f"Therapist {cand.therapist_name} does not match required gender ({desired_gender}).", 400)
                        if target_ctx.is_on_leave(cand) or target_ctx.is_shift_blocked(cand):
                            raise _RescheduleValidationError(f"Therapist {cand.therapist_name} is unavailable in the selected slot.", 400)
                        if code in target_slot_booked_codes:
                            raise _RescheduleValidationError(f"Therapist {cand.therapist_name} is already booked in the selected slot.", 400)
                        cand_daily = TherapistBooking.objects.filter(
                            therapist=cand, date=target_date, status="BOOKED"
                        ).exclude(visit_id=allocation.id).count()
                        if cand_daily >= MAX_DAILY_SESSIONS:
                            raise _RescheduleValidationError(f"Therapist {cand.therapist_name} has reached the daily session limit ({MAX_DAILY_SESSIONS}).", 400)
                        additional_tms.append(cand)
                else:
                    # Auto-select remaining available therapists (any grade, primary or helping)
                    all_cands = list(
                        TherapistMaster.objects.filter(is_active=True)
                        .exclude(pk=senior_tm.pk)
                        .select_related("therapist_grade")
                    )
                    avail_pool = []
                    for cand in all_cands:
                        if cand.therapist_code in unpreferred_target or cand.therapist_code in target_slot_booked_codes:
                            continue
                        if desired_gender and get_therapist_gender(cand) != desired_gender:
                            continue
                        if target_ctx.is_on_leave(cand) or target_ctx.is_shift_blocked(cand):
                            continue
                        cand_daily = TherapistBooking.objects.filter(
                            therapist=cand, date=target_date, status="BOOKED"
                        ).exclude(visit_id=allocation.id).count()
                        if cand_daily >= MAX_DAILY_SESSIONS:
                            continue
                        avail_pool.append((cand, cand_daily))

                    avail_pool.sort(
                        key=lambda x: (
                            1 if getattr(x[0], "is_helping_therapist", False) else 0,
                            0 if (needs_bath_flag and getattr(x[0], "is_bathing_therapist", False)) else 1,
                            x[1],
                            _grade_sort_rank(get_therapist_grade_name(x[0])),
                            (x[0].therapist_name or "").lower(),
                        )
                    )
                    picked_team = _pick_best_valid_team(
                        senior_tm,
                        [x[0] for x in avail_pool],
                        req_total,
                        target_date,
                        needs_bath_flag=needs_bath_flag,
                        req_bath_count=req_bath_count,
                        requires_senior_tag=requires_senior_tag,
                    )
                    if picked_team is None:
                        raise _RescheduleValidationError(f"Insufficient available therapists to fill remaining {needed_additional} position(s) in this slot.", 400)
                    additional_tms = [t for t in picked_team if t.id != senior_tm.id]

            final_target_team = [senior_tm] + additional_tms
            if len(final_target_team) != req_total:
                raise _RescheduleValidationError(f"Expected {req_total} therapist(s), got {len(final_target_team)}.", 400)

            t_ok, target_bath_set, _, t_team_err = _validate_team_composition(
                final_target_team,
                target_date,
                needs_bath_flag=needs_bath_flag,
                req_bath_count=req_bath_count,
                requires_senior_tag=requires_senior_tag,
                mandatory_senior=True,
            )
            if not t_ok:
                raise _RescheduleValidationError(t_team_err, 400)

            # --- Clear stale resources on target failed booking ---
            safe_cancel_patient_bookings(
                allocation,
                booking_ids=[booking.pk],
                dates=[target_date],
            )
            BookingAssignment.objects.filter(booking=booking).delete()

            # --- Persist target RoomBooking ---
            if needs_room_flag and room_candidate:
                rb_obj, rb_created = create_room_booking_safe(
                    room_candidate,
                    target_date,
                    target_slot,
                    allocation.therapy_name or "",
                    patient_id,
                    booking,
                    therapy_allocation=allocation,
                    use_atomic=False,
                    refresh=True,
                )
                if not rb_created and getattr(rb_obj, "visit_id", None) != booking.pk:
                    raise RuntimeError("Selected treatment room is no longer available in this slot.")

            # Save target booking slot & room before creating BookingAssignments
            booking.timeslot = target_slot
            booking.room = room_candidate if needs_room_flag else None
            booking.save(update_fields=["timeslot", "room", "updated_at"])

            # --- Persist target TherapistBookings & BookingAssignments ---
            target_bath_ids = {t.id for t in target_bath_set}
            for th in final_target_team:
                is_bath_th = th.id in target_bath_ids
                tb_obj, tb_created = create_therapist_booking_safe(
                    th,
                    target_date,
                    target_slot,
                    allocation.therapy_name or "",
                    patient_id,
                    allocation,
                    is_bathing=is_bath_th,
                    use_atomic=False,
                    resolve_therapy_fk=True,
                    refresh=True,
                )
                if tb_obj is None or not tb_created:
                    raise RuntimeError(
                        f"Could not book therapist {th.therapist_name} ({th.therapist_code}) in target slot."
                    )

                pt = _ensure_patient_therapist_row(th)
                BookingAssignment.objects.filter(
                    therapist=pt,
                    booking_date=target_date,
                    booking_timeslot=target_slot,
                ).delete()
                BookingAssignment.objects.create(
                    booking=booking,
                    therapist=pt,
                    booking_date=target_date,
                    booking_timeslot=target_slot,
                    role=get_therapist_grade_name(th) or "",
                    assigned_for="booking",
                    status="assigned",
                )

                _log_helping_usage(
                    pat_reg_no or patient_id,
                    th,
                    target_date,
                    target_slot,
                    allocation.therapy_name,
                    f"Available-grade reschedule ({mode}) for allocation #{allocation.id}",
                )

            # Finalize target booking satisfaction check
            t_sat, t_req_c, t_act_c = get_booking_therapist_satisfaction(booking)
            if not t_sat:
                raise RuntimeError(f"Target booking incomplete after reschedule ({t_act_c}/{t_req_c}).")

            booking.status = "scheduled"
            booking.failure_reason = ""
            booking.save(update_fields=["status", "failure_reason", "updated_at"])
            BookingItem.objects.filter(booking=booking).exclude(status="cancelled").update(status="scheduled")

            allocation.status = "allocated"
            allocation.save(update_fields=["status"])

            # --- Record Audit Trails (inside atomic block so audit stays consistent) ---
            target_after_therapists = _snapshot_booking_therapists(booking, allocation)
            actor = user if (user and getattr(user, "is_authenticated", False)) else None
            actor_name = (actor.get_full_name() or actor.username) if actor else "System"

            if mode == "senior_swap":
                target_reason = (
                    f"Rescheduled via Senior Therapist Swap (pulled {senior_tm.therapist_name} from "
                    f"{getattr(donor_audit_summary['donor_patient'], 'pat_name', 'Donor')} - {donor_alloc.therapy_name} "
                    f"at {_format_slot_12h(donor_slot)}, swapped with {donor_repl_tm.therapist_name})"
                )
            else:
                target_reason = (
                    f"Rescheduled with available grades (mandatory Senior: {senior_tm.therapist_name})"
                )
            if user_reason:
                target_reason += f" | Note: {user_reason}"

            BookingRescheduleHistory.objects.create(
                booking=booking,
                allocation=allocation,
                before_date=target_date,
                before_slot=target_before_slot,
                before_room=target_before_room,
                before_therapists=target_before_therapists,
                after_date=booking.date,
                after_slot=booking.timeslot,
                after_room=booking.room,
                after_therapists=target_after_therapists,
                rescheduled_by=actor,
                reason=target_reason,
            )

            SchedulingAuditLog.objects.create(
                booking=booking,
                allocation=allocation,
                change_type="reschedule",
                patient_name=getattr(patient, "pat_name", "") if patient else "",
                patient_reg_no=pat_reg_no or "",
                patient_room_no=get_staying_room_display_number(patient.pat_room_no) if (patient and patient.pat_room_no) else "",
                therapy_name=allocation.therapy_name or "",
                therapy_code=allocation.therapy_code or "",
                schedule_date=booking.date,
                time_slot_label=_format_slot_12h(booking.timeslot),
                room_number=booking.room.room_no if booking.room else "—",
                before_state={
                    "therapists": target_before_therapists,
                    "slot": str(target_before_slot),
                    "room": target_before_room.room_no if target_before_room else "—",
                },
                after_state={
                    "therapists": target_after_therapists,
                    "slot": str(booking.timeslot),
                    "room": booking.room.room_no if booking.room else "—",
                    "mode": mode,
                },
                reason=target_reason,
                changed_by=actor,
                changed_by_name=actor_name,
            )

            AuditLog.objects.create(
                user=actor,
                action="senior_swap_reschedule" if mode == "senior_swap" else "available_grade_reschedule",
                obj_type="TherapyAllocation",
                obj_id=str(allocation.id),
                data={
                    "mode": mode,
                    "booking_id": booking.id,
                    "date": target_date.isoformat(),
                    "slot": _format_slot_12h(booking.timeslot),
                    "room": booking.room.room_no if booking.room else "—",
                    "therapists": target_after_therapists,
                    "donor_booking_id": donor_bk.id if donor_bk else None,
                    "reason": target_reason,
                },
            )

            # Audit trail for donor booking when swap happened
            if donor_audit_summary:
                d_bk_obj = donor_audit_summary["donor_booking"]
                d_alloc_obj = donor_audit_summary["donor_allocation"]
                d_pat_obj = donor_audit_summary["donor_patient"]
                rep_tm = donor_audit_summary["replaced_tm"]
                new_tm = donor_audit_summary["replacement_tm"]
                d_reason = donor_audit_summary["reason"]

                BookingRescheduleHistory.objects.create(
                    booking=d_bk_obj,
                    allocation=d_alloc_obj,
                    before_date=d_bk_obj.date,
                    before_slot=d_bk_obj.timeslot,
                    before_room=d_bk_obj.room,
                    before_therapists=donor_audit_summary["before_therapists"],
                    after_date=d_bk_obj.date,
                    after_slot=d_bk_obj.timeslot,
                    after_room=d_bk_obj.room,
                    after_therapists=donor_audit_summary["after_therapists"],
                    rescheduled_by=actor,
                    reason=d_reason,
                )

                SchedulingAuditLog.objects.create(
                    booking=d_bk_obj,
                    allocation=d_alloc_obj,
                    change_type="reschedule",
                    patient_name=getattr(d_pat_obj, "pat_name", "") if d_pat_obj else "",
                    patient_reg_no=getattr(d_pat_obj, "pat_reg_no", "") if d_pat_obj else "",
                    patient_room_no=get_staying_room_display_number(d_pat_obj.pat_room_no) if (d_pat_obj and d_pat_obj.pat_room_no) else "",
                    therapy_name=d_alloc_obj.therapy_name or "",
                    therapy_code=d_alloc_obj.therapy_code or "",
                    schedule_date=d_bk_obj.date,
                    time_slot_label=_format_slot_12h(d_bk_obj.timeslot),
                    room_number=d_bk_obj.room.room_no if d_bk_obj.room else "—",
                    replaced_therapist_code=rep_tm.therapist_code,
                    replaced_therapist_name=rep_tm.therapist_name or rep_tm.therapist_code,
                    replaced_therapist_grade=get_therapist_grade_name(rep_tm),
                    replaced_therapist_was_bathing=donor_audit_summary["replaced_was_bathing"],
                    replacement_therapist_code=new_tm.therapist_code,
                    replacement_therapist_name=new_tm.therapist_name or new_tm.therapist_code,
                    replacement_therapist_grade=get_therapist_grade_name(new_tm),
                    replacement_therapist_is_bathing=donor_audit_summary["replacement_is_bathing"],
                    before_state={
                        "therapists": donor_audit_summary["before_therapists"],
                        "slot": str(d_bk_obj.timeslot),
                        "room": d_bk_obj.room.room_no if d_bk_obj.room else "—",
                    },
                    after_state={
                        "therapists": donor_audit_summary["after_therapists"],
                        "slot": str(d_bk_obj.timeslot),
                        "room": d_bk_obj.room.room_no if d_bk_obj.room else "—",
                        "swapped_for_allocation_id": allocation.id,
                    },
                    reason=d_reason,
                    changed_by=actor,
                    changed_by_name=actor_name,
                )

                AuditLog.objects.create(
                    user=actor,
                    action="senior_swap_donor_replacement",
                    obj_type="TherapyAllocation",
                    obj_id=str(d_alloc_obj.id),
                    data={
                        "donor_booking_id": d_bk_obj.id,
                        "target_allocation_id": allocation.id,
                        "replaced_therapist": rep_tm.therapist_code,
                        "replacement_therapist": new_tm.therapist_code,
                        "date": target_date.isoformat(),
                        "slot": _format_slot_12h(d_bk_obj.timeslot),
                        "reason": d_reason,
                    },
                )

            task_entry = {
                "booking_id": booking.id,
                "allocation_id": allocation.id,
                "date": target_date.isoformat(),
                "therapy_name": allocation.therapy_name,
                "slot": target_slot.slot_time.strftime("%H:%M") if target_slot.slot_time else None,
                "status": "BOOKED",
                "reason": None,
                "room_no": booking.room.room_no if booking.room else None,
                "therapists": target_after_therapists,
                "mode": mode,
            }

            msg = (
                f"Therapy rescheduled via Senior Swap ({senior_tm.therapist_name} swapped with {donor_repl_tm.therapist_name})."
                if mode == "senior_swap"
                else f"Therapy rescheduled with available grades (Senior: {senior_tm.therapist_name})."
            )
            response_payload = {
                "success": True,
                "message": msg,
                "mode": mode,
                "tasks": [task_entry],
                "failed_tasks": [],
                "assigned_therapists": target_after_therapists,
            }
            if donor_audit_summary:
                response_payload["donor_swap"] = {
                    "donor_booking_id": donor_bk.id,
                    "donor_patient_name": getattr(donor_audit_summary["donor_patient"], "pat_name", ""),
                    "donor_therapy_name": donor_alloc.therapy_name,
                    "donor_slot_time": _format_slot_12h(donor_bk.timeslot),
                    "pulled_senior": {
                        "code": senior_tm.therapist_code,
                        "name": senior_tm.therapist_name,
                        "grade": get_therapist_grade_name(senior_tm),
                    },
                    "replacement_lower": {
                        "code": donor_repl_tm.therapist_code,
                        "name": donor_repl_tm.therapist_name,
                        "grade": get_therapist_grade_name(donor_repl_tm),
                    },
                    "donor_after_therapists": donor_audit_summary["after_therapists"],
                }

            return True, response_payload, 200

    except _RescheduleValidationError as ve:
        return False, {"success": False, "error": ve.message}, ve.status_code
    except RuntimeError as rte:
        return False, {"success": False, "error": str(rte)}, 400
    except Exception as exc:
        import traceback
        traceback.print_exc()
        return False, {"success": False, "error": f"Error during reschedule: {str(exc)}"}, 500
