"""
Deterministic test data factories for Playwright E2E Phase 3 tests (Therapist & Room Allocation).

All seeded records live strictly inside the isolated pytest-django SQLite test database.
Reuses `get_safe_future_schedule_date` from `tests_e2e/fixtures/scheduling_data.py`.
"""

from datetime import time, timedelta

from masters.models import (
    EmergencyLeave,
    ShiftMaster,
    ShiftSlotMapping,
    SlotMaster,
    TherapistGrade,
    TherapistLeaveMaster,
    TherapistMaster,
    TherapistShiftMapping,
    TherapyMaster,
)
from Patient.models import (
    RoomBooking,
    RoomName,
    Therapist as PatientTherapist,
    TherapistBooking,
    TreatmentRoom,
)
from Sheduling.models import Booking, BookingAssignment, PatientSnapshot, TherapyAllocation
from tests_e2e.fixtures.scheduling_data import get_safe_future_schedule_date


# ---------------------------------------------------------------------------
# Reusable low-level deterministic seed helpers
# ---------------------------------------------------------------------------


def ensure_slot(slot_number: int, slot_time: time, slot_name: str, is_vamanam_slot: bool = False):
    slot, _ = SlotMaster.objects.get_or_create(
        slot_number=slot_number,
        defaults={
            "slot_time": slot_time,
            "slot_name": slot_name,
            "is_active": True,
            "is_vamanam_slot": is_vamanam_slot,
        },
    )
    slot.slot_time = slot_time
    slot.slot_name = slot_name
    slot.is_active = True
    slot.is_vamanam_slot = is_vamanam_slot
    slot.save()
    return slot


def ensure_standard_availability_slots():
    """
    Seed the four fallback slot times (`09:00`, `10:00`, `14:00`, `15:00`) that
    `static/js/therapist_availability.js` queries automatically on `DOMContentLoaded`
    so opening `/sheduling/therapist-availability/` produces zero HTTP 400 responses.
    """
    return {
        "09:00": ensure_slot(901, time(9, 0), "09:00 AM"),
        "10:00": ensure_slot(902, time(10, 0), "10:00 AM"),
        "14:00": ensure_slot(903, time(14, 0), "02:00 PM"),
        "15:00": ensure_slot(904, time(15, 0), "03:00 PM"),
    }


def ensure_room(
    room_no: str,
    *,
    floor: str = "G",
    is_active: bool = True,
    is_wheelchair_accessible: bool = False,
):
    room_name, _ = RoomName.objects.get_or_create(
        name=f"E2E Room {room_no}",
        defaults={"is_active": True},
    )
    room, _ = TreatmentRoom.objects.get_or_create(
        room_no=room_no,
        defaults={
            "room_name": room_name,
            "floor": floor,
            "is_active": is_active,
            "is_steam_room": False,
            "is_vamanam_room": False,
            "is_wheelchair_accessible": is_wheelchair_accessible,
        },
    )
    room.floor = floor
    room.is_active = is_active
    room.is_steam_room = False
    room.is_vamanam_room = False
    room.is_wheelchair_accessible = is_wheelchair_accessible
    room.save()
    return room


def ensure_grade(name: str, display_order: int):
    grade, _ = TherapistGrade.objects.get_or_create(
        name=name,
        defaults={"display_order": display_order, "is_active": True},
    )
    grade.display_order = display_order
    grade.is_active = True
    grade.save()
    return grade


def ensure_therapist(
    *,
    code: str,
    emp_code: str,
    name: str,
    gender: str,
    grade: TherapistGrade,
    is_bathing: bool = False,
    is_helping: bool = False,
    is_active: bool = True,
):
    tm, _ = TherapistMaster.objects.get_or_create(
        therapist_code=code,
        defaults={
            "employee_code": emp_code,
            "therapist_name": name,
            "therapist_gender": gender,
            "therapist_grade": grade,
            "is_bathing_therapist": is_bathing,
            "is_helping_therapist": is_helping,
            "is_active": is_active,
        },
    )
    tm.employee_code = emp_code
    tm.therapist_name = name
    tm.therapist_gender = gender
    tm.therapist_grade = grade
    tm.is_bathing_therapist = is_bathing
    tm.is_helping_therapist = is_helping
    tm.is_active = is_active
    tm.save()

    pt, _ = PatientTherapist.objects.get_or_create(
        therapist_code=code,
        defaults={
            "therapist_name": name,
            "therapist_grade": grade.name,
            "is_bathing_therapist": is_bathing,
        },
    )
    pt.therapist_name = name
    pt.therapist_grade = grade.name
    pt.is_bathing_therapist = is_bathing
    pt.save()
    return tm, pt


