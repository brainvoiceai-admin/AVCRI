"""
Super-Admin-only Manual DB Schedule Editor.

Allows Super Admins to add, inspect, edit, or delete treatments across a
from_date..to_date range directly in the DB—either as `draft` (so tomorrow's
dates appear in Draft for the scheduler) or as `scheduled` with explicit
Room, Time Slot, and Therapist assignments (including `is_bathing`) so
next-day continuity (`TherapistBooking`) works seamlessly.
"""

import json
from datetime import date, datetime, timedelta

from django.db import transaction
from django.db.models import Q
from django.http import JsonResponse
from django.shortcuts import render
from django.utils import timezone
from django.views.decorators.http import require_GET, require_POST

from Patient.models import RoomBooking, Therapist, TherapistBooking, TreatmentRoom
from masters.models import (
    OilClass,
    Procured,
    SlotMaster,
    TherapistMaster,
    TherapyMaster,
    UsageType,
)

from .decorators import super_admin_only_required
from .models import (
    Booking,
    BookingAssignment,
    BookingItem,
    FinalScheduleRun,
    PatientSnapshot,
    SchedulingAuditLog,
    TherapyAllocation,
)


def _parse_date(val):
    if not val:
        return None
    if isinstance(val, date) and not isinstance(val, datetime):
        return val
    try:
        return datetime.strptime(str(val).strip(), '%Y-%m-%d').date()
    except (ValueError, TypeError):
        return None


def _daterange(start_d, end_d):
    cur = start_d
    while cur <= end_d:
        yield cur
        cur += timedelta(days=1)


def _format_slot_label(slot):
    if not slot:
        return ''
    t_str = slot.slot_time.strftime('%I:%M %p') if slot.slot_time else ''
    return f"{t_str} ({slot.slot_name})" if slot.slot_name else t_str


def _sync_patient_therapist(tm):
    """Ensure a matching Patient.Therapist row exists for BookingAssignment FK."""
    p_therapist, _ = Therapist.objects.get_or_create(
        therapist_code=tm.therapist_code,
        defaults={
            'therapist_name': tm.therapist_name,
            'therapist_grade': getattr(tm.therapist_grade, 'grade_name', '') or '',
            'is_bathing_therapist': bool(getattr(tm, 'is_bathing_therapist', False)),
        },
    )
    return p_therapist


def _clear_booking_locks(booking, allocation, target_date):
    """
    Remove/release all room & therapist locks for a booking on target_date
    so a `draft` or `cancelled` booking leaves zero scheduled locks in DB.
    """
    BookingAssignment.objects.filter(booking=booking).delete()
    RoomBooking.objects.filter(visit=booking).delete()
    TherapistBooking.objects.filter(
        visit=allocation,
        date=target_date,
    ).delete()


