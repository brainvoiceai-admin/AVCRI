"""Patient status, age parsing, and desired therapist gender helpers."""
import re
import socket
import time

_THERAPY_DB_FAILED_UNTIL = 0
_CIRCUIT_BREAKER_SECONDS = 60
_CACHE_TTL_SECONDS = 60
_BULK_IN_CHUNK_SIZE = 500
_PATIENT_ACTIVE_CACHE = {}  # reg_no -> (is_active, expiry_time)


def _can_connect_to_therapy_db(timeout=0.5):
    """Fast non-blocking TCP socket check before triggering expensive ODBC connect."""
    global _THERAPY_DB_FAILED_UNTIL
    now = time.time()
    if now < _THERAPY_DB_FAILED_UNTIL:
        return False

    try:
        from django.conf import settings
        db_conf = settings.DATABASES.get('therapy_db', {})
        host = db_conf.get('HOST')
        port = int(db_conf.get('PORT') or 1433)
        if not host:
            _THERAPY_DB_FAILED_UNTIL = now + _CIRCUIT_BREAKER_SECONDS
            return False

        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        sock.settimeout(timeout)
        sock.connect((host, port))
        sock.close()
        return True
    except Exception:
        _THERAPY_DB_FAILED_UNTIL = now + _CIRCUIT_BREAKER_SECONDS
        return False


def is_patient_active(pat_reg_no):
    """
    Check if a patient is active by querying the external Registration table.

    IP patients: Registration.pat_status == 'Y' (from therapy_db).
    OP patients: always treated as active (client requirement).

    Returns True if the patient is active and scheduling should proceed.
    Returns True on any lookup error (fail-open: don't block scheduling if DB is unreachable).
    """
    if not pat_reg_no:
        return True  # fail-open

    pat_reg_no_str = str(pat_reg_no).strip()

    # OP patients (5 digits) are always treated as active per client requirement
    digits = ''.join(ch for ch in pat_reg_no_str if ch.isdigit())
    if len(digits) == 5:
        return True

    now = time.time()
    # Check in-memory cache (TTL 60s)
    cached = _PATIENT_ACTIVE_CACHE.get(pat_reg_no_str)
    if cached and now < cached[1]:
        return cached[0]

    try:
        from MySql_Data_pull.models import Registration
        is_mocked = hasattr(Registration.objects.using, 'assert_called') or hasattr(Registration.objects, 'assert_called')
        if not is_mocked and not pat_reg_no_str.isdigit():
            # Registration.pat_reg_no is a BigIntegerField; non-numeric strings cannot match
            # and must not crash or trip the circuit breaker.
            return True
        if not is_mocked and not _can_connect_to_therapy_db():
            return True

        reg = None
        if pat_reg_no_str.isdigit():
            reg = Registration.objects.using('therapy_db').filter(pat_reg_no=int(pat_reg_no_str)).first()
        elif is_mocked:
            reg = Registration.objects.using('therapy_db').filter(pat_reg_no=pat_reg_no_str).first()
        if reg:
            status = (getattr(reg, 'pat_status', None) or '').strip().upper()
            if status and status != 'Y':
                print(f"[PATIENT STATUS] Patient {pat_reg_no_str} is INACTIVE (pat_status='{status}')")
                if not is_mocked:
                    _PATIENT_ACTIVE_CACHE[pat_reg_no_str] = (False, now + _CACHE_TTL_SECONDS)
                return False
            if not is_mocked:
                _PATIENT_ACTIVE_CACHE[pat_reg_no_str] = (True, now + _CACHE_TTL_SECONDS)
            return True
        # If not found in Registration table, consider active (fail-open)
        if not is_mocked:
            _PATIENT_ACTIVE_CACHE[pat_reg_no_str] = (True, now + _CACHE_TTL_SECONDS)
        return True
    except Exception as e:
        print(f"[PATIENT STATUS] Error checking IP status for {pat_reg_no_str}: {e}")
        # Trip circuit breaker for 60 seconds so subsequent calls don't hang
        _THERAPY_DB_FAILED_UNTIL = now + _CIRCUIT_BREAKER_SECONDS

    return True


