from django.shortcuts import render
from django.http import JsonResponse, HttpResponse
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_http_methods
from django.contrib.auth.decorators import login_required
from django.utils import timezone
from django.db import transaction
from django.utils.dateparse import parse_date
from .models import PrescriptionScheduling, PrescriptionChangeLog, PrescriptionItem, PrescriptionDispatch
from .decorators import (
    prescription_scheduling_access_required,
    prescription_scheduling_api_access_required,
    prescription_history_api_access_required,
    prescription_history_download_access_required,
)
import json
from datetime import datetime
from reportlab.lib import colors
from reportlab.lib.pagesizes import letter, landscape
from reportlab.platypus import SimpleDocTemplate, Table, TableStyle, Paragraph, Spacer
from reportlab.lib.styles import getSampleStyleSheet, ParagraphStyle
from reportlab.lib.units import inch
import io
import openpyxl

from reportlab.lib import colors
from reportlab.lib.pagesizes import letter, landscape
from reportlab.platypus import SimpleDocTemplate, Table, TableStyle, Paragraph, Spacer
from reportlab.lib.styles import getSampleStyleSheet, ParagraphStyle
from reportlab.lib.units import inch
import io
import openpyxl


@login_required
@prescription_scheduling_access_required
def prescription_scheduling_dashboard(request):
    """
    Display the prescription scheduling dashboard with draft, scheduled, and dispatched prescriptions.
    Similar to therapy scheduling dashboard but for prescriptions.
    """
    from .models import PrescriptionAllocation
    from django.utils.dateparse import parse_date
    
    # Get date filter from request
    date_filter = request.GET.get('date')
    if date_filter:
        try:
            filter_date = parse_date(date_filter)
        except:
            filter_date = None
    else:
        filter_date = None
    
    # Use PrescriptionScheduling for per-date filtering (similar to Booking for therapies)
    from .models import PrescriptionScheduling
    
    if filter_date:
        # Get PrescriptionScheduling records for the specific date
        draft_scheduling = PrescriptionScheduling.objects.filter(
            prescription_date=filter_date,
            status='draft'
        ).select_related('patient', 'doctor')
        
        scheduled_scheduling = PrescriptionScheduling.objects.filter(
            prescription_date=filter_date,
            status='scheduled'
        ).select_related('patient', 'doctor')
        
        dispatched_scheduling = PrescriptionScheduling.objects.filter(
            prescription_date=filter_date,
            status='dispatched'
        ).select_related('patient', 'doctor')
        
        context = {
            'draft_allocations': [],  # Not used when date filter is active
            'scheduled_allocations': [],
            'dispatched_allocations': [],
            'draft_scheduling': draft_scheduling,
            'scheduled_scheduling': scheduled_scheduling,
            'dispatched_scheduling': dispatched_scheduling,
            'date_filter': date_filter or '',
            'stats': {
                'draft_count': draft_scheduling.count(),
                'scheduled_count': scheduled_scheduling.count(),
                'dispatched_count': dispatched_scheduling.count(),
            }
        }
    else:
        # If no date filter, show all PrescriptionScheduling by status
        draft_scheduling = PrescriptionScheduling.objects.filter(
            status='draft'
        ).select_related('patient', 'doctor')
        
        scheduled_scheduling = PrescriptionScheduling.objects.filter(
            status='scheduled'
        ).select_related('patient', 'doctor')
        
        dispatched_scheduling = PrescriptionScheduling.objects.filter(
            status='dispatched'
        ).select_related('patient', 'doctor')
        
        context = {
            'draft_allocations': [],  # Legacy - not used
            'scheduled_allocations': [],
            'dispatched_allocations': [],
            'draft_scheduling': draft_scheduling,
            'scheduled_scheduling': scheduled_scheduling,
            'dispatched_scheduling': dispatched_scheduling,
            'date_filter': '',
            'stats': {
                'draft_count': draft_scheduling.count(),
                'scheduled_count': scheduled_scheduling.count(),
                'dispatched_count': dispatched_scheduling.count(),
            }
        }
    
    return render(request, 'dashboards/prescriptions/prescription_scheduling.html', context)

@csrf_exempt
@require_http_methods(["GET"])
@prescription_scheduling_api_access_required
def get_prescription_data_api(request):
    """
    API endpoint to fetch prescription data for the scheduling dashboard.
    Optimized for performance with bulk fetching and room-wise sorting.
    """
    try:
        from .models import PrescriptionAllocation, PrescriptionScheduling, PrescriptionChangeLog
        from MySql_Data_pull.models import Registration, doctor_master, Treatment
        from collections import defaultdict
        from .views import get_room_sort_key
        
        status = request.GET.get('status', 'draft')
        date = request.GET.get('date')
        search_query = request.GET.get('search', '').strip().lower()
        
        if not date:
            return JsonResponse({'error': 'Date is required'}, status=400)
        
        filter_date = parse_date(date)
        if not filter_date:
            return JsonResponse({'error': 'Invalid date format'}, status=400)
        
        # Get PrescriptionScheduling records with basic optimization
        prescriptions_qs = PrescriptionScheduling.objects.filter(
            prescription_date=filter_date,
            status=status
        ).select_related('patient', 'doctor', 'scheduled_by').order_by('patient__pat_room_no')
        
        if not prescriptions_qs.exists():
            # Check for prescription-specific FinalScheduleRun (separate from therapy FinalScheduleRun)
            from .models import PrescriptionFinalScheduleRun
            is_locked = PrescriptionFinalScheduleRun.objects.filter(run_date=filter_date).exists()
            return JsonResponse({'success': True, 'data': [], 'count': 0, 'final_schedule_generated': is_locked})

        # --- BULK DATA FETCHING FOR PERFORMANCE ---
        
        # 1. Collect all registration numbers
        patient_reg_map = {} # reg_no_str -> patient_snapshot_id
        reg_to_digits = {} # reg_no_str -> digits_only
        
        for ps in prescriptions_qs:
            reg_str = str(ps.patient.pat_reg_no).strip()
            patient_reg_map[reg_str] = ps.patient.id
            reg_to_digits[reg_str] = ''.join(ch for ch in reg_str if ch.isdigit())
        
        all_digits = [d for d in reg_to_digits.values() if d]
        all_ints = []  # IP registration numbers (integers)
        op_regs = []   # OP registration numbers (strings)
        for d in all_digits:
            try:
                # IPs are usually longer than 5 digits
                if len(d) > 5:
                    all_ints.append(int(d))
                else:
                    op_regs.append(d)
            except: pass
            
        # 2. Bulk fetch Registration data (therapy_db) - ONLY ACTIVE PATIENTS
        registrations_cache = {}
        if all_ints:
            # Filter by pat_status='Y' (Active) - BUT allow those already in the dashboard loop (scheduled/dispatched)
            # We filter by 'Y' to exclude discharged patients as requested, but we'll be careful in the loop
            regs = Registration.objects.using('therapy_db').filter(
                pat_reg_no__in=all_ints,
                pat_status='Y'
            )
            for r in regs:
                registrations_cache[r.pat_reg_no] = {
                    'team': r.dct_team or '',
                    'doctcode': r.doctcode,
                    'reg_date': r.pat_reg_date,
                    'is_active': True
                }

        # 2b. OP patients should be included without active/inactive filtering.
        
        # 3. Bulk fetch Doctor info (therapy_db)
        doctor_cache = {}
        doctcodes = list(set(r['doctcode'] for r in registrations_cache.values() if r['doctcode']))
        if doctcodes:
            docs = doctor_master.objects.using('therapy_db').filter(Doct_Code__in=doctcodes)
            for d in docs:
                doctor_cache[d.Doct_Code] = d.Doct_Name or ''
        
        # 4. Fetch DOA (iptherapy_db) - Still hard to bulk due to trial/padding logic
        # but we can try to minimize it or just keep it for now if we optimize others.
        doa_cache = {}
        
        # 5. Fetch all active allocations for the date in one query
        patient_ids = [ps.patient_id for ps in prescriptions_qs]
        all_allocations = PrescriptionAllocation.objects.filter(
            patient_id__in=patient_ids,
            from_date__lte=filter_date,
            to_date__gte=filter_date
        ).select_related('allocated_by')
        
        allocations_by_patient = defaultdict(list)
        for alloc in all_allocations:
            # Check cancellation for this date - Range check takes priority
            is_cancelled_for_date = False
            if alloc.cancelled_date_from and alloc.cancelled_date_to:
                if alloc.cancelled_date_from <= filter_date <= alloc.cancelled_date_to:
                    is_cancelled_for_date = True
            elif alloc.status == 'cancelled':
                # No specific range recorded: overall cancel
                is_cancelled_for_date = True
                    
            if is_cancelled_for_date:
                continue
            allocations_by_patient[alloc.patient_id].append(alloc)
            
        # 6. Pre-check for changes (bulk might be hard if we need per-patient)
        change_logs_patients = PrescriptionChangeLog.objects.filter(
            patient_id__in=patient_ids,
            prescription_date=filter_date,
            action='update'
        ).values_list('patient_id', flat=True).distinct()
        change_set = set(change_logs_patients)

        # --- PROCESS RESULTS ---
        data = []
        for ps in prescriptions_qs:
            patient = ps.patient
            patient_id = patient.id
            active_allocs = allocations_by_patient.get(patient_id, [])
            
            # If no active medications, we still continue if they have a scheduling record.
            # This allows visibility of cancelled prescriptions.
            has_active_medicines = bool(active_allocs)
                
            reg_str = str(patient.pat_reg_no).strip()
            digits = reg_to_digits.get(reg_str, '')
            
            # Patient Status Check & Cache Retrieval
            doctor_name = ''
            doctor_team = ''
            doa = ''
            
            try:
                reg_int = int(digits) if digits and len(digits) > 5 else None
                # Check if this is an IP patient (more than 5 digits)
                if reg_int is not None:
                    # Special Case: If they are already in the DASHBOARD (Scheduled/Dispatched), 
                    # we don't skip them even if pat_status != 'Y' (maybe they were just discharged but the work is recorded)
                    # We only skip them if they are in 'DRAFT' and discharged.
                    if reg_int not in registrations_cache:
                        # Patient is discharged or inactive in therapy_db
                        if ps.status in ['draft', 'scheduled']:
                            # Exclude discharged from future workload
                            continue
                        elif ps.status == 'dispatched':
                            # Keep dispatched records visible even after discharge for today's record
                            pass
                        else:
                            continue
                    
                    rc = registrations_cache.get(reg_int, {})
                    doctor_team = rc.get('team', '')
                    doctor_name = doctor_cache.get(rc.get('doctcode'), '')
                    if rc.get('reg_date'):
                        doa = rc['reg_date'].strftime('%d/%m/%Y')
                else:
                    # For OP patients (5 digits) or others
                    if digits and len(digits) <= 5:
                        # Do not apply OP active/inactive checks.
                        pass
            except Exception as e:
                print(f"Error checking patient status for {reg_str}: {e}")
                pass
            
            # Basic search filter
            if search_query:
                combined_text = f"{patient.pat_name} {reg_str} {patient.pat_room_no} {doctor_name} {active_allocs[0].prescription_name}".lower()
                if search_query not in combined_text:
                    continue

            # Prescription Details
            prescription_count = 0
            prescription_names = []
            for alloc in active_allocs:
                if alloc.prescription_name:
                    prescription_names.append(alloc.prescription_name)
                
                # Count items
                groups = alloc.items_groups
                if isinstance(groups, str):
                    try: groups = json.loads(groups)
                    except: groups = []
                if isinstance(groups, list):
                    for g in groups:
                        if isinstance(g, dict):
                            prescription_count += len(g.get('items', []))
                elif isinstance(groups, dict):
                    prescription_count += len(groups.get('items', []))

            # SKIP check: If no active medicines and NOT dispatched, we skip this patient from the dashboard list
            # This ensures that if all prescriptions were turned OFF, the patient doesn't clutter the draft/scheduled list.
            if ps.status in ['draft', 'scheduled'] and not has_active_medicines:
                continue
            
            p_name_display = prescription_names[0] if prescription_names else ('Cancelled' if ps.status == 'cancelled' else 'No Active Items')
            
            data.append({
                'patient_id': patient_id,
                'scheduling_id': ps.id,
                'patient_name': patient.pat_name or 'Unknown',
                'patient_id_display': patient.pat_reg_no,
                'registration_no': patient.pat_reg_no,
                'room_no': patient.pat_room_no or '-',
                'doctor_name': doctor_name,
                'doctor_team': doctor_team,
                'doa': doa,
                'prescription_count': prescription_count,
                'status': ps.status,
                'has_changes': patient_id in change_set,
                'prescription_name': p_name_display,
                'prescription_date': ps.prescription_date.isoformat(),
                'entered_by': (active_allocs[0].allocated_by.get_full_name() or active_allocs[0].allocated_by.username) if active_allocs and active_allocs[0].allocated_by else '-',
                'scheduled_by': (ps.scheduled_by.get_full_name() or ps.scheduled_by.username) if ps.scheduled_by else '-',
                'sent_to': ps.sent_to,
                'dispatched_from': ps.dispatched_from,
                'dispatched_at': ps.dispatched_at.isoformat() if ps.dispatched_at else None,
            })

        # --- SORT BY ROOM WISE ---
        data.sort(key=lambda x: get_room_sort_key(x['room_no']))

        # Check for prescription Final Schedule run (separate marker from therapy scheduling)
        from .models import PrescriptionFinalScheduleRun
        is_locked = PrescriptionFinalScheduleRun.objects.filter(run_date=filter_date).exists()
        
        return JsonResponse({
            'success': True,
            'data': data,
            'count': len(data),
            'final_schedule_generated': is_locked
        })
        
    except Exception as e:
        import traceback
        print(f"Error in optimized get_prescription_data_api: {e}")
        traceback.print_exc()
        return JsonResponse({'error': str(e)}, status=500)
        

