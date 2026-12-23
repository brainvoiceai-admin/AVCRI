"""
Preferred Therapist Service for VIP and Repeated Patients.

Business Rules:
1. Doctor Monthly Quota: A doctor can only mark/allow up to 5 patients per calendar month
   to have preferred therapists assigned.
2. Scheduling Team Roster: For allowed patients only, scheduling team can configure
   up to 7 preferred therapists.
3. Bathing Roles: Exactly 1 Primary Bathing Therapist and 1 Secondary Bathing Therapist
   must be designated from within the 7 therapists (Primary != Secondary).
4. Week Off Visibility: Week offs are shown during therapist selection to ensure complementary
   coverage (when Primary is off, Secondary is available).
5. Strict Scheduling Constraint: Once configured, ONLY the therapists from the 7 pool can be
   scheduled for ANY treatment for this patient. Never schedule outside therapists.
6. Treatment Requirements: If treatment requires N therapists (e.g. 5), pick N from the 7.
   Always ensure bathing therapist is accounted for.
7. Bathing Substitution: When Primary Bathing Therapist is not available (on leave/off/booked),
   mark Secondary Bathing Therapist as the bathing therapist.
8. Continuity & Replacement: If yesterday N therapists were scheduled (e.g. 5) and today some are
   available (e.g. 4) while 1 is off, retain the available ones (continuity) and replace the missing
   one(s) strictly from the remaining members of the 7 pool!
"""
from datetime import date
from django.utils import timezone
from django.db import transaction
from django.core.exceptions import ValidationError

from masters.models import (
    TherapistMaster, TherapistLeaveMaster, EmergencyLeave,
    get_doctor_monthly_quota, get_max_preferred_therapists
)
from Patient.models import Repeated_Visitors, TherapistBooking
from .models import DoctorPatientPreferenceAllowance, PatientPreferredTherapistRoster, PatientSnapshot


def normalize_patient_reg_no(patient_id_or_obj):
    """
    Extract a normalized string registration number from a patient object,
    snapshot, or ID string.
    """
    if not patient_id_or_obj:
        return ""
    if hasattr(patient_id_or_obj, 'pat_reg_no'):
        return str(patient_id_or_obj.pat_reg_no).strip()
    if hasattr(patient_id_or_obj, 'patient_reg_no'):
        return str(patient_id_or_obj.patient_reg_no).strip()
    val = str(patient_id_or_obj).strip()
    return val


def is_cottage_room(room_identifier):
    """
    Check if a given room identifier represents a Cottage room.
    Matches:
      - Room code starting with 'CT' (e.g. 'CT-1', 'CT-12', 'CT23')
      - Description containing 'cottage'
      - StayingRoom lookup by number or room_no
    """
    if not room_identifier:
        return False
    room_str = str(room_identifier).strip().upper()
    if not room_str:
        return False

    if room_str.startswith('CT') or 'COTTAGE' in room_str:
        return True

    try:
        from masters.models import StayingRoom
        from django.db.models import Q
        sr = StayingRoom.objects.filter(
            Q(number__iexact=room_str) | Q(room_no__iexact=room_str)
        ).first()
        if sr:
            if (sr.room_no and sr.room_no.upper().startswith('CT')) or \
               (sr.room_desc and 'COTTAGE' in sr.room_desc.upper()):
                return True
    except Exception:
        pass

    return False


def resolve_patient_vip_and_repeated(patient_reg_no, room_no=None):
    """
    Determine whether a patient is VIP, Repeated, and/or Cottage Repeated,
    along with their total visits count.

    Eligibility Rule:
    - All patients are eligible for therapist preference allowance by their treating doctor.
    - Still tracks is_vip, is_repeated, is_cottage, and is_cottage_repeated for display and filtering.
    """
    reg_str = normalize_patient_reg_no(patient_reg_no)
    is_vip = False
    is_repeated = False
    total_visits = 1

    # Extract digits for integer-based register_number in Repeated_Visitors
    digits = ''.join(ch for ch in reg_str if ch.isdigit())
    if digits:
        try:
            reg_int = int(digits)
            rep_rec = Repeated_Visitors.objects.filter(register_number=reg_int).first()
            if rep_rec:
                is_vip = bool(getattr(rep_rec, 'is_vip', False))
                total_visits = getattr(rep_rec, 'total_visits', 1) or 1
                is_repeated = total_visits > 1
        except Exception:
            pass

    # Also check PatientProfile is_vip flag if user profile exists
    if not is_vip:
        try:
            from authentication.models import PatientProfile
            pp = PatientProfile.objects.filter(patient_reg_no=reg_str).first()
            if pp and getattr(pp, 'is_vip', False):
                is_vip = True
        except Exception:
            pass

    # Check cottage room
    effective_room = room_no
    if not effective_room:
        try:
            ps = PatientSnapshot.objects.filter(pat_reg_no=reg_str).first()
            if ps and ps.pat_room_no:
                effective_room = ps.pat_room_no
        except Exception:
            pass

    is_cottage = is_cottage_room(effective_room)
    is_cottage_repeated = bool(is_repeated and is_cottage)
    is_eligible = True

    return {
        'is_vip': is_vip,
        'is_repeated': is_repeated,
        'is_cottage': is_cottage,
        'is_cottage_repeated': is_cottage_repeated,
        'is_eligible': is_eligible,
        'total_visits': total_visits,
        'room_no': effective_room or '',
    }


def build_staying_room_lookup():
    """
    Load StayingRoom master rows once into two case-insensitive lookup dicts:
    (by_number_lower, by_room_no_lower) to avoid N+1 StayingRoom queries.
    """
    from masters.models import StayingRoom
    by_number = {}
    by_room_no = {}
    try:
        for sr in StayingRoom.objects.all():
            if sr.number:
                by_number.setdefault(sr.number.strip().lower(), sr)
            if sr.room_no:
                by_room_no.setdefault(sr.room_no.strip().lower(), sr)
    except Exception:
        pass
    return by_number, by_room_no


def resolve_staying_room_display_cached(room_number, by_number):
    """In-memory equivalent of get_staying_room_display_number using a preloaded lookup."""
    if room_number in (None, ''):
        return room_number
    lookup = str(room_number).strip().lower()
    if not lookup:
        return room_number
    sr = by_number.get(lookup)
    if sr and sr.room_no:
        return sr.room_no
    return room_number


def resolve_patients_vip_and_repeated_bulk(patient_reg_nos, room_by_reg=None, staying_room_lookup=None):
    """
    Bulk-resolve VIP, repeated visitor, and cottage status for many patients
    in O(1) queries instead of calling resolve_patient_vip_and_repeated per patient.
    Returns dict[str, dict] keyed by stripped patient_reg_no.
    """
    norm_regs = []
    seen = set()
    for raw in patient_reg_nos or []:
        r = normalize_patient_reg_no(raw)
        if r and r not in seen:
            seen.add(r)
            norm_regs.append(r)

    if not norm_regs:
        return {}

    room_map = dict(room_by_reg or {})
    if staying_room_lookup is None:
        by_number, by_room_no = build_staying_room_lookup()
    else:
        by_number, by_room_no = staying_room_lookup

    # Batch-fetch missing rooms from PatientSnapshot if needed
    missing_room_regs = [r for r in norm_regs if not room_map.get(r)]
    if missing_room_regs:
        try:
            for i in range(0, len(missing_room_regs), 450):
                chunk = missing_room_regs[i:i + 450]
                for reg_val, room_val in PatientSnapshot.objects.filter(
                    pat_reg_no__in=chunk
                ).values_list('pat_reg_no', 'pat_room_no'):
                    key = str(reg_val or '').strip()
                    if key and room_val and not room_map.get(key):
                        room_map[key] = room_val
        except Exception:
            pass

    # Batch-fetch Repeated_Visitors by integer register_number
    int_by_reg = {}
    int_set = set()
    for r in norm_regs:
        digits = ''.join(ch for ch in r if ch.isdigit())
        if digits:
            val = int(digits)
            int_by_reg[r] = val
            int_set.add(val)

    rep_by_int = {}
    if int_set:
        int_list = list(int_set)
        try:
            for i in range(0, len(int_list), 450):
                for rv in Repeated_Visitors.objects.filter(register_number__in=int_list[i:i + 450]):
                    rep_by_int[rv.register_number] = rv
        except Exception:
            pass

    # Batch-fetch PatientProfile is_vip=True
    vip_profiles = set()
    try:
        from authentication.models import PatientProfile
        for i in range(0, len(norm_regs), 450):
            chunk = norm_regs[i:i + 450]
            vip_profiles.update(
                str(x).strip()
                for x in PatientProfile.objects.filter(
                    patient_reg_no__in=chunk,
                    is_vip=True,
                ).values_list('patient_reg_no', flat=True)
                if x
            )
    except Exception:
        pass

    results = {}
    for r in norm_regs:
        is_vip = False
        is_repeated = False
        total_visits = 1

        reg_int = int_by_reg.get(r)
        rep_rec = rep_by_int.get(reg_int) if reg_int is not None else None
        if rep_rec:
            is_vip = bool(getattr(rep_rec, 'is_vip', False))
            total_visits = getattr(rep_rec, 'total_visits', 1) or 1
            is_repeated = total_visits > 1

        if not is_vip and r in vip_profiles:
            is_vip = True

        effective_room = room_map.get(r) or ''
        is_cottage = False
        if effective_room:
            room_upper = str(effective_room).strip().upper()
            if room_upper.startswith('CT') or 'COTTAGE' in room_upper:
                is_cottage = True
            else:
                room_lower = room_upper.lower()
                sr = by_number.get(room_lower) or by_room_no.get(room_lower)
                if sr and (
                    (sr.room_no and sr.room_no.upper().startswith('CT')) or
                    (sr.room_desc and 'COTTAGE' in sr.room_desc.upper())
                ):
                    is_cottage = True

        is_cottage_repeated = bool(is_repeated and is_cottage)
        results[r] = {
            'is_vip': is_vip,
            'is_repeated': is_repeated,
            'is_cottage': is_cottage,
            'is_cottage_repeated': is_cottage_repeated,
            'is_eligible': True,
            'total_visits': total_visits,
            'room_no': effective_room,
        }

    return results


def get_active_preferred_roster(patient_identifier):
    """
    Retrieve active preferred therapist roster for a patient, if configured.
    Returns None if no active roster exists.
    """
    reg_str = normalize_patient_reg_no(patient_identifier)
    if not reg_str:
        return None

    candidate_keys = [reg_str]
    digits = ''.join(ch for ch in reg_str if ch.isdigit())
    if digits and digits not in candidate_keys:
        candidate_keys.append(digits)

    roster = PatientPreferredTherapistRoster.objects.filter(
        patient_reg_no__in=candidate_keys,
        is_active=True
    ).order_by('-updated_at').first()

    if not roster and digits:
        try:
            ps = PatientSnapshot.objects.filter(id=int(digits)).first()
            if ps and ps.pat_reg_no and str(ps.pat_reg_no).strip() not in candidate_keys:
                snap_reg = str(ps.pat_reg_no).strip()
                candidate_keys.append(snap_reg)
                snap_digits = ''.join(ch for ch in snap_reg if ch.isdigit())
                if snap_digits and snap_digits not in candidate_keys:
                    candidate_keys.append(snap_digits)
                roster = PatientPreferredTherapistRoster.objects.filter(
                    patient_reg_no__in=candidate_keys,
                    is_active=True
                ).order_by('-updated_at').first()
        except Exception:
            pass

    if not roster or (not roster.therapist_codes and not roster.unpreferred_therapist_codes):
        return None

    # Check discharge status: if patient is discharged, deactivate roster and allowance, releasing quota
    try:
        from allocation_engine.core.primitives.patient_utils import is_patient_active
        if not is_patient_active(roster.patient_reg_no):
            roster.is_active = False
            roster.save(update_fields=['is_active'])
            if roster.allowance:
                roster.allowance.is_active = False
                orig_notes = roster.allowance.notes or ''
                if '[Discharge Quota Retained]' not in orig_notes:
                    roster.allowance.notes = (orig_notes + ' [Discharge Quota Retained]').strip()
                roster.allowance.save(update_fields=['is_active', 'notes', 'updated_at'])
            return None
    except Exception:
        pass

    # Verify if linked allowance is active (if allowance exists)
    if roster.allowance and not roster.allowance.is_active:
        return None

    codes_list = [str(c).strip() for c in (roster.therapist_codes or []) if str(c).strip()]
    unpref_list = [str(c).strip() for c in (roster.unpreferred_therapist_codes or []) if str(c).strip()]

    # Separate permissions check:
    if roster.allowance:
        if not roster.allowance.allow_preferred:
            codes_list = []
        if not roster.allowance.allow_unpreferred:
            unpref_list = []

    if not codes_list and not unpref_list:
        return None

    return {
        'roster': roster,
        'patient_reg_no': roster.patient_reg_no,
        'therapist_codes': codes_list,
        'therapist_codes_set': set(codes_list),
        'unpreferred_codes': unpref_list,
        'unpreferred_codes_set': set(unpref_list),
        'primary_bathing_code': (roster.primary_bathing_code or '').strip(),
        'secondary_bathing_code': (roster.secondary_bathing_code or '').strip(),
        'primary_bathing_therapist': roster.primary_bathing_therapist,
        'secondary_bathing_therapist': roster.secondary_bathing_therapist,
    }


