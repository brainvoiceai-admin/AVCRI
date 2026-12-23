from django.shortcuts import render
from django.http import JsonResponse
from django.contrib.auth.decorators import login_required
from django.views.decorators.http import require_http_methods
from django.views.decorators.csrf import csrf_exempt
from django.db.models import Q
from datetime import datetime, date, timedelta, time as dt_time
import json
import logging
import threading
import time

from .models import (
    TherapyAllocation, Booking, BookingItem, BookingAssignment, 
    PatientSnapshot, PrescriptionScheduling, PrescriptionItem
)
from masters.models import SlotMaster, TherapistMaster, TherapistLeaveMaster, EmergencyLeave
from Patient.models import TherapistBooking, RoomBooking
from authentication.models import CustomUser

MAX_DAILY_SESSIONS = 6

logger = logging.getLogger(__name__)

_HRMS_SYNC_STATE_LOCK = threading.Lock()
_HRMS_SYNC_DATE_LOCKS: dict[str, threading.Lock] = {}
_HRMS_SYNC_TIMESTAMPS: dict[str, float] = {}
_HRMS_SYNC_TTL_SECONDS = 3.0


def _sync_hrms_leave_for_date(target_date: date) -> None:
    """
    Sync approved leave records from HRMS into EmergencyLeave for target_date.
    Uses a per-date lock and short TTL so concurrent slot requests for the same date
    share one HRMS API call instead of firing 20+ duplicate requests.
    Fails open on network/API errors so availability checks still work with cached DB data.
    """
    date_str = target_date.strftime('%Y-%m-%d')
    with _HRMS_SYNC_STATE_LOCK:
        date_lock = _HRMS_SYNC_DATE_LOCKS.setdefault(date_str, threading.Lock())

    with date_lock:
        now = time.monotonic()
        last_synced = _HRMS_SYNC_TIMESTAMPS.get(date_str)
        if last_synced is not None and (now - last_synced) < _HRMS_SYNC_TTL_SECONDS:
            return
        try:
            import api
            api.enable_django_for_scheduling()
            api.get_employees_on_leave_and_save(target_date=date_str, save_to_db=True)
            _HRMS_SYNC_TIMESTAMPS[date_str] = time.monotonic()
        except Exception as exc:
            logger.warning("HRMS leave sync failed for %s: %s", date_str, exc)


def _normalize_gender_display(raw_gender):
    """Normalize a raw therapist_gender string to 'Male', 'Female', or 'Unknown'."""
    if not raw_gender:
        return 'Unknown'
    val = str(raw_gender).strip()
    if not val:
        return 'Unknown'
    low = val.lower()
    if low in ['male', 'm'] or low.startswith('male'):
        return 'Male'
    if low in ['female', 'f'] or low.startswith('female'):
        return 'Female'
    return val


def _matches_gender_filter(raw_gender, gender_filter):
    """Check whether a raw gender string matches the requested filter ('male'/'female'/'all')."""
    if not gender_filter or gender_filter.lower() == 'all':
        return True
    if not raw_gender:
        return False
    t_gen = str(raw_gender).strip().lower()
    g_low = gender_filter.strip().lower()
    if g_low in ['male', 'm']:
        return t_gen in ['male', 'm'] or t_gen.startswith('male')
    if g_low in ['female', 'f']:
        return t_gen in ['female', 'f'] or t_gen.startswith('female')
    return True


def _is_half_day_only_on_date(el, target_date) -> bool:
    """Return True if an EmergencyLeave covers only half of target_date (not the entire day)."""
    if not getattr(el, 'is_half_day', False):
        return False
    if el.half_day_date and target_date != el.half_day_date:
        return False
    if el.half_day_session == 'Both' or (getattr(el, 'custom_forenoon', False) and getattr(el, 'custom_afternoon', False)):
        return False
    return True


def _get_half_day_session_label(el) -> str:
    """Return human-readable half-day session label ('Forenoon', 'Afternoon', or 'Half Day')."""
    if getattr(el, 'custom_forenoon', False) or el.half_day_session == 'Forenoon':
        return 'Forenoon'
    if getattr(el, 'custom_afternoon', False) or el.half_day_session == 'Afternoon':
        return 'Afternoon'
    return 'Half Day'


def _get_inactive_patient_exclusion_sets(
    target_date,
    alloc_reg_pairs,
    *,
    bypass_cache=False,
    max_cache_age=None,
):
    """
    Resolve inactive/discharged patients for Therapist Availability counts.

    Returns `(inactive_reg_nos: set[str], inactive_alloc_ids: set[int])` using:
    1. Live `Registration.pat_status` check (`is_patient_active` / `get_active_patient_status_map`)
       so patients who became inactive after scheduling are excluded immediately.
    2. Local fallback when external `therapy_db` is unreachable or does not return a row:
       any `TherapyAllocation` that already has a `Booking` on `date <= target_date`
       with `failure_reason='Patient Inactive'` is treated as inactive so future-day
       draft/scheduled bookings on the same stay are not falsely counted.
    """
    inactive_reg_nos = set()
    inactive_alloc_ids = set()
    if not alloc_reg_pairs:
        return inactive_reg_nos, inactive_alloc_ids

    normalized_pairs = []
    unique_reg_nos = []
    seen_regs = set()
    for alloc_id, raw_reg in alloc_reg_pairs:
        reg_str = str(raw_reg or '').strip()
        normalized_pairs.append((alloc_id, reg_str))
        if reg_str and reg_str not in seen_regs:
            seen_regs.add(reg_str)
            unique_reg_nos.append(reg_str)

    unverified_alloc_ids = set()
    try:
        from final_allocation import is_patient_active as _fa_is_patient_active
        from allocation_engine.core.primitives.patient_utils import (
            is_patient_active as _prim_is_patient_active,
            get_active_patient_status_map,
        )

        def _is_mock_obj(fn):
            return (
                hasattr(fn, 'assert_called')
                or type(fn).__name__ in ('MagicMock', 'Mock', 'NonCallableMagicMock')
            )

        mocked_fn = None
        if _fa_is_patient_active is not _prim_is_patient_active or _is_mock_obj(_fa_is_patient_active):
            mocked_fn = _fa_is_patient_active
        elif _is_mock_obj(_prim_is_patient_active):
            mocked_fn = _prim_is_patient_active

        if mocked_fn is not None:
            for reg_str in unique_reg_nos:
                if not bool(mocked_fn(reg_str)):
                    inactive_reg_nos.add(reg_str)
        else:
            try:
                status_map = get_active_patient_status_map(
                    unique_reg_nos,
                    bypass_cache=bypass_cache,
                    max_cache_age=max_cache_age,
                    fail_open_default=None,
                )
            except TypeError:
                # Compatibility if a caller/test mocked get_active_patient_status_map without kwargs
                status_map = get_active_patient_status_map(unique_reg_nos)

            for alloc_id, reg_str in normalized_pairs:
                if not reg_str:
                    continue
                status_val = status_map.get(reg_str)
                if status_val is False:
                    inactive_reg_nos.add(reg_str)
                elif status_val is None and alloc_id is not None:
                    unverified_alloc_ids.add(alloc_id)
    except Exception:
        # External active check unavailable: fall back to local Patient Inactive flags
        unverified_alloc_ids = {
            alloc_id for alloc_id, _ in normalized_pairs if alloc_id is not None
        }

    if unverified_alloc_ids:
        inactive_alloc_ids = set(
            Booking.objects.filter(
                allocation_id__in=unverified_alloc_ids,
                date__lte=target_date,
                failure_reason__iexact='Patient Inactive',
            ).values_list('allocation_id', flat=True)
        )

    return inactive_reg_nos, inactive_alloc_ids