@csrf_exempt
@require_http_methods(["GET"])
@prescription_scheduling_api_access_required
def get_prescription_details_api(request):
    """
    API endpoint to get detailed prescription information for a patient.
    Returns the same format as procurement dashboard - grouped prescription and therapy items.
    """
    try:
        from .models import PrescriptionAllocation, Booking, BookingItem, PatientSnapshot
        
        patient_id = request.GET.get('patient_id')
        date = request.GET.get('date')
        
        if not patient_id or not date:
            return JsonResponse({'error': 'patient_id and date are required'}, status=400)
        
        filter_date = parse_date(date)
        if not filter_date:
            return JsonResponse({'error': 'Invalid date format'}, status=400)
            
        # Fetch Master Order Map for chronological sorting
        time_order_map = {}
        try:
            from masters.models import PrescriptionUsage, PrescriptionTime
            for u in PrescriptionUsage.objects.filter(is_active=True):
                time_order_map[u.name.upper().strip()] = u.order_no
            for t in PrescriptionTime.objects.filter(is_active=True):
                time_order_map[t.name.upper().strip()] = t.order_no
        except Exception as e:
            print(f"Error fetching time_order_map: {e}")
        
        # Get patient - try PatientSnapshot first, then fall back to therapy data
        patient = None
        patient_info = {
            'name': 'Unknown',
            'registration_no': '',
            'room_no': None,
            'age': '',
            'sex': '',
            'doctor_name': None,
            'doctor_team': '',
            'doa': ''
        }
        
        try:
            patient = PatientSnapshot.objects.get(pk=patient_id)
            patient_info = {
                'name': patient.pat_name or 'Unknown',
                'registration_no': patient.pat_reg_no,
                'room_no': getattr(patient, 'pat_room_no', None),
                'age': getattr(patient, 'pat_age', '') or '',
                'sex': getattr(patient, 'pat_sex', '') or '',
                'doctor_name': None,  # Will be set from Registration->doctor_master
                'doctor_team': '',  # Will be set from Registration
                'doa': ''
            }
        except PatientSnapshot.DoesNotExist:
            # Patient not in snapshot - try to get from therapy allocations
            from .models import TherapyAllocation
            therapy_alloc = TherapyAllocation.objects.filter(
                patient_id=patient_id
            ).select_related('patient').first()
            
            if therapy_alloc and therapy_alloc.patient:
                patient = therapy_alloc.patient
                patient_info = {
                    'name': patient.pat_name or 'Unknown',
                    'registration_no': patient.pat_reg_no,
                    'room_no': getattr(patient, 'pat_room_no', None),
                    'age': getattr(patient, 'pat_age', '') or '',
                    'sex': getattr(patient, 'pat_sex', '') or '',
                    'doctor_name': '',
                    'doctor_team': '',
                    'doa': ''
                }
            else:
                # If still not found, return 404
                return JsonResponse({'error': 'Patient not found'}, status=404)
        
        # Get doctor information from Registration and doctor_master tables
        # First, get doctcode and dct_team from Registration table using pat_reg_no
        try:
            from MySql_Data_pull.models import Registration, doctor_master
            from django.db import connections
            
            # Extract numeric digits from registration_no (handle string format)
            reg_no_str = str(patient_info['registration_no']).strip()
            digits_only = ''.join(ch for ch in reg_no_str if ch.isdigit())
            
            # Check if patient is OP (5 digits) - OP patients are not in Registration table
            is_op = len(digits_only) == 5
            
            if not is_op and digits_only:
                # IP patient - convert to integer for querying Registration table
                try:
                    reg_no_int = int(digits_only)
                    # Use the therapy_db connection for Registration table - Filter by pat_status='Y'
                    registration = Registration.objects.using('therapy_db').filter(
                        pat_reg_no=reg_no_int,
                        pat_status='Y'
                    ).first()
                    
                    if registration:
                        # Get doctor team from Registration table
                        patient_info['doctor_team'] = registration.dct_team or ''
                        
                        # Fetch DOA - Date of Admission (use .values() to avoid utcoffset crash)
                        try:
                            from MySql_Data_pull.models import Treatment
                            # Try various formats for Pat_Reg_No
                            doa_found = ''
                            for v in [reg_no_str, digits_only]:
                                if not v: continue
                                for pad in [0, 4, 5, 6]:
                                    val = v.zfill(pad) if pad > 0 else v
                                    doa_row = Treatment.objects.using('iptherapy_db').filter(
                                        Pat_Reg_No=val
                                    ).exclude(DOA__isnull=True).order_by('-DOA').values('DOA').first()
                                    if doa_row and doa_row['DOA']:
                                        doa_val = doa_row['DOA']
                                        doa_found = doa_val.strftime('%d/%m/%Y') if hasattr(doa_val, 'strftime') else str(doa_val).split(' ')[0]
                                        break
                                if doa_found: break
                            
                            if doa_found:
                                patient_info['doa'] = doa_found
                            elif registration.pat_reg_date:
                                patient_info['doa'] = registration.pat_reg_date.strftime('%d/%m/%Y')
                        except Exception as e:
                            print(f"Error fetching DOA in API: {e}")

                        # Get doctor name from doctor_master table using doctcode
                        if registration.doctcode:
                            doctor = doctor_master.objects.using('therapy_db').filter(
                                Doct_Code=registration.doctcode
                            ).first()
                            
                            if doctor:
                                patient_info['doctor_name'] = doctor.Doct_Name or ''
                            else:
                                # Try with zfill for doctor code
                                doctor = doctor_master.objects.using('therapy_db').filter(
                                    Doct_Code=str(registration.doctcode).zfill(4)
                                ).first()
                                if doctor:
                                    patient_info['doctor_name'] = doctor.Doct_Name or ''
                                else:
                                    patient_info['doctor_name'] = ''
                        else:
                            patient_info['doctor_name'] = ''
                    else:
                        patient_info['doctor_name'] = ''
                        patient_info['doctor_team'] = ''
                except (ValueError, TypeError) as e:
                    print(f"Error converting registration number to integer: {e}")
                    patient_info['doctor_name'] = ''
                    patient_info['doctor_team'] = ''
            else:
                # OP patient - search Treatment table for latest info (use .values() to avoid utcoffset crash)
                try:
                    from MySql_Data_pull.models import Treatment, doctor_master
                    treatment_row = Treatment.objects.using('iptherapy_db').filter(
                        Pat_Reg_No=reg_no_str
                    ).exclude(DOA__isnull=True).order_by('-DOA').values('DOA', 'Treat_Doc_Code').first()
                    
                    if not treatment_row:
                        # Try padded versions
                        for pad in [4, 5, 6]:
                            treatment_row = Treatment.objects.using('iptherapy_db').filter(
                                Pat_Reg_No=reg_no_str.zfill(pad)
                            ).exclude(DOA__isnull=True).order_by('-DOA').values('DOA', 'Treat_Doc_Code').first()
                            if treatment_row: break
                    
                    if treatment_row:
                        if treatment_row.get('DOA'):
                            doa_val = treatment_row['DOA']
                            if hasattr(doa_val, 'strftime'):
                                patient_info['doa'] = doa_val.strftime('%d/%m/%Y')
                            else:
                                patient_info['doa'] = str(doa_val).split(' ')[0]
                        
                        if treatment_row.get('Treat_Doc_Code'):
                            # Fetch doctor name for OP using Treat_Doc_Code
                            try:
                                doctor = doctor_master.objects.using('therapy_db').filter(
                                    Doct_Code=treatment_row['Treat_Doc_Code']
                                ).first()
                                if doctor:
                                    patient_info['doctor_name'] = doctor.Doct_Name or ''
                                else:
                                    # Try padded Doct_Code
                                    doctor = doctor_master.objects.using('therapy_db').filter(
                                        Doct_Code=str(treatment_row['Treat_Doc_Code']).zfill(4)
                                    ).first()
                                    if doctor:
                                        patient_info['doctor_name'] = doctor.Doct_Name or ''
                            except Exception as e:
                                print(f"Error fetching doctor name for OP in API: {e}")
                except Exception as e:
                    print(f"Error fetching treatment info for OP in API: {e}")
        except Exception as e:
            # If there's an error fetching from Registration/doctor_master, show empty
            print(f"Error fetching doctor info from Registration: {e}")
            patient_info['doctor_name'] = ''
            patient_info['doctor_team'] = ''
        
        # Get PrescriptionScheduling for the specific date (for other purposes, not doctor name)
        prescription_scheduling = PrescriptionScheduling.objects.filter(
            patient_id=patient_id,
            prescription_date=filter_date
        ).select_related('doctor').first()
        
        # Get all PrescriptionAllocation records for this patient that cover the date
        allocations = PrescriptionAllocation.objects.filter(
            patient_id=patient_id,
            from_date__lte=filter_date,
            to_date__gte=filter_date
        ).select_related('allocated_by').order_by('from_date', 'id')
        
        # Determine who entered the prescription (using the first non-cancelled allocation)
        entered_by = '-'
        for allocation in allocations:
            is_cancelled_for_date = False
            if allocation.cancelled_date_from and allocation.cancelled_date_to:
                if allocation.cancelled_date_from <= filter_date <= allocation.cancelled_date_to:
                    is_cancelled_for_date = True
            elif allocation.status == 'cancelled':
                is_cancelled_for_date = True
            
            if not is_cancelled_for_date and allocation.allocated_by:
                entered_by = allocation.allocated_by.get_full_name() or allocation.allocated_by.username
                break
        
        patient_info['entered_by'] = entered_by
        
        # Include all allocations, but we'll mark them as cancelled only if the current date
        # falls within the cancelled date range. This way cancelled entries show as cancelled
        # only for the specific dates they were cancelled, not for all dates.
        active_allocations = []
        for allocation in allocations:
            # Check if this allocation is cancelled for the current date
            is_cancelled_for_this_date = False
            if allocation.cancelled_date_from and allocation.cancelled_date_to:
                if allocation.cancelled_date_from <= filter_date <= allocation.cancelled_date_to:
                    is_cancelled_for_this_date = True
            elif allocation.status == 'cancelled':
                is_cancelled_for_this_date = True
            
            # Include the allocation in active_allocations regardless of cancellation status
            # We'll use is_cancelled_for_this_date when setting is_cancelled flag for groups
            active_allocations.append(allocation)
        
        prescription_is_cancelled = False
        prescription_status = 'draft'
        
        if active_allocations:
            # Check if all allocations are cancelled for this specific date
            all_cancelled_for_date = True
            for a in active_allocations:
                is_cancelled_for_date = False
                if a.cancelled_date_from and a.cancelled_date_to:
                    if a.cancelled_date_from <= filter_date <= a.cancelled_date_to:
                        is_cancelled_for_date = True
                elif a.status == 'cancelled':
                    is_cancelled_for_date = True
                    
                if not is_cancelled_for_date:
                    all_cancelled_for_date = False
                    break
            
            prescription_is_cancelled = all_cancelled_for_date
            # Get status from non-cancelled allocations (for this date)
            non_cancel_statuses = []
            for a in active_allocations:
                is_cancelled_for_date = False
                if a.cancelled_date_from and a.cancelled_date_to:
                    if a.cancelled_date_from <= filter_date <= a.cancelled_date_to:
                        is_cancelled_for_date = True
                elif a.status == 'cancelled':
                    is_cancelled_for_date = True
                    
                if not is_cancelled_for_date:
                    non_cancel_statuses.append(a.status)
            prescription_status = non_cancel_statuses[0] if non_cancel_statuses else 'cancelled'
        
        # ===== CHANGE DETECTION BASELINE =====
        baseline_groups = []
        last_scheduled_log = PrescriptionChangeLog.objects.filter(
            patient_id=patient_id,
            prescription_date=filter_date,
            action='status_change',
            after_values__status='scheduled'
        ).order_by('-timestamp').first()
        
        if last_scheduled_log and last_scheduled_log.after_values and 'items_groups' in last_scheduled_log.after_values:
            baseline_groups = last_scheduled_log.after_values['items_groups']
            if isinstance(baseline_groups, str):
                try: baseline_groups = json.loads(baseline_groups)
                except: baseline_groups = []
        
        # Check for only_scheduled parameter (used for official PDF printouts)
        only_scheduled = request.GET.get('only_scheduled') == 'true'
        prescription_groups = []  # List of groups with items

        # Skip specialized only_scheduled baseline block to always use live data 
        # (This ensures new entries are always caught even without syncing)
        
        # ===== PRESCRIPTION ITEMS (Current/Historic Split Logic) =====
        
        # Helper to find a matching group in baseline
        def find_matching_group(target_group, baseline_list):
            for bg in baseline_list:
                # Compare by items (item_codes)
                target_items = sorted([str(it.get('item_code') or it.get('id') or '') for it in target_group.get('items', [])])
                bg_items = sorted([str(it.get('item_code') or it.get('id') or '') for it in bg.get('items', [])])
                if target_items == bg_items and target_items:
                    return bg
            return None

        # Helper to check if group details changed
        def has_group_changed(g1, g2):
            fields = ['dosage', 'time', 'usage', 'uno', 'internal_external', 'oil_class', 'medication_usage']
            for f in fields:
                if str(g1.get(f, '')).strip() != str(g2.get(f, '')).strip():
                    return True
            return False

        def get_effective_items_groups(allocation, target_date):
            from .models import PrescriptionChangeLog
            from django.db.models import Q
            
            # Try to fetch log specifically for this allocation
            log = PrescriptionChangeLog.objects.filter(
                patient_id=allocation.patient_id,
                prescription_date=target_date,
                action='update'
            ).filter(
                Q(after_values__allocation_id=allocation.id) |
                Q(after_values__items_groups=allocation.items_groups) # Fallback
            ).order_by('-timestamp').first()
            
            if log and log.after_values:
                return log.after_values.get('items_groups')
            
            # Search for first ever update log for this allocation to see 'Original' state
            first_alloc_log = PrescriptionChangeLog.objects.filter(
                patient_id=allocation.patient_id,
                action='update',
                after_values__allocation_id=allocation.id
            ).order_by('timestamp').first()
            
            if first_alloc_log:
                if target_date < first_alloc_log.prescription_date:
                    return first_alloc_log.before_values.get('items_groups')
                else:
                    return allocation.items_groups # Current state
            
            # Final fallback: return current items_groups
            return allocation.items_groups

        # Process all active allocations and use items_groups
        for allocation in active_allocations:
            # We use get_effective_items_groups to retrieve the correct historic data for the filter_date
            raw_groups = get_effective_items_groups(allocation, filter_date)
            if raw_groups:
                groups = []
                if isinstance(raw_groups, str):
                    try:
                        groups = json.loads(raw_groups)
                    except Exception:
                        groups = []
                elif isinstance(raw_groups, list):
                    groups = raw_groups
                elif isinstance(raw_groups, dict):
                    groups = [raw_groups]
                
                # Use groups exactly as they are in items_groups
                for group_idx, group in enumerate(groups):
                    items = group.get('items', []) if isinstance(group, dict) else []
                    group_items = []
                    
                    # Convert items from items_groups to the format expected by frontend
                    for it in items:
                        if it and (it.get('item_name') or it.get('id')):
                            group_items.append({
                                'id': f'prescription_alloc_{allocation.id}_{it.get("id", "")}',
                                'type': 'prescription',
                                'item_name': it.get('item_name', ''),
                                'dose': group.get('dosage', ''),
                                'quantity': it.get('quantity', ''),
                                'time': group.get('time', ''),
                                'notes': group.get('uno', ''),
                                'status': 'active'
                            })
                    
                    # Fallback: use allocation-level usage/scope if group-level missing
                    alloc_usage = getattr(allocation, 'usage', '')
                    alloc_scope = getattr(allocation, 'scope', '')
                    group_usage = group.get('usage', '') or alloc_usage
                    usage_array = group.get('usage_array', [])
                    internal_external = group.get('internal_external', '') or alloc_scope
                    
                    # SKIP if cancelled for this specific date
                    is_cancelled_for_date = False
                    if allocation.cancelled_date_from and allocation.cancelled_date_to:
                        if allocation.cancelled_date_from <= filter_date <= allocation.cancelled_date_to:
                            is_cancelled_for_date = True
                    elif allocation.status == 'cancelled':
                        is_cancelled_for_date = True
                    
                    if is_cancelled_for_date:
                        continue
                        
                    # Determine change status
                    change_type = 'unchanged'
                    if not only_scheduled and baseline_groups:
                        matched_bg = find_matching_group(group, baseline_groups)
                        if not matched_bg:
                            change_type = 'added'
                        elif has_group_changed(group, matched_bg):
                            change_type = 'modified'
                    
                    # Add the group exactly as it appears in items_groups (with fallbacks)
                    prescription_groups.append({
                        'group_id': f"prescription_group_{allocation.id}_{group_idx}",
                        'time': group.get('time', 'M'),
                        'dose': group.get('dosage', ''),
                        'usage': group_usage,
                        'usage_array': usage_array,
                        'internal_external': internal_external,
                        'notes': group.get('uno', ''),
                        'oil_class': group.get('oil_class', ''),
                        'ingredients': group.get('ingredients', []),
                        'ingredient_ids': group.get('ingredient_ids', []),
                        'medication_usage': (group.get('medication_usage') or '').strip(),
                        'items': group_items,
                        'is_cancelled': False, # We skipped cancelled ones above
                        'is_group': True,
                        'change_type': change_type
                    })
        
        # Identify removed groups (in baseline but not in current) - Only for split logic, not for PDF
        if not only_scheduled and baseline_groups:
            # First, collect all current groups across all active allocations
            all_current_groups = []
            for alloc in active_allocations:
                if alloc.items_groups:
                    raw = alloc.items_groups
                    if isinstance(raw, str):
                        try: raw = json.loads(raw)
                        except: raw = []
                    if isinstance(raw, list):
                        all_current_groups.extend([g for g in raw if isinstance(g, dict)])
            
            for bg in baseline_groups:
                if isinstance(bg, dict):
                    if not find_matching_group(bg, all_current_groups):
                        # This group was in baseline but is now gone
                        items = bg.get('items', [])
                        group_items = []
                        for it in items:
                            if it and (it.get('item_name') or it.get('id')):
                                group_items.append({
                                    'id': f'removed_baseline_{it.get("id", "")}',
                                    'type': 'prescription',
                                    'item_name': it.get('item_name', ''),
                                    'dose': bg.get('dosage', ''),
                                    'quantity': it.get('quantity', ''),
                                    'time': bg.get('time', ''),
                                    'notes': bg.get('uno', ''),
                                    'status': 'cancelled'
                                })
                        
                        prescription_groups.append({
                            'group_id': f"removed_group_{baseline_groups.index(bg)}",
                            'time': bg.get('time', ''),
                            'dose': bg.get('dosage', ''),
                            'usage': bg.get('usage', ''),
                            'internal_external': bg.get('internal_external', ''),
                            'notes': bg.get('uno', ''),
                            'oil_class': bg.get('oil_class', ''),
                            'ingredients': bg.get('ingredients', []),
                            'medication_usage': (bg.get('medication_usage') or '').strip(),
                            'items': group_items,
                            'is_cancelled': True,
                            'is_group': True,
                            'change_type': 'cancelled'
                        })
            
            # If no allocations found, check for PrescriptionItem records as fallback
            if not prescription_groups and prescription_scheduling:
                items_qs = PrescriptionItem.objects.filter(prescription_scheduling=prescription_scheduling).all()
                prescription_is_cancelled = prescription_scheduling.status == 'cancelled'
                prescription_status = prescription_scheduling.status
                
                if items_qs.exists():
                    for item in items_qs:
                        prescription_groups.append({
                            'group_id': f"prescription_item_{item.id}",
                            'time': item.time or '',
                            'dose': item.dose or '',
                            'usage': getattr(item, 'usage', '') or '',
                            'internal_external': getattr(item, 'internal_external', '') or '',
                            'notes': item.notes or '',
                            'ingredients': [],
                            'ingredient_ids': [],
                            'items': [{
                                'id': f'prescription_{item.id}',
                                'type': 'prescription',
                                'item_name': item.item_name,
                                'dose': item.dose or '',
                                'quantity': item.quantity or '',
                                'time': item.time or '',
                                'usage': getattr(item, 'usage', '') or '',
                                'internal_external': getattr(item, 'internal_external', '') or '',
                                'notes': item.notes or '',
                                'status': getattr(item, 'status', 'active') if hasattr(item, 'status') else 'active'
                            }],
                            'is_group': True
                        })
        
        # Flatten for backward compatibility
        prescription_items = []
        for group in prescription_groups:
            prescription_items.extend(group['items'])
        
        # ===== THERAPY ITEMS (BookingItem) =====
        # Get all bookings for this patient on this date
        bookings = Booking.objects.filter(
            allocation__patient=patient,
            date=filter_date
        ).select_related('allocation').prefetch_related('items').order_by('allocation__therapy_name', 'timeslot')
        
        # Group therapy items by allocation and items_groups structure
        therapy_groups = {}
        
        for booking in bookings:
            if not booking.allocation:
                continue
                
            # Skip if booking is cancelled
            if booking.status == 'cancelled':
                continue
                
            allocation = booking.allocation
            therapy_name = allocation.therapy_name

            # Prefer slot time (HH:MM) for PDF "Time" column.
            # This is needed because the prescription details API currently powers the PDF,
            # and some roles may not receive complete therapy-time data from the separate API.
            slot_time = getattr(getattr(booking, 'timeslot', None), 'slot_time', None)
            booking_time_str = ''
            if slot_time:
                try:
                    booking_time_str = slot_time.strftime('%H:%M')
                except Exception:
                    booking_time_str = str(slot_time)
            
            # Get items_groups from allocation
            items_groups = allocation.items_groups if isinstance(allocation.items_groups, list) else []
            
            # Get all BookingItems for this booking
            booking_items = booking.items.all()
            
            # If we have items_groups, try to match BookingItems to groups
            if items_groups:
                item_map = {item.item_code: item for item in booking_items}
                item_map.update({item.item_name: item for item in booking_items if item.item_name not in item_map})
                
                for group_idx, group in enumerate(items_groups):
                    group_key = (allocation.id, group_idx)
                    dosage = group.get('dosage', '')
                    uno = group.get('uno', '')
                    
                    if group_key not in therapy_groups:
                        therapy_groups[group_key] = {
                            'therapy_name': therapy_name,
                            'therapy_id': allocation.id,
                            'dosage': dosage,
                            'usage': group.get('usage', ''),
                            'usage_array': group.get('usage_array', []),
                            'internal_external': group.get('internal_external', ''),
                            'uno': uno,
                            'oil_class': group.get('oil_class', '') or allocation.oil_class or '',
                            'ingredients': group.get('ingredients', []) or [],
                            'medication_usage': (group.get('medication_usage') or '').strip(),
                            'booking_id': booking.id,
                            'booking_status': booking.status,
                            # Used by prescription PDF generator.
                            'timeslot': booking_time_str,
                            'time': booking_time_str,
                            # Used by prescription PDF generator for "From Date"/"To Date".
                            'from_date': allocation.from_date.isoformat() if getattr(allocation, 'from_date', None) else '',
                            'to_date': allocation.to_date.isoformat() if getattr(allocation, 'to_date', None) else '',
                            'items': []
                        }
                    
                    # Match items from group to BookingItems
                    group_items = group.get('items', [])
                    for group_item in group_items:
                        item_code = group_item.get('item_code') or group_item.get('id') or ''
                        item_name = group_item.get('item_name') or group_item.get('text') or ''
                        
                        booking_item = None
                        if item_code and item_code in item_map:
                            booking_item = item_map[item_code]
                        elif item_name and item_name in item_map:
                            booking_item = item_map[item_name]
                        else:
                            for bi in booking_items:
                                if bi.item_name == item_name or bi.item_code == item_code:
                                    booking_item = bi
                                    break
                        
                        if booking_item:
                            therapy_groups[group_key]['items'].append({
                                'id': f'therapy_{booking_item.id}',
                                'type': 'therapy',
                                'item_name': booking_item.item_name,
                                'item_code': booking_item.item_code,
                                'dose': booking_item.dosage or dosage,
                                'quantity': '',
                                'time': '',
                                'notes': booking_item.uno or uno,
                                'status': booking_item.status
                            })
                        else:
                            therapy_groups[group_key]['items'].append({
                                'id': f'therapy_missing_{group_idx}_{len(therapy_groups[group_key]["items"])}',
                                'type': 'therapy',
                                'item_name': item_name,
                                'item_code': item_code,
                                'dose': dosage,
                                'quantity': '',
                                'time': '',
                                'notes': uno,
                                'status': 'removed',
                                'is_removed': True
                            })
            else:
                # Fallback: if no items_groups, show items individually grouped by booking
                group_key = (allocation.id, booking.id)
                if group_key not in therapy_groups:
                    therapy_groups[group_key] = {
                        'therapy_name': therapy_name,
                        'therapy_id': allocation.id,
                        'dosage': '',
                        'usage': allocation.usage or '',
                        'usage_array': [],
                        'internal_external': allocation.ext_int or '',
                        'uno': '',
                        'oil_class': allocation.oil_class or '',
                        'ingredients': [],
                        'medication_usage': '',
                        'booking_id': booking.id,
                        'booking_status': booking.status,
                        # Used by prescription PDF generator.
                        'timeslot': booking_time_str,
                        'time': booking_time_str,
                        # Used by prescription PDF generator for "From Date"/"To Date".
                        'from_date': allocation.from_date.isoformat() if getattr(allocation, 'from_date', None) else '',
                        'to_date': allocation.to_date.isoformat() if getattr(allocation, 'to_date', None) else '',
                        'items': []
                    }
                
                for item in booking_items:
                    therapy_groups[group_key]['items'].append({
                        'id': f'therapy_{item.id}',
                        'type': 'therapy',
                        'item_name': item.item_name,
                        'item_code': item.item_code,
                        'dose': item.dosage or '',
                        'quantity': '',
                        'time': '',
                        'notes': item.uno or '',
                        'status': item.status
                    })
        
        # Convert grouped structure to flat list for response
        therapy_items = []
        for group_key, group_data in therapy_groups.items():
            booking_is_cancelled = group_data['booking_status'] == 'cancelled'
            
            items_without_cancellation = []
            for item in group_data['items']:
                item_copy = item.copy()
                item_copy.pop('is_cancelled', None)
                items_without_cancellation.append(item_copy)
            
            therapy_items.append({
                'group_id': f"therapy_group_{group_key[0]}_{group_key[1]}",
                'therapy_name': group_data['therapy_name'],
                'therapy_id': group_data['therapy_id'],
                'dosage': group_data['dosage'],
                'usage': group_data.get('usage', ''),
                'usage_array': group_data.get('usage_array', []),
                'internal_external': group_data.get('internal_external', ''),
                'uno': group_data['uno'],
                'oil_class': group_data.get('oil_class', ''),
                'ingredients': group_data.get('ingredients', []),
                'booking_id': group_data['booking_id'],
                'booking_status': group_data['booking_status'],
                'booking_is_cancelled': booking_is_cancelled,
                # Used by prescription PDF generator for the "Time" column.
                'timeslot': group_data.get('timeslot', '') or group_data.get('time', '') or '',
                'time': group_data.get('time', '') or group_data.get('timeslot', '') or '',
                # Used by prescription PDF generator for "From Date"/"To Date".
                'from_date': group_data.get('from_date', '') or '',
                'to_date': group_data.get('to_date', '') or '',
                'items': items_without_cancellation,
                'is_group': True
            })
        
        return JsonResponse({
            'success': True,
            'patient_info': patient_info,
            'prescription_items': prescription_items,  # Flattened for backward compatibility
            'prescription_groups': prescription_groups,  # Grouped prescription items
            'therapy_items': therapy_items,  # Grouped therapy items
            'time_order_map': time_order_map,  # Chronological order ranking from masters
            'counts': {
                'total': len(prescription_items) + sum(len(g['items']) for g in therapy_items),
                'prescription': len(prescription_items),
                'prescription_groups': len(prescription_groups),
                'therapy': len(therapy_items)
            }
        })
        
    except Exception as e:
        import traceback
        return JsonResponse({'error': str(e), 'traceback': traceback.format_exc()}, status=500)

