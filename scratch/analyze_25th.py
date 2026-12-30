import os
import sys
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import math
import statistics
from collections import defaultdict
from datetime import date

os.environ.setdefault('DJANGO_SETTINGS_MODULE', 'AVCRI.settings')
import django
django.setup()

from Sheduling.models import Booking, BookingAssignment
from Sheduling.therapist_views import (
    _build_therapy_master_lookup_maps,
    _resolve_therapy_master_for_allocation,
    _extract_therapy_category,
    _normalize_therapist_gender_label,
)
from masters.models import TherapistMaster, TherapistLeaveMaster, EmergencyLeave

target_date = date(2026, 12, 25)
tm_by_code, tm_by_name, legacy_by_code = _build_therapy_master_lookup_maps()

active_booking_statuses = ['scheduled', 'in_progress', 'completed']
assignments = (
    BookingAssignment.objects
    .filter(
        booking__date=target_date,
        status='assigned',
        booking__status__in=active_booking_statuses,
    )
    .exclude(booking__allocation__status='cancelled')
    .select_related('therapist', 'booking__allocation', 'booking__timeslot')
)

therapist_masters = {
    tm.therapist_code: tm
    for tm in TherapistMaster.objects.select_related('therapist_grade').all()
}

# Also check all active therapists on 2026-12-25 (weekday=4, Friday)
weekday = target_date.weekday()
weekly_off_ids = set(
    TherapistLeaveMaster.objects.filter(is_active=True, leave_day=weekday).values_list('therapist_id', flat=True)
)
emerg_ids = set(
    EmergencyLeave.objects.filter(from_date__lte=target_date, to_date__gte=target_date)
    .exclude(status__icontains='reject')
    .values_list('therapist_id', flat=True)
)

therapist_data = {}
seen_pairs = set()

for a in assignments:
    t = a.therapist
    b = a.booking
    if not t or not b or not b.allocation:
        continue
    pair = (b.pk, t.therapist_code)
    if pair in seen_pairs:
        continue
    seen_pairs.add(pair)

    tm = therapist_masters.get(t.therapist_code)
    gender = _normalize_therapist_gender_label(tm.therapist_gender) if tm else ''
    grade = (tm.therapist_grade.name if tm and tm.therapist_grade else '').strip()
    tm_obj = _resolve_therapy_master_for_allocation(b.allocation, tm_by_code, tm_by_name, legacy_by_code)
    diff = _extract_therapy_category(tm_obj)

    if t.therapist_code not in therapist_data:
        therapist_data[t.therapist_code] = {
            'name': t.therapist_name,
            'code': t.therapist_code,
            'gender': gender,
            'grade': grade,
            'Hard': 0,
            'Medium': 0,
            'Easy': 0,
            'Other': 0,
            'total': 0,
        }
    d = therapist_data[t.therapist_code]
    if diff in ('Hard', 'Medium', 'Easy'):
        d[diff] += 1
    else:
        d['Other'] += 1
    d['total'] += 1

for d in therapist_data.values():
    d['strain'] = d['Hard'] * 3 + d['Medium'] * 2 + d['Easy'] * 1

rows = list(therapist_data.values())
n = len(rows)
tot_tx = sum(r['total'] for r in rows)
tot_hard = sum(r['Hard'] for r in rows)
tot_med = sum(r['Medium'] for r in rows)
tot_easy = sum(r['Easy'] for r in rows)
tot_other = sum(r['Other'] for r in rows)

tx_list = [r['total'] for r in rows]
strain_list = [r['strain'] for r in rows]

print(f"=== OVERALL (2026-12-25) ===")
print(f"Therapists: {n} (Female: {sum(1 for r in rows if r['gender']=='Female')}, Male: {sum(1 for r in rows if r['gender']=='Male')})")
print(f"Total Assignments: {tot_tx} | Hard: {tot_hard} ({tot_hard/tot_tx*100:.1f}%) | Medium: {tot_med} ({tot_med/tot_tx*100:.1f}%) | Easy: {tot_easy} ({tot_easy/tot_tx*100:.1f}%) | Other: {tot_other}")
print(f"Tx/therapist: mean={statistics.mean(tx_list):.2f}, median={statistics.median(tx_list):.2f}, min-max={min(tx_list)}-{max(tx_list)}, SD(pop)={statistics.pstdev(tx_list):.2f}, SD(samp)={statistics.stdev(tx_list):.2f}")
print(f"Strain: mean={statistics.mean(strain_list):.2f}, median={statistics.median(strain_list):.2f}, min-max={min(strain_list)}-{max(strain_list)}, SD(pop)={statistics.pstdev(strain_list):.2f}, SD(samp)={statistics.stdev(strain_list):.2f}")

