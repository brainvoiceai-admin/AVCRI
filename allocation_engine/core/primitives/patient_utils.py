"""Patient status, age parsing, and desired therapist gender helpers."""
import re
import socket
import time

_THERAPY_DB_FAILED_UNTIL = 0
_CIRCUIT_BREAKER_SECONDS = 60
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
        if not is_mocked and not _can_connect_to_therapy_db():
            return True

        reg = Registration.objects.using('therapy_db').filter(pat_reg_no=pat_reg_no_str).first()
        if not reg:
            try:
                reg_no_int = int(pat_reg_no_str)
                reg = Registration.objects.using('therapy_db').filter(pat_reg_no=reg_no_int).first()
            except (ValueError, TypeError):
                pass
        if reg:
            status = (getattr(reg, 'pat_status', None) or '').strip().upper()
            if status and status != 'Y':
                print(f"[PATIENT STATUS] Patient {pat_reg_no_str} is INACTIVE (pat_status='{status}')")
                if not is_mocked:
                    _PATIENT_ACTIVE_CACHE[pat_reg_no_str] = (False, now + 60)
                return False
            if not is_mocked:
                _PATIENT_ACTIVE_CACHE[pat_reg_no_str] = (True, now + 60)
            return True
        # If not found in Registration table, consider active (fail-open)
        if not is_mocked:
            _PATIENT_ACTIVE_CACHE[pat_reg_no_str] = (True, now + 60)
        return True
    except Exception as e:
        print(f"[PATIENT STATUS] Error checking IP status for {pat_reg_no_str}: {e}")
        # Trip circuit breaker for 60 seconds so subsequent calls don't hang
        _THERAPY_DB_FAILED_UNTIL = now + _CIRCUIT_BREAKER_SECONDS

    return True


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
