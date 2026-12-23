import re
from difflib import SequenceMatcher

from django.core.management.base import BaseCommand, CommandError
from django.db import connections, models as db_models, transaction


def _norm_alpha(val):
    return re.sub(r'[^a-z]', '', str(val or '').strip().lower())


def _names_match(a, b):
    a_n = _norm_alpha(a)
    b_n = _norm_alpha(b)
    if not a_n or not b_n:
        return False
    if a_n == b_n:
        return True
    if len(a_n) >= 5 and len(b_n) >= 5 and (a_n.startswith(b_n[:6]) or b_n.startswith(a_n[:6])):
        return True
    return SequenceMatcher(None, a_n, b_n).ratio() >= 0.80


# Verified mapping of Rudra (iptherapy_db.[dbo].[Therapist_Details]) therapist codes
# for therapists whose local auto-generated codes drifted due to leftover test profiles
# or creation-order differences. Matched dynamically by name/employee_code (never by DB pk),
# so it works across any server or database copy.
RUDRA_KNOWN_THERAPIST_CODES = [
    # (target_rudra_code, canonical_names_list, known_employee_code_or_None)
    ('THP1231', ['Ramesh'], '631'),
    ('THP1279', ['Shijith .T.K', 'Shijith.T.K'], '193'),
    ('THP1339', ['Janaki', 'Janaki. K'], '205'),
    ('THP1340', ['Muthu Mari'], '9070'),
    ('THP1341', ['Haritha'], '9089'),
    ('THP1342', ['Athulya'], '9090'),
    ('THP1347', ['Sandra .K.S', 'Sandra K S'], '9100'),
    ('THP1348', ['Adhithya shiju', 'Adhithya Shaiju'], '9104'),
    ('THP1349', ['Sivasankari'], '9125'),
    ('THP1350', ['Sreevidya'], '10778'),
    ('THP1351', ['Divya .M', 'Divya. M'], '722'),
    ('THP1352', ['Reshma'], '9126'),
    ('THP1353', ['Renjitha'], '9127'),
]