print("\n=== BY ROLE ===")
by_role = defaultdict(list)
for r in rows:
    by_role[r['grade']].append(r)

for role in ['Junior Therapist', 'Senior Therapist', 'Trainee Therapist', 'Super Senior Therapist']:
    grp = by_role.get(role, [])
    if not grp:
        continue
    cnt = len(grp)
    t_tx = sum(r['total'] for r in grp)
    h = sum(r['Hard'] for r in grp)
    m = sum(r['Medium'] for r in grp)
    e = sum(r['Easy'] for r in grp)
    avg_tx = t_tx / cnt
    mn, mx = min(r['total'] for r in grp), max(r['total'] for r in grp)
    avg_st = sum(r['strain'] for r in grp) / cnt
    print(f"{role:24s} | HC={cnt:2d} | Tx={t_tx:3d} | Avg={avg_tx:.2f} | Min-Max={mn}-{mx} | H%={h/t_tx*100:5.1f}% | M%={m/t_tx*100:5.1f}% | E%={e/t_tx*100:5.1f}% | AvgStrain={avg_st:.2f}")

print("\n=== BY GENDER ===")
for g in ['Female', 'Male']:
    grp = [r for r in rows if r['gender'] == g]
    txs = [r['total'] for r in grp]
    mean_tx = statistics.mean(txs)
    cv_samp = statistics.stdev(txs) / mean_tx * 100
    cv_pop = statistics.pstdev(txs) / mean_tx * 100
    print(f"{g:6s}: Staff={len(grp)}, TotalTx={sum(txs)} ({sum(txs)/tot_tx*100:.1f}%), Avg={mean_tx:.2f}, CV(samp)={cv_samp:.1f}%, CV(pop)={cv_pop:.1f}%")

print("\n=== BY GENDER x ROLE ===")
for g in ['Female', 'Male']:
    for role in ['Junior Therapist', 'Senior Therapist', 'Trainee Therapist', 'Super Senior Therapist']:
        grp = [r for r in rows if r['gender'] == g and r['grade'] == role]
        if not grp:
            continue
        cnt = len(grp)
        t_tx = sum(r['total'] for r in grp)
        h = sum(r['Hard'] for r in grp)
        m = sum(r['Medium'] for r in grp)
        e = sum(r['Easy'] for r in grp)
        mn, mx = min(r['total'] for r in grp), max(r['total'] for r in grp)
        print(f"{g} • {role:22s} | Staff={cnt:2d} | Tx={t_tx:2d} | Avg={t_tx/cnt:.2f} | {mn}-{mx} | AvgH={h/cnt:.2f} | AvgM={m/cnt:.2f} | AvgE={e/cnt:.2f} | H%={h/t_tx*100:5.1f}% | AvgStrain={sum(r['strain'] for r in grp)/cnt:.2f}")

print("\n=== PEAK STRAIN (>= 12) ===")
for r in sorted(rows, key=lambda x: (-x['strain'], -x['total'], x['name'])):
    if r['strain'] >= 12:
        print(f"  {r['name']} ({r['grade']}, {r['gender']}): {r['total']} tx (H={r['Hard']}, M={r['Medium']}, E={r['Easy']}) -> Strain {r['strain']}")

print("\n=== MIN STRAIN (<= 2) ===")
for r in sorted(rows, key=lambda x: (x['strain'], x['total'], x['name'])):
    if r['strain'] <= 2:
        print(f"  {r['name']} ({r['grade']}, {r['gender']}): {r['total']} tx (H={r['Hard']}, M={r['Medium']}, E={r['Easy']}) -> Strain {r['strain']}")
