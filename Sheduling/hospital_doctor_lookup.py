"""
Resolve hospital (therapy_db) patient registration numbers for a doctor code.
Uses raw SQL so matching works when ORM column types differ from SQL Server (e.g. numeric Doctcode).
"""
from django.db import connections
from django.db.models import Q

EXTERNAL_DB_ALIAS = 'therapy_db'
IP_THERAPY_DB_ALIAS = 'iptherapy_db'

# SQL Server / Django: very large __in lists can fail; chunk OR branches.
PAT_REG_IN_CHUNK_SIZE = 450


def chunked_q_pat_reg_in(reg_nos, lookup, chunk_size=PAT_REG_IN_CHUNK_SIZE):
    """
    Build Q(lookup__in=chunk0) | Q(lookup__in=chunk1) | ...
    lookup examples: 'patient__pat_reg_no', 'allocation__patient__pat_reg_no'
    """
    if not reg_nos:
        return Q(pk__in=[])
    reg_nos = list(reg_nos)
    if len(reg_nos) <= chunk_size:
        return Q(**{f'{lookup}__in': reg_nos})
    q = Q()
    for i in range(0, len(reg_nos), chunk_size):
        q |= Q(**{f'{lookup}__in': reg_nos[i : i + chunk_size]})
    return q


def doctor_code_string_variants(doctor_id):
    s = str(doctor_id).strip() if doctor_id is not None else ''
    if not s:
        return []
    variants = {s, s.strip()}
    # Clean float string representation (e.g. '45.0' -> '45')
    if '.' in s:
        base_part = s.split('.')[0].strip()
        if base_part:
            variants.add(base_part)
            s = base_part
    if s.isdigit():
        n = int(s)
        variants.add(str(n))
        variants.add(str(n).zfill(3))
        variants.add(str(n).zfill(4))
        variants.add(str(n).zfill(6))
        variants.add(f"DOC{n}")
        variants.add(f"DOC{str(n).zfill(3)}")
        variants.add(f"DOC{str(n).zfill(4)}")
        variants.add(f"DOC{str(n).zfill(6)}")
        variants.add(f"DR{n}")
        variants.add(f"DR{str(n).zfill(3)}")
    else:
        # e.g. DOC000156 or DR1011 or DOC_156 -> extract numeric component
        import re
        nums = re.findall(r'\d+', s)
        for num in nums:
            n = int(num)
            variants.add(str(n))
            variants.add(num)
            variants.add(str(n).zfill(3))
            variants.add(str(n).zfill(4))
            variants.add(str(n).zfill(6))
            variants.add(f"DOC{n}")
            variants.add(f"DOC{str(n).zfill(3)}")
            variants.add(f"DOC{str(n).zfill(4)}")
            variants.add(f"DOC{str(n).zfill(6)}")
            variants.add(f"DR{n}")
            variants.add(f"DR{str(n).zfill(3)}")
    return [x for x in variants if x]


def get_doctor_codes_for_user(user):
    """
    Get all normalized doctor code variants for a given user strictly from
    DoctorProfile.doctor_id (no name-based matching, to prevent cross-doctor
    patient leaks when two doctors share a similar name).
    """
    if not user or not user.is_authenticated:
        return []

    codes = set()
    if hasattr(user, 'doctor_profile') and user.doctor_profile and user.doctor_profile.doctor_id:
        raw_id = user.doctor_profile.doctor_id.strip()
        if raw_id:
            codes.update(doctor_code_string_variants(raw_id))

    return [c for c in codes if c]


def get_scoped_doctor_patient_reg_nos(user):
    """
    If `user` is a doctor (and not admin/super_admin), return a sorted list of
    patient registration numbers belonging to that doctor (from both local DB
    and hospital SQL DB).
    Returns `None` when the user should not be doctor-scoped (e.g. admin,
    super_admin, scheduling_staff).
    """
    if not user or not getattr(user, 'is_authenticated', False):
        return []

    role = (getattr(user, 'role', '') or '').strip().lower()
    if getattr(user, 'is_superuser', False) or role in ('super_admin', 'admin'):
        return None

    has_doc_profile = getattr(user, 'doctor_profile', None) is not None
    if role not in ('doctor', 'doctor_admin') and not has_doc_profile:
        return None

    reg_nos = set(local_patient_reg_nos_for_doctor_user(user))
    doc_profile = getattr(user, 'doctor_profile', None)
    doc_id = (getattr(doc_profile, 'doctor_id', None) or '').strip() if doc_profile else ''
    if doc_id:
        try:
            reg_nos.update(pat_reg_nos_for_hospital_doctor(doc_id))
        except Exception:
            pass

    return sorted(reg_nos)