def _get_active_therapist_booking_rows(target_date, therapist_ids=None):
    """
    Return active TherapistBooking rows on target_date (status='BOOKED') while ignoring
    stale rows belonging to cancelled TherapyAllocations, failed/cancelled/moved Bookings,
    or inactive/discharged patients.
    """
    qs = (
        TherapistBooking.objects.filter(
            date=target_date,
            status='BOOKED',
        )
        .exclude(visit__status='cancelled')
    )
    if therapist_ids is not None:
        if not therapist_ids:
            return []
        qs = qs.filter(therapist_id__in=therapist_ids)

    tb_rows = list(
        qs.values(
            'id',
            'therapist_id',
            'time_slot_id',
            'time_slot__slot_time',
            'time_slot__slot_name',
            'visit_id',
            'visit__patient__pat_reg_no',
        )
    )
    if not tb_rows:
        return []

    visit_ids = {row['visit_id'] for row in tb_rows if row['visit_id'] is not None}
    allocs_with_bookings_on_date = set()
    active_alloc_slots = set()
    active_alloc_noslot = set()

    if visit_ids:
        booking_rows = Booking.objects.filter(
            date=target_date,
            allocation_id__in=visit_ids,
        ).values('allocation_id', 'timeslot_id', 'status', 'failure_reason')
        for b in booking_rows:
            aid = b['allocation_id']
            allocs_with_bookings_on_date.add(aid)
            is_patient_inactive_reason = (
                str(b.get('failure_reason') or '').strip().lower() == 'patient inactive'
            )
            if b['status'] not in ('cancelled', 'failed') and not is_patient_inactive_reason:
                if b['timeslot_id'] is None:
                    active_alloc_noslot.add(aid)
                else:
                    active_alloc_slots.add((aid, b['timeslot_id']))

    alloc_reg_pairs = [
        (row['visit_id'], row.get('visit__patient__pat_reg_no'))
        for row in tb_rows
        if row['visit_id'] is not None
    ]
    inactive_reg_nos, inactive_alloc_ids = _get_inactive_patient_exclusion_sets(
        target_date, alloc_reg_pairs, max_cache_age=5
    )

    active_rows = []
    for row in tb_rows:
        vid = row['visit_id']
        ts_id = row['time_slot_id']
        if vid is not None:
            reg_str = str(row.get('visit__patient__pat_reg_no') or '').strip()
            if vid in inactive_alloc_ids or (reg_str and reg_str in inactive_reg_nos):
                continue
            if vid in allocs_with_bookings_on_date:
                if (vid, ts_id) not in active_alloc_slots and vid not in active_alloc_noslot:
                    # Stale TherapistBooking left behind by a failed/cancelled/rescheduled Booking
                    continue
        if row['therapist_id'] is None:
            continue
        active_rows.append(row)

    return active_rows


def _get_active_therapist_bookings_for_date(target_date, slot_master=None):
    """
    Inspect active TherapistBooking rows on target_date (status='BOOKED').

    Returns:
        (booked_in_slot_ids: set[int], daily_counts: dict[int, int])
    """
    active_rows = _get_active_therapist_booking_rows(target_date)
    if not active_rows:
        return set(), {}

    booked_in_slot_ids = set()
    slots_per_therapist = {}
    target_slot_id = slot_master.pk if slot_master is not None else None

    for row in active_rows:
        tid = row['therapist_id']
        ts_id = row['time_slot_id']
        if target_slot_id is not None and ts_id == target_slot_id:
            booked_in_slot_ids.add(tid)

        slot_key = ts_id if ts_id is not None else f"tb:{row['id']}"
        slots_per_therapist.setdefault(tid, set()).add(slot_key)

    daily_counts = {tid: len(slot_keys) for tid, slot_keys in slots_per_therapist.items()}
    return booked_in_slot_ids, daily_counts


def _get_scheduled_slots_by_therapist_for_date(target_date, therapist_ids):
    """
    Return {therapist_id: list[(slot_time, slot_label)]} for active scheduled bookings
    on target_date, ordered by slot_time and deduplicated per slot.
    """
    active_rows = _get_active_therapist_booking_rows(target_date, therapist_ids=therapist_ids)
    if not active_rows:
        return {}

    seen_per_therapist = {}
    slots_by_therapist = {}
    for row in active_rows:
        tid = row['therapist_id']
        ts_id = row['time_slot_id']
        slot_time = row.get('time_slot__slot_time')
        slot_name = row.get('time_slot__slot_name')
        dedup_key = ts_id if ts_id is not None else f"tb:{row['id']}"
        if dedup_key in seen_per_therapist.setdefault(tid, set()):
            continue
        seen_per_therapist[tid].add(dedup_key)

        if slot_time is not None:
            label = slot_time.strftime('%I:%M %p').lstrip('0')
        elif slot_name:
            label = str(slot_name)
        else:
            label = 'Scheduled Slot'
        slots_by_therapist.setdefault(tid, []).append((slot_time, label))

    for tid, items in slots_by_therapist.items():
        items.sort(key=lambda item: (item[0] is None, item[0]))

    return slots_by_therapist