def ensure_therapy(
    *,
    code: str,
    name: str,
    category: str = "Medium",
    bathing_required: str = "No",
    no_of_senior: int = 1,
    no_of_junior: int = 0,
    total_therapists: int = 1,
    is_dhara_pizhichil: bool = False,
):
    therapy, _ = TherapyMaster.objects.get_or_create(
        therapy_code=code,
        defaults={
            "therapy_name": name,
            "therapy_category": category,
            "therapy_duration": "45 mins",
            "bathing_required": bathing_required,
            "treatment_room_required": "Yes",
            "cost_of_therapy": 1000,
            "patient_type": "IP",
            "no_of_senior_therapist": no_of_senior,
            "no_of_junior_therapist": no_of_junior,
            "total_no_of_therapist": total_therapists,
            "is_dhara_pizhichil": is_dhara_pizhichil,
            "is_active": True,
        },
    )
    therapy.therapy_name = name
    therapy.therapy_category = category
    therapy.bathing_required = bathing_required
    therapy.treatment_room_required = "Yes"
    therapy.no_of_senior_therapist = no_of_senior
    therapy.no_of_junior_therapist = no_of_junior
    therapy.total_no_of_therapist = total_therapists
    therapy.is_dhara_pizhichil = is_dhara_pizhichil
    therapy.is_active = True
    therapy.save()
    return therapy


def ensure_patient(
    *,
    reg_no: str,
    name: str,
    sex: str = "Male",
    age: str = "40",
    room_no: str = "DS-1",
    is_wheelchair: bool = False,
):
    patient, _ = PatientSnapshot.objects.get_or_create(
        pat_reg_no=reg_no,
        defaults={
            "pat_name": name,
            "pat_sex": sex,
            "pat_age": age,
            "pat_room_no": room_no,
            "is_wheelchair": is_wheelchair,
            "is_vip": False,
        },
    )
    patient.pat_name = name
    patient.pat_sex = sex
    patient.pat_age = age
    patient.pat_room_no = room_no
    patient.is_wheelchair = is_wheelchair
    patient.is_vip = False
    patient.save()
    return patient


def create_draft_allocation_with_bookings(
    *,
    patient: PatientSnapshot,
    therapy: TherapyMaster,
    slot: SlotMaster,
    dates: list,
    is_wheelchair: bool = False,
):
    """Create a TherapyAllocation covering `dates` with one draft Booking per date."""
    from_date = min(dates)
    to_date = max(dates)
    allocation = TherapyAllocation.objects.create(
        patient=patient,
        therapy_code=therapy.therapy_code,
        therapy_name=therapy.therapy_name,
        timeslot=slot,
        room=None,
        from_date=from_date,
        to_date=to_date,
        days=len(dates),
        status="draft",
        is_wheelchair=is_wheelchair,
    )
    bookings = []
    for d in dates:
        bookings.append(
            Booking.objects.create(
                allocation=allocation,
                date=d,
                timeslot=slot,
                room=None,
                status="draft",
                is_wheelchair=is_wheelchair,
                snapshot_therapy_name=therapy.therapy_name,
            )
        )
    return allocation, bookings


# ---------------------------------------------------------------------------
# Stage A Scenario Seeders (T1, T2, T3, R1)
# ---------------------------------------------------------------------------


def seed_t1_therapist_requirements(target_date=None):
    """
    Scenario T1: Multi-therapist requirements (gender, grade, count, bathing `*` badge,
    and non-assignment of helping therapists during standard Final Schedule).
    """
    if target_date is None:
        target_date = get_safe_future_schedule_date(days_ahead=3)

    slot = ensure_slot(811, time(8, 30), "08:30 AM")
    room = ensure_room("TR-1", floor="G")

    grade_senior = ensure_grade("Senior Therapist", 2)
    grade_junior = ensure_grade("Junior Therapist", 3)

    th_male_senior_bath, _ = ensure_therapist(
        code="TH_T1_MS_BATH",
        emp_code="EMP_T1_01",
        name="Arjun Senior Bath",
        gender="Male",
        grade=grade_senior,
        is_bathing=True,
        is_helping=False,
    )
    th_male_junior, _ = ensure_therapist(
        code="TH_T1_MJ_REG",
        emp_code="EMP_T1_02",
        name="Bala Junior Reg",
        gender="Male",
        grade=grade_junior,
        is_bathing=False,
        is_helping=False,
    )
    th_female_senior_bath, _ = ensure_therapist(
        code="TH_T1_FS_BATH",
        emp_code="EMP_T1_03",
        name="Chitra Female Senior",
        gender="Female",
        grade=grade_senior,
        is_bathing=True,
        is_helping=False,
    )
    th_male_helping, _ = ensure_therapist(
        code="TH_T1_MH_HELP",
        emp_code="EMP_T1_04",
        name="Deepak Helping Backup",
        gender="Male",
        grade=grade_senior,
        is_bathing=True,
        is_helping=True,
    )

    therapy = ensure_therapy(
        code="THEB_E2E_T1",
        name="E2E Two-Therapist Bathing Therapy",
        bathing_required="Yes",
        no_of_senior=1,
        no_of_junior=1,
        total_therapists=2,
    )
    patient = ensure_patient(
        reg_no="890101",
        name="E2E T1 Male Patient",
        sex="Male",
        room_no="DS-1",
    )
    allocation, [booking] = create_draft_allocation_with_bookings(
        patient=patient,
        therapy=therapy,
        slot=slot,
        dates=[target_date],
    )

    return {
        "target_date": target_date,
        "slot": slot,
        "room": room,
        "therapy": therapy,
        "patient": patient,
        "allocation": allocation,
        "booking": booking,
        "th_male_senior_bath": th_male_senior_bath,
        "th_male_junior": th_male_junior,
        "th_female_senior_bath": th_female_senior_bath,
        "th_male_helping": th_male_helping,
    }


