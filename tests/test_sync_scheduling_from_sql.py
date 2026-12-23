import datetime
from io import StringIO
from unittest.mock import patch

import pytest
from django.core.management import call_command

from masters.models import SlotMaster, TherapistGrade, TherapistMaster, TherapyMaster
from Patient.models import RoomBooking, Therapist, TherapistBooking, TreatmentRoom
from Sheduling.models import (
    Booking,
    BookingAssignment,
    BookingItem,
    FinalScheduleRun,
    PatientSnapshot,
    TherapyAllocation,
)


class _FakeCursor:
    def __init__(self, handler):
        self._handler = handler
        self._rows = []

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def execute(self, sql, params=None):
        self._rows = self._handler(sql, params or [])

    def fetchall(self):
        return list(self._rows)


class _FakeConn:
    def __init__(self, handler):
        self._handler = handler

    def cursor(self):
        return _FakeCursor(self._handler)


class _FakeConnections:
    def __init__(self, mapping):
        self._mapping = mapping

    def __getitem__(self, alias):
        if alias in self._mapping:
            return _FakeConn(self._mapping[alias])
        raise RuntimeError(f"Offline db: {alias}")


@pytest.mark.django_db
def test_clear_previous_preserves_future_dates_as_draft_and_imports_target_date():
    slot = SlotMaster.objects.create(slot_number=1, slot_time=datetime.time(6, 30), is_active=True)
    room1 = TreatmentRoom.objects.create(room_no="TR-2", is_active=True)
    grade = TherapistGrade.objects.create(name="Senior Therapist", display_order=1, is_active=True)

    th1 = TherapistMaster.objects.create(
        therapist_code="THP1150",
        therapist_name="Dakshayani",
        therapist_grade=grade,
        employee_code="201",
        therapist_gender="Female",
        is_active=True,
    )
    TherapistMaster.objects.create(
        therapist_code="THP1351",
        therapist_name="Divya .M",
        therapist_grade=grade,
        employee_code="722",
        therapist_gender="Female",
        is_active=True,
    )
    pt1 = Therapist.objects.create(therapist_code="THP1150", therapist_name="Dakshayani", therapist_grade="Senior Therapist")
    Therapist.objects.create(therapist_code="THP1351", therapist_name="Divya .M", therapist_grade="Senior Therapist")
    TherapyMaster.objects.create(
        therapy_code="THEB047",
        therapy_name="Abh& LP(2 T)",
        therapy_category="Medium",
        therapy_duration="45",
        bathing_required="Yes",
        treatment_room_required="Yes",
        total_no_of_therapist=2,
    )

    p_past = PatientSnapshot.objects.create(pat_reg_no="100001", pat_name="Past Patient")
    p_span = PatientSnapshot.objects.create(pat_reg_no="220122026", pat_name="KAVITA KRISHNAN")
    p_future = PatientSnapshot.objects.create(pat_reg_no="306102023", pat_name="KIRTHIKA BOJARAJAN")

    # 1. Past-only allocation (Dec 20..22) -> SHOULD BE CLEARED
    a_past = TherapyAllocation.objects.create(
        patient=p_past,
        therapy_code="THEB047",
        therapy_name="Abh& LP(2 T)",
        timeslot=slot,
        from_date=datetime.date(2026, 12, 20),
        to_date=datetime.date(2026, 12, 22),
        days=3,
        status="allocated",
    )
    b_past = Booking.objects.create(
        allocation=a_past,
        date=datetime.date(2026, 12, 22),
        timeslot=slot,
        room=room1,
        status="scheduled",
        snapshot_therapy_name="Abh& LP(2 T)",
    )
    RoomBooking.objects.create(room=room1, date=datetime.date(2026, 12, 22), time_slot=slot, therapy_name="Abh& LP(2 T)", patient_id=p_past.id, status="BOOKED", visit=b_past, therapy=a_past)
    TherapistBooking.objects.create(therapist=th1, date=datetime.date(2026, 12, 22), time_slot=slot, therapy_name="Abh& LP(2 T)", patient_id=p_past.id, status="BOOKED", visit=a_past)
    FinalScheduleRun.objects.create(run_date=datetime.date(2026, 12, 22), status=FinalScheduleRun.Status.SUCCESS)

    # 2. Spanning allocation (Dec 21..25): Dec 23 cleared, Dec 24-25 kept as draft + BookingItems intact
    a_span = TherapyAllocation.objects.create(
        patient=p_span,
        therapy_code="THEB047",
        therapy_name="Abh& LP(2 T)",
        timeslot=slot,
        from_date=datetime.date(2026, 12, 21),
        to_date=datetime.date(2026, 12, 25),
        days=5,
        status="allocated",
    )
    Booking.objects.create(allocation=a_span, date=datetime.date(2026, 12, 23), timeslot=slot, status="draft", snapshot_therapy_name="Abh& LP(2 T)")
    b_span_24 = Booking.objects.create(allocation=a_span, date=datetime.date(2026, 12, 24), timeslot=slot, room=room1, status="scheduled", snapshot_therapy_name="Abh& LP(2 T)")
    BookingAssignment.objects.create(booking=b_span_24, therapist=pt1, role="Senior Therapist", assigned_for="booking", status="assigned", booking_date=datetime.date(2026, 12, 24), booking_timeslot=slot)
    RoomBooking.objects.create(room=room1, date=datetime.date(2026, 12, 24), time_slot=slot, therapy_name="Abh& LP(2 T)", patient_id=p_span.id, status="BOOKED", visit=b_span_24, therapy=a_span)
    TherapistBooking.objects.create(therapist=th1, date=datetime.date(2026, 12, 24), time_slot=slot, therapy_name="Abh& LP(2 T)", patient_id=p_span.id, status="BOOKED", visit=a_span)
    item_24 = BookingItem.objects.create(booking=b_span_24, item_code="9103", item_name="Kottamchukkadi Oil", dosage="50", uno="ml")
    b_span_25 = Booking.objects.create(allocation=a_span, date=datetime.date(2026, 12, 25), timeslot=slot, status="draft", snapshot_therapy_name="Abh& LP(2 T)")

    # 3. Future-only allocation (Dec 24..26): 100% preserved (including cancelled booking)
    a_future = TherapyAllocation.objects.create(
        patient=p_future,
        therapy_code="THEB047",
        therapy_name="Dhanyamla Dhara",
        timeslot=slot,
        from_date=datetime.date(2026, 12, 24),
        to_date=datetime.date(2026, 12, 26),
        days=3,
        status="draft",
    )
    b_future_24 = Booking.objects.create(allocation=a_future, date=datetime.date(2026, 12, 24), timeslot=slot, status="draft", snapshot_therapy_name="Dhanyamla Dhara")
    b_future_25_cancelled = Booking.objects.create(allocation=a_future, date=datetime.date(2026, 12, 25), timeslot=slot, status="cancelled", snapshot_therapy_name="Dhanyamla Dhara")

    def fake_iptherapy(sql, params):
        if "FROM [dbo].[Scheduling]" in sql:
            return [
                (datetime.datetime(2026, 12, 23), 1, "TR-2", "Abhyangam & LP (2)hipdown", "220122026", "Dakshayani", "6.30 AM", "DS-2", None, "KAVITA KRISHNAN", "THP1150", "TRY1084", "Female", "Senior Therapist", "1", 0, 0, "No"),
                (datetime.datetime(2026, 12, 23), 1, "TR-2", "*Abhyangam & LP (2)hipdown", "220122026", "Divya. M*", "6.30 AM", "DS-2", None, "KAVITA KRISHNAN", "THP1351", "TRY1084", "Female", "Senior Therapist", "1", 0, 0, ""),
            ]
        if "FROM [dbo].[Therapy_Master]" in sql:
            return [("TRY1084", "Abhyangam & LP (2)")]
        return []

    fake_conns = _FakeConnections({"iptherapy_db": fake_iptherapy})
    out = StringIO()
    with patch("Sheduling.management.commands.sync_scheduling_from_sql.connections", fake_conns), \
         patch("Sheduling.vip_service.is_patient_vip", return_value=False):
        call_command("sync_scheduling_from_sql", "--date", "2026-12-23", "--clear-previous", stdout=out)

    # Past-only data (<= 22nd) cleared
    assert not TherapyAllocation.objects.filter(pk=a_past.pk).exists()
    assert Booking.objects.filter(date__lt=datetime.date(2026, 12, 23)).count() == 0
    assert RoomBooking.objects.filter(date__lt=datetime.date(2026, 12, 23)).count() == 0
    assert TherapistBooking.objects.filter(date__lt=datetime.date(2026, 12, 23)).count() == 0
    assert not FinalScheduleRun.objects.filter(run_date=datetime.date(2026, 12, 22)).exists()

    # Target date (23rd) has Rudra data with BOTH therapists
    b_23 = Booking.objects.filter(date=datetime.date(2026, 12, 23))
    assert b_23.count() == 1
    assert b_23.first().status == "scheduled"
    assert set(b_23.first().assignments.values_list("therapist_id", flat=True)) == {"THP1150", "THP1351"}
    assert RoomBooking.objects.filter(date=datetime.date(2026, 12, 23)).count() == 1
    assert TherapistBooking.objects.filter(date=datetime.date(2026, 12, 23)).count() == 2
    assert FinalScheduleRun.objects.filter(run_date=datetime.date(2026, 12, 23)).exists()

    # Future dates (>= 24th) preserved and cleanly in draft state
    assert TherapyAllocation.objects.filter(pk=a_span.pk).exists()
    assert TherapyAllocation.objects.filter(pk=a_future.pk).exists()
    a_span.refresh_from_db()
    b_span_24.refresh_from_db()
    b_span_25.refresh_from_db()
    b_future_24.refresh_from_db()
    b_future_25_cancelled.refresh_from_db()

    assert a_span.status == "draft"
    assert b_span_24.status == "draft"
    assert b_span_24.room is None
    assert BookingAssignment.objects.filter(booking=b_span_24).count() == 0
    assert RoomBooking.objects.filter(date__gt=datetime.date(2026, 12, 23)).count() == 0
    assert TherapistBooking.objects.filter(date__gt=datetime.date(2026, 12, 23)).count() == 0
    assert BookingItem.objects.filter(pk=item_24.pk, booking=b_span_24).exists()
    assert b_span_25.status == "draft"
    assert b_future_24.status == "draft"
    assert b_future_25_cancelled.status == "cancelled"