def _apply_booking_locks(booking, allocation, patient, target_date, slot, room, therapy_obj, therapists_payload, target_status):
    """
    Atomically validate conflicts and write RoomBooking (when room is provided),
    BookingAssignment, and TherapistBooking for a `scheduled` or `completed` booking.
    """
    if not slot:
        raise ValueError(f"Time Slot is required to mark {target_date} as {target_status}.")

    if not therapists_payload:
        raise ValueError(f"At least one Therapist is required to mark {target_date} as {target_status}.")

    rb_status = 'COMPLETED' if target_status == 'completed' else 'BOOKED'

    # Check RoomBooking conflict (excluding this booking) only if a room is selected
    if room:
        room_conflict = RoomBooking.objects.filter(
            room=room,
            date=target_date,
            time_slot=slot,
            status='BOOKED',
        ).exclude(visit=booking).first()
        if room_conflict:
            raise ValueError(
                f"Room {room.room_no} is already booked on {target_date} at {_format_slot_label(slot)}."
            )

    # Clear old locks for this booking before re-creating
    _clear_booking_locks(booking, allocation, target_date)

    if room:
        RoomBooking.objects.create(
            room=room,
            date=target_date,
            time_slot=slot,
            therapy_name=allocation.therapy_name,
            patient_id=patient.id,
            status=rb_status,
            visit=booking,
            therapy=allocation,
        )

    seen_codes = set()
    for t_entry in therapists_payload:
        if isinstance(t_entry, dict):
            code = str(t_entry.get('therapist_code') or t_entry.get('code') or '').strip()
            is_bathing = bool(t_entry.get('is_bathing', False))
        else:
            code = str(t_entry).strip()
            is_bathing = False

        if not code or code in seen_codes:
            continue
        seen_codes.add(code)

        tm = TherapistMaster.objects.filter(therapist_code=code).first()
        if not tm:
            raise ValueError(f"Therapist '{code}' not found in TherapistMaster.")

        # Check TherapistBooking conflict on (therapist, date, time_slot, BOOKED)
        tb_conflict = TherapistBooking.objects.filter(
            therapist=tm,
            date=target_date,
            time_slot=slot,
            status='BOOKED',
        ).first()
        if tb_conflict:
            raise ValueError(
                f"Therapist {tm.therapist_name} ({tm.therapist_code}) is already booked on {target_date} at {_format_slot_label(slot)}."
            )

        p_therapist = _sync_patient_therapist(tm)
        # Check BookingAssignment conflict on (therapist, booking_date, booking_timeslot)
        ba_conflict = BookingAssignment.objects.filter(
            therapist=p_therapist,
            booking_date=target_date,
            booking_timeslot=slot,
        ).exclude(booking=booking).first()
        if ba_conflict:
            raise ValueError(
                f"Therapist {tm.therapist_name} ({tm.therapist_code}) already has a BookingAssignment on {target_date} at {_format_slot_label(slot)}."
            )

        BookingAssignment.objects.create(
            booking=booking,
            booking_item=None,
            therapist=p_therapist,
            role=getattr(tm.therapist_grade, 'grade_name', '') or '',
            assigned_for='booking',
            status='assigned',
            booking_date=target_date,
            booking_timeslot=slot,
        )

        TherapistBooking.objects.create(
            therapist=tm,
            date=target_date,
            time_slot=slot,
            therapy_name=allocation.therapy_name,
            patient_id=patient.id,
            status=rb_status,
            visit=allocation,
            therapy=therapy_obj,
            is_bathing=is_bathing,
        )


def _refresh_allocation_status(allocation):
    """Keep TherapyAllocation.status in sync with its Bookings."""
    statuses = set(allocation.bookings.values_list('status', flat=True))
    if not statuses:
        return
    if 'scheduled' in statuses or 'completed' in statuses:
        new_status = 'allocated'
    elif 'draft' in statuses:
        new_status = 'draft'
    elif statuses == {'cancelled'}:
        new_status = 'cancelled'
    elif 'failed' in statuses:
        new_status = 'failed'
    else:
        new_status = 'draft'
    if allocation.status != new_status:
        allocation.status = new_status
        allocation.save(update_fields=['status', 'updated_at'])


def _log_manual_audit(user, action_desc, allocation=None, booking=None, extra=None):
    try:
        SchedulingAuditLog.objects.create(
            change_type='MANUAL_OVERRIDE',
            booking=booking,
            allocation=allocation,
            patient=allocation.patient if allocation else None,
            therapy_date=booking.date if booking else (allocation.from_date if allocation else timezone.localdate()),
            changed_by=user,
            reason=action_desc,
            details=extra or {},
        )
    except Exception:
        # Fallback if SchedulingAuditLog schema/choices differ in any environment
        pass