def seed_t2_availability_leave_shift_and_daily_cap(target_date=None):
    """
    Scenario T2: Therapist availability restrictions (weekly off, emergency leave,
    shift-slot restriction, and 6-session daily hard cap).

    Two concurrent draft patients request `08:30` with 2 rooms (`TR-1`, `TR-2`) so rooms
    are never a bottleneck. Only 1 of 5 Male Senior therapists (`th_eligible`) is actually
    eligible at `08:30`:
      - `th_wk_off`: blocked by `TherapistLeaveMaster` on `target_date.weekday()`
      - `th_em_leave`: blocked by `EmergencyLeave` covering `target_date`
      - `th_off_shift`: mapped exclusively to Afternoon Shift (`14:30`)
      - `th_at_cap`: Morning Shift, free at `08:30`, but already holds 6 `BOOKED`
        `TherapistBooking` rows on `target_date` across 6 unrelated slots for an unrelated
        filler patient (`899901`) — hitting the hard daily cap of 6
      - `th_eligible`: Morning Shift, active, no leave, 0 bookings

    Resulting proof:
      - Exactly 1 target patient is scheduled with `th_eligible`
      - The 2nd target patient FAILS with `insufficient_therapists_available` (proving
        every single one of the 4 restricted therapists was rejected)
    """
    if target_date is None:
        target_date = get_safe_future_schedule_date(days_ahead=3)

    # Seed standard availability page fallback slots (`09:00`, `10:00`, `14:00`, `15:00`)
    # so `/sheduling/therapist-availability/` auto-summary fetches return HTTP 200.
    std_slots = ensure_standard_availability_slots()
    slot_0830 = ensure_slot(821, time(8, 30), "08:30 AM")
    slot_1130 = ensure_slot(822, time(11, 30), "11:30 AM")
    slot_1430 = ensure_slot(823, time(14, 30), "02:30 PM")
    slot_1600 = ensure_slot(824, time(16, 0), "04:00 PM")

    cap_slots = [
        std_slots["09:00"],
        std_slots["10:00"],
        slot_1130,
        std_slots["14:00"],
        std_slots["15:00"],
        slot_1600,
    ]

    room_1 = ensure_room("TR-1", floor="G")
    room_2 = ensure_room("TR-2", floor="G")

    grade_senior = ensure_grade("Senior Therapist", 2)

    th_eligible, _ = ensure_therapist(
        code="TH_T2_ELIG",
        emp_code="EMP_T2_ELIG",
        name="E2E Eligible Morning",
        gender="Male",
        grade=grade_senior,
        is_bathing=True,
    )
    th_wk_off, _ = ensure_therapist(
        code="TH_T2_WKOFF",
        emp_code="EMP_T2_WKOFF",
        name="E2E WeeklyOff Blocked",
        gender="Male",
        grade=grade_senior,
        is_bathing=True,
    )
    th_em_leave, _ = ensure_therapist(
        code="TH_T2_EMLV",
        emp_code="EMP_T2_EMLV",
        name="E2E EmergencyLeave Blocked",
        gender="Male",
        grade=grade_senior,
        is_bathing=True,
    )
    th_off_shift, _ = ensure_therapist(
        code="TH_T2_SHIFT",
        emp_code="EMP_T2_SHIFT",
        name="E2E AfternoonOnly Shift",
        gender="Male",
        grade=grade_senior,
        is_bathing=True,
    )
    th_at_cap, _ = ensure_therapist(
        code="TH_T2_CAP6",
        emp_code="EMP_T2_CAP6",
        name="E2E DailyCap SixSessions",
        gender="Male",
        grade=grade_senior,
        is_bathing=True,
    )

    # Shift configuration: Morning Shift covers 08:30 (+ cap slots); Afternoon Shift covers 14:30 only
    morning_shift, _ = ShiftMaster.objects.get_or_create(
        shift_name="E2E Morning Shift",
        defaults={"is_active": True},
    )
    afternoon_shift, _ = ShiftMaster.objects.get_or_create(
        shift_name="E2E Afternoon Shift",
        defaults={"is_active": True},
    )
    for m_slot in [slot_0830, *cap_slots]:
        ShiftSlotMapping.objects.get_or_create(
            shift=morning_shift,
            slot=m_slot,
            defaults={"is_active": True},
        )
    ShiftSlotMapping.objects.get_or_create(
        shift=afternoon_shift,
        slot=slot_1430,
        defaults={"is_active": True},
    )

    for th in [th_eligible, th_wk_off, th_em_leave, th_at_cap]:
        TherapistShiftMapping.objects.get_or_create(
            therapist=th,
            shift=morning_shift,
            defaults={"is_active": True},
        )
    TherapistShiftMapping.objects.get_or_create(
        therapist=th_off_shift,
        shift=afternoon_shift,
        defaults={"is_active": True},
    )

    # Leave records
    TherapistLeaveMaster.objects.create(
        therapist=th_wk_off,
        leave_day=target_date.weekday(),
        is_active=True,
    )
    EmergencyLeave.objects.create(
        leave_id="E2E_T2_EM_LEAVE_01",
        employee_code=th_em_leave.employee_code,
        therapist=th_em_leave,
        from_date=target_date,
        to_date=target_date,
    )

    therapy = ensure_therapy(
        code="THEB_E2E_T2",
        name="E2E T2 Standard Therapy",
        bathing_required="No",
        no_of_senior=1,
        total_therapists=1,
    )

    # Pre-seed 6 BOOKED TherapistBooking rows for `th_at_cap` on an UNRELATED filler patient
    # (no draft Booking rows on `target_date`, so Final Schedule never counts or processes it).
    filler_patient = ensure_patient(
        reg_no="899901",
        name="E2E Unrelated Cap Filler",
        sex="Male",
        room_no="DS-6",
    )
    filler_alloc = TherapyAllocation.objects.create(
        patient=filler_patient,
        therapy_code=therapy.therapy_code,
        therapy_name=therapy.therapy_name,
        timeslot=cap_slots[0],
        room=None,
        from_date=target_date,
        to_date=target_date,
        days=1,
        status="scheduled",
    )
    for c_slot in cap_slots:
        TherapistBooking.objects.create(
            therapist=th_at_cap,
            date=target_date,
            time_slot=c_slot,
            therapy_name=therapy.therapy_name,
            patient_id=filler_patient.id,
            status="BOOKED",
            visit=filler_alloc,
            therapy=therapy,
        )

    # Target patients competing at 08:30 (2 rooms free, only 1 eligible therapist)
    patient_a = ensure_patient(reg_no="890201", name="E2E T2 Patient Alpha", sex="Male", room_no="DS-1")
    patient_b = ensure_patient(reg_no="890202", name="E2E T2 Patient Beta", sex="Male", room_no="DS-2")

    alloc_a, [booking_a] = create_draft_allocation_with_bookings(
        patient=patient_a,
        therapy=therapy,
        slot=slot_0830,
        dates=[target_date],
    )
    alloc_b, [booking_b] = create_draft_allocation_with_bookings(
        patient=patient_b,
        therapy=therapy,
        slot=slot_0830,
        dates=[target_date],
    )

    return {
        "target_date": target_date,
        "slot_0830": slot_0830,
        "room_1": room_1,
        "room_2": room_2,
        "therapy": therapy,
        "th_eligible": th_eligible,
        "th_wk_off": th_wk_off,
        "th_em_leave": th_em_leave,
        "th_off_shift": th_off_shift,
        "th_at_cap": th_at_cap,
        "filler_patient": filler_patient,
        "patient_a": patient_a,
        "patient_b": patient_b,
        "alloc_a": alloc_a,
        "alloc_b": alloc_b,
        "booking_a": booking_a,
        "booking_b": booking_b,
    }