def get_therapists_with_schedule_info(gender=None, patient_reg_no=None, exclude_assigned_to_other=False):
    """
    Get all active therapists with their weekly off day(s), grade, gender,
    and bathing qualification.
    Optional gender parameter ('Female' or 'Male') to strictly show therapists with matching gender.
    Optional patient_reg_no parameter: marks or excludes therapists already assigned to other patients.
    Optional exclude_assigned_to_other: if True, completely excludes therapists assigned as preferred to another patient.
    """
    therapists = TherapistMaster.objects.filter(is_active=True).select_related('therapist_grade').prefetch_related('leaves')
    if gender:
        g = str(gender).strip().lower()
        if g in ['female', 'f']:
            therapists = therapists.filter(therapist_gender__iexact='Female')
        elif g in ['male', 'm']:
            therapists = therapists.filter(therapist_gender__iexact='Male')

    # Build map of therapist_code -> other patient assignment info
    assigned_to_other_map = {}
    active_rosters_qs = PatientPreferredTherapistRoster.objects.filter(
        is_active=True
    ).select_related('allowance')
    if patient_reg_no:
        reg_str = str(patient_reg_no).strip()
        active_rosters_qs = active_rosters_qs.exclude(patient_reg_no=reg_str)
        digits = ''.join(ch for ch in reg_str if ch.isdigit())
        if digits and digits != reg_str:
            active_rosters_qs = active_rosters_qs.exclude(patient_reg_no=digits)

    candidate_rosters = [
        r for r in active_rosters_qs
        if r.therapist_codes and not (r.allowance and (not r.allowance.is_active or not r.allowance.allow_preferred))
    ]
    if candidate_rosters:
        from allocation_engine.core.primitives.patient_utils import get_active_patient_status_map
        active_status_map = get_active_patient_status_map([r.patient_reg_no for r in candidate_rosters])
        for r in candidate_rosters:
            r_reg = str(r.patient_reg_no or '').strip()
            if not active_status_map.get(r_reg, True):
                continue
            p_name = r.patient_name or f"Patient {r.patient_reg_no}"
            for c in (r.therapist_codes or []):
                if c:
                    assigned_to_other_map[c] = {
                        'patient_reg_no': r.patient_reg_no,
                        'patient_name': p_name
                    }

    result = []
    for t in therapists:
        assigned_info = assigned_to_other_map.get(t.therapist_code)
        is_assigned_other = bool(assigned_info)

        if exclude_assigned_to_other and is_assigned_other:
            continue

        leaves = [l for l in t.leaves.all() if l.is_active]
        week_off_names = [l.leave_day_name for l in leaves if l.leave_day_name]
        week_off_ints = [l.leave_day for l in leaves]
        week_off_display = ", ".join(week_off_names) if week_off_names else "None"

        grade_name = t.therapist_grade.name if t.therapist_grade else "Therapist"

        result.append({
            'id': t.id,
            'therapist_code': t.therapist_code,
            'therapist_name': t.therapist_name,
            'gender': t.therapist_gender or 'Male',
            'grade': grade_name,
            'is_bathing_therapist': bool(t.is_bathing_therapist),
            'week_offs': week_off_names,
            'week_off_ints': week_off_ints,
            'week_off_display': week_off_display,
            'is_assigned_to_other_patient': is_assigned_other,
            'assigned_to_patient_reg_no': assigned_info['patient_reg_no'] if assigned_info else None,
            'assigned_to_patient_name': assigned_info['patient_name'] if assigned_info else None,
        })
    result.sort(key=lambda x: (x['therapist_name'].lower(), x['therapist_code']))
    return result


def is_therapist_available(therapist_obj_or_code, target_date, slot=None, exclude_booking_id=None, exclude_visit_id=None, therapy_name=None, max_sessions=5):
    """
    Check if a therapist is available on target_date (and slot if specified).
    Takes into account:
      - Weekly off day (TherapistLeaveMaster)
      - Emergency / half-day leave
      - Deputation
      - Treatment omissions (TherapistTreatmentOmission)
      - Already booked at target_date + slot
      - Daily session limits (< 5 normal, max 6, or None for unlimited/VIP)
    """
    if isinstance(therapist_obj_or_code, str):
        therapist = TherapistMaster.objects.filter(therapist_code=therapist_obj_or_code, is_active=True).first()
    else:
        therapist = therapist_obj_or_code

    if not therapist or not getattr(therapist, 'is_active', True):
        return False

    day_of_week = target_date.weekday()
    # Check weekly off
    if TherapistLeaveMaster.objects.filter(therapist=therapist, leave_day=day_of_week, is_active=True).exists():
        return False

    # Check emergency leave / deputation / treatment omission / shift
    try:
        from masters.models import is_therapist_on_emergency_leave, is_therapist_deputed, is_therapist_omitted_for_treatment
        if is_therapist_on_emergency_leave(therapist, target_date, slot):
            return False
        if is_therapist_deputed(therapist, target_date):
            return False
        if therapy_name and is_therapist_omitted_for_treatment(therapist, therapy_name):
            return False
    except Exception:
        pass

    if slot:
        try:
            from allocation_engine.core.primitives.shift_utils import (
                _shift_enforcement_enabled,
                _shift_eligibility_sets_for_slot,
            )
            if _shift_enforcement_enabled():
                mapped_ids, eligible_ids = _shift_eligibility_sets_for_slot(slot)
                if therapist.id in mapped_ids and therapist.id not in eligible_ids:
                    return False
        except Exception:
            pass

    # If slot is provided, check booking collision and active VIP preemption reservations
    if slot:
        try:
            from allocation_engine.core.allocators.therapist_availability import is_therapist_reserved_for_vip
            if is_therapist_reserved_for_vip(therapist, target_date, slot):
                return False
        except Exception:
            pass
        qs = TherapistBooking.objects.filter(
            therapist=therapist,
            date=target_date,
            time_slot=slot,
            status='BOOKED'
        )
        if exclude_booking_id:
            qs = qs.exclude(id=exclude_booking_id)
        if exclude_visit_id:
            if hasattr(exclude_visit_id, 'id'):
                qs = qs.exclude(visit=exclude_visit_id)
            else:
                qs = qs.exclude(visit_id=exclude_visit_id)
        if qs.exists():
            return False

    # Check daily session limit
    if max_sessions is not None:
        session_qs = TherapistBooking.objects.filter(
            therapist=therapist,
            date=target_date,
            status='BOOKED'
        )
        if exclude_visit_id:
            if hasattr(exclude_visit_id, 'id'):
                session_qs = session_qs.exclude(visit=exclude_visit_id)
            else:
                session_qs = session_qs.exclude(visit_id=exclude_visit_id)
        if session_qs.count() >= max_sessions:
            return False

    return True


def pick_bathing_therapists_from_roster(
    roster_info,
    target_date,
    slot=None,
    count=1,
    exclude_booking_id=None,
    exclude_visit_id=None,
    is_vip=False,
    exclude_therapist_codes=None,
    therapy_name=None,
    patient_id=None,
    desired_gender=None,
    skip_codes=None,
    exclude_therapist_ids=None,
):
    """
    Pick up to `count` bathing therapists from the patient's preferred roster in strict priority order:
      1. Primary Bathing Therapist (if available, not omitted/excluded)
      2. Secondary Bathing Therapist (if available, not omitted/excluded)
      3. Other bathing-qualified therapists in the preferred pool (`pool_bathing`)
    Returns list of `(TherapistMaster, role)` where `role` is 'primary', 'secondary', or 'pool_bathing'.
    """
    desired_count = max(0, int(count or 0))
    if not roster_info or desired_count <= 0:
        return []

    from masters.models import is_therapist_omitted_for_treatment

    primary_code = str(roster_info.get('primary_bathing_code') or '').strip()
    secondary_code = str(roster_info.get('secondary_bathing_code') or '').strip()
    unpref_set = {str(c).strip() for c in (roster_info.get('unpreferred_codes_set') or set()) if str(c).strip()}
    skip_set = {str(c).strip() for c in (skip_codes or []) if str(c).strip()}
    excl_ids = {tid for tid in (exclude_therapist_ids or []) if tid is not None}
    norm_gender = str(desired_gender or '').strip().lower()
    if norm_gender.startswith('f'):
        norm_gender = 'female'
    elif norm_gender.startswith('m'):
        norm_gender = 'male'
    else:
        norm_gender = ''
    roster_codes_list = [str(c).strip() for c in (roster_info.get('therapist_codes') or []) if str(c).strip()]

    curr_excl = set()
    for item in (exclude_therapist_codes or []):
        if not item:
            continue
        if isinstance(item, str):
            curr_excl.add(item.strip())
        elif hasattr(item, 'therapist_code'):
            curr_excl.add(str(item.therapist_code).strip())
    curr_excl.update(roster_codes_list)

    candidates = []
    seen_codes = set()
    if primary_code:
        candidates.append((primary_code, 'primary', False))
        seen_codes.add(primary_code)
    if secondary_code and secondary_code not in seen_codes:
        candidates.append((secondary_code, 'secondary', False))
        seen_codes.add(secondary_code)
    for code in roster_codes_list:
        if code not in seen_codes:
            candidates.append((code, 'pool_bathing', True))
            seen_codes.add(code)

    picked = []
    picked_ids = set()
    for code, role, require_bathing_flag in candidates:
        if len(picked) >= desired_count:
            break
        if code in unpref_set or code in skip_set:
            continue
        qs = TherapistMaster.objects.filter(therapist_code=code, is_active=True)
        if require_bathing_flag:
            qs = qs.filter(is_bathing_therapist=True)
        cand = qs.first()
        if not cand or cand.id in picked_ids or cand.id in excl_ids:
            continue
        if norm_gender:
            t_gen = str(getattr(cand, 'therapist_gender', '') or '').strip().lower()
            if t_gen and not t_gen.startswith(norm_gender[0]):
                continue
        if therapy_name and is_therapist_omitted_for_treatment(cand, therapy_name):
            continue
        bath_max_sessions = None if is_vip else 6
        if is_vip and slot and not is_therapist_available(
            cand, target_date, slot, exclude_booking_id, exclude_visit_id, therapy_name=therapy_name, max_sessions=bath_max_sessions
        ):
            # Only attempt displacement when therapist is genuinely working (not on leave/deputed/shift-blocked)
            if is_therapist_available(
                cand, target_date, slot=None, exclude_booking_id=exclude_booking_id, exclude_visit_id=exclude_visit_id,
                therapy_name=therapy_name, max_sessions=None,
            ):
                displace_non_vip_therapist_for_slot(
                    cand, target_date, slot, exclude_therapist_codes=curr_excl, vip_patient=patient_id
                )
        if is_therapist_available(
            cand, target_date, slot, exclude_booking_id, exclude_visit_id, therapy_name=therapy_name, max_sessions=bath_max_sessions
        ):
            picked.append((cand, role))
            picked_ids.add(cand.id)

    return picked


def can_acquire_roster_therapist(
    therapist_code,
    target_date,
    slot,
    therapy_name=None,
    desired_gender=None,
    max_sessions=6,
    exclude_visit_id=None,
):
    """
    Return True if `therapist_code` is either directly available at `(target_date, slot)`
    or can be preempted from a non-VIP, non-preferred-roster booking at that slot.
    """
    if not therapist_code:
        return False
    code_str = str(therapist_code).strip()
    cand = TherapistMaster.objects.filter(therapist_code=code_str, is_active=True).first()
    if not cand:
        return False
    if desired_gender:
        norm_g = str(desired_gender).strip().lower()
        t_gen = str(getattr(cand, 'therapist_gender', '') or '').strip().lower()
        if norm_g and t_gen and not t_gen.startswith(norm_g[0]):
            return False
    # Check non-slot availability (weekly off, emergency leave, deputation, omission)
    if not is_therapist_available(
        cand, target_date, slot=None, exclude_visit_id=exclude_visit_id, therapy_name=therapy_name, max_sessions=None
    ):
        return False
    # Directly available?
    if is_therapist_available(
        cand, target_date, slot=slot, exclude_visit_id=exclude_visit_id, therapy_name=therapy_name, max_sessions=max_sessions
    ):
        return True
    # Check shift eligibility at slot
    if slot:
        try:
            from allocation_engine.core.primitives.shift_utils import (
                _shift_enforcement_enabled,
                _shift_eligibility_sets_for_slot,
            )
            if _shift_enforcement_enabled():
                mapped_ids, eligible_ids = _shift_eligibility_sets_for_slot(slot)
                if cand.id in mapped_ids and cand.id not in eligible_ids:
                    return False
        except Exception:
            pass
        try:
            from allocation_engine.core.allocators.therapist_availability import is_therapist_reserved_for_vip
            if is_therapist_reserved_for_vip(cand, target_date, slot):
                return False
        except Exception:
            pass
        from Sheduling.vip_service import is_patient_vip
        conf_qs = TherapistBooking.objects.filter(
            therapist=cand, date=target_date, time_slot=slot, status='BOOKED'
        )
        if exclude_visit_id:
            vid = exclude_visit_id.id if hasattr(exclude_visit_id, 'id') else exclude_visit_id
            conf_qs = conf_qs.exclude(visit_id=vid)
        conf_list = list(conf_qs.select_related('visit', 'visit__patient'))
        if conf_list:
            for c_tb in conf_list:
                c_pat = getattr(getattr(c_tb, 'visit', None), 'patient', None)
                if is_patient_vip(c_pat) or is_patient_vip(c_tb.patient_id):
                    return False
                c_roster = get_active_preferred_roster(c_pat or c_tb.patient_id)
                if c_roster and code_str in c_roster.get('therapist_codes_set', set()):
                    return False
            # Displacing 1 slot reduces daily count by 1
            if max_sessions is not None:
                sess_qs = TherapistBooking.objects.filter(
                    therapist=cand, date=target_date, status='BOOKED'
                )
                if exclude_visit_id:
                    vid = exclude_visit_id.id if hasattr(exclude_visit_id, 'id') else exclude_visit_id
                    sess_qs = sess_qs.exclude(visit_id=vid)
                if sess_qs.count() - len(conf_list) >= max_sessions:
                    return False
            return True
    # Not booked at slot -> check daily session cap
    if max_sessions is not None:
        sess_qs = TherapistBooking.objects.filter(
            therapist=cand, date=target_date, status='BOOKED'
        )
        if exclude_visit_id:
            vid = exclude_visit_id.id if hasattr(exclude_visit_id, 'id') else exclude_visit_id
            sess_qs = sess_qs.exclude(visit_id=vid)
        if sess_qs.count() >= max_sessions:
            return False
    return True