@super_admin_only_required
def manual_db_editor_view(request):
    """Render the Super-Admin Manual DB Schedule Editor page."""
    therapies = list(
        TherapyMaster.objects.filter(is_active=True)
        .order_by('therapy_name')
        .values('id', 'therapy_code', 'therapy_name', 'therapy_category')
    )
    slots = [
        {
            'id': s.id,
            'slot_name': s.slot_name or '',
            'slot_time': s.slot_time.strftime('%H:%M') if s.slot_time else '',
            'label': _format_slot_label(s),
        }
        for s in SlotMaster.objects.filter(is_active=True).order_by('slot_time')
    ]
    rooms = [
        {
            'id': r.pk,
            'room_no': r.room_no,
            'room_name': str(r.room_name) if r.room_name else '',
            'is_wheelchair_accessible': bool(r.is_wheelchair_accessible),
        }
        for r in TreatmentRoom.objects.filter(is_active=True).select_related('room_name').order_by('room_no')
    ]
    therapists = [
        {
            'id': t.id,
            'code': t.therapist_code,
            'name': t.therapist_name,
            'sex': getattr(t, 'sex', '') or getattr(t, 'gender', '') or '',
            'grade': getattr(t.therapist_grade, 'grade_name', '') or '',
            'is_bathing': bool(getattr(t, 'is_bathing_therapist', False)),
        }
        for t in TherapistMaster.objects.filter(is_active=True).select_related('therapist_grade').order_by('therapist_name')
    ]
    oil_classes = list(OilClass.objects.filter(is_active=True).order_by('name').values_list('name', flat=True))
    usage_types = list(UsageType.objects.filter(is_active=True).order_by('name').values_list('name', flat=True))
    procured_list = list(Procured.objects.filter(is_active=True).order_by('name').values_list('name', flat=True))

    context = {
        'default_date': timezone.localdate().isoformat(),
        'therapies_json': json.dumps(therapies),
        'slots_json': json.dumps(slots),
        'rooms_json': json.dumps(rooms),
        'therapists_json': json.dumps(therapists),
        'oil_classes': oil_classes,
        'usage_types': usage_types,
        'procured_list': procured_list,
    }
    return render(request, 'dashboards/scheduling/manual_db_editor.html', context)


@super_admin_only_required
@require_GET
def manual_db_patient_lookup_api(request):
    """Search PatientSnapshot by reg no or name."""
    q = (request.GET.get('q') or '').strip()
    qs = PatientSnapshot.objects.all().order_by('-updated_at')
    if q:
        qs = qs.filter(Q(pat_reg_no__icontains=q) | Q(pat_name__icontains=q))
    patients = list(
        qs[:25].values(
            'id', 'pat_reg_no', 'pat_name', 'pat_age', 'pat_sex',
            'pat_room_no', 'is_wheelchair', 'is_vip',
        )
    )
    return JsonResponse({'success': True, 'patients': patients})


