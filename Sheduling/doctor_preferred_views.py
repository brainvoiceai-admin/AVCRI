"""
Views and API endpoints for:
1. Doctor's Profile / Doctor View: My Patients (VIP & Repeated), Doctor Monthly Quota (max 5/month), Allowance toggle.
2. Scheduling Dashboard: Preferred Therapist Assignment for Allowed Patients (up to 7 therapists, primary/secondary bathing, week off display).
"""
import json
from datetime import datetime
from django.shortcuts import render, get_object_or_404
from django.http import JsonResponse
from django.contrib.auth.decorators import login_required
from django.views.decorators.http import require_http_methods
from django.utils import timezone
from django.db.models import Q
from django.core.exceptions import ValidationError

from authentication.decorators import module_access_required
from masters.models import (
    TherapistMaster, TherapistLeaveMaster, get_staying_room_display_number,
    get_doctor_monthly_quota, get_max_preferred_therapists
)
from Patient.models import Repeated_Visitors
from .models import (
    PatientSnapshot,
    DoctorPatientPreferenceAllowance,
    PatientPreferredTherapistRoster,
    TherapyAllocation,
)
from .preferred_therapist_service import (
    resolve_patient_vip_and_repeated,
    resolve_patients_vip_and_repeated_bulk,
    build_staying_room_lookup,
    resolve_staying_room_display_cached,
    resolve_local_treating_doctors_bulk,
    is_real_doctor_user,
    is_cottage_room,
    resolve_treating_doctor_for_patient,
    is_user_patient_treating_doctor,
    get_therapists_with_schedule_info,
    toggle_doctor_patient_allowance,
    save_preferred_therapist_roster,
    get_active_preferred_roster,
)
from .hospital_doctor_lookup import (
    pat_reg_nos_for_hospital_doctor,
    chunked_q_pat_reg_in,
    get_doctor_codes_for_user,
    doctor_code_string_variants,
)


@login_required
@module_access_required('doctor_patients_vip_repeated', fallback_roles=('doctor', 'admin', 'super_admin'))
def doctor_patients_vip_repeated_view(request):
    """
    Page in Doctor's Profile / Doctor Area:
    View all patients linked to the doctor with filter options for:
      - All Patients
      - VIP Patients
      - Repeated Patients
      - Allowed for Preferred Therapist
    Shows shared doctor team monthly quota (default 5 allowed patients across all doctors per calendar month)
    and remaining quota.
    """
    now = timezone.now()
    quota = DoctorPatientPreferenceAllowance.get_monthly_quota(year=now.year, month=now.month)

    context = {
        'dashboard_title': 'My Patients — VIP & Preferred Therapist Allocation',
        'quota': quota,
        'doctor_monthly_quota': quota['limit'],
        'current_month_name': now.strftime("%B %Y"),
        'user_role': getattr(request.user, 'role', ''),
        'doctor_name': request.user.get_full_name() or request.user.username,
    }
    return render(request, 'dashboards/doctorsAndHelpDesk/doctor_patients_vip_repeated.html', context)