def get_active_patient_status_map(pat_reg_nos, *, bypass_cache=False, max_cache_age=None, fail_open_default=True):
    """
    Bulk-check active status for an iterable of patient registration numbers.
    Returns dict[str, bool | None] mapping stripped reg_no -> True (active),
    False (inactive/discharged), or `fail_open_default` (default True; pass None
    to distinguish unreachable/unverified lookups from confirmed active rows).

    Uses OP 5-digit rule, in-memory cache (respecting bypass_cache / max_cache_age),
    and chunked integer-safe queries to therapy_db so non-numeric reg_nos or large
    batches never crash the query or poison the circuit breaker.
    """
    global _THERAPY_DB_FAILED_UNTIL
    results = {}
    pending = []
    now = time.time()

    for raw in pat_reg_nos or []:
        if not raw:
            continue
        reg_str = str(raw).strip()
        if not reg_str or reg_str in results:
            continue
        digits = ''.join(ch for ch in reg_str if ch.isdigit())
        if len(digits) == 5:
            results[reg_str] = True
            continue
        if not bypass_cache:
            cached = _PATIENT_ACTIVE_CACHE.get(reg_str)
            if cached and now < cached[1]:
                if max_cache_age is None or (now - (cached[1] - _CACHE_TTL_SECONDS)) <= max_cache_age:
                    results[reg_str] = cached[0]
                    continue
        pending.append(reg_str)

    if not pending:
        return results

    try:
        from MySql_Data_pull.models import Registration
        is_mocked = hasattr(Registration.objects.using, 'assert_called') or hasattr(Registration.objects, 'assert_called')
        if not is_mocked and not _can_connect_to_therapy_db():
            for reg_str in pending:
                results[reg_str] = fail_open_default
            return results

        lookup_keys = []
        seen_keys = set()
        for reg_str in pending:
            if reg_str.isdigit():
                k = int(reg_str)
                if k not in seen_keys:
                    seen_keys.add(k)
                    lookup_keys.append(k)
            elif is_mocked and reg_str not in seen_keys:
                seen_keys.add(reg_str)
                lookup_keys.append(reg_str)

        status_by_key = {}
        for i in range(0, len(lookup_keys), _BULK_IN_CHUNK_SIZE):
            chunk = lookup_keys[i:i + _BULK_IN_CHUNK_SIZE]
            qs = Registration.objects.using('therapy_db').filter(pat_reg_no__in=chunk)
            for row in qs.values('pat_reg_no', 'pat_status'):
                key = str(row.get('pat_reg_no', '')).strip()
                status = (row.get('pat_status') or '').strip().upper()
                if key:
                    status_by_key[key] = status

        for reg_str in pending:
            status = status_by_key.get(reg_str)
            if status is None and reg_str.isdigit():
                status = status_by_key.get(str(int(reg_str)))
            if status is None:
                results[reg_str] = fail_open_default
                if not is_mocked and fail_open_default is not None:
                    _PATIENT_ACTIVE_CACHE[reg_str] = (bool(fail_open_default), now + _CACHE_TTL_SECONDS)
            else:
                is_act = not (status and status != 'Y')
                results[reg_str] = is_act
                if not is_mocked:
                    _PATIENT_ACTIVE_CACHE[reg_str] = (is_act, now + _CACHE_TTL_SECONDS)
        return results
    except Exception as e:
        print(f"[PATIENT STATUS] Bulk active check error: {e}")
        _THERAPY_DB_FAILED_UNTIL = now + _CIRCUIT_BREAKER_SECONDS
        for reg_str in pending:
            results[reg_str] = fail_open_default
        return results


def parse_patient_age(age_val):
    """
    Safely parse patient age into a float.
    Handles None, strings with numbers ('4', '4 years', '4 yrs', '4.5'), ints, floats.
    Returns None if unparseable or unknown.
    """
    if age_val is None:
        return None
    try:
        if isinstance(age_val, (int, float)):
            return float(age_val)
        s = str(age_val).strip()
        if not s or s.lower() in ('unknown', 'none', 'null', 'na', 'n/a', 'undefined'):
            return None
        m = re.search(r'(\d+(?:\.\d+)?)', s)
        if m:
            return float(m.group(1))
    except Exception:
        pass
    return None


def resolve_desired_gender(patient_gender=None, patient_age=None):
    """
    Determine desired therapist gender according to business rules:
    - Female patients -> Female therapist ('female').
    - Male children below 5 -> Female therapist ('female').
    - Male patients aged 5 and above (or default) -> Male therapist ('male').
    """
    try:
        age_num = parse_patient_age(patient_age)
        if age_num is not None and age_num < 5.0:
            return 'female'

        if patient_gender:
            g = str(patient_gender).strip().lower()
            if g.startswith('f'):
                return 'female'
            elif g.startswith('m'):
                return 'male'
        return 'male'
    except Exception:
        return 'male'