@csrf_exempt
@require_http_methods(["POST"])
@prescription_scheduling_api_access_required
def send_final_prescription_api(request):
    """
    API endpoint to send final prescriptions to procurement departments.
    Works with PrescriptionAllocation - updates status from draft to active.
    """
    try:
        from .models import PrescriptionAllocation
        
        data = json.loads(request.body)
        date = data.get('date')
        
        if not date:
            return JsonResponse({'error': 'Date is required'}, status=400)
        
        filter_date = parse_date(date)
        if not filter_date:
            return JsonResponse({'error': 'Invalid date format'}, status=400)
        
        # Check if prescription Final Schedule has already been run for this date
        from .models import PrescriptionFinalScheduleRun
        if PrescriptionFinalScheduleRun.objects.filter(run_date=filter_date).exists():
            return JsonResponse({
                'error': f'Prescription Final Schedule has already been generated for this date ({filter_date}).',
                'already_run': True
            }, status=400)

        # Get all draft or scheduled PrescriptionScheduling records for the specific date
        draft_prescriptions = PrescriptionScheduling.objects.filter(
            prescription_date=filter_date,
            status__in=['draft', 'scheduled']
        ).select_related('patient')
        
        if not draft_prescriptions.exists():
            return JsonResponse({'error': 'No draft or scheduled prescriptions found for the selected date'}, status=400)
        
        with transaction.atomic():
            updated_count = 0
            sent_to_departments = []
            
            for prescription_scheduling in draft_prescriptions:
                # Find ALL allocations that cover this date (capture everything active)
                active_allocations_for_date = PrescriptionAllocation.objects.filter(
                    patient=prescription_scheduling.patient,
                    from_date__lte=filter_date,
                    to_date__gte=filter_date
                ).exclude(status='cancelled')
                
                if active_allocations_for_date.exists():
                    combined_items_groups = []
                    master_department = None
                    
                    all_departments = []
                    for alloc in active_allocations_for_date:
                        # Determine department for this allocation
                        dep = determine_procurement_department_from_allocation(alloc)
                        if dep not in all_departments:
                            all_departments.append(dep)
                            
                        # Add items with allocation_id tracker
                        alloc_groups = alloc.items_groups
                        if isinstance(alloc_groups, str):
                            try: alloc_groups = json.loads(alloc_groups)
                            except: alloc_groups = []
                            
                        if isinstance(alloc_groups, list):
                            for group in alloc_groups:
                                if isinstance(group, dict):
                                    group_copy = group.copy()
                                    group_copy['allocation_id'] = alloc.id
                                    # Fallback fields from parent allocation if missing in group
                                    if not group_copy.get('usage') and alloc.usage:
                                        group_copy['usage'] = alloc.usage
                                    if not group_copy.get('time') and hasattr(alloc, 'timeslot') and alloc.timeslot:
                                        group_copy['time'] = alloc.timeslot.slot_time.strftime('%H:%M') if hasattr(alloc.timeslot, 'slot_time') else str(alloc.timeslot)
                                    if not group_copy.get('oil_class') and hasattr(alloc, 'oil_class') and alloc.oil_class:
                                        group_copy['oil_class'] = str(alloc.oil_class)
                                    if not group_copy.get('procured_from') and alloc.procured_from:
                                        group_copy['procured_from'] = alloc.procured_from
                                    
                                    combined_items_groups.append(group_copy)
                                else:
                                    combined_items_groups.append(group)
                        elif isinstance(alloc_groups, dict):
                            group_copy = alloc_groups.copy()
                            group_copy['allocation_id'] = alloc.id
                            combined_items_groups.append(group_copy)
                    
                    # Store all departments comma-separated
                    master_department = ", ".join(all_departments) if all_departments else 'IP Pharmacy'

                    # Update PrescriptionScheduling status to scheduled
                    prescription_scheduling.status = 'scheduled'
                    prescription_scheduling.sent_to = master_department
                    prescription_scheduling.scheduled_by = request.user
                    prescription_scheduling.save()
                    
                    # Log the change with combined items_groups as a baseline
                    PrescriptionChangeLog.objects.create(
                        patient=prescription_scheduling.patient,
                        prescription_date=filter_date,
                        action='status_change',
                        changed_by=request.user,
                        before_values={'status': prescription_scheduling.status},
                        after_values={
                            'status': 'scheduled', 
                            'sent_to': master_department,
                            'items_groups': combined_items_groups
                        },
                        description=f'Prescription sent to {master_department} for date {filter_date} (Captured {active_allocations_for_date.count()} allocations)'
                    )
                    
                    updated_count += 1
                    for d in all_departments:
                        if d not in sent_to_departments:
                            sent_to_departments.append(d)
            
            # Create/Update run marker for prescription Final Schedule to lock it for this date
            try:
                PrescriptionFinalScheduleRun.objects.update_or_create(
                    run_date=filter_date,
                    defaults={
                        'status': 'success',
                        'ran_by': request.user if request.user.is_authenticated else None,
                        'message': f'Prescription Final Schedule generated for {updated_count} prescriptions.',
                        'stats': {
                            'updated_count': updated_count,
                            'departments': sent_to_departments,
                            'source': 'prescription_scheduling'
                        }
                    }
                )
            except Exception as e:
                print(f"Error creating PrescriptionFinalScheduleRun marker: {e}")

        # Write to centralized authentication.AuditLog (who clicked Final Schedule)
        try:
            from authentication.views import log_audit_event
            if getattr(request, 'user', None) and request.user.is_authenticated:
                log_audit_event(
                    user=request.user,
                    action='final_sched_rx',
                    description=f"Final Schedule (Prescription) run for {filter_date}",
                    status='success',
                    object_type='PrescriptionFinalScheduleRun',
                    object_id=str(filter_date),
                    additional_data={
                        'module': 'prescription_scheduling',
                        'date': filter_date.isoformat(),
                        'updated_count': updated_count,
                        'departments': sent_to_departments,
                    },
                    request=request,
                )
        except Exception:
            pass
        
        return JsonResponse({
            'success': True,
            'message': f'Successfully sent {updated_count} prescriptions to {", ".join(sent_to_departments)}',
            'updated_count': updated_count,
            'departments': sent_to_departments
        })
        
    except json.JSONDecodeError:
        return JsonResponse({'error': 'Invalid JSON'}, status=400)
    except Exception as e:
        return JsonResponse({'error': str(e)}, status=500)

