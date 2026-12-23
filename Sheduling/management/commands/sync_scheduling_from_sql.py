import re
from collections import defaultdict
from datetime import datetime
from difflib import SequenceMatcher

from django.core.management.base import BaseCommand, CommandError
from django.db import connections, transaction
from django.utils import timezone


# Curated mapping from SQL Server iptherapy_db.[dbo].[Therapy_Master] Therapy_Code
# to local masters.TherapyMaster.therapy_code where naming/abbreviations differ.
# Values may be a single therapy_code string or a dict keyed by therapist count / patient_type.
SQL_THERAPY_CODE_MAP = {
    'TRY1016': 'THEB072',  # Dhara & Abyangam -> Dhara & Abyangam ( 3 T)
    'TRY1017': 'THEB008',  # Dhara & Pizichil(6) -> Dhara & Pizhichil (6)
    'TRY1050': {1: 'THEB046', 2: 'THEB047', 3: 'THEB212', 'default': 'THEB046'},  # Abhyangam & L P
    'TRY1053': {'IP': 'THEB085', 'OP': 'THEB032', 'default': 'THEB085'},  # Full body podikizhi
    'TRY1066': {1: 'THEB048', 2: 'THEB049', 'default': 'THEB048'},  # Abhyangam & Pichu
    'TRY1070': 'THEB010',  # Kashaya Vasti -> Kashaya vasthi
    'TRY1084': 'THEB047',  # Abhyangam & LP (2) -> Abh& LP(2 T)
    'TRY1088': 'THEB082',  # Full Body Kadee Kizhi -> Full body Kadee Kizhi (3T)
    'TRY1097': 'THEB057',  # Abhyangam(1) & Lepam -> Abhyangam & Lepam ( 1 T)
    'TRY1487': 'THEB195',  # Fullbody navaradhara & Ennakizhi(2) -> FBND & EK(2)
    'TRY1549': 'THEB016',  # Sudhikalpanadhara (3T) -> Sudhikalpana Dhara(3)
    'TRY1560': 'THEB054',  # Abhyangam&Manjakizhi(1) -> Abhyangam & kizhi(1) / Nk/ Ek/ PK/ MK
    'TRY1566': 'THEB133',  # Full Body Manjal Kizhi(3T) -> Manjal Kizhi(Full)
    'TRY1570': 'THEB069',  # Bathing(1) -> Bathing ( 1 T )/ (2 T)
    'TRY1572': 'THEB161',  # Abhyangam&EK(2) -> ABHY & EK (2)
    'TRY1577': 'THEB043',  # Full Body Kasyadhara(3T) -> Full Body Kashaya dhara(3)
    'TRY1594': 'THEB025',  # Sudhi Kalpana Kizhi (3T) -> Sudhikalpana Kizhi(3)
    'TRY1597': 'THEB133',  # Full body Manja kizhi (3T) -> Manjal Kizhi(Full)
    'TRY1612': 'THEB054',  # Abh & NK(1) -> Abhyangam & kizhi(1) / Nk/ Ek/ PK/ MK
    'TRY1627': 'THEB150',  # Abh & NK(4) -> ABHY&NK (4)
    'TRY1630': 'THEB130',  # Udwar&steam -> Udwarthanam & Steam
    'TRY1729': 'THEB149',  # Abh & Spl NK(2) -> ABHY & SPL NK (2)
    'TRY1929': 'THEB147',  # Kadeevasthi & Manjalkizhi(2) -> Kativasth&Manjalkizhi(2)
}


def _norm_space(val):
    return re.sub(r'\s+', ' ', str(val or '').lstrip('*').strip().lower())


def _norm_alnum(val):
    return re.sub(r'[^a-z0-9]', '', str(val or '').lstrip('*').strip().lower())


def _norm_alpha(val):
    return re.sub(r'[^a-z]', '', str(val or '').strip().lower())


def _parse_slot_time(raw):
    raw_s = str(raw or '').strip()
    if not raw_s:
        return None
    cleaned = re.sub(r'\s+', ' ', raw_s.replace('.', ':').upper())
    for fmt in ('%I:%M %p', '%I:%M%p', '%H:%M', '%H:%M:%S'):
        try:
            return datetime.strptime(cleaned, fmt).time()
        except ValueError:
            pass
    return None


def _is_op_reg(reg_str):
    digits = ''.join(ch for ch in str(reg_str or '') if ch.isdigit())
    return len(digits) <= 5