def local_patient_reg_nos_for_doctor_user(user):
    """
    Return patient registration numbers locally linked to this doctor user via
    TherapyAllocation.allocated_by, PrescriptionScheduling.doctor, or
    DoctorPatientPreferenceAllowance.doctor.
    """
    local_patients = set()
    if not user or not getattr(user, 'is_authenticated', False):
        return local_patients
    try:
        from .models import (
            TherapyAllocation,
            PrescriptionScheduling,
            DoctorPatientPreferenceAllowance,
        )

        alloc_regs = TherapyAllocation.objects.filter(
            allocated_by=user
        ).values_list('patient__pat_reg_no', flat=True)
        local_patients.update(str(r).strip() for r in alloc_regs if r)

        ps_regs = PrescriptionScheduling.objects.filter(
            doctor=user
        ).values_list('patient__pat_reg_no', flat=True)
        local_patients.update(str(r).strip() for r in ps_regs if r)

        allow_regs = DoctorPatientPreferenceAllowance.objects.filter(
            doctor=user
        ).values_list('patient_reg_no', flat=True)
        local_patients.update(str(r).strip() for r in allow_regs if r)
    except Exception:
        pass
    return local_patients


import time

_last_hosp_lookup_failure = 0

def pat_reg_nos_for_hospital_doctor(doctor_id_str):
    global _last_hosp_lookup_failure
    if time.time() - _last_hosp_lookup_failure < 30:
        return []
    variants = doctor_code_string_variants(doctor_id_str)
    if not variants:
        return []
    reg_nos = set()

    def _add_rows(rows):
        for row in rows or []:
            if row and row[0] is not None:
                v = str(row[0]).strip()
                if v:
                    reg_nos.add(v)

    # dbo.Treatment resides in iptherapy_db (not therapy_db)
    if IP_THERAPY_DB_ALIAS in connections.databases:
        try:
            from MySql_Data_pull.models import Treatment
            qs = (
                Treatment.objects.using(IP_THERAPY_DB_ALIAS)
                .filter(Treat_Doc_Code__in=variants)
                .values_list('Pat_Reg_No', flat=True)
                .distinct()
            )
            for prn in qs:
                if prn is not None and str(prn).strip():
                    reg_nos.add(str(prn).strip())
        except Exception:
            pass

        try:
            ph = ','.join(['%s'] * len(variants))
            sql = f"""
                SELECT DISTINCT LTRIM(RTRIM(CAST(Pat_Reg_No AS NVARCHAR(50))))
                FROM dbo.Treatment
                WHERE Treat_Doc_Code IS NOT NULL
                  AND LTRIM(RTRIM(CAST(Treat_Doc_Code AS NVARCHAR(100)))) IN ({ph})
            """
            cursor = connections[IP_THERAPY_DB_ALIAS].cursor()
            cursor.execute(sql, variants)
            _add_rows(cursor.fetchall())
        except Exception:
            pass

    try:
        ph = ','.join(['%s'] * len(variants))
        int_variants = [int(v) for v in variants if v.isdigit()]
        if int_variants:
            iph = ','.join(['%s'] * len(int_variants))
            sql = f"""
                SELECT DISTINCT LTRIM(RTRIM(CAST(Pat_Reg_No AS NVARCHAR(50))))
                FROM dbo.Registration
                WHERE Doctcode IS NOT NULL
                  AND (
                        LTRIM(RTRIM(CAST(Doctcode AS NVARCHAR(100)))) IN ({ph})
                     OR Doctcode IN ({iph})
                  )
            """
            cursor = connections[EXTERNAL_DB_ALIAS].cursor()
            cursor.execute(sql, list(variants) + int_variants)
        else:
            sql = f"""
                SELECT DISTINCT LTRIM(RTRIM(CAST(Pat_Reg_No AS NVARCHAR(50))))
                FROM dbo.Registration
                WHERE Doctcode IS NOT NULL
                  AND LTRIM(RTRIM(CAST(Doctcode AS NVARCHAR(100)))) IN ({ph})
            """
            cursor = connections[EXTERNAL_DB_ALIAS].cursor()
            cursor.execute(sql, variants)
        _add_rows(cursor.fetchall())
    except Exception:
        _last_hosp_lookup_failure = time.time()

    return sorted(reg_nos, key=lambda x: (len(x), x))