@csrf_exempt
@require_http_methods(["GET"])
@prescription_scheduling_api_access_required
def get_change_log_api(request):
    """
    API endpoint to get change log for a patient's prescription.
    """
    try:
        patient_id = request.GET.get('patient_id')
        date = request.GET.get('date')
        
        if not patient_id or not date:
            return JsonResponse({'error': 'patient_id and date are required'}, status=400)
        
        filter_date = parse_date(date)
        if not filter_date:
            return JsonResponse({'error': 'Invalid date format'}, status=400)
        
        # Get change log entries
        change_logs = PrescriptionChangeLog.objects.filter(
            patient_id=patient_id,
            prescription_date=filter_date
        ).select_related('changed_by').order_by('-timestamp')
        
        change_log_data = []
        for log in change_logs:
            change_log_data.append({
                'action': log.get_action_display(),
                'patient_name': log.patient.pat_name,
                'date': log.prescription_date.isoformat(),
                'changed_by': log.changed_by.get_full_name() or log.changed_by.username,
                'timestamp': log.timestamp.isoformat(),
                'before_values': log.before_values,
                'after_values': log.after_values,
                'description': log.description
            })
        
        return JsonResponse({
            'success': True,
            'change_log': change_log_data
        })
        
    except Exception as e:
        return JsonResponse({'error': str(e)}, status=500)