class Command(BaseCommand):
    help = (
        "Atomically align shifted local therapist codes (TherapistMaster, TherapistProfile, "
        "Patient.Therapist, BookingAssignment, Patient.TherapistLeave, and matching CustomUser "
        "login usernames) to match Rudra SQL Server Therapist_Code values. Idempotent and safe "
        "to run on any server/database."
    )

    def add_arguments(self, parser):
        parser.add_argument(
            '--dry-run',
            action='store_true',
            help='Preview planned code and username changes without modifying the database.',
        )
        parser.add_argument(
            '--from-sql',
            action='store_true',
            help='Also query live iptherapy_db.[dbo].[Therapist_Details] to detect any additional shifted codes.',
        )
        parser.add_argument(
            '--keep-usernames',
            action='store_true',
            help='Update therapist_code only; do not rename CustomUser.username.',
        )

    def _find_local_master(self, all_masters, target_code, candidate_names, known_emp_code=None):
        """Locate the local TherapistMaster record for a Rudra therapist without relying on DB PK."""
        # 1. If already aligned on target_code and name matches, return immediately
        for tm in all_masters:
            if tm.therapist_code.strip().upper() == target_code:
                if any(_names_match(tm.therapist_name, cn) for cn in candidate_names):
                    return tm

        # 2. Match by known employee_code (with name sanity check)
        if known_emp_code:
            for tm in all_masters:
                if str(tm.employee_code or '').strip() == str(known_emp_code).strip():
                    if any(_names_match(tm.therapist_name, cn) for cn in candidate_names):
                        return tm

        # 3. Exact normalized-alpha name match (prefer active if duplicates exist)
        cand_alphas = {_norm_alpha(cn) for cn in candidate_names if cn}
        exact_hits = [tm for tm in all_masters if _norm_alpha(tm.therapist_name) in cand_alphas]
        if len(exact_hits) == 1:
            return exact_hits[0]
        if len(exact_hits) > 1:
            active_hits = [tm for tm in exact_hits if tm.is_active]
            if len(active_hits) == 1:
                return active_hits[0]

        # 4. Fuzzy / prefix match only when unique
        fuzzy_hits = [
            tm for tm in all_masters
            if any(_names_match(tm.therapist_name, cn) for cn in candidate_names)
        ]
        if len(fuzzy_hits) == 1:
            return fuzzy_hits[0]

        return None

    def _next_free_thp_code(self, reserved_codes):
        """Return the next unused THPxxxx code not in reserved_codes."""
        max_num = 1353
        for code in reserved_codes:
            c = str(code or '').strip().upper()
            if c.startswith('THP') and c[3:].isdigit():
                num = int(c[3:])
                if num > max_num:
                    max_num = num
        candidate_num = max_num + 1
        while f"THP{candidate_num:04d}" in reserved_codes:
            candidate_num += 1
        return f"THP{candidate_num:04d}"

    def _collect_sql_entries(self):
        """Optional live read from iptherapy_db.[dbo].[Therapist_Details]."""
        with connections['iptherapy_db'].cursor() as c:
            c.execute("SELECT Therapist_Code, Therapist_Name FROM [dbo].[Therapist_Details] ORDER BY Therapist_Code")
            rows = c.fetchall()
        entries = []
        for r in rows:
            sc = str(r[0] or '').strip().upper()
            sn = str(r[1] or '').strip()
            if sc and sn:
                entries.append((sc, [sn], None))
        return entries

    def handle(self, *args, **options):
        from authentication.models import CustomUser, TherapistProfile
        from masters.models import (
            EmergencyLeave,
            TherapistLeaveMaster,
            TherapistMaster,
            TherapistShiftMapping,
        )
        from Patient.models import (
            Therapist as PatientTherapist,
            TherapistBooking,
            TherapistLeave,
        )
        from Sheduling.models import BookingAssignment, PrescriptionAllocation

        dry_run = bool(options['dry_run'])
        from_sql = bool(options['from_sql'])
        update_usernames = not bool(options['keep_usernames'])

        self.stdout.write(
            f"=== Align Therapist Codes to Rudra | dry_run={dry_run} | "
            f"from_sql={from_sql} | update_usernames={update_usernames} ==="
        )

        all_masters = list(
            TherapistMaster.objects.select_related('user', 'therapist_profile', 'therapist_grade').order_by('pk')
        )
        tm_by_id = {tm.pk: tm for tm in all_masters}
        tm_by_code = {tm.therapist_code.strip().upper(): tm for tm in all_masters}

        # Build desired target map: tm_id -> target_code
        desired_by_tm_id = {}
        entries = list(RUDRA_KNOWN_THERAPIST_CODES)
        known_targets = {e[0] for e in entries}

        if from_sql:
            try:
                sql_entries = self._collect_sql_entries()
                for sc, names, emp in sql_entries:
                    if sc not in known_targets:
                        entries.append((sc, names, emp))
                self.stdout.write(f"Loaded {len(sql_entries)} therapists from SQL Server [dbo].[Therapist_Details].")
            except Exception as exc:
                raise CommandError(f"Failed to query SQL Server [dbo].[Therapist_Details]: {exc}")

        for target_code, candidate_names, known_emp in entries:
            tm = self._find_local_master(all_masters, target_code, candidate_names, known_emp)
            if tm is None:
                continue
            if tm.pk in desired_by_tm_id:
                continue
            old_code = tm.therapist_code.strip().upper()
            curr_username = (tm.user.username or '').lower() if tm.user else ''
            need_code_change = old_code != target_code
            need_user_change = (
                update_usernames
                and tm.user is not None
                and curr_username != target_code.lower()
                and (curr_username == old_code.lower() or curr_username.startswith(f"{old_code.lower()}_"))
            )
            if need_code_change or need_user_change:
                desired_by_tm_id[tm.pk] = target_code

        # Check if any OTHER local TherapistMaster (not in desired_by_tm_id) currently sits on
        # one of the target codes (e.g., inactive Aswathy .M sitting on THP1351 needed by Divya .M).
        reserved_codes = set(tm_by_code.keys()) | set(desired_by_tm_id.values())
        reserved_codes.update(
            c.strip().upper()
            for c in TherapistProfile.objects.values_list('therapist_code', flat=True)
            if c
        )
        reserved_codes.update(
            c.strip().upper()
            for c in PatientTherapist.objects.values_list('therapist_code', flat=True)
            if c
        )

        # Iteratively vacate any non-target blocker sitting on a desired code
        desired_targets = set(desired_by_tm_id.values())
        for code in sorted(desired_targets):
            occupant = tm_by_code.get(code)
            if occupant is not None and occupant.pk not in desired_by_tm_id:
                if occupant.is_active:
                    raise CommandError(
                        f"Cannot assign {code}: active local TherapistMaster "
                        f"'{occupant.therapist_name}' (id={occupant.pk}) occupies {code} "
                        f"and has no mapped target Rudra code. Resolve manually or run with --from-sql."
                    )
                vacate_code = self._next_free_thp_code(reserved_codes)
                reserved_codes.add(vacate_code)
                desired_by_tm_id[occupant.pk] = vacate_code

        # Validate target uniqueness
        final_targets = list(desired_by_tm_id.values())
        if len(final_targets) != len(set(final_targets)):
            raise CommandError(f"Duplicate target codes detected in plan: {desired_by_tm_id}")

        # Also check orphan test profiles / users blocking any desired target code
        target_code_set = set(final_targets)
        target_user_set = {c.lower() for c in final_targets}
        involved_tm_ids = set(desired_by_tm_id.keys())
        involved_profile_ids = {
            tm_by_id[tid].therapist_profile_id
            for tid in involved_tm_ids
            if tm_by_id[tid].therapist_profile_id
        }
        involved_user_ids = {
            tm_by_id[tid].user_id
            for tid in involved_tm_ids
            if tm_by_id[tid].user_id
        }

        orphan_profiles_to_archive = []
        for prof in TherapistProfile.objects.filter(therapist_code__in=target_code_set).exclude(pk__in=involved_profile_ids):
            linked_tm = TherapistMaster.objects.filter(
                db_models.Q(therapist_profile=prof) | db_models.Q(therapist_code__iexact=prof.therapist_code)
            ).exclude(pk__in=involved_tm_ids).first()
            if linked_tm:
                raise CommandError(
                    f"Target code {prof.therapist_code} is held by TherapistProfile id={prof.pk} "
                    f"linked to another TherapistMaster '{linked_tm.therapist_name}' (id={linked_tm.pk})."
                )
            orphan_profiles_to_archive.append(prof)

        orphan_users_to_archive = []
        if update_usernames:
            for u in CustomUser.objects.filter(username__in=target_user_set).exclude(pk__in=involved_user_ids):
                linked_tm = TherapistMaster.objects.filter(user=u).exclude(pk__in=involved_tm_ids).first()
                if linked_tm or u.is_superuser or u.is_staff or u.role != 'therapist':
                    raise CommandError(
                        f"Target username '{u.username}' is held by non-orphan user id={u.pk} "
                        f"(role={u.role}, staff={u.is_staff}, superuser={u.is_superuser}). "
                        f"Re-run with --keep-usernames or free the username first."
                    )
                orphan_users_to_archive.append(u)

        if not desired_by_tm_id:
            self.stdout.write(self.style.SUCCESS("All therapist codes and usernames are already aligned to Rudra (0 changes needed)."))
            return

        # Print plan
        self.stdout.write(f"\nPlanned therapist code updates ({len(desired_by_tm_id)}):")
        plan_rows = []
        for tm_id, new_code in sorted(desired_by_tm_id.items(), key=lambda kv: kv[1]):
            tm = tm_by_id[tm_id]
            old_code = tm.therapist_code.strip().upper()
            old_u = tm.user.username if tm.user else None
            new_u = new_code.lower() if (update_usernames and tm.user) else old_u
            ba_cnt = BookingAssignment.objects.filter(therapist_id=old_code).count()
            tb_cnt = TherapistBooking.objects.filter(therapist=tm).count()
            plan_rows.append((tm, old_code, new_code, old_u, new_u))
            self.stdout.write(
                f"  {tm.therapist_name:18s} (active={str(tm.is_active):5s}): "
                f"{old_code} -> {new_code} | login {old_u} -> {new_u} | BA={ba_cnt}, TB={tb_cnt}"
            )

        if orphan_profiles_to_archive:
            self.stdout.write(
                f"\nOrphan TherapistProfiles (no TherapistMaster) to archive ({len(orphan_profiles_to_archive)}): "
                + ", ".join(f"{p.therapist_code} (id={p.pk})" for p in orphan_profiles_to_archive)
            )
        if orphan_users_to_archive:
            self.stdout.write(
                f"Orphan test therapist users (no TherapistMaster) to archive ({len(orphan_users_to_archive)}): "
                + ", ".join(f"{u.username} (id={u.pk})" for u in orphan_users_to_archive)
            )

        if dry_run:
            self.stdout.write(self.style.SUCCESS("\n[DRY RUN] No changes were written to the database."))
            return

        counts_before = {
            'TherapistMaster': TherapistMaster.objects.count(),
            'BookingAssignment': BookingAssignment.objects.count(),
            'TherapistBooking': TherapistBooking.objects.count(),
            'TherapistShiftMapping': TherapistShiftMapping.objects.count(),
            'TherapistLeaveMaster': TherapistLeaveMaster.objects.count(),
            'EmergencyLeave': EmergencyLeave.objects.count(),
            'TherapistLeave': TherapistLeave.objects.count(),
            'PrescriptionAllocation': PrescriptionAllocation.objects.count(),
        }

        with transaction.atomic():
            # Phase 0: Archive blocking orphan profiles & test users
            for prof in orphan_profiles_to_archive:
                prof.therapist_code = f"ARCH_ORPHAN_{prof.pk}"
                prof.employee_code = None
                prof.save(update_fields=['therapist_code', 'employee_code'])

            for u in orphan_users_to_archive:
                u.username = f"archived_orphan_{u.pk}"
                u.email = f"archived_orphan_{u.pk}@avcri.local"
                u.is_active = False
                u.save(update_fields=['username', 'email', 'is_active'])

            # Phase 1: Stage onto unique temporary codes/usernames
            for tm, old_code, new_code, old_u, new_u in plan_rows:
                tmp_code = f"__SWAP_{tm.pk}__"
                tmp_user = f"__swap_{tm.pk}__"

                old_pt = PatientTherapist.objects.filter(therapist_code=old_code).first()
                grade_str = tm.therapist_grade.name if tm.therapist_grade else 'Junior'
                PatientTherapist.objects.update_or_create(
                    therapist_code=tmp_code,
                    defaults={
                        'therapist_name': old_pt.therapist_name if old_pt else tm.therapist_name,
                        'therapist_grade': old_pt.therapist_grade if old_pt else grade_str,
                        'is_bathing_therapist': old_pt.is_bathing_therapist if old_pt else bool(tm.is_bathing_therapist),
                    },
                )
                BookingAssignment.objects.filter(therapist_id=old_code).update(therapist_id=tmp_code)
                TherapistLeave.objects.filter(therapist_id=old_code).update(therapist_id=tmp_code)
                if old_pt:
                    old_pt.delete()

                tm.therapist_code = tmp_code
                tm.save(update_fields=['therapist_code'])

                if tm.therapist_profile:
                    tm.therapist_profile.therapist_code = tmp_code
                    tm.therapist_profile.save(update_fields=['therapist_code'])

                if update_usernames and tm.user:
                    tm.user.username = tmp_user
                    tm.user.save(update_fields=['username'])

            # Phase 2: Move from staging to final Rudra codes & usernames
            for tm, old_code, new_code, old_u, new_u in plan_rows:
                tmp_code = f"__SWAP_{tm.pk}__"
                grade_str = tm.therapist_grade.name if tm.therapist_grade else 'Junior'

                tmp_pt = PatientTherapist.objects.get(therapist_code=tmp_code)
                PatientTherapist.objects.update_or_create(
                    therapist_code=new_code,
                    defaults={
                        'therapist_name': tm.therapist_name,
                        'therapist_grade': grade_str,
                        'is_bathing_therapist': bool(tm.is_bathing_therapist),
                    },
                )
                BookingAssignment.objects.filter(therapist_id=tmp_code).update(therapist_id=new_code)
                TherapistLeave.objects.filter(therapist_id=tmp_code).update(therapist_id=new_code)
                tmp_pt.delete()

                tm.therapist_code = new_code
                tm.save(update_fields=['therapist_code'])

                if tm.therapist_profile:
                    tm.therapist_profile.therapist_code = new_code
                    tm.therapist_profile.save(update_fields=['therapist_code'])

                if update_usernames and tm.user and new_u:
                    tm.user.username = new_u
                    if old_u and (tm.user.email or '').lower() == f"{old_u.lower()}@avcri.local":
                        tm.user.email = f"{new_u}@avcri.local"
                        tm.user.save(update_fields=['username', 'email'])
                    else:
                        tm.user.save(update_fields=['username'])

        counts_after = {
            'TherapistMaster': TherapistMaster.objects.count(),
            'BookingAssignment': BookingAssignment.objects.count(),
            'TherapistBooking': TherapistBooking.objects.count(),
            'TherapistShiftMapping': TherapistShiftMapping.objects.count(),
            'TherapistLeaveMaster': TherapistLeaveMaster.objects.count(),
            'EmergencyLeave': EmergencyLeave.objects.count(),
            'TherapistLeave': TherapistLeave.objects.count(),
            'PrescriptionAllocation': PrescriptionAllocation.objects.count(),
        }
        if counts_before != counts_after:
            raise CommandError(f"Post-alignment count mismatch! before={counts_before} after={counts_after}")

        self.stdout.write(
            self.style.SUCCESS(
                f"\n[DONE] Aligned {len(plan_rows)} therapist(s) to Rudra codes with zero data loss."
            )
        )