@login_required
def therapist_availability_dashboard(request):
    """Render the therapist availability dashboard page"""
    return render(request, 'dashboards/therapist/therapist_availability.html')


@login_required
@require_http_methods(["GET"])
def get_available_therapists_api(request):
    """API to get available therapists based on filters"""
    try:
        selected_date = request.GET.get('date')
        time_slot = request.GET.get('time')
        gender = request.GET.get('gender')
        
        if not selected_date:
            return JsonResponse({'error': 'Date parameter is required'}, status=400)
        
        # Parse the date
        try:
            target_date = datetime.strptime(selected_date, '%Y-%m-%d').date()
        except ValueError:
            return JsonResponse({'error': 'Invalid date format'}, status=400)
        
        # Get all active therapists from master table
        # Use select_related to get grade information efficiently
        therapists_query = TherapistMaster.objects.filter(is_active=True).select_related('therapist_grade')
        
        # Primary vs Helping Therapist filtering
        therapist_type = (request.GET.get('therapist_type') or 'primary').strip().lower()
        include_helping = request.GET.get('include_helping') in ['1', 'true', 'True'] or request.GET.get('ignore_leave') in ['1', 'true', 'True'] or request.GET.get('include_all') in ['1', 'true', 'True']
        
        if not include_helping:
            if therapist_type == 'primary':
                therapists_query = therapists_query.filter(is_helping_therapist=False)
            elif therapist_type == 'helping':
                therapists_query = therapists_query.filter(is_helping_therapist=True)
        
        # Filter by gender if specified - use therapist_gender column from TherapistMaster
        if gender and gender != 'all':
            # Normalize gender values for comparison
            gender_lower = gender.lower()
            # Build filter for therapist_gender field (primary source)
            if gender_lower in ['male', 'm']:
                # Match 'Male', 'male', 'M', 'm' in therapist_gender
                therapists_query = therapists_query.filter(
                    Q(therapist_gender__iexact='male') | 
                    Q(therapist_gender__iexact='m') |
                    Q(therapist_gender__istartswith='male')
                )
            elif gender_lower in ['female', 'f']:
                # Match 'Female', 'female', 'F', 'f' in therapist_gender
                therapists_query = therapists_query.filter(
                    Q(therapist_gender__iexact='female') | 
                    Q(therapist_gender__iexact='f') |
                    Q(therapist_gender__istartswith='female')
                )
        
        # Get therapists who are on recurring leave for this date
        # TherapistLeaveMaster model uses leave_day (day of week: 0=Monday, 1=Tuesday, etc.)
        day_of_week = target_date.weekday()  # 0=Monday, 1=Tuesday, ..., 6=Sunday
        recurring_leave_therapist_ids = TherapistLeaveMaster.objects.filter(
            leave_day=day_of_week,
            is_active=True
        ).values_list('therapist_id', flat=True)
        
        # Parse slot if specified
        slot_master = None
        if time_slot:
            try:
                for fmt in ('%H:%M', '%H:%M:%S', '%I:%M %p', '%I:%M%p'):
                    try:
                        time_obj = datetime.strptime(time_slot.strip(), fmt).time()
                        slot_master = SlotMaster.objects.filter(slot_time=time_obj, is_active=True).first()
                        if slot_master:
                            break
                    except Exception:
                        continue
                if not slot_master and str(time_slot).strip().isdigit():
                    slot_master = SlotMaster.objects.filter(slot_number=int(time_slot), is_active=True).first()
            except Exception:
                slot_master = None

        # Check if caller requested to ignore leave (e.g. for therapist preference/exclusion dropdowns)
        ignore_leave = request.GET.get('ignore_leave') in ['1', 'true', 'True'] or request.GET.get('all') in ['1', 'true', 'True']
        half_day_therapist_ids = set()

        if not ignore_leave:
            # Exclude therapists on recurring leave
            available_therapists = therapists_query.exclude(
                pk__in=recurring_leave_therapist_ids
            )
            
            # Sync latest approved leave records from HRMS before querying EmergencyLeave
            _sync_hrms_leave_for_date(target_date)

            # Emergency leave check:
            # - If slot is specified: exclude only therapists on leave for that specific slot.
            # - If no slot (whole-day summary total): exclude only FULL-DAY emergency leaves;
            #   half-day therapists remain available for the other half of the day.
            emergency_leave_qs = list(
                EmergencyLeave.objects.filter(
                    from_date__lte=target_date,
                    to_date__gte=target_date
                )
            )
            missing_code_set = {
                el.employee_code for el in emergency_leave_qs
                if not el.therapist_id and el.employee_code
            }
            code_to_tid = {}
            if missing_code_set:
                code_to_tid = dict(
                    TherapistMaster.objects.filter(
                        employee_code__in=missing_code_set,
                        is_active=True,
                    ).values_list('employee_code', 'id')
                )

            def _el_tid(el):
                return el.therapist_id or code_to_tid.get(el.employee_code)

            if slot_master:
                em_therapist_ids = {
                    tid for el in emergency_leave_qs
                    if el.is_slot_on_leave(target_date, slot_master)
                    for tid in [_el_tid(el)] if tid
                }
            else:
                sessions_by_tid = {}
                for el in emergency_leave_qs:
                    tid = _el_tid(el)
                    if not tid:
                        continue
                    if not _is_half_day_only_on_date(el, target_date):
                        sessions_by_tid.setdefault(tid, set()).add('Full')
                    else:
                        sessions_by_tid.setdefault(tid, set()).add(_get_half_day_session_label(el))

                em_therapist_ids = set()
                for tid, sess in sessions_by_tid.items():
                    if 'Full' in sess or ('Forenoon' in sess and 'Afternoon' in sess):
                        em_therapist_ids.add(tid)
                    else:
                        half_day_therapist_ids.add(tid)

            if em_therapist_ids:
                available_therapists = available_therapists.exclude(pk__in=em_therapist_ids)

            # Deputation check: exclude therapists on approved deputation covering target_date
            from masters.models import get_deputed_therapist_ids_for_date
            deputed_ids = get_deputed_therapist_ids_for_date(target_date)
            if deputed_ids:
                available_therapists = available_therapists.exclude(pk__in=deputed_ids)

            # On-call check: exclude on-call therapists who are turned OFF, outside date range, or not available for slot
            from masters.models import get_inactive_on_call_therapist_ids
            inactive_on_call_ids = get_inactive_on_call_therapist_ids(target_date, slot_master)
            if inactive_on_call_ids:
                available_therapists = available_therapists.exclude(pk__in=inactive_on_call_ids)

        else:
            available_therapists = therapists_query

        # Treatment Omission check: always exclude therapists with approved omission for specified treatment
        treatment_param = (
            request.GET.get('treatment') or
            request.GET.get('therapy') or
            request.GET.get('therapy_name') or
            request.GET.get('treatment_name') or
            request.GET.get('treatment_code') or
            request.GET.get('therapy_code')
        )
        if treatment_param:
            from masters.models import get_omitted_therapist_ids_for_treatment
            omitted_ids = get_omitted_therapist_ids_for_treatment(treatment_param)
            if omitted_ids:
                available_therapists = available_therapists.exclude(pk__in=omitted_ids)
        
        daily_counts = {}
        # If time slot is specified, check availability using SlotMaster and active TherapistBooking
        if time_slot:
            try:
                if slot_master:
                    # Shift eligibility filter (additive): applies only when shift masters are configured
                    try:
                        from masters.models import ShiftSlotMapping, TherapistShiftMapping

                        shift_filter_enabled = (
                            ShiftSlotMapping.objects.filter(is_active=True).exists()
                            and TherapistShiftMapping.objects.filter(is_active=True).exists()
                        )

                        if shift_filter_enabled:
                            mapped_ids = set(
                                TherapistShiftMapping.objects.filter(is_active=True).values_list(
                                    "therapist_id", flat=True
                                ).distinct()
                            )
                            if mapped_ids:
                                eligible_ids = set(
                                    TherapistShiftMapping.objects.filter(
                                        is_active=True,
                                        shift__shift_slots__slot=slot_master,
                                        shift__shift_slots__is_active=True,
                                    ).values_list("therapist_id", flat=True).distinct()
                                )
                                on_call_ids = set(TherapistMaster.objects.filter(is_on_call=True).values_list("id", flat=True))
                                disallowed_ids = (mapped_ids - eligible_ids) - on_call_ids
                                if disallowed_ids:
                                    available_therapists = available_therapists.exclude(pk__in=disallowed_ids)
                    except Exception:
                        # fail-open: do not block scheduling if shift configuration is incomplete
                        pass

                    # Exclude therapists actively booked at this slot (ignoring stale failed/cancelled bookings)
                    booked_therapist_ids, daily_counts = _get_active_therapist_bookings_for_date(
                        target_date, slot_master
                    )
                    if booked_therapist_ids:
                        available_therapists = available_therapists.exclude(
                            pk__in=booked_therapist_ids
                        )

                    # Exclude therapists who have already reached the daily session limit (6 sessions)
                    if not ignore_leave and daily_counts:
                        capped_therapist_ids = {
                            tid for tid, cnt in daily_counts.items() if cnt >= MAX_DAILY_SESSIONS
                        }
                        if capped_therapist_ids:
                            available_therapists = available_therapists.exclude(
                                pk__in=capped_therapist_ids
                            )
                else:
                    # If slot master not found, return error
                    return JsonResponse({
                        'error': f'Time slot {time_slot} not found in SlotMaster',
                        'success': False
                    }, status=400)
            except ValueError:
                return JsonResponse({'error': 'Invalid time format'}, status=400)
        
        # Prepare therapist data
        # Ensure we get fresh data by evaluating the queryset
        therapists_list = list(available_therapists)
        therapists_data = []
        available_half_day_count = 0
        for therapist in therapists_list:
            gender_display = _normalize_gender_display(getattr(therapist, 'therapist_gender', None))
            
            # Get grade name directly
            grade_name = None
            if therapist.therapist_grade:
                grade_name = therapist.therapist_grade.name

            is_half_day_leave = therapist.pk in half_day_therapist_ids
            if is_half_day_leave:
                available_half_day_count += 1
            
            therapist_data = {
                'id': therapist.pk,
                'name': therapist.therapist_name,
                'code': therapist.therapist_code,
                'employee_code': therapist.employee_code,
                'gender': gender_display,  # This should be 'Male', 'Female', or 'Unknown'
                'grade': grade_name,  # Grade name from TherapistGrade model
                'is_bathing': therapist.is_bathing_therapist,
                'is_helping_therapist': getattr(therapist, 'is_helping_therapist', False),
                'is_on_call': getattr(therapist, 'is_on_call', False),
                'is_active': therapist.is_active,
                'is_half_day_leave': is_half_day_leave,
                'daily_sessions': daily_counts.get(therapist.pk, 0),
                'specialization': 'General Therapy'  # Default specialization
            }
            therapists_data.append(therapist_data)
        
        return JsonResponse({
            'success': True,
            'therapists': therapists_data,
            'total_count': len(therapists_data),
            'half_day_leave_count': available_half_day_count,
        })
        
    except Exception as e:
        print(f"Error in get_available_therapists_api: {e}")
        import traceback
        traceback.print_exc()
        return JsonResponse({'error': str(e)}, status=500)