@csrf_exempt
@require_http_methods(["POST"])
@prescription_scheduling_api_access_required
def update_prescription_status_api(request):
    """
    API endpoint to update prescription status (called from procurement dashboards).
    Works with PrescriptionAllocation.
    """
    try:
        from .models import PrescriptionAllocation
        
        data = json.loads(request.body)
        patient_id = data.get('patient_id')
        date = data.get('date')
        new_status = data.get('status')
        department = data.get('department')
        
        if not all([patient_id, date, new_status]):
            return JsonResponse({'error': 'patient_id, date, and status are required'}, status=400)
        
        filter_date = parse_date(date)
        if not filter_date:
            return JsonResponse({'error': 'Invalid date format'}, status=400)
        
        # Get PrescriptionScheduling for the specific date (per-date processing)
        prescription_scheduling = PrescriptionScheduling.objects.filter(
            patient_id=patient_id,
            prescription_date=filter_date
        ).first()
        
        if not prescription_scheduling:
            return JsonResponse({'error': 'Prescription not found'}, status=404)
        
        old_status = prescription_scheduling.status
        
        with transaction.atomic():
            # Update PrescriptionScheduling status (only for this specific date)
            prescription_scheduling.status = new_status
            if new_status == 'dispatched':
                prescription_scheduling.dispatched_from = department
                prescription_scheduling.dispatched_at = timezone.now()
            prescription_scheduling.save()
            
            # Log the change
            PrescriptionChangeLog.objects.create(
                patient=prescription_scheduling.patient,
                prescription_date=filter_date,
                action='status_change',
                changed_by=request.user,
                before_values={'status': old_status},
                after_values={'status': new_status, 'dispatched_from': department},
                description=f'Status changed from {old_status} to {new_status} by {department} for date {filter_date}'
            )
        
        return JsonResponse({
            'success': True,
            'message': f'Prescription status updated to {new_status}'
        })
        
    except json.JSONDecodeError:
        return JsonResponse({'error': 'Invalid JSON'}, status=400)
    except Exception as e:
        return JsonResponse({'error': str(e)}, status=500)

def determine_procurement_department(prescription):
    """
    Determine which procurement department should handle the prescription.
    This is a simple implementation - you can make it more sophisticated.
    """
    # Check if patient is IP (inpatient)
    if hasattr(prescription.patient, 'room_no') and prescription.patient.room_no:
        return 'IP Pharmacy'
    
    # Check prescription items for kashaya/ayurvedic medicines
    for item in prescription.items.all():
        if any(keyword in item.item_name.lower() for keyword in ['kashaya', 'kashayam', 'taila', 'oil']):
            return 'Kashaya Room'
    
    # Default to IP Pharmacy
    return 'IP Pharmacy'

def determine_procurement_department_from_allocation(allocation):
    """
    Determine which procurement department should handle the prescription allocation.
    Works with PrescriptionAllocation instead of PrescriptionScheduling.
    """
    # Check if patient is IP (inpatient) - check pat_room_no
    if hasattr(allocation.patient, 'pat_room_no') and allocation.patient.pat_room_no:
        return 'IP Pharmacy'
    
    # Check prescription items_groups for kashaya/ayurvedic medicines
    items_groups = allocation.items_groups if isinstance(allocation.items_groups, list) else []
    for group in items_groups:
        for item in group.get('items', []):
            item_name = item.get('item_name', '').lower()
            if any(keyword in item_name for keyword in ['kashaya', 'kashayam', 'taila', 'oil']):
                return 'Kashaya Room'
    
    # Default to IP Pharmacy
    return 'IP Pharmacy'

def log_prescription_change(patient, prescription_date, action, changed_by, before_values=None, after_values=None, description=None):
    """
    Helper function to log prescription changes.
    """
    PrescriptionChangeLog.objects.create(
        patient=patient,
        prescription_date=prescription_date,
        action=action,
        changed_by=changed_by,
        before_values=before_values,
        after_values=after_values,
        description=description
    )

def _rx_to_date(val):
    if val is None:
        return None
    if hasattr(val, 'date') and callable(val.date):
        try:
            return val.date()
        except Exception:
            pass
    from datetime import date as _date_cls
    if isinstance(val, _date_cls):
        return val
    try:
        return datetime.strptime(str(val).strip()[:10], '%Y-%m-%d').date()
    except Exception:
        return None