def seed_t3_continuity_across_two_days(day1=None):
    """
    Scenario T3: Same-therapist continuity across consecutive days + Continuity Matrix tab.
    Two idle Male Senior therapists exist so Day 2 assignment proves continuity priority
    rather than single-therapist coincidence.
    """
    if day1 is None:
        day1 = get_safe_future_schedule_date(days_ahead=3)
    day2 = day1 + timedelta(days=1)

    slot = ensure_slot(831, time(8, 30), "08:30 AM")
    room = ensure_room("TR-1", floor="G")
    grade_senior = ensure_grade("Senior Therapist", 2)

    th_1, _ = ensure_therapist(
        code="TH_T3_CONT_1",
        emp_code="EMP_T3_01",
        name="E2E Continuity Therapist One",
        gender="Male",
        grade=grade_senior,
        is_bathing=True,
    )
    th_2, _ = ensure_therapist(
        code="TH_T3_CONT_2",
        emp_code="EMP_T3_02",
        name="E2E Continuity Therapist Two",
        gender="Male",
        grade=grade_senior,
        is_bathing=True,
    )

    therapy = ensure_therapy(
        code="THEB_E2E_T3",
        name="E2E Continuity Abhyangam",
        bathing_required="No",
        no_of_senior=1,
        total_therapists=1,
    )
    patient = ensure_patient(
        reg_no="890301",
        name="E2E Continuity Patient",
        sex="Male",
        room_no="DS-1",
    )
    allocation, [booking_d1, booking_d2] = create_draft_allocation_with_bookings(
        patient=patient,
        therapy=therapy,
        slot=slot,
        dates=[day1, day2],
    )

    return {
        "day1": day1,
        "day2": day2,
        "slot": slot,
        "room": room,
        "therapy": therapy,
        "patient": patient,
        "allocation": allocation,
        "booking_d1": booking_d1,
        "booking_d2": booking_d2,
        "therapists": [th_1, th_2],
    }


