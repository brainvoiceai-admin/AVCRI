from unittest.mock import Mock, patch

import pytest
import requests
from django.test import Client

import api
from authentication.models import AuditLog, CustomUser


@pytest.mark.django_db
def test_hrms_fetch_logs_success_and_failure_in_audit_log():
    ok_resp = Mock()
    ok_resp.status_code = 200
    ok_resp.raise_for_status.return_value = None
    ok_resp.json.return_value = {"data": [{"name": "LA-1", "employee": "101"}]}

    with patch("api.requests.get", return_value=ok_resp):
        rows = api.fetch_leaves_for_date("2026-12-31", test_token="tok")

    assert len(rows) == 1
    ok_log = AuditLog.objects.filter(action="external_api", status="success").order_by("-id").first()
    assert ok_log is not None
    assert ok_log.object_type == "HRMS_API"
    assert ok_log.object_id == "200"
    assert ok_log.additional_data["target_date"] == "2026-12-31"
    assert ok_log.additional_data["rows_fetched"] == 1
    assert ok_log.additional_data["pages"] == 1

    with patch("api.requests.get", side_effect=requests.exceptions.Timeout("connect timed out")):
        fail_rows = api.fetch_leaves_for_date("2026-12-31", test_token="tok")

    assert fail_rows == []
    fail_log = AuditLog.objects.filter(action="external_api", status="failed").order_by("-id").first()
    assert fail_log is not None
    assert fail_log.object_type == "HRMS_API"
    assert "connect timed out" in (fail_log.additional_data.get("error") or "")

    admin = CustomUser.objects.create_superuser(
        username="audit_admin",
        password="pw",
        email="a@b.com",
        role="super_admin",
    )
    client = Client()
    client.force_login(admin)
    resp = client.get("/authentication/Audit_Log/dashboard/?action=external_api")
    assert resp.status_code == 200
    html = resp.content.decode("utf-8")
    assert "HRMS_API" in html
    assert "2026-12-31" in html