def _rx_normalize_reg_variants(reg_no):
    raw = str(reg_no or '').strip()
    digits = ''.join(ch for ch in raw if ch.isdigit())
    variants = [raw] if raw else []
    if digits:
        variants.append(digits)
        variants.append(digits.lstrip('0') or '0')
        if len(digits) <= 6:
            for pad in (4, 5, 6):
                variants.append(digits.zfill(pad))
    return digits, list(dict.fromkeys(v for v in variants if v))


def _rx_clean_item_code(val):
    if val is None:
        return ''
    s = str(val).strip()
    if not s:
        return ''
    try:
        f = float(s)
        if f.is_integer():
            return str(int(f))
    except Exception:
        pass
    return s


def _rx_safe_int(val, default=0):
    if val is None:
        return default
    try:
        return int(float(str(val).strip()))
    except Exception:
        return default


def _rx_lookup_doctor_name(code_str, connections_obj):
    d_code = str(code_str or '').strip()
    if not d_code or d_code == '0':
        return None
    candidates = [d_code]
    if d_code.isdigit():
        candidates.extend([d_code.lstrip('0') or '0', d_code.zfill(3), d_code.zfill(4)])
    candidates = list(dict.fromkeys(c for c in candidates if c))
    for db_name in ('therapy_db', 'iptherapy_db'):
        try:
            with connections_obj[db_name].cursor() as cursor:
                placeholders = ', '.join(['%s'] * len(candidates))
                for table_name in ('[dbo].[Doctor_Master_New]', '[dbo].[doctor_master]'):
                    try:
                        cursor.execute(
                            f"SELECT Doct_Code, Doct_Name FROM {table_name} WHERE Doct_Code IN ({placeholders})",
                            candidates,
                        )
                        row = cursor.fetchone()
                        if row and row[1]:
                            return str(row[1]).strip()
                    except Exception:
                        continue
        except Exception:
            continue
    return None


def _rx_build_history_from_local_allocations(reg_variants, cutoff_date, patient_doctor_name, exclude_ongoing_before=None):
    """
    Build latest previous-visit prescription history from local Django PrescriptionAllocation.
    When `exclude_ongoing_before` (e.g. today_local) is provided (used when Registration's
    current visit date is unavailable), clusters whose prescriptions are still active
    (max_end >= exclude_ongoing_before) are treated as the current visit and excluded.
    Returns (history_list, latest_doa_date, fallback_patient_name, fallback_doctor_name).
    """
    from .models import PrescriptionAllocation

    qs = (
        PrescriptionAllocation.objects.filter(
            patient__pat_reg_no__in=reg_variants,
            from_date__lt=cutoff_date,
        )
        .select_related('patient', 'allocated_by')
        .order_by('from_date', 'created_at', 'id')
    )

    valid_allocs = []
    for p in qs:
        # Exclude allocations cancelled across their entire original duration before starting
        if (
            p.status == 'cancelled'
            and p.cancelled_date_from
            and p.cancelled_date_to
            and p.from_date
            and p.to_date
            and p.cancelled_date_from <= p.from_date
            and p.cancelled_date_to >= p.to_date
        ):
            continue
        valid_allocs.append(p)

    if not valid_allocs:
        return [], None, None, None

    # Cluster allocations into distinct visits (a gap > 21 days from previous visit's max date starts a new visit)
    clusters = []
    cur_cluster = []
    cur_max_end = None
    for p in valid_allocs:
        p_start = p.from_date
        p_end = p.to_date or p.from_date
        if not cur_cluster:
            cur_cluster = [p]
            cur_max_end = p_end
        else:
            gap_days = (p_start - cur_max_end).days if (p_start and cur_max_end) else 0
            if gap_days > 21:
                clusters.append((cur_cluster, cur_max_end))
                cur_cluster = [p]
                cur_max_end = p_end
            else:
                cur_cluster.append(p)
                if p_end and (cur_max_end is None or p_end > cur_max_end):
                    cur_max_end = p_end
    if cur_cluster:
        clusters.append((cur_cluster, cur_max_end))

    if exclude_ongoing_before is not None:
        past_clusters = [
            (cl, max_end) for cl, max_end in clusters
            if max_end is not None and max_end < exclude_ongoing_before
        ]
        if not past_clusters:
            return [], None, None, None
        latest_cluster = past_clusters[-1][0]
    else:
        latest_cluster = clusters[-1][0]
    latest_doa_date = min(p.from_date for p in latest_cluster if p.from_date)
    pat_name = None
    doc_name_fallback = patient_doctor_name

    grouped = {}
    for idx, p in enumerate(latest_cluster):
        if not pat_name and p.patient and p.patient.pat_name:
            pat_name = p.patient.pat_name.strip()
        if not doc_name_fallback and p.allocated_by:
            full_name = (p.allocated_by.get_full_name() or p.allocated_by.username or '').strip()
            if full_name:
                doc_name_fallback = full_name

        date_str = p.from_date.isoformat() if p.from_date else ''
        if not date_str:
            continue

        raw_groups = p.items_groups
        if isinstance(raw_groups, str):
            try:
                raw_groups = json.loads(raw_groups)
            except Exception:
                raw_groups = []
        if isinstance(raw_groups, dict):
            raw_groups = [raw_groups]
        if not isinstance(raw_groups, list):
            raw_groups = []

        items_out = []
        for g_idx, grp in enumerate(raw_groups):
            if not isinstance(grp, dict):
                continue
            grp_items = grp.get('items') or []
            if not isinstance(grp_items, list):
                continue
            dosage = str(grp.get('dosage') or '').strip()
            uom = str(grp.get('uno') or grp.get('uom') or '').strip()
            grp_usage_parts = []
            if p.usage and str(p.usage).strip():
                grp_usage_parts.append(str(p.usage).strip())
            med_usage = str(grp.get('medication_usage') or '').strip()
            if med_usage and med_usage not in grp_usage_parts:
                grp_usage_parts.append(med_usage)
            usage_str = ' | '.join(grp_usage_parts) if grp_usage_parts else str(grp.get('usage') or '').strip()
            int_ext = str(p.scope or grp.get('internal_external') or '').strip()

            raw_ingreds = grp.get('ingredients') or []
            ingred_names = []
            if isinstance(raw_ingreds, list):
                for ig in raw_ingreds:
                    if isinstance(ig, dict):
                        nm = str(ig.get('name') or ig.get('ingredient_name') or '').strip()
                    else:
                        nm = str(ig or '').strip()
                    if nm and nm != '-':
                        ingred_names.append(nm)
            elif isinstance(raw_ingreds, str) and raw_ingreds.strip() not in ('', '-'):
                ingred_names.append(raw_ingreds.strip())
            ingred_str = ', '.join(dict.fromkeys(ingred_names))

            for it in grp_items:
                if isinstance(it, dict):
                    item_name = str(it.get('item_name') or it.get('name') or it.get('item_code') or '').strip()
                else:
                    item_name = str(it or '').strip()
                if not item_name:
                    continue
                items_out.append({
                    'item_name': item_name,
                    'dosage': dosage,
                    'uom': uom,
                    'usage': usage_str,
                    'seq1': g_idx + 1,
                    'ingred': ingred_str,
                    'duration': str(p.days or ''),
                    'int_ext': int_ext,
                    'start_date': p.from_date.isoformat() if p.from_date else None,
                    'end_date': p.to_date.isoformat() if p.to_date else None,
                })

        if not items_out:
            continue

        if date_str not in grouped:
            grouped[date_str] = {'date': date_str, 'prescriptions': []}
        grouped[date_str]['prescriptions'].append({
            'seq': idx + 1,
            'doctor_code': '',
            'doctor_name': doc_name_fallback or 'N/A',
            'items': items_out,
        })

    history_list = [grouped[d] for d in sorted(grouped.keys())]
    return history_list, latest_doa_date, pat_name, doc_name_fallback


