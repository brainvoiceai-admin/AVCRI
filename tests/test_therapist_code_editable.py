import datetime
import json

import pytest
from django.contrib.auth import get_user_model
from django.test import Client
from django.urls import reverse

from authentication.models import TherapistProfile
from masters.models import SlotMaster, TherapistGrade, TherapistMaster
from Patient.models import Therapist as PatientTherapist, TherapistBooking, TherapistLeave
from Sheduling.models import Booking, BookingAssignment, PatientSnapshot, TherapyAllocation


@pytest.mark.django_db
class TestTherapistCodeEditableAndAutoGen:
    def setup_method(self):
        User = get_user_model()
        self.admin = User.objects.create_superuser(
            username="admin_th_code_test",
            email="admin_th_code@avcri.local",
            password="pass1234",
            role="super_admin",
        )
        self.grade = TherapistGrade.objects.create(name="Senior Therapist", display_order=1, is_active=True)
        self.client = Client(HTTP_HOST="localhost")
        self.client.force_login(self.admin)

    def test_generate_code_api_and_create_form_prefills_code(self):
        # Seed an existing therapist so next auto-gen is THP1010 -> THP1011
        TherapistMaster.objects.create(
            therapist_code="THP1010",
            therapist_name="Existing One",
            therapist_grade=self.grade,
            employee_code="5001",
            therapist_gender="Female",
        )

        # GET add form pre-fills THP1011 and renders editable input + Auto Generate button
        resp = self.client.get(reverse("therapist_master_add"))
        assert resp.status_code == 200
        html = resp.content.decode("utf-8")
        assert 'name="therapist_code"' in html
        assert 'value="THP1011"' in html
        assert 'readonly' not in html.split('id="id_therapist_code"')[1].split('>')[0]
        assert "autoGenerateTherapistCode()" in html

        # AJAX generate-code API returns THP1011
        api_resp = self.client.get(reverse("therapist_master_generate_code"))
        assert api_resp.status_code == 200
        payload = json.loads(api_resp.content)
        assert payload == {"success": True, "therapist_code": "THP1011"}

    def test_create_with_custom_rudra_code_sets_matching_username(self):
        resp = self.client.post(
            reverse("therapist_master_add"),
            {
                "therapist_code": "thp1399",  # lowercase input should normalize to uppercase
                "therapist_name": "Rudra Matched Therapist",
                "therapist_grade": self.grade.id,
                "employee_code": "9901",
                "therapist_gender": "Female",
                "is_bathing_therapist": "on",
                "is_active": "on",
            },
        )
        assert resp.status_code == 302
        tm = TherapistMaster.objects.get(therapist_code="THP1399")
        assert tm.therapist_name == "Rudra Matched Therapist"
        assert tm.therapist_profile.therapist_code == "THP1399"
        assert tm.user.username == "thp1399"
        assert PatientTherapist.objects.filter(therapist_code="THP1399").exists()

    def test_create_with_blank_code_auto_generates(self):
        TherapistMaster.objects.create(
            therapist_code="THP1400",
            therapist_name="Base Therapist",
            therapist_grade=self.grade,
            employee_code="9902",
            therapist_gender="Male",
        )
        resp = self.client.post(
            reverse("therapist_master_add"),
            {
                "therapist_code": "",
                "therapist_name": "Auto Gen Therapist",
                "therapist_grade": self.grade.id,
                "employee_code": "9903",
                "therapist_gender": "Male",
                "is_bathing_therapist": "on",
                "is_active": "on",
            },
        )
        assert resp.status_code == 302
        tm = TherapistMaster.objects.get(therapist_code="THP1401")
        assert tm.user.username == "thp1401"
        assert tm.therapist_profile.therapist_code == "THP1401"
        assert PatientTherapist.objects.filter(therapist_code="THP1401").exists()

    def test_edit_therapist_code_cascades_to_profile_username_and_bookings(self):
        # Create via view so user, profile, and Patient.Therapist are all linked
        self.client.post(
            reverse("therapist_master_add"),
            {
                "therapist_code": "THP1501",
                "therapist_name": "Cascade Therapist",
                "therapist_grade": self.grade.id,
                "employee_code": "9910",
                "therapist_gender": "Female",
                "is_bathing_therapist": "on",
                "is_active": "on",
            },
        )
        tm = TherapistMaster.objects.get(therapist_code="THP1501")
        pt = PatientTherapist.objects.get(therapist_code="THP1501")

        # Attach a booking assignment, therapist booking, and patient leave to verify full cascade
        slot = SlotMaster.objects.create(slot_number=1, slot_time=datetime.time(6, 30), is_active=True)
        snap = PatientSnapshot.objects.create(pat_reg_no="9990001", pat_name="Test Patient")
        alloc = TherapyAllocation.objects.create(
            patient=snap,
            therapy_code="THEB001",
            therapy_name="Abhyangam(1)",
            timeslot=slot,
            from_date=datetime.date(2026, 12, 22),
            to_date=datetime.date(2026, 12, 22),
            days=1,
            status="allocated",
        )
        booking = Booking.objects.create(
            allocation=alloc,
            date=datetime.date(2026, 12, 22),
            timeslot=slot,
            status="scheduled",
            snapshot_therapy_name="Abhyangam(1)",
        )
        ba = BookingAssignment.objects.create(
            booking=booking,
            therapist=pt,
            role="Senior Therapist",
            assigned_for="booking",
            status="assigned",
            booking_date=datetime.date(2026, 12, 22),
            booking_timeslot=slot,
        )
        tb = TherapistBooking.objects.create(
            therapist=tm,
            date=datetime.date(2026, 12, 22),
            time_slot=slot,
            therapy_name="Abhyangam(1)",
            patient_id=snap.id,
            status="BOOKED",
            visit=alloc,
        )
        leave = TherapistLeave.objects.create(
            therapist=pt,
            leave_day=0,
        )

        # Rename THP1501 -> THP1299 via UpdateView
        resp = self.client.post(
            reverse("therapist_master_update", args=[tm.pk]),
            {
                "therapist_code": "THP1299",
                "therapist_name": "Cascade Therapist",
                "therapist_grade": self.grade.id,
                "employee_code": "9910",
                "therapist_gender": "Female",
                "is_bathing_therapist": "on",
                "is_active": "on",
            },
        )
        assert resp.status_code == 302

        tm.refresh_from_db()
        ba.refresh_from_db()
        tb.refresh_from_db()
        leave.refresh_from_db()

        assert tm.therapist_code == "THP1299"
        assert tm.therapist_profile.therapist_code == "THP1299"
        assert tm.user.username == "thp1299"
        assert tm.user.email == "thp1299@avcri.local"
        assert PatientTherapist.objects.filter(therapist_code="THP1299").exists()
        assert not PatientTherapist.objects.filter(therapist_code="THP1501").exists()
        assert ba.therapist_id == "THP1299"
        assert tb.therapist_id == tm.id
        assert tb.therapist.therapist_code == "THP1299"
        assert leave.therapist_id == "THP1299"

    def test_duplicate_code_rejected_cleanly(self):
        TherapistMaster.objects.create(
            therapist_code="THP1600",
            therapist_name="First Therapist",
            therapist_grade=self.grade,
            employee_code="9920",
            therapist_gender="Male",
        )
        resp = self.client.post(
            reverse("therapist_master_add"),
            {
                "therapist_code": "THP1600",
                "therapist_name": "Duplicate Code Therapist",
                "therapist_grade": self.grade.id,
                "employee_code": "9921",
                "therapist_gender": "Male",
                "is_active": "on",
            },
        )
        assert resp.status_code == 200  # Validation error re-renders form
        assert "already in use" in resp.content.decode("utf-8").lower() or "already exists" in resp.content.decode("utf-8").lower()
        assert not TherapistMaster.objects.filter(therapist_name="Duplicate Code Therapist").exists()

    def test_align_therapist_codes_to_rudra_command_handles_swaps_orphans_and_idempotency(self):
        from io import StringIO
        from django.core.management import call_command

        User = get_user_model()

        # Seed orphan test profile/user occupying THP1340
        u_orphan = User.objects.create_user(
            username="thp1340",
            email="thp1340@avcri.local",
            password="x",
            first_name="testing",
            role="therapist",
        )
        TherapistProfile.objects.create(user=u_orphan, therapist_code="THP1340", employee_code="4666666")

        # Seed colliding shifted therapists:
        # Muthu Mari currently on THP1348 (needs THP1340)
        # Adhithya shiju currently on THP1344 (needs THP1348)
        # Divya .M currently on THP1356 (needs THP1351)
        # Aswathy .M (inactive) sitting on THP1351 (must vacate to free code)
        def _make_th(code, name, emp, active=True):
            u = User.objects.create_user(
                username=code.lower(),
                email=f"{code.lower()}@avcri.local",
                password="pass",
                first_name=name,
                role="therapist",
            )
            p = TherapistProfile.objects.create(user=u, therapist_code=code, employee_code=emp)
            tm = TherapistMaster.objects.create(
                user=u,
                therapist_profile=p,
                therapist_code=code,
                therapist_name=name,
                therapist_grade=self.grade,
                employee_code=emp,
                therapist_gender="Female",
                is_active=active,
            )
            pt = PatientTherapist.objects.create(
                therapist_code=code,
                therapist_name=name,
                therapist_grade="Senior Therapist",
                is_bathing_therapist=True,
            )
            return tm, pt

        tm_muthu, pt_muthu = _make_th("THP1348", "Muthu Mari", "9070", active=True)
        tm_adhi, pt_adhi = _make_th("THP1344", "Adhithya shiju", "9104", active=True)
        tm_divya, pt_divya = _make_th("THP1356", "Divya .M", "722", active=True)
        tm_aswathy, _ = _make_th("THP1351", "Aswathy .M", "9045", active=False)

        # Attach a booking assignment to Muthu Mari (THP1348) and Divya .M (THP1356)
        slot = SlotMaster.objects.create(slot_number=1, slot_time=datetime.time(6, 30), is_active=True)
        snap = PatientSnapshot.objects.create(pat_reg_no="8880001", pat_name="Swap Patient")
        alloc = TherapyAllocation.objects.create(
            patient=snap,
            therapy_code="THEB001",
            therapy_name="Abhyangam(1)",
            timeslot=slot,
            from_date=datetime.date(2026, 12, 22),
            to_date=datetime.date(2026, 12, 22),
            days=1,
            status="allocated",
        )
        booking = Booking.objects.create(
            allocation=alloc,
            date=datetime.date(2026, 12, 22),
            timeslot=slot,
            status="scheduled",
            snapshot_therapy_name="Abhyangam(1)",
        )
        ba_muthu = BookingAssignment.objects.create(
            booking=booking,
            therapist=pt_muthu,
            role="Senior Therapist",
            assigned_for="booking",
            status="assigned",
            booking_date=datetime.date(2026, 12, 22),
            booking_timeslot=slot,
        )
        ba_divya = BookingAssignment.objects.create(
            booking=booking,
            therapist=pt_divya,
            role="Senior Therapist",
            assigned_for="booking",
            status="assigned",
            booking_date=datetime.date(2026, 12, 22),
            booking_timeslot=slot,
        )

        # 1. Dry-run makes no DB changes
        out_dry = StringIO()
        call_command("align_therapist_codes_to_rudra", "--dry-run", stdout=out_dry)
        assert "[DRY RUN]" in out_dry.getvalue()
        tm_muthu.refresh_from_db()
        assert tm_muthu.therapist_code == "THP1348"

        # 2. Live run aligns all 4 cleanly
        out_live = StringIO()
        call_command("align_therapist_codes_to_rudra", stdout=out_live)
        assert "[DONE]" in out_live.getvalue()

        tm_muthu.refresh_from_db()
        tm_adhi.refresh_from_db()
        tm_divya.refresh_from_db()
        tm_aswathy.refresh_from_db()
        ba_muthu.refresh_from_db()
        ba_divya.refresh_from_db()
        u_orphan.refresh_from_db()

        assert tm_muthu.therapist_code == "THP1340"
        assert tm_muthu.user.username == "thp1340"
        assert tm_muthu.therapist_profile.therapist_code == "THP1340"
        assert ba_muthu.therapist_id == "THP1340"

        assert tm_adhi.therapist_code == "THP1348"
        assert tm_adhi.user.username == "thp1348"

        assert tm_divya.therapist_code == "THP1351"
        assert tm_divya.user.username == "thp1351"
        assert ba_divya.therapist_id == "THP1351"

        assert tm_aswathy.therapist_code != "THP1351"
        assert u_orphan.is_active is False
        assert u_orphan.username.startswith("archived_orphan_")

        # 3. Re-running is 100% idempotent (0 changes needed)
        out_second = StringIO()
        call_command("align_therapist_codes_to_rudra", stdout=out_second)
        assert "0 changes needed" in out_second.getvalue()