def seed_r1_room_occupancy_and_exhaustion(target_date=None):
    """
    Scenario R1: Room allocation, occupancy protection (distinct rooms, zero double-booking),
    staying-room restriction (DS-1..DS-3 -> TR-1/TR-2 only; TR-15 stays unused), and exhaustion
    failure for the 3rd concurrent patient.
    """
    if target_date is None:
        target_date = get_safe_future_schedule_date(days_ahead=3)

    slot = ensure_slot(841, time(8, 30), "08:30 AM")
    room_tr1 = ensure_room("TR-1", floor="G")
    room_tr2 = ensure_room("TR-2", floor="G")
    # Ineligible room for DS-1..DS-6 (maps only to NR-28..NR-33) — verifies room-mapping restriction
    room_tr15 = ensure_room("TR-15", floor="1")

    grade_senior = ensure_grade("Senior Therapist", 2)
    therapists = []
    for idx in range(1, 4):
        th, _ = ensure_therapist(
            code=f"TH_R1_M{idx}",
            emp_code=f"EMP_R1_0{idx}",
            name=f"E2E R1 Therapist {idx}",
            gender="Male",
            grade=grade_senior,
            is_bathing=True,
        )
        therapists.append(th)

    therapy = ensure_therapy(
        code="THEB_E2E_R1",
        name="E2E Room Contention Therapy",
        bathing_required="No",
        no_of_senior=1,
        total_therapists=1,
    )

    patients = []
    allocations = []
    bookings = []
    for idx, label in enumerate(["Alpha", "Beta", "Gamma"], start=1):
        pat = ensure_patient(
            reg_no=f"89040{idx}",
            name=f"E2E R1 Patient {label}",
            sex="Male",
            room_no=f"DS-{idx}",
        )
        alloc, [bk] = create_draft_allocation_with_bookings(
            patient=pat,
            therapy=therapy,
            slot=slot,
            dates=[target_date],
        )
        patients.append(pat)
        allocations.append(alloc)
        bookings.append(bk)

    return {
        "target_date": target_date,
        "slot": slot,
        "room_tr1": room_tr1,
        "room_tr2": room_tr2,
        "room_tr15": room_tr15,
        "therapists": therapists,
        "therapy": therapy,
        "patients": patients,
        "allocations": allocations,
        "bookings": bookings,
    }


# ---------------------------------------------------------------------------
# Stage B Scenario Seeders (T4, R2, R3, R4)
# ---------------------------------------------------------------------------