@super_admin_only_required
@require_GET
def manual_db_list_api(request):
    """
    Return TherapyAllocations with their explicit from_date..to_date range
    and per-date Bookings + assigned therapists.
    """
    date_str = (request.GET.get('date') or '').strip()
    search = (request.GET.get('search') or '').strip()
    patient_q = (request.GET.get('patient') or '').strip()
    pat_room_q = (request.GET.get('pat_room') or '').strip()
    therapy_q = (request.GET.get('therapy') or '').strip()
    slot_id = (request.GET.get('slot_id') or '').strip()
    room_id = (request.GET.get('room_id') or '').strip()
    status_filter = (request.GET.get('status') or 'all').strip().lower()

    alloc_qs = TherapyAllocation.objects.select_related('patient', 'timeslot', 'room').order_by('-from_date', '-id')

    target_date = _parse_date(date_str)
    if target_date:
        alloc_qs = alloc_qs.filter(bookings__date=target_date).distinct()

    if search:
        alloc_qs = alloc_qs.filter(
            Q(patient__pat_reg_no__icontains=search)
            | Q(patient__pat_name__icontains=search)
            | Q(patient__pat_room_no__icontains=search)
            | Q(therapy_name__icontains=search)
            | Q(therapy_code__icontains=search)
        )

    if patient_q:
        alloc_qs = alloc_qs.filter(
            Q(patient__pat_reg_no__icontains=patient_q)
            | Q(patient__pat_name__icontains=patient_q)
        )

    if pat_room_q:
        alloc_qs = alloc_qs.filter(patient__pat_room_no__icontains=pat_room_q)

    if therapy_q:
        alloc_qs = alloc_qs.filter(
            Q(therapy_name__icontains=therapy_q)
            | Q(therapy_code__icontains=therapy_q)
        )

    if slot_id:
        alloc_qs = alloc_qs.filter(
            Q(timeslot_id=slot_id) | Q(bookings__timeslot_id=slot_id)
        ).distinct()

    if room_id:
        alloc_qs = alloc_qs.filter(
            Q(room_id=room_id) | Q(bookings__room_id=room_id)
        ).distinct()

    if status_filter and status_filter != 'all':
        if status_filter == 'scheduled':
            alloc_qs = alloc_qs.filter(bookings__status='scheduled').distinct()
        elif status_filter == 'draft':
            alloc_qs = alloc_qs.filter(bookings__status='draft').distinct()
        else:
            alloc_qs = alloc_qs.filter(bookings__status=status_filter).distinct()

    allocations = list(alloc_qs[:150])
    alloc_ids = [a.id for a in allocations]

    # Batch load bookings, assignments, and TherapistBooking rows
    bookings_by_alloc = {}
    booking_qs = Booking.objects.filter(allocation_id__in=alloc_ids)
    if target_date:
        booking_qs = booking_qs.filter(date=target_date)
    if slot_id:
        booking_qs = booking_qs.filter(timeslot_id=slot_id)
    if room_id:
        booking_qs = booking_qs.filter(room_id=room_id)
    if status_filter and status_filter != 'all':
        booking_qs = booking_qs.filter(status=status_filter)
    booking_qs = (
        booking_qs.select_related('timeslot', 'room')
        .prefetch_related('assignments__therapist')
        .order_by('date')
    )
    for b in booking_qs:
        bookings_by_alloc.setdefault(b.allocation_id, []).append(b)

    tb_map = {}
    for tb in TherapistBooking.objects.filter(
        visit_id__in=alloc_ids, status__in=['BOOKED', 'COMPLETED']
    ).select_related('therapist'):
        tb_map.setdefault((tb.visit_id, tb.date), []).append({
            'code': tb.therapist.therapist_code,
            'name': tb.therapist.therapist_name,
            'is_bathing': bool(tb.is_bathing),
        })

    stats = {'draft': 0, 'scheduled': 0, 'completed': 0, 'cancelled': 0, 'failed': 0}
    results = []
    for a in allocations:
        b_list = []
        for b in bookings_by_alloc.get(a.id, []):
            if b.status in stats:
                stats[b.status] += 1

            therapists_list = tb_map.get((a.id, b.date), [])
            if not therapists_list:
                # Fallback to BookingAssignment if TherapistBooking was absent
                for ba in b.assignments.filter(status='assigned'):
                    therapists_list.append({
                        'code': ba.therapist.therapist_code,
                        'name': ba.therapist.therapist_name,
                        'is_bathing': False,
                    })

            b_list.append({
                'id': b.id,
                'date': b.date.isoformat(),
                'status': b.status,
                'timeslot_id': b.timeslot_id,
                'timeslot_label': _format_slot_label(b.timeslot),
                'room_id': b.room_id,
                'room_no': b.room.room_no if b.room else '',
                'therapists': therapists_list,
            })

        results.append({
            'id': a.id,
            'patient': {
                'id': a.patient_id,
                'pat_reg_no': a.patient.pat_reg_no,
                'pat_name': a.patient.pat_name or '',
                'pat_age': a.patient.pat_age or '',
                'pat_sex': a.patient.pat_sex or '',
                'pat_room_no': a.patient.pat_room_no or '',
                'is_wheelchair': bool(a.patient.is_wheelchair),
                'is_vip': bool(a.patient.is_vip),
            },
            'therapy_code': a.therapy_code,
            'therapy_name': a.therapy_name,
            'ext_int': a.ext_int,
            'from_date': a.from_date.isoformat(),
            'to_date': a.to_date.isoformat(),
            'days': a.days,
            'status': a.status,
            'timeslot_id': a.timeslot_id,
            'timeslot_label': _format_slot_label(a.timeslot),
            'room_id': a.room_id,
            'room_no': a.room.room_no if a.room else '',
            'oil_class': a.oil_class,
            'usage': a.usage,
            'procured_from': a.procured_from,
            'bathing_therapists_count': a.bathing_therapists_count,
            'is_wheelchair': bool(a.is_wheelchair),
            'is_vip': bool(a.is_vip),
            'notes': a.notes,
            'bookings': b_list,
        })

    return JsonResponse({'success': True, 'allocations': results, 'stats': stats})