def pick_bathing_therapist_from_roster(roster_info, target_date, slot=None, exclude_booking_id=None, exclude_visit_id=None, is_vip=False, exclude_therapist_codes=None, therapy_name=None, patient_id=None):
    """
    Primary bathing therapist rule:
    Always choose Primary Bathing Therapist if available.
    If Primary Bathing Therapist is NOT available (weekly off, leave, booked, or omitted),
    choose Secondary Bathing Therapist as bathing therapist, then fallback to preferred pool.
    """
    results = pick_bathing_therapists_from_roster(
        roster_info,
        target_date,
        slot=slot,
        count=1,
        exclude_booking_id=exclude_booking_id,
        exclude_visit_id=exclude_visit_id,
        is_vip=is_vip,
        exclude_therapist_codes=exclude_therapist_codes,
        therapy_name=therapy_name,
        patient_id=patient_id,
    )
    return results[0] if results else (None, None)


def select_bathing_therapists_from_assigned(
    assigned_therapists,
    num_bathing_required,
    preferred_roster_info=None,
    primary_bathing=None,
    excluded_therapist=None,
):
    """
    Select up to `num_bathing_required` therapists from `assigned_therapists` to mark `is_bathing=True`.
    Priority order:
      1. Preferred roster Primary Bathing Therapist (and `primary_bathing` if present)
      2. Preferred roster Secondary Bathing Therapist
      3. Other `is_bathing_therapist=True` therapists in `assigned_therapists` (avoiding `excluded_therapist`)
      4. Fallback to remaining `assigned_therapists` if still short.
    """
    count_needed = max(0, int(num_bathing_required or 0))
    if count_needed <= 0 or not assigned_therapists:
        return set()

    selected = []
    selected_ids = set()

    def _add(t_obj):
        if not t_obj:
            return
        tid = getattr(t_obj, 'id', None) or id(t_obj)
        if tid not in selected_ids and t_obj in assigned_therapists:
            selected.append(t_obj)
            selected_ids.add(tid)

    by_code = {
        str(getattr(t, 'therapist_code', '') or '').strip(): t
        for t in assigned_therapists
        if getattr(t, 'therapist_code', None)
    }

    if preferred_roster_info:
        p_code = str(preferred_roster_info.get('primary_bathing_code') or '').strip()
        s_code = str(preferred_roster_info.get('secondary_bathing_code') or '').strip()
        if p_code and p_code in by_code and by_code[p_code] != excluded_therapist:
            _add(by_code[p_code])
        if len(selected) < count_needed and primary_bathing and primary_bathing != excluded_therapist:
            _add(primary_bathing)
        if len(selected) < count_needed and s_code and s_code in by_code and by_code[s_code] != excluded_therapist:
            _add(by_code[s_code])
    elif primary_bathing and primary_bathing != excluded_therapist:
        _add(primary_bathing)

    # Fallback 1: other bathing-qualified therapists in assigned_therapists (excluding senior pot-handler if applicable)
    for t in assigned_therapists:
        if len(selected) >= count_needed:
            break
        if t == excluded_therapist:
            continue
        if getattr(t, 'is_bathing_therapist', False):
            _add(t)

    # Fallback 2: any remaining therapists in assigned_therapists (excluding excluded_therapist first)
    for t in assigned_therapists:
        if len(selected) >= count_needed:
            break
        if t == excluded_therapist:
            continue
        _add(t)

    if len(selected) < count_needed and excluded_therapist:
        _add(excluded_therapist)

    return set(selected)


def is_real_doctor_user(u):
    """Check if a user is an authentic doctor (role in doctor/doctor_admin or has doctor_profile)."""
    if not u:
        return False
    role = getattr(u, 'role', '')
    if role in ['doctor', 'doctor_admin']:
        return True
    if hasattr(u, 'doctor_profile') and u.doctor_profile is not None:
        return True
    return False


def find_doctor_user_by_code_or_name(doc_code, doc_name):
    """Find a CustomUser doctor strictly matching a hospital doctor code."""
    from authentication.models import CustomUser
    from .hospital_doctor_lookup import doctor_code_string_variants
    from django.db.models import Q

    if not doc_code:
        return None

    doc_users_qs = CustomUser.objects.filter(
        Q(role__in=['doctor', 'doctor_admin']) | Q(doctor_profile__isnull=False)
    ).select_related('doctor_profile').distinct()

    code_variants = set(doctor_code_string_variants(str(doc_code).strip()))
    for u in doc_users_qs:
        u_doc_id = str(getattr(getattr(u, 'doctor_profile', None), 'doctor_id', '') or '').strip()
        if not u_doc_id:
            continue
        u_variants = set(doctor_code_string_variants(u_doc_id))
        if code_variants.intersection(u_variants):
            return u

    return None


def resolve_treating_doctor_for_patient(patient_reg_no):
    """
    Resolve treating doctor (doctor_user, doctor_code, doctor_name) for a patient.
    Priority order:
      1. Hospital DB via get_patient_treating_doctor (Registration -> doctcode, Treatment -> Treat_Doc_Code).
      2. Local TherapistPreferenceRequest.treating_doctor_code/name.
      3. Local DoctorPatientPreferenceAllowance.doctor.
      4. Local PrescriptionScheduling.doctor (ONLY if role is doctor).
      5. Local TherapyAllocation.allocated_by (ONLY if role is doctor).

    CRITICAL RULE:
      Scheduling coordinators (Nibin, Arun, vasanthi, etc.) are NOT doctors.
      Never label non-doctors with 'Dr.' and never treat them as treating doctors!
      If no doctor is assigned, returns (None, None, 'Not Assigned').
    """
    patient_id_str = str(patient_reg_no).strip()
    if not patient_id_str:
        return None, None, "Not Assigned"

    # 1. Hospital DB via get_patient_treating_doctor (Top Authority!)
    try:
        from .preference_views import get_patient_treating_doctor
        code, name = get_patient_treating_doctor(patient_id_str)
        if code or name:
            doc_user = find_doctor_user_by_code_or_name(code, name)
            clean_name = name or (f"Dr. {code}" if code else "Not Assigned")
            if not clean_name.lower().startswith('dr') and clean_name != "Not Assigned":
                clean_name = f"Dr. {clean_name}"
            return doc_user, code, clean_name
    except Exception:
        pass

    # 2. Local TherapistPreferenceRequest
    try:
        from .models import TherapistPreferenceRequest
        pr = TherapistPreferenceRequest.objects.filter(
            patient_id=patient_id_str
        ).exclude(treating_doctor_name__isnull=True).exclude(treating_doctor_name='').order_by('-updated_at').first()
        if pr and pr.treating_doctor_name:
            doc_user = find_doctor_user_by_code_or_name(pr.treating_doctor_code, pr.treating_doctor_name)
            name = pr.treating_doctor_name.strip()
            if not name.lower().startswith('dr'):
                name = f"Dr. {name}"
            return doc_user, pr.treating_doctor_code, name
    except Exception:
        pass

    # 3. Local DoctorPatientPreferenceAllowance
    try:
        from .models import DoctorPatientPreferenceAllowance
        al = DoctorPatientPreferenceAllowance.objects.filter(
            patient_reg_no=patient_id_str,
            is_active=True
        ).select_related('doctor', 'doctor__doctor_profile').first()
        if al and al.doctor and is_real_doctor_user(al.doctor):
            name = al.doctor_name or al.doctor.get_full_name() or al.doctor.username
            if not name.lower().startswith('dr'):
                name = f"Dr. {name}"
            return al.doctor, al.doctor_code or al.doctor.username, name
    except Exception:
        pass

    # 4. Local PrescriptionScheduling.doctor (ONLY if real doctor)
    try:
        from .models import PrescriptionScheduling
        from django.db.models import Q
        ps = PrescriptionScheduling.objects.filter(
            Q(patient__pat_reg_no=patient_id_str) | Q(allocation__patient__pat_reg_no=patient_id_str),
            doctor__isnull=False
        ).select_related('doctor', 'doctor__doctor_profile').order_by('-updated_at').first()
        if ps and ps.doctor and is_real_doctor_user(ps.doctor):
            u = ps.doctor
            code = getattr(getattr(u, 'doctor_profile', None), 'doctor_id', None) or u.username
            name = u.get_full_name() or u.username
            if not name.lower().startswith('dr'):
                name = f"Dr. {name}"
            return u, code, name
    except Exception:
        pass

    # 5. Local TherapyAllocation.allocated_by (STRICTLY ONLY if allocated_by is a verified doctor!)
    try:
        from .models import TherapyAllocation
        from django.db.models import Q
        q = Q(patient__pat_reg_no=patient_id_str)
        if patient_id_str.isdigit():
            q |= Q(patient__id=int(patient_id_str))
        alloc = TherapyAllocation.objects.filter(
            q,
            allocated_by__isnull=False
        ).select_related('allocated_by', 'allocated_by__doctor_profile').order_by('-updated_at').first()
        if alloc and alloc.allocated_by and is_real_doctor_user(alloc.allocated_by):
            u = alloc.allocated_by
            code = getattr(getattr(u, 'doctor_profile', None), 'doctor_id', None) or u.username
            name = u.get_full_name() or u.username
            if not name.lower().startswith('dr'):
                name = f"Dr. {name}"
            return u, code, name
    except Exception:
        pass

    return None, None, "Not Assigned"


def resolve_local_treating_doctors_bulk(patient_reg_nos):
    """
    Bulk-resolve treating doctors from local tables (TherapistPreferenceRequest,
    DoctorPatientPreferenceAllowance, PrescriptionScheduling, TherapyAllocation)
    in O(1) queries instead of calling resolve_treating_doctor_for_patient per patient.
    Returns dict[str, tuple[user_or_None, code_or_None, doctor_name]].
    """
    norm_regs = []
    seen = set()
    for raw in patient_reg_nos or []:
        s = str(raw or '').strip()
        if s and s not in seen:
            seen.add(s)
            norm_regs.append(s)

    if not norm_regs:
        return {}

    resolved = {}
    remaining = set(norm_regs)

    def _format_doc(u):
        code = getattr(getattr(u, 'doctor_profile', None), 'doctor_id', None) or u.username
        name = (u.get_full_name() or u.username or '').strip()
        if name and not name.lower().startswith(('dr', 'vaidya')):
            name = f"Dr. {name}"
        return u, code, name or "Not Assigned"

    # 1. Local TherapistPreferenceRequest
    try:
        from .models import TherapistPreferenceRequest
        for i in range(0, len(norm_regs), 450):
            chunk = norm_regs[i:i + 450]
            for pr in (
                TherapistPreferenceRequest.objects.filter(patient_id__in=chunk)
                .exclude(treating_doctor_name__isnull=True)
                .exclude(treating_doctor_name='')
                .order_by('-updated_at')
            ):
                pid = str(pr.patient_id or '').strip()
                if pid in remaining and pr.treating_doctor_name:
                    name = pr.treating_doctor_name.strip()
                    if not name.lower().startswith(('dr', 'vaidya')):
                        name = f"Dr. {name}"
                    resolved[pid] = (None, pr.treating_doctor_code, name)
                    remaining.discard(pid)
    except Exception:
        pass

    if not remaining:
        return resolved

    # 2. Local DoctorPatientPreferenceAllowance
    try:
        rem_list = list(remaining)
        for i in range(0, len(rem_list), 450):
            chunk = rem_list[i:i + 450]
            for al in (
                DoctorPatientPreferenceAllowance.objects.filter(
                    patient_reg_no__in=chunk,
                    is_active=True,
                )
                .select_related('doctor', 'doctor__doctor_profile')
            ):
                pid = str(al.patient_reg_no or '').strip()
                if pid in remaining and al.doctor and is_real_doctor_user(al.doctor):
                    name = (al.doctor_name or al.doctor.get_full_name() or al.doctor.username or '').strip()
                    if name and not name.lower().startswith(('dr', 'vaidya')):
                        name = f"Dr. {name}"
                    resolved[pid] = (al.doctor, al.doctor_code or al.doctor.username, name or "Not Assigned")
                    remaining.discard(pid)
    except Exception:
        pass

    if not remaining:
        return resolved

    # 3. Local PrescriptionScheduling.doctor
    try:
        from .models import PrescriptionScheduling
        from django.db.models import Q
        rem_list = list(remaining)
        for i in range(0, len(rem_list), 450):
            chunk = rem_list[i:i + 450]
            for ps in (
                PrescriptionScheduling.objects.filter(
                    Q(patient__pat_reg_no__in=chunk) | Q(allocation__patient__pat_reg_no__in=chunk),
                    doctor__isnull=False,
                )
                .select_related('doctor', 'doctor__doctor_profile', 'patient', 'allocation__patient')
                .order_by('-updated_at')
            ):
                pid = None
                if ps.patient_id and getattr(ps.patient, 'pat_reg_no', None):
                    pid = str(ps.patient.pat_reg_no).strip()
                elif ps.allocation_id and getattr(ps.allocation, 'patient_id', None):
                    pid = str(ps.allocation.patient.pat_reg_no).strip()
                if pid and pid in remaining and is_real_doctor_user(ps.doctor):
                    resolved[pid] = _format_doc(ps.doctor)
                    remaining.discard(pid)
    except Exception:
        pass

    if not remaining:
        return resolved

    # 4. Local TherapyAllocation.allocated_by
    try:
        from .models import TherapyAllocation
        rem_list = list(remaining)
        for i in range(0, len(rem_list), 450):
            chunk = rem_list[i:i + 450]
            for alloc in (
                TherapyAllocation.objects.filter(
                    patient__pat_reg_no__in=chunk,
                    allocated_by__isnull=False,
                )
                .select_related('allocated_by', 'allocated_by__doctor_profile', 'patient')
                .order_by('-updated_at')
            ):
                pid = str(alloc.patient.pat_reg_no).strip()
                if pid in remaining and is_real_doctor_user(alloc.allocated_by):
                    resolved[pid] = _format_doc(alloc.allocated_by)
                    remaining.discard(pid)
    except Exception:
        pass

    for pid in remaining:
        resolved[pid] = (None, None, "Not Assigned")

    return resolved