def seed_t4_therapist_shortage_and_helping_recovery(target_date=None):
    """
    Scenario T4: Failed therapist allocation + Single Reschedule Modal recovery.
    - Primary Male Senior therapist (`th_primary`) is already BOOKED at `08:30` for an
      unrelated active booking in `TR-2` (free at `10:00`), leaving `TR-1` free at `08:30`.
    - Helping Male Senior therapist (`th_helping`, `is_helping_therapist=True`) is free at `08:30`
      and is NOT eligible during normal Final Schedule, so target patient fails with
      `insufficient_therapists_available`.
    - Opening Single Reschedule Modal enables Option A (`#choice_helping` in `08:30`) AND
      lists `10:00 AM` as an alternate slot.
    """
    if target_date is None:
        target_date = get_safe_future_schedule_date(days_ahead=3)

    slot_0830 = ensure_slot(851, time(8, 30), "08:30 AM")
    slot_1000 = ensure_slot(852, time(10, 0), "10:00 AM")
    room_tr1 = ensure_room("TR-1", floor="G")
    room_tr2 = ensure_room("TR-2", floor="G")

    grade_senior = ensure_grade("Senior Therapist", 2)
    th_primary, pt_primary = ensure_therapist(
        code="TH_T4_PRIM",
        emp_code="EMP_T4_01",
        name="E2E Primary BusyAt0830",
        gender="Male",
        grade=grade_senior,
        is_bathing=True,
        is_helping=False,
    )
    th_helping, pt_helping = ensure_therapist(
        code="TH_T4_HELP",
        emp_code="EMP_T4_02",
        name="E2E Helping BackupSenior",
        gender="Male",
        grade=grade_senior,
        is_bathing=True,
        is_helping=True,
    )

    therapy = ensure_therapy(
        code="THEB_E2E_T4",
        name="E2E Shortage Recovery Therapy",
        bathing_required="No",
        no_of_senior=1,
        total_therapists=1,
    )

    # Active scheduled booking occupying `th_primary` + `TR-2` at 08:30 (unrelated patient)
    busy_patient = ensure_patient(reg_no="899501", name="E2E T4 Existing Busy Patient", sex="Male", room_no="DS-2")
    busy_alloc = TherapyAllocation.objects.create(
        patient=busy_patient,
        therapy_code=therapy.therapy_code,
        therapy_name=therapy.therapy_name,
        timeslot=slot_0830,
        room=room_tr2,
        from_date=target_date,
        to_date=target_date,
        days=1,
        status="scheduled",
    )
    busy_booking = Booking.objects.create(
        allocation=busy_alloc,
        date=target_date,
        timeslot=slot_0830,
        room=room_tr2,
        status="scheduled",
        snapshot_therapy_name=therapy.therapy_name,
    )
    RoomBooking.objects.create(
        room=room_tr2,
        date=target_date,
        time_slot=slot_0830,
        therapy_name=therapy.therapy_name,
        patient_id=busy_patient.id,
        status="BOOKED",
        visit=busy_booking,
        therapy=busy_alloc,
    )
    TherapistBooking.objects.create(
        therapist=th_primary,
        date=target_date,
        time_slot=slot_0830,
        therapy_name=therapy.therapy_name,
        patient_id=busy_patient.id,
        status="BOOKED",
        visit=busy_alloc,
        therapy=therapy,
    )
    BookingAssignment.objects.create(
        booking=busy_booking,
        therapist=pt_primary,
        status="assigned",
    )

    # Target draft patient requesting 08:30 (TR-1 free, primary therapist busy, helping free)
    target_patient = ensure_patient(reg_no="890501", name="E2E T4 Shortage Patient", sex="Male", room_no="DS-1")
    target_alloc, [target_booking] = create_draft_allocation_with_bookings(
        patient=target_patient,
        therapy=therapy,
        slot=slot_0830,
        dates=[target_date],
    )

    return {
        "target_date": target_date,
        "slot_0830": slot_0830,
        "slot_1000": slot_1000,
        "room_tr1": room_tr1,
        "room_tr2": room_tr2,
        "th_primary": th_primary,
        "th_helping": th_helping,
        "pt_helping": pt_helping,
        "therapy": therapy,
        "patient": target_patient,
        "allocation": target_alloc,
        "booking": target_booking,
    }