@super_admin_only_required
@require_POST
def manual_db_save_api(request):
    """
    Create or update a TherapyAllocation + per-date Bookings across from_date..to_date.
    Supports `mode`:
      - 'draft': all dates in range saved as draft (no therapist/room locks)
      - 'scheduled': all dates in range saved as scheduled with therapists + room + slot
      - 'split': per-date statuses via `date_statuses` map (e.g. today=scheduled, tomorrow=draft)
    """
    try:
        data = json.loads(request.body.decode('utf-8') or '{}')
    except Exception:
        return JsonResponse({'success': False, 'error': 'Invalid JSON payload'}, status=400)

    pat_reg_no = str(data.get('pat_reg_no') or '').strip()
    pat_name = str(data.get('pat_name') or '').strip()
    if not pat_reg_no:
        return JsonResponse({'success': False, 'error': 'Patient Registration No is required.'}, status=400)

    from_date = _parse_date(data.get('from_date'))
    to_date = _parse_date(data.get('to_date'))
    if not from_date or not to_date or to_date < from_date:
        return JsonResponse({'success': False, 'error': 'Valid From Date and To Date (To >= From) are required.'}, status=400)

    if (to_date - from_date).days > 90:
        return JsonResponse({'success': False, 'error': 'Date range cannot exceed 90 days.'}, status=400)

    therapy_code = str(data.get('therapy_code') or '').strip()
    therapy_name = str(data.get('therapy_name') or '').strip()
    therapy_obj = None
    if therapy_code:
        therapy_obj = TherapyMaster.objects.filter(therapy_code=therapy_code).first()
    if not therapy_obj and therapy_name:
        therapy_obj = TherapyMaster.objects.filter(therapy_name__iexact=therapy_name).first()
    if therapy_obj:
        therapy_code = therapy_obj.therapy_code
        therapy_name = therapy_obj.therapy_name
    if not therapy_name:
        return JsonResponse({'success': False, 'error': 'Therapy is required.'}, status=400)

    mode = str(data.get('mode') or 'draft').strip().lower()
    if mode not in ('draft', 'scheduled', 'split'):
        return JsonResponse({'success': False, 'error': 'Invalid mode (expected draft, scheduled, or split).'}, status=400)

    default_slot = SlotMaster.objects.filter(id=data.get('timeslot_id')).first() if data.get('timeslot_id') else None
    default_room = TreatmentRoom.objects.filter(pk=data.get('room_id')).first() if data.get('room_id') else None
    default_therapists = data.get('therapists') or []
    date_statuses = data.get('date_statuses') or {}
    per_date_overrides = data.get('per_date_overrides') or {}

    try:
        with transaction.atomic():
            patient, _ = PatientSnapshot.objects.update_or_create(
                pat_reg_no=pat_reg_no,
                defaults={
                    'pat_name': pat_name or None,
                    'pat_age': str(data.get('pat_age') or '').strip() or None,
                    'pat_sex': str(data.get('pat_sex') or '').strip() or None,
                    'pat_room_no': str(data.get('pat_room_no') or '').strip() or None,
                    'is_wheelchair': bool(data.get('is_wheelchair', False)),
                    'is_vip': bool(data.get('is_vip', False)),
                },
            )

            days_count = (to_date - from_date).days + 1
            alloc_id = data.get('allocation_id')
            ext_int = str(data.get('ext_int') or getattr(therapy_obj, 'therapy_category', '') or '').strip()
            items_groups = data.get('items_groups') if isinstance(data.get('items_groups'), list) else []

            alloc_defaults = {
                'patient': patient,
                'therapy_code': therapy_code or therapy_name[:50],
                'therapy_name': therapy_name,
                'ext_int': ext_int,
                'timeslot': default_slot,
                'room': default_room,
                'from_date': from_date,
                'to_date': to_date,
                'days': days_count,
                'oil_class': str(data.get('oil_class') or '').strip(),
                'usage': str(data.get('usage') or '').strip(),
                'procured_from': str(data.get('procured_from') or '').strip(),
                'is_wheelchair': bool(data.get('is_wheelchair', False)),
                'is_vip': bool(data.get('is_vip', False)),
                'bathing_therapists_count': int(data.get('bathing_therapists_count') or 0),
                'notes': str(data.get('notes') or '').strip(),
                'allocated_by': request.user,
            }

            if alloc_id:
                allocation = TherapyAllocation.objects.select_for_update().get(id=alloc_id)
                for k, v in alloc_defaults.items():
                    setattr(allocation, k, v)
                if items_groups:
                    allocation.items_groups = items_groups
                allocation.save()
            else:
                alloc_defaults['items_groups'] = items_groups
                alloc_defaults['status'] = 'allocated' if mode == 'scheduled' else 'draft'
                allocation = TherapyAllocation.objects.create(**alloc_defaults)

            # Remove out-of-range bookings if date range shrank during edit
            out_of_range = Booking.objects.filter(allocation=allocation).exclude(date__range=(from_date, to_date))
            for old_b in out_of_range:
                _clear_booking_locks(old_b, allocation, old_b.date)
                old_b.delete()

            saved_dates = []
            for cur_d in _daterange(from_date, to_date):
                d_iso = cur_d.isoformat()
                ov = per_date_overrides.get(d_iso) or {}

                if mode == 'split':
                    d_status = str(ov.get('status') or date_statuses.get(d_iso) or 'draft').strip().lower()
                else:
                    d_status = str(ov.get('status') or mode).strip().lower()

                if d_status not in ('draft', 'scheduled', 'completed', 'cancelled'):
                    d_status = 'draft'

                d_slot = SlotMaster.objects.filter(id=ov['timeslot_id']).first() if ov.get('timeslot_id') else default_slot
                d_room = TreatmentRoom.objects.filter(pk=ov['room_id']).first() if ov.get('room_id') else default_room
                d_therapists = ov.get('therapists') if ov.get('therapists') is not None else default_therapists

                booking = Booking.objects.filter(allocation=allocation, date=cur_d).first()

                # Enforce Booking unique constraint (room, date, timeslot) cleanly
                if d_room and d_slot:
                    b_conflict = Booking.objects.filter(
                        room=d_room, date=cur_d, timeslot=d_slot
                    ).exclude(id=booking.id if booking else None).first()
                    if b_conflict:
                        raise ValueError(
                            f"Room {d_room.room_no} already has a Booking ({b_conflict.allocation.patient.pat_reg_no}) on {d_iso} at {_format_slot_label(d_slot)}."
                        )

                if booking:
                    booking.timeslot = d_slot
                    booking.room = d_room
                    booking.status = d_status
                    booking.is_wheelchair = allocation.is_wheelchair
                    booking.is_vip = allocation.is_vip
                    booking.bathing_therapists_count = allocation.bathing_therapists_count
                    booking.snapshot_therapy_name = allocation.therapy_name
                    booking.save()
                else:
                    booking = Booking.objects.create(
                        allocation=allocation,
                        date=cur_d,
                        timeslot=d_slot,
                        room=d_room,
                        status=d_status,
                        is_wheelchair=allocation.is_wheelchair,
                        is_vip=allocation.is_vip,
                        bathing_therapists_count=allocation.bathing_therapists_count,
                        snapshot_therapy_name=allocation.therapy_name,
                    )

                if items_groups:
                    BookingItem.objects.filter(booking=booking).delete()
                    for item in items_groups:
                        if isinstance(item, dict) and (item.get('item_name') or item.get('item_code')):
                            BookingItem.objects.create(
                                booking=booking,
                                item_code=str(item.get('item_code') or ''),
                                item_name=str(item.get('item_name') or ''),
                                dosage=str(item.get('dosage') or ''),
                                uno=str(item.get('uno') or ''),
                                status='scheduled' if d_status in ('draft', 'scheduled') else d_status,
                            )

                if d_status in ('scheduled', 'completed'):
                    _apply_booking_locks(
                        booking, allocation, patient, cur_d, d_slot, d_room, therapy_obj, d_therapists, d_status
                    )
                else:
                    _clear_booking_locks(booking, allocation, cur_d)

                saved_dates.append({'date': d_iso, 'status': d_status, 'booking_id': booking.id})

            _refresh_allocation_status(allocation)
            _log_manual_audit(
                request.user,
                f"Manual DB editor save ({mode}) for {pat_reg_no} [{from_date}..{to_date}]",
                allocation=allocation,
                extra={'mode': mode, 'dates': saved_dates},
            )

        return JsonResponse({
            'success': True,
            'allocation_id': allocation.id,
            'status': allocation.status,
            'saved_dates': saved_dates,
        })
    except TherapyAllocation.DoesNotExist:
        return JsonResponse({'success': False, 'error': 'Allocation not found.'}, status=404)
    except ValueError as ve:
        return JsonResponse({'success': False, 'error': str(ve)}, status=409)
    except Exception as exc:
        return JsonResponse({'success': False, 'error': str(exc)}, status=500)