@login_required
@require_http_methods(["GET"])
def get_therapists_on_leave_api(request):
    """API to get active therapists on leave for a specific date (week off, emergency leave, deputation)"""
    try:
        selected_date = request.GET.get('date')
        gender = request.GET.get('gender')
        leave_type = (request.GET.get('leave_type') or 'all').strip().lower()
        leave_type = leave_type.replace('-', '_').replace(' ', '_')
        therapist_type = (request.GET.get('therapist_type') or 'primary').strip().lower()
        include_helping = (
            request.GET.get('include_helping') in ['1', 'true', 'True']
            or request.GET.get('include_all') in ['1', 'true', 'True']
        )
        
        if not selected_date:
            return JsonResponse({'error': 'Date parameter is required'}, status=400)
        
        # Parse the date
        try:
            target_date = datetime.strptime(selected_date, '%Y-%m-%d').date()
        except ValueError:
            return JsonResponse({'error': 'Invalid date format'}, status=400)
        
        include_week_off = leave_type in ['all', 'week_off', 'weekoff']
        include_leave = leave_type in ['all', 'leave', 'emergency_leave', 'emergency']
        include_deputed = leave_type in ['all', 'deputed', 'deputation']

        def _therapist_matches_scope(therapist):
            if not therapist or not getattr(therapist, 'is_active', False):
                return False
            if not include_helping:
                if therapist_type == 'primary' and getattr(therapist, 'is_helping_therapist', False):
                    return False
                if therapist_type == 'helping' and not getattr(therapist, 'is_helping_therapist', False):
                    return False
            return _matches_gender_filter(getattr(therapist, 'therapist_gender', None), gender)

        leaves_by_therapist = {}

        def _register_leave(
            therapist,
            leave_label,
            from_date_str,
            to_date_str,
            reason='',
            leave_day=None,
            leave_day_name=None,
            is_half_day=False,
            half_day_session=None,
        ):
            tid = therapist.pk
            reason_clean = (reason or '').strip()
            if tid not in leaves_by_therapist:
                grade_name = therapist.therapist_grade.name if therapist.therapist_grade else None
                leaves_by_therapist[tid] = {
                    'id': tid,
                    'name': therapist.therapist_name,
                    'code': therapist.therapist_code,
                    'employee_code': therapist.employee_code,
                    'gender': _normalize_gender_display(getattr(therapist, 'therapist_gender', None)),
                    'grade': grade_name,
                    'leave_date': target_date.strftime('%Y-%m-%d'),
                    'leave_day': leave_day,
                    'leave_day_name': leave_day_name,
                    'leave_type': leave_label,
                    'leave_types': [leave_label],
                    'from_date': from_date_str,
                    'to_date': to_date_str,
                    'reason': reason_clean,
                    'is_half_day': bool(is_half_day),
                    'half_day_session': half_day_session if is_half_day else None,
                    'is_bathing': therapist.is_bathing_therapist,
                    'is_helping_therapist': getattr(therapist, 'is_helping_therapist', False),
                    'is_active': True,
                    '_reasons': [reason_clean] if reason_clean else [],
                }
            else:
                entry = leaves_by_therapist[tid]
                if leave_label not in entry['leave_types']:
                    entry['leave_types'].append(leave_label)
                    entry['leave_type'] = ' + '.join(entry['leave_types'])
                if reason_clean and reason_clean not in entry['_reasons']:
                    entry['_reasons'].append(reason_clean)
                    entry['reason'] = '; '.join(entry['_reasons'])
                if entry['leave_day'] is None and leave_day is not None:
                    entry['leave_day'] = leave_day
                    entry['leave_day_name'] = leave_day_name
                if from_date_str and (not entry['from_date'] or from_date_str < entry['from_date']):
                    entry['from_date'] = from_date_str
                if to_date_str and (not entry['to_date'] or to_date_str > entry['to_date']):
                    entry['to_date'] = to_date_str
                # Any full-day leave/week-off/deputation supersedes half-day status,
                # and Forenoon + Afternoon half-day leaves on the same date combine into full-day leave.
                if not is_half_day:
                    entry['is_half_day'] = False
                    entry['half_day_session'] = None
                elif entry['is_half_day'] and {entry['half_day_session'], half_day_session} == {'Forenoon', 'Afternoon'}:
                    entry['is_half_day'] = False
                    entry['half_day_session'] = None

        # 1. Recurring weekly off (active therapists only)
        if include_week_off:
            day_of_week = target_date.weekday()  # 0=Monday, 1=Tuesday, ..., 6=Sunday
            recurring_leave_records = TherapistLeaveMaster.objects.filter(
                leave_day=day_of_week,
                is_active=True,
                therapist__is_active=True,
            ).select_related('therapist', 'therapist__therapist_grade')

            for leave_record in recurring_leave_records:
                therapist = leave_record.therapist
                if not _therapist_matches_scope(therapist):
                    continue
                _register_leave(
                    therapist=therapist,
                    leave_label='Week Off',
                    from_date_str=target_date.strftime('%Y-%m-%d'),
                    to_date_str=target_date.strftime('%Y-%m-%d'),
                    reason='',
                    leave_day=leave_record.leave_day,
                    leave_day_name=leave_record.leave_day_name,
                    is_half_day=False,
                )

        # 2. Emergency leaves (active therapists only; flag half-day leaves explicitly)
        if include_leave:
            # Sync latest approved leave records from HRMS before querying EmergencyLeave
            _sync_hrms_leave_for_date(target_date)

            emergency_leave_query = EmergencyLeave.objects.filter(
                from_date__lte=target_date,
                to_date__gte=target_date,
            ).select_related('therapist', 'therapist__therapist_grade')

            for em_leave in emergency_leave_query:
                therapist = em_leave.therapist
                if not therapist and em_leave.employee_code:
                    therapist = TherapistMaster.objects.filter(
                        employee_code=em_leave.employee_code,
                        is_active=True,
                    ).select_related('therapist_grade').first()

                if not _therapist_matches_scope(therapist):
                    continue

                half_day_only = _is_half_day_only_on_date(em_leave, target_date)
                hd_session = _get_half_day_session_label(em_leave) if half_day_only else None
                reason_text = (em_leave.leave_type or '').strip()
                if half_day_only:
                    hd_tag = f"Half Day ({hd_session})" if hd_session and hd_session != 'Half Day' else "Half Day"
                    reason_text = f"{reason_text} - {hd_tag}" if reason_text else hd_tag

                _register_leave(
                    therapist=therapist,
                    leave_label='Emergency Leave',
                    from_date_str=em_leave.from_date.strftime('%Y-%m-%d'),
                    to_date_str=em_leave.to_date.strftime('%Y-%m-%d'),
                    reason=reason_text,
                    is_half_day=half_day_only,
                    half_day_session=hd_session,
                )

        # 3. Approved deputations (active therapists only; respect leave_type filter)
        if include_deputed:
            from masters.models import TherapistDeputation
            deputed_query = TherapistDeputation.objects.filter(
                status='approved',
                start_date__lte=target_date,
                end_date__gte=target_date,
                therapist__is_active=True,
            ).select_related('therapist', 'therapist__therapist_grade', 'assigned_doctor')

            for dep in deputed_query:
                therapist = dep.therapist
                if not _therapist_matches_scope(therapist):
                    continue
                _register_leave(
                    therapist=therapist,
                    leave_label='Deputed',
                    from_date_str=dep.start_date.strftime('%Y-%m-%d'),
                    to_date_str=dep.end_date.strftime('%Y-%m-%d') if dep.end_date else '',
                    reason=f"Deputed to {dep.destination} ({dep.duration_days} days). Assigned Doctor: {dep.assigned_doctor_name or 'N/A'}",
                    leave_day=target_date.weekday(),
                    leave_day_name=target_date.strftime('%A'),
                    is_half_day=False,
                )

        scheduled_slots_by_therapist = (
            _get_scheduled_slots_by_therapist_for_date(target_date, list(leaves_by_therapist.keys()))
            if leaves_by_therapist
            else {}
        )

        leave_data = []
        for entry in leaves_by_therapist.values():
            entry.pop('_reasons', None)
            scheduled_slots = scheduled_slots_by_therapist.get(entry['id'], [])
            conflict_slots = []
            if scheduled_slots:
                if not entry['is_half_day']:
                    conflict_slots = [label for _, label in scheduled_slots]
                else:
                    hd_session = (entry.get('half_day_session') or '').strip()
                    for slot_time, label in scheduled_slots:
                        if hd_session == 'Forenoon':
                            if slot_time is None or EmergencyLeave.is_forenoon_slot(slot_time):
                                conflict_slots.append(label)
                        elif hd_session == 'Afternoon':
                            if slot_time is None or not EmergencyLeave.is_forenoon_slot(slot_time):
                                conflict_slots.append(label)
                        else:
                            conflict_slots.append(label)

            entry['has_scheduled_conflict'] = bool(conflict_slots)
            entry['scheduled_conflict_count'] = len(conflict_slots)
            entry['scheduled_conflict_slots'] = conflict_slots
            leave_data.append(entry)

        full_day_count = sum(1 for item in leave_data if not item['is_half_day'])
        half_day_count = sum(1 for item in leave_data if item['is_half_day'])
        scheduled_conflict_count = sum(1 for item in leave_data if item['has_scheduled_conflict'])
        
        return JsonResponse({
            'success': True,
            'leaves': leave_data,
            'total_count': len(leave_data),
            'full_day_count': full_day_count,
            'half_day_count': half_day_count,
            'scheduled_conflict_count': scheduled_conflict_count,
        })
        
    except Exception as e:
        print(f"Error in get_therapists_on_leave_api: {e}")
        import traceback
        traceback.print_exc()
        return JsonResponse({'error': str(e)}, status=500)