def seed_r2_room_cancellation_and_reuse(target_date=None):
    """
    Scenario R2: Single room `TR-1` contested by 2 patients at `08:30` (2 therapists available).
    Patient 1 gets `TR-1`, Patient 2 fails with `no_room_available`. After valid cancellation
    of Patient 1 via `POST /sheduling/therapy-entry/?action=cancel_therapy`, `TR-1` becomes
    available and Patient 2 is rescheduled into `TR-1` at `08:30` via `#singleRescheduleModal`.
    """
    if target_date is None:
        target_date = get_safe_future_schedule_date(days_ahead=3)

    slot_0830 = ensure_slot(861, time(8, 30), "08:30 AM")
    room_tr1 = ensure_room("TR-1", floor="G")
    grade_senior = ensure_grade("Senior Therapist", 2)

    th_1, _ = ensure_therapist(
        code="TH_R2_M1",
        emp_code="EMP_R2_01",
        name="E2E R2 Therapist One",
        gender="Male",
        grade=grade_senior,
        is_bathing=True,
    )
    th_2, _ = ensure_therapist(
        code="TH_R2_M2",
        emp_code="EMP_R2_02",
        name="E2E R2 Therapist Two",
        gender="Male",
        grade=grade_senior,
        is_bathing=True,
    )

    therapy = ensure_therapy(
        code="THEB_E2E_R2",
        name="E2E Cancellation Reuse Therapy",
        bathing_required="No",
        no_of_senior=1,
        total_therapists=1,
    )

    pat_a = ensure_patient(reg_no="890601", name="E2E R2 Patient First", sex="Male", room_no="DS-1")
    pat_b = ensure_patient(reg_no="890602", name="E2E R2 Patient Waiting", sex="Male", room_no="DS-2")

    alloc_a, [bk_a] = create_draft_allocation_with_bookings(
        patient=pat_a,
        therapy=therapy,
        slot=slot_0830,
        dates=[target_date],
    )
    alloc_b, [bk_b] = create_draft_allocation_with_bookings(
        patient=pat_b,
        therapy=therapy,
        slot=slot_0830,
        dates=[target_date],
    )

    return {
        "target_date": target_date,
        "slot_0830": slot_0830,
        "room_tr1": room_tr1,
        "therapists": [th_1, th_2],
        "therapy": therapy,
        "patients": [pat_a, pat_b],
        "allocations": [alloc_a, alloc_b],
        "bookings": [bk_a, bk_b],
    }


def seed_r3_wheelchair_room_restriction(target_date=None):
    """
    Scenario R3: Wheelchair room accessibility restriction & exhaustion failure.
    - `TR-1` is non-accessible (`is_wheelchair_accessible=False`).
    - `TR-2` is wheelchair-accessible (`is_wheelchair_accessible=True`).
    - 2 concurrent wheelchair IP patients (`DS-1`, `DS-2`) request `08:30`:
      Patient 1 skips free `TR-1` and gets `TR-2`; Patient 2 fails with
      `no_room_available: No wheelchair accessible treatment room available`.
    """
    if target_date is None:
        target_date = get_safe_future_schedule_date(days_ahead=3)

    slot_0830 = ensure_slot(871, time(8, 30), "08:30 AM")
    room_non_wc = ensure_room("TR-1", floor="G", is_wheelchair_accessible=False)
    room_wc = ensure_room("TR-2", floor="G", is_wheelchair_accessible=True)

    grade_senior = ensure_grade("Senior Therapist", 2)
    th_1, _ = ensure_therapist(
        code="TH_R3_M1",
        emp_code="EMP_R3_01",
        name="E2E R3 Therapist One",
        gender="Male",
        grade=grade_senior,
        is_bathing=True,
    )
    th_2, _ = ensure_therapist(
        code="TH_R3_M2",
        emp_code="EMP_R3_02",
        name="E2E R3 Therapist Two",
        gender="Male",
        grade=grade_senior,
        is_bathing=True,
    )

    therapy = ensure_therapy(
        code="THEB_E2E_R3",
        name="E2E Wheelchair Standard Therapy",
        bathing_required="No",
        no_of_senior=1,
        total_therapists=1,
    )

    pat_1 = ensure_patient(
        reg_no="890701",
        name="E2E Wheelchair Patient One",
        sex="Male",
        room_no="DS-1",
        is_wheelchair=True,
    )
    pat_2 = ensure_patient(
        reg_no="890702",
        name="E2E Wheelchair Patient Two",
        sex="Male",
        room_no="DS-2",
        is_wheelchair=True,
    )

    alloc_1, [bk_1] = create_draft_allocation_with_bookings(
        patient=pat_1,
        therapy=therapy,
        slot=slot_0830,
        dates=[target_date],
        is_wheelchair=True,
    )
    alloc_2, [bk_2] = create_draft_allocation_with_bookings(
        patient=pat_2,
        therapy=therapy,
        slot=slot_0830,
        dates=[target_date],
        is_wheelchair=True,
    )

    return {
        "target_date": target_date,
        "slot_0830": slot_0830,
        "room_non_wc": room_non_wc,
        "room_wc": room_wc,
        "therapists": [th_1, th_2],
        "therapy": therapy,
        "patients": [pat_1, pat_2],
        "bookings": [bk_1, bk_2],
    }


