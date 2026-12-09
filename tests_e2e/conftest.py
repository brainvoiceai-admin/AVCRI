"""
Playwright E2E fixtures, isolation guards, external-service mocks, and failure diagnostics.

Safety guarantees:
- Runs strictly against pytest-django's in-process `live_server` backed by an isolated
  temporary SQLite test database (never the development `db.sqlite3`).
- Mocks external HRMS (`api.py`) and external SQL Server (`therapy_db`, `hospital_db`,
  `iptherapy_db`) call sites so tests never touch external infrastructure.
- Intercepts all non-localhost browser requests (CDNs, placeholder images) so Chromium
  makes zero real external HTTP calls.
"""

import base64
import os
import re
from pathlib import Path
from urllib.parse import urlparse

import pytest
from django.conf import settings as django_settings
from django.db import connection
from playwright.sync_api import sync_playwright

# 1x1 transparent PNG for deterministic offline image stubs (e.g., via.placeholder.com)
_TRANSPARENT_1X1_PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNkYAAAAAYAAjCB0C8AAAAASUVORK5CYII="
)

_FAILURE_ARTIFACT_DIR = Path(django_settings.BASE_DIR) / "test-results" / "e2e"


@pytest.hookimpl(tryfirst=True, hookwrapper=True)
def pytest_runtest_makereport(item, call):
    """Attach phase test reports (`rep_setup`, `rep_call`, `rep_teardown`) to pytest node."""
    outcome = yield
    rep = outcome.get_result()
    setattr(item, f"rep_{rep.when}", rep)


@pytest.fixture(scope="session")
def django_db_modify_db_settings(
    django_db_modify_db_settings_parallel_suffix,
    tmp_path_factory,
):
    """
    Use an isolated temporary file-backed SQLite test database for Playwright E2E runs.

    pytest-django's `live_server` uses Django's `ThreadedWSGIServer`. When SQLite runs
    in-memory (`:memory:` / `file:memorydb_default?mode=memory&cache=shared`), Django
    passes a SINGLE `sqlite3.Connection` via `connections_override` to every concurrent
    HTTP worker thread. Concurrent browser AJAX requests (`Promise.all`, parallel table
    refreshes) then race on that shared C-level connection (`sqlite3.InterfaceError`,
    `IndexError` in `compiler.apply_converters`, spurious 401 session-load failures).

    With a temporary file-backed SQLite DB (`is_in_memory_db() == False`), `live_server`
    leaves `connections_override` empty so every HTTP worker thread opens its own
    independent SQLite connection (WAL mode + 30s busy timeout), eliminating thread
    races while remaining strictly isolated from the repository's `db.sqlite3`.
    """
    e2e_db_path = tmp_path_factory.mktemp("e2e_db") / "test_avcri_e2e.sqlite3"
    db_cfg = django_settings.DATABASES["default"]
    db_cfg.setdefault("TEST", {})["NAME"] = str(e2e_db_path)
    options = db_cfg.setdefault("OPTIONS", {})
    options.setdefault("timeout", 30)
    options.setdefault(
        "init_command",
        "PRAGMA journal_mode=WAL; PRAGMA synchronous=NORMAL; PRAGMA busy_timeout=30000;",
    )


@pytest.fixture(autouse=True)
def e2e_django_settings(settings):
    """
    Configure Django for live_server E2E runs:
    - Keep `DEBUG = False` (Django's standard test default) so `CursorDebugWrapper` is disabled;
      with `DEBUG = True`, concurrent AJAX requests on `live_server` share one SQLite test
      connection and can hit a Django `last_executed_query` (`SELECT QUOTE(?)`) thread race.
    - Disable `SESSION_SAVE_EVERY_REQUEST` (while keeping Django's real DB-backed session
      engine for login/logout) so concurrent read-only AJAX requests on `live_server`'s shared
      SQLite test connection do not collide with `cannot start a transaction within a transaction`
      (`SessionInterrupted` HTTP 400).
    - Enable `WHITENOISE_USE_FINDERS = True` and `StaticFilesStorage` so local `static/`
      assets are served directly from `STATICFILES_DIRS` without `collectstatic`.
    """
    settings.DEBUG = False
    settings.SESSION_SAVE_EVERY_REQUEST = False
    settings.WHITENOISE_USE_FINDERS = True
    settings.STATICFILES_STORAGE = "django.contrib.staticfiles.storage.StaticFilesStorage"
    existing_storages = dict(getattr(settings, "STORAGES", {}) or {})
    existing_storages["staticfiles"] = {
        "BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage",
    }
    settings.STORAGES = existing_storages