@super_admin_only_required
@require_POST
def manual_db_update_booking_api(request):
    """Update a single Booking row's status, slot, room, and therapists in DB."""
    try:
        data = json.loads(request.body.decode('utf-8') or '{}')
    except Exception:
        return JsonResponse({'success': False, 'error': 'Invalid JSON payload'}, status=400)

    booking_id = data.get('booking_id')
    if not booking_id:
        return JsonResponse({'success': False, 'error': 'booking_id is required.'}, status=400)

    new_status = str(data.get('status') or '').strip().lower()
    if new_status not in ('draft', 'scheduled', 'completed', 'cancelled'):
        return JsonResponse({'success': False, 'error': 'Invalid status.'}, status=400)

    try:
        with transaction.atomic():
            booking = Booking.objects.select_for_update().select_related('allocation', 'allocation__patient').get(id=booking_id)
            allocation = booking.allocation
            patient = allocation.patient
            slot = (SlotMaster.objects.filter(id=data.get('timeslot_id')).first() if data.get('timeslot_id') else None) if 'timeslot_id' in data else booking.timeslot
            room = (TreatmentRoom.objects.filter(pk=data.get('room_id')).first() if data.get('room_id') else None) if 'room_id' in data else booking.room
            therapists = data.get('therapists') or []

            if room and slot:
                b_conflict = Booking.objects.filter(
                    room=room, date=booking.date, timeslot=slot
                ).exclude(id=booking.id).first()
                if b_conflict:
                    raise ValueError(
                        f"Room {room.room_no} already has a Booking ({b_conflict.allocation.patient.pat_reg_no}) on {booking.date} at {_format_slot_label(slot)}."
                    )

            booking.timeslot = slot
            booking.room = room
            booking.status = new_status
            booking.save(update_fields=['timeslot', 'room', 'status', 'updated_at'])

            therapy_obj = TherapyMaster.objects.filter(therapy_code=allocation.therapy_code).first() or TherapyMaster.objects.filter(therapy_name__iexact=allocation.therapy_name).first()

            if new_status in ('scheduled', 'completed'):
                _apply_booking_locks(booking, allocation, patient, booking.date, slot, room, therapy_obj, therapists, new_status)
            else:
                _clear_booking_locks(booking, allocation, booking.date)

            _refresh_allocation_status(allocation)
            _log_manual_audit(
                request.user,
                f"Manual DB booking #{booking.id} updated to {new_status}",
                allocation=allocation,
                booking=booking,
                extra={'status': new_status, 'therapists': therapists},
            )

        return JsonResponse({'success': True, 'booking_id': booking.id, 'allocation_status': allocation.status})
    except Booking.DoesNotExist:
        return JsonResponse({'success': False, 'error': 'Booking not found.'}, status=404)
    except ValueError as ve:
        return JsonResponse({'success': False, 'error': str(ve)}, status=409)
    except Exception as exc:
        return JsonResponse({'success': False, 'error': str(exc)}, status=500)