def seed_r4_dhara_strict_room_preservation(day1=None):
    """
    Scenario R4: Strict Dhara & Pizhichil room preservation across 3 consecutive days.
    - Day 1 (`D1`): Patient DP receives `TR-1` (both `TR-1` and `TR-2` are active for `DS-1`).
    - Day 2 (`D2`): Patient DP preserves `TR-1`.
    - Day 3 (`D3`): `TR-1` is genuinely occupied by another active scheduled booking
      (`Booking` + `RoomBooking` + `TherapistBooking` + `BookingAssignment`) while `TR-2`
      and a therapist remain free. Patient DP must NOT switch to `TR-2` and must fail with
      original room unavailability (`previous_room_unavailable` referencing `TR-1`).
    """
    if day1 is None:
        day1 = get_safe_future_schedule_date(days_ahead=3)
    day2 = day1 + timedelta(days=1)
    day3 = day1 + timedelta(days=2)

    slot_0830 = ensure_slot(881, time(8, 30), "08:30 AM")
    room_tr1 = ensure_room("TR-1", floor="G")
    room_tr2 = ensure_room("TR-2", floor="G")

    grade_senior = ensure_grade("Senior Therapist", 2)
    th_1, pt_1 = ensure_therapist(
        code="TH_R4_M1",
        emp_code="EMP_R4_01",
        name="E2E R4 Therapist One",
        gender="Male",
        grade=grade_senior,
        is_bathing=True,
    )
    th_2, pt_2 = ensure_therapist(
        code="TH_R4_M2",
        emp_code="EMP_R4_02",
        name="E2E R4 Therapist Two",
        gender="Male",
        grade=grade_senior,
        is_bathing=True,
    )

    dhara_therapy = ensure_therapy(
        code="THEB_E2E_R4_DP",
        name="E2E Dhara Strict Room Therapy",
        bathing_required="No",
        no_of_senior=1,
        total_therapists=1,
        is_dhara_pizhichil=True,
    )
    regular_therapy = ensure_therapy(
        code="THEB_E2E_R4_REG",
        name="E2E Regular Occupant Therapy",
        bathing_required="No",
        no_of_senior=1,
        total_therapists=1,
        is_dhara_pizhichil=False,
    )

    patient_dp = ensure_patient(
        reg_no="890801",
        name="E2E Dhara Continuity Patient",
        sex="Male",
        room_no="DS-1",
    )
    alloc_dp, [bk_d1, bk_d2, bk_d3] = create_draft_allocation_with_bookings(
        patient=patient_dp,
        therapy=dhara_therapy,
        slot=slot_0830,
        dates=[day1, day2, day3],
    )

    # Genuine active scheduled booking occupying TR-1 on Day 3 (uses th_2, leaving th_1 & TR-2 free)
    blocker_patient = ensure_patient(
        reg_no="890899",
        name="E2E Day3 Room Blocker",
        sex="Male",
        room_no="DS-1",
    )
    blocker_alloc = TherapyAllocation.objects.create(
        patient=blocker_patient,
        therapy_code=regular_therapy.therapy_code,
        therapy_name=regular_therapy.therapy_name,
        timeslot=slot_0830,
        room=room_tr1,
        from_date=day3,
        to_date=day3,
        days=1,
        status="scheduled",
    )
    blocker_booking = Booking.objects.create(
        allocation=blocker_alloc,
        date=day3,
        timeslot=slot_0830,
        room=room_tr1,
        status="scheduled",
        snapshot_therapy_name=regular_therapy.therapy_name,
    )
    RoomBooking.objects.create(
        room=room_tr1,
        date=day3,
        time_slot=slot_0830,
        therapy_name=regular_therapy.therapy_name,
        patient_id=blocker_patient.id,
        status="BOOKED",
        visit=blocker_booking,
        therapy=blocker_alloc,
    )
    TherapistBooking.objects.create(
        therapist=th_2,
        date=day3,
        time_slot=slot_0830,
        therapy_name=regular_therapy.therapy_name,
        patient_id=blocker_patient.id,
        status="BOOKED",
        visit=blocker_alloc,
        therapy=regular_therapy,
    )
    BookingAssignment.objects.create(
        booking=blocker_booking,
        therapist=pt_2,
        status="assigned",
    )

    return {
        "day1": day1,
        "day2": day2,
        "day3": day3,
        "slot_0830": slot_0830,
        "room_tr1": room_tr1,
        "room_tr2": room_tr2,
        "therapists": [th_1, th_2],
        "dhara_therapy": dhara_therapy,
        "patient_dp": patient_dp,
        "alloc_dp": alloc_dp,
        "bk_d1": bk_d1,
        "bk_d2": bk_d2,
        "bk_d3": bk_d3,
        "blocker_patient": blocker_patient,
        "blocker_booking": blocker_booking,
    }