@pytest.fixture(autouse=True)
def verify_isolated_test_database(db):
    """
    Hard guard: verify the active Django 'default' connection is an isolated test SQLite DB
    and NEVER the development `db.sqlite3` file.
    """
    db_engine = connection.settings_dict.get("ENGINE", "")
    db_name = str(connection.settings_dict.get("NAME", ""))
    dev_db_path = (Path(django_settings.BASE_DIR) / "db.sqlite3").resolve()

    assert "sqlite3" in db_engine, f"Expected SQLite test DB, got engine={db_engine!r}"
    assert db_name, "Test database NAME must not be empty"
    assert not connection.is_in_memory_db(), (
        "E2E tests must use a temporary file-backed SQLite DB so ThreadedWSGIServer "
        "does not share a single sqlite3.Connection across concurrent request threads"
    )

    # Reject any direct path or URI pointing at development db.sqlite3 (case-insensitive on Windows)
    if not db_name.startswith("file:") and db_name != ":memory:":
        assert Path(db_name).resolve() != dev_db_path, (
            f"SAFETY VIOLATION: Refusing to run E2E tests against development DB {dev_db_path}"
        )
    db_name_lower = db_name.lower()
    assert "db.sqlite3" not in db_name_lower or "test_" in db_name_lower, (
        f"SAFETY VIOLATION: Active DB name {db_name!r} does not appear to be an isolated test DB"
    )
    return db_name


@pytest.fixture(autouse=True)
def mock_external_services(monkeypatch):
    """
    Mock all external HRMS HTTP and SQL Server helper dependencies inside the live_server
    process so E2E runs never perform external network or MSSQL calls.
    """
    import api
    import final_allocation
    import reshedule
    import Sheduling.views as scheduling_views
    from allocation_engine.core.primitives import patient_utils
    from allocation_engine.rescheduling import slot_attempter
    from allocation_engine.scheduling import draft_conflict_checker

    # 1. Mock external HRMS leave sync (api.py)
    monkeypatch.setattr(api, "fetch_leaves_for_date", lambda target_date, test_token=None: [])
    monkeypatch.setattr(
        api,
        "get_employees_on_leave_and_save",
        lambda target_date=None, save_to_db=True, **kwargs: [],
    )

    # 2. Mock external SQL Server staying-room & visit-date lookups in Sheduling/views.py
    monkeypatch.setattr(
        scheduling_views,
        "_refresh_patient_staying_rooms",
        lambda reg_nos: {"success": True, "updated": 0, "source": "mocked", "patients": []},
    )
    monkeypatch.setattr(scheduling_views, "_get_patient_visit_date", lambda reg_val: None)

    # 3. Mock external SQL Server patient-active checks & socket probe
    monkeypatch.setattr(patient_utils, "_can_connect_to_therapy_db", lambda timeout=0.5: False)
    monkeypatch.setattr(patient_utils, "is_patient_active", lambda pat_reg_no: True)
    monkeypatch.setattr(final_allocation, "is_patient_active", lambda pat_reg_no: True)
    monkeypatch.setattr(reshedule, "is_patient_active", lambda pat_reg_no: True)
    monkeypatch.setattr(slot_attempter, "is_patient_active", lambda pat_reg_no: True)
    monkeypatch.setattr(draft_conflict_checker, "is_patient_active", lambda pat_reg_no: True)

    # Clear cached therapy master lookups across tests for clean isolation
    from allocation_engine.core.primitives.therapy_catalog import clear_therapy_cache

    clear_therapy_cache()


@pytest.fixture(scope="session")
def browser():
    """
    Launch a single headless Chromium instance for the E2E session (PW_HEADED=1 to view).

    Playwright's `sync_playwright()` runs an internal asyncio event loop on the calling
    thread via greenlets. Without `DJANGO_ALLOW_ASYNC_UNSAFE=true`, Django detects the
    active loop and raises `SynchronousOnlyOperation` on synchronous ORM calls and during
    pytest-django's `TransactionTestCase._post_teardown()` database flush. We scope this
    override strictly to the Playwright session fixture and restore the prior value on exit.
    """
    prev_async_unsafe = os.environ.get("DJANGO_ALLOW_ASYNC_UNSAFE")
    os.environ["DJANGO_ALLOW_ASYNC_UNSAFE"] = "true"
    headed = os.getenv("PW_HEADED", "0").strip().lower() in ("1", "true", "yes")
    try:
        with sync_playwright() as p:
            launched = p.chromium.launch(headless=not headed)
            try:
                yield launched
            finally:
                launched.close()
    finally:
        if prev_async_unsafe is None:
            os.environ.pop("DJANGO_ALLOW_ASYNC_UNSAFE", None)
        else:
            os.environ["DJANGO_ALLOW_ASYNC_UNSAFE"] = prev_async_unsafe