def sample_treatment_doctor_codes(limit=30, sample_regs=5):
    """
    Top doctor codes by distinct patient count in Treatment, with sample Pat_Reg_No.
    Returns list of dicts: treat_doc_code, patient_count, sample_pat_reg_nos (list).
    """
    cursor = connections[EXTERNAL_DB_ALIAS].cursor()
    sql = f"""
        SELECT TOP ({int(limit)})
            LTRIM(RTRIM(CAST(Treat_Doc_Code AS NVARCHAR(100)))) AS doc_code,
            COUNT(DISTINCT Pat_Reg_No) AS prn_cnt
        FROM dbo.Treatment
        WHERE Treat_Doc_Code IS NOT NULL
          AND LTRIM(RTRIM(CAST(Treat_Doc_Code AS NVARCHAR(100)))) <> ''
          AND LTRIM(RTRIM(CAST(Treat_Doc_Code AS NVARCHAR(100)))) <> '0'
        GROUP BY LTRIM(RTRIM(CAST(Treat_Doc_Code AS NVARCHAR(100))))
        ORDER BY COUNT(DISTINCT Pat_Reg_No) DESC
    """
    cursor.execute(sql)
    rows = cursor.fetchall()
    out = []
    for doc_code, prn_cnt in rows:
        dc = (doc_code or '').strip()
        if not dc:
            continue
        samples = []
        try:
            n = max(1, min(int(sample_regs), 50))
            cursor.execute(
                f"""
                SELECT DISTINCT TOP ({n}) LTRIM(RTRIM(CAST(Pat_Reg_No AS NVARCHAR(50))))
                FROM dbo.Treatment
                WHERE LTRIM(RTRIM(CAST(Treat_Doc_Code AS NVARCHAR(100)))) = %s
                """,
                [dc],
            )
            samples = [r[0] for r in cursor.fetchall() if r and r[0]]
        except Exception:
            samples = []
        out.append({
            'treat_doc_code': dc,
            'patient_count': int(prn_cnt or 0),
            'sample_pat_reg_nos': samples,
        })
    return out


def sample_registration_doctcodes(limit=25, sample_regs=5):
    """Top Registration.Doctcode values by row count with sample Pat_Reg_No."""
    cursor = connections[EXTERNAL_DB_ALIAS].cursor()
    sql = f"""
        SELECT TOP ({int(limit)})
            LTRIM(RTRIM(CAST(Doctcode AS NVARCHAR(100)))) AS dc,
            COUNT(*) AS cnt
        FROM dbo.Registration
        WHERE Doctcode IS NOT NULL AND Doctcode <> 0
        GROUP BY LTRIM(RTRIM(CAST(Doctcode AS NVARCHAR(100))))
        ORDER BY COUNT(*) DESC
    """
    cursor.execute(sql)
    rows = cursor.fetchall()
    out = []
    for dc_raw, cnt in rows:
        dc = (dc_raw or '').strip()
        if not dc:
            continue
        samples = []
        try:
            n = max(1, min(int(sample_regs), 50))
            cursor.execute(
                f"""
                SELECT DISTINCT TOP ({n}) LTRIM(RTRIM(CAST(Pat_Reg_No AS NVARCHAR(50))))
                FROM dbo.Registration
                WHERE LTRIM(RTRIM(CAST(Doctcode AS NVARCHAR(100)))) = %s
                """,
                [dc],
            )
            samples = [r[0] for r in cursor.fetchall() if r and r[0]]
        except Exception:
            samples = []
        out.append({
            'doctcode': dc,
            'row_count': int(cnt or 0),
            'sample_pat_reg_nos': samples,
        })
    return out
