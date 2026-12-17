"""
Layer 2 Rule: Upcoming-Slot Enforcement for Rescheduling.

Rescheduling must ONLY allow upcoming slots — never already-finished or past
time slots:
- Future dates (`target_date > local today`): all slots are upcoming.
- Past dates (`target_date < local today`): no slots are upcoming.
- Today (`target_date == local today`): only slots strictly after current local
  time (`slot_time > local now_time`) are upcoming.

Boundary rule: imports ONLY stdlib and Django (`django.utils.timezone`).
"""
from datetime import date as dt_date, datetime as dt_datetime, time as dt_time
from django.utils import timezone

PAST_SLOT_RESCHEDULE_REASON = "past_slot_not_allowed"
PAST_SLOT_ERROR_MESSAGE = (
    "Cannot reschedule into an already finished or past time slot. "
    "Please select an upcoming time slot."
)
PAST_SOURCE_BOOKING_ERROR_MESSAGE = (
    "Cannot emergency-reschedule a treatment on a past date or an already-finished time slot. "
    "Only upcoming treatments can be rescheduled."
)


def get_local_now():
    """Return timezone-aware current local datetime (e.g. Asia/Kolkata)."""
    return timezone.localtime(timezone.now())


def _coerce_date(target_date):
    if target_date is None:
        return None
    if isinstance(target_date, dt_datetime):
        return target_date.date()
    if isinstance(target_date, dt_date):
        return target_date
    s = str(target_date).strip()
    if not s:
        return None
    for fmt in ("%Y-%m-%d", "%d-%m-%Y", "%Y/%m/%d"):
        try:
            return dt_datetime.strptime(s[:10], fmt).date()
        except ValueError:
            continue
    return None


def _coerce_slot_time(slot_or_time):
    if slot_or_time is None:
        return None
    if isinstance(slot_or_time, dt_datetime):
        return slot_or_time.time()
    if isinstance(slot_or_time, dt_time):
        return slot_or_time

    # Model instance (SlotMaster.slot_time or Patient.TimeSlot.start_time)
    for attr in ("slot_time", "start_time"):
        val = getattr(slot_or_time, attr, None)
        if isinstance(val, dt_time):
            return val
        if isinstance(val, dt_datetime):
            return val.time()

    s = str(slot_or_time).strip()
    if not s:
        return None
    for fmt in ("%H:%M", "%H:%M:%S", "%I:%M %p", "%I:%M%p"):
        try:
            return dt_datetime.strptime(s, fmt).time()
        except ValueError:
            continue
    return None


def is_slot_upcoming_for_reschedule(target_date, slot_or_time, *, now_local=None) -> bool:
    """
    Return True iff `(target_date, slot_or_time)` is strictly in the future
    (an upcoming slot that has not started/finished yet).
    """
    t_date = _coerce_date(target_date)
    if t_date is None:
        return True

    now_dt = now_local if now_local is not None else get_local_now()
    today_local = now_dt.date()

    if t_date > today_local:
        return True
    if t_date < today_local:
        return False

    # target_date == today_local -> slot start time must be strictly after now
    s_time = _coerce_slot_time(slot_or_time)
    if s_time is None:
        return False
    return s_time > now_dt.time()


def is_slot_finished_for_reschedule(target_date, slot_or_time, *, now_local=None) -> bool:
    """Return True iff `(target_date, slot_or_time)` is in the past / already finished."""
    return not is_slot_upcoming_for_reschedule(target_date, slot_or_time, now_local=now_local)


def filter_upcoming_slot_values(target_date, slot_values, *, now_local=None):
    """Filter an iterable of 'HH:MM' slot strings to only upcoming slots for `target_date`."""
    now_dt = now_local if now_local is not None else get_local_now()
    return [
        sv for sv in (slot_values or [])
        if is_slot_upcoming_for_reschedule(target_date, sv, now_local=now_dt)
    ]


def filter_upcoming_slots_qs(qs, target_date, *, time_field="slot_time", now_local=None):
    """Filter a SlotMaster/TimeSlot QuerySet to only upcoming slots for `target_date`."""
    t_date = _coerce_date(target_date)
    if t_date is None:
        return qs
    now_dt = now_local if now_local is not None else get_local_now()
    today_local = now_dt.date()
    if t_date > today_local:
        return qs
    if t_date < today_local:
        return qs.none()
    return qs.filter(**{f"{time_field}__gt": now_dt.time()})