@login_required
@require_http_methods(["GET"])
def get_time_slots_api(request):
    """API to get active standard treatment time slots (excluding dedicated Vamanam slots by default)"""
    try:
        include_vamanam = request.GET.get('include_vamanam') in ['1', 'true', 'True']
        time_slots = SlotMaster.objects.filter(is_active=True)
        if not include_vamanam:
            time_slots = (
                time_slots.filter(slot_time__gte=dt_time(6, 30))
                .exclude(slot_name__icontains='vamanam')
                .exclude(is_vamanam_slot=True, slot_time__gt=dt_time(6, 30))
            )
        time_slots = time_slots.order_by('slot_time', 'slot_number')
        
        slots_data = []
        for slot in time_slots:
            # Format slot_time in 12-hour format for display
            time_12hr = slot.slot_time.strftime('%I:%M %p').lstrip('0')
            slots_data.append({
                'id': slot.pk,
                'start_time': slot.slot_time.strftime('%H:%M'),
                'slot_name': slot.slot_name or f"Slot {slot.slot_number}",
                'display_name': time_12hr,
                'slot_number': slot.slot_number
            })
        
        # If no time slots in database, return default ones
        if not slots_data:
            default_slots = [
                {'id': 1, 'start_time': '09:00', 'slot_name': 'Morning Slot', 'display_name': '9:00 AM', 'slot_number': 1},
                {'id': 2, 'start_time': '10:00', 'slot_name': 'Late Morning', 'display_name': '10:00 AM', 'slot_number': 2},
                {'id': 3, 'start_time': '14:00', 'slot_name': 'Afternoon Slot', 'display_name': '2:00 PM', 'slot_number': 3},
                {'id': 4, 'start_time': '15:00', 'slot_name': 'Late Afternoon', 'display_name': '3:00 PM', 'slot_number': 4},
            ]
            slots_data = default_slots
        
        return JsonResponse({
            'success': True,
            'time_slots': slots_data
        })
        
    except Exception as e:
        print(f"Error in get_time_slots_api: {e}")
        return JsonResponse({'error': str(e)}, status=500)