def _fetch_previous_prescription_history(reg_no):
    """
    Shared helper to fetch the latest PAST visit's prescription history for a patient.
    Uses `therapy_db.[dbo].[Registration].pat_visit_date` to exclude the current visit
    accurately (so returning patients on Day 1 without current-visit rows in legacy DB
    and OP patients both load their previous visit cleanly), and combines live
    `iptherapy_db.[dbo].[Prescription]` with local Django `PrescriptionAllocation`
    fallback / newer-visit support.

    Returns dict:
        {
            'history_list': [...],
            'previous_doa': 'DD/MM/YYYY' or '',
            'doctor_name': str,
            'patient_name': str,
            'debug': dict,
        }
    """
    from django.db import connections

    debug_info = {}
    clean_digits, reg_variants = _rx_normalize_reg_variants(reg_no)
    if not clean_digits:
        raise ValueError('Invalid registration number format')

    debug_info['queried_reg_no'] = clean_digits
    today_local = timezone.localdate()

    # 1. Resolve current visit date, patient name, and registration doctor code from therapy_db
    current_visit_date = None
    reg_patient_name = None
    patient_doctor_name = None
    try:
        with connections['therapy_db'].cursor() as cursor:
            cursor.execute(
                "SELECT pat_visit_date, pat_name, doctcode FROM [dbo].[Registration] WHERE pat_reg_no = %s",
                [int(clean_digits)],
            )
            reg_row = cursor.fetchone()
            if reg_row:
                current_visit_date = _rx_to_date(reg_row[0])
                if reg_row[1]:
                    reg_patient_name = str(reg_row[1]).strip()
                if reg_row[2]:
                    patient_doctor_name = _rx_lookup_doctor_name(reg_row[2], connections)
    except Exception as e:
        debug_info['registration_lookup_error'] = str(e)

    debug_info['current_visit_date'] = current_visit_date.isoformat() if current_visit_date else None

    # 2. Fetch prescriptions from iptherapy_db.[dbo].[Prescription] (using string matching for varchar column)
    ip_all_rows = []
    try:
        with connections['iptherapy_db'].cursor() as cursor:
            placeholders = ', '.join(['%s'] * len(reg_variants))
            query = f"""
                SELECT *
                FROM [dbo].[Prescription]
                WHERE Pat_Reg_No IN ({placeholders})
                ORDER BY Rdate DESC
            """
            fallback_query = f"""
                SELECT *
                FROM [dbo].[Prescribtion]
                WHERE Pat_Reg_No IN ({placeholders})
                ORDER BY Rdate DESC
            """
            debug_info['query'] = query
            try:
                cursor.execute(query, reg_variants)
            except Exception:
                debug_info['primary_query_failed'] = True
                cursor.execute(fallback_query, reg_variants)

            if cursor.description:
                columns = [col[0] for col in cursor.description]
                col_map = {col.lower(): index for index, col in enumerate(columns)}
                raw_rows = cursor.fetchall()
            else:
                raw_rows = []
                col_map = {}

            def _get_col(r, *names):
                for nm in names:
                    idx = col_map.get(nm)
                    if idx is not None:
                        val = r[idx]
                        if val is not None:
                            return val
                return None

            for row in raw_rows:
                raw_doc = _get_col(row, 'pres_doc_code', 'pres_doct_code')
                doc_code = str(raw_doc).strip() if (raw_doc is not None and str(raw_doc).strip() != '0') else ''
                doa_raw = _get_col(row, 'doa')
                doa_d = _rx_to_date(doa_raw)
                if doa_d and doa_d.year <= 1900:
                    doa_d = None
                rdate_raw = _get_col(row, 'rdate')
                rdate_d = _rx_to_date(rdate_raw)

                if not reg_patient_name:
                    p_nm = _get_col(row, 'pat_name')
                    if p_nm and str(p_nm).strip():
                        reg_patient_name = str(p_nm).strip()

                ip_all_rows.append({
                    'Pres_Date': rdate_raw,
                    'Pres_Date_date': rdate_d,
                    'Pres_Item_Code': _rx_clean_item_code(_get_col(row, 'pres_item_code')),
                    'Pres_Item_Dosage': str(_get_col(row, 'pres_item_dosage') or '').strip(),
                    'Pres_Item_Uom': str(_get_col(row, 'pres_item_uom') or '').strip(),
                    'Pres_Item_Usage': str(_get_col(row, 'pres_item_usage') or '').strip(),
                    'Pres_Item_Seq': _get_col(row, 'pres_item_seq'),
                    'Pres_Item_Seq1': _get_col(row, 'pres_item_seq1'),
                    'Ingred': str(_get_col(row, 'ingred') or '').strip(),
                    'Pres_Days': str(_get_col(row, 'pres_days', 'pres_item_days', 'pres_time_period') or '').strip(),
                    'Pres_Doct_Code': doc_code,
                    'Pres_Int_Ext': str(_get_col(row, 'pres_int_ext') or '').strip(),
                    'Pres_From': _get_col(row, 'pres_from'),
                    'Pres_To': _get_col(row, 'pres_to'),
                    'DOA': doa_raw,
                    'DOA_date': doa_d,
                })
    except Exception as e:
        debug_info['iptherapy_fetch_error'] = str(e)

    # Filter ip_all_rows to the latest PAST admission
    ip_selected_rows = []
    ip_latest_past_doa = None
    if ip_all_rows:
        unique_doas = sorted(
            list({r['DOA_date'] for r in ip_all_rows if r.get('DOA_date') is not None}),
            reverse=True,
        )
        if current_visit_date is not None:
            # IP patient: strictly before current visit date (works even if current visit has 0 rows in legacy DB)
            past_doas = [d for d in unique_doas if d < current_visit_date]
            if past_doas:
                ip_latest_past_doa = past_doas[0]
                ip_selected_rows = [
                    r for r in ip_all_rows
                    if r.get('DOA_date') == ip_latest_past_doa
                    and (r.get('Pres_Date_date') is None or r['Pres_Date_date'] < current_visit_date)
                ]
        else:
            # OP patient or Registration unavailable: exclude today/future rows
            past_doas = [d for d in unique_doas if d < today_local]
            if past_doas:
                ip_latest_past_doa = past_doas[0]
                ip_selected_rows = [
                    r for r in ip_all_rows
                    if r.get('DOA_date') == ip_latest_past_doa
                    and (r.get('Pres_Date_date') is None or r['Pres_Date_date'] < today_local)
                ]
            elif not unique_doas:
                ip_selected_rows = [
                    r for r in ip_all_rows
                    if r.get('Pres_Date_date') is not None and r['Pres_Date_date'] < today_local
                ]

    # 3. Also check local Django PrescriptionAllocation for previous visit (cutoff < current_visit_date or < today)
    local_cutoff = current_visit_date if current_visit_date is not None else today_local
    local_history_list = []
    local_latest_doa = None
    local_pat_name = None
    local_doc_name = None
    try:
        local_history_list, local_latest_doa, local_pat_name, local_doc_name = (
            _rx_build_history_from_local_allocations(
                reg_variants,
                local_cutoff,
                patient_doctor_name,
                exclude_ongoing_before=(today_local if current_visit_date is None else None),
            )
        )
    except Exception as e:
        debug_info['local_allocation_fetch_error'] = str(e)

    # Decide whether to use local Django allocations vs legacy iptherapy_db rows
    use_local = False
    if not ip_selected_rows and local_history_list:
        use_local = True
    elif ip_selected_rows and local_history_list and local_latest_doa:
        # If local Django has a clearly newer previous visit (> 21 days after iptherapy_db's latest past DOA),
        # prefer the newer Django visit.
        if ip_latest_past_doa is None or (local_latest_doa - ip_latest_past_doa).days > 21:
            use_local = True

    if use_local:
        debug_info['source'] = 'local_prescription_allocation'
        doa_display = local_latest_doa.strftime('%d/%m/%Y') if local_latest_doa else ''
        return {
            'history_list': local_history_list,
            'previous_doa': doa_display,
            'doctor_name': patient_doctor_name or local_doc_name or 'N/A',
            'patient_name': reg_patient_name or local_pat_name or 'Unknown',
            'debug': debug_info,
        }

    if not ip_selected_rows:
        debug_info['source'] = 'none'
        return {
            'history_list': [],
            'previous_doa': '',
            'doctor_name': patient_doctor_name or 'N/A',
            'patient_name': reg_patient_name or 'Unknown',
            'debug': debug_info,
        }

    debug_info['source'] = 'iptherapy_db'

    # 4. Resolve item names (iptherapy_db.[dbo].[item_Master] + local masters.ItemMaster fallback)
    item_codes = {row['Pres_Item_Code'] for row in ip_selected_rows if row.get('Pres_Item_Code')}
    item_map = {}
    if item_codes:
        try:
            with connections['iptherapy_db'].cursor() as cursor:
                codes_list = list(item_codes)
                placeholders = ', '.join(['%s'] * len(codes_list))
                cursor.execute(
                    f"SELECT item_code, item_name FROM [dbo].[item_Master] WHERE item_code IN ({placeholders})",
                    codes_list,
                )
                for r in cursor.fetchall():
                    item_map[_rx_clean_item_code(r[0])] = str(r[1] or '').strip()
        except Exception as e:
            debug_info['item_fetch_error'] = str(e)

        missing_codes = [c for c in item_codes if c not in item_map]
        if missing_codes:
            try:
                from masters.models import ItemMaster as LocalItemMaster
                for im in LocalItemMaster.objects.filter(item_code__in=missing_codes):
                    item_map[str(im.item_code).strip()] = str(im.item_name or '').strip()
            except Exception:
                pass

    # 5. Resolve doctor names from doctor codes on history rows
    doctor_codes = {row['Pres_Doct_Code'] for row in ip_selected_rows if row.get('Pres_Doct_Code')}
    doctor_map = {}
    if doctor_codes:
        for db_name in ('therapy_db', 'iptherapy_db'):
            try:
                with connections[db_name].cursor() as cursor:
                    doc_list = list(doctor_codes)
                    placeholders = ', '.join(['%s'] * len(doc_list))
                    for table_name in ('[dbo].[Doctor_Master_New]', '[dbo].[doctor_master]'):
                        try:
                            cursor.execute(
                                f"SELECT Doct_Code, Doct_Name FROM {table_name} WHERE Doct_Code IN ({placeholders})",
                                doc_list,
                            )
                            for r in cursor.fetchall():
                                k = str(r[0]).strip()
                                v = str(r[1] or '').strip()
                                doctor_map[k] = v
                                if k.startswith('0'):
                                    doctor_map[k.lstrip('0')] = v

                            remaining = [c for c in doc_list if str(c).strip() not in doctor_map]
                            for c in remaining:
                                if c.isdigit():
                                    cursor.execute(
                                        f"SELECT Doct_Name FROM {table_name} WHERE Doct_Code = %s",
                                        [c.zfill(4)],
                                    )
                                    res = cursor.fetchone()
                                    if res and res[0]:
                                        doctor_map[str(c).strip()] = str(res[0]).strip()
                        except Exception:
                            continue
            except Exception as e:
                debug_info[f'doctor_fetch_error_{db_name}'] = str(e)

    # 6. Group by Date (ASC) then Prescription Seq (ASC)
    grouped_history = {}
    first_resolved_doc = None
    for row in ip_selected_rows:
        rdate_d = row.get('Pres_Date_date')
        if rdate_d:
            date_str = rdate_d.isoformat()
        else:
            rdate = row.get('Pres_Date')
            if not rdate:
                continue
            date_str = rdate.strftime('%Y-%m-%d') if hasattr(rdate, 'strftime') else str(rdate).split(' ')[0]

        if date_str not in grouped_history:
            grouped_history[date_str] = {'date': date_str, 'prescriptions': {}}

        seq = _rx_safe_int(row.get('Pres_Item_Seq'), 0)
        if seq not in grouped_history[date_str]['prescriptions']:
            d_code = row.get('Pres_Doct_Code', '')
            d_name = doctor_map.get(d_code)
            if not d_name and d_code:
                d_name = f"Dr. {d_code}"
            if not d_name or d_name == 'N/A':
                d_name = patient_doctor_name or 'N/A'
            if not first_resolved_doc and d_name and d_name != 'N/A':
                first_resolved_doc = d_name

            grouped_history[date_str]['prescriptions'][seq] = {
                'seq': seq,
                'doctor_code': d_code,
                'doctor_name': d_name,
                'items': [],
            }

        item_code_str = row.get('Pres_Item_Code', '')
        item_name = item_map.get(item_code_str, f"Item {item_code_str}")
        grouped_history[date_str]['prescriptions'][seq]['items'].append({
            'item_name': item_name,
            'dosage': row.get('Pres_Item_Dosage') or '',
            'uom': row.get('Pres_Item_Uom') or '',
            'usage': row.get('Pres_Item_Usage') or '',
            'seq1': _rx_safe_int(row.get('Pres_Item_Seq1'), 0),
            'ingred': row.get('Ingred') or '',
            'duration': row.get('Pres_Days') or '',
            'int_ext': row.get('Pres_Int_Ext') or '',
            'start_date': row.get('Pres_From'),
            'end_date': row.get('Pres_To'),
        })

    history_list = []
    for date_str in sorted(grouped_history.keys()):
        date_data = grouped_history[date_str]
        pres_list = list(date_data['prescriptions'].values())
        pres_list.sort(key=lambda x: x['seq'])
        history_list.append({
            'date': date_str,
            'prescriptions': pres_list,
        })

    doa_display = ip_latest_past_doa.strftime('%d/%m/%Y') if ip_latest_past_doa else ''
    return {
        'history_list': history_list,
        'previous_doa': doa_display,
        'doctor_name': patient_doctor_name or first_resolved_doc or 'N/A',
        'patient_name': reg_patient_name or 'Unknown',
        'debug': debug_info,
    }