@super_admin_only_required
@require_POST
def manual_db_delete_api(request):
    """Delete a single Booking or an entire TherapyAllocation (with all linked locks)."""
    try:
        data = json.loads(request.body.decode('utf-8') or '{}')
    except Exception:
        return JsonResponse({'success': False, 'error': 'Invalid JSON payload'}, status=400)

    booking_id = data.get('booking_id')
    allocation_id = data.get('allocation_id')

    try:
        with transaction.atomic():
            if booking_id:
                booking = Booking.objects.select_for_update().select_related('allocation').get(id=booking_id)
                alloc = booking.allocation
                _clear_booking_locks(booking, alloc, booking.date)
                booking.delete()
                if not alloc.bookings.exists():
                    alloc.delete()
                else:
                    _refresh_allocation_status(alloc)
                return JsonResponse({'success': True, 'deleted': 'booking'})

            if allocation_id:
                alloc = TherapyAllocation.objects.select_for_update().get(id=allocation_id)
                for b in alloc.bookings.all():
                    _clear_booking_locks(b, alloc, b.date)
                alloc.delete()
                return JsonResponse({'success': True, 'deleted': 'allocation'})

        return JsonResponse({'success': False, 'error': 'Provide booking_id or allocation_id.'}, status=400)
    except (Booking.DoesNotExist, TherapyAllocation.DoesNotExist):
        return JsonResponse({'success': False, 'error': 'Record not found.'}, status=404)
    except Exception as exc:
        return JsonResponse({'success': False, 'error': str(exc)}, status=500)