def is_user_patient_treating_doctor(user, patient_reg_no):
    """
    Check if the given user is the assigned Treating Doctor for this patient.
    Rule: Only the particular treating doctor can give access to allow preferred therapist.

    CRITICAL RULE:
      Scheduling staff, receptionists, nurses, etc. can NEVER be the treating doctor.
      Must return False immediately for any non-doctor.
    """
    if not user or not user.is_authenticated:
        return False

    # 1. Strictly verify the user is a doctor
    if not is_real_doctor_user(user):
        return False

    patient_id_str = str(patient_reg_no).strip()
    if not patient_id_str:
        return False

    # 2. Check resolved doctor for this patient
    doc_user, doc_code, doc_name = resolve_treating_doctor_for_patient(patient_id_str)
    if doc_user and doc_user.id == user.id:
        return True

    user_doc_id = str(getattr(getattr(user, 'doctor_profile', None), 'doctor_id', '') or '').strip()

    from .hospital_doctor_lookup import doctor_code_string_variants

    # Compare doc_code strictly against DoctorProfile.doctor_id
    if doc_code and user_doc_id:
        dc_str = str(doc_code).strip()
        doc_code_variants = set(doctor_code_string_variants(dc_str))
        user_code_variants = set(doctor_code_string_variants(user_doc_id))
        if doc_code_variants.intersection(user_code_variants):
            return True

    # 3. Check hospital DB doctor patients lookup (strictly via doctor_profile.doctor_id)
    try:
        from .hospital_doctor_lookup import get_doctor_codes_for_user, pat_reg_nos_for_hospital_doctor
        doc_codes = get_doctor_codes_for_user(user)
        for dc in doc_codes:
            try:
                doc_patients = set(pat_reg_nos_for_hospital_doctor(dc))
                if patient_id_str in doc_patients:
                    return True
            except Exception:
                pass
    except Exception:
        pass

    # 4. Check existing DoctorPatientPreferenceAllowance granted by this doctor
    try:
        from .models import DoctorPatientPreferenceAllowance
        if DoctorPatientPreferenceAllowance.objects.filter(
            patient_reg_no=patient_id_str,
            doctor=user,
            is_active=True
        ).exists():
            return True
    except Exception:
        pass

    # 5. Check PrescriptionScheduling where doctor=user
    try:
        from .models import PrescriptionScheduling
        from django.db.models import Q
        if PrescriptionScheduling.objects.filter(
            Q(patient__pat_reg_no=patient_id_str) | Q(allocation__patient__pat_reg_no=patient_id_str),
            doctor=user
        ).exists():
            return True
    except Exception:
        pass

    # 6. Direct allocation check in TherapyAllocation (valid only because user is verified doctor)
    try:
        from .models import TherapyAllocation
        from django.db.models import Q
        q = Q(patient__pat_reg_no=patient_id_str)
        if patient_id_str.isdigit():
            q |= Q(patient__id=int(patient_id_str))
        if TherapyAllocation.objects.filter(q, allocated_by=user).exists():
            return True
    except Exception:
        pass

    # 7. Check preference_views.is_user_treating_doctor
    try:
        from .preference_views import is_user_treating_doctor
        if is_user_treating_doctor(user, patient_id_str):
            return True
    except Exception:
        pass

    return False


def toggle_doctor_patient_allowance(
    doctor_user,
    patient_reg_no,
    patient_name='',
    notes='',
    room_no=None,
    allow_preferred=None,
    allow_unpreferred=None,
    action=None
):
    """
    Toggle or update preferred and/or unpreferred therapist allowance for a patient by the doctor.
    Enforces:
      1. Treating Doctor: Only the particular treating doctor can give access!
      2. Quota: The WHOLE doctor team shares a total hospital quota (default 5) per month ONLY for PREFERRED allowances.
      3. Unpreferred allowances are UNLIMITED and do NOT consume quota.
      4. If an allowed patient gets discharged, the quota is retained (released back to the pool).
    """
    now = timezone.now()
    year = now.year
    month = now.month
    reg_str = str(patient_reg_no).strip()

    with transaction.atomic():
        # Check existing allowance
        allowance = DoctorPatientPreferenceAllowance.objects.filter(
            patient_reg_no=reg_str,
            year=year,
            month=month
        ).first()

        # 1. ENFORCE: Only the particular treating doctor (or super_admin) can give access!
        is_super_admin = getattr(doctor_user, 'role', '') == 'super_admin'
        if not is_super_admin and not is_user_patient_treating_doctor(doctor_user, reg_str):
            _, treating_code, treating_name = resolve_treating_doctor_for_patient(reg_str)
            doc_label = treating_name or (f"Dr. {treating_code}" if treating_code else "the assigned treating doctor")
            quota = DoctorPatientPreferenceAllowance.get_monthly_quota(doctor_user, year, month)
            return {
                'status': 'not_treating_doctor',
                'error': f'Only the particular treating doctor ({doc_label}) can give access to allow preferred therapist for this patient.',
                'quota': quota
            }

        # Determine target state
        if action == 'revoke':
            target_pref = False
            target_unpref = False
        elif allow_preferred is None and allow_unpreferred is None:
            # Legacy toggle
            if allowance and allowance.is_active:
                target_pref = False
                target_unpref = False
            else:
                target_pref = True
                target_unpref = True
        else:
            target_pref = bool(allow_preferred)
            target_unpref = bool(allow_unpreferred)

        # Handle complete revocation
        if not target_pref and not target_unpref:
            if allowance and allowance.is_active:
                allowance.is_active = False
                allowance.allow_preferred = False
                allowance.allow_unpreferred = False
                allowance.save()
                PatientPreferredTherapistRoster.objects.filter(patient_reg_no=reg_str).update(is_active=False)

            quota = DoctorPatientPreferenceAllowance.get_monthly_quota(year=year, month=month)
            return {
                'status': 'revoked',
                'is_allowed': False,
                'allow_preferred': False,
                'allow_unpreferred': False,
                'message': f'Allowance revoked for patient {reg_str}.',
                'quota': quota
            }

        # If activating preferred allowance, verify shared team quota
        if target_pref:
            already_has_pref = bool(allowance and allowance.is_active and allowance.allow_preferred)
            if not already_has_pref:
                quota = DoctorPatientPreferenceAllowance.get_monthly_quota(year=year, month=month)
                if quota['remaining'] <= 0:
                    return {
                        'status': 'quota_exceeded',
                        'error': f'Monthly quota limit of {quota["limit"]} patients reached for {now.strftime("%B %Y")}. Shared doctor team quota of {quota["limit"]} preferred patients reached across all doctors.',
                        'quota': quota
                    }

        doc_code = ''
        if hasattr(doctor_user, 'doctor_profile') and doctor_user.doctor_profile:
            doc_code = doctor_user.doctor_profile.doctor_id or ''
        doc_name = doctor_user.get_full_name() or doctor_user.username
        is_real_doc = getattr(doctor_user, 'role', '') == 'doctor' or bool(doc_code)
        if is_real_doc and not doc_name.lower().startswith('dr'):
            doc_name = f"Dr. {doc_name}"

        if not patient_name:
            ps = PatientSnapshot.objects.filter(pat_reg_no=reg_str).first()
            if ps:
                patient_name = ps.pat_name or ''

        if allowance:
            allowance.doctor = doctor_user
            allowance.doctor_code = doc_code or allowance.doctor_code
            allowance.doctor_name = doc_name or allowance.doctor_name
            allowance.is_active = True
            allowance.allow_preferred = target_pref
            allowance.allow_unpreferred = target_unpref
            allowance.patient_name = patient_name or allowance.patient_name
            allowance.notes = notes or allowance.notes
            allowance.save()
        else:
            allowance = DoctorPatientPreferenceAllowance.objects.create(
                doctor=doctor_user,
                doctor_code=doc_code,
                doctor_name=doc_name,
                patient_reg_no=reg_str,
                patient_name=patient_name or f"Patient {reg_str}",
                year=year,
                month=month,
                is_active=True,
                allow_preferred=target_pref,
                allow_unpreferred=target_unpref,
                notes=notes
            )

        # Reactivate roster if one existed previously
        PatientPreferredTherapistRoster.objects.filter(patient_reg_no=reg_str).update(is_active=True, allowance=allowance)

        quota = DoctorPatientPreferenceAllowance.get_monthly_quota(year=year, month=month)
        types = []
        if target_pref:
            types.append("Preferred Therapists")
        if target_unpref:
            types.append("Unpreferred Exclusions")
        allowed_str = " and ".join(types) if types else "Preferences"

        msg = f'Patient {reg_str} is now allowed for {allowed_str}.'
        if target_pref:
            msg += ' Quota will be deducted once preferred therapists are assigned by the scheduling team.'

        return {
            'status': 'allowed',
            'is_allowed': True,
            'allow_preferred': target_pref,
            'allow_unpreferred': target_unpref,
            'message': msg,
            'quota': quota
        }