@csrf_exempt
@require_http_methods(["GET"])
@prescription_history_api_access_required
def get_previous_prescriptions_api(request):
    """
    API to fetch previous-visit prescription history for a patient.
    Uses live 'iptherapy_db.[dbo].[Prescription]' + local 'PrescriptionAllocation' fallback.
    """
    debug_info = {}
    try:
        patient_id = request.GET.get('patient_id')
        reg_no_param = request.GET.get('registration_no')

        if not patient_id and not reg_no_param:
            return JsonResponse({'success': False, 'error': 'Patient ID or Registration Number required'}, status=400)

        reg_no = None
        if reg_no_param:
            reg_no = reg_no_param
        elif patient_id:
            try:
                from .models import PatientSnapshot
                patient = PatientSnapshot.objects.get(pk=patient_id)
                reg_no = patient.pat_reg_no
            except Exception:
                pass

        if not reg_no:
            return JsonResponse({'success': False, 'error': 'Could not determine registration number'}, status=400)

        try:
            result = _fetch_previous_prescription_history(reg_no)
        except ValueError as ve:
            return JsonResponse({'success': False, 'error': str(ve)}, status=400)

        debug_info = result.get('debug', {})
        history_list = result['history_list']
        return JsonResponse({
            'success': True,
            'data': history_list,
            'previous_doa': result['previous_doa'],
            'doctor_name': result['doctor_name'],
            'count': len(history_list),
            'debug': debug_info,
        })

    except Exception as e:
        import traceback
        error_details = traceback.format_exc()
        return JsonResponse({
            'success': False,
            'error': str(e),
            'traceback': error_details,
            'debug_info': debug_info,
        }, status=500)


@csrf_exempt
@require_http_methods(["GET"])
@prescription_history_download_access_required
def download_prescription_history_api(request):
    """
    API to download previous-visit prescription history as PDF or Excel.
    Uses the same shared helper as `get_previous_prescriptions_api`.
    """
    try:
        from MySql_Data_pull.models import Registration

        patient_id = request.GET.get('patient_id')
        reg_no_param = request.GET.get('registration_no')
        download_format = request.GET.get('format', 'pdf').lower()

        reg_no = None
        patient_name = "Unknown"

        if reg_no_param:
            reg_no = reg_no_param
        elif patient_id:
            try:
                from .models import PatientSnapshot
                patient = PatientSnapshot.objects.get(pk=patient_id)
                reg_no = patient.pat_reg_no
                patient_name = patient.pat_name or "Unknown"
            except Exception:
                pass

        if not reg_no:
            return HttpResponse("Could not determine registration number", status=400)

        try:
            result = _fetch_previous_prescription_history(reg_no)
        except ValueError as ve:
            return HttpResponse(str(ve), status=400)

        history_list = result['history_list']
        doa_display = result['previous_doa']
        patient_doctor_name = result['doctor_name']
        if patient_name == "Unknown" and result.get('patient_name'):
            patient_name = result['patient_name']

        if patient_name == "Unknown":
            try:
                clean_digits = ''.join(ch for ch in str(reg_no) if ch.isdigit())
                if clean_digits:
                    reg_pat = Registration.objects.using('therapy_db').filter(pat_reg_no=int(clean_digits)).first()
                    if reg_pat and reg_pat.pat_name:
                        patient_name = reg_pat.pat_name.strip()
            except Exception:
                pass
        
        if download_format == 'excel':
            import openpyxl
            wb = openpyxl.Workbook()
            ws = wb.active
            ws.title = "Prescription History"
            
            ws.append(["Patient Name:", patient_name])
            ws.append(["Previous Admission (DOA):", str(doa_display)])
            ws.append(["Doctor In-Charge:", str(patient_doctor_name or "N/A")])
            ws.append([])
            
            headers = ["Date", "Medicine", "Usage", "Ext/Int"]
            ws.append(headers)
            
            for entry in history_list:
                date_val = entry['date']
                for pres in entry['prescriptions']:
                    items = pres['items']
                    if not items: continue
                    
                    # Group items by seq1
                    seq1_map = {}
                    for it in items:
                        s1 = it.get('seq1', 0)
                        if s1 not in seq1_map: seq1_map[s1] = []
                        seq1_map[s1].append(it)
                    
                    sorted_s1_list = sorted(seq1_map.keys())
                    
                    group_texts = []
                    for s1 in sorted_s1_list:
                        g_items = seq1_map[s1]
                        names = " + ".join([it['item_name'] for it in g_items])
                        first_it = g_items[0]
                        dosage = str(first_it.get('dosage') or '').strip()
                        uom = str(first_it.get('uom') or '').strip()
                        
                        g_str = f"[{names}]"
                        if dosage: g_str += f" {dosage}"
                        if uom: g_str += f" {uom}"
                        group_texts.append(g_str)
                    
                    combined_med = " + ".join(group_texts)
                    first_it = items[0]
                    ws.append([
                        date_val,
                        combined_med,
                        first_it.get('usage') or "-",
                        first_it.get('int_ext') or "-"
                    ])
                    
            for col in ws.columns:
                max_length = 0
                column = col[0].column_letter
                for cell in col:
                    try:
                         if len(str(cell.value)) > max_length: max_length = len(str(cell.value))
                    except: pass
                ws.column_dimensions[column].width = (max_length + 2)
                
            response = HttpResponse(content_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet')
            response['Content-Disposition'] = f'attachment; filename="prescription_history_{reg_no}.xlsx"'
            wb.save(response)
            return response
            
        else:
            from reportlab.lib import colors
            from reportlab.lib.pagesizes import letter
            from reportlab.platypus import SimpleDocTemplate, Table, TableStyle, Paragraph, Spacer
            from reportlab.lib.styles import getSampleStyleSheet
            from reportlab.lib.units import inch
            import io
            
            buffer = io.BytesIO()
            doc = SimpleDocTemplate(buffer, pagesize=letter)
            elements = []
            styles = getSampleStyleSheet()
            
            title_style = styles['Heading1']
            title_style.alignment = 1 
            elements.append(Paragraph("Prescription History", title_style))
            elements.append(Spacer(1, 12))
            
            elements.append(Paragraph(f"<b>Patient Name:</b> {patient_name}", styles['Normal']))
            elements.append(Paragraph(f"<b>Registration No:</b> {reg_no}", styles['Normal']))
            if doa_display:
                elements.append(Paragraph(f"<b>Previous DOA:</b> {doa_display}", styles['Normal']))
            if patient_doctor_name:
                elements.append(Paragraph(f"<b>Doctor In-Charge:</b> {patient_doctor_name}", styles['Normal']))
            elements.append(Spacer(1, 15))
            
            if not history_list:
                 elements.append(Paragraph("No history found.", styles['Normal']))
            else:

                for entry in history_list:
                    # Move date label ABOVE each section
                    elements.append(Paragraph(f"<b>Date: {entry['date']}</b>", styles['Normal']))
                    elements.append(Spacer(1, 10))
                    
                    table_data = [["Medicine", "Usage", "Ext/Int"]]
                    
                    for pres in entry['prescriptions']:
                        items = pres['items']
                        if not items: continue

                        # Group by seq1
                        seq1_map = {}
                        for it in items:
                            s1 = it.get('seq1', 0)
                            if s1 not in seq1_map: seq1_map[s1] = []
                            seq1_map[s1].append(it)
                        
                        sorted_s1_list = sorted(seq1_map.keys())
                        
                        med_group_paras = []
                        for s1 in sorted_s1_list:
                            g_items = seq1_map[s1]
                            names = " + ".join([it['item_name'] for it in g_items])
                            
                            first_it = g_items[0]
                            dosage = str(first_it.get('dosage') or '').strip()
                            uom = str(first_it.get('uom') or '').strip()
                            
                            m_text = f"<b>[{names}]</b>"
                            if dosage: m_text += f" {dosage}"
                            if uom: m_text += f" {uom}"
                            
                            # Add ingredients if exists
                            all_ingreds = [it.get('ingred') for it in g_items if it.get('ingred') and it.get('ingred').strip() not in ['', '-']]
                            if all_ingreds:
                                m_text += f" <font size=8 color=grey>({', '.join(list(dict.fromkeys(all_ingreds)))})</font>"
                            
                            med_group_paras.append(m_text)
                        
                        # Use styles['Normal'] and adjust font size for table cells
                        cell_style = styles['Normal']
                        cell_style.fontSize = 8
                        cell_style.leading = 10
                        
                        med_names_para = Paragraph(" + ".join(med_group_paras), cell_style)
                        
                        # Usage & Ext/Int from first in group
                        first_it = items[0]
                        usage_text = first_it.get('usage') or "-"
                        ext_int_text = first_it.get('int_ext') or "-"
                        
                        # Wrap usage in Paragraph to prevent overlapping
                        usage_para = Paragraph(usage_text, cell_style)
                        ext_int_para = Paragraph(ext_int_text, cell_style)

                        table_data.append([
                            med_names_para,
                            usage_para,
                            ext_int_para
                        ])
                    
                    if len(table_data) > 1:
                        # Slightly adjusted widths for better distribution
                        # Total width: 4.5 + 1.2 + 0.8 = 6.5 inch (fits well on letter with 1 inch margins)
                        t = Table(table_data, colWidths=[4.5*inch, 1.2*inch, 0.8*inch])
                        t.setStyle(TableStyle([
                            ('BACKGROUND', (0, 0), (-1, 0), colors.HexColor('#f0f9f1')),
                            ('TEXTCOLOR', (0, 0), (-1, 0), colors.black),
                            ('ALIGN', (0, 0), (-1, -1), 'LEFT'),
                            ('ALIGN', (1, 0), (-1, -1), 'LEFT'),  # Centered usage often causes issues with wrapping
                            ('FONTNAME', (0, 0), (-1, 0), 'Helvetica-Bold'),
                            ('BOTTOMPADDING', (0, 0), (-1, 0), 8),
                            ('TOPPADDING', (1, 0), (-1, -1), 10),
                            ('BOTTOMPADDING', (1, 0), (-1, -1), 10),
                            ('GRID', (0, 0), (-1, -1), 0.5, colors.grey),
                            ('FONTSIZE', (0, 0), (-1, -1), 8),
                            ('VALIGN', (0, 0), (-1, -1), 'TOP'),
                            ('LEFTPADDING', (0, 0), (-1, -1), 8),
                            ('RIGHTPADDING', (0, 0), (-1, -1), 8),
                        ]))
                        elements.append(t)
                        elements.append(Spacer(1, 20))
            
            doc.build(elements)
            pdf = buffer.getvalue()
            buffer.close()
            
            response = HttpResponse(content_type='application/pdf')
            response['Content-Disposition'] = f'attachment; filename="prescription_history_{reg_no}.pdf"'
            response.write(pdf)
            return response
            
    except Exception as e:
        import traceback
        traceback.print_exc()
        return HttpResponse(f"Error generating download: {str(e)}", status=500)
