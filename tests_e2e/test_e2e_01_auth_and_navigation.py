"""
Phase 1 Playwright E2E Test — Authentication & RBAC Navigation.

Verifies:
1. Invalid login via `/authentication/login/` displays the expected error and keeps user unauthenticated.
2. Valid login via the actual browser form establishes an authenticated Django session and redirects
   to `/authentication/profile/`.
3. Authorized user can navigate to `/sheduling/scheduling/` and load the Scheduling Dashboard cleanly.
"""

import pytest
from playwright.sync_api import expect

from tests_e2e.fixtures.scheduling_data import seed_scheduling_admin_user
from tests_e2e.pages.login_page import LoginPage
from tests_e2e.pages.scheduling_page import SchedulingPage


@pytest.mark.e2e
@pytest.mark.django_db(transaction=True)
def test_e2e_login_rbac_and_scheduling_dashboard_access(e2e_page, live_server):
    user, password = seed_scheduling_admin_user()

    login_page = LoginPage(e2e_page, live_server.url)
    scheduling_page = SchedulingPage(e2e_page, live_server.url)

    # 1. Open login page and verify invalid credentials are rejected
    login_page.open()
    login_page.submit_credentials(user.username, "WrongPassword!999")

    expect(login_page.error_messages).to_be_visible()
    expect(login_page.error_messages).to_contain_text("Invalid username or password.")
    assert "/authentication/login/" in e2e_page.url

    # 2. Submit valid credentials through the actual browser form and verify redirect
    login_page.login_and_expect_profile_redirect(user.username, password)
    expect(e2e_page.locator("h2", has_text="My Profile")).to_be_visible()

    # 3. Verify authenticated Django session cookie & session-ping endpoint
    cookies = {c["name"]: c["value"] for c in e2e_page.context.cookies(live_server.url)}
    assert "sessionid" in cookies and cookies["sessionid"], (
        f"Expected authenticated sessionid cookie after login, got cookies={list(cookies.keys())}"
    )
    ping_resp = e2e_page.request.get(f"{live_server.url}/authentication/session-ping/")
    assert ping_resp.status == 200
    ping_data = ping_resp.json()
    assert ping_data.get("authenticated") is True
    assert ping_data.get("username") == user.username

    # 4. Open /sheduling/scheduling/ and verify Scheduling Dashboard loads for authorized user
    scheduling_page.open()
    assert "/sheduling/scheduling/" in e2e_page.url
    expect(e2e_page).to_have_title("Therapy Scheduling Dashboard")
    expect(scheduling_page.draft_tab_button).to_be_visible()
    expect(scheduling_page.failed_tab_button).to_be_visible()
    expect(scheduling_page.scheduled_tab_button).to_be_visible()
    expect(scheduling_page.draft_date_input).to_be_visible()
    expect(scheduling_page.final_schedule_button).to_be_visible()

    assert not e2e_page._e2e_page_errors, f"Uncaught page errors: {e2e_page._e2e_page_errors}"
    assert not e2e_page._e2e_failed_local_responses, (
        f"Unexpected HTTP >= 400 responses on live_server: {e2e_page._e2e_failed_local_responses}"
    )
