import datetime
import json

import pytest
from django.contrib.auth import get_user_model
from django.test import Client
from django.urls import reverse

from authentication.models import Module
from masters.models import SlotMaster
from Sheduling.models import Booking, BookingItem, FinalScheduleRun, PatientSnapshot, TherapyAllocation


@pytest.mark.django_db
class TestSchedulingLiveSync:
    def setup_method(self):
        User = get_user_model()
        Module.objects.get_or_create(
            name="therapy_scheduling",
            defaults={"display_name": "Therapy Scheduling", "url_name": "scheduling_dashboard", "is_active": True},
        )
        self.admin = User.objects.create_superuser(
            username="admin_live_sync",
            email="admin_live_sync@avcri.local",
            password="pass1234",
            role="super_admin",
        )
        self.slot = SlotMaster.objects.create(slot_number=1, slot_time=datetime.time(6, 30), is_active=True)
        self.patient = PatientSnapshot.objects.create(pat_reg_no="7771001", pat_name="Live Sync Patient")
        self.client = Client(HTTP_HOST="localhost")
        self.client.force_login(self.admin)

    def test_sync_version_requires_authentication(self):
        anon = Client(HTTP_HOST="localhost")
        res = anon.get(reverse("scheduling_sync_version_api"))
        assert res.status_code == 401

    def test_sync_version_changes_on_add_update_cancel_resume_and_final_schedule(self):
        target_date = datetime.date(2026, 12, 28)
        url = f"{reverse('scheduling_sync_version_api')}?draft_date={target_date.isoformat()}&scheduled_date={target_date.isoformat()}"

        # 1. Baseline snapshot
        r0 = self.client.get(url)
        assert r0.status_code == 200
        assert "no-store" in r0.get("Cache-Control", "")
        s0 = json.loads(r0.content)
        assert s0["success"] is True
        assert s0["draft_count"] == 0
        assert s0["scheduled_count"] == 0

        # 2. Add a new draft therapy -> draft_version & version change, draft_count increments
        alloc = TherapyAllocation.objects.create(
            patient=self.patient,
            therapy_code="THEB064",
            therapy_name="Abhyangam(1)",
            timeslot=self.slot,
            from_date=target_date,
            to_date=target_date,
            days=1,
            status="draft",
        )
        booking = Booking.objects.create(
            allocation=alloc,
            date=target_date,
            timeslot=self.slot,
            status="draft",
            snapshot_therapy_name="Abhyangam(1)",
        )
        s1 = json.loads(self.client.get(url).content)
        assert s1["draft_version"] != s0["draft_version"]
        assert s1["version"] != s0["version"]
        assert s1["draft_count"] == 1
        assert s1["latest_allocation"]["id"] == alloc.id
        assert s1["latest_allocation"]["from_date"] == target_date.isoformat()

        # 3. Adding a BookingItem changes draft_version
        BookingItem.objects.create(booking=booking, item_code="9103", item_name="Oil", dosage="50", uno="ml")
        s2 = json.loads(self.client.get(url).content)
        assert s2["draft_version"] != s1["draft_version"]

        # 4. Updating the allocation header changes draft_version
        alloc.therapy_name = "Abhyangam(2)"
        alloc.save(update_fields=["therapy_name", "updated_at"])
        s3 = json.loads(self.client.get(url).content)
        assert s3["draft_version"] != s2["draft_version"]

        # 5. Cancelling the draft booking drops draft_count to 0 and changes version
        booking.status = "cancelled"
        booking.save(update_fields=["status", "updated_at"])
        s4 = json.loads(self.client.get(url).content)
        assert s4["draft_count"] == 0
        assert s4["draft_version"] != s3["draft_version"]

        # 6. Resuming back to draft increments draft_count back to 1
        booking.status = "draft"
        booking.save(update_fields=["status", "updated_at"])
        s5 = json.loads(self.client.get(url).content)
        assert s5["draft_count"] == 1
        assert s5["draft_version"] != s4["draft_version"]

        # 7. Running FinalScheduleRun changes final_schedule_version
        FinalScheduleRun.objects.create(run_date=target_date, status=FinalScheduleRun.Status.SUCCESS)
        s6 = json.loads(self.client.get(url).content)
        assert s6["final_schedule_version"] != s5["final_schedule_version"]
        assert s6["version"] != s5["version"]

    def test_templates_load_updated_live_sync_scripts(self):
        r_sched = self.client.get(reverse("scheduling_dashboard"))
        assert r_sched.status_code == 200
        assert "scheduling.js?v=20261228b" in r_sched.content.decode("utf-8")

        r_entry = self.client.get(reverse("patient_therapy"))
        assert r_entry.status_code == 200
        assert "updated_dash_therapy_entry.js?v=4.17" in r_entry.content.decode("utf-8")
