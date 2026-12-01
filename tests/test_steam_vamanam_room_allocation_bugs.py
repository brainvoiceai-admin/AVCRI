"""
BUG-10 Regression Test Suite: Steam and Vamanam Room Allocation (Option A).

Covers:
1. SD1-T89: Cancelled Steam treatment room (including stale room / stale RoomBooking
   on cancelled Booking) is freed and reused by another Steam patient.
2. Steam conflict recovery does NOT fall through into generic allocation or falsely fail.
3. Steam never borrows non-Steam rooms (e.g. '19', 'TR-10') when all Steam rooms are busy.
4. SCH_REQ_059(b): Cancelled/resumed Vamanam and conflict recovery never assign '19'
   (and invalid pre-populated booking.room='19' is rejected).
5. SCH_REQ_059(c): 2 Vamanam + 1 Steam at 06:30 AM never assign 'TR-10' to Vamanam;
   4th Vamanam fails rather than borrowing non-Vamanam rooms.
6. Conflict recovery preserves is_active=True, is_steam_room/is_vamanam_room,
   active RoomBooking occupancy, and is_wheelchair_accessible.
7. Stale room references on genuinely inactive (cancelled/failed) bookings are cleared
   only for the exact conflicting (room, date, timeslot), while active scheduled/BOOKED
   bookings (including uncancelled dates of a partially-cancelled allocation) are NEVER
   overwritten or cleared.
8. Dhara & Pizhichil strict room continuity and regular therapy fallback remain intact.
"""

from datetime import date, time, timedelta
from unittest.mock import patch

from django.test import TestCase

import final_allocation
from Patient.models import RoomBooking, RoomName, TherapistBooking, TreatmentRoom
from Sheduling.models import Booking, PatientSnapshot, TherapyAllocation
from allocation_engine.scheduling import bulk_allocator, visit_allocator
from masters.models import SlotMaster, TherapistGrade, TherapistMaster, TherapyMaster

TEST_DATE = date(2099, 11, 20)


def _mk_room(
    room_no,
    *,
    floor="1",
    is_active=True,
    wc=False,
    steam=False,
    vamanam=False,
    vamanam_type="primary",
):
    rn, _ = RoomName.objects.get_or_create(name=f"Room {room_no}", defaults={"is_active": True})
    room, _ = TreatmentRoom.objects.get_or_create(
        room_no=room_no,
        defaults={
            "room_name": rn,
            "floor": floor,
            "is_active": is_active,
            "is_wheelchair_accessible": wc,
            "is_steam_room": steam,
            "is_vamanam_room": vamanam,
            "vamanam_room_type": vamanam_type,
        },
    )
    room.floor = floor
    room.is_active = is_active
    room.is_wheelchair_accessible = wc
    room.is_steam_room = steam
    room.is_vamanam_room = vamanam
    room.vamanam_room_type = vamanam_type
    room.save()
    return room