def save_preferred_therapist_roster(patient_reg_no, therapist_codes=None, primary_bathing_code=None, secondary_bathing_code=None, configured_by=None, notes='', unpreferred_codes=None):
    """
    Save or update the preferred therapist roster (up to 7 therapists) and/or
    unpreferred therapists (excluded completely) for an allowed patient.
    Validations:
      - Patient must be marked as allowed by doctor in an active allowance.
      - At least 1 therapist must be specified (preferred or unpreferred).
      - If preferred therapists are selected:
          - Total preferred therapist codes must be between 1 and 7.
          - Primary and Secondary bathing codes must be in the selected preferred codes.
          - Primary bathing therapist != Secondary bathing therapist.
          - Therapists must match patient gender.
      - Overlap check: No therapist can be marked as both Preferred and Unpreferred.
    """
    reg_str = str(patient_reg_no).strip()
    if not reg_str:
        raise ValidationError("Patient registration number is required.")

    # 1. Verify patient is allowed
    allowance = DoctorPatientPreferenceAllowance.objects.filter(
        patient_reg_no=reg_str,
        is_active=True
    ).order_by('-year', '-month', '-created_at').first()

    if not allowance:
        # Fallback check by digits
        digits = ''.join(ch for ch in reg_str if ch.isdigit())
        if digits:
            allowance = DoctorPatientPreferenceAllowance.objects.filter(
                patient_reg_no=digits,
                is_active=True
            ).order_by('-year', '-month', '-created_at').first()

    if not allowance:
        raise ValidationError("Patient has not been allowed for therapist preferences by their doctor.")

    # 2. Clean preferred and unpreferred codes
    clean_codes = []
    for c_code in therapist_codes or []:
        code_str = str(c_code).strip()
        if code_str and code_str not in clean_codes:
            clean_codes.append(code_str)

    clean_unpref = []
    for u_code in unpreferred_codes or []:
        code_str = str(u_code).strip()
        if code_str and code_str not in clean_unpref:
            clean_unpref.append(code_str)

    if not clean_codes and not clean_unpref:
        raise ValidationError("Please select at least 1 preferred therapist or 1 unpreferred therapist.")

    # Check mutual exclusivity / overlap
    overlap = set(clean_codes).intersection(set(clean_unpref))
    if overlap:
        raise ValidationError(f"Therapist(s) {', '.join(overlap)} cannot be marked as both Preferred and Unpreferred.")

    # Check separate permissions granted by treating doctor
    if clean_codes and not allowance.allow_preferred:
        raise ValidationError("Treating doctor has not granted Preferred Therapist allowance for this patient (only Unpreferred Therapist exclusion is allowed).")
    if clean_unpref and not allowance.allow_unpreferred:
        raise ValidationError("Treating doctor has not granted Unpreferred Therapist exclusion allowance for this patient.")

    # 3. Validate preferred therapists if specified
    p_code = ''
    s_code = ''
    p_obj = None
    s_obj = None
    therapist_objs = []

    if clean_codes:
        max_pref = get_max_preferred_therapists()
        if len(clean_codes) > max_pref:
            raise ValidationError(f"A maximum of {max_pref} preferred therapists can be marked (selected: {len(clean_codes)}).")

        # Quota check: Quota is minused ONLY when scheduling team assigns preferred therapists!
        existing_roster = PatientPreferredTherapistRoster.objects.filter(
            patient_reg_no=reg_str,
            is_active=True
        ).first()
        already_had_preferred = bool(
            existing_roster and existing_roster.therapist_codes and len(existing_roster.therapist_codes) > 0
        )
        if not already_had_preferred:
            quota = DoctorPatientPreferenceAllowance.get_monthly_quota()
            if quota['remaining'] <= 0:
                raise ValidationError(
                    f"Hospital shared quota limit of {quota['limit']} preferred patients reached for this month. "
                    f"All {quota['limit']} slots have already been assigned therapists by the scheduling team. "
                    f"Cannot assign preferred therapists for this patient until an active patient is discharged or quota is released."
                )

        p_code = str(primary_bathing_code).strip() if primary_bathing_code else ''
        s_code = str(secondary_bathing_code).strip() if secondary_bathing_code else ''

        if not p_code:
            raise ValidationError("Primary Bathing Therapist is required when preferred therapists are selected.")
        if not s_code:
            raise ValidationError("Secondary Bathing Therapist is required when preferred therapists are selected.")

        if p_code not in clean_codes:
            raise ValidationError(f"Primary Bathing Therapist ({p_code}) must be one of the selected preferred therapists.")
        if s_code not in clean_codes:
            raise ValidationError(f"Secondary Bathing Therapist ({s_code}) must be one of the selected preferred therapists.")
        if p_code == s_code:
            raise ValidationError("Primary and Secondary Bathing Therapists cannot be the same therapist.")

        therapist_objs = list(TherapistMaster.objects.filter(therapist_code__in=clean_codes, is_active=True))
        p_obj = next((t for t in therapist_objs if t.therapist_code == p_code), None)
        s_obj = next((t for t in therapist_objs if t.therapist_code == s_code), None)

        # Check if any selected preferred therapist is already assigned to ANOTHER active patient's preferred roster
        other_active_rosters = PatientPreferredTherapistRoster.objects.filter(is_active=True).exclude(patient_reg_no=reg_str)
        digits = ''.join(ch for ch in reg_str if ch.isdigit())
        if digits and digits != reg_str:
            other_active_rosters = other_active_rosters.exclude(patient_reg_no=digits)

        from allocation_engine.core.primitives.patient_utils import is_patient_active
        conflicts = []
        for o_roster in other_active_rosters:
            if not is_patient_active(o_roster.patient_reg_no):
                continue
            if o_roster.allowance and (not o_roster.allowance.is_active or not o_roster.allowance.allow_preferred):
                continue
            o_codes = set(o_roster.therapist_codes or [])
            overlap = set(clean_codes).intersection(o_codes)
            if overlap:
                o_name = o_roster.patient_name or f"Patient {o_roster.patient_reg_no}"
                for c in overlap:
                    t_master = next((t for t in therapist_objs if t.therapist_code == c), None)
                    t_name = t_master.therapist_name if t_master else c
                    conflicts.append(f"{t_name} ({c}) is already selected for {o_name} ({o_roster.patient_reg_no})")

        if conflicts:
            raise ValidationError(
                f"Cannot select preferred therapist: {'; '.join(conflicts)}. "
                f"A therapist can only be selected as preferred for one patient."
            )

    # 4. Resolve unpreferred therapist objects
    unpref_objs = list(TherapistMaster.objects.filter(therapist_code__in=clean_unpref, is_active=True)) if clean_unpref else []

    # Validate therapist gender matches patient desired gender for both preferred and unpreferred
    patient_sex = None
    patient_age = None
    ps = PatientSnapshot.objects.filter(pat_reg_no=reg_str).first()
    if ps:
        patient_sex = ps.pat_sex
        patient_age = ps.pat_age
    if not patient_sex:
        try:
            from MySql_Data_pull.models import Registration
            d = ''.join(ch for ch in reg_str if ch.isdigit())
            if d:
                h_r = Registration.objects.using('therapy_db').filter(pat_reg_no=int(d)).values('pat_sex', 'pat_age').first()
                if h_r:
                    patient_sex = h_r.get('pat_sex')
                    patient_age = h_r.get('pat_age')
        except Exception:
            pass

    if patient_sex:
        from allocation_engine.core.primitives.patient_utils import resolve_desired_gender
        desired_gender = resolve_desired_gender(patient_sex, patient_age)
        for t_obj in therapist_objs:
            t_g = str(t_obj.therapist_gender or '').strip().lower()
            if t_g and t_g != desired_gender:
                raise ValidationError(
                    f"Therapist {t_obj.therapist_name} ({t_obj.therapist_code}) is {t_obj.therapist_gender}, but patient requires {desired_gender.capitalize()} therapist. Only {desired_gender.capitalize()} therapists can be selected."
                )
        for u_obj in unpref_objs:
            u_g = str(u_obj.therapist_gender or '').strip().lower()
            if u_g and u_g != desired_gender:
                raise ValidationError(
                    f"Unpreferred Therapist {u_obj.therapist_name} ({u_obj.therapist_code}) is {u_obj.therapist_gender}, but patient requires {desired_gender.capitalize()} therapist. Only {desired_gender.capitalize()} therapists can be selected."
                )

    patient_name = allowance.patient_name
    if not patient_name:
        ps = PatientSnapshot.objects.filter(pat_reg_no=reg_str).first()
        if ps:
            patient_name = ps.pat_name or ''

    with transaction.atomic():
        roster, _ = PatientPreferredTherapistRoster.objects.update_or_create(
            patient_reg_no=reg_str,
            defaults={
                'patient_name': patient_name or f"Patient {reg_str}",
                'allowance': allowance,
                'therapist_codes': clean_codes,
                'unpreferred_therapist_codes': clean_unpref,
                'primary_bathing_therapist': p_obj,
                'primary_bathing_code': p_code,
                'secondary_bathing_therapist': s_obj,
                'secondary_bathing_code': s_code,
                'is_active': True,
                'configured_by': configured_by,
                'notes': notes or ''
            }
        )
        roster.therapists.set(therapist_objs)
        roster.unpreferred_therapists.set(unpref_objs)

        # Synchronize with TherapistPreferenceRequest for backwards compatibility
        try:
            from .models import TherapistPreferenceRequest
            pref_req, _ = TherapistPreferenceRequest.objects.update_or_create(
                patient_id=reg_str,
                defaults={
                    'patient_name': patient_name or f"Patient {reg_str}",
                    'preferred_therapist_codes': clean_codes,
                    'preferred_therapist_names': [t.therapist_name for t in therapist_objs],
                    'unpreferred_therapist_codes': clean_unpref,
                    'unpreferred_therapist_names': [t.therapist_name for t in unpref_objs],
                    'status': 'APPROVED',
                    'is_active': True,
                    'action_by': configured_by,
                    'action_date': timezone.now(),
                    'treating_doctor_code': allowance.doctor_code or '',
                    'treating_doctor_name': allowance.doctor_name or '',
                    'notes': notes or 'Configured by scheduling team via allowance roster'
                }
            )
            pref_req.preferred_therapists.set(therapist_objs)
            pref_req.unpreferred_therapists.set(unpref_objs)
        except Exception as e:
            print(f"[WARN] Error syncing TherapistPreferenceRequest: {e}")

        # Auto-reassign upcoming bookings for this patient with newly preferred therapists
        try:
            reassign_patient_upcoming_bookings_with_roster(reg_str)
        except Exception as e:
            print(f"[WARN] Error auto-reassigning upcoming bookings for {reg_str}: {e}")

    return roster


def revoke_preferred_therapist_roster(patient_reg_no, revoked_by=None):
    """
    Revoke/clear the configured preferred and unpreferred therapist roster for a patient.
    Deactivates the active PatientPreferredTherapistRoster (and synced TherapistPreferenceRequest),
    releasing any occupied monthly quota slot and freeing assigned therapists.
    """
    reg_str = str(patient_reg_no).strip()
    if not reg_str:
        raise ValidationError("Patient registration number is required.")

    digits = ''.join(ch for ch in reg_str if ch.isdigit())
    reg_variants = [reg_str]
    if digits and digits not in reg_variants:
        reg_variants.append(digits)

    with transaction.atomic():
        rosters = list(
            PatientPreferredTherapistRoster.objects.filter(
                patient_reg_no__in=reg_variants,
                is_active=True,
            )
        )
        if not rosters:
            raise ValidationError("No active therapist preferences found to revoke for this patient.")

        for r in rosters:
            r.therapist_codes = []
            r.unpreferred_therapist_codes = []
            r.primary_bathing_therapist = None
            r.primary_bathing_code = ''
            r.secondary_bathing_therapist = None
            r.secondary_bathing_code = ''
            r.is_active = False
            if revoked_by and getattr(revoked_by, 'is_authenticated', False):
                r.configured_by = revoked_by
            r.save()
            r.therapists.clear()
            r.unpreferred_therapists.clear()

        try:
            from .models import TherapistPreferenceRequest
            for pref_req in TherapistPreferenceRequest.objects.filter(
                patient_id__in=reg_variants,
                is_active=True,
            ):
                pref_req.preferred_therapist_codes = []
                pref_req.preferred_therapist_names = []
                pref_req.unpreferred_therapist_codes = []
                pref_req.unpreferred_therapist_names = []
                pref_req.is_active = False
                if revoked_by and getattr(revoked_by, 'is_authenticated', False):
                    pref_req.action_by = revoked_by
                    pref_req.action_date = timezone.now()
                pref_req.save()
                pref_req.preferred_therapists.clear()
                pref_req.unpreferred_therapists.clear()
        except Exception as e:
            print(f"[WARN] Error clearing TherapistPreferenceRequest on revoke: {e}")

    return rosters[0]


def _log_vip_displacement_audit(
    conf_booking,
    allocation,
    target_date,
    old_slot,
    therapist_master,
    replacement_therapist,
    before_therapists,
    after_therapists,
    reason_text,
    *,
    auto_rescheduled=False,
    was_draft=False,
    vip_name='',
    vip_reg='',
):
    """Record VIP preemption displacement details in SchedulingAuditLog (and BookingRescheduleHistory when slot moved)."""
    try:
        from Sheduling.models import SchedulingAuditLog, BookingRescheduleHistory
        from masters.models import get_staying_room_display_number

        pat = getattr(allocation, 'patient', None) if allocation else None
        old_slot_label = (
            old_slot.slot_time.strftime('%I:%M %p')
            if old_slot and getattr(old_slot, 'slot_time', None)
            else '—'
        )
        new_slot = getattr(conf_booking, 'timeslot', None) if conf_booking else old_slot
        new_slot_label = (
            new_slot.slot_time.strftime('%I:%M %p')
            if new_slot and getattr(new_slot, 'slot_time', None)
            else old_slot_label
        )
        rep_grade = getattr(getattr(therapist_master, 'therapist_grade', None), 'name', '') or ''
        repl_grade = (
            getattr(getattr(replacement_therapist, 'therapist_grade', None), 'name', '') or ''
            if replacement_therapist
            else ''
        )
        room_obj = getattr(conf_booking, 'room', None) if conf_booking else None
        stay_room = ''
        if pat and getattr(pat, 'pat_room_no', None):
            stay_room = get_staying_room_display_number(pat.pat_room_no) or pat.pat_room_no

        SchedulingAuditLog.objects.create(
            booking=conf_booking,
            allocation=allocation,
            change_type='reschedule' if auto_rescheduled else 'allocation_change',
            patient_name=getattr(pat, 'pat_name', '') if pat else '',
            patient_reg_no=getattr(pat, 'pat_reg_no', '') if pat else '',
            patient_room_no=stay_room,
            therapy_name=(getattr(allocation, 'therapy_name', '') or '') if allocation else '',
            therapy_code=(getattr(allocation, 'therapy_code', '') or '') if allocation else '',
            schedule_date=target_date,
            time_slot_label=new_slot_label,
            room_number=room_obj.room_no if room_obj else '—',
            replaced_therapist_code=getattr(therapist_master, 'therapist_code', '') or '',
            replaced_therapist_name=getattr(therapist_master, 'therapist_name', '') or '',
            replaced_therapist_grade=rep_grade,
            replaced_therapist_was_bathing=False,
            replacement_therapist_code=getattr(replacement_therapist, 'therapist_code', '') if replacement_therapist else '',
            replacement_therapist_name=getattr(replacement_therapist, 'therapist_name', '') if replacement_therapist else '',
            replacement_therapist_grade=repl_grade,
            replacement_therapist_is_bathing=bool(getattr(replacement_therapist, 'is_bathing_therapist', False)) if replacement_therapist else False,
            before_state={
                'vip_preemption': True,
                'auto_rescheduled': bool(auto_rescheduled),
                'was_draft': bool(was_draft),
                'vip_patient_name': vip_name or '',
                'vip_patient_reg_no': vip_reg or '',
                'old_slot_id': getattr(old_slot, 'id', None),
                'old_slot_label': old_slot_label,
                'therapists': before_therapists or [],
            },
            after_state={
                'vip_preemption': True,
                'auto_rescheduled': bool(auto_rescheduled),
                'new_slot_id': getattr(new_slot, 'id', None),
                'new_slot_label': new_slot_label,
                'therapists': after_therapists or [],
            },
            reason=reason_text,
            changed_by_name='System (VIP Auto-Reschedule)' if auto_rescheduled else 'System (VIP Preemption)',
        )
    except Exception as log_err:
        print(f"[WARN] Error creating VIP displacement audit log: {log_err}")


_auto_reschedule_local = None


def _get_active_auto_reschedule_set():
    global _auto_reschedule_local
    import threading
    if _auto_reschedule_local is None:
        _auto_reschedule_local = threading.local()
    s = getattr(_auto_reschedule_local, 'active_ids', None)
    if s is None:
        s = set()
        _auto_reschedule_local.active_ids = s
    return s


def _auto_reschedule_displaced_booking(
    conf_booking,
    allocation,
    target_date,
    slot_master,
    therapist_master,
    before_slot,
    before_room,
    before_therapists,
    vip_name='',
    vip_reg='',
):
    """
    Automatically reschedule a displaced non-VIP booking across available therapists/slots
    so it does not appear in the manual Rescheduling queue unless no slot/therapist exists.
    """
    if not conf_booking or not getattr(conf_booking, 'allocation_id', None):
        return False

    active_ids = _get_active_auto_reschedule_set()
    if conf_booking.pk in active_ids:
        return False

    from allocation_engine.rescheduling.visit_rescheduler import expand_therapies_for_visit
    from allocation_engine.core.primitives.booking_persistence import (
        get_booking_therapist_satisfaction,
        cleanup_failed_booking_resources,
    )
    from Sheduling.models import BookingRescheduleHistory

    active_ids.add(conf_booking.pk)
    try:
        succeeded = False
        for allow_helping in (False, True):
            tasks = expand_therapies_for_visit(
                conf_booking.allocation_id,
                target_date,
                create_bookings=True,
                allow_helping_fallback=allow_helping,
            )
            conf_booking.refresh_from_db()
            satisfied, _, _ = get_booking_therapist_satisfaction(conf_booking)
            if conf_booking.status == 'scheduled' and satisfied and isinstance(tasks, list) and any(
                t.get('booking_id') == conf_booking.pk and t.get('status') == 'BOOKED' for t in tasks
            ):
                succeeded = True
                break

        if not succeeded:
            cleanup_failed_booking_resources(
                conf_booking,
                failure_reason='Displaced: Preferred therapist reassigned to VIP patient. Needs rescheduling.',
            )
            return False

        conf_booking.failure_reason = ''
        conf_booking.save(update_fields=['failure_reason', 'updated_at'])

        after_assignments = list(
            conf_booking.assignments.filter(status='assigned').select_related('therapist')
        )
        after_therapists = [
            {
                'code': a.therapist.therapist_code,
                'name': a.therapist.therapist_name or a.therapist.therapist_code,
            }
            for a in after_assignments
            if getattr(a, 'therapist', None)
        ]
        old_slot_label = (
            before_slot.slot_time.strftime('%I:%M %p')
            if before_slot and getattr(before_slot, 'slot_time', None)
            else '—'
        )
        t_label = getattr(therapist_master, 'therapist_name', None) or getattr(therapist_master, 'therapist_code', '')
        reason_text = (
            f"Auto-rescheduled due to VIP preferred therapist reassignment "
            f"({t_label} moved to VIP patient at {old_slot_label})"
        )
        try:
            BookingRescheduleHistory.objects.create(
                booking=conf_booking,
                allocation=allocation or conf_booking.allocation,
                before_date=target_date,
                before_slot=before_slot,
                before_room=before_room,
                before_therapists=before_therapists,
                after_date=conf_booking.date,
                after_slot=conf_booking.timeslot,
                after_room=conf_booking.room,
                after_therapists=after_therapists,
                reason=reason_text,
            )
        except Exception as hist_err:
            print(f"[WARN] Error saving VIP auto-reschedule history: {hist_err}")

        first_repl = None
        if after_assignments and getattr(after_assignments[0], 'therapist', None):
            first_repl = TherapistMaster.objects.filter(
                therapist_code=after_assignments[0].therapist.therapist_code
            ).first()

        _log_vip_displacement_audit(
            conf_booking=conf_booking,
            allocation=allocation or conf_booking.allocation,
            target_date=target_date,
            old_slot=before_slot or slot_master,
            therapist_master=therapist_master,
            replacement_therapist=first_repl,
            before_therapists=before_therapists,
            after_therapists=after_therapists,
            reason_text=reason_text,
            auto_rescheduled=True,
            was_draft=False,
            vip_name=vip_name,
            vip_reg=vip_reg,
        )
        print(
            f"[VIP PREEMPTION] Auto-rescheduled non-VIP booking {conf_booking.id} "
            f"from {old_slot_label} -> {getattr(conf_booking, 'timeslot', None)} "
            f"with therapists {[a['code'] for a in after_therapists]}"
        )
        return True
    finally:
        active_ids.discard(conf_booking.pk)