@super_admin_only_required
@require_POST
def manual_db_bulk_action_api(request):
    """
    Bulk actions for user-friendly DB management:
      - action='mark_draft': set selected booking_ids (or all bookings on target date / date range / allocation_id) to 'draft' and clear locks.
      - action='delete_bookings': delete selected booking_ids (or all bookings on target date / date range).
    """
    try:
        data = json.loads(request.body.decode('utf-8') or '{}')
    except Exception:
        return JsonResponse({'success': False, 'error': 'Invalid JSON payload'}, status=400)

    action = str(data.get('action') or '').strip().lower()
    booking_ids = data.get('booking_ids') or []
    allocation_id = data.get('allocation_id')
    date_str = (data.get('date') or '').strip()
    target_date = _parse_date(date_str)
    from_date_str = (data.get('from_date') or '').strip()
    to_date_str = (data.get('to_date') or '').strip()
    from_date = _parse_date(from_date_str)
    to_date = _parse_date(to_date_str)

    if action not in ('mark_draft', 'delete_bookings'):
        return JsonResponse({'success': False, 'error': 'Invalid bulk action.'}, status=400)

    has_date_range = bool(from_date_str or to_date_str)
    if has_date_range:
        if not from_date or not to_date:
            return JsonResponse({'success': False, 'error': 'Provide both valid From Date and To Date.'}, status=400)
        if from_date > to_date:
            return JsonResponse({'success': False, 'error': 'From Date cannot be after To Date.'}, status=400)

    qs = Booking.objects.select_related('allocation')
    if booking_ids:
        qs = qs.filter(id__in=booking_ids)
    elif allocation_id:
        qs = qs.filter(allocation_id=allocation_id)
        if target_date:
            qs = qs.filter(date=target_date)
        elif has_date_range:
            qs = qs.filter(date__gte=from_date, date__lte=to_date)
    elif has_date_range:
        qs = qs.filter(date__gte=from_date, date__lte=to_date)
    elif target_date:
        qs = qs.filter(date=target_date)
    else:
        return JsonResponse({'success': False, 'error': 'Select bookings, an allocation, a date, or a date range first.'}, status=400)

    try:
        affected_allocs = set()
        count = 0
        with transaction.atomic():
            bookings = list(qs.select_for_update())
            for b in bookings:
                alloc = b.allocation
                affected_allocs.add(alloc)
                _clear_booking_locks(b, alloc, b.date)
                if action == 'mark_draft':
                    if b.status != 'draft':
                        b.status = 'draft'
                        b.save(update_fields=['status', 'updated_at'])
                    count += 1
                elif action == 'delete_bookings':
                    b.delete()
                    count += 1

            for alloc in affected_allocs:
                if not alloc.bookings.exists():
                    alloc.delete()
                else:
                    _refresh_allocation_status(alloc)

            if action == 'mark_draft' and target_date and not booking_ids and not allocation_id:
                TherapistBooking.objects.filter(date=target_date).delete()
                RoomBooking.objects.filter(date=target_date).delete()
                BookingAssignment.objects.filter(booking__date=target_date).delete()
                FinalScheduleRun.objects.filter(run_date=target_date).delete()
            elif has_date_range and not booking_ids and not allocation_id:
                TherapistBooking.objects.filter(date__gte=from_date, date__lte=to_date).delete()
                RoomBooking.objects.filter(date__gte=from_date, date__lte=to_date).delete()
                BookingAssignment.objects.filter(booking__date__gte=from_date, booking__date__lte=to_date).delete()
                FinalScheduleRun.objects.filter(run_date__gte=from_date, run_date__lte=to_date).delete()

            _log_manual_audit(
                request.user,
                f"Manual DB bulk action '{action}' on {count} booking(s)",
                extra={
                    'action': action,
                    'count': count,
                    'date': date_str,
                    'from_date': from_date_str,
                    'to_date': to_date_str,
                },
            )

        return JsonResponse({'success': True, 'action': action, 'count': count})
    except Exception as exc:
        return JsonResponse({'success': False, 'error': str(exc)}, status=500)