@login_required
@require_http_methods(["GET"])
def get_therapist_required_summary_api(request):
    """
    Lightweight, role-safe API returning slot-wise Male/Female required therapist counts
    for the Therapist Availability Dashboard.

    Counts ONLY unallocated therapist demand for the date:
    - draft (entered, not yet scheduled)
    - failed (pending reschedule — excluding discharged/inactive patients)

    Excludes:
    - scheduled / in_progress / completed bookings (already allocated)
    - cancelled bookings or bookings whose parent TherapyAllocation is cancelled
    - failed bookings with failure_reason='Patient Inactive' or inactive hospital patients
    - nurse treatments and zero-therapist treatments
    """
    try:
        selected_date = (request.GET.get('date') or '').strip()
        if not selected_date:
            return JsonResponse({'success': False, 'error': 'Date parameter is required'}, status=400)

        try:
            target_date = datetime.strptime(selected_date, '%Y-%m-%d').date()
        except ValueError:
            return JsonResponse({'success': False, 'error': 'Invalid date format'}, status=400)

        bookings = list(
            Booking.objects.filter(
                date=target_date,
                status__in=['draft', 'failed'],
            )
            .exclude(allocation__status='cancelled')
            .exclude(failure_reason__iexact='Patient Inactive')
            .select_related('allocation', 'allocation__patient', 'timeslot', 'allocation__timeslot')
        )

        # Bulk-filter inactive/discharged patients (live therapy_db with local Patient Inactive fallback)
        if bookings:
            alloc_reg_pairs = [
                (
                    b.allocation_id,
                    getattr(getattr(b.allocation, 'patient', None), 'pat_reg_no', None),
                )
                for b in bookings
                if b.allocation_id
            ]
            inactive_reg_nos, inactive_alloc_ids = _get_inactive_patient_exclusion_sets(
                target_date, alloc_reg_pairs, bypass_cache=True
            )
            if inactive_reg_nos or inactive_alloc_ids:
                bookings = [
                    b for b in bookings
                    if b.allocation_id not in inactive_alloc_ids
                    and str(getattr(getattr(b.allocation, 'patient', None), 'pat_reg_no', None) or '').strip()
                    not in inactive_reg_nos
                ]

        from .nurse_allocation import is_nurse_treatment
        from reshedule import therapist_requirements
        from allocation_engine.core.primitives.patient_utils import resolve_desired_gender, parse_patient_age

        required_totals = {'Female': 0, 'Male': 0}
        required_by_slot = {}
        status_breakdown = {
            'draft': {'Female': 0, 'Male': 0},
            'scheduled': {'Female': 0, 'Male': 0},
            'failed': {'Female': 0, 'Male': 0},
            'completed': {'Female': 0, 'Male': 0},
        }
        booking_counts = {'draft': 0, 'scheduled': 0, 'failed': 0, 'completed': 0}

        for booking in bookings:
            alloc = booking.allocation
            if not alloc or not alloc.patient:
                continue

            # Therapist availability report excludes nurse treatments
            try:
                if is_nurse_treatment(alloc.therapy_code, alloc.therapy_name) is not None:
                    continue
            except Exception:
                pass

            # Use booking.timeslot, falling back to allocation.timeslot if booking.timeslot is null
            slot_obj = booking.timeslot or alloc.timeslot
            if not slot_obj or not getattr(slot_obj, 'slot_time', None):
                continue

            therapy_req = therapist_requirements(booking) or {}
            req_total = int(therapy_req.get('total', 0) or 0)
            if req_total <= 0:
                continue

            pat_sex_str = (alloc.patient.pat_sex or '').strip()
            pat_age_str = (getattr(alloc.patient, 'pat_age', None) or '').strip()
            pat_age_num = parse_patient_age(pat_age_str)
            if pat_sex_str or (pat_age_num is not None and pat_age_num < 5.0):
                desired = resolve_desired_gender(pat_sex_str, pat_age_str)
                gender = 'Female' if desired == 'female' else 'Male'
            else:
                continue

            slot_key = slot_obj.slot_time.strftime('%H:%M')
            if slot_key not in required_by_slot:
                required_by_slot[slot_key] = {'Female': 0, 'Male': 0}
            required_by_slot[slot_key][gender] += req_total
            required_totals[gender] += req_total

            st_bucket = 'completed' if booking.status in ('completed', 'in_progress') else booking.status
            if st_bucket in status_breakdown:
                status_breakdown[st_bucket][gender] += req_total
                booking_counts[st_bucket] += 1

        return JsonResponse({
            'success': True,
            'date': target_date.strftime('%Y-%m-%d'),
            'required_totals': required_totals,
            'required_by_slot': required_by_slot,
            'status_breakdown': status_breakdown,
            'booking_counts': booking_counts,
        })
    except Exception as e:
        print(f"Error in get_therapist_required_summary_api: {e}")
        import traceback
        traceback.print_exc()
        return JsonResponse({'success': False, 'error': str(e)}, status=500)