def can_displace_therapist_for_slot(therapist_obj, target_date, slot_obj, caller_priority_ranks=None):
    """
    Read-only check (zero DB writes) for whether therapist_obj can be displaced
    from an existing booking at (target_date, slot_obj) for a higher-priority caller.
    """
    from Patient.models import TherapistBooking
    from Sheduling.models import Booking
    from masters.models import TherapistMaster, SlotMaster
    from Sheduling.vip_service import is_patient_vip
    from allocation_engine.core.allocators.prioritization import (
        get_patient_category_priority,
        get_patient_priority_ranks,
    )

    if isinstance(therapist_obj, str):
        therapist_master = TherapistMaster.objects.filter(therapist_code=therapist_obj, is_active=True).first()
    elif hasattr(therapist_obj, 'therapist_code'):
        therapist_master = TherapistMaster.objects.filter(therapist_code=therapist_obj.therapist_code).first() or therapist_obj
    else:
        therapist_master = therapist_obj
    if not therapist_master:
        return False

    slot_master = None
    if isinstance(slot_obj, SlotMaster):
        slot_master = slot_obj
    elif isinstance(slot_obj, int):
        slot_master = SlotMaster.objects.filter(pk=slot_obj).first() or SlotMaster.objects.filter(slot_number=slot_obj).first()
    elif isinstance(slot_obj, str):
        slot_master = SlotMaster.objects.filter(slot_name=slot_obj).first()
    if not slot_master:
        slot_master = slot_obj

    tb_qs = TherapistBooking.objects.filter(
        therapist=therapist_master,
        date=target_date,
        time_slot=slot_master,
        status='BOOKED',
    ).select_related('visit', 'visit__patient')

    active_conflicts = []
    for tb_row in tb_qs:
        if tb_row.visit and getattr(tb_row.visit, 'status', None) == 'cancelled':
            continue
        if tb_row.visit:
            has_active_bk = Booking.objects.filter(
                allocation=tb_row.visit,
                date=target_date,
                timeslot=slot_master,
            ).exclude(status__in=['cancelled', 'failed']).exists()
            if not has_active_bk and Booking.objects.filter(allocation=tb_row.visit, date=target_date).exists():
                continue
        active_conflicts.append(tb_row)

    if not active_conflicts:
        return True

    conflict_tb = active_conflicts[0]
    conf_pat = getattr(getattr(conflict_tb, 'visit', None), 'patient', None)
    if not conf_pat and conflict_tb.patient_id:
        from Sheduling.models import PatientSnapshot
        conf_pat = PatientSnapshot.objects.filter(pat_reg_no=str(conflict_tb.patient_id)).first()
        if not conf_pat and str(conflict_tb.patient_id).isdigit():
            conf_pat = PatientSnapshot.objects.filter(id=int(conflict_tb.patient_id)).first()

    conf_is_vip = bool(is_patient_vip(conf_pat) or is_patient_vip(conflict_tb.patient_id))
    conf_roster = get_active_preferred_roster(conf_pat or conflict_tb.patient_id)
    conf_has_this_pref = bool(conf_roster and therapist_master.therapist_code in conf_roster.get('therapist_codes_set', set()))

    if caller_priority_ranks is None:
        if conf_is_vip or conf_has_this_pref:
            return False
        return True

    conf_alloc = getattr(conflict_tb, 'visit', None)
    conf_cat = get_patient_category_priority(conf_pat, allocation=conf_alloc)
    conf_ranks = get_patient_priority_ranks(
        conf_cat,
        has_preferred=bool(conf_roster and conf_roster.get('therapist_codes_set')),
        is_vip=conf_is_vip,
        allocation=conf_alloc,
    )
    if conf_has_this_pref and caller_priority_ranks[0] >= conf_ranks[0]:
        return False
    return tuple(caller_priority_ranks) < tuple(conf_ranks)


