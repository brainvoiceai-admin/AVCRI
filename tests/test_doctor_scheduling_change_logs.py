import json
from datetime import date
from unittest.mock import patch

import pytest
from django.test import Client

from authentication.models import CustomUser, DoctorProfile
from Sheduling.models import PatientSnapshot, PrescriptionChangeLog, SchedulingAuditLog, TherapyAllocation


@pytest.mark.django_db
def test_doctor_sees_only_own_patients_treatment_and_medicine_change_logs():
    doc1 = CustomUser.objects.create_user(username="doc_one", password="pw", role="doctor", first_name="Dr", last_name="One")
    DoctorProfile.objects.create(
        user=doc1,
        doctor_id="DOC101",
        specialization="Ayurveda",
        department="IP",
        qualification="BAMS",
        experience_years=5,
    )
    doc2 = CustomUser.objects.create_user(username="doc_two", password="pw", role="doctor", first_name="Dr", last_name="Two")
    DoctorProfile.objects.create(
        user=doc2,
        doctor_id="DOC202",
        specialization="Ayurveda",
        department="IP",
        qualification="BAMS",
        experience_years=5,
    )
    admin_user = CustomUser.objects.create_user(username="adm_user", password="pw", role="admin")

    pat_doc1 = PatientSnapshot.objects.create(pat_reg_no="1001001", pat_name="Patient One", pat_room_no="101")
    pat_doc2 = PatientSnapshot.objects.create(pat_reg_no="2002002", pat_name="Patient Two", pat_room_no="202")

    # Link pat_doc1 to doc1 via TherapyAllocation
    TherapyAllocation.objects.create(
        patient=pat_doc1,
        therapy_code="THE1",
        therapy_name="Abhyangam",
        from_date=date(2026, 12, 30),
        to_date=date(2026, 12, 30),
        days=1,
        allocated_by=doc1,
    )
    TherapyAllocation.objects.create(
        patient=pat_doc2,
        therapy_code="THE2",
        therapy_name="Dhara",
        from_date=date(2026, 12, 30),
        to_date=date(2026, 12, 30),
        days=1,
        allocated_by=doc2,
    )

    log_doc1_treat = SchedulingAuditLog.objects.create(
        change_type="treatment_updated",
        patient_name=pat_doc1.pat_name,
        patient_reg_no=pat_doc1.pat_reg_no,
        patient_room_no="101",
        therapy_name="Abhyangam",
        schedule_date=date(2026, 12, 30),
        time_slot_label="09:00 AM",
        before_state={"treatment": {"slot": "08:00 AM"}},
        after_state={"treatment": {"slot": "09:00 AM"}},
        reason="Doctor requested slot change",
        changed_by=doc1,
        changed_by_name="Dr One",
    )
    log_doc2_treat = SchedulingAuditLog.objects.create(
        change_type="treatment_updated",
        patient_name=pat_doc2.pat_name,
        patient_reg_no=pat_doc2.pat_reg_no,
        patient_room_no="202",
        therapy_name="Dhara",
        schedule_date=date(2026, 12, 30),
        time_slot_label="10:00 AM",
        reason="Other doctor update",
        changed_by=doc2,
        changed_by_name="Dr Two",
    )

    rx_doc1 = PrescriptionChangeLog.objects.create(
        patient=pat_doc1,
        prescription_date=date(2026, 12, 30),
        action="update",
        changed_by=doc1,
        before_values={"items_groups": [{"dosage": "10ml", "items": [{"item_name": "Dhanwantharam"}]}]},
        after_values={"items_groups": [{"dosage": "15ml", "items": [{"item_name": "Ksheerabala"}]}]},
        description="Updated medicine dosage",
    )
    rx_doc2 = PrescriptionChangeLog.objects.create(
        patient=pat_doc2,
        prescription_date=date(2026, 12, 30),
        action="update",
        changed_by=doc2,
        before_values={"items_groups": [{"dosage": "5ml", "items": [{"item_name": "OtherMed"}]}]},
        after_values={"items_groups": [{"dosage": "10ml", "items": [{"item_name": "OtherMed2"}]}]},
        description="Other doctor medicine update",
    )

    client = Client()
    client.force_login(doc1)

    with patch("Sheduling.hospital_doctor_lookup.pat_reg_nos_for_hospital_doctor", return_value=[]):
        # 1. HTML view: only doc1's patient
        resp_html = client.get("/sheduling/scheduling/audit-logs/")
        assert resp_html.status_code == 200
        html = resp_html.content.decode("utf-8")
        assert "Patient One" in html
        assert "Patient Two" not in html

        # 2. JSON list API: both treatment_updated & medicine_updated for doc1 only
        resp_api = client.get("/sheduling/scheduling/api/audit-logs-data/")
        assert resp_api.status_code == 200
        data = json.loads(resp_api.content)
        assert data["success"] is True
        assert data["is_doctor_scoped"] is True
        reg_nos = {row["patient_reg_no"] for row in data["logs"]}
        assert reg_nos == {"1001001"}
        change_types = {row["change_type"] for row in data["logs"]}
        assert change_types == {"treatment_updated", "medicine_updated"}

        # 3. Filter by medicine_updated
        resp_med = client.get("/sheduling/scheduling/api/audit-logs-data/?change_type=medicine_updated")
        med_data = json.loads(resp_med.content)
        assert len(med_data["logs"]) == 1
        assert med_data["logs"][0]["id"] == f"rx:{rx_doc1.id}"
        assert "Ksheerabala (15ml)" in med_data["logs"][0]["after_medicines"]

        # 4. Detail modal for own patient works
        resp_own_detail = client.get(f"/sheduling/scheduling/api/audit-logs-data/?log_id=rx:{rx_doc1.id}")
        assert resp_own_detail.status_code == 200
        assert json.loads(resp_own_detail.content)["log"]["patient_reg_no"] == "1001001"

        # 5. Detail modal for another doctor's patient is blocked (403)
        resp_other_treat = client.get(f"/sheduling/scheduling/api/audit-logs-data/?log_id={log_doc2_treat.id}")
        assert resp_other_treat.status_code == 403
        resp_other_rx = client.get(f"/sheduling/scheduling/api/audit-logs-data/?log_id=rx:{rx_doc2.id}")
        assert resp_other_rx.status_code == 403

    # 6. Admin sees all patients
    client.force_login(admin_user)
    resp_admin = client.get("/sheduling/scheduling/api/audit-logs-data/")
    assert resp_admin.status_code == 200
    admin_data = json.loads(resp_admin.content)
    assert admin_data["is_doctor_scoped"] is False
    assert {row["patient_reg_no"] for row in admin_data["logs"]} == {"1001001", "2002002"}
    assert log_doc1_treat.id in [row["id"] for row in admin_data["logs"]]
