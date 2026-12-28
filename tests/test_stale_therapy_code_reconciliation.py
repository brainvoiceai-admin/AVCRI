import datetime
import json

import pytest
from django.contrib.auth import get_user_model
from django.test import Client

from allocation_engine.core.primitives.therapy_catalog import get_therapy_details, therapist_requirements
from masters.models import SlotMaster, TherapyMaster
from Sheduling.models import Booking, PatientSnapshot, TherapyAllocation


@pytest.mark.django_db
class TestStaleTherapyCodeReconciliation:
    def setup_method(self):
        User = get_user_model()
        self.user = User.objects.create_superuser(
            username="admin_therapy_code_sync",
            email="admin_tcs@avcri.local",
            password="pass1234",
            role="super_admin",
        )
        self.slot = SlotMaster.objects.create(slot_number=3, slot_time=datetime.time(10, 0), is_active=True)
        self.patient = PatientSnapshot.objects.create(pat_reg_no="530032024", pat_name="LATHA KARANAN")
        self.tm_3 = TherapyMaster.objects.create(
            therapy_code="THEB072",
            therapy_name="Dhara & Abyangam ( 3 T)",
            therapy_category="Hard",
            therapy_duration="60",
            bathing_required="Yes",
            treatment_room_required="Yes",
            total_no_of_therapist=3,
            no_of_senior_therapist=1,
            no_of_junior_therapist=1,
            no_of_trainee_therapist=1,
            is_active=True,
        )
        self.tm_6 = TherapyMaster.objects.create(
            therapy_code="THEB008",
            therapy_name="Dhara & Pizhichil (6)",
            therapy_category="Hard",
            therapy_duration="60",
            bathing_required="Yes",
            treatment_room_required="Yes",
            total_no_of_therapist=6,
            no_of_super_senior_therapist=2,
            no_of_senior_therapist=2,
            no_of_junior_therapist=1,
            no_of_trainee_therapist=1,
            is_active=True,
        )
        self.client = Client(HTTP_HOST="localhost")
        self.client.force_login(self.user)

    def test_get_therapy_details_prefers_matching_name_when_code_is_stale(self):
        alloc = TherapyAllocation.objects.create(
            patient=self.patient,
            therapy_code="THEB072",  # stale 3-therapist code
            therapy_name="Dhara & Pizhichil (6)",  # edited 6-therapist name
            timeslot=self.slot,
            from_date=datetime.date(2026, 12, 28),
            to_date=datetime.date(2026, 12, 28),
            days=1,
            status="draft",
        )
        details = get_therapy_details(alloc.therapy_name, therapy_code=alloc.therapy_code)
        assert details is not None
        assert details.therapy_code == "THEB008"
        req = therapist_requirements(alloc)
        assert req["total"] == 6
        assert req["super_senior"] == 2
        assert req["senior"] == 2

    def test_update_therapy_reconciles_stale_therapy_code_even_when_stale_code_sent(self):
        alloc = TherapyAllocation.objects.create(
            patient=self.patient,
            therapy_code="THEB072",
            therapy_name="Dhara & Abyangam ( 3 T)",
            timeslot=self.slot,
            from_date=datetime.date(2026, 12, 28),
            to_date=datetime.date(2026, 12, 28),
            days=1,
            status="draft",
        )
        Booking.objects.create(
            allocation=alloc,
            date=datetime.date(2026, 12, 28),
            timeslot=self.slot,
            status="draft",
            snapshot_therapy_name="Dhara & Abyangam ( 3 T)",
        )

        # Simulate frontend sending new therapy_name alongside stale therapy_code THEB072
        resp = self.client.post(
            "/sheduling/therapy-entry/?action=update_therapy",
            data=json.dumps({
                "allocation_id": alloc.id,
                "therapy_code": "THEB072",
                "therapy_name": "Dhara & Pizhichil (6)",
                "slot": "10:00",
                "from_date": "2026-12-28",
                "to_date": "2026-12-28",
                "days": 1,
                "ext_int": "External",
                "items_groups": [],
            }),
            content_type="application/json",
        )
        assert resp.status_code in (200, 201)
        assert json.loads(resp.content)["status"] == "ok"

        alloc.refresh_from_db()
        assert alloc.therapy_name == "Dhara & Pizhichil (6)"
        assert alloc.therapy_code == "THEB008"

    def test_allocate_reconciles_mismatched_therapy_code_with_name(self):
        resp = self.client.post(
            "/sheduling/therapy-entry/?action=allocate",
            data=json.dumps({
                "patient_reg_no": "530032024",
                "patient_name": "LATHA KARANAN",
                "therapy_code": "THEB072",  # mismatched code
                "therapy_name": "Dhara & Pizhichil (6)",
                "slot": "10:00",
                "from_date": "2026-12-29",
                "to_date": "2026-12-29",
                "days": 1,
                "ext_int": "External",
                "items_groups": [],
            }),
            content_type="application/json",
        )
        assert resp.status_code in (200, 201)
        body = json.loads(resp.content)
        assert body["status"] == "ok"
        alloc = TherapyAllocation.objects.get(pk=body["allocation_id"])
        assert alloc.therapy_code == "THEB008"
        assert alloc.therapy_name == "Dhara & Pizhichil (6)"