class Command(BaseCommand):
    help = (
        "Optionally clear previous therapy scheduling data (preserving PatientSnapshot, "
        "all Prescriptions, Masters, Users, and PatientHistory) and import scheduled "
        "therapy sessions for a given date from SQL Server iptherapy_db.[dbo].[Scheduling]."
    )

    def add_arguments(self, parser):
        parser.add_argument(
            '--date',
            type=str,
            required=True,
            help='Target date to import from iptherapy_db.[dbo].[Scheduling] (YYYY-MM-DD).',
        )
        parser.add_argument(
            '--clear-previous',
            action='store_true',
            help=(
                'Delete therapy scheduling data on or before --date (<= target_date) before '
                'importing target_date from Rudra, while preserving all future allocations, '
                'bookings, and items (> target_date) cleanly as draft.'
            ),
        )
        parser.add_argument(
            '--clear-all',
            action='store_true',
            help='Delete ALL therapy scheduling data (including future dates > target_date) before importing.',
        )
        parser.add_argument(
            '--dry-run',
            action='store_true',
            help='Preview deletion counts, mappings, and conflicts without modifying the database.',
        )

    def handle(self, *args, **options):
        from Patient.models import (
            AllocationAttempt,
            BookingCancellations,
            RoomBooking,
            Therapist,
            TherapistBooking,
            TreatmentRoom,
        )
        from Sheduling.models import (
            AllocationChange,
            Booking,
            BookingAssignment,
            BookingItem,
            BookingNurseAssignment,
            BookingRescheduleHistory,
            CancellationRequest,
            FinalScheduleRun,
            HelpingTherapistAllocationLog,
            PatientSnapshot,
            PrescriptionAllocation,
            PrescriptionScheduling,
            SchedulingAuditLog,
            TherapistContinuityPlan,
            TherapyAllocation,
            TherapyNotification,
        )
        from Sheduling.vip_service import is_patient_vip
        from masters.models import SlotMaster, TherapistGrade, TherapistMaster, TherapyMaster

        try:
            target_date = datetime.strptime(options['date'].strip(), '%Y-%m-%d').date()
        except ValueError:
            raise CommandError("Invalid --date format. Use YYYY-MM-DD.")

        clear_previous = bool(options['clear_previous'])
        clear_all = bool(options['clear_all'])
        dry_run = bool(options['dry_run'])

        self.stdout.write(
            f"=== SQL Server Scheduling Sync | target_date={target_date} | "
            f"clear_previous={clear_previous} | clear_all={clear_all} | dry_run={dry_run} ==="
        )

        # ------------------------------------------------------------------
        # 1. Fetch rows from SQL Server iptherapy_db.[dbo].[Scheduling]
        # ------------------------------------------------------------------
        with connections['iptherapy_db'].cursor() as c:
            c.execute(
                """
                SELECT TDate, Treat_No, TRoom_No, Therapy_Name, PReg_No, Therapist_Name,
                       Start_Time, Pat_Room_No, Admit_Date, Pat_Name, Therapist_Code,
                       Therapy_Code, Therapist_Sex, Therapist_Grade, Treat_Status,
                       Exc_Status, Reason_Code, Active
                FROM [dbo].[Scheduling]
                WHERE CAST(TDate AS DATE) = %s
                """,
                [target_date],
            )
            raw_rows = c.fetchall()

            c.execute("SELECT Therapy_Code, Therapy_Name FROM [dbo].[Therapy_Master]")
            sql_therapy_master = {
                str(r[0] or '').strip().upper(): str(r[1] or '').strip()
                for r in c.fetchall()
            }

        # Keep ALL rows with a non-blank PReg_No (blank PReg_No rows are idle/free grid slots).
        # Note: In hospital SQL Server [dbo].[Scheduling], Active='No' still marks real assigned
        # therapists/sessions (e.g. second therapists in 2T/3T/5T treatments and single sessions),
        # so we MUST NOT filter out Active='No'.
        valid_rows = [r for r in raw_rows if str(r[4] or '').strip()]
        active_no_count = sum(
            1 for r in valid_rows if str(r[17] or '').strip().lower() == 'no'
        )
        self.stdout.write(
            f"Fetched {len(raw_rows)} raw rows from iptherapy_db.[dbo].[Scheduling] "
            f"-> {len(valid_rows)} patient rows (including {active_no_count} with Active='No')."
        )
        if not valid_rows:
            raise CommandError(f"No patient rows found in [dbo].[Scheduling] for {target_date}.")

        # ------------------------------------------------------------------
        # 2. Fetch patient enrichment metadata (sex, age, room, ref_id)
        # ------------------------------------------------------------------
        distinct_pregs = sorted({str(r[4]).strip() for r in valid_rows})
        ip_pregs = [p for p in distinct_pregs if not _is_op_reg(p)]
        op_pregs = [p for p in distinct_pregs if _is_op_reg(p)]

        reg_meta = {}
        if ip_pregs:
            ip_ints = [int(''.join(ch for ch in p if ch.isdigit())) for p in ip_pregs if any(ch.isdigit() for ch in p)]
            if ip_ints:
                try:
                    with connections['therapy_db'].cursor() as c:
                        ph = ','.join(['%s'] * len(ip_ints))
                        c.execute(
                            f"SELECT pat_reg_no, pat_name, pat_age, pat_sex, pat_room_no, pat_ref_id "
                            f"FROM [dbo].[Registration] WHERE pat_reg_no IN ({ph})",
                            ip_ints,
                        )
                        for row in c.fetchall():
                            reg_key = str(int(row[0]))
                            reg_meta[reg_key] = {
                                'pat_name': str(row[1] or '').strip(),
                                'pat_age': str(row[2] or '').strip(),
                                'pat_sex': str(row[3] or '').strip(),
                                'pat_ref_id': str(row[5] or '').strip() if row[5] is not None else '',
                            }
                except Exception as e:
                    self.stdout.write(self.style.WARNING(f"Registration enrichment warning: {e}"))

        if op_pregs:
            op_ints = [int(''.join(ch for ch in p if ch.isdigit())) for p in op_pregs if any(ch.isdigit() for ch in p)]
            if op_ints:
                try:
                    with connections['hospital_db'].cursor() as c:
                        ph = ','.join(['%s'] * len(op_ints))
                        c.execute(
                            f"SELECT NPat_Reg_No, NPat_Name, NPat_Sex "
                            f"FROM [dbo].[NPat_Reg_Master] WHERE NPat_Reg_No IN ({ph})",
                            op_ints,
                        )
                        for row in c.fetchall():
                            reg_key = str(int(row[0]))
                            reg_meta[reg_key] = {
                                'pat_name': str(row[1] or '').strip(),
                                'pat_age': '',
                                'pat_sex': str(row[2] or '').strip(),
                                'pat_ref_id': '',
                            }
                except Exception as e:
                    self.stdout.write(self.style.WARNING(f"OPMaster enrichment warning: {e}"))

        # ------------------------------------------------------------------
        # 3. Load local masters for resolution
        # ------------------------------------------------------------------
        slots_by_time = {s.slot_time: s for s in SlotMaster.objects.filter(is_active=True)}
        rooms_by_upper = {r.room_no.strip().upper(): r for r in TreatmentRoom.objects.all()}
        tm_by_code = {t.therapy_code.strip().upper(): t for t in TherapyMaster.objects.all()}
        tm_by_exact = {_norm_space(t.therapy_name): t for t in TherapyMaster.objects.all()}
        tm_by_alnum = {_norm_alnum(t.therapy_name): t for t in TherapyMaster.objects.all()}

        local_th_masters = list(TherapistMaster.objects.select_related('therapist_grade').all())
        th_master_by_code = {t.therapist_code.strip().upper(): t for t in local_th_masters}
        active_th_masters = [t for t in local_th_masters if t.is_active]
        pat_th_by_code = {t.therapist_code.strip().upper(): t for t in Therapist.objects.all()}
        grades_by_lower = {str(g).strip().lower(): g for g in TherapistGrade.objects.all()}

        def resolve_therapist(sql_code, sql_name):
            """
            Resolve SQL Server (Therapist_Code, Therapist_Name) to local masters.TherapistMaster.
            Guards against code-reuse mismatches (e.g., THP1347=Sandra K S in SQL vs Ramesh in local)
            by verifying name overlap and falling back to active name match.
            """
            code_u = str(sql_code or '').strip().upper()
            clean_name = str(sql_name or '').strip().rstrip('*').strip()
            s_alpha = _norm_alpha(clean_name)

            cand = th_master_by_code.get(code_u)
            if cand is not None:
                l_alpha = _norm_alpha(cand.therapist_name)
                s_dedup = re.sub(r'(.)\1+', r'\1', s_alpha)
                l_dedup = re.sub(r'(.)\1+', r'\1', l_alpha)
                if s_alpha and l_alpha and (
                    s_alpha[:4] in l_alpha
                    or l_alpha[:4] in s_alpha
                    or (len(s_dedup) >= 4 and (s_dedup[:4] in l_dedup or l_dedup[:4] in s_dedup))
                    or SequenceMatcher(None, s_alpha, l_alpha).ratio() >= 0.72
                ):
                    return cand, ('exact_code' if cand.is_active else 'inactive_code')

            # Name-based lookup across active TherapistMaster records
            if s_alpha:
                # 1. Exact alpha match
                for t in active_th_masters:
                    if _norm_alpha(t.therapist_name) == s_alpha:
                        return t, f'remapped_code:{code_u}->{t.therapist_code}'
                # 2. First-token / prefix match (e.g. 'Janaki. K' -> 'Janaki', 'Adhithya Shaiju' -> 'Adhithya shiju')
                first_tok = _norm_alpha(clean_name.split('.')[0].split()[0]) if clean_name else ''
                name_cands = []
                for t in active_th_masters:
                    ta = _norm_alpha(t.therapist_name)
                    if (len(s_alpha) >= 5 and (ta.startswith(s_alpha[:6]) or s_alpha.startswith(ta[:6]))) or (
                        len(first_tok) >= 5 and ta.startswith(first_tok)
                    ):
                        name_cands.append(t)
                if len(name_cands) == 1:
                    t = name_cands[0]
                    return t, f'remapped_name:{code_u}->{t.therapist_code}'
                # 3. Final fallback: exact alpha match among inactive local masters
                for t in local_th_masters:
                    if not t.is_active and _norm_alpha(t.therapist_name) == s_alpha:
                        return t, f'remapped_inactive:{code_u}->{t.therapist_code}'

            return None, f'unmatched:{code_u}({clean_name})'

        def resolve_therapy(sql_code, raw_sched_name, therapist_count, is_op):
            """
            Resolve SQL Server Therapy_Code + Therapy_Name to
            (therapy_code, therapy_name, TherapyMaster|None, usage_str, match_kind).
            """
            code_u = str(sql_code or '').strip().upper()
            clean_sched = str(raw_sched_name or '').strip().lstrip('*').strip()
            base_sql_name = sql_therapy_master.get(code_u, '')

            # Extract trailing usage text if Scheduling.Therapy_Name concatenated usage after base name
            usage_str = ''
            if base_sql_name and clean_sched.lower().startswith(base_sql_name.lower()):
                extra = clean_sched[len(base_sql_name):].strip(' ,;-')
                if extra:
                    usage_str = extra

            lookup_name = base_sql_name or clean_sched

            # 1. Exact name match
            tm = tm_by_exact.get(_norm_space(lookup_name)) or tm_by_exact.get(_norm_space(clean_sched))
            if tm:
                return tm.therapy_code, tm.therapy_name, tm, usage_str, 'exact'

            # 2. Normalized alphanumeric match
            tm = tm_by_alnum.get(_norm_alnum(lookup_name)) or tm_by_alnum.get(_norm_alnum(clean_sched))
            if tm:
                return tm.therapy_code, tm.therapy_name, tm, usage_str, 'normalized'

            # 3. Curated explicit map
            mapped = SQL_THERAPY_CODE_MAP.get(code_u)
            if mapped:
                target_code = None
                if isinstance(mapped, dict):
                    ptype = 'OP' if is_op else 'IP'
                    target_code = mapped.get(therapist_count) or mapped.get(ptype) or mapped.get('default')
                else:
                    target_code = mapped
                if target_code and target_code.upper() in tm_by_code:
                    tm = tm_by_code[target_code.upper()]
                    return tm.therapy_code, tm.therapy_name, tm, usage_str, 'mapped'

            # 4. Fallback: preserve clean SQL code & name faithfully
            return (code_u or 'SQL_TH'), lookup_name, None, usage_str, 'fallback_sql'

        # ------------------------------------------------------------------
        # 4. Group SQL rows into logical sessions & resolve OP/IP duplicates
        # ------------------------------------------------------------------
        grouped = defaultdict(list)
        for r in valid_rows:
            preg = str(r[4]).strip()
            st_raw = str(r[6] or '').strip()
            slot_key = _parse_slot_time(st_raw) or st_raw.upper()
            tc = str(r[11] or '').strip().upper()
            tname_clean = str(r[3] or '').strip().lstrip('*').strip()
            key = (preg, slot_key, tc or _norm_alnum(tname_clean))
            grouped[key].append(r)

        session_records = []
        for (preg, slot_key, tc_or_nm), srows in grouped.items():
            pat_name = next((str(r[9] or '').strip() for r in srows if str(r[9] or '').strip()), '')
            pat_room = next((str(r[7] or '').strip() for r in srows if str(r[7] or '').strip()), '')
            st_raw = next((str(r[6] or '').strip() for r in srows if str(r[6] or '').strip()), '')
            # Prefer a real treatment room over blank or 'Rm Shrt' if rows differ
            non_blank_rooms = [str(r[2] or '').strip() for r in srows if str(r[2] or '').strip()]
            real_rooms = [rm for rm in non_blank_rooms if 'SHRT' not in rm.upper()]
            troom_raw = real_rooms[0] if real_rooms else (non_blank_rooms[0] if non_blank_rooms else '')
            tc = next((str(r[11] or '').strip().upper() for r in srows if str(r[11] or '').strip()), '')
            raw_tname = next((str(r[3] or '').strip() for r in srows if str(r[3] or '').strip()), '')

            th_entries = []
            seen_sql_th = set()
            for r in srows:
                th_code = str(r[10] or '').strip().upper()
                th_name = str(r[5] or '').strip()
                clean_th_name = th_name.rstrip('*').strip()
                th_grade = str(r[13] or '').strip()
                th_sex = str(r[12] or '').strip()
                is_bath = str(r[3] or '').strip().startswith('*') or th_name.endswith('*')
                is_active_no = str(r[17] or '').strip().lower() == 'no'
                dedup_key = th_code or _norm_alpha(clean_th_name)
                if not dedup_key:
                    continue
                if dedup_key in seen_sql_th:
                    # Upgrade bathing/active flags if any duplicate row had '*' or active
                    for te in th_entries:
                        if te['dedup_key'] == dedup_key:
                            if is_bath:
                                te['is_bathing'] = True
                            if not is_active_no:
                                te['is_active_no'] = False
                    continue
                seen_sql_th.add(dedup_key)
                th_entries.append({
                    'dedup_key': dedup_key,
                    'sql_code': th_code,
                    'sql_name': clean_th_name,
                    'sql_grade': th_grade,
                    'sql_sex': th_sex,
                    'is_bathing': is_bath,
                    'is_active_no': is_active_no,
                })

            session_records.append({
                'preg': preg,
                'is_op': _is_op_reg(preg),
                'pat_name': pat_name,
                'pat_room': pat_room,
                'start_time_raw': st_raw,
                'slot_key': slot_key,
                'troom_raw': troom_raw,
                'therapy_code_sql': tc,
                'raw_therapy_name': raw_tname,
                'therapists': th_entries,
            })

        # Deduplicate same-day OP+IP conversion duplicates (same slot + therapy + identical therapist set)
        by_signature = defaultdict(list)
        for idx, rec in enumerate(session_records):
            th_sig = tuple(sorted(t['dedup_key'] for t in rec['therapists']))
            if th_sig and rec['slot_key'] and rec['therapy_code_sql']:
                by_signature[(rec['slot_key'], rec['therapy_code_sql'], th_sig)].append(idx)

        drop_indices = set()
        merged_op_ip_notes = []
        for sig, idxs in by_signature.items():
            if len(idxs) < 2:
                continue
            ip_idxs = [i for i in idxs if not session_records[i]['is_op']]
            op_idxs = [i for i in idxs if session_records[i]['is_op']]
            if len(ip_idxs) == 1 and len(op_idxs) == 1:
                ip_rec = session_records[ip_idxs[0]]
                op_rec = session_records[op_idxs[0]]
                # Keep IP patient; inherit OP bathing flags and room if IP room collides with another session
                op_bath = {t['dedup_key'] for t in op_rec['therapists'] if t['is_bathing']}
                for t in ip_rec['therapists']:
                    if t['dedup_key'] in op_bath:
                        t['is_bathing'] = True
                # Check if IP room is shared by another session in same slot while OP room is free
                ip_room_u = ip_rec['troom_raw'].upper()
                op_room_u = op_rec['troom_raw'].upper()
                ip_room_collides = any(
                    j != ip_idxs[0] and j != op_idxs[0]
                    and session_records[j]['slot_key'] == ip_rec['slot_key']
                    and session_records[j]['troom_raw'].upper() == ip_room_u
                    for j in range(len(session_records))
                )
                if ip_room_collides and op_room_u and 'SHRT' not in op_room_u:
                    ip_rec['troom_raw'] = op_rec['troom_raw']
                drop_indices.add(op_idxs[0])
                merged_op_ip_notes.append(
                    f"Merged OP {op_rec['preg']} ({op_rec['pat_name']}) into IP {ip_rec['preg']} "
                    f"({ip_rec['pat_name']}) at {ip_rec['start_time_raw']} {ip_rec['therapy_code_sql']} "
                    f"(room={ip_rec['troom_raw']})"
                )

        final_sessions = [rec for idx, rec in enumerate(session_records) if idx not in drop_indices]
        # Order sessions so bathing & room-locked active IP sessions win any rare SQL double-booking
        final_sessions.sort(
            key=lambda r: (
                0 if any(t['is_bathing'] for t in r['therapists']) else 1,
                0 if (r['troom_raw'].strip() and 'SHRT' not in r['troom_raw'].upper()) else 1,
                0 if any(not t['is_active_no'] for t in r['therapists']) else 1,
                0 if not r['is_op'] else 1,
                r['start_time_raw'],
                r['preg'],
            )
        )

        # ------------------------------------------------------------------
        # 5. Resolve all entities & build preview/import plan
        # ------------------------------------------------------------------
        stats = {
            'sessions_total': len(final_sessions),
            'sessions_with_room': 0,
            'sessions_rm_shrt': 0,
            'sessions_roomless': 0,
            'therapist_assignments': 0,
            'therapist_remaps': set(),
            'therapist_unmatched': [],
            'therapist_conflicts_skipped': [],
            'room_conflicts_skipped': [],
            'therapy_match_counts': defaultdict(int),
            'therapy_fallbacks': set(),
            'merged_op_ip': merged_op_ip_notes,
        }

        used_room_slots = set()
        used_th_slots = set()
        prepared = []

        for rec in final_sessions:
            slot_time = _parse_slot_time(rec['start_time_raw'])
            slot_obj = slots_by_time.get(slot_time) if slot_time else None

            troom_u = rec['troom_raw'].strip().upper()
            is_rm_shrt = 'SHRT' in troom_u
            room_obj = None
            note = ''
            if is_rm_shrt:
                stats['sessions_rm_shrt'] += 1
                note = 'Imported from SQL Server (Rm Shrt - no treatment room recorded)'
            elif troom_u:
                cand_room = rooms_by_upper.get(troom_u)
                if cand_room and slot_obj:
                    r_key = (cand_room.room_no, slot_obj.id)
                    if r_key in used_room_slots:
                        stats['room_conflicts_skipped'].append(
                            f"Room {cand_room.room_no} @ {rec['start_time_raw']} for {rec['preg']} ({rec['pat_name']})"
                        )
                        note = f"Room {cand_room.room_no} conflict in SQL Server; imported without room lock"
                    else:
                        used_room_slots.add(r_key)
                        room_obj = cand_room
                        stats['sessions_with_room'] += 1
                elif cand_room:
                    room_obj = cand_room
                    stats['sessions_with_room'] += 1
                else:
                    note = f"Unmatched SQL room '{rec['troom_raw']}'"
                    stats['sessions_roomless'] += 1
            else:
                stats['sessions_roomless'] += 1

            th_code_res, th_name_res, tm_obj, usage_str, match_kind = resolve_therapy(
                rec['therapy_code_sql'],
                rec['raw_therapy_name'],
                len(rec['therapists']),
                rec['is_op'],
            )
            stats['therapy_match_counts'][match_kind] += 1
            if match_kind == 'fallback_sql':
                stats['therapy_fallbacks'].add((th_code_res, th_name_res))

            resolved_therapists = []
            seen_local_th_in_session = set()
            skipped_conflict_names = []
            for te in rec['therapists']:
                tm_th, th_kind = resolve_therapist(te['sql_code'], te['sql_name'])
                if tm_th is None:
                    stats['therapist_unmatched'].append((rec['preg'], rec['start_time_raw'], th_kind))
                    continue
                if th_kind.startswith('remapped'):
                    stats['therapist_remaps'].add(f"{te['sql_code']} ({te['sql_name']}) -> {tm_th.therapist_code} ({tm_th.therapist_name})")
                if tm_th.therapist_code in seen_local_th_in_session:
                    continue
                if slot_obj:
                    t_key = (tm_th.therapist_code, slot_obj.id)
                    if t_key in used_th_slots:
                        stats['therapist_conflicts_skipped'].append(
                            f"{tm_th.therapist_code} ({tm_th.therapist_name}) @ {rec['start_time_raw']} "
                            f"for {rec['preg']} ({rec['pat_name']})"
                        )
                        skipped_conflict_names.append(f"{tm_th.therapist_name} ({tm_th.therapist_code})")
                        continue
                    used_th_slots.add(t_key)
                seen_local_th_in_session.add(tm_th.therapist_code)
                resolved_therapists.append((tm_th, te['is_bathing']))
                stats['therapist_assignments'] += 1

            if skipped_conflict_names:
                conflict_note = f"SQL slot conflict skipped: {', '.join(skipped_conflict_names)}"
                note = f"{note}; {conflict_note}" if note else conflict_note

            prepared.append({
                'rec': rec,
                'slot': slot_obj,
                'room': room_obj,
                'therapy_code': th_code_res,
                'therapy_name': th_name_res,
                'therapy_master': tm_obj,
                'usage': usage_str,
                'note': note,
                'therapists': resolved_therapists,
            })

        # Print summary report
        self.stdout.write("\n--- IMPORT PLAN SUMMARY ---")
        self.stdout.write(f"  Sessions to import:          {stats['sessions_total']}")
        self.stdout.write(f"    With room lock:            {stats['sessions_with_room']}")
        self.stdout.write(f"    Roomless (Lepam etc.):     {stats['sessions_roomless']}")
        self.stdout.write(f"    Rm Shrt (room=None):       {stats['sessions_rm_shrt']}")
        self.stdout.write(f"  Therapist assignments:       {stats['therapist_assignments']}")
        self.stdout.write(f"  Therapy resolution:          {dict(stats['therapy_match_counts'])}")
        if stats['therapy_fallbacks']:
            self.stdout.write(f"  Therapy SQL fallbacks:       {sorted(stats['therapy_fallbacks'])}")
        if stats['therapist_remaps']:
            self.stdout.write(f"  Therapist code remaps ({len(stats['therapist_remaps'])}):")
            for rm in sorted(stats['therapist_remaps']):
                self.stdout.write(f"    {rm}")
        if stats['merged_op_ip']:
            self.stdout.write(f"  OP/IP duplicate merges ({len(stats['merged_op_ip'])}):")
            for m in stats['merged_op_ip']:
                self.stdout.write(f"    {m}")
        if stats['room_conflicts_skipped']:
            self.stdout.write(self.style.WARNING(f"  Room conflicts skipped ({len(stats['room_conflicts_skipped'])}):"))
            for c in stats['room_conflicts_skipped']:
                self.stdout.write(f"    {c}")
        if stats['therapist_conflicts_skipped']:
            self.stdout.write(self.style.WARNING(f"  Therapist conflicts skipped ({len(stats['therapist_conflicts_skipped'])}):"))
            for c in stats['therapist_conflicts_skipped']:
                self.stdout.write(f"    {c}")
        if stats['therapist_unmatched']:
            self.stdout.write(self.style.WARNING(f"  Unmatched therapists ({len(stats['therapist_unmatched'])}):"))
            for u in stats['therapist_unmatched']:
                self.stdout.write(f"    {u}")

        if clear_all:
            self.stdout.write("\n--- TABLES TO CLEAR COMPLETELY (--clear-all; PRESCRIPTIONS & PATIENTSNAPSHOT PRESERVED) ---")
            self.stdout.write(
                f"  TherapyAllocation={TherapyAllocation.objects.count()}, "
                f"Booking={Booking.objects.count()}, "
                f"BookingAssignment={BookingAssignment.objects.count()}, "
                f"BookingNurseAssignment={BookingNurseAssignment.objects.count()}, "
                f"BookingItem={BookingItem.objects.count()}, "
                f"TherapistContinuityPlan={TherapistContinuityPlan.objects.count()}, "
                f"FinalScheduleRun={FinalScheduleRun.objects.count()}, "
                f"RoomBooking={RoomBooking.objects.count()}, "
                f"TherapistBooking={TherapistBooking.objects.count()}"
            )
            self.stdout.write(
                f"  PRESERVED: PatientSnapshot={PatientSnapshot.objects.count()}, "
                f"PrescriptionAllocation={PrescriptionAllocation.objects.count()}, "
                f"PrescriptionScheduling={PrescriptionScheduling.objects.count()}"
            )
        elif clear_previous:
            future_alloc_ids = set(
                Booking.objects.filter(date__gt=target_date).values_list('allocation_id', flat=True)
            )
            future_alloc_ids.update(
                TherapyAllocation.objects.filter(to_date__gt=target_date, status='draft').values_list('id', flat=True)
            )
            allocs_to_clear = TherapyAllocation.objects.exclude(id__in=future_alloc_ids).count()
            bookings_to_clear = Booking.objects.filter(date__lte=target_date).count()
            future_bookings_kept = Booking.objects.filter(date__gt=target_date).count()
            future_items_kept = BookingItem.objects.filter(booking__date__gt=target_date).count()
            self.stdout.write(f"\n--- CLEAR <= {target_date} (FUTURE > {target_date} KEPT AS DRAFT) ---")
            self.stdout.write(
                f"  TO CLEAR (<= {target_date}): "
                f"TherapyAllocation={allocs_to_clear}, "
                f"Booking={bookings_to_clear}, "
                f"RoomBooking={RoomBooking.objects.filter(date__lte=target_date).count()}, "
                f"TherapistBooking={TherapistBooking.objects.filter(date__lte=target_date).count()}, "
                f"TherapistContinuityPlan={TherapistContinuityPlan.objects.filter(date__lte=target_date).count()}, "
                f"FinalScheduleRun={FinalScheduleRun.objects.filter(run_date__lte=target_date).count()}"
            )
            self.stdout.write(
                f"  PRESERVED FUTURE (> {target_date}, kept as draft): "
                f"TherapyAllocation={len(future_alloc_ids)}, "
                f"Booking={future_bookings_kept}, "
                f"BookingItem={future_items_kept}"
            )
            self.stdout.write(
                f"  PRESERVED ALWAYS: PatientSnapshot={PatientSnapshot.objects.count()}, "
                f"PrescriptionAllocation={PrescriptionAllocation.objects.count()}, "
                f"PrescriptionScheduling={PrescriptionScheduling.objects.count()}"
            )

        if dry_run:
            self.stdout.write(self.style.SUCCESS("\n[DRY RUN] No changes were written to the database."))
            return

        # ------------------------------------------------------------------
        # 6. Execute atomic clear + import
        # ------------------------------------------------------------------
        rx_alloc_before = PrescriptionAllocation.objects.count()
        rx_sched_before = PrescriptionScheduling.objects.count()

        with transaction.atomic():
            if clear_all:
                RoomBooking.objects.all().delete()
                TherapistBooking.objects.all().delete()
                BookingCancellations.objects.all().delete()
                AllocationAttempt.objects.all().delete()

                TherapistContinuityPlan.objects.all().delete()
                BookingAssignment.objects.all().delete()
                BookingNurseAssignment.objects.all().delete()
                BookingItem.objects.all().delete()
                BookingRescheduleHistory.objects.all().delete()
                SchedulingAuditLog.objects.all().delete()
                HelpingTherapistAllocationLog.objects.all().delete()
                CancellationRequest.objects.all().delete()
                AllocationChange.objects.all().delete()
                TherapyNotification.objects.all().delete()
                Booking.objects.all().delete()
                TherapyAllocation.objects.all().delete()
                FinalScheduleRun.objects.all().delete()
            elif clear_previous:
                # 1. Clear all scheduling & booking records for dates <= target_date
                RoomBooking.objects.filter(date__lte=target_date).delete()
                TherapistBooking.objects.filter(date__lte=target_date).delete()
                BookingCancellations.objects.filter(date__lte=target_date).delete()
                AllocationAttempt.objects.filter(date__lte=target_date).delete()

                TherapistContinuityPlan.objects.filter(date__lte=target_date).delete()
                BookingRescheduleHistory.objects.filter(booking__date__lte=target_date).delete()
                SchedulingAuditLog.objects.filter(schedule_date__lte=target_date).delete()
                HelpingTherapistAllocationLog.objects.filter(date__lte=target_date).delete()
                # Deleting Booking(date <= target_date) cascades only to BookingAssignment,
                # BookingNurseAssignment, and BookingItem belonging to those <= target_date bookings.
                Booking.objects.filter(date__lte=target_date).delete()
                FinalScheduleRun.objects.filter(run_date__lte=target_date).delete()

                # 2. Ensure future dates (> target_date) stay intact and clean as draft
                RoomBooking.objects.filter(date__gt=target_date).delete()
                TherapistBooking.objects.filter(date__gt=target_date).delete()
                TherapistContinuityPlan.objects.filter(date__gt=target_date).delete()
                FinalScheduleRun.objects.filter(run_date__gt=target_date).delete()
                BookingAssignment.objects.filter(booking__date__gt=target_date).delete()
                BookingNurseAssignment.objects.filter(booking__date__gt=target_date).delete()
                Booking.objects.filter(date__gt=target_date).exclude(status='cancelled').update(
                    status='draft',
                    room=None,
                    therapist_note='',
                    failure_reason='',
                )

                # 3. Delete only TherapyAllocations with NO surviving future bookings (> target_date)
                keep_alloc_ids = set(
                    Booking.objects.filter(date__gt=target_date).values_list('allocation_id', flat=True)
                )
                keep_alloc_ids.update(
                    TherapyAllocation.objects.filter(to_date__gt=target_date, status='draft').values_list('id', flat=True)
                )
                stale_alloc_qs = TherapyAllocation.objects.exclude(id__in=keep_alloc_ids)
                CancellationRequest.objects.filter(allocation__in=stale_alloc_qs).delete()
                AllocationChange.objects.filter(allocation__in=stale_alloc_qs).delete()
                TherapyNotification.objects.filter(therapy_allocation__in=stale_alloc_qs).delete()
                stale_alloc_qs.delete()

                # Keep surviving non-cancelled future allocations in draft state
                if keep_alloc_ids:
                    TherapyAllocation.objects.filter(id__in=keep_alloc_ids).exclude(status='cancelled').update(
                        status='draft',
                    )
            else:
                # Re-running for same date without --clear-previous: clean target_date only
                # (preserve multi-day draft TherapyAllocations covering other dates)
                RoomBooking.objects.filter(date=target_date).delete()
                TherapistBooking.objects.filter(date=target_date).delete()
                TherapistContinuityPlan.objects.filter(date=target_date).delete()
                Booking.objects.filter(date=target_date).delete()
                TherapyAllocation.objects.filter(
                    from_date=target_date,
                    to_date=target_date,
                    status='allocated',
                ).delete()
                FinalScheduleRun.objects.filter(run_date=target_date).delete()

            # Upsert PatientSnapshots
            snap_cache = {}
            for item in prepared:
                preg = item['rec']['preg']
                if preg in snap_cache:
                    continue
                meta = reg_meta.get(preg, {})
                pat_name = meta.get('pat_name') or item['rec']['pat_name'] or ''
                pat_age = meta.get('pat_age') or ''
                pat_sex = meta.get('pat_sex') or ''
                pat_room = item['rec']['pat_room'] or ''
                pat_ref_id = meta.get('pat_ref_id') or ''
                try:
                    vip_flag = bool(is_patient_vip(preg))
                except Exception:
                    vip_flag = False

                snap, created = PatientSnapshot.objects.get_or_create(
                    pat_reg_no=preg,
                    defaults={
                        'pat_name': pat_name,
                        'pat_age': pat_age,
                        'pat_sex': pat_sex,
                        'pat_room_no': pat_room,
                        'pat_ref_id': pat_ref_id,
                        'is_vip': vip_flag,
                        'source_updated_at': timezone.now(),
                    },
                )
                if not created:
                    changed = []
                    if pat_name and not snap.pat_name:
                        snap.pat_name = pat_name
                        changed.append('pat_name')
                    if pat_age and not snap.pat_age:
                        snap.pat_age = pat_age
                        changed.append('pat_age')
                    if pat_sex and not snap.pat_sex:
                        snap.pat_sex = pat_sex
                        changed.append('pat_sex')
                    if pat_room and snap.pat_room_no != pat_room:
                        snap.pat_room_no = pat_room
                        changed.append('pat_room_no')
                    if vip_flag and not snap.is_vip:
                        snap.is_vip = True
                        changed.append('is_vip')
                    if changed:
                        snap.source_updated_at = timezone.now()
                        changed.append('source_updated_at')
                        snap.save(update_fields=changed)
                snap_cache[preg] = snap

            # Insert TherapyAllocation, Booking, RoomBooking, BookingAssignment, TherapistBooking
            created_allocs = 0
            created_bookings = 0
            created_rbs = 0
            created_bas = 0
            created_tbs = 0

            for item in prepared:
                rec = item['rec']
                snap = snap_cache[rec['preg']]
                slot = item['slot']
                room = item['room']
                t_code = item['therapy_code']
                t_name = item['therapy_name']
                tm_obj = item['therapy_master']

                alloc = TherapyAllocation.objects.create(
                    patient=snap,
                    therapy_code=t_code,
                    therapy_name=t_name,
                    ext_int='External',
                    timeslot=slot,
                    room=room,
                    items_groups=[],
                    usage=item['usage'][:100],
                    from_date=target_date,
                    to_date=target_date,
                    days=1,
                    is_vip=bool(snap.is_vip),
                    is_wheelchair=bool(snap.is_wheelchair),
                    notes=item['note'],
                    status='allocated',
                )
                created_allocs += 1

                booking = Booking.objects.create(
                    allocation=alloc,
                    date=target_date,
                    timeslot=slot,
                    room=room,
                    is_vip=bool(snap.is_vip),
                    is_wheelchair=bool(snap.is_wheelchair),
                    status='scheduled',
                    therapist_note=item['note'],
                    snapshot_therapy_name=t_name,
                )
                created_bookings += 1

                if room is not None and slot is not None:
                    RoomBooking.objects.create(
                        room=room,
                        date=target_date,
                        time_slot=slot,
                        therapy_name=t_name,
                        patient_id=snap.id,
                        status='BOOKED',
                        visit=booking,
                        therapy=alloc,
                    )
                    created_rbs += 1

                for tm_th, is_bath in item['therapists']:
                    grade_str = str(tm_th.therapist_grade) if tm_th.therapist_grade else 'Therapist'
                    pat_th = pat_th_by_code.get(tm_th.therapist_code.strip().upper())
                    if pat_th is None:
                        pat_th, _ = Therapist.objects.get_or_create(
                            therapist_code=tm_th.therapist_code,
                            defaults={
                                'therapist_name': tm_th.therapist_name,
                                'therapist_grade': grade_str,
                                'is_bathing_therapist': bool(tm_th.is_bathing_therapist),
                            },
                        )
                        pat_th_by_code[tm_th.therapist_code.strip().upper()] = pat_th

                    BookingAssignment.objects.create(
                        booking=booking,
                        booking_item=None,
                        therapist=pat_th,
                        role=grade_str,
                        assigned_for='booking',
                        status='assigned',
                        booking_date=target_date,
                        booking_timeslot=slot,
                    )
                    created_bas += 1

                    if slot is not None:
                        TherapistBooking.objects.create(
                            therapist=tm_th,
                            date=target_date,
                            time_slot=slot,
                            therapy_name=t_name,
                            patient_id=snap.id,
                            status='BOOKED',
                            visit=alloc,
                            therapy=tm_obj,
                            is_bathing=bool(is_bath),
                            is_helping_therapist_assignment=bool(getattr(tm_th, 'is_helping_therapist', False)),
                        )
                        created_tbs += 1

            FinalScheduleRun.objects.update_or_create(
                run_date=target_date,
                defaults={
                    'status': FinalScheduleRun.Status.SUCCESS,
                    'message': f'Imported {created_bookings} scheduled sessions from SQL Server [dbo].[Scheduling]',
                    'stats': {
                        'source': 'iptherapy_db.[dbo].[Scheduling]',
                        'target_date': target_date.isoformat(),
                        'allocations': created_allocs,
                        'bookings': created_bookings,
                        'room_bookings': created_rbs,
                        'booking_assignments': created_bas,
                        'therapist_bookings': created_tbs,
                    },
                },
            )

        # Safety assertion: Prescriptions untouched
        rx_alloc_after = PrescriptionAllocation.objects.count()
        rx_sched_after = PrescriptionScheduling.objects.count()
        self.stdout.write(
            self.style.SUCCESS(
                f"\n[DONE] Imported {target_date}: "
                f"TherapyAllocation={created_allocs}, Booking={created_bookings}, "
                f"RoomBooking={created_rbs}, BookingAssignment={created_bas}, "
                f"TherapistBooking={created_tbs}, FinalScheduleRun=1"
            )
        )
        self.stdout.write(
            f"Safety check (Prescriptions preserved): "
            f"PrescriptionAllocation {rx_alloc_before}->{rx_alloc_after}, "
            f"PrescriptionScheduling {rx_sched_before}->{rx_sched_after}"
        )