@pytest.fixture
def e2e_page(request, browser, live_server):
    """
    Function-scoped isolated Playwright BrowserContext + Page bound to `live_server`.

    - Blocks/stubs all non-localhost requests (zero live CDN or external HTTP calls).
    - Records console errors, uncaught page errors, failed localhost HTTP responses, and
      Playwright traces.
    - Saves screenshot, trace zip, and error log under `test-results/e2e/` ONLY on failure.
    """
    assert not live_server.thread.connections_override, (
        "live_server must not share a single SQLite connection across HTTP worker threads"
    )
    allowed_origin = urlparse(live_server.url)
    allowed_netloc = allowed_origin.netloc  # e.g. "localhost:54321"

    context = browser.new_context(viewport={"width": 1440, "height": 900})
    context.tracing.start(screenshots=True, snapshots=True, sources=True)

    external_requests_intercepted = []
    console_errors = []
    page_errors = []
    failed_local_responses = []

    def _route_handler(route):
        req_url = route.request.url
        parsed = urlparse(req_url)

        # Allow requests strictly to the pytest-django live_server origin (and data/blob URLs)
        if parsed.scheme in ("data", "blob", "about") or parsed.netloc == allowed_netloc:
            route.continue_()
            return

        # Intercept ALL external requests (CDNs, placeholder images, etc.) locally
        external_requests_intercepted.append(req_url)
        res_type = route.request.resource_type
        if res_type == "stylesheet" or parsed.path.endswith(".css"):
            route.fulfill(status=200, content_type="text/css", body="/* stubbed external css */")
        elif res_type == "script" or parsed.path.endswith(".js"):
            route.fulfill(
                status=200,
                content_type="application/javascript",
                body="/* stubbed external script */",
            )
        elif res_type == "image":
            route.fulfill(status=200, content_type="image/png", body=_TRANSPARENT_1X1_PNG)
        elif res_type == "font":
            route.fulfill(status=200, content_type="font/woff2", body=b"")
        else:
            route.abort("blockedbyclient")

    context.route("**/*", _route_handler)

    page = context.new_page()
    page.set_default_timeout(15_000)

    page.on(
        "console",
        lambda msg: console_errors.append(f"[{msg.type}] {msg.text}")
        if msg.type == "error"
        else None,
    )
    page.on("pageerror", lambda err: page_errors.append(str(err)))
    page.on(
        "response",
        lambda resp: failed_local_responses.append(f"{resp.status} {resp.url}")
        if urlparse(resp.url).netloc == allowed_netloc and resp.status >= 400
        else None,
    )

    # Expose diagnostic lists on page object for optional assertions in tests
    page._e2e_external_intercepted = external_requests_intercepted
    page._e2e_console_errors = console_errors
    page._e2e_page_errors = page_errors
    page._e2e_failed_local_responses = failed_local_responses

    try:
        yield page
    finally:
        rep_call = getattr(request.node, "rep_call", None)
        failed = bool(rep_call and rep_call.failed)

        if failed:
            _FAILURE_ARTIFACT_DIR.mkdir(parents=True, exist_ok=True)
            safe_name = re.sub(r"[^A-Za-z0-9_.-]+", "_", request.node.name)
            screenshot_path = _FAILURE_ARTIFACT_DIR / f"{safe_name}.png"
            trace_path = _FAILURE_ARTIFACT_DIR / f"{safe_name}_trace.zip"
            log_path = _FAILURE_ARTIFACT_DIR / f"{safe_name}_diagnostics.txt"

            try:
                page.screenshot(path=str(screenshot_path), full_page=True)
            except Exception:
                pass
            try:
                context.tracing.stop(path=str(trace_path))
            except Exception:
                pass
            try:
                log_lines = [
                    f"Test: {request.node.nodeid}",
                    f"Final URL: {page.url}",
                    f"Page Errors ({len(page_errors)}):",
                    *[f"  - {e}" for e in page_errors],
                    f"Console Errors ({len(console_errors)}):",
                    *[f"  - {e}" for e in console_errors],
                    f"Failed Local HTTP Responses ({len(failed_local_responses)}):",
                    *[f"  - {r}" for r in failed_local_responses],
                    f"Intercepted External Requests ({len(external_requests_intercepted)}):",
                    *[f"  - {u}" for u in external_requests_intercepted],
                ]
                log_path.write_text("\n".join(log_lines), encoding="utf-8")
            except Exception:
                pass
        else:
            try:
                context.tracing.stop()
            except Exception:
                pass

        context.close()