def displace_non_vip_therapist_for_slot(therapist_obj, target_date, slot_obj, exclude_therapist_codes=None, vip_patient=None, caller_priority_ranks=None):
    """
    If therapist_obj is booked by a non-VIP patient at target_date + slot_obj:
    Displace the therapist from the non-VIP booking and assign an alternative available therapist
    to that non-VIP booking, so therapist_obj becomes free for the VIP patient.
    If no alternative therapist is available at that slot, mark the non-VIP booking for rescheduling
    so they receive a new therapist/slot, ensuring the VIP patient gets their preferred therapist.
    """
    from Patient.models import TherapistBooking, Therapist
    from Sheduling.models import BookingAssignment, Booking
    from masters.models import TherapistMaster, SlotMaster
    from Sheduling.vip_service import is_patient_vip

    # Resolve therapist_obj to TherapistMaster
    therapist_master = None
    if isinstance(therapist_obj, str):
        therapist_master = TherapistMaster.objects.filter(therapist_code=therapist_obj, is_active=True).first()
    elif hasattr(therapist_obj, 'therapist_code'):
        therapist_master = TherapistMaster.objects.filter(therapist_code=therapist_obj.therapist_code).first() or therapist_obj
    else:
        therapist_master = therapist_obj

    if not therapist_master:
        return True

    # Resolve slot_obj to SlotMaster
    slot_master = None
    if isinstance(slot_obj, SlotMaster):
        slot_master = slot_obj
    elif isinstance(slot_obj, int):
        slot_master = SlotMaster.objects.filter(pk=slot_obj).first() or SlotMaster.objects.filter(slot_number=slot_obj).first()
    elif isinstance(slot_obj, str):
        slot_master = SlotMaster.objects.filter(slot_name=slot_obj).first()
        if not slot_master and slot_obj.isdigit():
            slot_master = SlotMaster.objects.filter(slot_number=int(slot_obj)).first()
    if not slot_master:
        slot_master = slot_obj

    active_conflicts = []
    for tb_row in TherapistBooking.objects.filter(
        therapist=therapist_master,
        date=target_date,
        time_slot=slot_master,
        status='BOOKED'
    ).select_related('visit', 'visit__patient'):
        # Clean up stale TherapistBooking rows belonging to cancelled allocations or cancelled/failed bookings
        if tb_row.visit and getattr(tb_row.visit, 'status', None) == 'cancelled':
            tb_row.delete()
            continue
        if tb_row.visit:
            has_active_bk = Booking.objects.filter(
                allocation=tb_row.visit,
                date=target_date,
                timeslot=slot_master,
            ).exclude(status__in=['cancelled', 'failed']).exists()
            if not has_active_bk and Booking.objects.filter(
                allocation=tb_row.visit,
                date=target_date,
            ).exists():
                tb_row.delete()
                continue
        active_conflicts.append(tb_row)

    if not active_conflicts:
        return True  # Already free

    conflict_tb = active_conflicts[0]

    # Check if conflicting patient is VIP
    conf_pat = getattr(getattr(conflict_tb, 'visit', None), 'patient', None)
    if not conf_pat and conflict_tb.patient_id:
        from Sheduling.models import PatientSnapshot
        conf_pat = PatientSnapshot.objects.filter(pat_reg_no=str(conflict_tb.patient_id)).first()
        if not conf_pat and str(conflict_tb.patient_id).isdigit():
            conf_pat = PatientSnapshot.objects.filter(id=int(conflict_tb.patient_id)).first()

    conf_is_vip = bool(is_patient_vip(conf_pat) or is_patient_vip(conflict_tb.patient_id))
    conf_roster = get_active_preferred_roster(conf_pat or conflict_tb.patient_id)
    conf_has_this_pref = bool(conf_roster and therapist_master.therapist_code in conf_roster.get('therapist_codes_set', set()))

    if caller_priority_ranks is not None:
        from allocation_engine.core.allocators.prioritization import (
            get_patient_category_priority,
            get_patient_priority_ranks,
        )
        conf_alloc = getattr(conflict_tb, 'visit', None)
        conf_cat = get_patient_category_priority(conf_pat, allocation=conf_alloc)
        conf_ranks = get_patient_priority_ranks(
            conf_cat,
            has_preferred=bool(conf_roster and conf_roster.get('therapist_codes_set')),
            is_vip=conf_is_vip,
            allocation=conf_alloc,
        )
        if conf_has_this_pref and caller_priority_ranks[0] >= conf_ranks[0]:
            return False
        if tuple(caller_priority_ranks) >= tuple(conf_ranks):
            return False
    else:
        if conf_is_vip:
            # Conflicting patient is also VIP, cannot displace
            return False
        if conf_has_this_pref:
            # Conflicting patient holds this therapist in their own preferred roster, cannot displace
            return False

    from django.db.models import Q

    # Find the conflicting Booking & BookingAssignment (prefer active booking on conflict_tb.visit)
    conf_booking = None
    if conflict_tb.visit:
        conf_booking = Booking.objects.filter(
            allocation=conflict_tb.visit,
            date=target_date,
            timeslot=slot_master,
        ).exclude(status__in=['cancelled', 'failed']).first()
        if not conf_booking:
            conf_booking = Booking.objects.filter(
                allocation=conflict_tb.visit,
                date=target_date,
            ).exclude(status__in=['cancelled', 'failed']).first()

    conf_ba_qs = BookingAssignment.objects.filter(
        booking_date=target_date,
        booking_timeslot=slot_master,
        therapist__therapist_code=therapist_master.therapist_code,
        status='assigned',
    ).exclude(booking__status__in=['cancelled', 'failed'])
    if conf_booking:
        conf_ba = conf_ba_qs.filter(booking=conf_booking).first() or conf_ba_qs.first()
    else:
        conf_ba = conf_ba_qs.first()
        conf_booking = getattr(conf_ba, 'booking', None)

    # Find replacement therapist for non-VIP booking
    t_gender = getattr(therapist_master, 'therapist_gender', 'Female')
    is_bath = bool(getattr(conflict_tb, 'is_bathing', False))

    excl_set = set()
    for item in (exclude_therapist_codes or []):
        if not item:
            continue
        if isinstance(item, str):
            excl_set.add(item.strip())
        elif hasattr(item, 'therapist_code'):
            excl_set.add(str(item.therapist_code).strip())
    if therapist_master and getattr(therapist_master, 'therapist_code', None):
        excl_set.add(str(therapist_master.therapist_code).strip())

    # Reserve therapist_master + caller-protected VIP therapists during displacement/auto-reschedule
    caller_reserved_codes = set(excl_set)

    if conf_booking:
        other_ba_codes = BookingAssignment.objects.filter(
            booking=conf_booking,
            status='assigned',
        ).exclude(
            therapist__therapist_code=therapist_master.therapist_code
        ).values_list('therapist__therapist_code', flat=True)
        excl_set.update(str(c).strip() for c in other_ba_codes if c)

    # Also avoid assigning an unpreferred therapist to the displaced patient
    if conf_pat or conflict_tb.patient_id:
        try:
            from Sheduling.preference_views import get_active_patient_therapist_preferences
            _, conf_unpref = get_active_patient_therapist_preferences(conf_pat or conflict_tb.patient_id)
            if conf_unpref:
                excl_set.update(str(c).strip() for c in conf_unpref if c)
        except Exception:
            pass
        if conf_roster and conf_roster.get('unpreferred_codes_set'):
            excl_set.update(str(c).strip() for c in conf_roster['unpreferred_codes_set'] if c)

    old_therapy_name = conflict_tb.therapy_name
    old_patient_id = conflict_tb.patient_id
    old_visit = conflict_tb.visit
    old_therapy = getattr(conflict_tb, 'therapy', None)
    treatment_for_check = old_therapy or old_therapy_name

    def _find_replacement_with_cap(cap):
        # 1. Regular active therapists (prefer bathing-qualified when is_bath)
        if is_bath:
            for cand in TherapistMaster.objects.filter(
                is_active=True,
                is_helping_therapist=False,
                is_bathing_therapist=True,
                therapist_gender__iexact=t_gender
            ).exclude(therapist_code__in=excl_set):
                if cand.id != therapist_master.id and str(cand.therapist_code).strip() not in excl_set and is_therapist_available(cand, target_date, slot_master, therapy_name=treatment_for_check, max_sessions=cap):
                    return cand

        # 2. Any regular active therapist of same gender
        for cand in TherapistMaster.objects.filter(
            is_active=True,
            is_helping_therapist=False,
            therapist_gender__iexact=t_gender
        ).exclude(therapist_code__in=excl_set):
            if cand.id != therapist_master.id and str(cand.therapist_code).strip() not in excl_set and is_therapist_available(cand, target_date, slot_master, therapy_name=treatment_for_check, max_sessions=cap):
                return cand

        # 3. Helping Therapists (prefer bathing-qualified when is_bath)
        if is_bath:
            for cand in TherapistMaster.objects.filter(
                is_active=True,
                is_helping_therapist=True,
                is_bathing_therapist=True,
                therapist_gender__iexact=t_gender
            ).exclude(therapist_code__in=excl_set):
                if cand.id != therapist_master.id and str(cand.therapist_code).strip() not in excl_set and is_therapist_available(cand, target_date, slot_master, therapy_name=treatment_for_check, max_sessions=cap):
                    return cand

        for cand in TherapistMaster.objects.filter(
            is_active=True,
            is_helping_therapist=True,
            therapist_gender__iexact=t_gender
        ).exclude(therapist_code__in=excl_set):
            if cand.id != therapist_master.id and str(cand.therapist_code).strip() not in excl_set and is_therapist_available(cand, target_date, slot_master, therapy_name=treatment_for_check, max_sessions=cap):
                return cand
        return None

    replacement = _find_replacement_with_cap(5) or _find_replacement_with_cap(6)

    was_draft_booking = bool(conf_booking and conf_booking.status == 'draft')
    before_slot = getattr(conf_booking, 'timeslot', None) or slot_master
    before_room = getattr(conf_booking, 'room', None)
    before_therapists = []
    if conf_booking:
        before_therapists = [
            {
                'code': a.therapist.therapist_code,
                'name': a.therapist.therapist_name or a.therapist.therapist_code,
            }
            for a in BookingAssignment.objects.filter(booking=conf_booking, status='assigned').select_related('therapist')
            if getattr(a, 'therapist', None)
        ]

    vip_name = ''
    vip_reg = ''
    if vip_patient is not None:
        if isinstance(vip_patient, (str, int)):
            vip_key = str(vip_patient).strip()
            from Sheduling.models import PatientSnapshot
            vp = PatientSnapshot.objects.filter(pat_reg_no=vip_key).first()
            if not vp and vip_key.isdigit():
                vp = PatientSnapshot.objects.filter(id=int(vip_key)).first()
            if vp:
                vip_name = getattr(vp, 'pat_name', '') or ''
                vip_reg = getattr(vp, 'pat_reg_no', '') or vip_key
            else:
                vip_reg = vip_key
        elif hasattr(vip_patient, 'pat_reg_no'):
            vip_name = getattr(vip_patient, 'pat_name', '') or ''
            vip_reg = getattr(vip_patient, 'pat_reg_no', '') or ''
        elif hasattr(vip_patient, 'patient'):
            vip_name = getattr(vip_patient.patient, 'pat_name', '') or ''
            vip_reg = getattr(vip_patient.patient, 'pat_reg_no', '') or ''

    from allocation_engine.core.allocators.therapist_availability import vip_slot_reservation
    from allocation_engine.core.primitives.booking_persistence import get_booking_therapist_satisfaction

    pre_satisfied, pre_req_cnt, pre_act_cnt = (
        get_booking_therapist_satisfaction(conf_booking)
        if (conf_booking and not was_draft_booking)
        else (False, 0, 0)
    )

    # Release therapist_master from non-VIP booking
    conflict_tb.delete()
    BookingAssignment.objects.filter(
        booking_date=target_date,
        booking_timeslot=slot_master,
        therapist__therapist_code=therapist_master.therapist_code
    ).delete()

    with vip_slot_reservation(target_date, slot_master, caller_reserved_codes):
        if replacement and conf_booking:
            # Assign replacement to non-VIP booking
            from allocation_engine.core.primitives.booking_persistence import create_therapist_booking_safe
            new_tb, new_tb_created = create_therapist_booking_safe(
                therapist=replacement,
                date=target_date,
                time_slot=slot_master,
                therapy_name=old_therapy_name,
                patient_id=old_patient_id,
                visit=old_visit,
                is_bathing=is_bath
            )
            if not new_tb or (old_visit and new_tb.visit_id != old_visit.id):
                # If safe creation blocked due to omission/limit/conflict, do not assign
                replacement = None
            else:
                try:
                    th_patient, _ = Therapist.objects.get_or_create(
                        therapist_code=replacement.therapist_code,
                        defaults={
                            'therapist_name': getattr(replacement, 'therapist_name', replacement.therapist_code),
                            'therapist_grade': getattr(getattr(replacement, 'therapist_grade', None), 'name', 'Therapist'),
                            'is_bathing_therapist': getattr(replacement, 'is_bathing_therapist', False)
                        }
                    )
                    # Only clear stale/cancelled/failed or same-booking assignments — never steal from another active booking
                    BookingAssignment.objects.filter(
                        therapist=th_patient,
                        booking_date=target_date,
                        booking_timeslot=slot_master
                    ).filter(
                        Q(booking=conf_booking)
                        | Q(booking__status__in=['cancelled', 'failed'])
                        | Q(booking__allocation__status='cancelled')
                    ).delete()
                    active_other_ba = BookingAssignment.objects.filter(
                        therapist=th_patient,
                        booking_date=target_date,
                        booking_timeslot=slot_master,
                        status='assigned',
                    ).exclude(booking=conf_booking).exists()
                    if active_other_ba:
                        if new_tb_created:
                            new_tb.delete()
                        replacement = None
                    else:
                        new_ba = BookingAssignment.objects.create(
                            booking=conf_booking,
                            therapist=th_patient,
                            role=conf_ba.role if conf_ba else ('Bathing' if is_bath else 'Assistant'),
                            status='assigned',
                            booking_date=target_date,
                            booking_timeslot=slot_master
                        )
                        if not was_draft_booking:
                            satisfied, req_cnt, act_cnt = get_booking_therapist_satisfaction(conf_booking)
                            if (pre_satisfied and not satisfied) or (act_cnt < pre_act_cnt):
                                print(
                                    f"[VIP PREEMPTION] Booking {conf_booking.id} dropped therapists "
                                    f"({act_cnt}/{req_cnt}, was {pre_act_cnt}/{pre_req_cnt}) after replacing "
                                    f"{therapist_master.therapist_code} — falling back to auto-reschedule."
                                )
                                new_ba.delete()
                                if new_tb_created:
                                    new_tb.delete()
                                replacement = None
                        if replacement:
                            if not was_draft_booking:
                                conf_booking.status = 'scheduled'
                                conf_booking.failure_reason = ""
                                conf_booking.save(update_fields=['status', 'failure_reason', 'updated_at'])
                            after_therapists = [
                                {
                                    'code': a.therapist.therapist_code,
                                    'name': a.therapist.therapist_name or a.therapist.therapist_code,
                                }
                                for a in BookingAssignment.objects.filter(booking=conf_booking, status='assigned').select_related('therapist')
                                if getattr(a, 'therapist', None)
                            ]
                            t_old_label = getattr(therapist_master, 'therapist_name', None) or therapist_master.therapist_code
                            t_new_label = getattr(replacement, 'therapist_name', None) or replacement.therapist_code
                            _log_vip_displacement_audit(
                                conf_booking=conf_booking,
                                allocation=old_visit,
                                target_date=target_date,
                                old_slot=before_slot,
                                therapist_master=therapist_master,
                                replacement_therapist=replacement,
                                before_therapists=before_therapists,
                                after_therapists=after_therapists,
                                reason_text=f"VIP preferred therapist preemption: {t_old_label} reassigned to VIP patient; replaced with {t_new_label}.",
                                auto_rescheduled=False,
                                was_draft=was_draft_booking,
                                vip_name=vip_name,
                                vip_reg=vip_reg,
                            )
                            print(f"[VIP PREEMPTION] Displaced {therapist_master.therapist_code} from non-VIP booking {conf_booking.id}; assigned new therapist {replacement.therapist_code} (was_draft={was_draft_booking}).")
                except Exception as e:
                    print(f"[WARN] Error assigning replacement in BookingAssignment: {e}")
                    if new_tb_created and new_tb and new_tb.pk:
                        try:
                            new_tb.delete()
                        except Exception:
                            pass
                    replacement = None

        if not replacement and conf_booking and not was_draft_booking:
            # No alternative therapist available at this slot -> auto-reschedule to another available slot/therapist
            rescheduled_ok = _auto_reschedule_displaced_booking(
                conf_booking=conf_booking,
                allocation=old_visit,
                target_date=target_date,
                slot_master=slot_master,
                therapist_master=therapist_master,
                before_slot=before_slot,
                before_room=before_room,
                before_therapists=before_therapists,
                vip_name=vip_name,
                vip_reg=vip_reg,
            )
            if not rescheduled_ok:
                print(f"[VIP PREEMPTION] Displaced {therapist_master.therapist_code} from non-VIP booking {conf_booking.id}; auto-reschedule found no available slot/therapist.")
        elif not replacement and conf_booking and was_draft_booking:
            t_old_label = getattr(therapist_master, 'therapist_name', None) or therapist_master.therapist_code
            _log_vip_displacement_audit(
                conf_booking=conf_booking,
                allocation=old_visit,
                target_date=target_date,
                old_slot=before_slot,
                therapist_master=therapist_master,
                replacement_therapist=None,
                before_therapists=before_therapists,
                after_therapists=[],
                reason_text=f"VIP preferred therapist preemption: {t_old_label} reassigned to VIP patient before Pass 2 completion.",
                auto_rescheduled=False,
                was_draft=True,
                vip_name=vip_name,
                vip_reg=vip_reg,
            )

    return True