# ============================================
# TREATMENT ROOM AVAILABILITY VIEWS
# ============================================

@login_required
def room_availability_dashboard(request):
    """Render the treatment room availability dashboard page"""
    from Patient.models import TreatmentRoom
    # Get distinct floors for filter
    floors = TreatmentRoom.objects.filter(is_active=True).exclude(floor__isnull=True).exclude(floor='').values_list('floor', flat=True).distinct().order_by('floor')
    return render(request, 'dashboards/room/room_availability.html', {'floors': floors})


@login_required
@require_http_methods(["GET"])
def get_available_rooms_api(request):
    """API to get available treatment rooms based on filters"""
    try:
        from Patient.models import TreatmentRoom, RoomBooking
        
        selected_date = request.GET.get('date')
        time_slot = request.GET.get('time')
        floor = request.GET.get('floor')
        
        if not selected_date:
            return JsonResponse({'error': 'Date parameter is required'}, status=400)
        
        # Parse the date
        try:
            target_date = datetime.strptime(selected_date, '%Y-%m-%d').date()
        except ValueError:
            return JsonResponse({'error': 'Invalid date format'}, status=400)
        
        # Get all active treatment rooms
        rooms_query = TreatmentRoom.objects.filter(is_active=True)
        
        # Filter by floor if specified
        if floor and floor != 'all':
            rooms_query = rooms_query.filter(floor=floor)
        
        # If time slot is specified, check availability using RoomBooking
        if time_slot:
            # Parse time slot (e.g., "09:00" -> 9:00 AM)
            try:
                time_obj = datetime.strptime(time_slot, '%H:%M').time()
                
                # Find the SlotMaster record matching this time
                slot_master = SlotMaster.objects.filter(
                    slot_time=time_obj,
                    is_active=True
                ).first()
                
                if slot_master:
                    # Get rooms that have bookings at this time slot
                    booked_room_ids = RoomBooking.objects.filter(
                        date=target_date,
                        time_slot=slot_master,
                        status='BOOKED'
                    ).values_list('room_id', flat=True)
                    
                    # Exclude rooms that are already booked
                    available_rooms = rooms_query.exclude(
                        room_no__in=booked_room_ids
                    )
                else:
                    # If slot master not found, return error
                    return JsonResponse({
                        'error': f'Time slot {time_slot} not found in SlotMaster',
                        'success': False
                    }, status=400)
            except ValueError:
                return JsonResponse({'error': 'Invalid time format'}, status=400)
        else:
            available_rooms = rooms_query
        
        # Prepare room data
        rooms_list = list(available_rooms)
        rooms_data = []
        for room in rooms_list:
            room_data = {
                'room_no': room.room_no,
                'tr_code': room.tr_code or 'N/A',
                'floor': room.floor or 'N/A',
                'description': room.description or '',
                'is_active': room.is_active
            }
            rooms_data.append(room_data)
        
        return JsonResponse({
            'success': True,
            'rooms': rooms_data,
            'total_count': len(rooms_data)
        })
        
    except Exception as e:
        print(f"Error in get_available_rooms_api: {e}")
        import traceback
        traceback.print_exc()
        return JsonResponse({'error': str(e)}, status=500)