@login_required
@module_access_required('doctor_patients_vip_repeated', fallback_roles=('doctor', 'admin', 'super_admin'))
@require_http_methods(["GET"])
def get_doctor_patients_vip_repeated_api(request):
    """
    API returning doctor's patients with VIP & Repeated status,
    allowance toggle status, and monthly quota.
    Query params:
      - filter: 'ALL', 'VIP', 'REPEATED', 'ALLOWED' (default 'ALL')
      - search: string query (name, reg no, room)
      - page: int (1-based)
      - page_size: int (default 25)
    """
    now = timezone.now()
    filter_type = request.GET.get('filter', 'ALL').upper()
    search_query = request.GET.get('search', '').strip().lower()

    try:
        page = max(1, int(request.GET.get('page', 1)))
        page_size = max(5, min(100, int(request.GET.get('page_size', 25))))
    except ValueError:
        page = 1
        page_size = 25

    # 1. Resolve doctor information and doctor codes
    doc_codes = set()
    my_patient_regs = set()
    is_doctor = (
        getattr(request.user, 'role', '') in ['doctor', 'doctor_admin'] or
        (hasattr(request.user, 'doctor_profile') and request.user.doctor_profile is not None)
    )
    is_admin = getattr(request.user, 'role', '') in ['admin', 'super_admin']

    if is_doctor:
        try:
            doc_codes = set(get_doctor_codes_for_user(request.user))
        except Exception:
            pass

        # Include patients prescribed by this doctor
        try:
            from .models import PrescriptionScheduling
            ps_regs = PrescriptionScheduling.objects.filter(doctor=request.user).values_list('patient__pat_reg_no', flat=True)
            my_patient_regs.update(str(r).strip() for r in ps_regs if r)
        except Exception:
            pass

        # Include patients allocated by this doctor
        alloc_regs = TherapyAllocation.objects.filter(allocated_by=request.user).values_list('patient__pat_reg_no', flat=True)
        my_patient_regs.update(str(r).strip() for r in alloc_regs if r)

    # Include patients already allowed by this doctor
    allow_regs = DoctorPatientPreferenceAllowance.objects.filter(
        doctor=request.user,
        year=now.year,
        month=now.month
    ).values_list('patient_reg_no', flat=True)
    my_patient_regs.update(str(r).strip() for r in allow_regs if r)

    from final_allocation import is_patient_active as _fa_is_patient_active
    from allocation_engine.core.primitives.patient_utils import (
        is_patient_active as _prim_is_patient_active,
        get_active_patient_status_map,
    )

    is_active_fn_mocked = (
        (_fa_is_patient_active is not _prim_is_patient_active) or
        hasattr(_fa_is_patient_active, 'assert_called') or
        hasattr(_prim_is_patient_active, 'assert_called')
    )

    staying_room_lookup = build_staying_room_lookup()
    by_number_rooms = staying_room_lookup[0]

    # Preload active allocations for today / ongoing
    active_alloc_regs = set(
        str(r).strip() for r in TherapyAllocation.objects.filter(
            to_date__gte=now.date(),
            status__in=['draft', 'allocated']
        ).values_list('patient__pat_reg_no', flat=True) if r
    )

    # Precompute logged-in doctor's code variants once for O(1) strict code-only matching
    doc_code_variants_set = set(doc_codes)
    for dc in list(doc_codes):
        doc_code_variants_set.update(doctor_code_string_variants(dc))
    user_doc_id = str(getattr(getattr(request.user, 'doctor_profile', None), 'doctor_id', '') or '').strip()
    if user_doc_id:
        doc_code_variants_set.update(doctor_code_string_variants(user_doc_id))

    def _matches_resolved_doc(u_res, c_res, n_res):
        if u_res and u_res.id == request.user.id:
            return True
        if c_res:
            c_vars = set(doctor_code_string_variants(str(c_res).strip()))
            if c_vars & doc_code_variants_set:
                return True
        return False

    # Helper function to check if a patient belongs to this doctor using preloaded data
    def patient_belongs_to_doctor(reg_no, doctcode=None, local_doc_map=None):
        if is_admin:
            return True
        if not is_doctor:
            return False
        # 1. Direct doctcode check: if patient has assigned doctor in hospital DB
        if doctcode:
            dc_clean = str(doctcode).split('.')[0].strip()
            if dc_clean in doc_code_variants_set:
                return True
            if dc_clean.isdigit() and str(int(dc_clean)) in doc_code_variants_set:
                return True
            if set(doctor_code_string_variants(dc_clean)) & doc_code_variants_set:
                return True

        # 2. Check local records created/assigned to this doctor
        if reg_no in my_patient_regs:
            return True

        # 3. If hospital DB explicitly assigned a different doctcode, skip expensive fallback
        if doctcode:
            return False

        # 4. Bulk-resolved local treating doctor check
        if local_doc_map is not None:
            u_res, c_res, n_res = local_doc_map.get(reg_no, (None, None, "Not Assigned"))
            return _matches_resolved_doc(u_res, c_res, n_res)

        return is_user_patient_treating_doctor(request.user, reg_no)

    # 2. Bulk fetch active admitted IP patients and their doctors from therapy_db
    active_hospital_regs = {}
    active_doc_cache = {}
    try:
        from MySql_Data_pull.models import Registration, doctor_master
        # pat_status='Y' strictly filters ONLY currently admitted active IP patients!
        reg_qs = Registration.objects.using('therapy_db').filter(pat_status='Y')

        for r in reg_qs.values('pat_reg_no', 'pat_name', 'pat_room_no', 'pat_age', 'pat_sex', 'doctcode', 'dct_team'):
            r_reg = str(r['pat_reg_no']).strip()
            active_hospital_regs[r_reg] = r
            if r.get('doctcode'):
                dc = str(r['doctcode']).split('.')[0].strip()
                if dc:
                    active_doc_cache[dc] = None

        if active_doc_cache:
            doc_search = list(active_doc_cache.keys()) + [k.zfill(4) for k in active_doc_cache.keys() if k.isdigit()]
            for dm in doctor_master.objects.using('therapy_db').filter(Doct_Code__in=doc_search):
                d_name = dm.Doct_Name.strip() if dm.Doct_Name else ''
                if d_name and not d_name.lower().startswith(('dr', 'vaidya')):
                    d_name = f"Dr. {d_name}"
                code_key = str(dm.Doct_Code).strip()
                active_doc_cache[code_key] = d_name
                if code_key.isdigit():
                    active_doc_cache[str(int(code_key))] = d_name
    except Exception:
        # Hospital DB offline / unreachable (falls back to active PatientSnapshot)
        pass

    # 3. Build active patient list (STRICTLY ACTIVE ONLY!)
    seen_regs = set()
    patient_snapshots = []
    local_doc_map = {}

    # Case A: Hospital DB is reachable and returned active patients
    if active_hospital_regs:
        # Collect regs needing local doctor fallback (missing doctcode when doctor user is filtering)
        if is_doctor and not is_admin:
            missing_dc_regs = [
                r_reg for r_reg, h_data in active_hospital_regs.items()
                if not h_data.get('doctcode') and r_reg not in my_patient_regs
            ]
            if missing_dc_regs:
                local_doc_map.update(resolve_local_treating_doctors_bulk(missing_dc_regs))

        # Pre-filter belonging patients BEFORE fetching PatientSnapshot to keep query minimal
        matching_regs = []
        for r_reg, h_data in active_hospital_regs.items():
            if is_doctor and not is_admin:
                if not patient_belongs_to_doctor(r_reg, h_data.get('doctcode'), local_doc_map=local_doc_map):
                    continue
            matching_regs.append(r_reg)

        existing_snaps = (
            {
                str(ps.pat_reg_no).strip(): ps
                for ps in PatientSnapshot.objects.filter(chunked_q_pat_reg_in(matching_regs, 'pat_reg_no'))
            }
            if matching_regs else {}
        )
        for r_reg in matching_regs:
            if r_reg in seen_regs:
                continue
            h_data = active_hospital_regs[r_reg]
            seen_regs.add(r_reg)

            raw_room = str(h_data.get('pat_room_no') or '').strip()
            room_norm = resolve_staying_room_display_cached(raw_room, by_number_rooms) or raw_room

            snap = existing_snaps.get(r_reg)
            if not snap:
                snap = PatientSnapshot(
                    pat_reg_no=r_reg,
                    pat_name=h_data.get('pat_name') or f"Patient {r_reg}",
                    pat_room_no=room_norm,
                    pat_age=str(h_data.get('pat_age') or ''),
                    pat_sex=str(h_data.get('pat_sex') or ''),
                )
            else:
                if room_norm:
                    snap.pat_room_no = room_norm
                if h_data.get('pat_name'):
                    snap.pat_name = h_data['pat_name']
                if h_data.get('pat_age'):
                    snap.pat_age = str(h_data['pat_age'])
                if h_data.get('pat_sex'):
                    snap.pat_sex = str(h_data['pat_sex'])
            patient_snapshots.append(snap)

    # Case B: Offline mode or test environment
    if not active_hospital_regs:
        base_qs = PatientSnapshot.objects.filter(
            Q(pat_reg_no__in=active_alloc_regs) | ~Q(pat_room_no__isnull=True)
        ).exclude(pat_room_no='').exclude(pat_room_no__iexact='N/A').exclude(pat_room_no__iexact='None').exclude(pat_room_no='0')

        if is_doctor and not is_admin and my_patient_regs:
            doc_local_snaps = list(base_qs.filter(chunked_q_pat_reg_in(list(my_patient_regs), 'pat_reg_no')))
            found_regs = {str(ps.pat_reg_no).strip() for ps in doc_local_snaps}
            missing_regs = list(my_patient_regs - found_regs)
            if missing_regs:
                active_map = (
                    {mr: _fa_is_patient_active(mr) for mr in missing_regs}
                    if is_active_fn_mocked else get_active_patient_status_map(missing_regs)
                )
                for mr in missing_regs:
                    if active_map.get(mr, True):
                        doc_local_snaps.append(PatientSnapshot(pat_reg_no=mr, pat_name=f"Patient {mr}", pat_room_no='Active'))
            candidates = doc_local_snaps
        else:
            candidates = list(base_qs.order_by('-updated_at')[:150])

        cand_regs = [str(ps.pat_reg_no).strip() for ps in candidates if ps.pat_reg_no]
        if cand_regs:
            if is_active_fn_mocked:
                cand_active_map = {r: _fa_is_patient_active(r) for r in cand_regs}
            else:
                cand_active_map = get_active_patient_status_map(cand_regs)
        else:
            cand_active_map = {}

        if is_doctor and not is_admin:
            need_doc_check = [r for r in cand_regs if r not in my_patient_regs]
            if need_doc_check:
                local_doc_map.update(resolve_local_treating_doctors_bulk(need_doc_check))

        for ps in candidates:
            r_reg = str(ps.pat_reg_no).strip()
            if r_reg in seen_regs:
                continue
            if not cand_active_map.get(r_reg, True):
                continue
            if is_doctor and not is_admin and not patient_belongs_to_doctor(r_reg, local_doc_map=local_doc_map):
                continue
            seen_regs.add(r_reg)
            patient_snapshots.append(ps)

    # Include any active patients locally allocated/prescribed/allowed by this doctor
    if is_doctor and not is_admin and my_patient_regs:
        missing_my_regs = [mr for mr in (my_patient_regs - seen_regs)]
        if missing_my_regs:
            if is_active_fn_mocked:
                miss_active_map = {mr: _fa_is_patient_active(mr) for mr in missing_my_regs}
            else:
                miss_active_map = get_active_patient_status_map(missing_my_regs)

            miss_snaps_map = {
                str(ps.pat_reg_no).strip(): ps
                for ps in PatientSnapshot.objects.filter(chunked_q_pat_reg_in(missing_my_regs, 'pat_reg_no'))
            }
            for mr in missing_my_regs:
                if miss_active_map.get(mr, True) and patient_belongs_to_doctor(mr, local_doc_map=local_doc_map):
                    ps = miss_snaps_map.get(mr)
                    if ps and ps.pat_room_no and str(ps.pat_room_no).upper() not in ['N/A', 'NONE', '0', '']:
                        seen_regs.add(mr)
                        patient_snapshots.append(ps)
                    elif mr in active_alloc_regs:
                        seen_regs.add(mr)
                        patient_snapshots.append(ps or PatientSnapshot(pat_reg_no=mr, pat_name=f"Patient {mr}", pat_room_no='Active'))

    # Preload active allowances for this month (across doctor team)
    active_allowances = {
        a.patient_reg_no: a
        for a in DoctorPatientPreferenceAllowance.objects.filter(
            year=now.year,
            month=now.month,
            is_active=True
        )
    }

    # Preload rosters
    rosters_map = {
        r.patient_reg_no: r
        for r in PatientPreferredTherapistRoster.objects.filter(is_active=True)
    }

    # Bulk-resolve VIP / Repeated / Cottage flags for all active patients in O(1) queries
    room_by_reg = {}
    all_snap_regs = []
    for ps in patient_snapshots:
        reg_no = str(ps.pat_reg_no or '').strip()
        if reg_no:
            all_snap_regs.append(reg_no)
            h_row = active_hospital_regs.get(reg_no)
            raw_room = (h_row.get('pat_room_no') if h_row else None) or ps.pat_room_no
            if raw_room:
                room_by_reg[reg_no] = raw_room

    vip_rep_map = resolve_patients_vip_and_repeated_bulk(
        all_snap_regs,
        room_by_reg=room_by_reg,
        staying_room_lookup=staying_room_lookup,
    )

    # Process and filter patients
    patient_items = []
    vip_count = 0
    cottage_repeated_count = 0
    allowed_count = 0
    preferred_allowed_count = 0
    unpreferred_allowed_count = 0
    total_active_count = 0

    for ps in patient_snapshots:
        reg_no = str(ps.pat_reg_no or '').strip()
        name = ps.pat_name or f"Patient {reg_no}"
        room = resolve_staying_room_display_cached(ps.pat_room_no, by_number_rooms) if ps.pat_room_no else ''
        gender = ps.pat_sex or '—'
        age = ps.pat_age or '—'

        # If data present in active_hospital_regs, update details
        h_row = active_hospital_regs.get(reg_no)
        if h_row:
            name = h_row.get('pat_name') or name
            age = str(h_row.get('pat_age') or age)
            gender = h_row.get('pat_sex') or gender
            if h_row.get('pat_room_no'):
                raw_h_room = str(h_row['pat_room_no']).strip()
                room = resolve_staying_room_display_cached(raw_h_room, by_number_rooms) or raw_h_room

        # Strictly exclude patients with N/A room and no active allocation
        has_alloc = reg_no in active_alloc_regs
        is_my_doc_pat = bool(is_doctor and not is_admin and (
            (h_row and str(h_row.get('doctcode') or '').split('.')[0].strip() in doc_code_variants_set) or
            reg_no in my_patient_regs
        ))
        if (not room or str(room).strip().upper() in ['N/A', 'NONE', '0', '']) and not has_alloc and not is_my_doc_pat:
            continue

        if getattr(request.user, 'role', '') == 'super_admin':
            is_treating_doctor = True
        elif is_doctor and not is_admin:
            dc_val = h_row.get('doctcode') if h_row else None
            if not patient_belongs_to_doctor(reg_no, dc_val, local_doc_map=local_doc_map):
                continue
            is_treating_doctor = True
        elif is_doctor:
            dc_val = h_row.get('doctcode') if h_row else None
            is_treating_doctor = patient_belongs_to_doctor(reg_no, dc_val, local_doc_map=local_doc_map)
        else:
            is_treating_doctor = True

        total_active_count += 1

        vip_rep = vip_rep_map.get(reg_no) or {
            'is_vip': False,
            'is_repeated': False,
            'is_cottage': False,
            'is_cottage_repeated': False,
            'is_eligible': True,
            'total_visits': 1,
        }
        is_vip = vip_rep['is_vip']
        is_repeated = vip_rep['is_repeated']
        is_cottage = vip_rep['is_cottage']
        is_cottage_repeated = vip_rep['is_cottage_repeated']
        is_eligible = vip_rep['is_eligible']
        total_visits = vip_rep['total_visits']

        if is_vip:
            vip_count += 1
        if is_cottage_repeated:
            cottage_repeated_count += 1

        al_obj = active_allowances.get(reg_no)
        is_allowed = bool(al_obj and al_obj.is_active)
        allow_preferred = bool(al_obj and al_obj.is_active and al_obj.allow_preferred)
        allow_unpreferred = bool(al_obj and al_obj.is_active and al_obj.allow_unpreferred)

        if is_allowed:
            allowed_count += 1
        if allow_preferred:
            preferred_allowed_count += 1
        if allow_unpreferred:
            unpreferred_allowed_count += 1

        roster_obj = rosters_map.get(reg_no)
        has_roster = bool(roster_obj and (roster_obj.therapist_codes or roster_obj.unpreferred_therapist_codes))
        roster_pref_count = len(roster_obj.therapist_codes) if roster_obj and roster_obj.therapist_codes else 0
        roster_unpref_count = len(roster_obj.unpreferred_therapist_codes) if roster_obj and roster_obj.unpreferred_therapist_codes else 0
        roster_therapist_count = roster_pref_count

        # Filter criteria:
        if filter_type == 'VIP' and not is_vip:
            continue
        if filter_type in ['REPEATED', 'COTTAGE_REPEATED'] and not is_cottage_repeated:
            continue
        if filter_type == 'ALLOWED' and not is_allowed:
            continue
        if filter_type == 'PREFERRED' and not allow_preferred:
            continue
        if filter_type == 'UNPREFERRED' and not allow_unpreferred:
            continue

        # Search filter
        if search_query:
            match_name = search_query in name.lower()
            match_reg = search_query in reg_no.lower()
            match_room = search_query in str(room).lower()
            if not (match_name or match_reg or match_room):
                continue

        # Resolve Treating Doctor Name & Code from pre-fetched hospital cache when available
        doc_code = ''
        doc_name = ''
        if h_row and h_row.get('doctcode'):
            dc_clean = str(h_row['doctcode']).split('.')[0].strip()
            doc_code = dc_clean
            doc_name = active_doc_cache.get(dc_clean) or active_doc_cache.get(dc_clean.zfill(4)) or ''

        patient_items.append({
            'patient_reg_no': reg_no,
            'patient_name': name,
            'patient_age': age,
            'patient_gender': gender,
            'room_no': room,
            'is_vip': is_vip,
            'is_repeated': is_repeated,
            'is_cottage': is_cottage,
            'is_cottage_repeated': is_cottage_repeated,
            'is_eligible': is_eligible,
            'total_visits': total_visits,
            'is_allowed': is_allowed,
            'allow_preferred': allow_preferred,
            'allow_unpreferred': allow_unpreferred,
            'has_roster': has_roster,
            'roster_therapist_count': roster_therapist_count,
            'roster_pref_count': roster_pref_count,
            'roster_unpref_count': roster_unpref_count,
            'allowance_id': al_obj.id if is_allowed else None,
            'treating_doctor_name': doc_name,
            'treating_doctor_code': doc_code,
            'is_treating_doctor': is_treating_doctor,
        })

    # Pagination
    total_matching = len(patient_items)
    start_idx = (page - 1) * page_size
    end_idx = start_idx + page_size
    paged_items = patient_items[start_idx:end_idx]

    # Bulk-resolve treating doctor info ONLY for paged items that still need it
    paged_missing_regs = [
        item['patient_reg_no'] for item in paged_items
        if (not item['treating_doctor_name'] or item['treating_doctor_name'] == "Not Assigned")
        and item['patient_reg_no'] not in local_doc_map
    ]
    if paged_missing_regs:
        local_doc_map.update(resolve_local_treating_doctors_bulk(paged_missing_regs))

    for item in paged_items:
        doc_name = item['treating_doctor_name']
        doc_code = item['treating_doctor_code']
        if not doc_name or doc_name == "Not Assigned":
            _, c_res, n_res = local_doc_map.get(item['patient_reg_no'], (None, None, "Not Assigned"))
            doc_code = c_res or doc_code
            doc_name = n_res or doc_name

        if doc_name and not doc_name.lower().startswith(('dr', 'vaidya')) and doc_name != "Not Assigned":
            doc_name = f"Dr. {doc_name}"

        item['treating_doctor_name'] = (
            doc_name if (doc_name and doc_name != 'Not Assigned')
            else (f"Dr. {doc_code}" if doc_code else 'Not Assigned')
        )
        item['treating_doctor_code'] = doc_code or ''

    quota = DoctorPatientPreferenceAllowance.get_monthly_quota(year=now.year, month=now.month)

    return JsonResponse({
        'status': 'success',
        'patients': paged_items,
        'total': total_matching,
        'page': page,
        'page_size': page_size,
        'total_pages': max(1, (total_matching + page_size - 1) // page_size),
        'quota': quota,
        'counts': {
            'all': total_active_count,
            'vip': vip_count,
            'repeated': cottage_repeated_count,
            'allowed': allowed_count,
            'preferred': preferred_allowed_count,
            'unpreferred': unpreferred_allowed_count,
        }
    })





@login_required
@module_access_required('doctor_patients_vip_repeated', fallback_roles=('doctor', 'admin', 'super_admin'))
@require_http_methods(["POST"])
def toggle_doctor_patient_allowance_api(request):
    """
    API for Doctor to mark / unmark a patient as allowed for preferred therapist assignment
    and/or unpreferred therapist exclusion.
    Enforces shared doctor team monthly quota of 5 patients ONLY for preferred allowances.
    Unpreferred allowances are unlimited.
    """
    try:
        data = json.loads(request.body.decode('utf-8'))
    except Exception:
        return JsonResponse({'status': 'error', 'message': 'Invalid JSON data'}, status=400)

    patient_reg_no = data.get('patient_reg_no')
    patient_name = data.get('patient_name', '')
    notes = data.get('notes', '')
    room_no = data.get('room_no', None)
    allow_preferred = data.get('allow_preferred')
    allow_unpreferred = data.get('allow_unpreferred')
    action = data.get('action')

    if not patient_reg_no:
        return JsonResponse({'status': 'error', 'message': 'Patient registration number is required'}, status=400)

    result = toggle_doctor_patient_allowance(
        doctor_user=request.user,
        patient_reg_no=patient_reg_no,
        patient_name=patient_name,
        notes=notes,
        room_no=room_no,
        allow_preferred=allow_preferred,
        allow_unpreferred=allow_unpreferred,
        action=action
    )

    if result.get('status') == 'not_treating_doctor':
        return JsonResponse({
            'status': 'error',
            'error_type': 'not_treating_doctor',
            'message': result.get('error'),
            'quota': result.get('quota')
        }, status=403)

    if result.get('status') == 'ineligible':
        return JsonResponse({
            'status': 'error',
            'error_type': 'ineligible',
            'message': result.get('error'),
            'quota': result.get('quota')
        }, status=400)

    if result.get('status') == 'quota_exceeded':
        return JsonResponse({
            'status': 'error',
            'error_type': 'quota_exceeded',
            'message': result.get('error'),
            'quota': result.get('quota')
        }, status=400)

    return JsonResponse({
        'status': 'success',
        'is_allowed': result.get('is_allowed'),
        'allow_preferred': result.get('allow_preferred'),
        'allow_unpreferred': result.get('allow_unpreferred'),
        'message': result.get('message'),
        'quota': result.get('quota')
    })


def _is_scoped_doctor_user(user):
    """
    Return True when `user` is a doctor (and NOT admin/super_admin), so the
    Therapist Preference & Exclusion Assignment page shows only their patients.
    """
    if not user or not getattr(user, 'is_authenticated', False):
        return False
    role = getattr(user, 'role', '')
    if role in ('admin', 'super_admin'):
        return False
    return (role in ('doctor', 'doctor_admin')) or (
        hasattr(user, 'doctor_profile') and user.doctor_profile is not None
    )


def _filter_allowances_for_doctor_user(allowances, user):
    """
    Bulk-filter active DoctorPatientPreferenceAllowance records so a logged-in doctor
    only sees their own patients (including patients allowed on their behalf by Super Admin).
    Admins, super_admins, and scheduling staff see all records with zero extra queries.
    """
    if not allowances or not _is_scoped_doctor_user(user):
        return allowances

    doc_codes = set(get_doctor_codes_for_user(user))
    doc_code_variants_set = set(doc_codes)
    user_doc_id = str(getattr(getattr(user, 'doctor_profile', None), 'doctor_id', '') or '').strip()
    if user_doc_id:
        doc_code_variants_set.update(doctor_code_string_variants(user_doc_id))

    reg_nos = [str(al.patient_reg_no).strip() for al in allowances if getattr(al, 'patient_reg_no', None)]
    if not reg_nos:
        return []

    # 1. Bulk hospital Registration.doctcode lookup (top authority in resolve_treating_doctor_for_patient)
    hosp_doctcode_by_reg = {}
    int_regs = []
    for reg_no in reg_nos:
        d = ''.join(ch for ch in str(reg_no) if ch.isdigit())
        if d:
            int_regs.append(int(d))
    if int_regs:
        try:
            from MySql_Data_pull.models import Registration
            for row in Registration.objects.using('therapy_db').filter(
                pat_reg_no__in=int_regs
            ).values('pat_reg_no', 'doctcode'):
                dc_raw = row.get('doctcode')
                if dc_raw is not None:
                    dc_clean = str(dc_raw).split('.')[0].strip()
                    if dc_clean and dc_clean != '0':
                        hosp_doctcode_by_reg[str(row['pat_reg_no']).strip()] = dc_clean
        except Exception:
            pass

    # Collect reg_nos that do NOT have a Registration.doctcode to inspect Treatment / local records in bulk
    unresolved_regs = []
    for reg_no in reg_nos:
        d = ''.join(ch for ch in str(reg_no) if ch.isdigit())
        if not (hosp_doctcode_by_reg.get(reg_no) or (d and hosp_doctcode_by_reg.get(d))):
            unresolved_regs.append(reg_no)

    hosp_treatment_regs = set()
    my_local_regs = set()
    local_doc_map = {}

    if unresolved_regs:
        if user_doc_id:
            try:
                hosp_treatment_regs = {str(r).strip() for r in pat_reg_nos_for_hospital_doctor(user_doc_id) if r}
            except Exception:
                hosp_treatment_regs = set()

        try:
            from .models import PrescriptionScheduling
            for r in PrescriptionScheduling.objects.filter(
                chunked_q_pat_reg_in(unresolved_regs, 'patient__pat_reg_no'),
                doctor=user,
            ).values_list('patient__pat_reg_no', flat=True):
                if r:
                    my_local_regs.add(str(r).strip())
            for r in PrescriptionScheduling.objects.filter(
                chunked_q_pat_reg_in(unresolved_regs, 'allocation__patient__pat_reg_no'),
                doctor=user,
            ).values_list('allocation__patient__pat_reg_no', flat=True):
                if r:
                    my_local_regs.add(str(r).strip())
        except Exception:
            pass

        try:
            for r in TherapyAllocation.objects.filter(
                chunked_q_pat_reg_in(unresolved_regs, 'patient__pat_reg_no'),
                allocated_by=user,
            ).values_list('patient__pat_reg_no', flat=True):
                if r:
                    my_local_regs.add(str(r).strip())
        except Exception:
            pass

        remaining_local = [r for r in unresolved_regs if r not in my_local_regs and r not in hosp_treatment_regs]
        if remaining_local:
            try:
                local_doc_map = resolve_local_treating_doctors_bulk(remaining_local)
            except Exception:
                local_doc_map = {}

    filtered = []
    for al in allowances:
        reg_no = str(getattr(al, 'patient_reg_no', '') or '').strip()
        if not reg_no:
            continue
        d = ''.join(ch for ch in reg_no if ch.isdigit())
        hosp_dc = hosp_doctcode_by_reg.get(reg_no) or (hosp_doctcode_by_reg.get(d) if d else None)

        if hosp_dc:
            if set(doctor_code_string_variants(hosp_dc)) & doc_code_variants_set:
                filtered.append(al)
            continue

        if al.doctor_id == user.id:
            filtered.append(al)
            continue

        if al.doctor_code and doc_code_variants_set:
            if set(doctor_code_string_variants(al.doctor_code)) & doc_code_variants_set:
                filtered.append(al)
                continue

        if reg_no in hosp_treatment_regs or (d and d in hosp_treatment_regs):
            filtered.append(al)
            continue

        if reg_no in my_local_regs or (d and d in my_local_regs):
            filtered.append(al)
            continue

        u_res, c_res, _ = local_doc_map.get(reg_no, (None, None, None))
        if u_res and u_res.id == user.id:
            filtered.append(al)
            continue
        if c_res and doc_code_variants_set and (set(doctor_code_string_variants(c_res)) & doc_code_variants_set):
            filtered.append(al)
            continue

    return filtered


@login_required
@module_access_required('scheduling_preferred_therapists', fallback_roles=('scheduling_staff', 'admin', 'doctor'))
def scheduling_preferred_therapists_view(request):
    """
    Scheduling Dashboard Page:
    Shows ONLY the patients that have been allowed by their doctor
    to receive preferred therapist assignment. When a doctor logs in, scopes
    the list and counts to only that doctor's patients.
    Allows marking up to 7 therapists, designating 1 Primary and 1 Secondary Bathing Therapist.
    Displays week offs for all therapists.
    """
    now = timezone.now()
    is_scoped_doc = _is_scoped_doctor_user(request.user)
    all_active_allowances_qs = DoctorPatientPreferenceAllowance.objects.filter(is_active=True)
    if is_scoped_doc:
        all_active_allowances_qs = all_active_allowances_qs.select_related('doctor', 'doctor__doctor_profile')
    all_active_allowances = list(all_active_allowances_qs)
    all_active_rosters = list(PatientPreferredTherapistRoster.objects.filter(is_active=True))
    quota = DoctorPatientPreferenceAllowance.get_monthly_quota(
        year=now.year,
        month=now.month,
        active_allowances=all_active_allowances,
        active_rosters=all_active_rosters,
    )
    visible_allowances = _filter_allowances_for_doctor_user(all_active_allowances, request.user)
    visible_regs = {str(a.patient_reg_no).strip() for a in visible_allowances if a.patient_reg_no}
    allowed_count = sum(1 for a in visible_allowances if a.is_active)
    if is_scoped_doc:
        roster_count = sum(
            1 for r in all_active_rosters
            if r.is_active and str(r.patient_reg_no).strip() in visible_regs
        )
    else:
        roster_count = sum(1 for r in all_active_rosters if r.is_active)

    context = {
        'dashboard_title': 'Preferred Therapist Assignment — Allowed Patients',
        'allowed_count': allowed_count,
        'roster_count': roster_count,
        'pending_count': max(0, allowed_count - roster_count),
        'quota': quota,
        'user_role': getattr(request.user, 'role', ''),
        'is_scoped_doctor': is_scoped_doc,
        'max_preferred_therapists': quota.get('max_preferred_therapists', 7),
    }
    return render(request, 'dashboards/scheduling/preferred_therapist_assignment.html', context)


@login_required
@module_access_required('scheduling_preferred_therapists', fallback_roles=('scheduling_staff', 'admin', 'doctor'))
@require_http_methods(["GET"])
def get_allowed_patients_preferred_therapists_api(request):
    """
    API returning ONLY patients allowed by their doctor for preferred therapist assignment.
    When a doctor logs in, returns ONLY that doctor's patients.
    Includes current roster details, primary and secondary bathing therapists.
    """
    now = timezone.now()
    status_filter = request.GET.get('status', 'ALL').upper()
    search_query = request.GET.get('search', '').strip().lower()

    # Query only active allowances
    allowances_qs = DoctorPatientPreferenceAllowance.objects.filter(is_active=True).select_related(
        'doctor', 'doctor__doctor_profile'
    )
    allowances = _filter_allowances_for_doctor_user(
        list(allowances_qs.order_by('-updated_at')),
        request.user,
    )

    patient_records = []
    configured_count = 0
    pending_count = 0

    if not allowances:
        quota = DoctorPatientPreferenceAllowance.get_monthly_quota(year=now.year, month=now.month)
        return JsonResponse({
            'status': 'success',
            'patients': patient_records,
            'quota': quota,
            'counts': {
                'total_allowed': 0,
                'configured': 0,
                'pending': 0,
            }
        })

    reg_nos = [str(al.patient_reg_no).strip() for al in allowances if al.patient_reg_no]
    staying_room_lookup = build_staying_room_lookup()
    by_number_rooms = staying_room_lookup[0]

    snapshots_map = {
        str(ps.pat_reg_no).strip(): ps
        for ps in PatientSnapshot.objects.filter(chunked_q_pat_reg_in(reg_nos, 'pat_reg_no'))
    }

    # Bulk-fetch missing gender/age from hospital DB if any snapshot lacks them
    hospital_meta_map = {}
    missing_int_regs = []
    for reg_no in reg_nos:
        ps = snapshots_map.get(reg_no)
        if not ps or not ps.pat_sex or not ps.pat_age:
            d = ''.join(ch for ch in str(reg_no) if ch.isdigit())
            if d:
                missing_int_regs.append(int(d))
    if missing_int_regs:
        try:
            from MySql_Data_pull.models import Registration
            for row in Registration.objects.using('therapy_db').filter(
                pat_reg_no__in=missing_int_regs
            ).values('pat_reg_no', 'pat_sex', 'pat_age'):
                hospital_meta_map[str(row['pat_reg_no']).strip()] = row
        except Exception:
            pass

    room_by_reg = {
        reg_no: ps.pat_room_no
        for reg_no, ps in snapshots_map.items()
        if ps.pat_room_no
    }
    vip_rep_map = resolve_patients_vip_and_repeated_bulk(
        reg_nos,
        room_by_reg=room_by_reg,
        staying_room_lookup=staying_room_lookup,
    )

    rosters_map = {
        str(r.patient_reg_no).strip(): r
        for r in PatientPreferredTherapistRoster.objects.filter(
            chunked_q_pat_reg_in(reg_nos, 'patient_reg_no'),
            is_active=True,
        ).select_related('configured_by')
    }

    # Bulk-load all referenced therapists and their active leaves in one prefetch
    all_therapist_codes = set()
    all_therapist_ids = set()
    for r in rosters_map.values():
        all_therapist_codes.update(c for c in (r.therapist_codes or []) if c)
        all_therapist_codes.update(c for c in (r.unpreferred_therapist_codes or []) if c)
        if r.primary_bathing_code:
            all_therapist_codes.add(r.primary_bathing_code)
        if r.secondary_bathing_code:
            all_therapist_codes.add(r.secondary_bathing_code)
        if r.primary_bathing_therapist_id:
            all_therapist_ids.add(r.primary_bathing_therapist_id)
        if r.secondary_bathing_therapist_id:
            all_therapist_ids.add(r.secondary_bathing_therapist_id)

    therapists_by_code = {}
    therapists_by_id = {}
    if all_therapist_codes or all_therapist_ids:
        t_q = Q()
        if all_therapist_codes:
            t_q |= Q(therapist_code__in=list(all_therapist_codes))
        if all_therapist_ids:
            t_q |= Q(id__in=list(all_therapist_ids))
        for t in TherapistMaster.objects.filter(t_q).select_related('therapist_grade').prefetch_related('leaves'):
            therapists_by_code[t.therapist_code] = t
            therapists_by_id[t.id] = t

    from allocation_engine.core.primitives.patient_utils import resolve_desired_gender

    def _active_week_off_str(t_obj):
        leaves = [l for l in t_obj.leaves.all() if l.is_active]
        return ", ".join(l.leave_day_name for l in leaves if l.leave_day_name) or "None"

    def _is_doctor_allowance(al_obj):
        al_u = getattr(al_obj, 'doctor', None)
        return bool(getattr(al_obj, 'doctor_code', None)) or (al_u is not None and is_real_doctor_user(al_u))

    # For allowances granted by non-doctors (e.g. Super Admin), resolve each patient's actual Treating Doctor in bulk
    non_doc_regs = [
        str(al.patient_reg_no).strip()
        for al in allowances
        if getattr(al, 'patient_reg_no', None) and not _is_doctor_allowance(al)
    ]
    resolved_treating_doc_by_reg = {}
    if non_doc_regs:
        found_code_by_reg = {}
        non_doc_int_regs = []
        for rn in non_doc_regs:
            d = ''.join(ch for ch in rn if ch.isdigit())
            if d:
                non_doc_int_regs.append(int(d))
        if non_doc_int_regs:
            try:
                from MySql_Data_pull.models import Registration
                for row in Registration.objects.using('therapy_db').filter(
                    pat_reg_no__in=non_doc_int_regs
                ).values('pat_reg_no', 'doctcode'):
                    dc_raw = row.get('doctcode')
                    if dc_raw is not None:
                        dc_clean = str(dc_raw).split('.')[0].strip()
                        if dc_clean and dc_clean != '0':
                            found_code_by_reg[str(row['pat_reg_no']).strip()] = dc_clean
            except Exception:
                pass

        # Fallback to Treatment.Treat_Doc_Code in bulk for patients without Registration.doctcode
        missing_treat_regs = []
        for rn in non_doc_regs:
            d = ''.join(ch for ch in rn if ch.isdigit())
            if not (found_code_by_reg.get(rn) or (d and found_code_by_reg.get(d))):
                missing_treat_regs.append(rn)
        if missing_treat_regs:
            treat_variants = []
            var_to_orig = {}
            for rn in missing_treat_regs:
                d = ''.join(ch for ch in rn if ch.isdigit())
                cand_list = [rn]
                if d:
                    cand_list.extend([d, d.zfill(4), d.zfill(5), d.zfill(6)])
                for cand in cand_list:
                    if cand not in var_to_orig:
                        var_to_orig[cand] = rn
                        treat_variants.append(cand)
            if treat_variants:
                try:
                    from MySql_Data_pull.models import Treatment
                    for row in (
                        Treatment.objects.using('iptherapy_db')
                        .filter(Pat_Reg_No__in=treat_variants)
                        .exclude(Treat_Doc_Code__isnull=True)
                        .order_by('-DOA')
                        .values('Pat_Reg_No', 'Treat_Doc_Code')
                    ):
                        pat_key = str(row.get('Pat_Reg_No') or '').strip()
                        orig_rn = var_to_orig.get(pat_key) or pat_key
                        dc_raw = row.get('Treat_Doc_Code')
                        if dc_raw is not None and orig_rn not in found_code_by_reg:
                            dc_clean = str(dc_raw).split('.')[0].strip()
                            if dc_clean and dc_clean != '0':
                                found_code_by_reg[orig_rn] = dc_clean
                except Exception:
                    pass

        if found_code_by_reg:
            doc_code_name_map = {}
            search_codes = set()
            for dc in found_code_by_reg.values():
                search_codes.add(dc)
                if dc.isdigit():
                    search_codes.add(dc.zfill(4))
            try:
                from MySql_Data_pull.models import doctor_master
                for dm in doctor_master.objects.using('therapy_db').filter(Doct_Code__in=list(search_codes)):
                    d_name = (dm.Doct_Name or '').strip()
                    if d_name:
                        if not d_name.lower().startswith(('dr', 'vaidya')):
                            d_name = f"Dr. {d_name}"
                        dk = str(dm.Doct_Code).strip()
                        doc_code_name_map[dk] = d_name
                        if dk.isdigit():
                            doc_code_name_map[str(int(dk))] = d_name
            except Exception:
                pass
            for rn, dc in found_code_by_reg.items():
                resolved_treating_doc_by_reg[rn] = doc_code_name_map.get(dc) or doc_code_name_map.get(dc.lstrip('0') or dc)

        # Fallback to local doctor records (TherapistPreferenceRequest / PrescriptionScheduling / TherapyAllocation)
        still_missing = [
            rn for rn in non_doc_regs
            if not (
                resolved_treating_doc_by_reg.get(rn)
                or (''.join(ch for ch in rn if ch.isdigit()) and resolved_treating_doc_by_reg.get(''.join(ch for ch in rn if ch.isdigit())))
            )
        ]
        if still_missing:
            try:
                local_map = resolve_local_treating_doctors_bulk(still_missing)
                for rn, (_, _, loc_name) in local_map.items():
                    if loc_name and loc_name != "Not Assigned":
                        resolved_treating_doc_by_reg[rn] = loc_name
            except Exception:
                pass

    for al in allowances:
        reg_no = str(al.patient_reg_no).strip()
        name = al.patient_name or f"Patient {reg_no}"
        al_user = getattr(al, 'doctor', None)
        al_role = getattr(al_user, 'role', '') if al_user else ''
        is_doc_creator = _is_doctor_allowance(al)
        raw_creator_name = (
            (al.doctor_name or '')
            or (al_user.get_full_name() if al_user else '')
            or (al_user.username if al_user else '')
        ).strip()
        access_given_by = ''
        if is_doc_creator:
            doc_display = raw_creator_name or 'Doctor'
            if not doc_display.lower().startswith(('dr', 'vaidya')):
                doc_display = f"Dr. {doc_display}"
        else:
            # Strip any accidental "Dr." prefix stored on non-doctor allowances
            clean_creator = raw_creator_name
            if clean_creator.lower().startswith('dr.'):
                clean_creator = clean_creator[3:].strip()
            elif clean_creator.lower().startswith('dr '):
                clean_creator = clean_creator[3:].strip()
            if al_role == 'super_admin':
                if not clean_creator or clean_creator.lower() in ('super admin', 'superadmin', 'super_admin', 'avcri hospital'):
                    access_label = "Access given by Super Admin"
                else:
                    access_label = f"Access given by Super Admin ({clean_creator})"
            else:
                access_label = f"Access given by {clean_creator}" if clean_creator else "Access given by Admin"
            d_digits = ''.join(ch for ch in reg_no if ch.isdigit())
            treating_dr_name = (
                resolved_treating_doc_by_reg.get(reg_no)
                or (resolved_treating_doc_by_reg.get(d_digits) if d_digits else None)
            )
            if treating_dr_name:
                doc_display = treating_dr_name
                access_given_by = access_label
            else:
                doc_display = access_label

        ps = snapshots_map.get(reg_no)
        room = resolve_staying_room_display_cached(ps.pat_room_no, by_number_rooms) if ps and ps.pat_room_no else '—'
        age = ps.pat_age if ps and ps.pat_age else '—'
        gender = ps.pat_sex if ps and ps.pat_sex else '—'

        if (not gender or gender == '—' or not age or age == '—') and hospital_meta_map:
            d = ''.join(ch for ch in str(reg_no) if ch.isdigit())
            h_r = hospital_meta_map.get(d) or hospital_meta_map.get(reg_no)
            if h_r:
                if not gender or gender == '—':
                    gender = h_r.get('pat_sex') or '—'
                if not age or age == '—':
                    age = h_r.get('pat_age') or '—'

        raw_desired = resolve_desired_gender(gender if gender != '—' else None, age if age != '—' else None)
        desired_gender = raw_desired.capitalize() if raw_desired else 'Male'

        vip_rep = vip_rep_map.get(reg_no) or {
            'is_vip': False,
            'is_repeated': False,
            'is_cottage': False,
            'is_cottage_repeated': False,
            'total_visits': 1,
        }
        is_vip = vip_rep['is_vip']
        is_repeated = vip_rep['is_repeated']
        is_cottage = vip_rep['is_cottage']
        is_cottage_repeated = vip_rep['is_cottage_repeated']
        total_visits = vip_rep['total_visits']

        roster = rosters_map.get(reg_no)
        is_configured = bool(roster and (roster.therapist_codes or roster.unpreferred_therapist_codes))

        if is_configured:
            configured_count += 1
        else:
            pending_count += 1

        if status_filter == 'CONFIGURED' and not is_configured:
            continue
        if status_filter == 'PENDING' and is_configured:
            continue

        if search_query:
            match_name = search_query in name.lower()
            match_reg = search_query in reg_no.lower()
            match_doc = search_query in doc_display.lower() or (access_given_by and search_query in access_given_by.lower())
            if not (match_name or match_reg or match_doc):
                continue

        # Build roster info if configured
        roster_data = None
        if roster and is_configured:
            codes = roster.therapist_codes or []
            therapists_detail = []
            for c in codes:
                t_obj = therapists_by_code.get(c)
                if t_obj:
                    therapists_detail.append({
                        'code': t_obj.therapist_code,
                        'name': t_obj.therapist_name,
                        'grade': t_obj.therapist_grade.name if t_obj.therapist_grade else "Therapist",
                        'gender': t_obj.therapist_gender,
                        'is_bathing': t_obj.is_bathing_therapist,
                        'week_off': _active_week_off_str(t_obj),
                    })
                else:
                    therapists_detail.append({
                        'code': c,
                        'name': c,
                        'grade': '—',
                        'gender': '—',
                        'is_bathing': False,
                        'week_off': 'None',
                    })

            # Primary bathing therapist info
            pb_obj = therapists_by_id.get(roster.primary_bathing_therapist_id) or therapists_by_code.get(roster.primary_bathing_code)
            pb_week_off = "None"
            pb_name = roster.primary_bathing_code or '—'
            if pb_obj:
                pb_week_off = _active_week_off_str(pb_obj)
                pb_name = pb_obj.therapist_name

            # Secondary bathing therapist info
            sb_obj = therapists_by_id.get(roster.secondary_bathing_therapist_id) or therapists_by_code.get(roster.secondary_bathing_code)
            sb_week_off = "None"
            sb_name = roster.secondary_bathing_code or '—'
            if sb_obj:
                sb_week_off = _active_week_off_str(sb_obj)
                sb_name = sb_obj.therapist_name

            # Unpreferred therapists info
            unpref_codes = roster.unpreferred_therapist_codes or []
            unpreferred_detail = []
            for uc in unpref_codes:
                u_obj = therapists_by_code.get(uc)
                if u_obj:
                    unpreferred_detail.append({
                        'code': u_obj.therapist_code,
                        'name': u_obj.therapist_name,
                        'grade': u_obj.therapist_grade.name if u_obj.therapist_grade else "Therapist",
                        'gender': u_obj.therapist_gender,
                        'is_bathing': u_obj.is_bathing_therapist,
                        'week_off': _active_week_off_str(u_obj),
                    })
                else:
                    unpreferred_detail.append({
                        'code': uc,
                        'name': uc,
                        'grade': '—',
                        'gender': '—',
                        'is_bathing': False,
                        'week_off': 'None',
                    })

            roster_data = {
                'id': roster.id,
                'therapist_codes': codes,
                'therapist_count': len(codes),
                'therapists_detail': therapists_detail,
                'unpreferred_codes': unpref_codes,
                'unpreferred_count': len(unpref_codes),
                'unpreferred_detail': unpreferred_detail,
                'primary_bathing_code': roster.primary_bathing_code,
                'primary_bathing_name': pb_name,
                'primary_bathing_week_off': pb_week_off,
                'secondary_bathing_code': roster.secondary_bathing_code,
                'secondary_bathing_name': sb_name,
                'secondary_bathing_week_off': sb_week_off,
                'configured_by': roster.configured_by.get_full_name() or roster.configured_by.username if roster.configured_by else 'Scheduling Team',
                'updated_at': roster.updated_at.strftime('%d/%m/%Y %H:%M') if roster.updated_at else '—',
            }

        patient_records.append({
            'patient_reg_no': reg_no,
            'patient_name': name,
            'room_no': room,
            'age': age,
            'gender': gender,
            'desired_gender': desired_gender,
            'is_vip': is_vip,
            'is_repeated': is_repeated,
            'is_cottage': is_cottage,
            'is_cottage_repeated': is_cottage_repeated,
            'total_visits': total_visits,
            'doctor_name': doc_display,
            'access_given_by': access_given_by,
            'allowed_date': al.created_at.strftime('%d/%m/%Y') if al.created_at else '—',
            'allow_preferred': al.allow_preferred,
            'allow_unpreferred': al.allow_unpreferred,
            'is_configured': is_configured,
            'roster': roster_data,
        })

    quota = DoctorPatientPreferenceAllowance.get_monthly_quota(year=now.year, month=now.month)
    return JsonResponse({
        'status': 'success',
        'patients': patient_records,
        'quota': quota,
        'counts': {
            'total_allowed': len(allowances),
            'configured': configured_count,
            'pending': pending_count,
        }
    })


@login_required
@module_access_required('scheduling_preferred_therapists', fallback_roles=('scheduling_staff', 'admin', 'doctor'))
@require_http_methods(["GET"])
def get_therapists_with_leaves_api(request):
    """
    API returning active therapists with their weekly off day(s),
    grade, gender, and bathing qualification for selection in scheduling modal.
    Supports filtering by gender:
      - ?gender=Female or ?gender=Male
      - ?patient_reg_no=... (automatically resolves patient gender and identifies therapists assigned to other patients)
      - ?exclude_other_preferred=1 or ?exclude_assigned=1 (completely removes therapists assigned to other patients)
    """
    gender = request.GET.get('gender', '').strip()
    patient_reg_no = request.GET.get('patient_reg_no', '').strip()
    exclude_assigned = request.GET.get('exclude_other_preferred', request.GET.get('exclude_assigned', '')).strip().lower() in ['1', 'true', 'yes']

    if not gender and patient_reg_no:
        from allocation_engine.core.primitives.patient_utils import resolve_desired_gender
        ps = PatientSnapshot.objects.filter(pat_reg_no=patient_reg_no).first()
        if ps and ps.pat_sex:
            gender = resolve_desired_gender(ps.pat_sex, ps.pat_age)
        else:
            try:
                from MySql_Data_pull.models import Registration
                d = ''.join(ch for ch in str(patient_reg_no) if ch.isdigit())
                if d:
                    h_r = Registration.objects.using('therapy_db').filter(pat_reg_no=int(d)).values('pat_sex', 'pat_age').first()
                    if h_r:
                        gender = resolve_desired_gender(h_r.get('pat_sex'), h_r.get('pat_age'))
            except Exception:
                pass

    therapists = get_therapists_with_schedule_info(
        gender=gender,
        patient_reg_no=patient_reg_no,
        exclude_assigned_to_other=exclude_assigned
    )
    return JsonResponse({
        'status': 'success',
        'gender_filter': gender or 'ALL',
        'therapists': therapists,
        'total': len(therapists),
    })


@login_required
@module_access_required('scheduling_preferred_therapists', fallback_roles=('scheduling_staff', 'admin', 'doctor'))
@require_http_methods(["POST"])
def save_patient_preferred_roster_api(request):
    """
    API to save or update up to 7 preferred therapists, designating:
      - 1 Primary Bathing Therapist
      - 1 Secondary Bathing Therapist
    Validates:
      - Patient must be marked as allowed by doctor
      - Therapists list: 1 to 7 therapists
      - Primary and Secondary bathing therapists must be in the selected list
      - Primary != Secondary
    """
    try:
        data = json.loads(request.body.decode('utf-8'))
    except Exception:
        return JsonResponse({'status': 'error', 'message': 'Invalid JSON data'}, status=400)

    patient_reg_no = data.get('patient_reg_no')
    action = (data.get('action') or '').strip().lower()
    therapist_codes = data.get('therapist_codes', [])
    unpreferred_codes = data.get('unpreferred_codes', data.get('unpreferred_therapist_codes', []))
    primary_bathing_code = data.get('primary_bathing_code')
    secondary_bathing_code = data.get('secondary_bathing_code')
    notes = data.get('notes', '')

    if not patient_reg_no:
        return JsonResponse({'status': 'error', 'message': 'Patient registration number is required.'}, status=400)

    if _is_scoped_doctor_user(request.user):
        reg_clean = str(patient_reg_no).strip()
        active_als = list(
            DoctorPatientPreferenceAllowance.objects.filter(
                patient_reg_no=reg_clean,
                is_active=True,
            ).select_related('doctor', 'doctor__doctor_profile')
        )
        if not active_als:
            digits = ''.join(ch for ch in reg_clean if ch.isdigit())
            if digits:
                active_als = list(
                    DoctorPatientPreferenceAllowance.objects.filter(
                        patient_reg_no=digits,
                        is_active=True,
                    ).select_related('doctor', 'doctor__doctor_profile')
                )
        if active_als and not _filter_allowances_for_doctor_user(active_als, request.user):
            return JsonResponse({
                'status': 'error',
                'message': 'Access denied: You can only configure therapist preferences for your own patients.',
            }, status=403)
        if not active_als and not is_user_patient_treating_doctor(request.user, reg_clean):
            return JsonResponse({
                'status': 'error',
                'message': 'Access denied: You can only configure therapist preferences for your own patients.',
            }, status=403)

    if action == 'revoke':
        try:
            from .preferred_therapist_service import revoke_preferred_therapist_roster
            revoke_preferred_therapist_roster(patient_reg_no=patient_reg_no, revoked_by=request.user)
        except ValidationError as ve:
            quota = DoctorPatientPreferenceAllowance.get_monthly_quota()
            return JsonResponse({
                'status': 'error',
                'message': str(ve.message if hasattr(ve, 'message') else ve),
                'quota': quota,
            }, status=400)
        except Exception as e:
            return JsonResponse({'status': 'error', 'message': f'Error revoking therapist preferences: {str(e)}'}, status=500)

        quota = DoctorPatientPreferenceAllowance.get_monthly_quota()
        return JsonResponse({
            'status': 'success',
            'action': 'revoked',
            'message': f'Therapist preferences revoked for patient {patient_reg_no}.',
            'patient_reg_no': str(patient_reg_no).strip(),
            'quota': quota,
        })

    try:
        roster = save_preferred_therapist_roster(
            patient_reg_no=patient_reg_no,
            therapist_codes=therapist_codes,
            primary_bathing_code=primary_bathing_code,
            secondary_bathing_code=secondary_bathing_code,
            configured_by=request.user,
            notes=notes,
            unpreferred_codes=unpreferred_codes
        )
    except ValidationError as ve:
        quota = DoctorPatientPreferenceAllowance.get_monthly_quota()
        return JsonResponse({
            'status': 'error',
            'message': str(ve.message if hasattr(ve, 'message') else ve),
            'quota': quota,
        }, status=400)
    except Exception as e:
        return JsonResponse({'status': 'error', 'message': f'Error saving therapist preferences: {str(e)}'}, status=500)

    quota = DoctorPatientPreferenceAllowance.get_monthly_quota()
    return JsonResponse({
        'status': 'success',
        'message': f'Therapist preferences saved successfully for patient {patient_reg_no} ({len(roster.therapist_codes)} preferred, {len(roster.unpreferred_therapist_codes)} excluded).',
        'roster_id': roster.id,
        'patient_reg_no': roster.patient_reg_no,
        'therapist_count': len(roster.therapist_codes),
        'unpreferred_count': len(roster.unpreferred_therapist_codes),
        'primary_bathing_code': roster.primary_bathing_code,
        'secondary_bathing_code': roster.secondary_bathing_code,
        'quota': quota,
    })