class SteamAndVamanamRoomAllocationBugTests(TestCase):
    def setUp(self):
        # Ensure clean room state so alphabetical ordering ('19', 'TR-1', 'TR-10', ...) is deterministic
        TreatmentRoom.objects.filter(is_steam_room=True).update(is_steam_room=False)
        TreatmentRoom.objects.filter(is_vamanam_room=True).update(is_vamanam_room=False)

        self.slot_0630, _ = SlotMaster.objects.get_or_create(
            slot_number=301,
            defaults={"slot_time": time(6, 30), "is_active": True, "is_vamanam_slot": True},
        )
        self.slot_0630.slot_time = time(6, 30)
        self.slot_0630.is_active = True
        self.slot_0630.is_vamanam_slot = True
        self.slot_0630.save(update_fields=["slot_time", "is_active", "is_vamanam_slot"])

        self.slot_1000, _ = SlotMaster.objects.get_or_create(
            slot_number=302,
            defaults={"slot_time": time(10, 0), "is_active": True, "is_vamanam_slot": False},
        )
        self.slot_1000.slot_time = time(10, 0)
        self.slot_1000.is_active = True
        self.slot_1000.is_vamanam_slot = False
        self.slot_1000.save(update_fields=["slot_time", "is_active", "is_vamanam_slot"])

        # Non-Vamanam / Non-Steam rooms that sort early alphabetically ('19', 'TR-1', 'TR-10', 'TR-2')
        self.room_19 = _mk_room("19", floor="1", is_active=True, wc=False, steam=False, vamanam=False)
        self.tr1 = _mk_room("TR-1", floor="G", is_active=True, wc=False, steam=False, vamanam=False)
        self.tr2 = _mk_room("TR-2", floor="G", is_active=True, wc=True, steam=False, vamanam=False)
        self.tr10 = _mk_room("TR-10", floor="5", is_active=True, wc=False, steam=False, vamanam=False)

        # Steam & Vamanam rooms matching production QA setup (TR-11, TR-12, TR-9)
        self.tr11 = _mk_room(
            "TR-11",
            floor="5",
            is_active=True,
            wc=True,
            steam=True,
            vamanam=True,
            vamanam_type="primary",
        )
        self.tr12 = _mk_room(
            "TR-12",
            floor="5",
            is_active=True,
            wc=False,
            steam=True,
            vamanam=True,
            vamanam_type="primary",
        )
        self.tr9 = _mk_room(
            "TR-9",
            floor="5",
            is_active=True,
            wc=False,
            steam=True,
            vamanam=True,
            vamanam_type="secondary",
        )

        # Therapists (6 active Male Senior therapists so therapist availability never interferes)
        self.grade_senior, _ = TherapistGrade.objects.get_or_create(
            name="Senior Therapist",
            defaults={"display_order": 2, "is_active": True},
        )
        self.therapists = []
        for idx in range(1, 7):
            t = TherapistMaster.objects.create(
                therapist_code=f"TH_B10_M{idx}",
                therapist_name=f"BUG10 Therapist {idx}",
                therapist_gender="Male",
                therapist_grade=self.grade_senior,
                employee_code=f"EMP_B10_M{idx}",
                is_bathing_therapist=True,
                is_helping_therapist=False,
                is_active=True,
            )
            self.therapists.append(t)

        # Therapies
        self.th_steam = TherapyMaster.objects.create(
            therapy_code="THEB_B10_STEAM",
            therapy_name="BUG10 Udwarthanam & Steam",
            therapy_category="Hard",
            therapy_duration="45",
            bathing_required="No",
            treatment_room_required="Yes",
            no_of_senior_therapist=1,
            total_no_of_therapist=1,
            is_steam_therapy=True,
            is_active=True,
        )
        self.th_vamanam = TherapyMaster.objects.create(
            therapy_code="THEB_B10_VAM",
            therapy_name="BUG10 Vamanam (1 T)",
            therapy_category="Hard",
            therapy_duration="60",
            bathing_required="No",
            treatment_room_required="Yes",
            no_of_senior_therapist=1,
            total_no_of_therapist=1,
            is_vamanam=True,
            is_active=True,
        )
        self.th_dp = TherapyMaster.objects.create(
            therapy_code="THEB_B10_DP",
            therapy_name="BUG10 Dhara & Pizhichil",
            therapy_category="Hard",
            therapy_duration="60",
            bathing_required="Yes",
            treatment_room_required="Yes",
            no_of_senior_therapist=1,
            total_no_of_therapist=1,
            is_dhara_pizhichil=True,
            is_active=True,
        )
        self.th_regular = TherapyMaster.objects.create(
            therapy_code="THEB_B10_REG",
            therapy_name="BUG10 Regular Therapy",
            therapy_category="Easy",
            therapy_duration="45",
            bathing_required="No",
            treatment_room_required="Yes",
            no_of_senior_therapist=1,
            total_no_of_therapist=1,
            is_active=True,
        )

        # Patients
        self.patients = []
        for idx in range(1, 7):
            p = PatientSnapshot.objects.create(
                pat_reg_no=f"88000{idx}",
                pat_name=f"BUG10 Patient {idx}",
                pat_sex="Male",
                pat_age="40",
                pat_room_no="DS-1",
            )
            self.patients.append(p)

    def _create_alloc_booking(
        self,
        patient,
        therapy,
        slot,
        *,
        room=None,
        booking_status="draft",
        alloc_status="draft",
        booking_date=TEST_DATE,
        is_wheelchair=False,
        create_room_booking=False,
        rb_status="BOOKED",
    ):
        alloc = TherapyAllocation.objects.create(
            patient=patient,
            therapy_code=therapy.therapy_code,
            therapy_name=therapy.therapy_name,
            timeslot=slot,
            room=room,
            from_date=booking_date,
            to_date=booking_date,
            days=1,
            status=alloc_status,
            is_wheelchair=is_wheelchair,
        )
        booking = Booking.objects.create(
            allocation=alloc,
            date=booking_date,
            timeslot=slot,
            room=room,
            status=booking_status,
            is_wheelchair=is_wheelchair,
            snapshot_therapy_name=therapy.therapy_name,
        )
        if create_room_booking and room is not None:
            RoomBooking.objects.create(
                room=room,
                date=booking_date,
                time_slot=slot,
                therapy_name=therapy.therapy_name,
                patient_id=patient.id,
                visit=booking,
                therapy=alloc,
                status=rb_status,
            )
        return alloc, booking

    # ------------------------------------------------------------------
    # 1. SD1-T89 — Cancelled Steam room reused by another Steam patient
    # ------------------------------------------------------------------
    def test_sd1_t89_cancelled_steam_booking_with_stale_room_and_rb_is_reused(self):
        """
        SD1-T89: 3 Steam rooms (TR-12, TR-9, TR-11). TR-12 & TR-9 actively booked;
        TR-11 belonged to a cancelled Steam booking that still retains stale room=TR-11
        and stale RoomBooking(status='BOOKED'). A new Steam patient must reuse TR-11.
        """
        _, bk_active_1 = self._create_alloc_booking(
            self.patients[0],
            self.th_steam,
            self.slot_1000,
            room=self.tr12,
            booking_status="scheduled",
            alloc_status="allocated",
            create_room_booking=True,
        )
        _, bk_active_2 = self._create_alloc_booking(
            self.patients[1],
            self.th_steam,
            self.slot_1000,
            room=self.tr9,
            booking_status="scheduled",
            alloc_status="allocated",
            create_room_booking=True,
        )
        # Cancelled Steam booking that retained stale room=TR-11 and stale RoomBooking
        _, bk_cancelled = self._create_alloc_booking(
            self.patients[2],
            self.th_steam,
            self.slot_1000,
            room=self.tr11,
            booking_status="cancelled",
            alloc_status="cancelled",
            create_room_booking=True,
            rb_status="BOOKED",
        )

        # New Steam patient scheduled at same slot
        alloc_new, bk_new = self._create_alloc_booking(
            self.patients[3],
            self.th_steam,
            self.slot_1000,
            room=None,
            booking_status="draft",
            alloc_status="draft",
        )

        with patch.object(final_allocation, "is_patient_active", return_value=True):
            tasks = visit_allocator.expand_therapies_for_visit(
                alloc_new.id, TEST_DATE.isoformat(), create_bookings=True
            )

        self.assertEqual(len(tasks), 1)
        self.assertEqual(tasks[0]["status"], "BOOKED", f"Expected BOOKED, got {tasks[0]}")
        self.assertEqual(tasks[0]["room_no"], "TR-11")

        bk_new.refresh_from_db()
        bk_cancelled.refresh_from_db()
        bk_active_1.refresh_from_db()
        bk_active_2.refresh_from_db()

        self.assertEqual(bk_new.status, "scheduled")
        self.assertEqual(bk_new.room.room_no, "TR-11")
        # Stale room cleared ONLY on cancelled booking; active bookings untouched
        self.assertIsNone(bk_cancelled.room)
        self.assertEqual(bk_active_1.room.room_no, "TR-12")
        self.assertEqual(bk_active_2.room.room_no, "TR-9")
        self.assertTrue(
            RoomBooking.objects.filter(
                room=self.tr11, date=TEST_DATE, time_slot=self.slot_1000, visit=bk_new, status="BOOKED"
            ).exists()
        )

    # ------------------------------------------------------------------
    # 2. Steam conflict recovery must NOT fall through or falsely fail
    # ------------------------------------------------------------------
    def test_steam_conflict_recovery_does_not_fall_through_or_falsely_fail(self):
        """
        When a Steam booking starts with pre-populated booking.room=TR-12 (occupied by
        another active booking) and TR-9 is free, conflict recovery selects TR-9 and
        must NOT fall through to generic allocate_treatment_room() / fail at L2015.
        """
        _, bk_occ = self._create_alloc_booking(
            self.patients[0],
            self.th_steam,
            self.slot_1000,
            room=self.tr12,
            booking_status="scheduled",
            alloc_status="allocated",
            create_room_booking=True,
        )
        # Pre-populate conflicting room TR-12 on patient 2's draft booking (in-memory/stale)
        alloc2, bk2 = self._create_alloc_booking(
            self.patients[1],
            self.th_steam,
            self.slot_1000,
            room=None,
            booking_status="draft",
            alloc_status="draft",
        )
        # Simulate stale booking.room pointing to occupied TR-12 by swapping via a different slot
        # or mocking the Booking's room attribute in memory when fetched, OR occupying TR-12 on
        # RoomBooking + Booking after pre-populating:
        # Use active RoomBooking on TR-12 with Booking on TR-12? Wait: ux_booking_room_date_timeslot
        # prevents two Booking rows with room=TR-12 simultaneously in DB, so test the real path where
        # bk2 has room=TR-12 on a different slot or where bk_occ holds active RoomBooking(TR-12)
        # while bk2 has room=TR-12 in DB!
        bk_occ.room = None
        bk_occ.save(update_fields=["room"])
        bk2.room = self.tr12
        bk2.save(update_fields=["room"])

        # Now TR-12 has active RoomBooking (for patient 0) AND bk2 has pre-populated room=TR-12;
        # conflict recovery must switch bk2 to TR-9 without falling through!
        with patch.object(final_allocation, "is_patient_active", return_value=True):
            tasks = visit_allocator.expand_therapies_for_visit(
                alloc2.id, TEST_DATE.isoformat(), create_bookings=True
            )

        self.assertEqual(len(tasks), 1)
        self.assertEqual(tasks[0]["status"], "BOOKED", f"Expected BOOKED, got {tasks[0]}")
        self.assertEqual(tasks[0]["room_no"], "TR-9")
        bk2.refresh_from_db()
        self.assertEqual(bk2.room.room_no, "TR-9")
        self.assertTrue(bk2.room.is_steam_room)

    def test_steam_conflict_all_steam_rooms_occupied_never_borrows_regular_rooms(self):
        """
        When all Steam rooms (TR-12, TR-9, TR-11) are actively booked, a 4th Steam booking
        must FAIL with no_room_available and never borrow '19', 'TR-1', or 'TR-10'.
        """
        for idx, room in enumerate([self.tr12, self.tr9, self.tr11]):
            self._create_alloc_booking(
                self.patients[idx],
                self.th_steam,
                self.slot_1000,
                room=room,
                booking_status="scheduled",
                alloc_status="allocated",
                create_room_booking=True,
            )

        alloc4, bk4 = self._create_alloc_booking(
            self.patients[3],
            self.th_steam,
            self.slot_1000,
            room=None,
            booking_status="draft",
            alloc_status="draft",
        )

        with patch.object(final_allocation, "is_patient_active", return_value=True):
            tasks = visit_allocator.expand_therapies_for_visit(
                alloc4.id, TEST_DATE.isoformat(), create_bookings=True
            )

        self.assertEqual(len(tasks), 1)
        self.assertEqual(tasks[0]["status"], "FAILED")
        self.assertIn("no_room_available", tasks[0]["reason"])
        bk4.refresh_from_db()
        self.assertIsNone(bk4.room)

    # ------------------------------------------------------------------
    # 3. SCH_REQ_059(b) — Vamanam resume / conflict never assigns '19'
    # ------------------------------------------------------------------
    def test_sch_req_059b_vamanam_partial_cancel_conflict_never_assigns_room_19(self):
        """
        SCH_REQ_059(b): Patient 1 has a partially-cancelled Vamanam allocation
        (allocation.status='cancelled' from cancelling another date) whose Booking
        on TEST_DATE is still status='scheduled' in TR-11. When Patient 2's Vamanam
        runs, room_allocator returns TR-11, visit_allocator detects the active Booking
        conflict in TR-11, and MUST assign TR-12 (primary Vamanam) — NEVER room '19',
        and NEVER clear Patient 1's active Booking in TR-11.
        """
        _, bk_p1_active = self._create_alloc_booking(
            self.patients[0],
            self.th_vamanam,
            self.slot_0630,
            room=self.tr11,
            booking_status="scheduled",
            alloc_status="cancelled",  # Partially cancelled on another date
            create_room_booking=True,
            rb_status="BOOKED",
        )

        alloc_p2, bk_p2 = self._create_alloc_booking(
            self.patients[1],
            self.th_vamanam,
            self.slot_0630,
            room=None,
            booking_status="draft",
            alloc_status="draft",
        )

        with patch.object(final_allocation, "is_patient_active", return_value=True):
            tasks = visit_allocator.expand_therapies_for_visit(
                alloc_p2.id, TEST_DATE.isoformat(), create_bookings=True
            )

        self.assertEqual(len(tasks), 1)
        self.assertEqual(tasks[0]["status"], "BOOKED", f"Expected BOOKED, got {tasks[0]}")
        self.assertEqual(tasks[0]["room_no"], "TR-12")
        self.assertNotEqual(tasks[0]["room_no"], "19")

        bk_p2.refresh_from_db()
        bk_p1_active.refresh_from_db()
        self.assertEqual(bk_p2.room.room_no, "TR-12")
        self.assertTrue(bk_p2.room.is_vamanam_room)
        # Critical safeguard: Patient 1's active scheduled booking must remain untouched
        self.assertEqual(bk_p1_active.room.room_no, "TR-11")
        self.assertEqual(bk_p1_active.status, "scheduled")

    def test_sch_req_059b_vamanam_invalid_prepopulated_room_19_is_rejected(self):
        """
        Pre-populated invalid booking.room='19' on a draft Vamanam booking must be
        discarded during validation so Vamanam receives a valid Vamanam room (TR-11).
        """
        alloc, bk = self._create_alloc_booking(
            self.patients[0],
            self.th_vamanam,
            self.slot_0630,
            room=self.room_19,
            booking_status="draft",
            alloc_status="draft",
        )

        with patch.object(final_allocation, "is_patient_active", return_value=True):
            tasks = visit_allocator.expand_therapies_for_visit(
                alloc.id, TEST_DATE.isoformat(), create_bookings=True
            )

        self.assertEqual(len(tasks), 1)
        self.assertEqual(tasks[0]["status"], "BOOKED", f"Expected BOOKED, got {tasks[0]}")
        self.assertEqual(tasks[0]["room_no"], "TR-11")
        bk.refresh_from_db()
        self.assertEqual(bk.room.room_no, "TR-11")
        self.assertTrue(bk.room.is_vamanam_room)

    # ------------------------------------------------------------------
    # 4. SCH_REQ_059(c) — 2 Vamanam + 1 Steam never assigns 'TR-10'
    # ------------------------------------------------------------------
    def test_sch_req_059c_two_vamanam_and_one_steam_never_assigns_tr10(self):
        """
        SCH_REQ_059(c): With '19' and 'TR-1' occupied and 'TR-10' free (non-Vamanam),
        2 Vamanam + 1 Steam at 06:30 AM must all receive valid Vamanam/Steam rooms
        (never 'TR-10'), and a 4th Vamanam must fail cleanly rather than borrow 'TR-10'.
        """
        # Occupy '19' and 'TR-1' so 'TR-10' would be the first free room in TreatmentRoom.objects.all()
        self._create_alloc_booking(
            self.patients[4],
            self.th_regular,
            self.slot_0630,
            room=self.room_19,
            booking_status="scheduled",
            alloc_status="allocated",
            create_room_booking=True,
        )
        self._create_alloc_booking(
            self.patients[5],
            self.th_regular,
            self.slot_0630,
            room=self.tr1,
            booking_status="scheduled",
            alloc_status="allocated",
            create_room_booking=True,
        )

        # 1st Vamanam (partially-cancelled allocation with active scheduled booking in TR-11)
        self._create_alloc_booking(
            self.patients[0],
            self.th_vamanam,
            self.slot_0630,
            room=self.tr11,
            booking_status="scheduled",
            alloc_status="cancelled",
            create_room_booking=True,
        )
        # Steam actively booked in TR-12
        self._create_alloc_booking(
            self.patients[1],
            self.th_steam,
            self.slot_0630,
            room=self.tr12,
            booking_status="scheduled",
            alloc_status="allocated",
            create_room_booking=True,
        )

        # 2nd Vamanam must land in secondary Vamanam room TR-9 — NEVER TR-10!
        alloc_v2, bk_v2 = self._create_alloc_booking(
            self.patients[2],
            self.th_vamanam,
            self.slot_0630,
            room=None,
            booking_status="draft",
            alloc_status="draft",
        )

        with patch.object(final_allocation, "is_patient_active", return_value=True):
            tasks_v2 = visit_allocator.expand_therapies_for_visit(
                alloc_v2.id, TEST_DATE.isoformat(), create_bookings=True
            )

        self.assertEqual(len(tasks_v2), 1)
        self.assertEqual(tasks_v2[0]["status"], "BOOKED", f"Expected BOOKED, got {tasks_v2[0]}")
        self.assertEqual(tasks_v2[0]["room_no"], "TR-9")
        self.assertNotEqual(tasks_v2[0]["room_no"], "TR-10")
        bk_v2.refresh_from_db()
        self.assertTrue(bk_v2.room.is_vamanam_room)

        # Now all 3 Vamanam rooms (TR-11, TR-12, TR-9) are occupied -> 3rd Vamanam MUST fail (never TR-10)
        alloc_v3, bk_v3 = self._create_alloc_booking(
            self.patients[3],
            self.th_vamanam,
            self.slot_0630,
            room=None,
            booking_status="draft",
            alloc_status="draft",
        )
        with patch.object(final_allocation, "is_patient_active", return_value=True):
            tasks_v3 = visit_allocator.expand_therapies_for_visit(
                alloc_v3.id, TEST_DATE.isoformat(), create_bookings=True
            )

        self.assertEqual(len(tasks_v3), 1)
        self.assertEqual(tasks_v3[0]["status"], "FAILED")
        self.assertIn("no_room_available", tasks_v3[0]["reason"])
        bk_v3.refresh_from_db()
        self.assertIsNone(bk_v3.room)

    def test_sch_req_059c_bulk_allocate_two_vamanam_and_one_steam(self):
        """End-to-end bulk_allocate_for_date with 2 Vamanam + 1 Steam allocates only Vamanam/Steam rooms."""
        a_v1, b_v1 = self._create_alloc_booking(
            self.patients[0], self.th_vamanam, self.slot_0630, room=None, booking_status="draft", alloc_status="draft"
        )
        a_v2, b_v2 = self._create_alloc_booking(
            self.patients[1], self.th_vamanam, self.slot_0630, room=None, booking_status="draft", alloc_status="draft"
        )
        a_st, b_st = self._create_alloc_booking(
            self.patients[2], self.th_steam, self.slot_0630, room=None, booking_status="draft", alloc_status="draft"
        )

        with patch.object(final_allocation, "is_patient_active", return_value=True):
            res = bulk_allocator.bulk_allocate_for_date(TEST_DATE.isoformat())

        self.assertTrue(res.get("success"))
        for bk in (b_v1, b_v2):
            bk.refresh_from_db()
            self.assertEqual(bk.status, "scheduled")
            self.assertIsNotNone(bk.room)
            self.assertTrue(bk.room.is_vamanam_room, f"Vamanam got non-Vamanam room {bk.room.room_no}")
            self.assertNotIn(bk.room.room_no, {"19", "TR-10"})
        b_st.refresh_from_db()
        self.assertEqual(b_st.status, "scheduled")
        self.assertIsNotNone(b_st.room)
        self.assertTrue(b_st.room.is_steam_room, f"Steam got non-Steam room {b_st.room.room_no}")

    # ------------------------------------------------------------------
    # 5. Eligibility guards in conflict recovery (is_active, RoomBooking, wheelchair)
    # ------------------------------------------------------------------
    def test_conflict_recovery_checks_roombooking_and_is_active(self):
        """
        During Steam conflict recovery:
        - TR-12 has an active Booking conflict (partially-cancelled alloc, scheduled booking)
        - TR-9 has a standalone active RoomBooking (no Booking row)
        - TR-11 is free and active -> conflict recovery MUST skip TR-9 and select TR-11.
        - If TR-11 is then marked is_active=False, booking MUST fail rather than pick TR-11 or TR-9.
        """
        # TR-12: partially-cancelled alloc with active scheduled booking (triggers L1907)
        self._create_alloc_booking(
            self.patients[0],
            self.th_steam,
            self.slot_1000,
            room=self.tr12,
            booking_status="scheduled",
            alloc_status="cancelled",
            create_room_booking=True,
        )
        # TR-9: standalone active RoomBooking (no Booking row)
        RoomBooking.objects.create(
            room=self.tr9,
            date=TEST_DATE,
            time_slot=self.slot_1000,
            therapy_name=self.th_steam.therapy_name,
            patient_id=self.patients[1].id,
            status="BOOKED",
        )

        alloc_new, bk_new = self._create_alloc_booking(
            self.patients[2],
            self.th_steam,
            self.slot_1000,
            room=None,
            booking_status="draft",
            alloc_status="draft",
        )

        with patch.object(final_allocation, "is_patient_active", return_value=True):
            tasks = visit_allocator.expand_therapies_for_visit(
                alloc_new.id, TEST_DATE.isoformat(), create_bookings=True
            )

        self.assertEqual(len(tasks), 1)
        self.assertEqual(tasks[0]["status"], "BOOKED", f"Expected BOOKED, got {tasks[0]}")
        self.assertEqual(tasks[0]["room_no"], "TR-11")

        # Now mark TR-11 inactive and try another patient on next day with same setup -> must FAIL
        next_day = TEST_DATE + timedelta(days=1)
        self.tr11.is_active = False
        self.tr11.save(update_fields=["is_active"])
        self._create_alloc_booking(
            self.patients[0],
            self.th_steam,
            self.slot_1000,
            room=self.tr12,
            booking_status="scheduled",
            alloc_status="cancelled",
            booking_date=next_day,
            create_room_booking=True,
        )
        RoomBooking.objects.create(
            room=self.tr9,
            date=next_day,
            time_slot=self.slot_1000,
            therapy_name=self.th_steam.therapy_name,
            patient_id=self.patients[1].id,
            status="BOOKED",
        )
        alloc_inact, bk_inact = self._create_alloc_booking(
            self.patients[3],
            self.th_steam,
            self.slot_1000,
            room=None,
            booking_status="draft",
            alloc_status="draft",
            booking_date=next_day,
        )
        with patch.object(final_allocation, "is_patient_active", return_value=True):
            tasks_inact = visit_allocator.expand_therapies_for_visit(
                alloc_inact.id, next_day.isoformat(), create_bookings=True
            )
        self.assertEqual(len(tasks_inact), 1)
        self.assertEqual(tasks_inact[0]["status"], "FAILED")
        bk_inact.refresh_from_db()
        self.assertIsNone(bk_inact.room)

    def test_wheelchair_accessibility_enforced_in_steam_and_vamanam_conflict_recovery(self):
        """
        Wheelchair Steam/Vamanam patient must skip non-wheelchair Steam/Vamanam rooms
        during both pre-populated room validation and conflict recovery.
        """
        # Make TR-12 wheelchair-accessible and occupied via partial-cancel active booking,
        # TR-9 NOT wheelchair-accessible (free), TR-11 wheelchair-accessible (free).
        self.tr12.is_wheelchair_accessible = True
        self.tr12.save(update_fields=["is_wheelchair_accessible"])
        self.tr9.is_wheelchair_accessible = False
        self.tr9.save(update_fields=["is_wheelchair_accessible"])
        self.tr11.is_wheelchair_accessible = True
        self.tr11.save(update_fields=["is_wheelchair_accessible"])

        self._create_alloc_booking(
            self.patients[0],
            self.th_steam,
            self.slot_1000,
            room=self.tr12,
            booking_status="scheduled",
            alloc_status="cancelled",
            create_room_booking=True,
        )

        # Wheelchair Steam patient -> must skip non-accessible TR-9 and get accessible TR-11
        alloc_wc, bk_wc = self._create_alloc_booking(
            self.patients[1],
            self.th_steam,
            self.slot_1000,
            room=None,
            booking_status="draft",
            alloc_status="draft",
            is_wheelchair=True,
        )
        with patch.object(final_allocation, "is_patient_active", return_value=True):
            tasks = visit_allocator.expand_therapies_for_visit(
                alloc_wc.id, TEST_DATE.isoformat(), create_bookings=True
            )

        self.assertEqual(len(tasks), 1)
        self.assertEqual(tasks[0]["status"], "BOOKED", f"Expected BOOKED, got {tasks[0]}")
        self.assertEqual(tasks[0]["room_no"], "TR-11")
        bk_wc.refresh_from_db()
        self.assertTrue(bk_wc.room.is_wheelchair_accessible)
        self.assertTrue(bk_wc.room.is_steam_room)

        # Now TR-12 and TR-11 are both occupied; only non-accessible TR-9 is free -> wheelchair Vamanam must FAIL
        alloc_wc_vam, bk_wc_vam = self._create_alloc_booking(
            self.patients[2],
            self.th_vamanam,
            self.slot_0630,
            room=self.tr9,  # Pre-populated non-wheelchair room must be rejected!
            booking_status="draft",
            alloc_status="draft",
            is_wheelchair=True,
        )
        self._create_alloc_booking(
            self.patients[3],
            self.th_vamanam,
            self.slot_0630,
            room=self.tr11,
            booking_status="scheduled",
            alloc_status="allocated",
            create_room_booking=True,
        )
        self._create_alloc_booking(
            self.patients[4],
            self.th_vamanam,
            self.slot_0630,
            room=self.tr12,
            booking_status="scheduled",
            alloc_status="allocated",
            create_room_booking=True,
        )
        with patch.object(final_allocation, "is_patient_active", return_value=True):
            tasks_wc_vam = visit_allocator.expand_therapies_for_visit(
                alloc_wc_vam.id, TEST_DATE.isoformat(), create_bookings=True
            )
        self.assertEqual(len(tasks_wc_vam), 1)
        self.assertEqual(tasks_wc_vam[0]["status"], "FAILED")
        self.assertIn("no_room_available", tasks_wc_vam[0]["reason"])

    # ------------------------------------------------------------------
    # 6. Stale failed/cancelled room cleared ONLY on exact (room, date, slot)
    # ------------------------------------------------------------------
    def test_stale_failed_booking_room_cleared_only_for_exact_slot_and_date(self):
        """
        A stale failed Booking holding TR-12 on TEST_DATE @ 10:00 is cleared so the new
        Steam booking can reuse TR-12 without ux_booking_room_date_timeslot IntegrityError.
        A stale cancelled Booking holding TR-12 on another date must remain untouched.
        """
        other_day = TEST_DATE + timedelta(days=2)
        _, bk_failed_same = self._create_alloc_booking(
            self.patients[0],
            self.th_steam,
            self.slot_1000,
            room=self.tr12,
            booking_status="failed",
            alloc_status="failed",
            booking_date=TEST_DATE,
        )
        _, bk_cancelled_other_day = self._create_alloc_booking(
            self.patients[1],
            self.th_steam,
            self.slot_1000,
            room=self.tr12,
            booking_status="cancelled",
            alloc_status="cancelled",
            booking_date=other_day,
        )

        alloc_new, bk_new = self._create_alloc_booking(
            self.patients[2],
            self.th_steam,
            self.slot_1000,
            room=None,
            booking_status="draft",
            alloc_status="draft",
            booking_date=TEST_DATE,
        )

        with patch.object(final_allocation, "is_patient_active", return_value=True):
            tasks = visit_allocator.expand_therapies_for_visit(
                alloc_new.id, TEST_DATE.isoformat(), create_bookings=True
            )

        self.assertEqual(len(tasks), 1)
        self.assertEqual(tasks[0]["status"], "BOOKED", f"Expected BOOKED, got {tasks[0]}")
        self.assertEqual(tasks[0]["room_no"], "TR-12")

        bk_failed_same.refresh_from_db()
        bk_cancelled_other_day.refresh_from_db()
        bk_new.refresh_from_db()
        self.assertIsNone(bk_failed_same.room)
        self.assertEqual(bk_cancelled_other_day.room.room_no, "TR-12")
        self.assertEqual(bk_new.room.room_no, "TR-12")

    # ------------------------------------------------------------------
    # 7. Dhara & Pizhichil continuity & regular therapy non-regression
    # ------------------------------------------------------------------
    def test_dhara_pizhichil_continuity_and_regular_therapy_non_regression(self):
        """
        Dhara & Pizhichil strict continuity fails when locked room is actively booked,
        reuses locked room when only a stale cancelled booking holds it, and regular
        staying-room therapy still switches from TR-1 to TR-2 cleanly.
        """
        prev_day = TEST_DATE - timedelta(days=1)
        dp_alloc = TherapyAllocation.objects.create(
            patient=self.patients[0],
            therapy_code=self.th_dp.therapy_code,
            therapy_name=self.th_dp.therapy_name,
            timeslot=self.slot_1000,
            room=self.tr1,
            from_date=prev_day,
            to_date=TEST_DATE,
            days=2,
            status="scheduled",
        )
        dp_booking = Booking.objects.create(
            allocation=dp_alloc,
            date=TEST_DATE,
            timeslot=self.slot_1000,
            room=None,
            status="draft",
            snapshot_therapy_name=self.th_dp.therapy_name,
        )

        # Case 1: Locked TR-1 occupied by active booking -> must FAIL (strict continuity, no substitution)
        _, bk_occ = self._create_alloc_booking(
            self.patients[1],
            self.th_regular,
            self.slot_1000,
            room=self.tr1,
            booking_status="scheduled",
            alloc_status="allocated",
            create_room_booking=True,
        )
        with patch.object(final_allocation, "is_patient_active", return_value=True):
            tasks_busy = visit_allocator.expand_therapies_for_visit(
                dp_alloc.id, TEST_DATE.isoformat(), create_bookings=True
            )
        self.assertEqual(len(tasks_busy), 1)
        self.assertEqual(tasks_busy[0]["status"], "FAILED")

        # Case 2: Convert occupant to cancelled (leaving stale room=TR-1) -> Dhara reuses locked TR-1
        bk_occ.status = "cancelled"
        bk_occ.save(update_fields=["status"])
        RoomBooking.objects.filter(visit=bk_occ).update(status="CANCELED")
        dp_booking.status = "draft"
        dp_booking.failure_reason = ""
        dp_booking.save(update_fields=["status", "failure_reason"])

        with patch.object(final_allocation, "is_patient_active", return_value=True):
            tasks_free = visit_allocator.expand_therapies_for_visit(
                dp_alloc.id, TEST_DATE.isoformat(), create_bookings=True
            )
        self.assertEqual(len(tasks_free), 1)
        self.assertEqual(tasks_free[0]["status"], "BOOKED", f"Expected BOOKED, got {tasks_free[0]}")
        self.assertEqual(tasks_free[0]["room_no"], "TR-1")

        # Case 3: Regular DS-1 therapy when TR-1 is now actively booked by dp_booking -> switches to TR-2
        reg_alloc, reg_bk = self._create_alloc_booking(
            self.patients[2],
            self.th_regular,
            self.slot_1000,
            room=None,
            booking_status="draft",
            alloc_status="draft",
        )
        with patch.object(final_allocation, "is_patient_active", return_value=True):
            tasks_reg = visit_allocator.expand_therapies_for_visit(
                reg_alloc.id, TEST_DATE.isoformat(), create_bookings=True
            )
        self.assertEqual(len(tasks_reg), 1)
        self.assertEqual(tasks_reg[0]["status"], "BOOKED", f"Expected BOOKED, got {tasks_reg[0]}")
        self.assertEqual(tasks_reg[0]["room_no"], "TR-2")