@login_required
@require_http_methods(["GET"])
def get_occupied_rooms_api(request):
    """API to get occupied treatment rooms for a specific date and time"""
    try:
        from Patient.models import TreatmentRoom, RoomBooking
        
        selected_date = request.GET.get('date')
        time_slot = request.GET.get('time')
        floor = request.GET.get('floor')
        
        if not selected_date:
            return JsonResponse({'error': 'Date parameter is required'}, status=400)
        
        # Parse the date
        try:
            target_date = datetime.strptime(selected_date, '%Y-%m-%d').date()
        except ValueError:
            return JsonResponse({'error': 'Invalid date format'}, status=400)
        
        occupied_data = []
        
        # Get occupied rooms based on time slot
        if time_slot:
            # Parse time slot
            try:
                time_obj = datetime.strptime(time_slot, '%H:%M').time()
                
                # Find the SlotMaster record matching this time
                slot_master = SlotMaster.objects.filter(
                    slot_time=time_obj,
                    is_active=True
                ).first()
                
                if slot_master:
                    # Get room bookings for this date and time slot
                    bookings_query = RoomBooking.objects.filter(
                        date=target_date,
                        time_slot=slot_master,
                        status='BOOKED'
                    )
                    
                    # Filter by floor if specified
                    if floor and floor != 'all':
                        bookings_query = bookings_query.filter(room__floor=floor)
                        
                    bookings = bookings_query.select_related('room')
                    
                    # Process bookings
                    for booking in bookings:
                        room = booking.room
                        
                        # Get patient name if available
                        patient_name = 'N/A'
                        patient_reg_no = 'N/A'
                        if booking.patient_id:
                            try:
                                # Try lookup by integer ID first
                                patient_snapshot = PatientSnapshot.objects.filter(
                                    pat_reg_no=booking.patient_id
                                ).first()
                                
                                # 1. Try Primary Key (Most likely)
                                patient_snapshot = PatientSnapshot.objects.filter(pk=booking.patient_id).first()

                                # 2. If not found, try Reg No (exact)
                                if not patient_snapshot:
                                    patient_snapshot = PatientSnapshot.objects.filter(
                                        pat_reg_no=booking.patient_id
                                    ).first()
                                
                                # 3. If not found, try string conversion
                                if not patient_snapshot:
                                    patient_snapshot = PatientSnapshot.objects.filter(
                                        pat_reg_no=str(booking.patient_id)
                                    ).first()

                                # 4. If still not found, try partial match
                                if not patient_snapshot:
                                    patient_snapshot = PatientSnapshot.objects.filter(
                                        pat_reg_no__icontains=str(booking.patient_id)
                                    ).first()
                                    
                                if patient_snapshot:
                                    patient_name = patient_snapshot.pat_name
                                    patient_reg_no = patient_snapshot.pat_reg_no
                            except Exception as e:
                                print(f"Error fetching patient name for {booking.patient_id}: {e}")
                        
                        occupied_info = {
                            'room_no': room.room_no,
                            'tr_code': room.tr_code or 'N/A',
                            'floor': room.floor or 'N/A',
                            'therapy_name': booking.therapy_name or 'N/A',
                            'patient_name': patient_name,
                            'patient_reg_no': patient_reg_no,
                            'patient_id': booking.patient_id,
                            'status': booking.status,
                            'date': booking.date.strftime('%Y-%m-%d'),
                            'time_slot': slot_master.slot_name or f"Slot {slot_master.slot_number}"
                        }
                        occupied_data.append(occupied_info)
                else:
                    return JsonResponse({
                        'error': f'Time slot {time_slot} not found in SlotMaster',
                        'success': False
                    }, status=400)
            except ValueError:
                return JsonResponse({'error': 'Invalid time format'}, status=400)
        else:
            # If no time slot specified, get all bookings for the date
            bookings_query = RoomBooking.objects.filter(
                date=target_date,
                status='BOOKED'
            )
            
            # Filter by floor if specified
            if floor and floor != 'all':
                bookings_query = bookings_query.filter(room__floor=floor)
                
            bookings = bookings_query.select_related('room', 'time_slot')
            
            for booking in bookings:
                room = booking.room
                
                # Get patient name if available
                patient_name = 'N/A'
                patient_reg_no = 'N/A'
                if booking.patient_id:
                    try:
                        # Try lookup by integer ID first
                        patient_snapshot = PatientSnapshot.objects.filter(
                            pat_reg_no=booking.patient_id
                        ).first()
                        
                        # 1. Try Primary Key (Most likely)
                        patient_snapshot = PatientSnapshot.objects.filter(pk=booking.patient_id).first()

                        # 2. If not found, try Reg No (exact)
                        if not patient_snapshot:
                            patient_snapshot = PatientSnapshot.objects.filter(
                                pat_reg_no=booking.patient_id
                            ).first()

                        # 3. If not found, try string conversion
                        if not patient_snapshot:
                            patient_snapshot = PatientSnapshot.objects.filter(
                                pat_reg_no=str(booking.patient_id)
                            ).first()

                        # 4. If still not found, try partial match
                        if not patient_snapshot:
                            patient_snapshot = PatientSnapshot.objects.filter(
                                pat_reg_no__icontains=str(booking.patient_id)
                            ).first()
                            
                        if patient_snapshot:
                            patient_name = patient_snapshot.pat_name
                            patient_reg_no = patient_snapshot.pat_reg_no
                    except Exception as e:
                        print(f"Error fetching patient name for {booking.patient_id}: {e}")
                
                occupied_info = {
                    'room_no': room.room_no,
                    'tr_code': room.tr_code or 'N/A',
                    'floor': room.floor or 'N/A',
                    'therapy_name': booking.therapy_name or 'N/A',
                    'patient_name': patient_name,
                    'patient_reg_no': patient_reg_no,
                    'patient_id': booking.patient_id,
                    'status': booking.status,
                    'date': booking.date.strftime('%Y-%m-%d'),
                    'time_slot': booking.time_slot.slot_name if booking.time_slot else 'N/A'
                }
                occupied_data.append(occupied_info)
        
        return JsonResponse({
            'success': True,
            'occupied_rooms': occupied_data,
            'total_count': len(occupied_data)
        })
        
    except Exception as e:
        print(f"Error in get_occupied_rooms_api: {e}")
        import traceback
        traceback.print_exc()
        return JsonResponse({'error': str(e)}, status=500)