def reassign_patient_upcoming_bookings_with_roster(patient_reg_no, from_date=None):
    """
    Auto-reassign newly preferred therapists to upcoming bookings (tomorrow onwards)
    for this patient.
    
    If tomorrow's schedule has already run:
      - Finds this patient's scheduled bookings on upcoming dates.
      - Reallocates them strictly using the newly updated preferred roster.
      - If a preferred therapist is occupied by a non-VIP patient at that slot,
        displaces the non-VIP patient to an alternative therapist so the VIP patient
        gets their preferred therapist.
    """
    from datetime import date, timedelta
    from Sheduling.models import Booking, BookingAssignment, PatientSnapshot
    from Patient.models import TherapistBooking, Therapist
    from masters.models import TherapistMaster, TherapistLeaveMaster
    from django.db.models import Q

    reg_str = normalize_patient_reg_no(patient_reg_no)
    if not reg_str:
        return 0

    if not from_date:
        from_date = date.today()

    pref_roster = get_active_preferred_roster(reg_str)
    if not pref_roster:
        return 0

    roster_codes = pref_roster.get('therapist_codes', [])
    if not roster_codes:
        return 0

    primary_code = pref_roster.get('primary_bathing_code')
    secondary_code = pref_roster.get('secondary_bathing_code')
    unpref_set = pref_roster.get('unpreferred_codes_set', set())

    # Find patient snapshots and IDs
    candidate_keys = [reg_str]
    digits = ''.join(ch for ch in reg_str if ch.isdigit())
    if digits and digits not in candidate_keys:
        candidate_keys.append(digits)

    patient_ids = []
    for k in candidate_keys:
        ps_list = list(PatientSnapshot.objects.filter(pat_reg_no=k).values_list('id', flat=True))
        patient_ids.extend(ps_list)
        if k.isdigit():
            patient_ids.append(int(k))
    patient_ids = list(set(patient_ids))

    q = Q(allocation__patient__pat_reg_no__in=candidate_keys)
    if patient_ids:
        q |= Q(allocation__patient__id__in=patient_ids)

    from Sheduling.models import TherapyAllocation, FinalScheduleRun
    from Sheduling.vip_service import is_patient_vip
    from allocation_engine.core.primitives.patient_utils import resolve_desired_gender
    from allocation_engine.core.primitives.therapy_catalog import therapist_requirements, therapy_needs_bath

    today_date = date.today()

    # Clean up any stale assignments for cancelled allocations of this patient
    cancelled_allocs = TherapyAllocation.objects.filter(
        Q(patient__pat_reg_no__in=candidate_keys) | Q(patient__id__in=patient_ids),
        status='cancelled'
    )
    if cancelled_allocs.exists():
        TherapistBooking.objects.filter(visit__in=cancelled_allocs, date__gte=from_date).delete()
        BookingAssignment.objects.filter(booking__allocation__in=cancelled_allocs, booking_date__gte=from_date).delete()
        Booking.objects.filter(allocation__in=cancelled_allocs, date__gte=from_date).update(status='cancelled')

    upcoming_bookings = list(Booking.objects.filter(
        date__gte=from_date
    ).filter(q).exclude(
        allocation__status='cancelled'
    ).exclude(
        status='cancelled'
    ).select_related('allocation', 'timeslot', 'allocation__patient').order_by('date', 'timeslot__slot_time'))

    reassigned_count = 0

    for booking in upcoming_bookings:
        allocation = booking.allocation
        slot = booking.timeslot or getattr(allocation, 'timeslot', None)
        b_date = booking.date
        if not allocation or not slot:
            continue
        if allocation.status == 'cancelled' or booking.status == 'cancelled':
            continue

        therapy_name = allocation.therapy_name or ''

        existing_tbs = list(TherapistBooking.objects.filter(
            visit=allocation,
            date=b_date,
            time_slot=slot,
            status='BOOKED'
        ))

        # Check if this date has had a final schedule run or if this booking was already scheduled
        has_run_for_date = FinalScheduleRun.objects.filter(run_date=b_date, status='success').exists()
        if b_date == today_date and not has_run_for_date:
            continue
        if not existing_tbs and booking.status == 'draft' and not has_run_for_date:
            continue

        is_vip_booking = bool(
            is_patient_vip(booking)
            or is_patient_vip(allocation)
            or is_patient_vip(reg_str)
        )
        max_sess = None if is_vip_booking else 6
        pat_sex = getattr(getattr(allocation, 'patient', None), 'pat_sex', None)
        pat_age = getattr(getattr(allocation, 'patient', None), 'pat_age', None)
        desired_gender = resolve_desired_gender(pat_sex, pat_age)

        def _matches_patient_gender(t_obj):
            if not desired_gender:
                return True
            t_gen = str(getattr(t_obj, 'therapist_gender', '') or '').strip().lower()
            if not t_gen:
                return True
            return t_gen.startswith(desired_gender[0])

        current_codes = [tb.therapist.therapist_code for tb in existing_tbs if tb.therapist]
        current_bath_codes = [tb.therapist.therapist_code for tb in existing_tbs if tb.therapist and tb.is_bathing]

        reqs = therapist_requirements(allocation)
        needed_total = int(reqs.get('total', 1) or len(existing_tbs) or 1)
        needs_bathing = therapy_needs_bath(allocation)
        req_bath_cnt = getattr(booking, 'bathing_therapists_count', 0) or getattr(allocation, 'bathing_therapists_count', 0) or (1 if needs_bathing else 0)

        # Check if currently assigned codes already match the preferred roster perfectly
        already_optimal = False
        if len(current_codes) >= needed_total and set(current_codes).issubset(set(roster_codes)) and not set(current_codes).intersection(unpref_set):
            if not needs_bathing:
                already_optimal = True
            elif len(current_bath_codes) >= req_bath_cnt:
                # Verify all acquirable designated bathing therapists (Primary, and Secondary if req_bath_cnt >= 2)
                # are already assigned as bathing therapists — including ones currently held by non-VIP patients!
                expected_designated = [
                    c for c in (primary_code, secondary_code)
                    if c and c not in unpref_set and can_acquire_roster_therapist(
                        c, b_date, slot,
                        therapy_name=therapy_name,
                        desired_gender=desired_gender,
                        max_sessions=max_sess,
                        exclude_visit_id=allocation.id,
                    )
                ][:req_bath_cnt]
                if set(expected_designated).issubset(set(current_bath_codes)):
                    already_optimal = True

        if already_optimal:
            continue

        # Reassignment needed!
        # Step 1: Release existing assignments for this booking
        BookingAssignment.objects.filter(booking=booking).delete()
        TherapistBooking.objects.filter(
            visit=allocation,
            date=b_date,
            time_slot=slot
        ).delete()

        # Step 2: Pick bathing therapist(s) if needed (Primary -> Secondary -> Preferred fallback)
        allocated_therapists = []
        allocated_bathing_set = set()

        if needs_bathing:
            picked_bath_list = pick_bathing_therapists_from_roster(
                pref_roster,
                b_date,
                slot,
                count=req_bath_cnt,
                is_vip=True,
                exclude_therapist_codes=list(roster_codes),
                therapy_name=therapy_name,
                patient_id=reg_str,
                desired_gender=desired_gender,
            )
            for b_cand, _ in picked_bath_list:
                if len(allocated_therapists) >= needed_total:
                    break
                if not _matches_patient_gender(b_cand):
                    continue
                if b_cand not in allocated_therapists:
                    allocated_therapists.append(b_cand)
                    allocated_bathing_set.add(b_cand)

        # Step 3: Pick remaining therapists from roster_codes in order
        from masters.models import is_therapist_omitted_for_treatment
        remaining_needed = needed_total - len(allocated_therapists)
        for c in roster_codes:
            if remaining_needed <= 0:
                break
            if c in unpref_set:
                continue
            cand = TherapistMaster.objects.filter(therapist_code=c, is_active=True).first()
            if not cand or cand in allocated_therapists or not _matches_patient_gender(cand):
                continue
            if is_therapist_omitted_for_treatment(cand, therapy_name):
                continue
            if TherapistLeaveMaster.objects.filter(therapist=cand, leave_day=b_date.weekday(), is_active=True).exists():
                continue
            displace_non_vip_therapist_for_slot(
                cand, b_date, slot,
                exclude_therapist_codes=list(roster_codes) + [t.therapist_code for t in allocated_therapists],
                vip_patient=allocation.patient,
            )
            if is_therapist_available(cand, b_date, slot, therapy_name=therapy_name, max_sessions=max_sess):
                allocated_therapists.append(cand)
                remaining_needed -= 1

        # Check if any preferred therapist is unavailable without being on leave
        # (e.g. assigned to another VIP/preferred patient, session-capped, or shift-blocked).
        # Outside fallback is ONLY allowed when unassigned preferred therapists are genuinely on leave/omitted/deputed.
        other_vip_conflict_exists = False
        for c in roster_codes:
            conf_tb_qs = TherapistBooking.objects.filter(
                date=b_date,
                time_slot=slot,
                therapist__therapist_code=c,
                status='BOOKED'
            ).exclude(visit=allocation)
            if patient_ids:
                conf_tb_qs = conf_tb_qs.exclude(patient_id__in=patient_ids)
            for conf_tb in conf_tb_qs:
                c_pat = getattr(getattr(conf_tb, 'visit', None), 'patient', None)
                if getattr(c_pat, 'pat_reg_no', None) in candidate_keys:
                    continue
                if is_patient_vip(c_pat) or is_patient_vip(conf_tb.patient_id):
                    other_vip_conflict_exists = True
                    break
            if other_vip_conflict_exists:
                break

        can_fallback_outside = False
        if remaining_needed > 0 and not other_vip_conflict_exists:
            from allocation_engine.core.allocators.therapist_allocator import _can_fallback_outside_preferred_pool
            from allocation_engine.core.allocators.therapist_availability import TherapistAvailabilityContext

            avail_ctx_re = TherapistAvailabilityContext(b_date, slot, reqs)
            can_fallback_outside = _can_fallback_outside_preferred_pool(
                pref_roster,
                allocated_therapists,
                avail_ctx_re,
                b_date,
                slot,
                reg_str,
                unpreferred_codes=unpref_set,
                desired_gender=desired_gender,
                total_required=needed_total,
                num_bathing_needed=req_bath_cnt,
            )

        # Step 3b: Fallback ONLY when remaining_needed > 0 and unassigned preferred therapists are on leave
        if remaining_needed > 0 and can_fallback_outside:
            from masters.models import (
                is_therapist_on_emergency_leave,
                is_therapist_deputed,
                is_therapist_omitted_for_treatment
            )

            for is_help_flag in (False, True):
                if remaining_needed <= 0:
                    break
                fb_cands = TherapistMaster.objects.filter(
                    is_active=True,
                    is_helping_therapist=is_help_flag
                ).exclude(
                    therapist_code__in=[t.therapist_code for t in allocated_therapists]
                ).exclude(
                    therapist_code__in=unpref_set
                )
                if desired_gender:
                    fb_cands = fb_cands.filter(therapist_gender__istartswith=desired_gender[0])

                for cand in fb_cands:
                    if remaining_needed <= 0:
                        break
                    if cand in allocated_therapists:
                        continue
                    if TherapistLeaveMaster.objects.filter(therapist=cand, leave_day=b_date.weekday(), is_active=True).exists():
                        continue
                    if is_therapist_on_emergency_leave(cand, b_date, slot):
                        continue
                    if is_therapist_deputed(cand, b_date):
                        continue
                    if is_therapist_omitted_for_treatment(cand, therapy_name):
                        continue
                    if is_vip_booking:
                        displace_non_vip_therapist_for_slot(
                            cand, b_date, slot,
                            exclude_therapist_codes=[cand.therapist_code] + [t.therapist_code for t in allocated_therapists]
                        )
                    if is_therapist_available(cand, b_date, slot, therapy_name=therapy_name, max_sessions=max_sess):
                        allocated_therapists.append(cand)
                        remaining_needed -= 1

        # Step 4: Create TherapistBooking and BookingAssignment records
        from allocation_engine.core.primitives.booking_persistence import create_therapist_booking_safe

        patient_snap_id = patient_ids[0] if patient_ids else getattr(allocation.patient, 'id', None)
        therapy_name = allocation.therapy_name or ''

        if len(allocated_therapists) >= needed_total:
            from masters.models import is_therapist_omitted_for_treatment
            allocated_therapists = [t for t in allocated_therapists if not is_therapist_omitted_for_treatment(t, therapy_name)]

        if len(allocated_therapists) >= needed_total:
            if needs_bathing and len(allocated_bathing_set) < req_bath_cnt:
                selected_bath = select_bathing_therapists_from_assigned(
                    allocated_therapists,
                    num_bathing_required=req_bath_cnt,
                    preferred_roster_info=pref_roster,
                    primary_bathing=next(iter(allocated_bathing_set), None) if allocated_bathing_set else None,
                )
                allocated_bathing_set = set(selected_bath)

            tb_created_count = 0
            for t in allocated_therapists:
                is_bath = (t in allocated_bathing_set)
                tb_obj, created = create_therapist_booking_safe(
                    therapist=t,
                    date=b_date,
                    time_slot=slot,
                    therapy_name=therapy_name,
                    patient_id=patient_snap_id,
                    visit=allocation,
                    is_bathing=is_bath
                )
                if not tb_obj or (allocation and tb_obj.visit_id != allocation.id):
                    continue
                th_patient, _ = Therapist.objects.get_or_create(
                    therapist_code=t.therapist_code,
                    defaults={
                        'therapist_name': getattr(t, 'therapist_name', t.therapist_code),
                        'therapist_grade': getattr(getattr(t, 'therapist_grade', None), 'name', 'Therapist'),
                        'is_bathing_therapist': getattr(t, 'is_bathing_therapist', False)
                    }
                )
                BookingAssignment.objects.filter(
                    therapist=th_patient,
                    booking_date=b_date,
                    booking_timeslot=slot
                ).filter(
                    Q(booking=booking)
                    | Q(booking__status__in=['cancelled', 'failed'])
                    | Q(booking__allocation__status='cancelled')
                ).delete()
                if BookingAssignment.objects.filter(
                    therapist=th_patient,
                    booking_date=b_date,
                    booking_timeslot=slot,
                    status='assigned',
                ).exclude(booking=booking).exists():
                    continue
                BookingAssignment.objects.create(
                    booking=booking,
                    therapist=th_patient,
                    role='Bathing' if is_bath else 'Assistant',
                    status='assigned',
                    booking_date=b_date,
                    booking_timeslot=slot
                )
                tb_created_count += 1

            from allocation_engine.core.primitives.booking_persistence import (
                get_booking_therapist_satisfaction,
                cleanup_failed_booking_resources,
            )
            satisfied, _, _ = get_booking_therapist_satisfaction(booking)
            if satisfied and tb_created_count >= needed_total:
                booking.status = 'scheduled'
                booking.failure_reason = ""
                booking.save(update_fields=['status', 'failure_reason'])
            else:
                cleanup_failed_booking_resources(booking, failure_reason="Therapist omitted treatment or unavailable")
                # Attempt full rescheduling across grade substitution & alternate slots if post-final-schedule
                if not other_vip_conflict_exists and (has_run_for_date or existing_tbs or booking.status in ('scheduled', 'failed')):
                    try:
                        from allocation_engine.rescheduling.visit_rescheduler import expand_therapies_for_visit
                        expand_therapies_for_visit(allocation.id, b_date, create_bookings=True)
                    except Exception as resched_err:
                        print(f"[WARN] Reschedule fallback failed for booking {booking.pk}: {resched_err}")
                reassigned_count += 1
                continue
        else:
            if other_vip_conflict_exists:
                from allocation_engine.core.primitives.booking_persistence import cleanup_failed_booking_resources
                vip_msg = 'Preferred therapist is assigned to another VIP patient at this slot. Change slot to reschedule.'
                cleanup_failed_booking_resources(booking, failure_reason=vip_msg)
                if not is_vip_booking and (has_run_for_date or existing_tbs or booking.status in ('scheduled', 'failed')):
                    try:
                        from allocation_engine.rescheduling.visit_rescheduler import expand_therapies_for_visit
                        resched_tasks = expand_therapies_for_visit(allocation.id, b_date, create_bookings=True)
                        booking.refresh_from_db()
                        moved_to_alt_slot = bool(booking.timeslot_id and booking.timeslot_id != slot.id)
                        if moved_to_alt_slot and isinstance(resched_tasks, list) and any(t.get('status') == 'BOOKED' for t in resched_tasks):
                            booking.status = 'scheduled'
                            booking.failure_reason = ''
                            booking.save(update_fields=['status', 'failure_reason'])
                        else:
                            cleanup_failed_booking_resources(booking, failure_reason=vip_msg)
                    except Exception as resched_err:
                        print(f"[WARN] Reschedule fallback failed for booking {booking.pk}: {resched_err}")
                        cleanup_failed_booking_resources(booking, failure_reason=vip_msg)
            elif has_run_for_date or existing_tbs or booking.status in ('scheduled', 'failed'):
                from allocation_engine.core.primitives.booking_persistence import cleanup_failed_booking_resources
                cleanup_failed_booking_resources(booking, failure_reason="insufficient_therapists_available")
                # Attempt full rescheduling (tries grade substitution & alternate slots using preferred roster)
                try:
                    from allocation_engine.rescheduling.visit_rescheduler import expand_therapies_for_visit
                    resched_tasks = expand_therapies_for_visit(allocation.id, b_date, create_bookings=True)
                    booking.refresh_from_db()
                    if isinstance(resched_tasks, list) and any(t.get('status') == 'BOOKED' for t in resched_tasks):
                        booking.status = 'scheduled'
                        booking.failure_reason = ''
                        booking.save(update_fields=['status', 'failure_reason'])
                except Exception as resched_err:
                    print(f"[WARN] Reschedule fallback failed for booking {booking.pk}: {resched_err}")
                reassigned_count += 1
                continue
            else:
                booking.status = 'draft'
                booking.save(update_fields=['status', 'failure_reason'])
        reassigned_count += 1

    return reassigned_count
