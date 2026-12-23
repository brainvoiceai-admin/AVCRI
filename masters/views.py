from django.http import JsonResponse, HttpResponse, HttpResponseForbidden
from django.views.decorators.http import require_http_methods
from django.views.decorators.csrf import csrf_exempt
from django.contrib.auth.decorators import login_required
from django.shortcuts import render, get_object_or_404, redirect
from django.contrib import messages
from django.views.generic import ListView, CreateView, UpdateView, DeleteView
from django.urls import reverse, reverse_lazy
from django.utils.decorators import method_decorator
from django.db import models as db_models
from django import forms
from authentication.decorators import super_admin_required, module_access_required
from .models import (
    Procured, OilClass, UsageType, PrescriptionUsage, PrescriptionTime, 
    PrescriptionScope, UnitNo, TherapyMaster, TherapyGroup, ItemMaster, ItemGroup, SlotMaster,
    TherapistGrade, TherapistMaster, TherapistLeaveMaster, NurseTreatmentMaster,
    NurseMaster, IngredientMaster,
    ShiftMaster, ShiftSlotMapping, TherapistShiftMapping,
    TherapistDeputation, is_therapist_deputed, get_deputed_therapist_ids_for_date,
    TherapistOnCallLog, get_inactive_on_call_therapist_ids,
    can_request_deputation, can_approve_deputation,
    TherapistTreatmentOmission, is_therapist_omitted_for_treatment,
    get_omitted_therapist_ids_for_treatment, get_omitted_therapist_codes_for_treatment,
    can_approve_treatment_omission,
    TherapistOmissionRequestGroup, group_omissions_by_request,
    TherapistPreferenceConfig
)
from Patient.models import TreatmentRoom, RoomName, Floor
import json
import pandas as pd
from datetime import datetime
from io import BytesIO
from django.db import transaction, connection
from django.db.models import Max, Exists, OuterRef
from .list_helpers import (
    MasterListQueryMixin,
    MasterReturnUrlMixin,
    get_safe_master_return_url,
    redirect_back_to_master,
)


def _log_master_audit(request, action, object_type, object_id, description, additional_data=None):
    """Log master CRUD to audit log (authentication.AuditLog)."""
    try:
        from authentication.views import log_audit_event
        if request and getattr(request, 'user', None) and getattr(request.user, 'is_authenticated', False):
            log_audit_event(
                user=request.user,
                action=action,
                description=description,
                status='success',
                object_type=object_type,
                object_id=str(object_id),
                additional_data=additional_data,
                request=request
            )
    except Exception:
        pass


_MASTER_TYPE_TO_MODULE = {
    'therapy': 'therapy_master_manage',
    'therapymaster': 'therapy_master_manage',
    'therapy_group': 'therapy_group_manage',
    'therapygroup': 'therapy_group_manage',
    'item': 'item_master_manage',
    'itemmaster': 'item_master_manage',
    'item_group': 'item_group_manage',
    'itemgroup': 'item_group_manage',
    'slot': 'slot_master_manage',
    'slotmaster': 'slot_master_manage',
    'shift': 'shift_master_manage',
    'shiftmaster': 'shift_master_manage',
    'ingredient': 'ingredient_master_manage',
    'ingredientmaster': 'ingredient_master_manage',
    'treatmentroom': 'treatment_room_master_manage',
    'treatment_room': 'treatment_room_master_manage',
    'procured': 'procured_manage',
    'oilclass': 'oilclass_manage',
    'oil_class': 'oilclass_manage',
    'usagetype': 'usagetype_manage',
    'usage_type': 'usagetype_manage',
    'prescriptionusage': 'prescription_usage_manage',
    'prescription_usage': 'prescription_usage_manage',
    'prescriptiontime': 'prestime_manage',
    'prescription_time': 'prestime_manage',
    'prescriptionscope': 'prescope_manage',
    'prescription_scope': 'prescope_manage',
    'unitno': 'unit_list',
    'unit_no': 'unit_list',
    'nursetreatment': 'nursetreatment_manage',
    'nurse_treatment': 'nursetreatment_manage',
    'nursemaster': 'nursemaster_manage',
    'nurse_master': 'nursemaster_manage',
    'therapist': 'therapist_master_manage',
    'therapistmaster': 'therapist_master_manage',
    'therapist_leave': 'therapist_master_manage',
    'therapistgrade': 'therapistgrade_manage',
    'therapist_grade': 'therapistgrade_manage',
    'roomname': 'roomname_manage',
    'room_name': 'roomname_manage',
    'floor': 'floor_manage',
}


def _master_module_access(*module_names):
    """Require any of the specified master module(s) or `master_management_dashboard`."""
    return module_access_required((*module_names, 'master_management_dashboard'))


def _has_master_type_access(user, master_type):
    """Check if user has module permission for the master identified by `master_type`."""
    if not getattr(user, 'is_authenticated', False):
        return False
    if getattr(user, 'role', None) == 'super_admin':
        return True
    if user.has_module_access('master_management_dashboard'):
        return True
    key = (master_type or '').strip().lower()
    mod_name = _MASTER_TYPE_TO_MODULE.get(key)
    if not mod_name:
        return False
    if user.has_module_access(mod_name):
        return True
    if mod_name == 'procured_manage' and user.has_module_access('master_tables'):
        return True
    return False


def generate_unique_code(prefix, model_class, field_name):
    """
    Generates a unique code in the format PREFIX + 3 digits (e.g., ITM001).
    Ensures no collision and monotonically increasing numbers.
    """
    with transaction.atomic():
        # Get all existing codes
        existing_codes = model_class.objects.filter(
            **{f"{field_name}__startswith": prefix}
        ).values_list(field_name, flat=True)
        
        max_number = 0
        for code in existing_codes:
            try:
                # Extract numeric part
                # Assuming code format is exactly PREFIX + Number
                number_part = code[len(prefix):]
                if number_part.isdigit():
                    num = int(number_part)
                    if num > max_number:
                        max_number = num
            except Exception:
                continue
        
        next_number = max_number + 1
        return f"{prefix}{next_number:03d}"

def generate_numeric_code(model_class, field_name, start_from=1000):
    """
    Generates a unique numeric code (4 to 5 digits, e.g., '1001').
    """
    with transaction.atomic():
        existing_codes = model_class.objects.values_list(field_name, flat=True)
        max_number = 0
        for code in existing_codes:
            try:
                # Try to parse as int
                num = int(str(code))
                if num > max_number:
                    max_number = num
            except ValueError:
                continue
        
        if max_number < start_from:
            next_number = start_from
        else:
            next_number = max_number + 1
            
        return str(next_number)


@login_required
@require_http_methods(["GET"])
def get_master_data(request):
    """API endpoint to get master data for dropdowns"""
    master_type = request.GET.get('type', '')
    
    try:
        if master_type == 'therapy':
            data = list(TherapyMaster.objects.filter(is_active=True).values(
                'therapy_code', 'therapy_name', 'therapy_group__name', 'therapy_category'
            ))
        elif master_type == 'therapy_group':
            data = list(TherapyGroup.objects.filter(is_active=True).values('id', 'name'))
        elif master_type == 'item':
            data = list(ItemMaster.objects.filter(is_active=True).values(
                'item_code', 'item_name', 'item_group__name'
            ))
        elif master_type == 'item_group':
            data = list(ItemGroup.objects.filter(is_active=True).values('id', 'name'))
        elif master_type == 'slot':
            data = list(SlotMaster.objects.filter(is_active=True).values(
                'slot_number', 'slot_name', 'slot_time'
            ))
        elif master_type == 'procured':
            data = list(Procured.objects.filter(is_active=True).values('id', 'name'))
        elif master_type == 'oil_class':
            data = list(OilClass.objects.filter(is_active=True).values('id', 'name'))
        elif master_type == 'usage_type':
            data = list(UsageType.objects.filter(is_active=True).values('id', 'name'))
        elif master_type == 'prescription_time':
            data = list(PrescriptionTime.objects.filter(is_active=True).values('id', 'name'))
        elif master_type == 'prescription_scope':
            data = list(PrescriptionScope.objects.filter(is_active=True).values('id', 'name'))
        elif master_type == 'unit_no':
            data = list(UnitNo.objects.filter(is_active=True).values('id', 'unit_name'))
        elif master_type == 'therapist':
            data = list(TherapistMaster.objects.filter(is_active=True).values(
                'therapist_code', 'therapist_name', 'therapist_grade', 'employee_code', 'is_bathing_therapist', 'is_helping_therapist'
            ))
        elif master_type == 'therapist_leave':
            therapist_code = request.GET.get('therapist_code', '')
            if therapist_code:
                data = list(TherapistLeaveMaster.objects.filter(
                    therapist__therapist_code=therapist_code, is_active=True
                ).values('leave_day', 'leave_day_name', 'is_active'))
            else:
                data = list(TherapistLeaveMaster.objects.filter(is_active=True).values(
                    'therapist__therapist_code', 'therapist__therapist_name', 'leave_day', 'leave_day_name'
                ))
        else:
            return JsonResponse({'error': 'Invalid master type'}, status=400)
        
        return JsonResponse({'data': data})
        
    except Exception as e:
        return JsonResponse({'error': str(e)}, status=500)

@login_required
@require_http_methods(["POST"])
@csrf_exempt
def create_master_item(request):
    """API endpoint to create master items (requires the target master's module permission)."""
    try:
        data = json.loads(request.body)
        master_type = data.get('type', '')
        if not _has_master_type_access(request.user, master_type):
            return JsonResponse({'error': 'Access denied: You do not have permission to manage this master.'}, status=403)
        
        if master_type == 'therapy':
            # Validate required fields (all except therapy_group)
            required = ['therapy_code', 'therapy_name', 'therapy_category', 'therapy_duration',
                        'bathing_required', 'treatment_room_required', 'cost_of_therapy']
            missing = []
            for f in required:
                val = data.get(f)
                if f == 'cost_of_therapy':
                    if val is None or val == '':
                        missing.append(f)
                elif not val:
                    missing.append(f)
            if missing:
                return JsonResponse({'error': f'Missing required fields: {", ".join(missing)}'}, status=400)
            # Get therapy_group if provided (optional)
            therapy_group = None
            if data.get('therapy_group'):
                try:
                    if isinstance(data.get('therapy_group'), int):
                        therapy_group = TherapyGroup.objects.get(id=data.get('therapy_group'))
                    else:
                        therapy_group = TherapyGroup.objects.get(name=data.get('therapy_group'))
                except TherapyGroup.DoesNotExist:
                    pass
            
            item = TherapyMaster.objects.create(
                therapy_code=data['therapy_code'],
                therapy_name=data['therapy_name'],
                therapy_group=therapy_group,
                therapy_category=data['therapy_category'],
                therapy_duration=data['therapy_duration'],
                bathing_required=data['bathing_required'],
                treatment_room_required=data['treatment_room_required'],
                cost_of_therapy=data.get('cost_of_therapy', 0) or 0
            )
        elif master_type == 'item':
            # Get item_group if provided
            item_group = None
            if data.get('item_group'):
                try:
                    if isinstance(data.get('item_group'), int):
                        item_group = ItemGroup.objects.get(id=data.get('item_group'))
                    else:
                        item_group = ItemGroup.objects.get(name=data.get('item_group'))
                except ItemGroup.DoesNotExist:
                    pass
            
            # Get umo if provided
            umo = None
            if data.get('umo'):
                try:
                    if isinstance(data.get('umo'), int):
                        umo = UnitNo.objects.get(id=data.get('umo'))
                    else:
                        umo = UnitNo.objects.get(unit_name=data.get('umo'))
                except UnitNo.DoesNotExist:
                    pass
            
            item = ItemMaster.objects.create(
                item_name=data['item_name'],
                item_group=item_group,
                umo=umo,
                min_quantity=data.get('min_quantity'),
                max_quantity=data.get('max_quantity')
            )
        elif master_type == 'slot':
            from datetime import datetime
            slot_time_str = data.get('slot_time') or data.get('start_time', '09:00')
            # Convert string to time if needed
            if isinstance(slot_time_str, str):
                try:
                    slot_time = datetime.strptime(slot_time_str, '%H:%M').time()
                except:
                    slot_time = datetime.strptime(slot_time_str, '%H:%M:%S').time()
            else:
                slot_time = slot_time_str
            item = SlotMaster.objects.create(
                slot_number=data['slot_number'],
                slot_time=slot_time,
                slot_name=data.get('slot_name', '')
            )
        elif master_type == 'ingredient':
            item = IngredientMaster.objects.create(
                ingredient_code=data['ingredient_code'],
                ingredient_name=data['ingredient_name'],
                description=data.get('description', ''),
                is_active=data.get('is_active', True)
            )
        else:
            return JsonResponse({'error': 'Invalid master type'}, status=400)
        
        obj_name = getattr(item, 'therapy_code', None) or getattr(item, 'item_name', None) or getattr(item, 'slot_number', None) or getattr(item, 'ingredient_code', None) or str(item.id)
        _log_master_audit(request, 'create', master_type.title(), str(item.id), f'Created {master_type}: {obj_name}', {'master_type': master_type})
        return JsonResponse({'success': True, 'id': item.id})
        
    except Exception as e:
        return JsonResponse({'error': str(e)}, status=500)

@login_required
@require_http_methods(["PUT"])
@csrf_exempt
def update_master_item(request, item_id):
    """API endpoint to update master items (requires the target master's module permission)."""
    try:
        data = json.loads(request.body)
        master_type = data.get('type', '')
        if not _has_master_type_access(request.user, master_type):
            return JsonResponse({'error': 'Access denied: You do not have permission to manage this master.'}, status=403)
        
        old_therapy_category = ''
        if master_type == 'therapy':
            item = TherapyMaster.objects.get(id=item_id)
            old_therapy_category = (item.therapy_category or '').strip()
            item.therapy_name = data.get('therapy_name', item.therapy_name)
            # Handle therapy_group as ForeignKey - can be ID or name
            therapy_group_data = data.get('therapy_group')
            if therapy_group_data:
                if isinstance(therapy_group_data, int):
                    try:
                        item.therapy_group = TherapyGroup.objects.get(id=therapy_group_data)
                    except TherapyGroup.DoesNotExist:
                        item.therapy_group = None
                elif isinstance(therapy_group_data, str):
                    try:
                        item.therapy_group = TherapyGroup.objects.get(name=therapy_group_data)
                    except TherapyGroup.DoesNotExist:
                        item.therapy_group = None
                else:
                    item.therapy_group = None
            else:
                item.therapy_group = None
            item.therapy_category = data.get('therapy_category', item.therapy_category)
            item.is_active = data.get('is_active', item.is_active)
        elif master_type == 'item':
            item = ItemMaster.objects.get(id=item_id)
            item.item_name = data.get('item_name', item.item_name)
            # Handle item_group as ForeignKey - can be ID or name
            item_group_data = data.get('item_group')
            if item_group_data:
                if isinstance(item_group_data, int):
                    try:
                        item.item_group = ItemGroup.objects.get(id=item_group_data)
                    except ItemGroup.DoesNotExist:
                        item.item_group = None
                elif isinstance(item_group_data, str):
                    try:
                        item.item_group = ItemGroup.objects.get(name=item_group_data)
                    except ItemGroup.DoesNotExist:
                        item.item_group = None
                else:
                    item.item_group = None
            else:
                item.item_group = None
            # Handle umo as ForeignKey - can be ID or unit_name
            umo_data = data.get('umo')
            if umo_data:
                if isinstance(umo_data, int):
                    try:
                        item.umo = UnitNo.objects.get(id=umo_data)
                    except UnitNo.DoesNotExist:
                        item.umo = None
                elif isinstance(umo_data, str):
                    try:
                        item.umo = UnitNo.objects.get(unit_name=umo_data)
                    except UnitNo.DoesNotExist:
                        item.umo = None
                else:
                    item.umo = None
            else:
                item.umo = None
            item.min_quantity = data.get('min_quantity', item.min_quantity)
            item.max_quantity = data.get('max_quantity', item.max_quantity)
            # Handle procured_from as ForeignKey - can be ID or name
            procured_from_data = data.get('procured_from')
            if procured_from_data:
                if isinstance(procured_from_data, int):
                    try:
                        item.procured_from = Procured.objects.get(id=procured_from_data)
                    except Procured.DoesNotExist:
                        item.procured_from = None
                elif isinstance(procured_from_data, str):
                    try:
                        item.procured_from = Procured.objects.get(name=procured_from_data)
                    except Procured.DoesNotExist:
                        item.procured_from = None
                else:
                    item.procured_from = None
            else:
                item.procured_from = None
            item.is_active = data.get('is_active', item.is_active)
        elif master_type == 'slot':
            item = SlotMaster.objects.get(id=item_id)
            item.slot_name = data.get('slot_name', item.slot_name)
            slot_time = data.get('slot_time') or data.get('start_time')
            if slot_time:
                from datetime import datetime
                if isinstance(slot_time, str):
                    try:
                        item.slot_time = datetime.strptime(slot_time, '%H:%M').time()
                    except:
                        item.slot_time = datetime.strptime(slot_time, '%H:%M:%S').time()
                else:
                    item.slot_time = slot_time
            item.is_active = data.get('is_active', item.is_active)
        elif master_type == 'ingredient':
            item = IngredientMaster.objects.get(id=item_id)
            item.ingredient_code = data.get('ingredient_code', item.ingredient_code)
            item.ingredient_name = data.get('ingredient_name', item.ingredient_name)
            item.description = data.get('description', item.description)
            item.is_active = data.get('is_active', item.is_active)
        else:
            return JsonResponse({'error': 'Invalid master type'}, status=400)
        
        item.save()
        if (
            master_type == 'therapy'
            and old_therapy_category.lower() == 'hard'
            and (getattr(item, 'therapy_category', '') or '').strip().lower() != 'hard'
        ):
            try:
                from allocation_engine.scheduling.hard_conflict_recovery import (
                    retry_hard_conflict_bookings_for_therapy_downgrade,
                )
                retry_hard_conflict_bookings_for_therapy_downgrade(
                    therapy_code=getattr(item, 'therapy_code', None),
                    therapy_name=getattr(item, 'therapy_name', None),
                )
            except Exception as _retry_err:
                print(f"[HARD CONFLICT RECOVERY] Error after update_master_item: {_retry_err}")
        obj_name = getattr(item, 'therapy_code', None) or getattr(item, 'therapy_name', None) or getattr(item, 'item_name', None) or getattr(item, 'slot_number', None) or getattr(item, 'ingredient_code', None) or str(item.id)
        _log_master_audit(request, 'update', master_type.title(), str(item_id), f'Updated {master_type}: {obj_name}', {'master_type': master_type})
        return JsonResponse({'success': True})
        
    except Exception as e:
        return JsonResponse({'error': str(e)}, status=500)

@login_required
@require_http_methods(["DELETE"])
@csrf_exempt
def delete_master_item(request, item_id):
    """API endpoint to delete master items (requires the target master's module permission)."""
    try:
        data = json.loads(request.body)
        master_type = data.get('type', '')
        if not _has_master_type_access(request.user, master_type):
            return JsonResponse({'error': 'Access denied: You do not have permission to manage this master.'}, status=403)
        
        if master_type == 'therapy':
            item = TherapyMaster.objects.get(id=item_id)
        elif master_type == 'item':
            item = ItemMaster.objects.get(id=item_id)
        elif master_type == 'slot':
            item = SlotMaster.objects.get(id=item_id)
        elif master_type == 'ingredient':
            item = IngredientMaster.objects.get(id=item_id)
        else:
            return JsonResponse({'error': 'Invalid master type'}, status=400)
        
        obj_name = getattr(item, 'therapy_code', None) or getattr(item, 'therapy_name', None) or getattr(item, 'item_name', None) or getattr(item, 'slot_number', None) or getattr(item, 'ingredient_code', None) or str(item_id)
        item.delete()
        _log_master_audit(request, 'delete', master_type.title(), str(item_id), f'Deleted {master_type}: {obj_name}', {'master_type': master_type})
        return JsonResponse({'success': True})
        
    except Exception as e:
        return JsonResponse({'error': str(e)}, status=500)

# Class-based views for master management
@method_decorator(login_required, name='dispatch')
@method_decorator(_master_module_access('procured_manage', 'master_tables'), name='dispatch')
class ProcuredManagementView(MasterListQueryMixin, ListView):
    model = Procured
    template_name = 'masters/procured_manage.html'
    context_object_name = 'procured_list'
    paginate_by = 20

    def get_queryset(self):
        queryset = Procured.objects.all()
        
        # Search filter
        search = self.request.GET.get('search', '').strip()
        if search:
            queryset = queryset.filter(
                db_models.Q(name__icontains=search)
            )
        
        # Status filter
        status = self.request.GET.get('status', '').strip().lower()
        if status == 'active':
            queryset = queryset.filter(is_active=True)
        elif status == 'inactive':
            queryset = queryset.filter(is_active=False)

        # Usage filter (linked to ItemMaster)
        usage = self.request.GET.get('usage', '').strip().lower()
        if usage in ('used', 'unused'):
            linked = Exists(ItemMaster.objects.filter(procured_from=OuterRef('pk')))
            queryset = queryset.annotate(_is_used=linked).filter(_is_used=(usage == 'used'))

        return self.apply_sort(
            queryset,
            {
                'name_asc': ('name',),
                'name_desc': ('-name',),
                'newest': ('-created_at', 'name'),
                'oldest': ('created_at', 'name'),
            },
            ('name',),
        )
    
    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context['master_type'] = 'procured'
        context['master_name'] = 'Procurement Sources'
        context['required_fields'] = ['name']
        context['optional_fields'] = ['is_active']
        context['search'] = self.request.GET.get('search', '')
        context['status_filter'] = self.request.GET.get('status', '')
        context['usage_filter'] = self.request.GET.get('usage', '')
        return context
    
    def post(self, request, *args, **kwargs):
        """Handle POST requests for creating new procurement sources"""
        name = request.POST.get('name')
        is_active = request.POST.get('is_active') == 'on'
        
        # Create new record
        if name:
            try:
                obj = Procured.objects.create(
                    name=name,
                    is_active=is_active
                )
                _log_master_audit(request, 'create', 'Procured', str(obj.id), f'Created Procured: {name}')
                messages.success(request, f'Procurement source "{name}" created successfully.')
            except Exception as e:
                messages.error(request, f'Error creating procurement source: {str(e)}')
        else:
            messages.error(request, 'Name is required.')
        
        return redirect_back_to_master(request, 'procured_manage')

@method_decorator(login_required, name='dispatch')
@method_decorator(_master_module_access('procured_manage', 'master_tables'), name='dispatch')
class ProcuredUpdateView(MasterReturnUrlMixin, UpdateView):
    model = Procured
    fields = ['name', 'is_active']
    template_name = 'masters/procured_form.html'
    success_url = reverse_lazy('procured_manage')
    
    def form_valid(self, form):
        _log_master_audit(self.request, 'update', 'Procured', str(self.object.pk), f'Updated Procured: {self.object.name}')
        messages.success(self.request, 'Procurement source updated successfully.')
        return super().form_valid(form)

@login_required
@_master_module_access('procured_manage', 'master_tables')
def procured_delete(request, pk):
    """Delete a procurement source - function-based view to handle GET requests properly"""
    procured = get_object_or_404(Procured, pk=pk)
    procured_name = procured.name
    procured.delete()
    _log_master_audit(request, 'delete', 'Procured', str(pk), f'Deleted Procured: {procured_name}')
    messages.success(request, f'Procurement source "{procured_name}" deleted successfully.')
    return redirect_back_to_master(request, 'procured_manage')

@login_required
@_master_module_access('procured_manage', 'master_tables')
def procured_enable(request, pk):
    """Enable a procurement source"""
    procured = get_object_or_404(Procured, pk=pk)
    procured.is_active = True
    procured.save()
    _log_master_audit(request, 'update', 'Procured', str(pk), f'Enabled Procured: {procured.name}')
    messages.success(request, f'Procurement source "{procured.name}" enabled successfully.')
    return redirect_back_to_master(request, 'procured_manage')

@login_required
@_master_module_access('procured_manage', 'master_tables')
def procured_disable(request, pk):
    """Disable a procurement source"""
    procured = get_object_or_404(Procured, pk=pk)
    procured.is_active = False
    procured.save()
    _log_master_audit(request, 'update', 'Procured', str(pk), f'Disabled Procured: {procured.name}')
    messages.success(request, f'Procurement source "{procured.name}" disabled successfully.')
    return redirect_back_to_master(request, 'procured_manage')

@method_decorator(login_required, name='dispatch')
@method_decorator(_master_module_access('oilclass_manage'), name='dispatch')
class OilClassManagementView(MasterListQueryMixin, ListView):
    model = OilClass
    template_name = 'masters/oilclass_manage.html'
    context_object_name = 'oilclass_list'
    paginate_by = 20

    def get_queryset(self):
        # Get status filter FIRST
        status = self.request.GET.get('status', '').strip().lower()
        
        # Start with base queryset and apply status filter immediately
        if status == 'active':
            queryset = OilClass.objects.filter(is_active=True)
        elif status == 'inactive':
            queryset = OilClass.objects.filter(is_active=False)
        else:
            # No status filter - show all
            queryset = OilClass.objects.all()
        
        # Search filter
        search = self.request.GET.get('search', '').strip()
        if search:
            queryset = queryset.filter(name__icontains=search)
        
        return self.apply_sort(
            queryset,
            {
                'name_asc': ('name',),
                'name_desc': ('-name',),
                'newest': ('-created_at', 'name'),
                'oldest': ('created_at', 'name'),
            },
            ('name',),
        )
    
    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context['master_type'] = 'oilclass'
        context['master_name'] = 'Oil Classes'
        context['required_fields'] = ['name']
        context['optional_fields'] = ['is_active']
        context['search'] = self.request.GET.get('search', '')
        context['status_filter'] = self.request.GET.get('status', '')
        return context
    
    def post(self, request, *args, **kwargs):
        """Handle POST requests for creating new oil classes"""
        name = request.POST.get('name')
        is_active = request.POST.get('is_active') == 'on'
        
        # Create new record
        if name:
            try:
                obj = OilClass.objects.create(name=name, is_active=is_active)
                _log_master_audit(request, 'create', 'OilClass', str(obj.id), f'Created OilClass: {name}')
                messages.success(request, f'Oil class "{name}" created successfully.')
            except Exception as e:
                messages.error(request, f'Error creating oil class: {str(e)}')
        else:
            messages.error(request, 'Name is required.')
        
        return redirect_back_to_master(request, 'oilclass_manage')

@method_decorator(login_required, name='dispatch')
@method_decorator(_master_module_access('oilclass_manage'), name='dispatch')
class OilClassUpdateView(MasterReturnUrlMixin, UpdateView):
    model = OilClass
    fields = ['name', 'is_active']
    template_name = 'masters/oilclass_form.html'
    success_url = reverse_lazy('oilclass_manage')
    
    def form_valid(self, form):
        _log_master_audit(self.request, 'update', 'OilClass', str(self.object.pk), f'Updated OilClass: {self.object.name}')
        messages.success(self.request, 'Oil class updated successfully.')
        return super().form_valid(form)

@login_required
@_master_module_access('oilclass_manage')
def oil_class_delete(request, pk):
    """Delete an oil class - function-based view to handle GET requests properly"""
    oil_class = get_object_or_404(OilClass, pk=pk)
    oil_class_name = oil_class.name
    oil_class.delete()
    _log_master_audit(request, 'delete', 'OilClass', str(pk), f'Deleted OilClass: {oil_class_name}')
    messages.success(request, f'Oil class "{oil_class_name}" deleted successfully.')
    return redirect_back_to_master(request, 'oilclass_manage')

@login_required
@_master_module_access('oilclass_manage')
def oil_class_enable(request, pk):
    """Enable an oil class"""
    oil_class = get_object_or_404(OilClass, pk=pk)
    oil_class.is_active = True
    oil_class.save()
    _log_master_audit(request, 'update', 'OilClass', str(pk), f'Enabled OilClass: {oil_class.name}')
    messages.success(request, f'Oil class "{oil_class.name}" enabled successfully.')
    return redirect_back_to_master(request, 'oilclass_manage')

@login_required
@_master_module_access('oilclass_manage')
def oil_class_disable(request, pk):
    """Disable an oil class"""
    oil_class = get_object_or_404(OilClass, pk=pk)
    oil_class.is_active = False
    oil_class.save()
    _log_master_audit(request, 'update', 'OilClass', str(pk), f'Disabled OilClass: {oil_class.name}')
    messages.success(request, f'Oil class "{oil_class.name}" disabled successfully.')
    return redirect_back_to_master(request, 'oilclass_manage')

@method_decorator(login_required, name='dispatch')
@method_decorator(_master_module_access('usagetype_manage'), name='dispatch')
class UsageTypeManagementView(MasterListQueryMixin, ListView):
    model = UsageType
    template_name = 'masters/usagetype_manage.html'
    context_object_name = 'usagetype_list'
    paginate_by = 20

    def get_queryset(self):
        # Get status filter FIRST - ensure it's read correctly
        status_param = self.request.GET.get('status', '')
        if status_param:
            status = status_param.strip().lower()
        else:
            status = ''
        
        # Start with base queryset and apply status filter immediately
        # This ensures the filter is applied at the base queryset level
        if status == 'active':
            # Explicitly filter for active items only
            queryset = UsageType.objects.filter(is_active__exact=True)
        elif status == 'inactive':
            # Explicitly filter for inactive items only
            queryset = UsageType.objects.filter(is_active__exact=False)
        else:
            # No status filter - show all
            queryset = UsageType.objects.all()
        
        # Search filter - apply after status filter
        search = self.request.GET.get('search', '').strip()
        if search:
            queryset = queryset.filter(name__icontains=search)
        
        # Return ordered queryset
        return self.apply_sort(
            queryset,
            {
                'name_asc': ('name',),
                'name_desc': ('-name',),
                'newest': ('-created_at', 'name'),
                'oldest': ('created_at', 'name'),
            },
            ('name',),
        )
    
    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context['master_type'] = 'usagetype'
        context['master_name'] = 'Usage Types'
        context['required_fields'] = ['name']
        context['optional_fields'] = ['is_active']
        context['search'] = self.request.GET.get('search', '')
        context['status_filter'] = self.request.GET.get('status', '')
        return context
    
    def post(self, request, *args, **kwargs):
        """Handle POST requests for creating new usage types"""
        name = request.POST.get('name')
        is_active = request.POST.get('is_active') == 'on'
        
        # Create new record
        if name:
            try:
                obj = UsageType.objects.create(name=name, is_active=is_active)
                _log_master_audit(request, 'create', 'UsageType', str(obj.id), f'Created UsageType: {name}')
                messages.success(request, f'Usage type "{name}" created successfully.')
            except Exception as e:
                messages.error(request, f'Error creating usage type: {str(e)}')
        else:
            messages.error(request, 'Name is required.')
        
        return redirect_back_to_master(request, 'usagetype_manage')

@method_decorator(login_required, name='dispatch')
@method_decorator(_master_module_access('usagetype_manage'), name='dispatch')
class UsageTypeUpdateView(MasterReturnUrlMixin, UpdateView):
    model = UsageType
    fields = ['name', 'is_active']
    template_name = 'masters/usagetype_form.html'
    success_url = reverse_lazy('usagetype_manage')
    
    def form_valid(self, form):
        _log_master_audit(self.request, 'update', 'UsageType', str(self.object.pk), f'Updated UsageType: {self.object.name}')
        messages.success(self.request, 'Usage type updated successfully.')
        return super().form_valid(form)

@login_required
@_master_module_access('usagetype_manage')
def usage_type_delete(request, pk):
    """Delete a usage type - function-based view to handle GET requests properly"""
    usage_type = get_object_or_404(UsageType, pk=pk)
    usage_type_name = usage_type.name
    usage_type.delete()
    _log_master_audit(request, 'delete', 'UsageType', str(pk), f'Deleted UsageType: {usage_type_name}')
    messages.success(request, f'Usage type "{usage_type_name}" deleted successfully.')
    return redirect_back_to_master(request, 'usagetype_manage')

@login_required
@_master_module_access('usagetype_manage')
def usage_type_enable(request, pk):
    """Enable a usage type"""
    usage_type = get_object_or_404(UsageType, pk=pk)
    usage_type.is_active = True
    usage_type.save()
    _log_master_audit(request, 'update', 'UsageType', str(pk), f'Enabled UsageType: {usage_type.name}')
    messages.success(request, f'Usage type "{usage_type.name}" enabled successfully.')
    return redirect_back_to_master(request, 'usagetype_manage')

@login_required
@_master_module_access('usagetype_manage')
def usage_type_disable(request, pk):
    """Disable a usage type"""
    usage_type = get_object_or_404(UsageType, pk=pk)
    usage_type.is_active = False
    usage_type.save()
    _log_master_audit(request, 'update', 'UsageType', str(pk), f'Disabled UsageType: {usage_type.name}')
    messages.success(request, f'Usage type "{usage_type.name}" disabled successfully.')
    return redirect_back_to_master(request, 'usagetype_manage')

# Prescription Usage Management Views
@method_decorator(login_required, name='dispatch')
@method_decorator(_master_module_access('prescription_usage_manage'), name='dispatch')
class PrescriptionUsageManagementView(MasterListQueryMixin, ListView):
    model = PrescriptionUsage
    template_name = 'masters/prescriptionusage_manage.html'
    context_object_name = 'prescriptionusage_list'
    paginate_by = 20

    def get_queryset(self):
        queryset = PrescriptionUsage.objects.all()
        
        # Search filter
        search = self.request.GET.get('search', '')
        if search:
            queryset = queryset.filter(name__icontains=search)
        
        # Status filter
        status = self.request.GET.get('status', '')
        if status == 'active':
            queryset = queryset.filter(is_active=True)
        elif status == 'inactive':
            queryset = queryset.filter(is_active=False)
        
        return self.apply_sort(
            queryset,
            {
                'order_asc': ('order_no', 'name'),
                'order_desc': ('-order_no', 'name'),
                'name_asc': ('name',),
                'name_desc': ('-name',),
                'newest': ('-created_at', 'name'),
            },
            ('order_no', 'name'),
        )
    
    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context['master_type'] = 'prescriptionusage'
        context['master_name'] = 'Prescription Usage'
        context['required_fields'] = ['name']
        context['optional_fields'] = ['is_active']
        context['search'] = self.request.GET.get('search', '')
        context['status_filter'] = self.request.GET.get('status', '')
        return context
    
    def post(self, request, *args, **kwargs):
        """Handle POST requests for creating new prescription usages"""
        name = request.POST.get('name')
        order_no = request.POST.get('order_no', 0)
        try:
            order_no = int(order_no)
        except ValueError:
            order_no = 0
        is_active = request.POST.get('is_active') == 'on'
        
        # Create new record
        if name:
            try:
                obj = PrescriptionUsage.objects.create(name=name, order_no=order_no, is_active=is_active)
                _log_master_audit(request, 'create', 'PrescriptionUsage', str(obj.id), f'Created PrescriptionUsage: {name}')
                messages.success(request, f'Prescription usage "{name}" created successfully.')
            except Exception as e:
                messages.error(request, f'Error creating prescription usage: {str(e)}')
        else:
            messages.error(request, 'Name is required.')
        
        return redirect_back_to_master(request, 'prescriptionusage_manage')

@method_decorator(login_required, name='dispatch')
@method_decorator(_master_module_access('prescription_usage_manage'), name='dispatch')
class PrescriptionUsageUpdateView(MasterReturnUrlMixin, UpdateView):
    model = PrescriptionUsage
    fields = ['name', 'order_no', 'is_active']
    template_name = 'masters/prescriptionusage_form.html'
    success_url = reverse_lazy('prescriptionusage_manage')
    
    def form_valid(self, form):
        _log_master_audit(self.request, 'update', 'PrescriptionUsage', str(self.object.pk), f'Updated PrescriptionUsage: {self.object.name}')
        messages.success(self.request, 'Prescription usage updated successfully.')
        return super().form_valid(form)

@login_required
@_master_module_access('prescription_usage_manage')
def prescription_usage_delete(request, pk):
    """Delete a prescription usage - function-based view to handle GET requests properly"""
    prescription_usage = get_object_or_404(PrescriptionUsage, pk=pk)
    prescription_usage_name = prescription_usage.name
    prescription_usage.delete()
    _log_master_audit(request, 'delete', 'PrescriptionUsage', str(pk), f'Deleted PrescriptionUsage: {prescription_usage_name}')
    messages.success(request, f'Prescription usage "{prescription_usage_name}" deleted successfully.')
    return redirect_back_to_master(request, 'prescriptionusage_manage')

@login_required
@_master_module_access('prescription_usage_manage')
def prescription_usage_enable(request, pk):
    """Enable a prescription usage"""
    prescription_usage = get_object_or_404(PrescriptionUsage, pk=pk)
    prescription_usage.is_active = True
    prescription_usage.save()
    _log_master_audit(request, 'update', 'PrescriptionUsage', str(pk), f'Enabled PrescriptionUsage: {prescription_usage.name}')
    messages.success(request, f'Prescription usage "{prescription_usage.name}" enabled successfully.')
    return redirect_back_to_master(request, 'prescriptionusage_manage')

@login_required
@_master_module_access('prescription_usage_manage')
def prescription_usage_disable(request, pk):
    """Disable a prescription usage"""
    prescription_usage = get_object_or_404(PrescriptionUsage, pk=pk)
    prescription_usage.is_active = False
    prescription_usage.save()
    _log_master_audit(request, 'update', 'PrescriptionUsage', str(pk), f'Disabled PrescriptionUsage: {prescription_usage.name}')
    messages.success(request, f'Prescription usage "{prescription_usage.name}" disabled successfully.')
    return redirect_back_to_master(request, 'prescriptionusage_manage')

# Nurse Treatment Master Management Views
@method_decorator(login_required, name='dispatch')
@method_decorator(_master_module_access('nursetreatment_manage'), name='dispatch')
class NurseTreatmentMasterManagementView(MasterListQueryMixin, ListView):
    model = NurseTreatmentMaster
    template_name = 'masters/nursetreatment_manage.html'
    context_object_name = 'nursetreatment_list'
    paginate_by = 20

    def get_queryset(self):
        queryset = NurseTreatmentMaster.objects.all()
        
        # Search filter
        search = self.request.GET.get('search', '')
        if search:
            queryset = queryset.filter(
                db_models.Q(treatment_code__icontains=search) |
                db_models.Q(name__icontains=search)
            )
        
        # Status filter
        status = self.request.GET.get('status', '')
        if status == 'active':
            queryset = queryset.filter(is_active=True)
        elif status == 'inactive':
            queryset = queryset.filter(is_active=False)

        # Nurses required filter
        nurses_req = self.request.GET.get('nurses_required', '').strip()
        if nurses_req.isdigit():
            queryset = queryset.filter(number_of_nurse_required=int(nurses_req))

        return self.apply_sort(
            queryset,
            {
                'code_asc': ('treatment_code',),
                'name_asc': ('name',),
                'name_desc': ('-name',),
                'nurses_desc': ('-number_of_nurse_required', 'name'),
                'nurses_asc': ('number_of_nurse_required', 'name'),
                'newest': ('-created_at',),
            },
            ('treatment_code',),
        )
    
    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context['master_type'] = 'nursetreatment'
        context['master_name'] = 'Nurse Treatment Master'
        context['required_fields'] = ['name']
        context['optional_fields'] = ['number_of_nurse_required', 'is_active']
        context['search'] = self.request.GET.get('search', '')
        context['status_filter'] = self.request.GET.get('status', '')
        context['nurses_required_filter'] = self.request.GET.get('nurses_required', '')
        context['nurses_required_choices'] = list(
            NurseTreatmentMaster.objects.values_list('number_of_nurse_required', flat=True)
            .distinct()
            .order_by('number_of_nurse_required')
        )
        return context
    
@method_decorator(login_required, name='dispatch')
@method_decorator(_master_module_access('nursetreatment_manage'), name='dispatch')
class NurseTreatmentMasterCreateView(MasterReturnUrlMixin, CreateView):
    model = NurseTreatmentMaster
    fields = ['name', 'number_of_nurse_required', 'is_active']
    template_name = 'masters/nursetreatment_form.html'
    success_url = reverse_lazy('nursetreatment_manage')
    
    def form_valid(self, form):
        # Auto-generate unique treatment code by incrementing from highest existing code
        # Get all existing treatment codes that start with NT
        existing_codes = NurseTreatmentMaster.objects.filter(
            treatment_code__startswith='NT'
        ).values_list('treatment_code', flat=True)
        
        # Extract numbers from existing codes and find the highest
        max_number = 0
        for code in existing_codes:
            try:
                # Extract number part after 'NT'
                number_part = int(code.replace('NT', ''))
                if number_part > max_number:
                    max_number = number_part
            except (ValueError, AttributeError):
                continue
        
        # Increment by 1
        next_number = max_number + 1
        
        # Ensure it doesn't exceed 999
        if next_number > 999:
            raise ValueError("Maximum treatment code limit reached (NT999)")
        
        # Generate new code
        treatment_code = f"NT{next_number:03d}"
        
        # Set the auto-generated code
        instance = form.save(commit=False)
        instance.treatment_code = treatment_code
        instance.save()
        _log_master_audit(self.request, 'create', 'NurseTreatmentMaster', str(instance.pk), f'Created NurseTreatmentMaster: {instance.name} ({treatment_code})')
        messages.success(self.request, f'Nurse treatment "{instance.name}" ({treatment_code}) created successfully.')
        return redirect(self.get_success_url())

@method_decorator(login_required, name='dispatch')
@method_decorator(_master_module_access('nursetreatment_manage'), name='dispatch')
class NurseTreatmentMasterUpdateView(MasterReturnUrlMixin, UpdateView):
    model = NurseTreatmentMaster
    fields = ['name', 'number_of_nurse_required', 'is_active']
    template_name = 'masters/nursetreatment_form.html'
    success_url = reverse_lazy('nursetreatment_manage')
    
    def form_valid(self, form):
        _log_master_audit(self.request, 'update', 'NurseTreatmentMaster', str(self.object.pk), f'Updated NurseTreatmentMaster: {self.object.name}')
        messages.success(self.request, 'Nurse treatment updated successfully.')
        return super().form_valid(form)

@login_required
@_master_module_access('nursetreatment_manage')
def nurse_treatment_delete(request, pk):
    """Delete a nurse treatment - function-based view to handle GET requests properly"""
    treatment = get_object_or_404(NurseTreatmentMaster, pk=pk)
    treatment_name = f"{treatment.treatment_code} - {treatment.name}"
    treatment.delete()
    _log_master_audit(request, 'delete', 'NurseTreatmentMaster', str(pk), f'Deleted NurseTreatmentMaster: {treatment_name}')
    messages.success(request, f'Nurse treatment "{treatment_name}" deleted successfully.')
    return redirect_back_to_master(request, 'nursetreatment_manage')

@login_required
@_master_module_access('nursetreatment_manage')
def nurse_treatment_enable(request, pk):
    """Enable a nurse treatment"""
    treatment = get_object_or_404(NurseTreatmentMaster, pk=pk)
    treatment.is_active = True
    treatment.save()
    _log_master_audit(request, 'update', 'NurseTreatmentMaster', str(pk), f'Enabled NurseTreatmentMaster: {treatment.treatment_code} - {treatment.name}')
    messages.success(request, f'Nurse treatment "{treatment.treatment_code} - {treatment.name}" enabled successfully.')
    return redirect_back_to_master(request, 'nursetreatment_manage')

@login_required
@_master_module_access('nursetreatment_manage')
def nurse_treatment_disable(request, pk):
    """Disable a nurse treatment"""
    treatment = get_object_or_404(NurseTreatmentMaster, pk=pk)
    treatment.is_active = False
    treatment.save()
    _log_master_audit(request, 'update', 'NurseTreatmentMaster', str(pk), f'Disabled NurseTreatmentMaster: {treatment.treatment_code} - {treatment.name}')
    messages.success(request, f'Nurse treatment "{treatment.treatment_code} - {treatment.name}" disabled successfully.')
    return redirect_back_to_master(request, 'nursetreatment_manage')

# Nurse Master Management Views
@method_decorator(login_required, name='dispatch')
@method_decorator(_master_module_access('nursemaster_manage'), name='dispatch')
class NurseMasterManagementView(MasterListQueryMixin, ListView):
    model = NurseMaster
    template_name = 'masters/nursemaster_manage.html'
    context_object_name = 'nursemaster_list'
    paginate_by = 20

    def get_queryset(self):
        queryset = NurseMaster.objects.all()
        
        # Search filter
        search = self.request.GET.get('search', '')
        if search:
            queryset = queryset.filter(
                db_models.Q(nurse_code__icontains=search) |
                db_models.Q(nurse_name__icontains=search) |
                db_models.Q(designation__icontains=search)
            )
        
        # Status filter
        status = self.request.GET.get('status', '')
        if status == 'active':
            queryset = queryset.filter(is_active=True)
        elif status == 'inactive':
            queryset = queryset.filter(is_active=False)

        # Designation filter
        designation = self.request.GET.get('designation', '').strip()
        if designation:
            queryset = queryset.filter(designation__iexact=designation)

        return self.apply_sort(
            queryset,
            {
                'code_asc': ('nurse_code',),
                'name_asc': ('nurse_name',),
                'name_desc': ('-nurse_name',),
                'designation_asc': ('designation', 'nurse_name'),
                'newest': ('-created_at',),
            },
            ('nurse_code',),
        )
    
    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context['master_type'] = 'nursemaster'
        context['master_name'] = 'Nurse Master'
        context['required_fields'] = ['nurse_name']
        context['optional_fields'] = ['designation', 'is_active']

        context['search'] = self.request.GET.get('search', '')
        context['status_filter'] = self.request.GET.get('status', '')
        context['designation_filter'] = self.request.GET.get('designation', '')
        context['designations'] = list(
            NurseMaster.objects.exclude(designation__isnull=True)
            .exclude(designation__exact='')
            .values_list('designation', flat=True)
            .distinct()
            .order_by('designation')
        )
        return context
    
    def post(self, request, *args, **kwargs):
        """Handle POST requests for creating new nurses"""
        nurse_name = request.POST.get('nurse_name')
        designation = request.POST.get('designation', '')
        is_active = request.POST.get('is_active') == 'on'
        
        # Create new record
        if nurse_name:
            try:
                # Auto-generate nurse_code (numeric 3-5 digits)
                nurse_code = generate_numeric_code(NurseMaster, 'nurse_code', start_from=100)
                obj = NurseMaster.objects.create(
                    nurse_code=nurse_code,
                    nurse_name=nurse_name,
                    designation=designation,
                    is_active=is_active
                )
                _log_master_audit(request, 'create', 'NurseMaster', str(obj.id), f'Created NurseMaster: {nurse_code} - {nurse_name}')
                messages.success(request, f'Nurse "{nurse_code} - {nurse_name}" created successfully.')
            except Exception as e:
                messages.error(request, f'Error creating nurse: {str(e)}')
        else:
            messages.error(request, 'Nurse name is required.')
        
        return redirect_back_to_master(request, 'nursemaster_manage')


@method_decorator(login_required, name='dispatch')
@method_decorator(_master_module_access('nursemaster_manage'), name='dispatch')
class NurseMasterUpdateView(MasterReturnUrlMixin, UpdateView):
    model = NurseMaster
    fields = ['nurse_code', 'nurse_name', 'designation', 'is_active']
    template_name = 'masters/nursemaster_form.html'
    success_url = reverse_lazy('nursemaster_manage')
    
    def get_form(self, form_class=None):
        form = super().get_form(form_class)
        if 'nurse_code' in form.fields:
            form.fields['nurse_code'].disabled = True
            form.fields['nurse_code'].widget.attrs['class'] = 'form-control'
        return form
    
    def form_valid(self, form):
        _log_master_audit(self.request, 'update', 'NurseMaster', str(self.object.pk), f'Updated NurseMaster: {self.object.nurse_code} - {self.object.nurse_name}')
        messages.success(self.request, 'Nurse updated successfully.')
        return super().form_valid(form)


@login_required
@_master_module_access('nursemaster_manage')
def nurse_master_delete(request, pk):
    """Delete a nurse - function-based view to handle GET requests properly"""
    nurse = get_object_or_404(NurseMaster, pk=pk)
    nurse_name = f"{nurse.nurse_code} - {nurse.nurse_name}"
    nurse.delete()
    _log_master_audit(request, 'delete', 'NurseMaster', str(pk), f'Deleted NurseMaster: {nurse_name}')
    messages.success(request, f'Nurse "{nurse_name}" deleted successfully.')
    return redirect_back_to_master(request, 'nursemaster_manage')

@login_required
@_master_module_access('nursemaster_manage')
def nurse_master_enable(request, pk):
    """Enable a nurse"""
    nurse = get_object_or_404(NurseMaster, pk=pk)
    nurse.is_active = True
    nurse.save()
    _log_master_audit(request, 'update', 'NurseMaster', str(pk), f'Enabled NurseMaster: {nurse.nurse_code} - {nurse.nurse_name}')
    messages.success(request, f'Nurse "{nurse.nurse_code} - {nurse.nurse_name}" enabled successfully.')
    return redirect_back_to_master(request, 'nursemaster_manage')

@login_required
@_master_module_access('nursemaster_manage')
def nurse_master_disable(request, pk):
    """Disable a nurse"""
    nurse = get_object_or_404(NurseMaster, pk=pk)
    nurse.is_active = False
    nurse.save()
    _log_master_audit(request, 'update', 'NurseMaster', str(pk), f'Disabled NurseMaster: {nurse.nurse_code} - {nurse.nurse_name}')
    messages.success(request, f'Nurse "{nurse.nurse_code} - {nurse.nurse_name}" disabled successfully.')
    return redirect_back_to_master(request, 'nursemaster_manage')

@method_decorator(login_required, name='dispatch')
@method_decorator(_master_module_access('prestime_manage'), name='dispatch')
class PrescriptionTimeManagementView(MasterListQueryMixin, ListView):
    model = PrescriptionTime
    template_name = 'masters/prestime_manage.html'
    context_object_name = 'prestime_list'
    paginate_by = 20

    def get_queryset(self):
        queryset = PrescriptionTime.objects.all()
        
        # Search filter
        search = self.request.GET.get('search', '')
        if search:
            queryset = queryset.filter(name__icontains=search)
        
        # Status filter
        status = self.request.GET.get('status', '')
        if status == 'active':
            queryset = queryset.filter(is_active=True)
        elif status == 'inactive':
            queryset = queryset.filter(is_active=False)
        return self.apply_sort(
            queryset,
            {
                'order_asc': ('order_no', 'name'),
                'order_desc': ('-order_no', 'name'),
                'name_asc': ('name',),
                'name_desc': ('-name',),
                'newest': ('-created_at', 'name'),
            },
            ('order_no', 'name'),
        )
    
    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context['master_type'] = 'prescriptiontime'
        context['master_name'] = 'Prescription Times'
        context['required_fields'] = ['name']
        context['optional_fields'] = ['is_active']
        context['search'] = self.request.GET.get('search', '')
        context['status_filter'] = self.request.GET.get('status', '')
        return context
    
    def post(self, request, *args, **kwargs):
        """Handle POST requests for creating new prescription times"""
        name = request.POST.get('name')
        order_no = request.POST.get('order_no', 0)
        try:
            order_no = int(order_no)
        except ValueError:
            order_no = 0
        is_active = request.POST.get('is_active') == 'on'
        
        # Create new record
        if name:
            try:
                obj = PrescriptionTime.objects.create(name=name, order_no=order_no, is_active=is_active)
                _log_master_audit(request, 'create', 'PrescriptionTime', str(obj.id), f'Created PrescriptionTime: {name}')
                messages.success(request, f'Prescription time "{name}" created successfully.')
            except Exception as e:
                messages.error(request, f'Error creating prescription time: {str(e)}')
        else:
            messages.error(request, 'Name is required.')
        
        return redirect_back_to_master(request, 'prestime_manage')

@method_decorator(login_required, name='dispatch')
@method_decorator(_master_module_access('prestime_manage'), name='dispatch')
class PrescriptionTimeUpdateView(MasterReturnUrlMixin, UpdateView):
    model = PrescriptionTime
    fields = ['name', 'order_no', 'is_active']
    template_name = 'masters/prestime_form.html'
    success_url = reverse_lazy('prestime_manage')
    
    def form_valid(self, form):
        _log_master_audit(self.request, 'update', 'PrescriptionTime', str(self.object.pk), f'Updated PrescriptionTime: {self.object.name}')
        messages.success(self.request, 'Prescription time updated successfully.')
        return super().form_valid(form)

@login_required
@_master_module_access('prestime_manage')
def prescription_time_delete(request, pk):
    """Delete a prescription time - function-based view to handle GET requests properly"""
    time = get_object_or_404(PrescriptionTime, pk=pk)
    time_name = time.name
    time.delete()
    _log_master_audit(request, 'delete', 'PrescriptionTime', str(pk), f'Deleted PrescriptionTime: {time_name}')
    messages.success(request, f'Prescription time "{time_name}" deleted successfully.')
    return redirect_back_to_master(request, 'prestime_manage')

@login_required
@_master_module_access('prestime_manage')
def prescription_time_enable(request, pk):
    """Enable a prescription time"""
    time = get_object_or_404(PrescriptionTime, pk=pk)
    time.is_active = True
    time.save()
    _log_master_audit(request, 'update', 'PrescriptionTime', str(pk), f'Enabled PrescriptionTime: {time.name}')
    messages.success(request, f'Prescription time "{time.name}" enabled successfully.')
    return redirect_back_to_master(request, 'prestime_manage')

@login_required
@_master_module_access('prestime_manage')
def prescription_time_disable(request, pk):
    """Disable a prescription time"""
    time = get_object_or_404(PrescriptionTime, pk=pk)
    time.is_active = False
    time.save()
    _log_master_audit(request, 'update', 'PrescriptionTime', str(pk), f'Disabled PrescriptionTime: {time.name}')
    messages.success(request, f'Prescription time "{time.name}" disabled successfully.')
    return redirect_back_to_master(request, 'prestime_manage')

@method_decorator(login_required, name='dispatch')
@method_decorator(_master_module_access('prescope_manage'), name='dispatch')
class PrescriptionScopeManagementView(MasterListQueryMixin, ListView):
    model = PrescriptionScope
    template_name = 'masters/prescope_manage.html'
    context_object_name = 'prescope_list'
    paginate_by = 20

    def get_queryset(self):
        queryset = PrescriptionScope.objects.all()
        
        # Search filter
        search = self.request.GET.get('search', '')
        if search:
            queryset = queryset.filter(name__icontains=search)
        
        # Status filter
        status = self.request.GET.get('status', '')
        if status == 'active':
            queryset = queryset.filter(is_active=True)
        elif status == 'inactive':
            queryset = queryset.filter(is_active=False)
        
        return self.apply_sort(
            queryset,
            {
                'name_asc': ('name',),
                'name_desc': ('-name',),
                'newest': ('-created_at', 'name'),
                'oldest': ('created_at', 'name'),
            },
            ('name',),
        )
    
    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context['master_type'] = 'prescriptionscope'
        context['master_name'] = 'Prescription Scopes'
        context['required_fields'] = ['name']
        context['optional_fields'] = ['is_active']
        context['search'] = self.request.GET.get('search', '')
        context['status_filter'] = self.request.GET.get('status', '')
        return context
    
    def post(self, request, *args, **kwargs):
        """Handle POST requests for creating new prescription scopes"""
        name = request.POST.get('name')
        is_active = request.POST.get('is_active') == 'on'
        
        # Create new record
        if name:
            try:
                obj = PrescriptionScope.objects.create(name=name, is_active=is_active)
                _log_master_audit(request, 'create', 'PrescriptionScope', str(obj.id), f'Created PrescriptionScope: {name}')
                messages.success(request, f'Prescription scope "{name}" created successfully.')
            except Exception as e:
                messages.error(request, f'Error creating prescription scope: {str(e)}')
        else:
            messages.error(request, 'Name is required.')
        
        return redirect_back_to_master(request, 'prescope_manage')

@method_decorator(login_required, name='dispatch')
@method_decorator(_master_module_access('prescope_manage'), name='dispatch')
class PrescriptionScopeUpdateView(MasterReturnUrlMixin, UpdateView):
    model = PrescriptionScope
    fields = ['name', 'is_active']
    template_name = 'masters/prescope_form.html'
    success_url = reverse_lazy('prescope_manage')
    
    def form_valid(self, form):
        _log_master_audit(self.request, 'update', 'PrescriptionScope', str(self.object.pk), f'Updated PrescriptionScope: {self.object.name}')
        messages.success(self.request, 'Prescription scope updated successfully.')
        return super().form_valid(form)

@login_required
@_master_module_access('prescope_manage')
def prescription_scope_delete(request, pk):
    """Delete a prescription scope - function-based view to handle GET requests properly"""
    scope = get_object_or_404(PrescriptionScope, pk=pk)
    scope_name = scope.name
    scope.delete()
    _log_master_audit(request, 'delete', 'PrescriptionScope', str(pk), f'Deleted PrescriptionScope: {scope_name}')
    messages.success(request, f'Prescription scope "{scope_name}" deleted successfully.')
    return redirect_back_to_master(request, 'prescope_manage')

@login_required
@_master_module_access('prescope_manage')
def prescription_scope_enable(request, pk):
    """Enable a prescription scope"""
    scope = get_object_or_404(PrescriptionScope, pk=pk)
    scope.is_active = True
    scope.save()
    _log_master_audit(request, 'update', 'PrescriptionScope', str(pk), f'Enabled PrescriptionScope: {scope.name}')
    messages.success(request, f'Prescription scope "{scope.name}" enabled successfully.')
    return redirect_back_to_master(request, 'prescope_manage')

@login_required
@_master_module_access('prescope_manage')
def prescription_scope_disable(request, pk):
    """Disable a prescription scope"""
    scope = get_object_or_404(PrescriptionScope, pk=pk)
    scope.is_active = False
    scope.save()
    _log_master_audit(request, 'update', 'PrescriptionScope', str(pk), f'Disabled PrescriptionScope: {scope.name}')
    messages.success(request, f'Prescription scope "{scope.name}" disabled successfully.')
    return redirect_back_to_master(request, 'prescope_manage')

# UnitNo views
@method_decorator(login_required, name='dispatch')
@method_decorator(_master_module_access('unit_list'), name='dispatch')
class UnitNoListView(MasterListQueryMixin, ListView):
    model = UnitNo
    template_name = 'masters/unitno_master.html'
    context_object_name = 'unitno_list'
    paginate_by = 20

    def get_queryset(self):
        queryset = UnitNo.objects.all()
        
        # Search filter
        search = self.request.GET.get('search', '')
        if search:
            queryset = queryset.filter(unit_name__icontains=search)
        
        # Status filter
        status = self.request.GET.get('status', '')
        if status == 'active':
            queryset = queryset.filter(is_active=True)
        elif status == 'inactive':
            queryset = queryset.filter(is_active=False)

        # Usage filter (linked to ItemMaster)
        usage = self.request.GET.get('usage', '').strip().lower()
        if usage in ('used', 'unused'):
            linked = Exists(ItemMaster.objects.filter(umo=OuterRef('pk')))
            queryset = queryset.annotate(_is_used=linked).filter(_is_used=(usage == 'used'))

        return self.apply_sort(
            queryset,
            {
                'name_asc': ('unit_name',),
                'name_desc': ('-unit_name',),
                'newest': ('-created_at', 'unit_name'),
                'oldest': ('created_at', 'unit_name'),
            },
            ('unit_name',),
        )
    
    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context['master_type'] = 'unitno'
        context['master_name'] = 'Unit Numbers'
        context['required_fields'] = ['unit_name']
        context['optional_fields'] = ['is_active']
        context['search'] = self.request.GET.get('search', '')
        context['status_filter'] = self.request.GET.get('status', '')
        context['usage_filter'] = self.request.GET.get('usage', '')
        return context
    
    def post(self, request, *args, **kwargs):
        """Handle POST requests for creating new units"""
        unit_name = request.POST.get('unit_name')
        is_active = request.POST.get('is_active') == 'on'
        
        if unit_name:
            try:
                obj = UnitNo.objects.create(unit_name=unit_name, is_active=is_active)
                _log_master_audit(request, 'create', 'UnitNo', str(obj.id), f'Created UnitNo: {unit_name}')
                messages.success(request, f'Unit "{unit_name}" created successfully.')
            except Exception as e:
                messages.error(request, f'Error creating unit: {str(e)}')
        else:
            messages.error(request, 'Unit name is required.')
        
        return redirect_back_to_master(request, 'unit_list')

@method_decorator(login_required, name='dispatch')
@method_decorator(_master_module_access('unit_list'), name='dispatch')
class UnitNoCreateView(MasterReturnUrlMixin, CreateView):
    model = UnitNo
    fields = ['unit_name', 'is_active']
    template_name = 'masters/unitno_form.html'
    success_url = reverse_lazy('unit_list')
    
    def form_valid(self, form):
        response = super().form_valid(form)
        _log_master_audit(self.request, 'create', 'UnitNo', str(self.object.pk), f'Created UnitNo: {self.object.unit_name}')
        messages.success(self.request, 'Unit created successfully.')
        return response

@method_decorator(login_required, name='dispatch')
@method_decorator(_master_module_access('unit_list'), name='dispatch')
class UnitNoUpdateView(MasterReturnUrlMixin, UpdateView):
    model = UnitNo
    fields = ['unit_name', 'is_active']
    template_name = 'masters/unitno_form.html'
    success_url = reverse_lazy('unit_list')
    
    def form_valid(self, form):
        _log_master_audit(self.request, 'update', 'UnitNo', str(self.object.pk), f'Updated UnitNo: {self.object.unit_name}')
        messages.success(self.request, 'Unit updated successfully.')
        return super().form_valid(form)

@login_required
@_master_module_access('unit_list')
def unit_no_delete(request, pk):
    """Delete a unit - function-based view to handle GET requests properly"""
    unit = get_object_or_404(UnitNo, pk=pk)
    unit_name = unit.unit_name
    unit.delete()
    _log_master_audit(request, 'delete', 'UnitNo', str(pk), f'Deleted UnitNo: {unit_name}')
    messages.success(request, f'Unit "{unit_name}" deleted successfully.')
    return redirect_back_to_master(request, 'unit_list')

@login_required
@_master_module_access('unit_list')
def unit_no_enable(request, pk):
    unit = get_object_or_404(UnitNo, pk=pk)
    unit.is_active = True
    unit.save()
    _log_master_audit(request, 'update', 'UnitNo', str(pk), f'Enabled UnitNo: {unit.unit_name}')
    messages.success(request, f'Unit {unit.unit_name} enabled successfully.')
    return redirect_back_to_master(request, 'unit_list')

@login_required
@_master_module_access('unit_list')
def unit_no_disable(request, pk):
    unit = get_object_or_404(UnitNo, pk=pk)
    unit.is_active = False
    unit.save()
    _log_master_audit(request, 'update', 'UnitNo', str(pk), f'Disabled UnitNo: {unit.unit_name}')
    messages.success(request, f'Unit {unit.unit_name} disabled successfully.')
    return redirect_back_to_master(request, 'unit_list')

# Master Management Dashboard
@login_required
@module_access_required('master_management_dashboard')
def master_management_dashboard(request):
    """Comprehensive master management dashboard (accessible via master_management_dashboard module)."""
    context = {
        'master_tables': [
            {
                'name': 'Therapy Master',
                'model': 'TherapyMaster',
                'url': 'therapy_master_manage',
                'export_type': 'therapy',
                'description': 'Manage therapy types and details',
                'count': TherapyMaster.objects.count(),
                'active_count': TherapyMaster.objects.filter(is_active=True).count(),
            },
            {
                'name': 'Therapy Group Master',
                'model': 'TherapyGroup',
                'url': 'therapy_group_manage',
                'export_type': 'therapy_group',
                'description': 'Manage therapy groups/categories',
                'count': TherapyGroup.objects.count(),
                'active_count': TherapyGroup.objects.filter(is_active=True).count(),
            },
            {
                'name': 'Item Master',
                'model': 'ItemMaster',
                'url': 'item_master_manage',
                'export_type': 'item',
                'description': 'Manage items used in therapies',
                'count': ItemMaster.objects.count(),
                'active_count': ItemMaster.objects.filter(is_active=True).count(),
            },
            {
                'name': 'Item Group Master',
                'model': 'ItemGroup',
                'url': 'item_group_manage',
                'export_type': 'item_group',
                'description': 'Manage item groups/categories',
                'count': ItemGroup.objects.count(),
                'active_count': ItemGroup.objects.filter(is_active=True).count(),
            },
            {
                'name': 'Slot Master',
                'model': 'SlotMaster',
                'url': 'slot_master_manage',
                'export_type': 'slot',
                'description': 'Manage therapy time slots',
                'count': SlotMaster.objects.count(),
                'active_count': SlotMaster.objects.filter(is_active=True).count(),
            },
            {
                'name': 'Therapist Master',
                'model': 'TherapistMaster',
                'url': 'therapist_master_manage',
                'export_type': 'therapist',
                'description': 'Manage therapists and their details',
                'count': TherapistMaster.objects.count(),
                'active_count': TherapistMaster.objects.filter(is_active=True).count(),
            },
            {
                'name': 'Procurement Sources',
                'model': 'Procured',
                'url': 'procured_manage',
                'export_type': 'procured',
                'description': 'Manage procurement sources',
                'count': Procured.objects.count(),
                'active_count': Procured.objects.filter(is_active=True).count(),
            },
            {
                'name': 'Oil Classes',
                'model': 'OilClass',
                'url': 'oilclass_manage',
                'export_type': 'oil_class',
                'description': 'Manage oil categories',
                'count': OilClass.objects.count(),
                'active_count': OilClass.objects.filter(is_active=True).count(),
            },
            {
                'name': 'Usage Types',
                'model': 'UsageType',
                'url': 'usagetype_manage',
                'export_type': 'usage_type',
                'description': 'Manage usage types',
                'count': UsageType.objects.count(),
                'active_count': UsageType.objects.filter(is_active=True).count(),
            },
            {
                'name': 'Prescription Times',
                'model': 'PrescriptionTime',
                'url': 'prestime_manage',
                'export_type': 'prescription_time',
                'description': 'Manage prescription time slots',
                'count': PrescriptionTime.objects.count(),
                'active_count': PrescriptionTime.objects.filter(is_active=True).count(),
            },
            {
                'name': 'Prescription Scopes',
                'model': 'PrescriptionScope',
                'url': 'prescope_manage',
                'export_type': 'prescription_scope',
                'description': 'Manage prescription scopes',
                'count': PrescriptionScope.objects.count(),
                'active_count': PrescriptionScope.objects.filter(is_active=True).count(),
            },
            {
                'name': 'Unit Numbers',
                'model': 'UnitNo',
                'url': 'unit_list',
                'export_type': 'unit_no',
                'description': 'Manage unit measurements',
                'count': UnitNo.objects.count(),
                'active_count': UnitNo.objects.filter(is_active=True).count(),
            },
            {
                'name': 'Ingredient Master',
                'model': 'IngredientMaster',
                'url': 'ingredient_master_manage',
                'export_type': 'ingredient',
                'description': 'Manage ingredients used in prescriptions',
                'count': IngredientMaster.objects.count(),
                'active_count': IngredientMaster.objects.filter(is_active=True).count(),
            },
            {
                'name': 'Treatment Room Master',
                'model': 'TreatmentRoom',
                'url': 'treatment_room_master_manage',
                'export_type': 'treatment_room',
                'description': 'Manage treatment rooms for therapy allocation',
                'count': TreatmentRoom.objects.count(),
                'active_count': TreatmentRoom.objects.filter(is_active=True).count(),
            },
            {
                'name': 'Therapist Preference Config',
                'model': 'TherapistPreferenceConfig',
                'url': 'admin:masters_therapistpreferenceconfig_changelist',
                'description': 'Configure doctor monthly quota & max preferred therapists limit',
                'count': TherapistPreferenceConfig.objects.count(),
                'active_count': TherapistPreferenceConfig.objects.filter(is_active=True).count(),
            },
        ]
    }
    return render(request, 'masters/master_management_dashboard.html', context)

# Therapy Master CRUD Views
@method_decorator(login_required, name='dispatch')
@method_decorator(_master_module_access('therapy_master_manage'), name='dispatch')
class TherapyMasterManagementView(MasterListQueryMixin, ListView):
    model = TherapyMaster
    template_name = 'masters/therapy_master_manage.html'
    context_object_name = 'therapy_list'
    paginate_by = 20

    def get_queryset(self):
        queryset = TherapyMaster.objects.select_related('therapy_group').all()
        
        # Search filter (server-side)
        search = self.request.GET.get('search', '').strip()
        if search:
            queryset = queryset.filter(
                db_models.Q(therapy_code__icontains=search) |
                db_models.Q(therapy_name__icontains=search) |
                db_models.Q(therapy_group__name__icontains=search) |
                db_models.Q(therapy_category__icontains=search) |
                db_models.Q(therapy_duration__icontains=search)
            )
        
        # Status filter (server-side)
        status = self.request.GET.get('status', '')
        if status == 'active':
            queryset = queryset.filter(is_active=True)
        elif status == 'inactive':
            queryset = queryset.filter(is_active=False)
        
        # Category filter (server-side)
        category = self.request.GET.get('category', '')
        if category:
            queryset = queryset.filter(therapy_category=category)

        # Therapy group filter
        therapy_group = self.request.GET.get('therapy_group', '').strip()
        if therapy_group == 'none':
            queryset = queryset.filter(therapy_group__isnull=True)
        elif therapy_group.isdigit():
            queryset = queryset.filter(therapy_group_id=int(therapy_group))

        # Patient type filter (IP / OP)
        patient_type = self.request.GET.get('patient_type', '').strip().upper()
        if patient_type in ('IP', 'OP'):
            queryset = queryset.filter(patient_type=patient_type)

        # Bathing required filter
        bathing = self.request.GET.get('bathing', '').strip()
        if bathing in ('Yes', 'No'):
            queryset = queryset.filter(bathing_required__iexact=bathing)

        # Room required filter
        room_required = self.request.GET.get('room_required', '').strip()
        if room_required in ('Yes', 'No'):
            queryset = queryset.filter(treatment_room_required__iexact=room_required)

        # Special therapy type filter
        special_type = self.request.GET.get('special_type', '').strip().lower()
        if special_type == 'steam':
            queryset = queryset.filter(is_steam_therapy=True)
        elif special_type == 'vamanam':
            queryset = queryset.filter(is_vamanam=True)
        elif special_type == 'vasthi':
            queryset = queryset.filter(is_vasthi=True)
        elif special_type == 'dhara_pizhichil':
            queryset = queryset.filter(is_dhara_pizhichil=True)
        elif special_type == 'lepam':
            queryset = queryset.filter(is_lepam=True)
        elif special_type == 'regular':
            queryset = queryset.filter(
                is_steam_therapy=False,
                is_vamanam=False,
                is_vasthi=False,
                is_dhara_pizhichil=False,
                is_lepam=False,
            )

        return self.apply_sort(
            queryset,
            {
                'name_asc': ('therapy_name',),
                'name_desc': ('-therapy_name',),
                'code_asc': ('therapy_code',),
                'cost_asc': ('cost_of_therapy', 'therapy_name'),
                'cost_desc': ('-cost_of_therapy', 'therapy_name'),
                'newest': ('-created_at',),
            },
            ('therapy_name',),
        )
    
    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context['search'] = self.request.GET.get('search', '')
        context['status_filter'] = self.request.GET.get('status', '')
        context['category_filter'] = self.request.GET.get('category', '')
        context['therapy_group_filter'] = self.request.GET.get('therapy_group', '')
        context['patient_type_filter'] = self.request.GET.get('patient_type', '')
        context['bathing_filter'] = self.request.GET.get('bathing', '')
        context['room_required_filter'] = self.request.GET.get('room_required', '')
        context['special_type_filter'] = self.request.GET.get('special_type', '')
        context['therapy_groups'] = TherapyGroup.objects.filter(is_active=True).order_by('name')
        # Bulk upload context
        context['master_type'] = 'therapy'
        context['master_name'] = 'Therapy Master'
        context['required_fields'] = ['therapy_code', 'therapy_name', 'therapy_category', 'therapy_duration',
                                     'bathing_required', 'treatment_room_required', 'cost_of_therapy', 'patient_type',
                                     'no_of_super_senior_therapist', 'no_of_senior_therapist',
                                     'no_of_junior_therapist', 'no_of_trainee_therapist', 'is_active']
        context['optional_fields'] = ['therapy_group']
        try:
            from reshedule import get_steam_therapy_rooms, get_vamanam_treatment_rooms, get_vamanam_slots, get_vasthi_slot_names
            from allocation_engine.rules.lepam import get_lepam_restricted_slot_names
            steam_rooms = get_steam_therapy_rooms()
            context['steam_rooms'] = steam_rooms
            context['steam_rooms_display'] = ', '.join(steam_rooms)
            v_rooms = get_vamanam_treatment_rooms()
            v_slots = get_vamanam_slots()
            context['vamanam_rooms'] = v_rooms
            context['vamanam_rooms_display'] = ', '.join(v_rooms) if v_rooms else 'None configured'
            context['vamanam_slots'] = v_slots
            context['vamanam_slots_display'] = ', '.join(v_slots) if v_slots else '05:00, 05:30'
            vasthi_slots = get_vasthi_slot_names()
            context['vasthi_slots'] = vasthi_slots
            context['vasthi_slots_display'] = ', '.join(vasthi_slots) if vasthi_slots else 'None configured'
            lepam_slots = get_lepam_restricted_slot_names()
            context['lepam_restricted_slots'] = lepam_slots
            context['lepam_restricted_slots_display'] = ', '.join(lepam_slots) if lepam_slots else 'None configured'
        except Exception:
            context['steam_rooms'] = ['TR-12', 'TR-9']
            context['steam_rooms_display'] = 'TR-12, TR-9'
            context['vamanam_rooms'] = []
            context['vamanam_rooms_display'] = 'None configured'
            context['vamanam_slots'] = ['05:00', '05:30']
            context['vamanam_slots_display'] = '05:00, 05:30'
            context['vasthi_slots'] = ['08:30 AM']
            context['vasthi_slots_display'] = '08:30 AM'
            context['lepam_restricted_slots'] = []
            context['lepam_restricted_slots_display'] = 'None configured'
        return context

@method_decorator(login_required, name='dispatch')
@method_decorator(_master_module_access('therapy_master_manage'), name='dispatch')
class TherapyMasterCreateView(MasterReturnUrlMixin, CreateView):
    model = TherapyMaster
    fields = ['therapy_name', 'therapy_group', 'therapy_category', 'therapy_duration', 'bathing_required', 'treatment_room_required', 'cost_of_therapy', 'patient_type', 'is_steam_therapy', 'is_vamanam', 'is_vasthi', 'is_dhara_pizhichil', 'is_lepam', 'no_of_super_senior_therapist', 'no_of_senior_therapist', 'no_of_junior_therapist', 'no_of_trainee_therapist', 'is_active']
    template_name = 'masters/therapy_master_form.html'
    success_url = reverse_lazy('therapy_master_manage')

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        try:
            from reshedule import get_steam_therapy_rooms, get_vamanam_treatment_rooms, get_vamanam_slots, get_vasthi_slot_names
            from allocation_engine.rules.lepam import get_lepam_restricted_slot_names
            steam_rooms = get_steam_therapy_rooms()
            context['steam_rooms'] = steam_rooms
            context['steam_rooms_display'] = ', '.join(steam_rooms)
            v_rooms = get_vamanam_treatment_rooms()
            v_slots = get_vamanam_slots()
            context['vamanam_rooms'] = v_rooms
            context['vamanam_rooms_display'] = ', '.join(v_rooms) if v_rooms else 'None configured'
            context['vamanam_slots'] = v_slots
            context['vamanam_slots_display'] = ', '.join(v_slots) if v_slots else '05:00, 05:30'
            vasthi_slots = get_vasthi_slot_names()
            context['vasthi_slots'] = vasthi_slots
            context['vasthi_slots_display'] = ', '.join(vasthi_slots) if vasthi_slots else 'None configured'
            lepam_slots = get_lepam_restricted_slot_names()
            context['lepam_restricted_slots'] = lepam_slots
            context['lepam_restricted_slots_display'] = ', '.join(lepam_slots) if lepam_slots else 'None configured'
        except Exception:
            context['steam_rooms'] = ['TR-12', 'TR-9']
            context['steam_rooms_display'] = 'TR-12, TR-9'
            context['vamanam_rooms'] = []
            context['vamanam_rooms_display'] = 'None configured'
            context['vamanam_slots'] = ['05:00', '05:30']
            context['vamanam_slots_display'] = '05:00, 05:30'
            context['vasthi_slots'] = ['08:30 AM']
            context['vasthi_slots_display'] = '08:30 AM'
            context['lepam_restricted_slots'] = []
            context['lepam_restricted_slots_display'] = 'None configured'
        return context

    def get_form(self, form_class=None):
        form = super().get_form(form_class)
        # Make therapy_code read-only/hidden since it's auto-generated
        if 'therapy_code' in form.fields:
            form.fields['therapy_code'].widget.attrs['readonly'] = True
        # Filter therapy_group to show only active groups - keep optional (only non-required field)
        if 'therapy_group' in form.fields:
            form.fields['therapy_group'].queryset = TherapyGroup.objects.filter(is_active=True).order_by('name')
            form.fields['therapy_group'].empty_label = '-- Select Group --'
            form.fields['therapy_group'].widget.attrs['class'] = 'form-control'
            form.fields['therapy_group'].required = False
        # Make all other fields required (except therapy_group and is_steam_therapy)
        for field_name in ['therapy_name', 'therapy_category', 'therapy_duration', 'bathing_required',
                           'treatment_room_required', 'cost_of_therapy', 'patient_type',
                           'no_of_super_senior_therapist', 'no_of_senior_therapist',
                           'no_of_junior_therapist', 'no_of_trainee_therapist']:
            if field_name in form.fields:
                form.fields[field_name].required = True
        # Update therapy_category to use dropdown with Medium, Hard, Easy
        if 'therapy_category' in form.fields:
            form.fields['therapy_category'].widget = forms.Select(choices=[
                ('', 'Select Category'),
                ('Medium', 'Medium'),
                ('Hard', 'Hard'),
                ('Easy', 'Easy'),
            ], attrs={'class': 'form-select'})
        return form

    def form_valid(self, form):
        # Auto-generate unique therapy code by incrementing from highest existing code
        # Get all existing therapy codes that start with THEB
        existing_codes = TherapyMaster.objects.filter(
            therapy_code__startswith='THEB'
        ).values_list('therapy_code', flat=True)
        
        # Extract numbers from existing codes and find the highest
        max_number = 0
        for code in existing_codes:
            try:
                # Extract number part after 'THEB'
                number_part = int(code.replace('THEB', ''))
                if number_part > max_number:
                    max_number = number_part
            except (ValueError, AttributeError):
                continue
        
        # Increment by 1
        next_number = max_number + 1
        
        # Ensure it doesn't exceed 999
        if next_number > 999:
            raise ValueError("Maximum therapy code limit reached (THEB999)")
        
        # Generate new code
        therapy_code = f"THEB{next_number:03d}"
        
        # Calculate total number of therapists
        instance = form.save(commit=False)
        instance.therapy_code = therapy_code
        instance.total_no_of_therapist = (
            instance.no_of_super_senior_therapist +
            instance.no_of_senior_therapist +
            instance.no_of_junior_therapist +
            instance.no_of_trainee_therapist
        )
        instance.save()
        _log_master_audit(self.request, 'create', 'TherapyMaster', str(instance.pk), f'Created TherapyMaster: {instance.therapy_name} ({therapy_code})')
        messages.success(self.request, f'Therapy "{instance.therapy_name}" ({therapy_code}) created successfully.')
        return redirect(self.get_success_url())

@method_decorator(login_required, name='dispatch')
@method_decorator(_master_module_access('therapy_master_manage'), name='dispatch')
class TherapyMasterUpdateView(MasterReturnUrlMixin, UpdateView):
    model = TherapyMaster
    fields = ['therapy_name', 'therapy_group', 'therapy_category', 'therapy_duration', 'bathing_required', 'treatment_room_required', 'cost_of_therapy', 'patient_type', 'is_steam_therapy', 'is_vamanam', 'is_vasthi', 'is_dhara_pizhichil', 'is_lepam', 'no_of_super_senior_therapist', 'no_of_senior_therapist', 'no_of_junior_therapist', 'no_of_trainee_therapist', 'is_active']
    template_name = 'masters/therapy_master_form.html'
    success_url = reverse_lazy('therapy_master_manage')
    
    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        try:
            from reshedule import get_steam_therapy_rooms, get_vamanam_treatment_rooms, get_vamanam_slots, get_vasthi_slot_names
            from allocation_engine.rules.lepam import get_lepam_restricted_slot_names
            steam_rooms = get_steam_therapy_rooms()
            context['steam_rooms'] = steam_rooms
            context['steam_rooms_display'] = ', '.join(steam_rooms)
            v_rooms = get_vamanam_treatment_rooms()
            v_slots = get_vamanam_slots()
            context['vamanam_rooms'] = v_rooms
            context['vamanam_rooms_display'] = ', '.join(v_rooms) if v_rooms else 'None configured'
            context['vamanam_slots'] = v_slots
            context['vamanam_slots_display'] = ', '.join(v_slots) if v_slots else '05:00, 05:30'
            vasthi_slots = get_vasthi_slot_names()
            context['vasthi_slots'] = vasthi_slots
            context['vasthi_slots_display'] = ', '.join(vasthi_slots) if vasthi_slots else 'None configured'
            lepam_slots = get_lepam_restricted_slot_names()
            context['lepam_restricted_slots'] = lepam_slots
            context['lepam_restricted_slots_display'] = ', '.join(lepam_slots) if lepam_slots else 'None configured'
        except Exception:
            context['steam_rooms'] = ['TR-12', 'TR-9']
            context['steam_rooms_display'] = 'TR-12, TR-9'
            context['vamanam_rooms'] = []
            context['vamanam_rooms_display'] = 'None configured'
            context['vamanam_slots'] = ['05:00', '05:30']
            context['vamanam_slots_display'] = '05:00, 05:30'
            context['vasthi_slots'] = ['08:30 AM']
            context['vasthi_slots_display'] = '08:30 AM'
            context['lepam_restricted_slots'] = []
            context['lepam_restricted_slots_display'] = 'None configured'
        return context

    def get_form(self, form_class=None):
        form = super().get_form(form_class)
        # Make therapy_code read-only since it shouldn't be changed
        if 'therapy_code' in form.fields:
            form.fields['therapy_code'].widget.attrs['readonly'] = True
        # Filter therapy_group to show only active groups (and current group if inactive) - keep optional
        if 'therapy_group' in form.fields:
            current_group = self.object.therapy_group
            if current_group:
                # Include current group even if inactive
                form.fields['therapy_group'].queryset = TherapyGroup.objects.filter(
                    db_models.Q(is_active=True) | db_models.Q(pk=current_group.pk)
                ).order_by('name')
            else:
                form.fields['therapy_group'].queryset = TherapyGroup.objects.filter(is_active=True).order_by('name')
            form.fields['therapy_group'].empty_label = '-- Select Group --'
            form.fields['therapy_group'].widget.attrs['class'] = 'form-control'
            form.fields['therapy_group'].required = False
        # Make all other fields required (except therapy_group)
        for field_name in ['therapy_name', 'therapy_category', 'therapy_duration', 'bathing_required',
                           'treatment_room_required', 'cost_of_therapy', 'patient_type',
                           'no_of_super_senior_therapist', 'no_of_senior_therapist',
                           'no_of_junior_therapist', 'no_of_trainee_therapist']:
            if field_name in form.fields:
                form.fields[field_name].required = True
        # Update therapy_category to use dropdown with Medium, Hard, Easy
        if 'therapy_category' in form.fields:
            form.fields['therapy_category'].widget = forms.Select(choices=[
                ('', 'Select Category'),
                ('Medium', 'Medium'),
                ('Hard', 'Hard'),
                ('Easy', 'Easy'),
            ], attrs={'class': 'form-select'})
        return form
    
    def form_valid(self, form):
        old_category = ''
        if getattr(self, 'object', None) and getattr(self.object, 'pk', None):
            old_category = (
                TherapyMaster.objects.filter(pk=self.object.pk)
                .values_list('therapy_category', flat=True)
                .first()
                or ''
            ).strip()
        # Auto-calculate total number of therapists
        instance = form.save(commit=False)
        instance.total_no_of_therapist = (
            instance.no_of_super_senior_therapist +
            instance.no_of_senior_therapist +
            instance.no_of_junior_therapist +
            instance.no_of_trainee_therapist
        )
        instance.save()
        _log_master_audit(self.request, 'update', 'TherapyMaster', str(self.object.pk), f'Updated TherapyMaster: {instance.therapy_name}')

        recovered_count = 0
        new_category = (getattr(instance, 'therapy_category', '') or '').strip()
        if old_category.lower() == 'hard' and new_category.lower() != 'hard':
            try:
                from allocation_engine.scheduling.hard_conflict_recovery import (
                    retry_hard_conflict_bookings_for_therapy_downgrade,
                )
                recovery = retry_hard_conflict_bookings_for_therapy_downgrade(
                    therapy_code=instance.therapy_code,
                    therapy_name=instance.therapy_name,
                )
                recovered_count = recovery.get('scheduled', 0)
            except Exception as _retry_err:
                print(f"[HARD CONFLICT RECOVERY] Error after TherapyMasterUpdateView: {_retry_err}")

        success_msg = f'Therapy "{instance.therapy_name}" updated successfully.'
        if recovered_count > 0:
            success_msg += f' {recovered_count} previously conflicted booking(s) were automatically scheduled.'
        messages.success(self.request, success_msg)
        return redirect(self.get_success_url())

@login_required
@_master_module_access('therapy_master_manage')
def therapy_master_delete(request, pk):
    """Delete a therapy - function-based view to handle GET requests properly"""
    therapy = get_object_or_404(TherapyMaster, pk=pk)
    therapy_name = therapy.therapy_name
    therapy.delete()
    _log_master_audit(request, 'delete', 'TherapyMaster', str(pk), f'Deleted TherapyMaster: {therapy_name}')
    messages.success(request, f'Therapy "{therapy_name}" deleted successfully.')
    return redirect_back_to_master(request, 'therapy_master_manage')


@login_required
@_master_module_access('therapy_master_manage')
def therapy_master_enable(request, pk):
    """Enable a therapy master record."""
    therapy = get_object_or_404(TherapyMaster, pk=pk)
    therapy.is_active = True
    therapy.save()
    _log_master_audit(request, 'update', 'TherapyMaster', str(pk), f'Enabled TherapyMaster: {therapy.therapy_name}')
    messages.success(request, f'Therapy "{therapy.therapy_name}" enabled successfully.')
    return redirect_back_to_master(request, 'therapy_master_manage')


@login_required
@_master_module_access('therapy_master_manage')
def therapy_master_disable(request, pk):
    """Disable a therapy master record."""
    therapy = get_object_or_404(TherapyMaster, pk=pk)
    therapy.is_active = False
    therapy.save()
    _log_master_audit(request, 'update', 'TherapyMaster', str(pk), f'Disabled TherapyMaster: {therapy.therapy_name}')
    messages.success(request, f'Therapy "{therapy.therapy_name}" disabled successfully.')
    return redirect_back_to_master(request, 'therapy_master_manage')


@login_required
@_master_module_access('therapy_master_manage')
@require_http_methods(["GET", "POST"])
def therapy_master_toggle_vasthi(request, pk):
    """Toggle Vasthi status for a therapy"""
    therapy = get_object_or_404(TherapyMaster, pk=pk)
    therapy.is_vasthi = not therapy.is_vasthi
    therapy.save(update_fields=['is_vasthi', 'updated_at'])
    status_str = "Vasthi Therapy" if therapy.is_vasthi else "Regular Therapy"
    _log_master_audit(request, 'update', 'TherapyMaster', str(pk), f'Changed TherapyMaster {therapy.therapy_code} Vasthi status to: {status_str}')
    if request.headers.get('x-requested-with') == 'XMLHttpRequest' or request.content_type == 'application/json':
        return JsonResponse({'success': True, 'is_vasthi': therapy.is_vasthi, 'message': f'Therapy "{therapy.therapy_name}" is now designated as {status_str}.'})
    messages.success(request, f'Therapy "{therapy.therapy_name}" is now designated as {status_str}.')
    return redirect_back_to_master(request, 'therapy_master_manage')


@login_required
@_master_module_access('therapy_master_manage')
@require_http_methods(["GET", "POST"])
def therapy_master_toggle_dhara_pizhichil(request, pk):
    """Toggle Dhara & Pizhichil strict room continuity status for a therapy"""
    therapy = get_object_or_404(TherapyMaster, pk=pk)
    therapy.is_dhara_pizhichil = not therapy.is_dhara_pizhichil
    therapy.save(update_fields=['is_dhara_pizhichil', 'updated_at'])
    status_str = "Dhara & Pizhichil Therapy (Strict Room Continuity)" if therapy.is_dhara_pizhichil else "Regular Therapy"
    _log_master_audit(request, 'update', 'TherapyMaster', str(pk), f'Changed TherapyMaster {therapy.therapy_code} Dhara & Pizhichil status to: {status_str}')
    if request.headers.get('x-requested-with') == 'XMLHttpRequest' or request.content_type == 'application/json':
        return JsonResponse({'success': True, 'is_dhara_pizhichil': therapy.is_dhara_pizhichil, 'message': f'Therapy "{therapy.therapy_name}" is now designated as {status_str}.'})
    messages.success(request, f'Therapy "{therapy.therapy_name}" is now designated as {status_str}.')
    return redirect_back_to_master(request, 'therapy_master_manage')


@login_required
@_master_module_access('therapy_master_manage')
@require_http_methods(["GET", "POST"])
def therapy_master_toggle_lepam(request, pk):
    """Toggle Lepam therapy status for a therapy"""
    therapy = get_object_or_404(TherapyMaster, pk=pk)
    therapy.is_lepam = not therapy.is_lepam
    therapy.save(update_fields=['is_lepam', 'updated_at'])
    status_str = "Lepam Therapy (Slot-Restricted)" if therapy.is_lepam else "Regular Therapy"
    _log_master_audit(request, 'update', 'TherapyMaster', str(pk), f'Changed TherapyMaster {therapy.therapy_code} Lepam status to: {status_str}')
    if request.headers.get('x-requested-with') == 'XMLHttpRequest' or request.content_type == 'application/json':
        return JsonResponse({'success': True, 'is_lepam': therapy.is_lepam, 'message': f'Therapy "{therapy.therapy_name}" is now designated as {status_str}.'})
    messages.success(request, f'Therapy "{therapy.therapy_name}" is now designated as {status_str}.')
    return redirect_back_to_master(request, 'therapy_master_manage')

# Item Master CRUD Views
@method_decorator(login_required, name='dispatch')
@method_decorator(_master_module_access('item_master_manage'), name='dispatch')
class ItemMasterManagementView(MasterListQueryMixin, ListView):
    model = ItemMaster
    template_name = 'masters/item_master_manage.html'
    context_object_name = 'item_list'
    paginate_by = 20

    def get_queryset(self):
        queryset = ItemMaster.objects.select_related('item_group', 'umo', 'procured_from').all()
        
        # Search filter
        search = self.request.GET.get('search', '').strip()
        if search:
            queryset = queryset.filter(
                db_models.Q(item_code__icontains=search) |
                db_models.Q(item_name__icontains=search) |
                db_models.Q(item_group__name__icontains=search) |
                db_models.Q(umo__unit_name__icontains=search) |
                db_models.Q(procured_from__name__icontains=search)
            )
        
        # Status filter
        status = self.request.GET.get('status', '')
        if status == 'active':
            queryset = queryset.filter(is_active=True)
        elif status == 'inactive':
            queryset = queryset.filter(is_active=False)
        
        # Group filter
        group = self.request.GET.get('group', '').strip()
        if group == 'none':
            queryset = queryset.filter(item_group__isnull=True)
        elif group.isdigit():
            queryset = queryset.filter(item_group_id=int(group))

        # UOM filter
        umo = self.request.GET.get('umo', '').strip()
        if umo == 'none':
            queryset = queryset.filter(umo__isnull=True)
        elif umo.isdigit():
            queryset = queryset.filter(umo_id=int(umo))

        # Procured From filter
        procured_from = self.request.GET.get('procured_from', '').strip()
        if procured_from == 'none':
            queryset = queryset.filter(procured_from__isnull=True)
        elif procured_from.isdigit():
            queryset = queryset.filter(procured_from_id=int(procured_from))

        return self.apply_sort(
            queryset,
            {
                'name_asc': ('item_name',),
                'name_desc': ('-item_name',),
                'code_asc': ('item_code',),
                'code_desc': ('-item_code',),
                'newest': ('-created_at',),
            },
            ('item_name',),
        )
    
    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context['master_type'] = 'item'
        context['master_name'] = 'Item Master'
        context['required_fields'] = ['item_name']
        context['optional_fields'] = ['item_group', 'umo', 'min_quantity', 'max_quantity', 'procured_from', 'is_active']
        context['search'] = self.request.GET.get('search', '')
        context['status_filter'] = self.request.GET.get('status', '')
        context['group_filter'] = self.request.GET.get('group', '')
        context['umo_filter'] = self.request.GET.get('umo', '')
        context['procured_from_filter'] = self.request.GET.get('procured_from', '')
        context['item_groups'] = ItemGroup.objects.filter(is_active=True).order_by('name')
        context['units'] = UnitNo.objects.filter(is_active=True).order_by('unit_name')
        context['procured_sources'] = Procured.objects.filter(is_active=True).order_by('name')
        return context


class ItemMasterForm(forms.ModelForm):
    """Custom form for ItemMaster with filtered procured_from dropdown"""
    class Meta:
        model = ItemMaster
        fields = ['item_name', 'item_group', 'umo', 'min_quantity', 'max_quantity', 'procured_from', 'is_active']
        widgets = {
            'item_name': forms.TextInput(attrs={'class': 'form-control'}),
            'item_group': forms.Select(attrs={'class': 'form-control'}),
            'umo': forms.Select(attrs={'class': 'form-control'}),
            'min_quantity': forms.NumberInput(attrs={'class': 'form-control', 'min': 0, 'placeholder': 'Min'}),
            'max_quantity': forms.NumberInput(attrs={'class': 'form-control', 'min': 0, 'placeholder': 'Max'}),
            'procured_from': forms.Select(attrs={'class': 'form-control'}),
            'is_active': forms.CheckboxInput(attrs={'class': 'form-check-input'}),
        }
    
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        # Filter procured_from to show only active sources
        self.fields['procured_from'].queryset = Procured.objects.filter(is_active=True).order_by('name')
        self.fields['procured_from'].empty_label = '-- Select Source --'
        # Filter item_group to show only active groups
        self.fields['item_group'].queryset = ItemGroup.objects.filter(is_active=True).order_by('name')
        self.fields['item_group'].empty_label = '-- Select Group --'
        # Filter umo to show only active units
        current_umo = self.instance.umo if self.instance and self.instance.pk else None
        if current_umo:
            # Include current unit even if inactive
            self.fields['umo'].queryset = UnitNo.objects.filter(
                db_models.Q(is_active=True) | db_models.Q(pk=current_umo.pk)
            ).order_by('unit_name')
        else:
            self.fields['umo'].queryset = UnitNo.objects.filter(is_active=True).order_by('unit_name')
        self.fields['umo'].empty_label = '-- Select UOM --'
        # Show item_code as read-only if editing
        if self.instance and self.instance.pk:
            self.fields['item_code'] = forms.CharField(
                widget=forms.TextInput(attrs={'class': 'form-control', 'readonly': True}),
                required=False,
                initial=self.instance.item_code
            )

@method_decorator(login_required, name='dispatch')
@method_decorator(_master_module_access('item_master_manage'), name='dispatch')
class ItemMasterCreateView(MasterReturnUrlMixin, CreateView):
    model = ItemMaster
    form_class = ItemMasterForm
    template_name = 'masters/item_master_form.html'
    success_url = reverse_lazy('item_master_manage')
    
    def form_valid(self, form):
        # Auto-generate item_code (numeric 4-5 digits)
        instance = form.save(commit=False)
        instance.item_code = generate_numeric_code(ItemMaster, 'item_code')
        instance.save()
        _log_master_audit(self.request, 'create', 'ItemMaster', str(instance.pk), f'Created ItemMaster: {instance.item_name} ({instance.item_code})')
        messages.success(self.request, f'Item "{instance.item_name}" ({instance.item_code}) created successfully.')
        return redirect(self.get_success_url())


@method_decorator(login_required, name='dispatch')
@method_decorator(_master_module_access('item_master_manage'), name='dispatch')
class ItemMasterUpdateView(MasterReturnUrlMixin, UpdateView):
    model = ItemMaster
    form_class = ItemMasterForm
    template_name = 'masters/item_master_form.html'
    success_url = reverse_lazy('item_master_manage')
    
    def form_valid(self, form):
        _log_master_audit(self.request, 'update', 'ItemMaster', str(self.object.pk), f'Updated ItemMaster: {self.object.item_name}')
        messages.success(self.request, 'Item updated successfully.')
        return super().form_valid(form)

@login_required
@_master_module_access('item_master_manage')
def item_master_delete(request, pk):
    """Delete an item - function-based view to handle GET requests properly"""
    item = get_object_or_404(ItemMaster, pk=pk)
    item_name = item.item_name
    item_code = item.item_code
    item.delete()
    _log_master_audit(request, 'delete', 'ItemMaster', str(pk), f'Deleted ItemMaster: {item_name} ({item_code})')
    messages.success(request, f'Item "{item_name}" ({item_code}) deleted successfully.')
    return redirect_back_to_master(request, 'item_master_manage')


@login_required
@_master_module_access('item_master_manage')
def item_master_enable(request, pk):
    """Enable an item master record."""
    item = get_object_or_404(ItemMaster, pk=pk)
    item.is_active = True
    item.save()
    _log_master_audit(request, 'update', 'ItemMaster', str(pk), f'Enabled ItemMaster: {item.item_name}')
    messages.success(request, f'Item "{item.item_name}" enabled successfully.')
    return redirect_back_to_master(request, 'item_master_manage')


@login_required
@_master_module_access('item_master_manage')
def item_master_disable(request, pk):
    """Disable an item master record."""
    item = get_object_or_404(ItemMaster, pk=pk)
    item.is_active = False
    item.save()
    _log_master_audit(request, 'update', 'ItemMaster', str(pk), f'Disabled ItemMaster: {item.item_name}')
    messages.success(request, f'Item "{item.item_name}" disabled successfully.')
    return redirect_back_to_master(request, 'item_master_manage')

# Item Group Master CRUD Views
@method_decorator(login_required, name='dispatch')
@method_decorator(_master_module_access('item_group_manage'), name='dispatch')
class ItemGroupManagementView(MasterListQueryMixin, ListView):
    model = ItemGroup
    template_name = 'masters/item_group_manage.html'
    context_object_name = 'item_group_list'
    paginate_by = 20

    def get_queryset(self):
        queryset = ItemGroup.objects.all()
        
        # Search filter
        search = self.request.GET.get('search', '').strip()
        if search:
            queryset = queryset.filter(
                db_models.Q(name__icontains=search)
            )
        
        # Status filter
        status = self.request.GET.get('status', '').strip().lower()
        if status == 'active':
            queryset = queryset.filter(is_active=True)
        elif status == 'inactive':
            queryset = queryset.filter(is_active=False)

        # Usage filter (linked to ItemMaster)
        usage = self.request.GET.get('usage', '').strip().lower()
        if usage in ('used', 'unused'):
            linked = Exists(ItemMaster.objects.filter(item_group=OuterRef('pk')))
            queryset = queryset.annotate(_is_used=linked).filter(_is_used=(usage == 'used'))

        return self.apply_sort(
            queryset,
            {
                'name_asc': ('name',),
                'name_desc': ('-name',),
                'newest': ('-created_at', 'name'),
                'oldest': ('created_at', 'name'),
            },
            ('name',),
        )
    
    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context['master_type'] = 'item_group'
        context['master_name'] = 'Item Group Master'
        context['required_fields'] = ['name']
        context['optional_fields'] = ['is_active']
        context['search'] = self.request.GET.get('search', '')
        context['status_filter'] = self.request.GET.get('status', '')
        context['usage_filter'] = self.request.GET.get('usage', '')
        return context
    
    def post(self, request, *args, **kwargs):
        """Handle POST requests for creating new item groups"""
        name = request.POST.get('name')
        is_active = request.POST.get('is_active') == 'on'
        
        # Create new record
        if name:
            try:
                ItemGroup.objects.create(
                    name=name,
                    is_active=is_active
                )
                messages.success(request, f'Item group "{name}" created successfully.')
            except Exception as e:
                messages.error(request, f'Error creating item group: {str(e)}')
        else:
            messages.error(request, 'Name is required.')
        
        return redirect_back_to_master(request, 'item_group_manage')

@method_decorator(login_required, name='dispatch')
@method_decorator(_master_module_access('item_group_manage'), name='dispatch')
class ItemGroupCreateView(MasterReturnUrlMixin, CreateView):
    model = ItemGroup
    fields = ['name', 'is_active']
    template_name = 'masters/item_group_form.html'
    success_url = reverse_lazy('item_group_manage')
    
    def form_valid(self, form):
        response = super().form_valid(form)
        _log_master_audit(self.request, 'create', 'ItemGroup', str(self.object.pk), f'Created ItemGroup: {self.object.name}')
        messages.success(self.request, 'Item group created successfully.')
        return response

@method_decorator(login_required, name='dispatch')
@method_decorator(_master_module_access('item_group_manage'), name='dispatch')
class ItemGroupUpdateView(MasterReturnUrlMixin, UpdateView):
    model = ItemGroup
    fields = ['name', 'is_active']
    template_name = 'masters/item_group_form.html'
    success_url = reverse_lazy('item_group_manage')
    
    def form_valid(self, form):
        _log_master_audit(self.request, 'update', 'ItemGroup', str(self.object.pk), f'Updated ItemGroup: {self.object.name}')
        messages.success(self.request, 'Item group updated successfully.')
        return super().form_valid(form)

@login_required
@_master_module_access('item_group_manage')
def item_group_delete(request, pk):
    """Delete an item group - function-based view to handle GET requests properly"""
    try:
        item_group = get_object_or_404(ItemGroup, pk=pk)
        item_group_name = item_group.name
        
        # Check if any items are using this group
        items_using_group = ItemMaster.objects.filter(item_group=item_group).count()
        if items_using_group > 0:
            messages.error(request, f'Cannot delete item group "{item_group_name}" because {items_using_group} item(s) are using it. Please update those items first.')
            return redirect_back_to_master(request, 'item_group_manage')
        
        item_group.delete()
        _log_master_audit(request, 'delete', 'ItemGroup', str(pk), f'Deleted ItemGroup: {item_group_name}')
        messages.success(request, f'Item group "{item_group_name}" deleted successfully.')
    except Exception as e:
        messages.error(request, f'Error deleting item group: {str(e)}')
    
    return redirect_back_to_master(request, 'item_group_manage')

@login_required
@_master_module_access('item_group_manage')
def item_group_enable(request, pk):
    """Enable an item group"""
    item_group = get_object_or_404(ItemGroup, pk=pk)
    item_group.is_active = True
    item_group.save()
    _log_master_audit(request, 'update', 'ItemGroup', str(pk), f'Enabled ItemGroup: {item_group.name}')
    messages.success(request, f'Item group "{item_group.name}" enabled successfully.')
    return redirect_back_to_master(request, 'item_group_manage')

@login_required
@_master_module_access('item_group_manage')
def item_group_disable(request, pk):
    """Disable an item group"""
    item_group = get_object_or_404(ItemGroup, pk=pk)
    item_group.is_active = False
    item_group.save()
    _log_master_audit(request, 'update', 'ItemGroup', str(pk), f'Disabled ItemGroup: {item_group.name}')
    messages.success(request, f'Item group "{item_group.name}" disabled successfully.')
    return redirect_back_to_master(request, 'item_group_manage')

# Therapy Group Master CRUD Views
@method_decorator(login_required, name='dispatch')
@method_decorator(_master_module_access('therapy_group_manage'), name='dispatch')
class TherapyGroupManagementView(MasterListQueryMixin, ListView):
    model = TherapyGroup
    template_name = 'masters/therapy_group_manage.html'
    context_object_name = 'therapy_group_list'
    paginate_by = 20

    def get_queryset(self):
        queryset = TherapyGroup.objects.all()
        
        # Search filter
        search = self.request.GET.get('search', '').strip()
        if search:
            queryset = queryset.filter(
                db_models.Q(name__icontains=search)
            )
        
        # Status filter
        status = self.request.GET.get('status', '').strip().lower()
        if status == 'active':
            queryset = queryset.filter(is_active=True)
        elif status == 'inactive':
            queryset = queryset.filter(is_active=False)

        # Usage filter (linked to TherapyMaster)
        usage = self.request.GET.get('usage', '').strip().lower()
        if usage in ('used', 'unused'):
            linked = Exists(TherapyMaster.objects.filter(therapy_group=OuterRef('pk')))
            queryset = queryset.annotate(_is_used=linked).filter(_is_used=(usage == 'used'))

        return self.apply_sort(
            queryset,
            {
                'name_asc': ('name',),
                'name_desc': ('-name',),
                'newest': ('-created_at', 'name'),
                'oldest': ('created_at', 'name'),
            },
            ('name',),
        )
    
    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context['master_type'] = 'therapy_group'
        context['master_name'] = 'Therapy Group Master'
        context['required_fields'] = ['name']
        context['optional_fields'] = ['is_active']
        context['search'] = self.request.GET.get('search', '')
        context['status_filter'] = self.request.GET.get('status', '')
        context['usage_filter'] = self.request.GET.get('usage', '')
        return context
    
    def post(self, request, *args, **kwargs):
        """Handle POST requests for creating new therapy groups"""
        name = request.POST.get('name')
        is_active = request.POST.get('is_active') == 'on'
        
        # Create new record
        if name:
            try:
                obj = TherapyGroup.objects.create(name=name, is_active=is_active)
                _log_master_audit(request, 'create', 'TherapyGroup', str(obj.id), f'Created TherapyGroup: {name}')
                messages.success(request, f'Therapy group "{name}" created successfully.')
            except Exception as e:
                messages.error(request, f'Error creating therapy group: {str(e)}')
        else:
            messages.error(request, 'Name is required.')
        
        return redirect_back_to_master(request, 'therapy_group_manage')

@method_decorator(login_required, name='dispatch')
@method_decorator(_master_module_access('therapy_group_manage'), name='dispatch')
class TherapyGroupCreateView(MasterReturnUrlMixin, CreateView):
    model = TherapyGroup
    fields = ['name', 'is_active']
    template_name = 'masters/therapy_group_form.html'
    success_url = reverse_lazy('therapy_group_manage')
    
    def form_valid(self, form):
        response = super().form_valid(form)
        _log_master_audit(self.request, 'create', 'TherapyGroup', str(self.object.pk), f'Created TherapyGroup: {self.object.name}')
        messages.success(self.request, 'Therapy group created successfully.')
        return response

@method_decorator(login_required, name='dispatch')
@method_decorator(_master_module_access('therapy_group_manage'), name='dispatch')
class TherapyGroupUpdateView(MasterReturnUrlMixin, UpdateView):
    model = TherapyGroup
    fields = ['name', 'is_active']
    template_name = 'masters/therapy_group_form.html'
    success_url = reverse_lazy('therapy_group_manage')
    
    def form_valid(self, form):
        _log_master_audit(self.request, 'update', 'TherapyGroup', str(self.object.pk), f'Updated TherapyGroup: {self.object.name}')
        messages.success(self.request, 'Therapy group updated successfully.')
        return super().form_valid(form)

@login_required
@_master_module_access('therapy_group_manage')
def therapy_group_delete(request, pk):
    """Delete a therapy group - function-based view to handle GET requests properly"""
    try:
        therapy_group = get_object_or_404(TherapyGroup, pk=pk)
        therapy_group_name = therapy_group.name
        
        # Check if any therapies are using this group
        therapies_using_group = TherapyMaster.objects.filter(therapy_group=therapy_group).count()
        if therapies_using_group > 0:
            messages.error(request, f'Cannot delete therapy group "{therapy_group_name}" because {therapies_using_group} therapy/therapies are using it. Please update those therapies first.')
            return redirect_back_to_master(request, 'therapy_group_manage')
        
        therapy_group.delete()
        _log_master_audit(request, 'delete', 'TherapyGroup', str(pk), f'Deleted TherapyGroup: {therapy_group_name}')
        messages.success(request, f'Therapy group "{therapy_group_name}" deleted successfully.')
    except Exception as e:
        messages.error(request, f'Error deleting therapy group: {str(e)}')
    
    return redirect_back_to_master(request, 'therapy_group_manage')

@login_required
@_master_module_access('therapy_group_manage')
def therapy_group_enable(request, pk):
    """Enable a therapy group"""
    therapy_group = get_object_or_404(TherapyGroup, pk=pk)
    therapy_group.is_active = True
    therapy_group.save()
    _log_master_audit(request, 'update', 'TherapyGroup', str(pk), f'Enabled TherapyGroup: {therapy_group.name}')
    messages.success(request, f'Therapy group "{therapy_group.name}" enabled successfully.')
    return redirect_back_to_master(request, 'therapy_group_manage')

@login_required
@_master_module_access('therapy_group_manage')
def therapy_group_disable(request, pk):
    """Disable a therapy group"""
    therapy_group = get_object_or_404(TherapyGroup, pk=pk)
    therapy_group.is_active = False
    therapy_group.save()
    _log_master_audit(request, 'update', 'TherapyGroup', str(pk), f'Disabled TherapyGroup: {therapy_group.name}')
    messages.success(request, f'Therapy group "{therapy_group.name}" disabled successfully.')
    return redirect_back_to_master(request, 'therapy_group_manage')

# Slot Master CRUD Views
@method_decorator(login_required, name='dispatch')
@method_decorator(_master_module_access('slot_master_manage'), name='dispatch')
class SlotMasterManagementView(MasterListQueryMixin, ListView):
    model = SlotMaster
    template_name = 'masters/slot_master_manage.html'
    context_object_name = 'slot_list'
    paginate_by = 20

    def get_queryset(self):
        import datetime
        queryset = SlotMaster.objects.all()
        
        # Search filter
        search = self.request.GET.get('search', '')
        if search:
            queryset = queryset.filter(
                db_models.Q(slot_number__icontains=search) |
                db_models.Q(slot_name__icontains=search)
            )
        
        # Status filter
        status = self.request.GET.get('status', '')
        if status == 'active':
            queryset = queryset.filter(is_active=True)
        elif status == 'inactive':
            queryset = queryset.filter(is_active=False)

        # Slot type filter (Vamanam / Vasthi / Lepam Restricted / Regular)
        slot_type = self.request.GET.get('slot_type', '').strip().lower()
        if slot_type == 'vamanam':
            queryset = queryset.filter(is_vamanam_slot=True)
        elif slot_type == 'vasthi':
            queryset = queryset.filter(is_vasthi_slot=True)
        elif slot_type == 'lepam_restricted':
            queryset = queryset.filter(is_lepam_restricted=True)
        elif slot_type == 'regular':
            queryset = queryset.filter(is_vamanam_slot=False, is_vasthi_slot=False, is_lepam_restricted=False)

        # Session filter (Morning < 12:00 / Afternoon >= 12:00)
        session = self.request.GET.get('session', '').strip().lower()
        if session == 'morning':
            queryset = queryset.filter(slot_time__lt=datetime.time(12, 0))
        elif session == 'afternoon':
            queryset = queryset.filter(slot_time__gte=datetime.time(12, 0))

        # Standard slots only: strictly exclude early-morning timing entries (< 06:30 AM)
        queryset = queryset.filter(slot_time__gte=datetime.time(6, 30))
        
        return self.apply_sort(
            queryset,
            {
                'time_asc': ('slot_time', 'slot_number'),
                'time_desc': ('-slot_time', '-slot_number'),
                'number_asc': ('slot_number',),
                'number_desc': ('-slot_number',),
            },
            ('slot_time',),
        )
    
    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context['master_type'] = 'slot'
        context['master_name'] = 'Slot Master'
        context['required_fields'] = ['slot_number', 'slot_time']
        context['optional_fields'] = ['slot_name', 'is_vamanam_slot', 'is_vasthi_slot', 'is_lepam_restricted', 'is_active']
        context['search'] = self.request.GET.get('search', '')
        context['status_filter'] = self.request.GET.get('status', '')
        context['slot_type_filter'] = self.request.GET.get('slot_type', '')
        context['session_filter'] = self.request.GET.get('session', '')
        
        # Standard slots list (preserve paginated queryset)
        from masters.models import VamanamTimingMaster
        context['regular_slot_list'] = context['slot_list']
        # All Vamanam timings (procedure start time indicators)
        context['vamanam_timings'] = VamanamTimingMaster.objects.all().order_by('display_order', 'timing_time')
        # Next available priority
        max_p = VamanamTimingMaster.objects.aggregate(db_models.Max('display_order'))['display_order__max']
        context['next_vamanam_priority'] = (max_p or 0) + 1
        return context

@method_decorator(login_required, name='dispatch')
@method_decorator(_master_module_access('slot_master_manage'), name='dispatch')
class SlotMasterCreateView(MasterReturnUrlMixin, CreateView):
    model = SlotMaster
    fields = ['slot_name', 'slot_time', 'is_vamanam_slot', 'is_vasthi_slot', 'is_lepam_restricted', 'is_active']
    template_name = 'masters/slot_master_form.html'
    success_url = reverse_lazy('slot_master_manage')

    def get_form(self, form_class=None):
        form = super().get_form(form_class)
        for cb in ('is_active', 'is_vamanam_slot', 'is_vasthi_slot', 'is_lepam_restricted'):
            if cb in form.fields:
                form.fields[cb].widget.attrs['class'] = 'form-check-input'
        return form

    def form_valid(self, form):
        # Auto-generate slot_number
        with transaction.atomic():
            max_val = SlotMaster.objects.aggregate(Max('slot_number'))['slot_number__max']
            next_val = (max_val or 0) + 1
            instance = form.save(commit=False)
            instance.slot_number = next_val
            instance.save()
        _log_master_audit(self.request, 'create', 'SlotMaster', str(instance.pk), f'Created SlotMaster: {instance.slot_number}')
        messages.success(self.request, f'Slot {instance.slot_number} created successfully.')
        return redirect(self.get_success_url())


@method_decorator(login_required, name='dispatch')
@method_decorator(_master_module_access('slot_master_manage'), name='dispatch')
class SlotMasterUpdateView(MasterReturnUrlMixin, UpdateView):
    model = SlotMaster
    fields = ['slot_number', 'slot_name', 'slot_time', 'is_vamanam_slot', 'is_vasthi_slot', 'is_lepam_restricted', 'is_active']
    template_name = 'masters/slot_master_form.html'
    success_url = reverse_lazy('slot_master_manage')
    
    def get_form(self, form_class=None):
        form = super().get_form(form_class)
        if 'slot_number' in form.fields:
            form.fields['slot_number'].disabled = True
        for cb in ('is_active', 'is_vamanam_slot', 'is_vasthi_slot', 'is_lepam_restricted'):
            if cb in form.fields:
                form.fields[cb].widget.attrs['class'] = 'form-check-input'
        return form
    
    def form_valid(self, form):
        _log_master_audit(self.request, 'update', 'SlotMaster', str(self.object.pk), f'Updated SlotMaster: {self.object.slot_number}')
        messages.success(self.request, 'Slot updated successfully.')
        return super().form_valid(form)


@login_required
@_master_module_access('slot_master_manage')
def slot_master_delete(request, pk):
    """Delete a slot - function-based view to handle GET requests properly"""
    slot = get_object_or_404(SlotMaster, pk=pk)
    slot_number = slot.slot_number
    slot.delete()
    _log_master_audit(request, 'delete', 'SlotMaster', str(pk), f'Deleted SlotMaster: {slot_number}')
    messages.success(request, f'Slot {slot_number} deleted successfully.')
    return redirect_back_to_master(request, 'slot_master_manage')


@login_required
@_master_module_access('slot_master_manage')
def slot_master_enable(request, pk):
    """Enable a slot master record."""
    slot = get_object_or_404(SlotMaster, pk=pk)
    slot.is_active = True
    slot.save()
    _log_master_audit(request, 'update', 'SlotMaster', str(pk), f'Enabled SlotMaster: {slot.slot_number}')
    messages.success(request, f'Slot {slot.slot_number} enabled successfully.')
    return redirect_back_to_master(request, 'slot_master_manage')


@login_required
@_master_module_access('slot_master_manage')
def slot_master_disable(request, pk):
    """Disable a slot master record."""
    slot = get_object_or_404(SlotMaster, pk=pk)
    slot.is_active = False
    slot.save()
    _log_master_audit(request, 'update', 'SlotMaster', str(pk), f'Disabled SlotMaster: {slot.slot_number}')
    messages.success(request, f'Slot {slot.slot_number} disabled successfully.')
    return redirect_back_to_master(request, 'slot_master_manage')

@login_required
@_master_module_access('slot_master_manage')
@require_http_methods(["GET", "POST"])
def slot_master_toggle_vamanam(request, pk):
    """Toggle Vamanam slot status for a slot"""
    slot = get_object_or_404(SlotMaster, pk=pk)
    slot.is_vamanam_slot = not slot.is_vamanam_slot
    slot.save(update_fields=['is_vamanam_slot', 'updated_at'])
    status_str = "Vamanam Special Slot" if slot.is_vamanam_slot else "Standard Treatment Slot"
    _log_master_audit(request, 'update', 'SlotMaster', str(pk), f'Changed SlotMaster {slot.slot_number} Vamanam status to: {status_str}')
    if request.headers.get('x-requested-with') == 'XMLHttpRequest' or request.content_type == 'application/json':
        return JsonResponse({'success': True, 'is_vamanam_slot': slot.is_vamanam_slot, 'message': f'Slot {slot.slot_number} is now designated as {status_str}.'})
    messages.success(request, f'Slot {slot.slot_number} is now designated as {status_str}.')
    return redirect_back_to_master(request, 'slot_master_manage')


@login_required
@_master_module_access('slot_master_manage')
@require_http_methods(["GET", "POST"])
def slot_master_toggle_vasthi(request, pk):
    """Toggle Vasthi slot status for a slot"""
    slot = get_object_or_404(SlotMaster, pk=pk)
    slot.is_vasthi_slot = not slot.is_vasthi_slot
    slot.save(update_fields=['is_vasthi_slot', 'updated_at'])
    status_str = "Vasthi Slot" if slot.is_vasthi_slot else "Standard Treatment Slot"
    _log_master_audit(request, 'update', 'SlotMaster', str(pk), f'Changed SlotMaster {slot.slot_number} Vasthi status to: {status_str}')
    if request.headers.get('x-requested-with') == 'XMLHttpRequest' or request.content_type == 'application/json':
        return JsonResponse({'success': True, 'is_vasthi_slot': slot.is_vasthi_slot, 'message': f'Slot {slot.slot_number} is now designated as {status_str}.'})
    messages.success(request, f'Slot {slot.slot_number} is now designated as {status_str}.')
    return redirect_back_to_master(request, 'slot_master_manage')


@login_required
@_master_module_access('slot_master_manage')
@require_http_methods(["GET", "POST"])
def slot_master_toggle_lepam_restricted(request, pk):
    """Toggle Lepam treatment restriction for a slot"""
    slot = get_object_or_404(SlotMaster, pk=pk)
    slot.is_lepam_restricted = not slot.is_lepam_restricted
    slot.save(update_fields=['is_lepam_restricted', 'updated_at'])
    status_str = "Lepam Restricted Slot" if slot.is_lepam_restricted else "Lepam Allowed Slot"
    _log_master_audit(request, 'update', 'SlotMaster', str(pk), f'Changed SlotMaster {slot.slot_number} Lepam restriction status to: {status_str}')
    if request.headers.get('x-requested-with') == 'XMLHttpRequest' or request.content_type == 'application/json':
        return JsonResponse({'success': True, 'is_lepam_restricted': slot.is_lepam_restricted, 'message': f'Slot {slot.slot_number} is now marked as {status_str}.'})
    messages.success(request, f'Slot {slot.slot_number} is now marked as {status_str}.')
    return redirect_back_to_master(request, 'slot_master_manage')


# -----------------------------------
# Vamanam Timing Configuration Views
# -----------------------------------
@login_required
@_master_module_access('slot_master_manage')
@require_http_methods(["POST"])
def vamanam_timing_create(request):
    """
    Create a new Vamanam timing indicator (e.g. 5:00 AM, 5:30 AM, 6:00 AM).
    This timing is NOT added to SlotMaster; it is managed separately for auto-generating
    the procedure start time on the Add Therapy page based on priority.
    """
    import datetime
    from masters.models import VamanamTimingMaster
    timing_name = request.POST.get('timing_name', '').strip()
    timing_time_raw = request.POST.get('timing_time', '').strip()
    display_order_raw = request.POST.get('display_order', '').strip()
    is_active = request.POST.get('is_active') == 'on' or request.POST.get('is_active') == 'true'

    if not timing_time_raw:
        messages.error(request, 'Timing time is required.')
        return redirect('slot_master_manage')

    try:
        # Parse timing_time (e.g. '05:00', '05:30:00')
        time_parts = timing_time_raw.split(':')
        parsed_time = datetime.time(int(time_parts[0]), int(time_parts[1]))

        # Calculate or parse display_order (priority)
        if display_order_raw:
            try:
                display_order = int(display_order_raw)
            except ValueError:
                display_order = 1
        else:
            max_order = VamanamTimingMaster.objects.aggregate(db_models.Max('display_order'))['display_order__max']
            display_order = (max_order or 0) + 1

        if not timing_name:
            timing_name = parsed_time.strftime('%I:%M %p')

        timing = VamanamTimingMaster.objects.create(
            timing_name=timing_name,
            timing_time=parsed_time,
            display_order=display_order,
            is_active=is_active
        )
        _log_master_audit(request, 'create', 'VamanamTimingMaster', str(timing.pk), f'Created VamanamTimingMaster: {timing_name} at {parsed_time} (Priority #{display_order})')
        messages.success(request, f'Vamanam timing "{timing_name}" ({parsed_time.strftime("%I:%M %p")}) created with Priority #{display_order}.')
    except Exception as e:
        messages.error(request, f'Error creating Vamanam timing: {str(e)}')

    return redirect('slot_master_manage')


@login_required
@_master_module_access('slot_master_manage')
@require_http_methods(["POST"])
def vamanam_timing_update(request, pk):
    """Update an existing Vamanam timing indicator."""
    import datetime
    from masters.models import VamanamTimingMaster
    timing = get_object_or_404(VamanamTimingMaster, pk=pk)

    timing_name = request.POST.get('timing_name', '').strip()
    timing_time_raw = request.POST.get('timing_time', '').strip()
    display_order_raw = request.POST.get('display_order', '').strip()
    is_active = request.POST.get('is_active') == 'on' or request.POST.get('is_active') == 'true'

    try:
        if timing_time_raw:
            time_parts = timing_time_raw.split(':')
            timing.timing_time = datetime.time(int(time_parts[0]), int(time_parts[1]))

        if display_order_raw:
            timing.display_order = int(display_order_raw)

        if timing_name:
            timing.timing_name = timing_name
        elif timing.timing_time:
            timing.timing_name = timing.timing_time.strftime('%I:%M %p')

        timing.is_active = is_active
        timing.save()

        _log_master_audit(request, 'update', 'VamanamTimingMaster', str(timing.pk), f'Updated VamanamTimingMaster: {timing.timing_name} (Priority #{timing.display_order})')
        messages.success(request, f'Vamanam timing "{timing.timing_name}" updated successfully.')
    except Exception as e:
        messages.error(request, f'Error updating Vamanam timing: {str(e)}')

    return redirect('slot_master_manage')


@login_required
@_master_module_access('slot_master_manage')
@require_http_methods(["GET", "POST"])
def vamanam_timing_reorder(request, pk):
    """
    Reorder Vamanam timing priorities.
    Supports ?dir=up (increase priority / lower order number)
    or ?dir=down (decrease priority / higher order number),
    or direct priority assignment via POST 'new_order'.
    """
    from masters.models import VamanamTimingMaster
    timing = get_object_or_404(VamanamTimingMaster, pk=pk)
    direction = request.GET.get('dir') or request.POST.get('dir')
    new_order = request.POST.get('new_order')

    try:
        with transaction.atomic():
            if new_order:
                timing.display_order = int(new_order)
                timing.save(update_fields=['display_order', 'updated_at'])
                messages.success(request, f'Updated priority for "{timing.timing_name}" to #{timing.display_order}.')
            elif direction == 'up':
                # Find item immediately above (highest order strictly less than current order)
                neighbor = VamanamTimingMaster.objects.filter(
                    display_order__lt=timing.display_order
                ).order_by('-display_order').first()

                if neighbor:
                    curr_order = timing.display_order
                    neigh_order = neighbor.display_order
                    # Swap
                    neighbor.display_order = curr_order
                    timing.display_order = neigh_order
                    neighbor.save(update_fields=['display_order', 'updated_at'])
                    timing.save(update_fields=['display_order', 'updated_at'])
                    messages.success(request, f'Moved "{timing.timing_name}" up to Priority #{timing.display_order}.')
                else:
                    messages.info(request, f'"{timing.timing_name}" is already at highest priority.')
            elif direction == 'down':
                # Find item immediately below (lowest order strictly greater than current order)
                neighbor = VamanamTimingMaster.objects.filter(
                    display_order__gt=timing.display_order
                ).order_by('display_order').first()

                if neighbor:
                    curr_order = timing.display_order
                    neigh_order = neighbor.display_order
                    # Swap
                    neighbor.display_order = curr_order
                    timing.display_order = neigh_order
                    neighbor.save(update_fields=['display_order', 'updated_at'])
                    timing.save(update_fields=['display_order', 'updated_at'])
                    messages.success(request, f'Moved "{timing.timing_name}" down to Priority #{timing.display_order}.')
                else:
                    messages.info(request, f'"{timing.timing_name}" is already at lowest priority.')

        _log_master_audit(request, 'update', 'VamanamTimingMaster', str(timing.pk), f'Reordered VamanamTimingMaster: {timing.timing_name} now at Priority #{timing.display_order}')
    except Exception as e:
        messages.error(request, f'Error reordering timing: {str(e)}')

    return redirect('slot_master_manage')


@login_required
@_master_module_access('slot_master_manage')
@require_http_methods(["GET", "POST"])
def vamanam_timing_toggle(request, pk):
    """Toggle active/inactive status of a Vamanam timing indicator."""
    from masters.models import VamanamTimingMaster
    timing = get_object_or_404(VamanamTimingMaster, pk=pk)
    timing.is_active = not timing.is_active
    timing.save(update_fields=['is_active', 'updated_at'])
    status_str = "Active" if timing.is_active else "Inactive"
    _log_master_audit(request, 'update', 'VamanamTimingMaster', str(pk), f'Toggled VamanamTimingMaster {timing.timing_name} status to: {status_str}')
    messages.success(request, f'Vamanam timing "{timing.timing_name}" is now {status_str}.')
    return redirect('slot_master_manage')


@login_required
@_master_module_access('slot_master_manage')
@require_http_methods(["GET", "POST"])
def vamanam_timing_delete(request, pk):
    """Delete a Vamanam timing indicator."""
    from masters.models import VamanamTimingMaster
    timing = get_object_or_404(VamanamTimingMaster, pk=pk)
    name = timing.timing_name
    time_str = timing.timing_time.strftime("%I:%M %p") if timing.timing_time else ""
    timing.delete()
    _log_master_audit(request, 'delete', 'VamanamTimingMaster', str(pk), f'Deleted VamanamTimingMaster: {name}')
    messages.success(request, f'Vamanam timing "{name}" ({time_str}) deleted successfully.')
    return redirect('slot_master_manage')

# -----------------------
# Shift Master CRUD Views
# -----------------------
def _shift_eligible_slots_qs():
    """
    Return active standard SlotMaster records eligible for Shift Master.
    Excludes legacy/dedicated Vamanam slots (< 06:30 AM such as 05:00/05:30,
    explicitly named Vamanam slots, and any non-06:30 slot flagged is_vamanam_slot=True),
    while keeping standard treatment slots (06:30 AM onwards).
    """
    from datetime import time as dt_time
    return (
        SlotMaster.objects.filter(
            is_active=True,
            slot_time__gte=dt_time(6, 30),
        )
        .exclude(slot_name__icontains='vamanam')
        .exclude(is_vamanam_slot=True, slot_time__gt=dt_time(6, 30))
        .order_by('slot_time', 'slot_number')
    )


def _on_call_eligible_slots_qs():
    """Return active standard slots eligible for on-call therapist slot-wise scheduling."""
    return _shift_eligible_slots_qs().order_by('slot_number')


@method_decorator(login_required, name='dispatch')
@method_decorator(_master_module_access('shift_master_manage'), name='dispatch')
class ShiftMasterManagementView(MasterListQueryMixin, ListView):
    model = ShiftMaster
    template_name = 'masters/shift_master_manage.html'
    context_object_name = 'shift_list'
    paginate_by = 20

    def get_queryset(self):
        queryset = ShiftMaster.objects.all()

        # Search filter
        search = self.request.GET.get('search', '').strip()
        if search:
            queryset = queryset.filter(shift_name__icontains=search)

        # Status filter
        status = self.request.GET.get('status', '')
        if status == 'active':
            queryset = queryset.filter(is_active=True)
        elif status == 'inactive':
            queryset = queryset.filter(is_active=False)

        # Slot filter (shifts containing a specific slot)
        slot_id = self.request.GET.get('slot', '').strip()
        if slot_id.isdigit():
            queryset = queryset.filter(
                Exists(
                    ShiftSlotMapping.objects.filter(
                        shift=OuterRef('pk'),
                        slot_id=int(slot_id),
                        is_active=True,
                    )
                )
            )

        # Has slots filter
        has_slots = self.request.GET.get('has_slots', '').strip().lower()
        if has_slots in ('yes', 'no'):
            eligible_slot_pks = _shift_eligible_slots_qs().values('pk')
            mapped = Exists(
                ShiftSlotMapping.objects.filter(
                    shift=OuterRef('pk'),
                    is_active=True,
                    slot_id__in=eligible_slot_pks,
                )
            )
            queryset = queryset.annotate(_has_slots=mapped).filter(_has_slots=(has_slots == 'yes'))

        return self.apply_sort(
            queryset,
            {
                'name_asc': ('shift_name',),
                'name_desc': ('-shift_name',),
                'newest': ('-created_at', 'shift_name'),
                'oldest': ('created_at', 'shift_name'),
            },
            ('shift_name',),
        )

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context['master_type'] = 'shift_master'
        context['master_name'] = 'Shift Master'
        context['search'] = self.request.GET.get('search', '')
        context['status_filter'] = self.request.GET.get('status', '')
        context['slot_filter'] = self.request.GET.get('slot', '')
        context['has_slots_filter'] = self.request.GET.get('has_slots', '')
        eligible_slots = list(_shift_eligible_slots_qs())
        eligible_slot_ids = {sl.pk for sl in eligible_slots}
        context['all_slots'] = eligible_slots

        # Template-safety: avoid calling queryset methods with args inside templates.
        # Compute active slot counts once per row for display (excluding Vamanam slots).
        shift_objs = list(context.get('shift_list', []))
        for s in shift_objs:
            try:
                s.active_slot_count = s.shift_slots.filter(
                    is_active=True,
                    slot_id__in=eligible_slot_ids,
                ).count()
            except Exception:
                s.active_slot_count = 0
        context['shift_list'] = shift_objs
        return context


@method_decorator(login_required, name='dispatch')
@method_decorator(_master_module_access('shift_master_manage'), name='dispatch')
class ShiftMasterCreateView(MasterReturnUrlMixin, CreateView):
    model = ShiftMaster
    fields = ['shift_name', 'is_active']
    template_name = 'masters/shift_master_form.html'
    success_url = reverse_lazy('shift_master_manage')

    def form_valid(self, form):
        response = super().form_valid(form)
        _log_master_audit(self.request, 'create', 'ShiftMaster', str(self.object.pk), f'Created ShiftMaster: {self.object.shift_name}')
        messages.success(self.request, f'Shift "{self.object.shift_name}" created successfully.')
        return response


@method_decorator(login_required, name='dispatch')
@method_decorator(_master_module_access('shift_master_manage'), name='dispatch')
class ShiftMasterUpdateView(MasterReturnUrlMixin, UpdateView):
    model = ShiftMaster
    fields = ['shift_name', 'is_active']
    template_name = 'masters/shift_master_form.html'
    success_url = reverse_lazy('shift_master_manage')

    def form_valid(self, form):
        _log_master_audit(self.request, 'update', 'ShiftMaster', str(self.object.pk), f'Updated ShiftMaster: {self.object.shift_name}')
        messages.success(self.request, f'Shift "{self.object.shift_name}" updated successfully.')
        return super().form_valid(form)


@login_required
@_master_module_access('shift_master_manage')
def shift_master_delete(request, pk):
    """Delete a shift master record."""
    shift = get_object_or_404(ShiftMaster, pk=pk)
    shift_name = shift.shift_name
    shift.delete()
    _log_master_audit(request, 'delete', 'ShiftMaster', str(pk), f'Deleted ShiftMaster: {shift_name}')
    messages.success(request, f'Shift "{shift_name}" deleted successfully.')
    return redirect_back_to_master(request, 'shift_master_manage')


@login_required
@_master_module_access('shift_master_manage')
def shift_master_enable(request, pk):
    """Enable a shift master record."""
    shift = get_object_or_404(ShiftMaster, pk=pk)
    shift.is_active = True
    shift.save()
    _log_master_audit(request, 'update', 'ShiftMaster', str(pk), f'Enabled ShiftMaster: {shift.shift_name}')
    messages.success(request, f'Shift "{shift.shift_name}" enabled successfully.')
    return redirect_back_to_master(request, 'shift_master_manage')


@login_required
@_master_module_access('shift_master_manage')
def shift_master_disable(request, pk):
    """Disable a shift master record."""
    shift = get_object_or_404(ShiftMaster, pk=pk)
    shift.is_active = False
    shift.save()
    _log_master_audit(request, 'update', 'ShiftMaster', str(pk), f'Disabled ShiftMaster: {shift.shift_name}')
    messages.success(request, f'Shift "{shift.shift_name}" disabled successfully.')
    return redirect_back_to_master(request, 'shift_master_manage')


@login_required
@_master_module_access('shift_master_manage')
def shift_assign_slots(request, pk):
    """
    Assign SlotMaster records to a ShiftMaster.
    Saves to ShiftSlotMapping, supporting overlap (same slot can be mapped to multiple shifts).
    """
    shift = get_object_or_404(ShiftMaster, pk=pk)
    next_url = get_safe_master_return_url(request, fallback_url_name=None, allow_referer=True)
    return_url = next_url or reverse('shift_master_manage')

    if request.method == "POST":
        selected_ids_raw = request.POST.getlist("slot_ids")  # list of SlotMaster PKs (strings)
        selected_ids = set()
        for v in selected_ids_raw:
            try:
                selected_ids.add(int(v))
            except (TypeError, ValueError):
                continue

        active_slots_qs = _shift_eligible_slots_qs().values_list("pk", flat=True)
        active_slot_ids = set(active_slots_qs)
        # Only allow selections from active non-Vamanam slots (fail-safe)
        selected_ids = selected_ids.intersection(active_slot_ids)

        existing_qs = ShiftSlotMapping.objects.filter(shift=shift)
        existing_ids = set(existing_qs.values_list("slot_id", flat=True))

        # Enable selected mappings
        if selected_ids:
            existing_qs.filter(slot_id__in=selected_ids).update(is_active=True)

        # Disable non-selected mappings
        if existing_ids:
            existing_qs.exclude(slot_id__in=selected_ids).update(is_active=False)

        # Create missing mappings
        to_create = list(selected_ids - existing_ids)
        if to_create:
            ShiftSlotMapping.objects.bulk_create(
                [ShiftSlotMapping(shift=shift, slot_id=sid, is_active=True) for sid in to_create]
            )

        _log_master_audit(
            request,
            "update",
            "ShiftMaster",
            str(shift.pk),
            f"Assigned {len(selected_ids)} slot(s) for ShiftMaster {shift.shift_name}",
            additional_data={"selected_slot_ids": sorted(selected_ids)},
        )
        messages.success(request, f"Slots updated for shift \"{shift.shift_name}\".")
        if next_url:
            return redirect(next_url)
        return redirect("shift_assign_slots", pk=shift.pk)

    # GET: render assignment UI (standard active slots only; exclude Vamanam slots)
    slot_list = _shift_eligible_slots_qs()
    mapped_slot_ids = set(
        ShiftSlotMapping.objects.filter(
            shift=shift,
            is_active=True,
            slot_id__in=slot_list.values("pk"),
        ).values_list("slot_id", flat=True)
    )

    return render(
        request,
        "masters/shift_assign_slots.html",
        {
            "shift": shift,
            "slot_list": slot_list,
            "mapped_slot_ids": mapped_slot_ids,
            "next_url": next_url,
            "return_url": return_url,
        },
    )

# Ingredient Master CRUD Views
@method_decorator(login_required, name='dispatch')
@method_decorator(_master_module_access('ingredient_master_manage'), name='dispatch')
class IngredientMasterManagementView(MasterListQueryMixin, ListView):
    model = IngredientMaster
    template_name = 'masters/ingredient_master_manage.html'
    context_object_name = 'ingredient_list'
    paginate_by = 20

    def get_queryset(self):
        queryset = IngredientMaster.objects.all()
        
        # Search filter
        search = self.request.GET.get('search', '')
        if search:
            queryset = queryset.filter(
                db_models.Q(ingredient_code__icontains=search) |
                db_models.Q(ingredient_name__icontains=search) |
                db_models.Q(description__icontains=search)
            )
        
        # Status filter
        status = self.request.GET.get('status', '')
        if status == 'active':
            queryset = queryset.filter(is_active=True)
        elif status == 'inactive':
            queryset = queryset.filter(is_active=False)

        # Description filter
        has_desc = self.request.GET.get('has_description', '').strip().lower()
        if has_desc == 'yes':
            queryset = queryset.exclude(description__isnull=True).exclude(description__exact='')
        elif has_desc == 'no':
            queryset = queryset.filter(db_models.Q(description__isnull=True) | db_models.Q(description__exact=''))

        return self.apply_sort(
            queryset,
            {
                'name_asc': ('ingredient_name',),
                'name_desc': ('-ingredient_name',),
                'code_asc': ('ingredient_code',),
                'newest': ('-created_at',),
            },
            ('ingredient_name',),
        )
    
    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context['master_type'] = 'ingredient'
        context['master_name'] = 'Ingredient Master'
        context['required_fields'] = ['ingredient_name']
        context['optional_fields'] = ['description', 'is_active']
        context['search'] = self.request.GET.get('search', '')
        context['status_filter'] = self.request.GET.get('status', '')
        context['has_description_filter'] = self.request.GET.get('has_description', '')
        return context

@method_decorator(login_required, name='dispatch')
@method_decorator(_master_module_access('ingredient_master_manage'), name='dispatch')
class IngredientMasterCreateView(MasterReturnUrlMixin, CreateView):
    model = IngredientMaster
    fields = ['ingredient_name', 'description', 'is_active']
    template_name = 'masters/ingredient_master_form.html'
    success_url = reverse_lazy('ingredient_master_manage')
    
    def form_valid(self, form):
        # Auto-generate unique ingredient code by incrementing from highest existing code
        # Get all existing ingredient codes that start with ING
        existing_codes = IngredientMaster.objects.filter(
            ingredient_code__startswith='ING'
        ).values_list('ingredient_code', flat=True)
        
        # Extract numbers from existing codes and find the highest
        max_number = 0
        for code in existing_codes:
            try:
                # Extract number part after 'ING'
                number_part = int(code.replace('ING', ''))
                if number_part > max_number:
                    max_number = number_part
            except (ValueError, AttributeError):
                continue
        
        # Increment by 1
        next_number = max_number + 1
        
        # Ensure it doesn't exceed 999
        if next_number > 999:
            raise ValueError("Maximum ingredient code limit reached (ING999)")
        
        # Generate new code
        ingredient_code = f"ING{next_number:03d}"
        
        # Set the auto-generated code
        instance = form.save(commit=False)
        instance.ingredient_code = ingredient_code
        instance.save()
        _log_master_audit(self.request, 'create', 'IngredientMaster', str(instance.pk), f'Created IngredientMaster: {instance.ingredient_name} ({ingredient_code})')
        messages.success(self.request, f'Ingredient "{instance.ingredient_name}" ({ingredient_code}) created successfully.')
        return redirect(self.get_success_url())

@method_decorator(login_required, name='dispatch')
@method_decorator(_master_module_access('ingredient_master_manage'), name='dispatch')
class IngredientMasterUpdateView(MasterReturnUrlMixin, UpdateView):
    model = IngredientMaster
    fields = ['ingredient_name', 'description', 'is_active']
    template_name = 'masters/ingredient_master_form.html'
    success_url = reverse_lazy('ingredient_master_manage')
    
    def form_valid(self, form):
        # Preserve the existing ingredient_code (it's auto-generated and shouldn't be changed)
        instance = form.save(commit=False)
        if not instance.ingredient_code:
            # If somehow code is missing, generate one (shouldn't happen)
            existing_codes = IngredientMaster.objects.filter(
                ingredient_code__startswith='ING'
            ).values_list('ingredient_code', flat=True)
            max_number = 0
            for code in existing_codes:
                try:
                    number_part = int(code.replace('ING', ''))
                    if number_part > max_number:
                        max_number = number_part
                except (ValueError, AttributeError):
                    continue
            instance.ingredient_code = f"ING{max_number + 1:03d}"
        instance.save()
        _log_master_audit(self.request, 'update', 'IngredientMaster', str(self.object.pk), f'Updated IngredientMaster: {instance.ingredient_name}')
        messages.success(self.request, f'Ingredient "{instance.ingredient_name}" updated successfully.')
        return redirect(self.get_success_url())

@login_required
@_master_module_access('ingredient_master_manage')
def ingredient_master_delete(request, pk):
    """Delete an ingredient - function-based view to handle GET requests properly"""
    ingredient = get_object_or_404(IngredientMaster, pk=pk)
    ingredient_name = ingredient.ingredient_name
    ingredient.delete()
    _log_master_audit(request, 'delete', 'IngredientMaster', str(pk), f'Deleted IngredientMaster: {ingredient_name}')
    messages.success(request, f'Ingredient {ingredient_name} deleted successfully.')
    return redirect_back_to_master(request, 'ingredient_master_manage')

@login_required
@_master_module_access('ingredient_master_manage')
def ingredient_master_enable(request, pk):
    """Enable an ingredient"""
    ingredient = get_object_or_404(IngredientMaster, pk=pk)
    ingredient.is_active = True
    ingredient.save()
    _log_master_audit(request, 'update', 'IngredientMaster', str(pk), f'Enabled IngredientMaster: {ingredient.ingredient_name}')
    messages.success(request, f'Ingredient {ingredient.ingredient_name} enabled successfully.')
    return redirect_back_to_master(request, 'ingredient_master_manage')

@login_required
@_master_module_access('ingredient_master_manage')
def ingredient_master_disable(request, pk):
    """Disable an ingredient"""
    ingredient = get_object_or_404(IngredientMaster, pk=pk)
    ingredient.is_active = False
    ingredient.save()
    _log_master_audit(request, 'update', 'IngredientMaster', str(pk), f'Disabled IngredientMaster: {ingredient.ingredient_name}')
    messages.success(request, f'Ingredient {ingredient.ingredient_name} disabled successfully.')
    return redirect_back_to_master(request, 'ingredient_master_manage')

# Treatment Room Master CRUD Views
@method_decorator(login_required, name='dispatch')
@method_decorator(_master_module_access('treatment_room_master_manage'), name='dispatch')
class TreatmentRoomManagementView(MasterListQueryMixin, ListView):
    model = TreatmentRoom
    template_name = 'masters/treatment_room_master_manage.html'
    context_object_name = 'treatment_room_list'
    paginate_by = 20

    def get_queryset(self):
        queryset = TreatmentRoom.objects.select_related('room_name', 'floor_master').all()

        search = self.request.GET.get('search', '')
        if search:
            queryset = queryset.filter(
                db_models.Q(room_no__icontains=search) |
                db_models.Q(tr_code__icontains=search) |
                db_models.Q(room_name__name__icontains=search) |
                db_models.Q(floor_master__name__icontains=search) |
                db_models.Q(floor__icontains=search) |
                db_models.Q(description__icontains=search)
            )

        status = self.request.GET.get('status', '')
        if status == 'active':
            queryset = queryset.filter(is_active=True)
        elif status == 'inactive':
            queryset = queryset.filter(is_active=False)

        steam = self.request.GET.get('steam', '')
        if steam == 'yes':
            queryset = queryset.filter(is_steam_room=True)
        elif steam == 'no':
            queryset = queryset.filter(is_steam_room=False)

        vamanam = self.request.GET.get('vamanam', '')
        if vamanam == 'yes':
            queryset = queryset.filter(is_vamanam_room=True)
        elif vamanam == 'no':
            queryset = queryset.filter(is_vamanam_room=False)

        vamanam_type = self.request.GET.get('vamanam_type', '').strip().lower()
        if vamanam_type in ('primary', 'secondary'):
            queryset = queryset.filter(is_vamanam_room=True, vamanam_room_type=vamanam_type)

        wheelchair = self.request.GET.get('wheelchair', '')
        if wheelchair == 'yes':
            queryset = queryset.filter(is_wheelchair_accessible=True)
        elif wheelchair == 'no':
            queryset = queryset.filter(is_wheelchair_accessible=False)

        floor_id = self.request.GET.get('floor', '').strip()
        if floor_id == 'none':
            queryset = queryset.filter(floor_master__isnull=True)
        elif floor_id.isdigit():
            queryset = queryset.filter(floor_master_id=int(floor_id))

        room_name_id = self.request.GET.get('room_name', '').strip()
        if room_name_id == 'none':
            queryset = queryset.filter(room_name__isnull=True)
        elif room_name_id.isdigit():
            queryset = queryset.filter(room_name_id=int(room_name_id))

        return self.apply_sort(
            queryset,
            {
                'room_asc': ('room_no',),
                'room_desc': ('-room_no',),
                'code_asc': ('tr_code', 'room_no'),
                'floor_asc': ('floor_master__name', 'room_no'),
                'newest': ('-created_at', 'room_no'),
            },
            ('room_no',),
        )

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context['search'] = self.request.GET.get('search', '')
        context['status_filter'] = self.request.GET.get('status', '')
        context['steam_filter'] = self.request.GET.get('steam', '')
        context['vamanam_filter'] = self.request.GET.get('vamanam', '')
        context['vamanam_type_filter'] = self.request.GET.get('vamanam_type', '')
        context['wheelchair_filter'] = self.request.GET.get('wheelchair', '')
        context['floor_filter'] = self.request.GET.get('floor', '')
        context['room_name_filter'] = self.request.GET.get('room_name', '')
        context['floors'] = Floor.objects.filter(is_active=True).order_by('name')
        context['room_names'] = RoomName.objects.filter(is_active=True).order_by('name')
        context['master_type'] = 'treatmentroom'
        context['master_name'] = 'Treatment Room Master'
        return context


class TreatmentRoomForm(forms.ModelForm):
    class Meta:
        model = TreatmentRoom
        fields = ['room_no', 'room_name', 'floor_master', 'description', 'is_steam_room', 'is_vamanam_room', 'vamanam_room_type', 'is_wheelchair_accessible', 'is_active']
        widgets = {
            'room_no': forms.TextInput(attrs={'class': 'form-control', 'placeholder': 'e.g., TR-1, RM-101'}),
            'room_name': forms.Select(attrs={'class': 'form-select'}),
            'floor_master': forms.Select(attrs={'class': 'form-select'}),
            'description': forms.Textarea(attrs={'class': 'form-control', 'rows': 3}),
            'is_steam_room': forms.CheckboxInput(attrs={'class': 'form-check-input'}),
            'is_vamanam_room': forms.CheckboxInput(attrs={'class': 'form-check-input'}),
            'vamanam_room_type': forms.Select(attrs={'class': 'form-select'}),
            'is_wheelchair_accessible': forms.CheckboxInput(attrs={'class': 'form-check-input'}),
            'is_active': forms.CheckboxInput(attrs={'class': 'form-check-input'}),
        }
        labels = {
            'room_no': 'Room Number',
            'room_name': 'Room Name',
            'floor_master': 'Floor',
            'is_steam_room': 'Steam Therapy Room',
            'is_vamanam_room': 'Vamanam Treatment Room',
            'vamanam_room_type': 'Vamanam Classification (Primary / Secondary)',
            'is_wheelchair_accessible': 'Wheelchair Accessible Room',
            'is_active': 'Active',
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields['room_name'].queryset = RoomName.objects.filter(is_active=True)
        self.fields['floor_master'].queryset = Floor.objects.filter(is_active=True)
        self.fields['room_no'].required = True
        self.fields['room_name'].required = False
        self.fields['floor_master'].required = False
        self.fields['vamanam_room_type'].required = False


@method_decorator(login_required, name='dispatch')
@method_decorator(_master_module_access('treatment_room_master_manage'), name='dispatch')
class TreatmentRoomCreateView(MasterReturnUrlMixin, CreateView):
    model = TreatmentRoom
    form_class = TreatmentRoomForm
    template_name = 'masters/treatment_room_master_form.html'
    success_url = reverse_lazy('treatment_room_master_manage')

    def form_valid(self, form):
        instance = form.save(commit=False)
        instance.save()
        _log_master_audit(self.request, 'create', 'TreatmentRoom', str(instance.pk), f'Created TreatmentRoom: {instance.room_no}')
        messages.success(self.request, f'Treatment room {instance.room_no} created successfully.')
        return redirect(self.get_success_url())


@method_decorator(login_required, name='dispatch')
@method_decorator(_master_module_access('treatment_room_master_manage'), name='dispatch')
class TreatmentRoomUpdateView(MasterReturnUrlMixin, UpdateView):
    model = TreatmentRoom
    form_class = TreatmentRoomForm
    template_name = 'masters/treatment_room_master_form.html'
    success_url = reverse_lazy('treatment_room_master_manage')

    def get_form(self, form_class=None):
        form = super().get_form(form_class)
        form.fields['room_no'].disabled = True
        return form

    def form_valid(self, form):
        _log_master_audit(self.request, 'update', 'TreatmentRoom', str(self.object.pk), f'Updated TreatmentRoom: {self.object.room_no}')
        messages.success(self.request, 'Treatment room updated successfully.')
        return super().form_valid(form)

@login_required
@_master_module_access('treatment_room_master_manage')
def treatment_room_master_delete(request, pk):
    """Delete a treatment room - function-based view to handle GET requests properly"""
    room = get_object_or_404(TreatmentRoom, pk=pk)
    room_no = room.room_no
    room.delete()
    _log_master_audit(request, 'delete', 'TreatmentRoom', str(pk), f'Deleted TreatmentRoom: {room_no}')
    messages.success(request, f'Treatment room {room_no} deleted successfully.')
    return redirect_back_to_master(request, 'treatment_room_master_manage')

@login_required
@_master_module_access('treatment_room_master_manage')
def treatment_room_master_enable(request, pk):
    """Enable a treatment room"""
    room = get_object_or_404(TreatmentRoom, pk=pk)
    room.is_active = True
    room.save()
    _log_master_audit(request, 'update', 'TreatmentRoom', str(pk), f'Enabled TreatmentRoom: {room.room_no}')
    messages.success(request, f'Treatment room {room.room_no} enabled successfully.')
    return redirect_back_to_master(request, 'treatment_room_master_manage')

@login_required
@_master_module_access('treatment_room_master_manage')
def treatment_room_master_disable(request, pk):
    """Disable a treatment room"""
    room = get_object_or_404(TreatmentRoom, pk=pk)
    room.is_active = False
    room.save()
    _log_master_audit(request, 'update', 'TreatmentRoom', str(pk), f'Disabled TreatmentRoom: {room.room_no}')
    messages.success(request, f'Treatment room {room.room_no} disabled successfully.')
    return redirect_back_to_master(request, 'treatment_room_master_manage')

@login_required
@_master_module_access('treatment_room_master_manage')
@require_http_methods(["GET", "POST"])
def treatment_room_master_toggle_steam(request, pk):
    """Toggle steam therapy room status for a treatment room"""
    room = get_object_or_404(TreatmentRoom, pk=pk)
    room.is_steam_room = not room.is_steam_room
    room.save(update_fields=['is_steam_room', 'updated_at'])
    status_str = "Steam Therapy Room" if room.is_steam_room else "Regular Treatment Room"
    _log_master_audit(request, 'update', 'TreatmentRoom', str(pk), f'Changed TreatmentRoom {room.room_no} steam room status to: {status_str}')
    if request.headers.get('x-requested-with') == 'XMLHttpRequest' or request.content_type == 'application/json':
        return JsonResponse({'success': True, 'is_steam_room': room.is_steam_room, 'message': f'Room {room.room_no} is now designated as {status_str}.'})
    messages.success(request, f'Treatment room {room.room_no} is now designated as {status_str}.')
    return redirect_back_to_master(request, 'treatment_room_master_manage')

@login_required
@_master_module_access('treatment_room_master_manage')
@require_http_methods(["GET", "POST"])
def treatment_room_master_toggle_vamanam(request, pk):
    """Toggle Vamanam room status for a treatment room"""
    room = get_object_or_404(TreatmentRoom, pk=pk)
    room.is_vamanam_room = not room.is_vamanam_room
    room.save(update_fields=['is_vamanam_room', 'updated_at'])
    status_str = "Vamanam Treatment Room" if room.is_vamanam_room else "Regular Treatment Room"
    _log_master_audit(request, 'update', 'TreatmentRoom', str(pk), f'Changed TreatmentRoom {room.room_no} Vamanam room status to: {status_str}')
    if request.headers.get('x-requested-with') == 'XMLHttpRequest' or request.content_type == 'application/json':
        return JsonResponse({'success': True, 'is_vamanam_room': room.is_vamanam_room, 'message': f'Room {room.room_no} is now designated as {status_str}.'})
    messages.success(request, f'Treatment room {room.room_no} is now designated as {status_str}.')
    return redirect_back_to_master(request, 'treatment_room_master_manage')


@login_required
@_master_module_access('treatment_room_master_manage')
@require_http_methods(["GET", "POST"])
def treatment_room_master_toggle_wheelchair(request, pk):
    """Toggle wheelchair accessible status for a treatment room"""
    room = get_object_or_404(TreatmentRoom, pk=pk)
    room.is_wheelchair_accessible = not room.is_wheelchair_accessible
    room.save(update_fields=['is_wheelchair_accessible', 'updated_at'])
    status_str = "Wheelchair Accessible" if room.is_wheelchair_accessible else "Standard Treatment Room"
    _log_master_audit(request, 'update', 'TreatmentRoom', str(pk), f'Changed TreatmentRoom {room.room_no} wheelchair accessibility status to: {status_str}')
    if request.headers.get('x-requested-with') == 'XMLHttpRequest' or request.content_type == 'application/json':
        return JsonResponse({'success': True, 'is_wheelchair_accessible': room.is_wheelchair_accessible, 'message': f'Room {room.room_no} is now designated as {status_str}.'})
    messages.success(request, f'Treatment room {room.room_no} is now designated as {status_str}.')
    return redirect_back_to_master(request, 'treatment_room_master_manage')


# Therapist Master CRUD Views
@method_decorator(login_required, name='dispatch')
@method_decorator(_master_module_access('therapist_master_manage'), name='dispatch')
class TherapistMasterManagementView(MasterListQueryMixin, ListView):
    model = TherapistMaster
    template_name = 'masters/therapist_master_manage.html'
    context_object_name = 'therapist_list'
    paginate_by = 20

    def get_queryset(self):
        from masters.models import sync_expired_on_call_therapists
        sync_expired_on_call_therapists()
        # Get status filter FIRST
        status = self.request.GET.get('status', '').strip().lower()
        import datetime
        today = datetime.date.today()
        
        # Start with base queryset and apply status filter immediately
        if status == 'active':
            queryset = TherapistMaster.objects.filter(is_active=True)
        elif status == 'inactive':
            queryset = TherapistMaster.objects.filter(is_active=False)
        elif status == 'helping':
            queryset = TherapistMaster.objects.filter(is_helping_therapist=True)
        elif status == 'primary':
            queryset = TherapistMaster.objects.filter(is_helping_therapist=False)
        elif status == 'deputed':
            queryset = TherapistMaster.objects.filter(
                deputations__status='approved',
                deputations__start_date__lte=today,
                deputations__end_date__gte=today
            ).distinct()
        elif status == 'deputed_pending':
            queryset = TherapistMaster.objects.filter(deputations__status='pending').distinct()
        elif status == 'on_call':
            queryset = TherapistMaster.objects.filter(is_on_call=True)
        elif status in ['on_call_on', 'on_call_active']:
            queryset = TherapistMaster.objects.filter(is_on_call=True, on_call_status=True)
        elif status in ['on_call_off', 'on_call_inactive']:
            queryset = TherapistMaster.objects.filter(is_on_call=True, on_call_status=False)
        elif status == 'regular':
            queryset = TherapistMaster.objects.filter(is_on_call=False)
        else:
            # No status filter - show all
            queryset = TherapistMaster.objects.all()
        
        # Apply prefetch_related after filtering
        queryset = queryset.prefetch_related('leaves', 'therapist_grade', 'deputations', 'deputations__assigned_doctor', 'on_call_slots')
        
        # Search filter
        search = self.request.GET.get('search', '').strip()
        if search:
            queryset = queryset.filter(
                db_models.Q(therapist_code__icontains=search) |
                db_models.Q(therapist_name__icontains=search) |
                db_models.Q(employee_code__icontains=search)
            )
        
        # Grade filter
        grade = self.request.GET.get('grade', '').strip()
        if grade.isdigit():
            queryset = queryset.filter(therapist_grade__id=int(grade))
        
        # Gender filter
        gender = self.request.GET.get('gender', '').strip()
        if gender:
            queryset = queryset.filter(therapist_gender__iexact=gender)

        # Bathing therapist filter
        bathing = self.request.GET.get('bathing', '').strip().lower()
        if bathing == 'yes':
            queryset = queryset.filter(is_bathing_therapist=True)
        elif bathing == 'no':
            queryset = queryset.filter(is_bathing_therapist=False)

        # Assigned shift filter
        shift_id = self.request.GET.get('shift', '').strip()
        if shift_id == 'unassigned':
            queryset = queryset.filter(
                ~Exists(
                    TherapistShiftMapping.objects.filter(
                        therapist=OuterRef('pk'), is_active=True
                    )
                )
            )
        elif shift_id.isdigit():
            queryset = queryset.filter(
                Exists(
                    TherapistShiftMapping.objects.filter(
                        therapist=OuterRef('pk'),
                        shift_id=int(shift_id),
                        is_active=True,
                    )
                )
            )

        # Weekly off day filter (0=Mon .. 6=Sun, or 'none')
        leave_day = self.request.GET.get('leave_day', '').strip()
        if leave_day == 'none':
            queryset = queryset.filter(
                ~Exists(
                    TherapistLeaveMaster.objects.filter(
                        therapist=OuterRef('pk'), is_active=True
                    )
                )
            )
        elif leave_day.isdigit() and 0 <= int(leave_day) <= 6:
            queryset = queryset.filter(
                Exists(
                    TherapistLeaveMaster.objects.filter(
                        therapist=OuterRef('pk'),
                        leave_day=int(leave_day),
                        is_active=True,
                    )
                )
            )

        return self.apply_sort(
            queryset.prefetch_related('on_call_slots'),
            {
                'name_asc': ('therapist_name',),
                'name_desc': ('-therapist_name',),
                'code_asc': ('therapist_code',),
                'grade_asc': ('therapist_grade__display_order', 'therapist_name'),
                'newest': ('-created_at',),
            },
            ('therapist_name',),
        )
    
    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        from authentication.models import CustomUser
        import datetime
        context['grades'] = TherapistGrade.objects.filter(is_active=True).order_by('display_order', 'name')
        context['shifts'] = ShiftMaster.objects.filter(is_active=True).order_by('shift_name')
        context['leave_day_choices'] = TherapistLeaveMaster.WEEK_DAYS
        context['doctors'] = CustomUser.objects.filter(role='doctor', is_active=True).order_by('first_name', 'username')
        context['search'] = self.request.GET.get('search', '')
        context['status_filter'] = self.request.GET.get('status', '')
        context['grade_filter'] = self.request.GET.get('grade', '')
        context['gender_filter'] = self.request.GET.get('gender', '')
        context['bathing_filter'] = self.request.GET.get('bathing', '')
        context['shift_filter'] = self.request.GET.get('shift', '')
        context['leave_day_filter'] = self.request.GET.get('leave_day', '')
        context['pending_deputations_count'] = TherapistDeputation.objects.filter(status='pending').count()
        context['can_request_deputation'] = can_request_deputation(self.request.user)
        context['can_approve_deputation'] = can_approve_deputation(self.request.user)
        context['pending_omissions_count'] = len(group_omissions_by_request(
            TherapistTreatmentOmission.objects.filter(status='pending', is_active=True)
        ))
        context['can_approve_omissions'] = can_approve_treatment_omission(self.request.user)
        context['available_slots'] = _on_call_eligible_slots_qs()
        context['today_date'] = datetime.date.today().strftime('%Y-%m-%d')
        context['on_call_count'] = TherapistMaster.objects.filter(is_on_call=True).count()
        context['on_call_on_count'] = TherapistMaster.objects.filter(is_on_call=True, on_call_status=True).count()
        context['on_call_off_count'] = TherapistMaster.objects.filter(is_on_call=True, on_call_status=False).count()
        # Bulk upload context
        # Note: Therapist master has complex relationships, basic bulk upload support
        context['master_type'] = 'therapist'
        context['master_name'] = 'Therapist Master'
        context['required_fields'] = ['therapist_code', 'therapist_name']
        context['optional_fields'] = ['employee_code', 'therapist_gender', 'is_bathing_therapist', 'is_helping_therapist', 'is_active']
        return context

class TherapistMasterForm(forms.ModelForm):
    class Meta:
        model = TherapistMaster
        fields = [
            'therapist_code', 'therapist_name', 'therapist_grade', 'employee_code', 'therapist_gender',
            'is_bathing_therapist', 'is_helping_therapist', 'is_on_call', 'on_call_status',
            'on_call_start_date', 'on_call_end_date', 'is_active'
        ]

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        if 'therapist_code' in self.fields:
            self.fields['therapist_code'].required = False
            self.fields['therapist_code'].widget.attrs.update({
                'class': 'form-control text-uppercase',
                'placeholder': 'e.g. THP1355',
                'maxlength': '20',
                'autocomplete': 'off',
            })
            if not self.is_bound and (not self.instance or not self.instance.pk):
                self.fields['therapist_code'].initial = _generate_next_therapist_code()
        if 'therapist_grade' in self.fields:
            self.fields['therapist_grade'].queryset = TherapistGrade.objects.filter(is_active=True).order_by('display_order', 'name')
            self.fields['therapist_grade'].required = True
            self.fields['therapist_grade'].empty_label = 'Select Grade'
            self.fields['therapist_grade'].widget.attrs.update({
                'class': 'form-select',
                'required': 'required',
            })
        if 'therapist_gender' in self.fields:
            self.fields['therapist_gender'].required = True
            self.fields['therapist_gender'].widget = forms.Select(choices=[('', 'Select Gender'), ('Male', 'Male'), ('Female', 'Female')])
            self.fields['therapist_gender'].widget.attrs.update({
                'class': 'form-select',
                'required': 'required',
            })
            if not self.instance or not self.instance.pk:
                self.fields['therapist_gender'].initial = 'Male'
        if 'employee_code' in self.fields:
            self.fields['employee_code'].required = False  # Enforced dynamically for regular therapists

    def clean_therapist_code(self):
        import re
        raw_code = (self.cleaned_data.get('therapist_code') or '').strip().upper()
        if not raw_code:
            if self.instance and self.instance.pk:
                # Preserve existing code when a programmatic/partial POST omits therapist_code
                if 'therapist_code' not in self.data:
                    return self.instance.therapist_code
                raise forms.ValidationError('Therapist code is required.')
            return _generate_next_therapist_code()

        if not re.fullmatch(r'[A-Z0-9_-]{2,20}', raw_code):
            raise forms.ValidationError('Therapist code must be 2–20 characters using only letters, digits, hyphens, or underscores.')

        # Check case-insensitive uniqueness on TherapistMaster
        tm_qs = TherapistMaster.objects.filter(therapist_code__iexact=raw_code)
        if self.instance and self.instance.pk:
            tm_qs = tm_qs.exclude(pk=self.instance.pk)
        if tm_qs.exists():
            raise forms.ValidationError(f'Therapist code "{raw_code}" is already in use by another therapist.')

        # Check active TherapistProfile records still linked to another TherapistMaster
        if _find_conflicting_therapist_code_profiles(raw_code, instance=self.instance):
            raise forms.ValidationError(f'Therapist code "{raw_code}" is already assigned to another therapist profile.')

        # Check Patient.Therapist if occupied by a different therapist with existing bookings/leaves
        from Patient.models import Therapist as PatientTherapist, TherapistLeave
        from Sheduling.models import BookingAssignment
        old_code = self.instance.therapist_code if (self.instance and self.instance.pk) else None
        if raw_code != old_code:
            existing_pt = PatientTherapist.objects.filter(therapist_code__iexact=raw_code).first()
            if existing_pt:
                has_other_refs = (
                    BookingAssignment.objects.filter(therapist=existing_pt).exists()
                    or TherapistLeave.objects.filter(therapist=existing_pt).exists()
                )
                if has_other_refs:
                    raise forms.ValidationError(
                        f'Therapist code "{raw_code}" is already linked to bookings/leaves for "{existing_pt.therapist_name}".'
                    )

        return raw_code

    def clean(self):
        cleaned_data = super().clean()
        is_on_call = cleaned_data.get('is_on_call', False)
        employee_code = (cleaned_data.get('employee_code') or '').strip()

        if not cleaned_data.get('therapist_grade'):
            self.add_error('therapist_grade', 'Therapist grade is required for scheduling.')

        therapist_gender = (cleaned_data.get('therapist_gender') or '').strip()
        if not therapist_gender:
            self.add_error('therapist_gender', 'Gender is required.')
        else:
            cleaned_data['therapist_gender'] = therapist_gender

        on_call_start = cleaned_data.get('on_call_start_date')
        on_call_end = cleaned_data.get('on_call_end_date')
        if is_on_call and on_call_start and on_call_end and on_call_end < on_call_start:
            self.add_error('on_call_end_date', 'Active To Date cannot be earlier than Active From Date.')

        # Regular therapist must provide employee code
        if not is_on_call and not employee_code:
            self.add_error('employee_code', 'Employee code is required for regular therapists.')

        if employee_code:
            cleaned_data['employee_code'] = employee_code

            # Check uniqueness against TherapistMaster
            master_qs = TherapistMaster.objects.filter(employee_code__iexact=employee_code)
            if self.instance and self.instance.pk:
                master_qs = master_qs.exclude(pk=self.instance.pk)
            if master_qs.exists():
                self.add_error('employee_code', f'Employee code "{employee_code}" is already in use by another therapist.')

            # Check uniqueness against active TherapistProfile records still linked to another TherapistMaster
            if _find_conflicting_therapist_profiles(employee_code, instance=self.instance):
                self.add_error('employee_code', f'Employee code "{employee_code}" is already in use by an existing therapist profile.')
        else:
            cleaned_data['employee_code'] = None

        return cleaned_data


def _generate_next_therapist_code():
    """Generate the next unused THPxxxx code across TherapistMaster, TherapistProfile, and Patient.Therapist."""
    from authentication.models import TherapistProfile
    from Patient.models import Therapist as PatientTherapist

    existing_codes = set(
        TherapistMaster.objects.filter(therapist_code__startswith='THP').values_list('therapist_code', flat=True)
    )
    existing_codes.update(
        TherapistProfile.objects.filter(therapist_code__startswith='THP').values_list('therapist_code', flat=True)
    )
    existing_codes.update(
        PatientTherapist.objects.filter(therapist_code__startswith='THP').values_list('therapist_code', flat=True)
    )

    max_number = 0
    for code in existing_codes:
        try:
            suffix = str(code)[3:]
            if suffix.isdigit():
                number_part = int(suffix)
                if number_part > max_number:
                    max_number = number_part
        except (ValueError, TypeError, AttributeError):
            continue

    next_number = max_number + 1
    if next_number > 9999:
        raise ValueError("Maximum therapist code limit reached (THP9999)")
    return f"THP{next_number:04d}"


def _find_conflicting_therapist_code_profiles(therapist_code, instance=None):
    """Return TherapistProfile rows with matching therapist_code still linked to another TherapistMaster."""
    if not therapist_code:
        return []
    from authentication.models import TherapistProfile
    profile_qs = TherapistProfile.objects.filter(therapist_code__iexact=therapist_code)
    if instance and instance.pk:
        if getattr(instance, 'therapist_profile_id', None):
            profile_qs = profile_qs.exclude(pk=instance.therapist_profile_id)
        if getattr(instance, 'therapist_code', None):
            profile_qs = profile_qs.exclude(therapist_code__iexact=instance.therapist_code)
    conflicts = []
    for prof in profile_qs:
        has_master = TherapistMaster.objects.filter(
            db_models.Q(therapist_profile=prof) | db_models.Q(therapist_code__iexact=prof.therapist_code)
        )
        if instance and instance.pk:
            has_master = has_master.exclude(pk=instance.pk)
        if has_master.exists():
            conflicts.append(prof)
    return conflicts


def _release_orphaned_therapist_profile_code(therapist_code, keep_profile_id=None):
    """Archive therapist_code on any orphaned TherapistProfile (no TherapistMaster) so unique constraint won't block reuse."""
    if not therapist_code:
        return
    from authentication.models import TherapistProfile
    qs = TherapistProfile.objects.filter(therapist_code__iexact=therapist_code)
    if keep_profile_id:
        qs = qs.exclude(pk=keep_profile_id)
    for prof in qs:
        has_master = TherapistMaster.objects.filter(
            db_models.Q(therapist_profile=prof) | db_models.Q(therapist_code__iexact=prof.therapist_code)
        ).exists()
        if not has_master:
            prof.therapist_code = f"ARCH_ORPHAN_{prof.pk}"
            prof.employee_code = None
            prof.save(update_fields=['therapist_code', 'employee_code'])


def _rename_therapist_code_cascade(therapist_master, old_code, new_code):
    """
    Safely cascade a TherapistMaster.therapist_code rename across:
      - authentication.TherapistProfile.therapist_code
      - authentication.CustomUser.username (if it matched old_code.lower() and new username is free)
      - Patient.Therapist (PK=therapist_code), re-pointing Sheduling.BookingAssignment & Patient.TherapistLeave.
    Returns (username_changed: bool, username_msg: str).
    """
    from authentication.models import CustomUser
    from Patient.models import Therapist as PatientTherapist, TherapistLeave
    from Sheduling.models import BookingAssignment

    if not old_code or not new_code or old_code == new_code:
        return False, ''

    # 1. Free any orphaned TherapistProfile occupying new_code
    keep_prof_id = getattr(therapist_master, 'therapist_profile_id', None)
    _release_orphaned_therapist_profile_code(new_code, keep_profile_id=keep_prof_id)

    # 2. Update TherapistProfile.therapist_code
    if therapist_master.therapist_profile:
        therapist_master.therapist_profile.therapist_code = new_code
        therapist_master.therapist_profile.save(update_fields=['therapist_code'])

    # 3. Update CustomUser.username (when current username matched old_code.lower())
    username_changed = False
    username_msg = ''
    user_obj = getattr(therapist_master, 'user', None)
    if user_obj:
        old_u_base = old_code.lower().replace(' ', '_')
        new_u_base = new_code.lower().replace(' ', '_')
        curr_u = (user_obj.username or '').lower()
        if curr_u == old_u_base or curr_u.startswith(f"{old_u_base}_"):
            taken = CustomUser.objects.filter(username__iexact=new_u_base).exclude(pk=user_obj.pk).exists()
            if not taken:
                old_email_match = (user_obj.email or '').lower() == f"{curr_u}@avcri.local"
                user_obj.username = new_u_base
                update_fields = ['username']
                if old_email_match:
                    user_obj.email = f"{new_u_base}@avcri.local"
                    update_fields.append('email')
                user_obj.save(update_fields=update_fields)
                username_changed = True
                username_msg = f'Login username updated to "{new_u_base}".'
            else:
                username_msg = f'Login username kept as "{user_obj.username}" because "{new_u_base}" is already taken.'

    # 4. Update Patient.Therapist (PK=therapist_code) + re-point BookingAssignment & TherapistLeave
    old_pt = PatientTherapist.objects.filter(therapist_code=old_code).first()
    grade_name = (
        therapist_master.therapist_grade.name
        if getattr(therapist_master, 'therapist_grade', None)
        else 'Junior'
    )
    PatientTherapist.objects.update_or_create(
        therapist_code=new_code,
        defaults={
            'therapist_name': therapist_master.therapist_name or new_code,
            'therapist_grade': grade_name,
            'is_bathing_therapist': bool(getattr(therapist_master, 'is_bathing_therapist', True)),
        },
    )
    BookingAssignment.objects.filter(therapist_id=old_code).update(therapist_id=new_code)
    TherapistLeave.objects.filter(therapist_id=old_code).update(therapist_id=new_code)
    if old_pt and not TherapistMaster.objects.filter(therapist_code=old_code).exists():
        if (
            not BookingAssignment.objects.filter(therapist_id=old_code).exists()
            and not TherapistLeave.objects.filter(therapist_id=old_code).exists()
        ):
            old_pt.delete()

    return username_changed, username_msg


@login_required
@_master_module_access('therapist_master_manage')
def generate_therapist_code_api(request):
    """Return the next auto-generated unique therapist code (THPxxxx)."""
    try:
        code = _generate_next_therapist_code()
        return JsonResponse({'success': True, 'therapist_code': code})
    except Exception as e:
        return JsonResponse({'success': False, 'error': str(e)}, status=400)


def _find_conflicting_therapist_profiles(employee_code, instance=None):
    """Return TherapistProfile rows with matching employee_code still linked to another TherapistMaster."""
    if not employee_code:
        return []
    from authentication.models import TherapistProfile
    profile_qs = TherapistProfile.objects.filter(employee_code__iexact=employee_code)
    if instance and instance.pk:
        if getattr(instance, 'therapist_profile_id', None):
            profile_qs = profile_qs.exclude(pk=instance.therapist_profile_id)
        if getattr(instance, 'therapist_code', None):
            profile_qs = profile_qs.exclude(therapist_code=instance.therapist_code)
    conflicts = []
    for prof in profile_qs:
        has_master = TherapistMaster.objects.filter(
            db_models.Q(therapist_profile=prof) | db_models.Q(therapist_code=prof.therapist_code)
        ).exists()
        if has_master:
            conflicts.append(prof)
    return conflicts


def _release_orphaned_therapist_profile_employee_code(employee_code, keep_profile_id=None):
    """Clear employee_code on any orphaned TherapistProfile (no TherapistMaster) so unique constraint won't block reuse."""
    if not employee_code:
        return
    from authentication.models import TherapistProfile
    qs = TherapistProfile.objects.filter(employee_code__iexact=employee_code)
    if keep_profile_id:
        qs = qs.exclude(pk=keep_profile_id)
    for prof in qs:
        has_master = TherapistMaster.objects.filter(
            db_models.Q(therapist_profile=prof) | db_models.Q(therapist_code=prof.therapist_code)
        ).exists()
        if not has_master:
            prof.employee_code = None
            prof.save(update_fields=['employee_code'])


def _release_deleted_therapist_profile(therapist):
    """Release employee_code and deactivate user on profile(s) linked to a deleted TherapistMaster."""
    if not therapist:
        return
    from authentication.models import TherapistProfile
    profile_ids = set()
    if getattr(therapist, 'therapist_profile_id', None):
        profile_ids.add(therapist.therapist_profile_id)
    profiles = list(
        TherapistProfile.objects.filter(
            db_models.Q(pk__in=profile_ids) | db_models.Q(therapist_code=therapist.therapist_code)
        ).select_related('user')
    )
    for prof in profiles:
        if prof.employee_code is not None:
            prof.employee_code = None
            prof.save(update_fields=['employee_code'])
        if getattr(prof, 'user', None) and prof.user.is_active:
            prof.user.is_active = False
            prof.user.save(update_fields=['is_active'])
    if getattr(therapist, 'user', None) and therapist.user.is_active:
        therapist.user.is_active = False
        therapist.user.save(update_fields=['is_active'])

def _sync_patient_therapist(therapist_master):
    """Ensure Patient.models.Therapist stays in sync with TherapistMaster on create/update."""
    if not therapist_master or not getattr(therapist_master, 'therapist_code', None):
        return None
    from Patient.models import Therapist as PatientTherapist
    grade_name = (
        therapist_master.therapist_grade.name
        if getattr(therapist_master, 'therapist_grade', None)
        else 'Junior'
    )
    pt, created = PatientTherapist.objects.get_or_create(
        therapist_code=therapist_master.therapist_code,
        defaults={
            'therapist_name': therapist_master.therapist_name or therapist_master.therapist_code,
            'therapist_grade': grade_name,
            'is_bathing_therapist': bool(getattr(therapist_master, 'is_bathing_therapist', True)),
        },
    )
    if not created:
        changed = False
        new_name = therapist_master.therapist_name or therapist_master.therapist_code
        new_bath = bool(getattr(therapist_master, 'is_bathing_therapist', True))
        if pt.therapist_name != new_name:
            pt.therapist_name = new_name
            changed = True
        if pt.therapist_grade != grade_name:
            pt.therapist_grade = grade_name
            changed = True
        if pt.is_bathing_therapist != new_bath:
            pt.is_bathing_therapist = new_bath
            changed = True
        if changed:
            pt.save()
    return pt


@method_decorator(login_required, name='dispatch')
@method_decorator(_master_module_access('therapist_master_manage'), name='dispatch')
class TherapistMasterCreateView(MasterReturnUrlMixin, CreateView):
    model = TherapistMaster
    form_class = TherapistMasterForm

    def get_initial(self):
        initial = super().get_initial()
        if self.request.GET.get('on_call') == '1':
            initial['is_on_call'] = True
            initial['on_call_status'] = True
        return initial
    template_name = 'masters/therapist_master_form.html'
    success_url = reverse_lazy('therapist_master_manage')
    
    def get_form(self, form_class=None):
        return super().get_form(form_class)
    
    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        from authentication.models import CustomUser
        import datetime
        context['grades'] = TherapistGrade.objects.filter(is_active=True).order_by('display_order', 'name')
        context['available_shifts'] = ShiftMaster.objects.filter(is_active=True).order_by('shift_name')
        context['doctors'] = CustomUser.objects.filter(role='doctor', is_active=True).order_by('first_name', 'username')
        context['today_date'] = datetime.date.today().strftime('%Y-%m-%d')
        context['can_request_deputation'] = can_request_deputation(self.request.user)
        context['can_approve_deputation'] = can_approve_deputation(self.request.user)
        context['current_deputation'] = None
        context['pending_deputation'] = None
        context['latest_deputation'] = None
        context['active_deputation'] = None
        context['deputation_destination'] = ''
        context['deputation_start_date'] = context['today_date']
        context['deputation_duration_days'] = 1
        context['deputation_doctor_id'] = None
        context['deputation_doctor_name'] = ''
        context['deputation_remarks'] = ''
        context['selected_shift_ids'] = []
        context['is_on_call_mode'] = self.request.GET.get('on_call') == '1'
        context['available_slots'] = _on_call_eligible_slots_qs()
        context['selected_on_call_slot_ids'] = [int(s) for s in self.request.POST.getlist('on_call_slot_ids') if s.isdigit()] if self.request.method == 'POST' else []
        context['object'] = None
        return context
    
    def form_valid(self, form):
        """Create user account and profile when creating therapist master"""
        from authentication.models import CustomUser, TherapistProfile
        from django.db import transaction

        therapist_code = (form.cleaned_data.get('therapist_code') or '').strip().upper() or _generate_next_therapist_code()
        therapist_name = form.cleaned_data['therapist_name']
        therapist_grade = form.cleaned_data.get('therapist_grade')
        employee_code = form.cleaned_data['employee_code']
        is_bathing_therapist = form.cleaned_data.get('is_bathing_therapist', True)

        with transaction.atomic():
            _release_orphaned_therapist_profile_code(therapist_code)
            _release_orphaned_therapist_profile_employee_code(employee_code)

            instance = form.save(commit=False)
            instance.therapist_code = therapist_code

            # Generate username and email matching therapist_code
            username = therapist_code.lower().replace(' ', '_')
            base_username = username
            counter = 1
            while CustomUser.objects.filter(username__iexact=username).exists():
                username = f"{base_username}_{counter}"
                counter += 1
            email = f"{username}@avcri.local"

            # Split name
            name_parts = therapist_name.split(maxsplit=1)
            first_name = name_parts[0] if name_parts else therapist_name
            last_name = name_parts[1] if len(name_parts) > 1 else ''

            # Create user account
            default_password = f"{therapist_code}@{employee_code}" if employee_code else f"{therapist_code}@123"
            user = CustomUser.objects.create_user(
                username=username,
                email=email,
                password=default_password,
                first_name=first_name,
                last_name=last_name,
                role='therapist'
            )

            # Create therapist profile
            grade_name = therapist_grade.name if therapist_grade else 'Junior'
            therapist_profile = TherapistProfile.objects.create(
                user=user,
                therapist_code=therapist_code,
                employee_code=employee_code or None,
                therapist_grade=grade_name,
                is_bathing_therapist=is_bathing_therapist
            )

            # Link user and profile to the therapist master instance
            instance.user = user
            instance.therapist_profile = therapist_profile
            instance.employee_code = employee_code or None
            instance.is_bathing_therapist = bool(form.cleaned_data.get('is_bathing_therapist', True))
            instance.is_helping_therapist = bool(form.cleaned_data.get('is_helping_therapist', False))
            instance.is_active = bool(form.cleaned_data.get('is_active', True))
            instance.is_on_call = form.cleaned_data.get('is_on_call', False)
            instance.on_call_status = form.cleaned_data.get('on_call_status', True)
            instance.on_call_start_date = form.cleaned_data.get('on_call_start_date')
            instance.on_call_end_date = form.cleaned_data.get('on_call_end_date')
            instance.save()
            _sync_patient_therapist(instance)
            self.object = instance

        if instance.is_on_call:
            raw_slot_ids = [int(sid) for sid in self.request.POST.getlist('on_call_slot_ids') if sid.isdigit()]
            selected_slot_ids = list(
                _on_call_eligible_slots_qs().filter(id__in=raw_slot_ids).values_list('id', flat=True)
            )
            instance.on_call_slots.set(selected_slot_ids)
            slot_names_log = ""
            if selected_slot_ids:
                sm_objs = SlotMaster.objects.filter(id__in=selected_slot_ids).order_by('slot_number')
                slot_names_log = f" (Slots: {', '.join(f'Slot {s.slot_number}' for s in sm_objs)})"
            c_log = TherapistOnCallLog.objects.create(
                therapist=instance,
                status='turned_on' if instance.on_call_status else 'turned_off',
                start_date=instance.on_call_start_date,
                end_date=instance.on_call_end_date,
                changed_by=self.request.user,
                remarks=f"Initial therapist profile setup as On-Call{slot_names_log}"
            )
            if selected_slot_ids:
                c_log.slots.set(selected_slot_ids)

        # Handle therapist -> shift mapping
        selected_shift_ids = set()
        for sid in self.request.POST.getlist('shift_ids'):
            try:
                selected_shift_ids.add(int(sid))
            except (TypeError, ValueError):
                continue
        if selected_shift_ids:
            valid_shift_ids = set(
                ShiftMaster.objects.filter(id__in=selected_shift_ids).values_list('id', flat=True)
            )
            TherapistShiftMapping.objects.bulk_create(
                [TherapistShiftMapping(therapist=instance, shift_id=sid, is_active=True) for sid in valid_shift_ids]
            )

        # Handle deputation request if marked and authorized
        if can_request_deputation(self.request.user):
            is_deputed_flag = self.request.POST.get('is_deputed') in ['on', '1', 'true', 'True'] or self.request.POST.get('is_deputed_check') in ['on', '1', 'true', 'True']
            destination = (self.request.POST.get('deputation_destination') or '').strip()
            if is_deputed_flag and destination:
                import datetime
                try:
                    duration_days = max(1, int(self.request.POST.get('deputation_duration_days') or 1))
                except (ValueError, TypeError):
                    duration_days = 1
                st_date_str = (self.request.POST.get('deputation_start_date') or '').strip()
                try:
                    start_date = datetime.datetime.strptime(st_date_str[:10], '%Y-%m-%d').date() if st_date_str else datetime.date.today()
                except ValueError:
                    start_date = datetime.date.today()
                doc_id = self.request.POST.get('deputation_doctor')
                doc_user = CustomUser.objects.filter(pk=doc_id).first() if doc_id else None
                doc_name = (self.request.POST.get('deputation_doctor_name') or '').strip()
                if doc_user and not doc_name:
                    doc_name = doc_user.get_full_name() or doc_user.username
                remarks = (self.request.POST.get('deputation_remarks') or '').strip()

                dep = TherapistDeputation.objects.create(
                    therapist=instance,
                    destination=destination,
                    start_date=start_date,
                    duration_days=duration_days,
                    assigned_doctor=doc_user,
                    assigned_doctor_name=doc_name,
                    remarks=remarks,
                    status='pending',
                    requested_by=self.request.user
                )
                _log_master_audit(self.request, 'create', 'TherapistDeputation', str(dep.pk), f'Submitted deputation request for {therapist_name} to {destination} ({duration_days} days)')
                messages.info(self.request, f'Deputation request for "{therapist_name}" to "{destination}" ({duration_days} days) submitted for Admin (GM) and HR approval.')

        _log_master_audit(self.request, 'create', 'TherapistMaster', str(instance.pk), f'Created TherapistMaster: {therapist_name} ({therapist_code})')
        messages.success(self.request, f'Therapist "{therapist_name}" ({therapist_code}) created successfully. Username: {username}, Default password: {default_password}')
        return redirect(self.get_success_url())

@method_decorator(login_required, name='dispatch')
@method_decorator(_master_module_access('therapist_master_manage'), name='dispatch')
class TherapistMasterUpdateView(MasterReturnUrlMixin, UpdateView):
    model = TherapistMaster
    form_class = TherapistMasterForm
    template_name = 'masters/therapist_master_form.html'
    success_url = reverse_lazy('therapist_master_manage')
    
    def get_form(self, form_class=None):
        return super().get_form(form_class)
    
    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        from authentication.models import CustomUser
        import datetime
        context['grades'] = TherapistGrade.objects.filter(is_active=True).order_by('display_order', 'name')
        context['available_shifts'] = ShiftMaster.objects.filter(is_active=True).order_by('shift_name')
        context['doctors'] = CustomUser.objects.filter(role='doctor', is_active=True).order_by('first_name', 'username')
        context['today_date'] = datetime.date.today().strftime('%Y-%m-%d')
        context['selected_shift_ids'] = list(
            TherapistShiftMapping.objects.filter(therapist=self.object, is_active=True).values_list('shift_id', flat=True)
        )
        
        # Add leave management context
        context['therapist_leaves'] = [
            (0, 'Monday'), (1, 'Tuesday'), (2, 'Wednesday'), (3, 'Thursday'),
            (4, 'Friday'), (5, 'Saturday'), (6, 'Sunday')
        ]
        
        # Get existing leave days for this therapist
        existing_leaves = TherapistLeaveMaster.objects.filter(
            therapist=self.object, is_active=True
        ).values_list('leave_day', flat=True)
        context['existing_leaves'] = list(existing_leaves)

        # Deputation context
        context['can_request_deputation'] = can_request_deputation(self.request.user)
        context['can_approve_deputation'] = can_approve_deputation(self.request.user)
        context['current_deputation'] = self.object.current_deputation
        context['pending_deputation'] = self.object.pending_deputation
        context['latest_deputation'] = self.object.latest_deputation
        context['deputations_history'] = self.object.deputations.select_related('assigned_doctor', 'approved_by', 'requested_by').order_by('-created_at')[:10]

        active_dep = self.object.pending_deputation or self.object.current_deputation
        context['active_deputation'] = active_dep
        context['deputation_destination'] = active_dep.destination if active_dep else ''
        context['deputation_start_date'] = active_dep.start_date.strftime('%Y-%m-%d') if (active_dep and active_dep.start_date) else context['today_date']
        context['deputation_duration_days'] = active_dep.duration_days if active_dep else 1
        context['deputation_doctor_id'] = active_dep.assigned_doctor_id if active_dep else None
        context['deputation_doctor_name'] = active_dep.assigned_doctor_name if active_dep else ''
        context['deputation_remarks'] = active_dep.remarks if active_dep else ''

        # Treatment Omission context
        treatments_qs = TherapyMaster.objects.filter(is_active=True).order_by('therapy_name')
        context['all_treatments'] = treatments_qs
        context['hard_treatments_count'] = treatments_qs.filter(therapy_category__iexact='hard').count()
        context['medium_treatments_count'] = treatments_qs.filter(therapy_category__iexact='medium').count()
        context['easy_treatments_count'] = treatments_qs.filter(therapy_category__iexact='easy').count()
        context['approved_omissions'] = self.object.approved_omitted_treatments
        context['pending_omissions'] = self.object.pending_omitted_treatments
        context['pending_omission_requests'] = group_omissions_by_request(self.object.pending_omitted_treatments)
        context['rejected_omissions'] = self.object.rejected_omitted_treatments
        context['rejected_omission_requests'] = group_omissions_by_request(self.object.rejected_omitted_treatments)
        context['approved_omitted_treatment_ids'] = set(self.object.treatment_omissions.filter(status='approved', is_active=True).values_list('treatment_id', flat=True))
        context['pending_omitted_treatment_ids'] = set(self.object.treatment_omissions.filter(status='pending', is_active=True).values_list('treatment_id', flat=True))
        context['rejected_omitted_treatment_ids'] = set(self.object.treatment_omissions.filter(status='rejected', is_active=True).values_list('treatment_id', flat=True))
        context['can_approve_omissions'] = can_approve_treatment_omission(self.request.user)
        eligible_slots_qs = _on_call_eligible_slots_qs()
        eligible_slot_ids = set(eligible_slots_qs.values_list('id', flat=True))
        context['available_slots'] = eligible_slots_qs
        context['selected_on_call_slot_ids'] = [
            sid for sid in self.object.on_call_slots.values_list('id', flat=True)
            if sid in eligible_slot_ids
        ] if self.object.is_on_call else []
        
        return context
    
    def form_valid(self, form):
        from django.db import transaction

        old_therapist = TherapistMaster.objects.filter(pk=self.object.pk).first()
        old_code = getattr(old_therapist, 'therapist_code', None)
        old_on_call = getattr(old_therapist, 'is_on_call', False)
        old_on_call_status = getattr(old_therapist, 'on_call_status', True)

        with transaction.atomic():
            # Save the therapist first
            response = super().form_valid(form)
            self.object.refresh_from_db()

            # If therapist_code changed, cascade safely across profile, username, Patient.Therapist & bookings
            if old_code and old_code != self.object.therapist_code:
                _, username_msg = _rename_therapist_code_cascade(
                    self.object, old_code, self.object.therapist_code
                )
                self.object.refresh_from_db()
                _log_master_audit(
                    self.request,
                    'update',
                    'TherapistMaster',
                    str(self.object.pk),
                    f'Changed Therapist Code for {self.object.therapist_name}: {old_code} -> {self.object.therapist_code}. {username_msg}',
                )
                messages.info(
                    self.request,
                    f'Therapist code updated from "{old_code}" to "{self.object.therapist_code}". {username_msg}'.strip(),
                )

            # Sync grade, employee_code and is_bathing_therapist to therapist_profile if exists
            if self.object.therapist_profile:
                _release_orphaned_therapist_profile_employee_code(
                    self.object.employee_code,
                    keep_profile_id=self.object.therapist_profile.pk,
                )
                if self.object.therapist_grade:
                    self.object.therapist_profile.therapist_grade = self.object.therapist_grade.name
                self.object.therapist_profile.employee_code = self.object.employee_code
                self.object.therapist_profile.is_bathing_therapist = self.object.is_bathing_therapist
                self.object.therapist_profile.save()
            _sync_patient_therapist(self.object)

        # Save on-call slots if on-call
        if self.object.is_on_call:
            raw_slot_ids = [int(sid) for sid in self.request.POST.getlist('on_call_slot_ids') if sid.isdigit()]
            selected_slot_ids = list(
                _on_call_eligible_slots_qs().filter(id__in=raw_slot_ids).values_list('id', flat=True)
            )
            self.object.on_call_slots.set(selected_slot_ids)

        # Log on-call status change if modified
        if self.object.is_on_call and (not old_on_call or old_on_call_status != self.object.on_call_status):
            selected_slot_ids = list(self.object.on_call_slots.values_list('id', flat=True))
            slot_names_log = ""
            if selected_slot_ids:
                sm_objs = SlotMaster.objects.filter(id__in=selected_slot_ids).order_by('slot_number')
                slot_names_log = f" (Slots: {', '.join(f'Slot {s.slot_number}' for s in sm_objs)})"
            u_log = TherapistOnCallLog.objects.create(
                therapist=self.object,
                status='turned_on' if self.object.on_call_status else 'turned_off',
                start_date=self.object.on_call_start_date,
                end_date=self.object.on_call_end_date,
                changed_by=self.request.user,
                remarks=f"Updated via therapist master edit form{slot_names_log}"
            )
            if selected_slot_ids:
                u_log.slots.set(selected_slot_ids)
        _log_master_audit(self.request, 'update', 'TherapistMaster', str(self.object.pk), f'Updated TherapistMaster: {self.object.therapist_name} ({self.object.therapist_code})')

        # Handle therapist -> shift mapping
        selected_shift_ids = set()
        for sid in self.request.POST.getlist('shift_ids'):
            try:
                selected_shift_ids.add(int(sid))
            except (TypeError, ValueError):
                continue

        existing_qs = TherapistShiftMapping.objects.filter(therapist=self.object)
        existing_ids = set(existing_qs.values_list('shift_id', flat=True))
        valid_shift_ids = set(
            ShiftMaster.objects.filter(id__in=selected_shift_ids).values_list('id', flat=True)
        )

        if valid_shift_ids:
            existing_qs.filter(shift_id__in=valid_shift_ids).update(is_active=True)
        if existing_ids:
            existing_qs.exclude(shift_id__in=valid_shift_ids).update(is_active=False)

        to_create = list(valid_shift_ids - existing_ids)
        if to_create:
            TherapistShiftMapping.objects.bulk_create(
                [TherapistShiftMapping(therapist=self.object, shift_id=sid, is_active=True) for sid in to_create]
            )
        
        # Handle leave days
        if 'leave_days' in self.request.POST:
            selected_days = self.request.POST.getlist('leave_days')
            
            # Remove existing leave records for this therapist
            TherapistLeaveMaster.objects.filter(therapist=self.object).delete()
            
            # Create new leave records for selected days
            for day in selected_days:
                TherapistLeaveMaster.objects.create(
                    therapist=self.object,
                    leave_day=int(day),
                    is_active=True
                )
        else:
            # If no days selected, remove all leave records
            TherapistLeaveMaster.objects.filter(therapist=self.object).delete()

        # Handle treatment omissions on special request
        omit_treatment_ids = self.request.POST.getlist('omit_treatment_ids')
        omit_reason = (self.request.POST.get('omit_reason') or '').strip()
        if omit_treatment_ids:
            import uuid
            from django.utils import timezone
            batch_id = f"TOR-{timezone.now().strftime('%Y%m%d%H%M%S')}-{self.object.id}-{uuid.uuid4().hex[:6].upper()}"
            new_omissions_count = 0
            for t_id in omit_treatment_ids:
                try:
                    t_id_int = int(t_id)
                    treatment = TherapyMaster.objects.filter(id=t_id_int, is_active=True).first()
                    if treatment:
                        existing = TherapistTreatmentOmission.objects.filter(
                            therapist=self.object,
                            treatment=treatment,
                            status__in=['pending', 'approved'],
                            is_active=True
                        ).first()
                        if not existing:
                            om = TherapistTreatmentOmission.objects.create(
                                therapist=self.object,
                                treatment=treatment,
                                reason=omit_reason,
                                status='pending',
                                requested_by=self.request.user,
                                batch_id=batch_id
                            )
                            _log_master_audit(
                                self.request,
                                'create',
                                'TherapistTreatmentOmission',
                                str(om.pk),
                                f'Submitted omission request for {self.object.therapist_name} - {treatment.therapy_name} (Batch: {batch_id})'
                            )
                            new_omissions_count += 1
                except (ValueError, TypeError):
                    continue
            if new_omissions_count > 0:
                messages.info(
                    self.request,
                    f'Treatment omission request for {new_omissions_count} treatment(s) submitted for Admin and HR approval (Ref: {batch_id}).'
                )

        # Handle deputation request if marked and authorized
        if can_request_deputation(self.request.user):
            is_deputed_flag = self.request.POST.get('is_deputed') in ['on', '1', 'true', 'True'] or self.request.POST.get('is_deputed_check') in ['on', '1', 'true', 'True']
            destination = (self.request.POST.get('deputation_destination') or '').strip()
            if is_deputed_flag and destination:
                from authentication.models import CustomUser
                import datetime
                try:
                    duration_days = max(1, int(self.request.POST.get('deputation_duration_days') or 1))
                except (ValueError, TypeError):
                    duration_days = 1
                st_date_str = (self.request.POST.get('deputation_start_date') or '').strip()
                try:
                    start_date = datetime.datetime.strptime(st_date_str[:10], '%Y-%m-%d').date() if st_date_str else datetime.date.today()
                except ValueError:
                    start_date = datetime.date.today()
                doc_id = self.request.POST.get('deputation_doctor')
                doc_user = CustomUser.objects.filter(pk=doc_id).first() if doc_id else None
                doc_name = (self.request.POST.get('deputation_doctor_name') or '').strip()
                if doc_user and not doc_name:
                    doc_name = doc_user.get_full_name() or doc_user.username
                remarks = (self.request.POST.get('deputation_remarks') or '').strip()

                dep = TherapistDeputation.objects.create(
                    therapist=self.object,
                    destination=destination,
                    start_date=start_date,
                    duration_days=duration_days,
                    assigned_doctor=doc_user,
                    assigned_doctor_name=doc_name,
                    remarks=remarks,
                    status='pending',
                    requested_by=self.request.user
                )
                _log_master_audit(self.request, 'create', 'TherapistDeputation', str(dep.pk), f'Submitted deputation request for {self.object.therapist_name} to {destination} ({duration_days} days)')
                messages.info(self.request, f'Deputation request for "{self.object.therapist_name}" to "{destination}" ({duration_days} days) submitted for Admin (GM) and HR approval.')
        
        messages.success(self.request, 'Therapist and settings updated successfully.')
        return response


# ==========================================
# Therapist Deputation CRUD & Approval Views
# ==========================================

@login_required
def mark_therapist_deputed_api(request):
    """
    API endpoint to submit a deputation request for a therapist.
    Only scheduling staff and therapist HOD (plus super_admin) can request.
    """
    if not can_request_deputation(request.user):
        msg = "Permission denied: Only the scheduling team and therapist HOD can request therapist deputations."
        if request.headers.get('x-requested-with') == 'XMLHttpRequest' or request.content_type == 'application/json':
            return JsonResponse({'error': msg}, status=403)
        messages.error(request, msg)
        return redirect('therapist_master_manage')

    if request.method != 'POST':
        return JsonResponse({'error': 'POST method required'}, status=405)

    try:
        if request.content_type == 'application/json':
            data = json.loads(request.body)
        else:
            data = request.POST

        therapist_id = data.get('therapist_id')
        if not therapist_id:
            return JsonResponse({'error': 'Therapist ID is required'}, status=400)

        therapist = get_object_or_404(TherapistMaster, pk=therapist_id)
        destination = (data.get('destination') or '').strip()
        if not destination:
            return JsonResponse({'error': 'Destination is required'}, status=400)

        try:
            duration_days = max(1, int(data.get('duration_days') or 1))
        except (ValueError, TypeError):
            duration_days = 1

        import datetime
        start_date_str = (data.get('start_date') or '').strip()
        if start_date_str:
            try:
                start_date = datetime.datetime.strptime(start_date_str[:10], '%Y-%m-%d').date()
            except ValueError:
                start_date = datetime.date.today()
        else:
            start_date = datetime.date.today()

        from authentication.models import CustomUser
        assigned_doctor_id = data.get('assigned_doctor') or data.get('assigned_doctor_id')
        assigned_doctor = CustomUser.objects.filter(pk=assigned_doctor_id).first() if assigned_doctor_id else None
        assigned_doctor_name = (data.get('assigned_doctor_name') or '').strip()
        if assigned_doctor and not assigned_doctor_name:
            assigned_doctor_name = assigned_doctor.get_full_name() or assigned_doctor.username

        remarks = (data.get('remarks') or '').strip()

        deputation = TherapistDeputation.objects.create(
            therapist=therapist,
            destination=destination,
            start_date=start_date,
            duration_days=duration_days,
            assigned_doctor=assigned_doctor,
            assigned_doctor_name=assigned_doctor_name,
            remarks=remarks,
            status='pending',
            requested_by=request.user
        )

        _log_master_audit(
            request,
            'create',
            'TherapistDeputation',
            str(deputation.pk),
            f'Submitted deputation request for {therapist.therapist_name} to {destination} ({duration_days} days)'
        )

        msg = f'Deputation request for {therapist.therapist_name} to {destination} ({duration_days} days) submitted successfully and sent to Admin (GM) and HR for approval.'
        if request.headers.get('x-requested-with') == 'XMLHttpRequest' or request.content_type == 'application/json':
            return JsonResponse({
                'success': True,
                'message': msg,
                'deputation_id': deputation.id,
                'therapist_id': therapist.id,
                'therapist_name': therapist.therapist_name,
                'destination': destination,
                'start_date': str(deputation.start_date),
                'end_date': str(deputation.end_date),
                'duration_days': deputation.duration_days,
                'status': deputation.status,
            })
        messages.success(request, msg)
        return redirect('therapist_master_manage')
    except Exception as e:
        if request.headers.get('x-requested-with') == 'XMLHttpRequest' or request.content_type == 'application/json':
            return JsonResponse({'error': str(e)}, status=500)
        messages.error(request, f'Error submitting deputation request: {str(e)}')
        return redirect('therapist_master_manage')


@login_required
def approve_therapist_deputation_api(request, pk):
    """
    Approve a therapist deputation request.
    Approval given by Admin (GM), HR, and Super Admin.
    Once approved, the therapist will not come under scheduling for the duration.
    """
    if not can_approve_deputation(request.user):
        msg = "Permission denied: Deputation approval can only be given by Admin (GM), HR, and Super Admin."
        if request.headers.get('x-requested-with') == 'XMLHttpRequest' or request.content_type == 'application/json':
            return JsonResponse({'error': msg}, status=403)
        messages.error(request, msg)
        return redirect('therapist_deputation_approvals')

    deputation = get_object_or_404(TherapistDeputation, pk=pk)
    
    if request.method == 'POST':
        remarks = request.POST.get('approval_remarks', '').strip()
    else:
        remarks = request.GET.get('approval_remarks', '').strip()

    from django.utils import timezone
    deputation.status = 'approved'
    deputation.approved_by = request.user
    deputation.approved_at = timezone.now()
    if remarks:
        deputation.approval_remarks = remarks
    deputation.save()

    # Update therapist master
    therapist = deputation.therapist
    therapist.is_deputed = True
    therapist.save(update_fields=['is_deputed'])

    _log_master_audit(
        request,
        'update',
        'TherapistDeputation',
        str(deputation.pk),
        f'Approved deputation for {therapist.therapist_name} to {deputation.destination} until {deputation.end_date}'
    )

    success_msg = f'Deputation for {therapist.therapist_name} to {deputation.destination} ({deputation.duration_days} days) has been APPROVED. The therapist will not come under scheduling until {deputation.end_date}.'
    
    if request.headers.get('x-requested-with') == 'XMLHttpRequest' or request.content_type == 'application/json':
        return JsonResponse({
            'success': True,
            'message': success_msg,
            'deputation_id': deputation.id,
            'status': 'approved',
            'end_date': str(deputation.end_date)
        })
    messages.success(request, success_msg)
    
    next_url = request.GET.get('next') or request.POST.get('next') or request.META.get('HTTP_REFERER')
    if next_url:
        return redirect(next_url)
    return redirect('therapist_deputation_approvals')


@login_required
def reject_therapist_deputation_api(request, pk):
    """
    Reject a therapist deputation request.
    Approval given by Admin (GM), HR, and Super Admin.
    """
    if not can_approve_deputation(request.user):
        msg = "Permission denied: Deputation rejection can only be given by Admin (GM), HR, and Super Admin."
        if request.headers.get('x-requested-with') == 'XMLHttpRequest' or request.content_type == 'application/json':
            return JsonResponse({'error': msg}, status=403)
        messages.error(request, msg)
        return redirect('therapist_deputation_approvals')

    deputation = get_object_or_404(TherapistDeputation, pk=pk)
    
    if request.method == 'POST':
        remarks = request.POST.get('approval_remarks', '').strip()
    else:
        remarks = request.GET.get('approval_remarks', '').strip()

    from django.utils import timezone
    deputation.status = 'rejected'
    deputation.approved_by = request.user
    deputation.approved_at = timezone.now()
    if remarks:
        deputation.approval_remarks = remarks
    deputation.save()

    # If no other approved deputations currently active for this therapist, update is_deputed flag
    therapist = deputation.therapist
    if not therapist.current_deputation:
        therapist.is_deputed = False
        therapist.save(update_fields=['is_deputed'])

    _log_master_audit(
        request,
        'update',
        'TherapistDeputation',
        str(deputation.pk),
        f'Rejected deputation for {therapist.therapist_name} to {deputation.destination}'
    )

    msg = f'Deputation request for {therapist.therapist_name} to {deputation.destination} has been REJECTED.'
    if request.headers.get('x-requested-with') == 'XMLHttpRequest' or request.content_type == 'application/json':
        return JsonResponse({
            'success': True,
            'message': msg,
            'deputation_id': deputation.id,
            'status': 'rejected'
        })
    messages.info(request, msg)
    next_url = request.GET.get('next') or request.POST.get('next') or request.META.get('HTTP_REFERER')
    if next_url:
        return redirect(next_url)
    return redirect('therapist_deputation_approvals')


@login_required
def therapist_deputation_approvals_view(request):
    """
    Dedicated dashboard view for Admin (GM), HR, and Super Admin to view, approve, and manage deputations.
    """
    if not can_approve_deputation(request.user):
        messages.error(request, "Permission denied: Deputation approvals can only be accessed by Admin (GM), HR, and Super Admin.")
        return redirect('therapist_master_manage')

    import datetime
    today = datetime.date.today()

    pending_list = TherapistDeputation.objects.filter(status='pending').select_related(
        'therapist', 'therapist__therapist_grade', 'assigned_doctor', 'requested_by'
    ).order_by('-created_at')

    active_list = TherapistDeputation.objects.filter(
        status='approved',
        start_date__lte=today,
        end_date__gte=today
    ).select_related(
        'therapist', 'therapist__therapist_grade', 'assigned_doctor', 'approved_by'
    ).order_by('end_date')

    history_list = TherapistDeputation.objects.exclude(status='pending').select_related(
        'therapist', 'therapist__therapist_grade', 'assigned_doctor', 'approved_by'
    ).order_by('-created_at')[:50]

    context = {
        'pending_list': pending_list,
        'active_list': active_list,
        'history_list': history_list,
        'today': today,
        'pending_count': pending_list.count(),
        'active_count': active_list.count(),
    }
    return render(request, 'masters/therapist_deputation_approvals.html', context)


@login_required
def therapist_deputation_history_api(request, pk):
    """
    Return JSON list of deputations for a specific therapist.
    """
    therapist = get_object_or_404(TherapistMaster, pk=pk)
    records = therapist.deputations.select_related('assigned_doctor', 'approved_by', 'requested_by').order_by('-created_at')
    data = []
    for d in records:
        data.append({
            'id': d.id,
            'destination': d.destination,
            'start_date': str(d.start_date),
            'end_date': str(d.end_date) if d.end_date else '',
            'duration_days': d.duration_days,
            'assigned_doctor_name': d.assigned_doctor_name or (d.assigned_doctor.get_full_name() if d.assigned_doctor else 'N/A'),
            'remarks': d.remarks or '',
            'status': d.status,
            'status_display': d.get_status_display(),
            'requested_by': d.requested_by.get_full_name() if d.requested_by else 'System',
            'created_at': d.created_at.strftime('%d/%m/%Y %H:%M') if d.created_at else '',
            'approved_by': d.approved_by.get_full_name() if d.approved_by else '',
            'approval_remarks': d.approval_remarks or '',
        })
    return JsonResponse({'therapist_name': therapist.therapist_name, 'deputations': data})


# -------------------------------------------------------------
# Therapist Treatment Omission CRUD & Approval Views
# -------------------------------------------------------------

@login_required
@require_http_methods(["POST"])
def therapist_treatment_omission_create(request, pk):
    """
    Submit a treatment omission request for a therapist.
    Accessible from Therapist Master Edit form or AJAX.
    """
    therapist = get_object_or_404(TherapistMaster, pk=pk)
    
    # Can accept form POST or JSON body
    treatment_ids = []
    reason = ''
    if request.content_type == 'application/json':
        try:
            data = json.loads(request.body)
            treatment_ids = data.get('treatment_ids', [])
            if 'treatment_id' in data and not treatment_ids:
                treatment_ids = [data.get('treatment_id')]
            reason = (data.get('reason') or '').strip()
        except Exception as e:
            return JsonResponse({'success': False, 'message': f'Invalid JSON: {e}'}, status=400)
    else:
        treatment_ids = request.POST.getlist('omit_treatment_ids')
        if not treatment_ids and request.POST.get('treatment_id'):
            treatment_ids = [request.POST.get('treatment_id')]
        reason = (request.POST.get('omit_reason') or request.POST.get('reason') or '').strip()

    if not treatment_ids:
        msg = "Please select at least one treatment to omit."
        if request.headers.get('x-requested-with') == 'XMLHttpRequest' or request.content_type == 'application/json':
            return JsonResponse({'success': False, 'message': msg}, status=400)
        messages.error(request, msg)
        return redirect('therapist_master_update', pk=therapist.pk)

    import uuid
    from django.utils import timezone
    batch_id = f"TOR-{timezone.now().strftime('%Y%m%d%H%M%S')}-{therapist.id}-{uuid.uuid4().hex[:6].upper()}"
    created_records = []
    already_omitted = []
    for tid in treatment_ids:
        try:
            treatment = TherapyMaster.objects.filter(id=int(tid), is_active=True).first()
            if not treatment:
                continue
            existing = TherapistTreatmentOmission.objects.filter(
                therapist=therapist,
                treatment=treatment,
                status__in=['pending', 'approved'],
                is_active=True
            ).first()
            if existing:
                already_omitted.append(treatment.therapy_name)
                continue

            om = TherapistTreatmentOmission.objects.create(
                therapist=therapist,
                treatment=treatment,
                reason=reason,
                status='pending',
                requested_by=request.user,
                batch_id=batch_id
            )
            created_records.append(om)
            _log_master_audit(
                request,
                'create',
                'TherapistTreatmentOmission',
                str(om.pk),
                f'Submitted omission request for {therapist.therapist_name} - {treatment.therapy_name} (Batch: {batch_id})'
            )
        except (ValueError, TypeError):
            continue

    if created_records:
        t_names = ", ".join(o.treatment.therapy_name for o in created_records[:4])
        if len(created_records) > 4:
            t_names += f" + {len(created_records) - 4} more"
        msg = f'Omission request for {len(created_records)} treatment(s) ({t_names}) submitted successfully for Admin & HR approval (Ref: {batch_id}).'
        messages.success(request, msg)
        if request.headers.get('x-requested-with') == 'XMLHttpRequest' or request.content_type == 'application/json':
            return JsonResponse({
                'success': True,
                'message': msg,
                'batch_id': batch_id,
                'count': len(created_records),
                'already_omitted': already_omitted
            })
    elif already_omitted:
        msg = f"Selected treatment(s) ({', '.join(already_omitted[:5])}) are already pending or approved for omission."
        messages.warning(request, msg)
        if request.headers.get('x-requested-with') == 'XMLHttpRequest' or request.content_type == 'application/json':
            return JsonResponse({'success': False, 'message': msg}, status=400)
    else:
        msg = "No valid treatments were selected."
        messages.error(request, msg)
        if request.headers.get('x-requested-with') == 'XMLHttpRequest' or request.content_type == 'application/json':
            return JsonResponse({'success': False, 'message': msg}, status=400)

    return redirect('therapist_master_update', pk=therapist.pk)


@login_required
def approve_therapist_treatment_omission_api(request, pk):
    """
    Approve a single therapist treatment omission request.
    Strictly Admin (GM) and HR.
    Once approved, the therapist will NOT be scheduled for this treatment.
    """
    if not can_approve_treatment_omission(request.user):
        msg = "Permission denied: Treatment omission approval can only be given by Admin (GM), HR, and Super Admin."
        if request.headers.get('x-requested-with') == 'XMLHttpRequest' or request.content_type == 'application/json':
            return JsonResponse({'success': False, 'message': msg}, status=403)
        try:
            messages.error(request, msg)
        except Exception:
            pass
        return redirect('therapist_treatment_omission_approvals')

    omission = get_object_or_404(TherapistTreatmentOmission, pk=pk)
    remarks = (request.POST.get('approval_remarks') or request.POST.get('remarks') or request.GET.get('approval_remarks') or request.GET.get('remarks') or '').strip()
    if not remarks and request.content_type == 'application/json':
        try:
            data = json.loads(request.body)
            remarks = (data.get('approval_remarks') or data.get('remarks') or '').strip()
        except Exception:
            pass

    from django.utils import timezone
    omission.status = 'approved'
    omission.approved_by = request.user
    omission.approved_at = timezone.now()
    if remarks:
        omission.approval_remarks = remarks
    omission.save()
    TherapistTreatmentOmission.objects.filter(
        therapist=omission.therapist,
        treatment=omission.treatment,
        status='rejected',
        is_active=True,
    ).exclude(pk=omission.pk).update(is_active=False)

    therapist = omission.therapist
    treatment = omission.treatment

    _log_master_audit(
        request,
        'update',
        'TherapistTreatmentOmission',
        str(omission.pk),
        f'Approved treatment omission for {therapist.therapist_name} - {treatment.therapy_name}'
    )

    success_msg = f'Omission of "{treatment.therapy_name}" for therapist "{therapist.therapist_name}" has been APPROVED. The therapist will not be scheduled for this treatment.'
    try:
        messages.success(request, success_msg)
    except Exception:
        pass

    if request.headers.get('x-requested-with') == 'XMLHttpRequest' or request.content_type == 'application/json':
        return JsonResponse({
            'success': True,
            'message': success_msg,
            'omission_id': omission.id,
            'status': omission.status
        })

    next_url = request.POST.get('next') or request.GET.get('next')
    if next_url:
        return redirect(next_url)
    return redirect('therapist_treatment_omission_approvals')


@login_required
def reject_therapist_treatment_omission_api(request, pk):
    """
    Reject a single therapist treatment omission request.
    Strictly Admin (GM) and HR.
    """
    if not can_approve_treatment_omission(request.user):
        msg = "Permission denied: Treatment omission rejection can only be given by Admin (GM), HR, and Super Admin."
        if request.headers.get('x-requested-with') == 'XMLHttpRequest' or request.content_type == 'application/json':
            return JsonResponse({'success': False, 'message': msg}, status=403)
        try:
            messages.error(request, msg)
        except Exception:
            pass
        return redirect('therapist_treatment_omission_approvals')

    omission = get_object_or_404(TherapistTreatmentOmission, pk=pk)
    remarks = (request.POST.get('approval_remarks') or request.POST.get('remarks') or request.GET.get('approval_remarks') or request.GET.get('remarks') or '').strip()
    if not remarks and request.content_type == 'application/json':
        try:
            data = json.loads(request.body)
            remarks = (data.get('approval_remarks') or data.get('remarks') or '').strip()
        except Exception:
            pass

    from django.utils import timezone
    omission.status = 'rejected'
    omission.approved_by = request.user
    omission.approved_at = timezone.now()
    if remarks:
        omission.approval_remarks = remarks
    omission.save()

    therapist = omission.therapist
    treatment = omission.treatment

    _log_master_audit(
        request,
        'update',
        'TherapistTreatmentOmission',
        str(omission.pk),
        f'Rejected treatment omission for {therapist.therapist_name} - {treatment.therapy_name}'
    )

    msg = f'Omission request of "{treatment.therapy_name}" for therapist "{therapist.therapist_name}" has been REJECTED.'
    try:
        messages.info(request, msg)
    except Exception:
        pass

    if request.headers.get('x-requested-with') == 'XMLHttpRequest' or request.content_type == 'application/json':
        return JsonResponse({
            'success': True,
            'message': msg,
            'omission_id': omission.id,
            'status': omission.status
        })

    next_url = request.POST.get('next') or request.GET.get('next')
    if next_url:
        return redirect(next_url)
    return redirect('therapist_treatment_omission_approvals')


@login_required
def delete_therapist_treatment_omission_api(request, pk):
    """
    Cancel or revoke a single treatment omission.
    """
    omission = get_object_or_404(TherapistTreatmentOmission, pk=pk)
    therapist_pk = omission.therapist_id
    treatment_name = omission.treatment.therapy_name
    therapist_name = omission.therapist.therapist_name

    omission.delete()

    _log_master_audit(
        request,
        'delete',
        'TherapistTreatmentOmission',
        str(pk),
        f'Deleted/revoked treatment omission for {therapist_name} - {treatment_name}'
    )

    msg = f'Omission for "{treatment_name}" removed. Therapist "{therapist_name}" is now eligible for scheduling this treatment.'
    try:
        messages.success(request, msg)
    except Exception:
        pass

    if request.headers.get('x-requested-with') == 'XMLHttpRequest' or request.content_type == 'application/json':
        return JsonResponse({'success': True, 'message': msg})

    next_url = request.POST.get('next') or request.GET.get('next')
    if next_url:
        return redirect(next_url)
    return redirect('therapist_master_update', pk=therapist_pk)


# =============================================================
# Batch / Single-Request Treatment Omission Actions (HR & Admin)
# =============================================================

@login_required
def approve_therapist_treatment_omission_batch_api(request, batch_id):
    """
    Approve all treatment omissions in a single request batch.
    Strictly Admin (GM) and HR.
    """
    if not can_approve_treatment_omission(request.user):
        msg = "Permission denied: Treatment omission approval can only be given by Admin (GM), HR, and Super Admin."
        if request.headers.get('x-requested-with') == 'XMLHttpRequest' or request.content_type == 'application/json':
            return JsonResponse({'success': False, 'message': msg}, status=403)
        messages.error(request, msg)
        return redirect('therapist_treatment_omission_approvals')

    remarks = (request.POST.get('approval_remarks') or request.POST.get('remarks') or request.GET.get('approval_remarks') or request.GET.get('remarks') or '').strip()
    if not remarks and request.content_type == 'application/json':
        try:
            data = json.loads(request.body)
            remarks = (data.get('approval_remarks') or data.get('remarks') or '').strip()
        except Exception:
            pass

    omissions = TherapistTreatmentOmission.objects.filter(batch_id=batch_id, status='pending')
    if not omissions.exists() and batch_id.isdigit():
        omissions = TherapistTreatmentOmission.objects.filter(pk=int(batch_id), status='pending')

    if not omissions.exists():
        msg = "No pending omission records found for this request."
        if request.headers.get('x-requested-with') == 'XMLHttpRequest' or request.content_type == 'application/json':
            return JsonResponse({'success': False, 'message': msg}, status=404)
        messages.warning(request, msg)
        return redirect('therapist_treatment_omission_approvals')

    from django.utils import timezone
    now = timezone.now()
    count = omissions.count()
    therapist = omissions.first().therapist

    for om in omissions:
        om.status = 'approved'
        om.approved_by = request.user
        om.approved_at = now
        if remarks:
            om.approval_remarks = remarks
        om.save()
        TherapistTreatmentOmission.objects.filter(
            therapist=om.therapist,
            treatment=om.treatment,
            status='rejected',
            is_active=True,
        ).exclude(pk=om.pk).update(is_active=False)
        _log_master_audit(
            request,
            'update',
            'TherapistTreatmentOmission',
            str(om.pk),
            f'Approved omission in batch {batch_id}: {om.therapist.therapist_name} - {om.treatment.therapy_name}'
        )

    msg = f'Omission request ({count} treatment(s)) for therapist "{therapist.therapist_name}" has been APPROVED. The therapist will not be scheduled for these treatments.'
    try:
        messages.success(request, msg)
    except Exception:
        pass

    if request.headers.get('x-requested-with') == 'XMLHttpRequest' or request.content_type == 'application/json':
        return JsonResponse({
            'success': True,
            'message': msg,
            'batch_id': batch_id,
            'count': count,
            'status': 'approved'
        })

    next_url = request.POST.get('next') or request.GET.get('next')
    if next_url:
        return redirect(next_url)
    return redirect('therapist_treatment_omission_approvals')


@login_required
def reject_therapist_treatment_omission_batch_api(request, batch_id):
    """
    Reject all treatment omissions in a single request batch.
    Strictly Admin (GM) and HR.
    """
    if not can_approve_treatment_omission(request.user):
        msg = "Permission denied: Treatment omission rejection can only be given by Admin (GM), HR, and Super Admin."
        if request.headers.get('x-requested-with') == 'XMLHttpRequest' or request.content_type == 'application/json':
            return JsonResponse({'success': False, 'message': msg}, status=403)
        try:
            messages.error(request, msg)
        except Exception:
            pass
        return redirect('therapist_treatment_omission_approvals')

    remarks = (request.POST.get('approval_remarks') or request.POST.get('remarks') or request.GET.get('approval_remarks') or request.GET.get('remarks') or '').strip()
    if not remarks and request.content_type == 'application/json':
        try:
            data = json.loads(request.body)
            remarks = (data.get('approval_remarks') or data.get('remarks') or '').strip()
        except Exception:
            pass

    omissions = TherapistTreatmentOmission.objects.filter(batch_id=batch_id, status='pending')
    if not omissions.exists() and batch_id.isdigit():
        omissions = TherapistTreatmentOmission.objects.filter(pk=int(batch_id), status='pending')

    if not omissions.exists():
        msg = "No pending omission records found for this request."
        if request.headers.get('x-requested-with') == 'XMLHttpRequest' or request.content_type == 'application/json':
            return JsonResponse({'success': False, 'message': msg}, status=404)
        try:
            messages.warning(request, msg)
        except Exception:
            pass
        return redirect('therapist_treatment_omission_approvals')

    from django.utils import timezone
    now = timezone.now()
    count = omissions.count()
    therapist = omissions.first().therapist

    for om in omissions:
        om.status = 'rejected'
        om.approved_by = request.user
        om.approved_at = now
        if remarks:
            om.approval_remarks = remarks
        om.save()
        _log_master_audit(
            request,
            'update',
            'TherapistTreatmentOmission',
            str(om.pk),
            f'Rejected omission in batch {batch_id}: {om.therapist.therapist_name} - {om.treatment.therapy_name}'
        )

    msg = f'Omission request ({count} treatment(s)) for therapist "{therapist.therapist_name}" has been REJECTED.'
    try:
        messages.info(request, msg)
    except Exception:
        pass

    if request.headers.get('x-requested-with') == 'XMLHttpRequest' or request.content_type == 'application/json':
        return JsonResponse({
            'success': True,
            'message': msg,
            'batch_id': batch_id,
            'count': count,
            'status': 'rejected'
        })

    next_url = request.POST.get('next') or request.GET.get('next')
    if next_url:
        return redirect(next_url)
    return redirect('therapist_treatment_omission_approvals')


@login_required
def delete_therapist_treatment_omission_batch_api(request, batch_id):
    """
    Cancel or revoke all omissions in a single request batch.
    """
    import urllib.parse
    clean_batch_id = urllib.parse.unquote(str(batch_id).strip())

    omissions = TherapistTreatmentOmission.objects.filter(batch_id=clean_batch_id)
    if not omissions.exists() and clean_batch_id.isdigit():
        single_om = TherapistTreatmentOmission.objects.filter(pk=int(clean_batch_id)).first()
        if single_om:
            if single_om.batch_id:
                omissions = TherapistTreatmentOmission.objects.filter(batch_id=single_om.batch_id)
            else:
                from datetime import timedelta
                time_window = timedelta(minutes=2)
                omissions = TherapistTreatmentOmission.objects.filter(
                    therapist=single_om.therapist,
                    reason=single_om.reason,
                    created_at__gte=single_om.created_at - time_window,
                    created_at__lte=single_om.created_at + time_window,
                    batch_id__isnull=True
                )
    elif not omissions.exists() and clean_batch_id.startswith('LEGACY_'):
        parts = clean_batch_id.split('_')
        if len(parts) >= 3 and parts[1].isdigit():
            th_id = int(parts[1])
            time_str = parts[2]
            omissions = TherapistTreatmentOmission.objects.filter(therapist_id=th_id, batch_id__isnull=True)
            if time_str and len(time_str) >= 12:
                import datetime
                try:
                    target_time = datetime.datetime.strptime(time_str[:12], '%Y%m%d%H%M')
                    from datetime import timedelta
                    omissions = omissions.filter(
                        created_at__gte=target_time - timedelta(minutes=2),
                        created_at__lte=target_time + timedelta(minutes=2)
                    )
                except Exception:
                    pass

    if not omissions.exists():
        msg = "No omission records found for this request (it may have already been cancelled or removed)."
        if request.headers.get('x-requested-with') == 'XMLHttpRequest' or request.content_type == 'application/json':
            return JsonResponse({'success': False, 'message': msg}, status=404)
        try:
            messages.warning(request, msg)
        except Exception:
            pass
        return redirect('therapist_treatment_omission_approvals')

    status_filter = (request.POST.get('status') or request.GET.get('status') or '').strip().lower()
    if status_filter in ('pending', 'approved', 'rejected'):
        omissions = omissions.filter(status=status_filter)
        if not omissions.exists():
            msg = "No matching omission records found for this status."
            if request.headers.get('x-requested-with') == 'XMLHttpRequest' or request.content_type == 'application/json':
                return JsonResponse({'success': False, 'message': msg}, status=404)
            try:
                messages.warning(request, msg)
            except Exception:
                pass
            return redirect('therapist_treatment_omission_approvals')

    therapist = omissions.first().therapist
    therapist_pk = therapist.pk
    count = omissions.count()

    for om in omissions:
        _log_master_audit(
            request,
            'delete',
            'TherapistTreatmentOmission',
            str(om.pk),
            f'Deleted/cancelled treatment omission in batch {clean_batch_id}: {therapist.therapist_name} - {om.treatment.therapy_name}'
        )
    omissions.delete()

    msg = f'Omission request ({count} treatment(s)) for therapist "{therapist.therapist_name}" has been cancelled/removed.'
    try:
        messages.success(request, msg)
    except Exception:
        pass

    if request.headers.get('x-requested-with') == 'XMLHttpRequest' or request.content_type == 'application/json':
        return JsonResponse({'success': True, 'message': msg, 'count': count})

    next_url = request.POST.get('next') or request.GET.get('next')
    if next_url:
        return redirect(next_url)
    referer = request.META.get('HTTP_REFERER', '')
    if 'treatment-omission' in referer:
        return redirect('therapist_treatment_omission_approvals')
    return redirect('therapist_master_update', pk=therapist_pk)


@login_required
def revoke_all_therapist_treatment_omissions_api(request, pk):
    """
    Cancel or revoke all approved treatment omissions for a therapist.
    """
    therapist = get_object_or_404(TherapistMaster, pk=pk)
    omissions = TherapistTreatmentOmission.objects.filter(
        therapist=therapist,
        status='approved',
        is_active=True
    )
    count = omissions.count()
    if count == 0:
        try:
            messages.info(request, f'No active approved treatment omissions found for therapist "{therapist.therapist_name}".')
        except Exception:
            pass
    else:
        for om in omissions:
            _log_master_audit(
                request,
                'delete',
                'TherapistTreatmentOmission',
                str(om.pk),
                f'Revoked omission: {therapist.therapist_name} - {om.treatment.therapy_name}'
            )
        omissions.delete()
        try:
            messages.success(request, f'All {count} approved treatment omission(s) revoked for therapist "{therapist.therapist_name}". The therapist is now eligible for scheduling all treatments.')
        except Exception:
            pass

    next_url = request.POST.get('next') or request.GET.get('next')
    if next_url:
        return redirect(next_url)
    return redirect('therapist_master_update', pk=therapist.pk)


@login_required
def therapist_treatment_omission_approvals_view(request):
    """
    Dedicated dashboard view for Admin (GM) and HR to review, approve, and manage treatment omissions.
    Considers all treatments requested together for a therapist as a single request.
    """
    if not can_approve_treatment_omission(request.user):
        messages.error(request, "Permission denied: Treatment omission approvals can only be accessed by Admin (GM), HR, and Super Admin.")
        return redirect('therapist_master_manage')

    pending_list = TherapistTreatmentOmission.objects.filter(status='pending', is_active=True).select_related(
        'therapist', 'therapist__therapist_grade', 'treatment', 'requested_by'
    ).order_by('-created_at')

    pending_requests = group_omissions_by_request(pending_list)

    approved_list = TherapistTreatmentOmission.objects.filter(status='approved', is_active=True).select_related(
        'therapist', 'therapist__therapist_grade', 'treatment', 'approved_by', 'requested_by'
    ).order_by('-approved_at', 'therapist__therapist_name')

    approved_requests = group_omissions_by_request(approved_list)

    history_list = TherapistTreatmentOmission.objects.exclude(status='pending').select_related(
        'therapist', 'therapist__therapist_grade', 'treatment', 'approved_by', 'requested_by'
    ).order_by('-updated_at')[:200]

    history_requests = group_omissions_by_request(history_list)

    therapists_with_omissions_count = TherapistMaster.objects.filter(
        treatment_omissions__status='approved',
        treatment_omissions__is_active=True
    ).distinct().count()

    context = {
        'pending_requests': pending_requests,
        'pending_requests_count': len(pending_requests),
        'pending_treatments_count': pending_list.count(),
        'pending_count': len(pending_requests),
        'pending_list': pending_list,
        'approved_requests': approved_requests,
        'approved_requests_count': len(approved_requests),
        'approved_treatments_count': approved_list.count(),
        'approved_count': len(approved_requests),
        'approved_list': approved_list,
        'history_requests': history_requests,
        'history_list': history_list,
        'therapists_with_omissions_count': therapists_with_omissions_count,
    }
    return render(request, 'masters/therapist_treatment_omission_approvals.html', context)

@login_required
def export_master_excel(request, master_type):
    """Export any master table to a styled Excel (.xlsx) workbook with RBAC checks."""
    if not _has_master_type_access(request.user, master_type):
        return HttpResponseForbidden("Access Denied: You do not have permission to export this master.")

    try:
        from .excel_export import build_master_excel

        filename, xlsx_bytes, row_count = build_master_excel(master_type)
    except ValueError:
        return HttpResponse("Invalid master type.", status=400)
    except ImportError:
        return HttpResponse(
            "openpyxl is required for Excel export. Please install it: pip install openpyxl",
            status=500,
        )

    _log_master_audit(
        request,
        'export',
        master_type,
        '',
        f'Exported {master_type} master to Excel ({row_count} rows)',
    )

    response = HttpResponse(
        xlsx_bytes,
        content_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
    )
    response['Content-Disposition'] = f'attachment; filename="{filename}"'
    return response


@login_required
@_master_module_access('therapist_master_manage')
def therapist_master_export_excel(request):
    """Export all therapist master data to Excel (backward-compatible endpoint)."""
    return export_master_excel(request, 'therapist')

@login_required
def download_master_template(request, master_type):
    """Download example Excel template for bulk upload"""
    if not _has_master_type_access(request.user, master_type):
        return HttpResponseForbidden("Access Denied: You do not have permission to access this master.")
    try:
        master_type = master_type.lower()
        
        # Define template data for each master type
        template_data = {}
        
        if master_type == 'therapy' or master_type == 'therapymaster':
            template_data = {
                'columns': ['therapy_code', 'therapy_name', 'therapy_group', 'therapy_category', 
                           'therapy_duration', 'bathing_required', 'treatment_room_required', 
                           'cost_of_therapy', 'patient_type', 'no_of_super_senior_therapist',
                           'no_of_senior_therapist', 'no_of_junior_therapist', 'no_of_trainee_therapist', 'is_active'],
                'example_rows': [
                    ['THEB001', 'Abhyanga', 'Panchakarma', 'Medium', '45 min', 'Yes', 'Yes', '500.00', 'IP', 1, 0, 0, 0, 'true'],
                    ['THEB002', 'Dhara', 'Panchakarma', 'Hard', '60 min', 'Yes', 'Yes', '800.00', 'IP', 0, 1, 1, 0, 'true'],
                ]
            }
        elif master_type == 'item' or master_type == 'itemmaster':
            template_data = {
                'columns': ['item_name', 'item_group', 'umo', 'min_quantity', 'max_quantity', 'procured_from', 'is_active'],
                'example_rows': [
                    ['Sesame Oil', 'Oil', 'ml', 10, 100, 'IP Pharmacy', 'true'],
                    ['Turmeric Powder', 'Herb', 'gm', 5, 50, 'Kashaya Room', 'true'],
                ]
            }
        elif master_type == 'slot' or master_type == 'slotmaster':
            template_data = {
                'columns': ['slot_number', 'slot_time', 'slot_name', 'is_active'],
                'example_rows': [
                    [1, '08:00:00', 'Morning Slot', 'true'],
                    [2, '10:00:00', 'Mid Morning Slot', 'true'],
                ]
            }
        elif master_type == 'ingredient' or master_type == 'ingredientmaster':
            template_data = {
                'columns': ['ingredient_name', 'description', 'is_active'],
                'example_rows': [
                    ['Turmeric', 'Anti-inflammatory herb', 'true'],
                    ['Ginger', 'Digestive aid', 'true'],
                ]
            }
        elif master_type == 'treatmentroom' or master_type == 'treatment_room':
            template_data = {
                'columns': ['room_no', 'floor', 'description', 'tr_code', 'is_active'],
                'example_rows': [
                    ['TR001', 'Ground Floor', 'Therapy Room 1', 'TR001', 'true'],
                    ['TR002', 'First Floor', 'Therapy Room 2', 'TR002', 'true'],
                ]
            }
        elif master_type == 'procured':
            template_data = {
                'columns': ['name', 'is_active'],
                'example_rows': [
                    ['IP Pharmacy', 'true'],
                    ['Kashaya Room', 'true'],
                ]
            }
        elif master_type == 'oilclass' or master_type == 'oil_class':
            template_data = {
                'columns': ['name', 'is_active'],
                'example_rows': [
                    ['Sesame Oil (Tila Taila)', 'true'],
                    ['Coconut Oil (Narikela Taila)', 'true'],
                ]
            }
        elif master_type == 'usagetype' or master_type == 'usage_type':
            template_data = {
                'columns': ['name', 'is_active'],
                'example_rows': [
                    ['Internal (IP Use)', 'true'],
                    ['Dispensed (OP Use)', 'true'],
                ]
            }
        elif master_type == 'prescriptiontime' or master_type == 'prescription_time':
            template_data = {
                'columns': ['name', 'is_active'],
                'example_rows': [
                    ['8 AM', 'true'],
                    ['12 PM', 'true'],
                ]
            }
        elif master_type == 'prescriptionscope' or master_type == 'prescription_scope':
            template_data = {
                'columns': ['name', 'is_active'],
                'example_rows': [
                    ['Internal', 'true'],
                    ['External', 'true'],
                ]
            }
        elif master_type == 'unitno' or master_type == 'unit_no':
            template_data = {
                'columns': ['unit_name', 'is_active'],
                'example_rows': [
                    ['ml', 'true'],
                    ['gm', 'true'],
                ]
            }
        elif master_type == 'nursetreatment' or master_type == 'nurse_treatment':
            template_data = {
                'columns': ['treatment_code', 'name', 'number_of_nurse_required', 'is_active'],
                'example_rows': [
                    ['NT001', 'Nurse Treatment 1', 2, 'true'],
                    ['NT002', 'Nurse Treatment 2', 1, 'true'],
                ]
            }
        elif master_type == 'nursemaster' or master_type == 'nurse_master':
            template_data = {
                'columns': ['nurse_code', 'nurse_name', 'designation', 'is_active'],
                'example_rows': [
                    ['NUR001', 'Nurse Name 1', 'Senior Nurse', 'true'],
                    ['NUR002', 'Nurse Name 2', 'Staff Nurse', 'true'],
                ]
            }
        elif master_type == 'prescriptionusage' or master_type == 'prescription_usage':
            template_data = {
                'columns': ['name', 'is_active'],
                'example_rows': [
                    ['Internal Use', 'true'],
                    ['External Use', 'true'],
                ]
            }
        elif master_type == 'therapist' or master_type == 'therapistmaster':
            template_data = {
                'columns': ['therapist_code', 'therapist_name', 'employee_code', 'therapist_gender', 'is_bathing_therapist', 'is_active'],
                'example_rows': [
                    ['THR001', 'Therapist Name 1', 'EMP001', 'Male', 'true', 'true'],
                    ['THR002', 'Therapist Name 2', 'EMP002', 'Female', 'false', 'true'],
                ]
            }
        else:
            messages.error(request, f'Unknown master type: {master_type}')
            return redirect('master_management_dashboard')
        
        # Create DataFrame
        df = pd.DataFrame(template_data['example_rows'], columns=template_data['columns'])
        
        # Create Excel file in memory
        output = BytesIO()
        with pd.ExcelWriter(output, engine='openpyxl') as writer:
            df.to_excel(writer, sheet_name='Template', index=False)
            
            # Get the workbook and worksheet
            workbook = writer.book
            worksheet = writer.sheets['Template']
            
            # Auto-adjust column widths
            from openpyxl.utils import get_column_letter
            from openpyxl.styles import Font, PatternFill, Alignment
            
            # Style header row
            header_fill = PatternFill(start_color="366092", end_color="366092", fill_type="solid")
            header_font = Font(bold=True, color="FFFFFF")
            
            for idx, col in enumerate(template_data['columns'], 1):
                col_letter = get_column_letter(idx)
                cell = worksheet[f'{col_letter}1']
                cell.fill = header_fill
                cell.font = header_font
                cell.alignment = Alignment(horizontal='center', vertical='center')
                
                # Set column width
                max_length = max(
                    df[col].astype(str).map(len).max() if len(df) > 0 else 0,
                    len(col)
                ) + 2
                worksheet.column_dimensions[col_letter].width = min(max_length, 50)
        
        # Prepare response
        output.seek(0)
        response = HttpResponse(
            output.read(),
            content_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet'
        )
        filename = f'{master_type}_template.xlsx'
        response['Content-Disposition'] = f'attachment; filename="{filename}"'
        
        return response
        
    except Exception as e:
        messages.error(request, f'Error generating template: {str(e)}')
        import traceback
        traceback.print_exc()
        return redirect('master_management_dashboard')

@login_required
@require_http_methods(["POST"])
def bulk_upload_master(request):
    """Bulk upload master data from Excel file"""
    try:
        if 'excel_file' not in request.FILES:
            return JsonResponse({'success': False, 'error': 'No file uploaded'}, status=400)
        
        excel_file = request.FILES['excel_file']
        master_type = request.POST.get('master_type', '').lower()
        if not _has_master_type_access(request.user, master_type):
            return JsonResponse({'success': False, 'error': 'Access denied: You do not have permission to upload data for this master.'}, status=403)
        
        # Validate file extension
        if not excel_file.name.endswith(('.xlsx', '.xls')):
            return JsonResponse({'success': False, 'error': 'Invalid file format. Please upload .xlsx or .xls file.'}, status=400)
        
        # Read Excel file
        try:
            df = pd.read_excel(excel_file, sheet_name=0)
        except Exception as e:
            return JsonResponse({'success': False, 'error': f'Error reading Excel file: {str(e)}'}, status=400)
        
        if df.empty:
            return JsonResponse({'success': False, 'error': 'Excel file is empty'}, status=400)
        
        # Normalize column names (lowercase, strip spaces, replace spaces/underscores)
        df.columns = df.columns.str.lower().str.strip().str.replace(' ', '_').str.replace('-', '_')
        
        created_count = 0
        updated_count = 0
        error_count = 0
        errors = []
        
        # Process based on master type
        with transaction.atomic():
            if master_type == 'therapymaster' or master_type == 'therapy':
                # Required columns: all except therapy_group
                required_cols = ['therapy_code', 'therapy_name', 'therapy_category', 'therapy_duration',
                                 'bathing_required', 'treatment_room_required', 'cost_of_therapy', 'patient_type']
                missing_cols = [c for c in required_cols if c not in df.columns]
                if missing_cols:
                    return JsonResponse({'success': False, 'error': f'Required columns missing: {", ".join(missing_cols)}'}, status=400)
                
                for idx, row in df.iterrows():
                    try:
                        therapy_code = str(row.get('therapy_code', '')).strip()
                        therapy_name = str(row.get('therapy_name', '')).strip()
                        therapy_category = str(row.get('therapy_category', '')).strip()
                        therapy_duration = str(row.get('therapy_duration', '')).strip()
                        bathing_required = str(row.get('bathing_required', '')).strip()
                        treatment_room_required = str(row.get('treatment_room_required', '')).strip()
                        cost_val = row.get('cost_of_therapy')
                        cost_provided = cost_val is not None and cost_val != ''
                        patient_type = str(row.get('patient_type', '')).strip()
                        
                        if not therapy_code or not therapy_name or not therapy_category or not therapy_duration or not bathing_required or not treatment_room_required or not cost_provided or not patient_type:
                            missing = []
                            if not therapy_code: missing.append('therapy_code')
                            if not therapy_name: missing.append('therapy_name')
                            if not therapy_category: missing.append('therapy_category')
                            if not therapy_duration: missing.append('therapy_duration')
                            if not bathing_required: missing.append('bathing_required')
                            if not treatment_room_required: missing.append('treatment_room_required')
                            if not cost_provided: missing.append('cost_of_therapy')
                            if not patient_type: missing.append('patient_type')
                            error_count += 1
                            errors.append(f'Row {idx+2}: Missing required fields ({", ".join(missing)})')
                            continue
                        
                        # Parse boolean fields
                        is_active = _parse_boolean(row.get('is_active', True))
                        
                        # Handle therapy_group as ForeignKey
                        therapy_group_name = str(row.get('therapy_group', '')).strip()
                        therapy_group_obj = None
                        if therapy_group_name:
                            try:
                                therapy_group_obj = TherapyGroup.objects.get(name=therapy_group_name)
                            except TherapyGroup.DoesNotExist:
                                pass
                        
                        # Get or create
                        therapy, created = TherapyMaster.objects.get_or_create(
                            therapy_code=therapy_code,
                            defaults={
                                'therapy_name': therapy_name,
                                'therapy_group': therapy_group_obj,
                                'therapy_category': therapy_category,
                                'therapy_duration': therapy_duration,
                                'bathing_required': bathing_required,
                                'treatment_room_required': treatment_room_required,
                                'cost_of_therapy': _parse_decimal(row.get('cost_of_therapy')) or 0,
                                'patient_type': patient_type if patient_type in ('IP', 'OP') else 'IP',
                                'no_of_super_senior_therapist': _parse_int(row.get('no_of_super_senior_therapist', 0)),
                                'no_of_senior_therapist': _parse_int(row.get('no_of_senior_therapist', 0)),
                                'no_of_junior_therapist': _parse_int(row.get('no_of_junior_therapist', 0)),
                                'no_of_trainee_therapist': _parse_int(row.get('no_of_trainee_therapist', 0)),
                                'total_no_of_therapist': _parse_int(row.get('total_no_of_therapist', 0)),
                                'is_active': is_active,
                            }
                        )
                        
                        if not created:
                            old_cat = (therapy.therapy_category or '').strip()
                            # Update existing
                            therapy.therapy_name = therapy_name
                            therapy.therapy_group = therapy_group_obj
                            therapy.therapy_category = therapy_category
                            therapy.therapy_duration = therapy_duration
                            therapy.bathing_required = bathing_required
                            therapy.treatment_room_required = treatment_room_required
                            therapy.cost_of_therapy = _parse_decimal(row.get('cost_of_therapy')) or 0
                            therapy.patient_type = patient_type if patient_type in ('IP', 'OP') else 'IP'
                            therapy.no_of_super_senior_therapist = _parse_int(row.get('no_of_super_senior_therapist', 0))
                            therapy.no_of_senior_therapist = _parse_int(row.get('no_of_senior_therapist', 0))
                            therapy.no_of_junior_therapist = _parse_int(row.get('no_of_junior_therapist', 0))
                            therapy.no_of_trainee_therapist = _parse_int(row.get('no_of_trainee_therapist', 0))
                            therapy.total_no_of_therapist = _parse_int(row.get('total_no_of_therapist', 0))
                            therapy.is_active = is_active
                            therapy.save()
                            updated_count += 1
                            if old_cat.lower() == 'hard' and (therapy_category or '').strip().lower() != 'hard':
                                try:
                                    from allocation_engine.scheduling.hard_conflict_recovery import (
                                        retry_hard_conflict_bookings_for_therapy_downgrade,
                                    )
                                    retry_hard_conflict_bookings_for_therapy_downgrade(
                                        therapy_code=therapy.therapy_code,
                                        therapy_name=therapy.therapy_name,
                                    )
                                except Exception as _retry_err:
                                    print(f"[HARD CONFLICT RECOVERY] Error after Excel therapy update: {_retry_err}")
                        else:
                            created_count += 1
                    except Exception as e:
                        error_count += 1
                        errors.append(f'Row {idx+2}: {str(e)}')
            
            elif master_type == 'itemmaster' or master_type == 'item':
                if 'item_name' not in df.columns:
                    return JsonResponse({'success': False, 'error': 'Required column missing: item_name'}, status=400)
                
                for idx, row in df.iterrows():
                    try:
                        item_name = str(row.get('item_name', '')).strip()
                        
                        if not item_name:
                            error_count += 1
                            errors.append(f'Row {idx+2}: Missing required field (item_name)')
                            continue
                        
                        is_active = _parse_boolean(row.get('is_active', True))
                        
                        # Handle item_group as ForeignKey
                        item_group_name = str(row.get('item_group', '')).strip()
                        item_group_obj = None
                        if item_group_name:
                            try:
                                item_group_obj = ItemGroup.objects.get(name=item_group_name)
                            except ItemGroup.DoesNotExist:
                                pass
                        
                        # Handle umo as ForeignKey
                        umo_name = str(row.get('umo', '')).strip()
                        umo_obj = None
                        if umo_name:
                            try:
                                umo_obj = UnitNo.objects.get(unit_name=umo_name)
                            except UnitNo.DoesNotExist:
                                pass
                        
                        # Handle procured_from as ForeignKey
                        procured_from_name = str(row.get('procured_from', '')).strip()
                        procured_from_obj = None
                        if procured_from_name:
                            try:
                                procured_from_obj = Procured.objects.get(name=procured_from_name)
                            except Procured.DoesNotExist:
                                pass
                        
                        # Logic: Check if item_code provided exists
                        input_code = str(row.get('item_code', '')).strip()
                        item = None
                        if input_code:
                            try:
                                item = ItemMaster.objects.get(item_code=input_code)
                            except ItemMaster.DoesNotExist:
                                item = None
                                
                        if item:
                            # Update existing
                            item.item_name = item_name
                            item.item_group = item_group_obj
                            item.umo = umo_obj
                            item.min_quantity = _parse_int(row.get('min_quantity'), None)
                            item.max_quantity = _parse_int(row.get('max_quantity'), None)
                            item.procured_from = procured_from_obj
                            item.is_active = is_active
                            item.save()
                            updated_count += 1
                        else:
                            # Create new with AUTO GEN code (NUMERIC)
                            new_code = generate_numeric_code(ItemMaster, 'item_code')
                            ItemMaster.objects.create(
                                item_code=new_code,
                                item_name=item_name,
                                item_group=item_group_obj,
                                umo=umo_obj,
                                min_quantity=_parse_int(row.get('min_quantity'), None),
                                max_quantity=_parse_int(row.get('max_quantity'), None),
                                procured_from=procured_from_obj,
                                is_active=is_active
                            )
                            created_count += 1

                    except Exception as e:
                        error_count += 1
                        errors.append(f'Row {idx+2}: {str(e)}')

            
            elif master_type == 'slotmaster' or master_type == 'slot':
                if 'slot_time' not in df.columns:
                    return JsonResponse({'success': False, 'error': 'Required column missing: slot_time'}, status=400)
                
                for idx, row in df.iterrows():
                    try:
                        input_slot_number = _parse_int(row.get('slot_number'))
                        slot_time_str = str(row.get('slot_time', '')).strip()
                        
                        if not slot_time_str:
                            error_count += 1
                            errors.append(f'Row {idx+2}: Missing required field (slot_time)')
                            continue
                        
                        # Parse time
                        try:
                            from datetime import datetime as dt
                            if isinstance(slot_time_str, str):
                                slot_time = dt.strptime(slot_time_str, '%H:%M:%S').time()
                            else:
                                slot_time = slot_time_str
                        except:
                            try:
                                slot_time = dt.strptime(slot_time_str, '%H:%M').time()
                            except:
                                error_count += 1
                                errors.append(f'Row {idx+2}: Invalid time format for slot_time')
                                continue
                        
                        is_active = _parse_boolean(row.get('is_active', True))
                        slot_name = str(row.get('slot_name', '')).strip() or None
                        
                        slot = None
                        if input_slot_number is not None and input_slot_number != 0:
                             try:
                                 slot = SlotMaster.objects.get(slot_number=input_slot_number)
                             except SlotMaster.DoesNotExist:
                                 slot = None
                        
                        if slot:
                            # Update existing
                            slot.slot_time = slot_time
                            slot.slot_name = slot_name
                            slot.is_active = is_active
                            slot.save()
                            updated_count += 1
                        else:
                            # Create new with MAX + 1
                            max_val = SlotMaster.objects.aggregate(Max('slot_number'))['slot_number__max']
                            next_val = (max_val or 0) + 1
                            SlotMaster.objects.create(
                                slot_number=next_val,
                                slot_time=slot_time,
                                slot_name=slot_name,
                                is_active=is_active
                            )
                            created_count += 1

                    except Exception as e:
                        error_count += 1
                        errors.append(f'Row {idx+2}: {str(e)}')

            
            elif master_type == 'ingredientmaster' or master_type == 'ingredient':
                for idx, row in df.iterrows():
                    try:
                        ingredient_name = str(row.get('ingredient_name', '')).strip()
                        
                        if not ingredient_name:
                            error_count += 1
                            errors.append(f'Row {idx+2}: Missing required field (ingredient_name)')
                            continue
                        
                        # Auto-generate code if not provided
                        ingredient_code = str(row.get('ingredient_code', '')).strip()
                        if not ingredient_code:
                            # Generate code
                            existing_codes = IngredientMaster.objects.filter(
                                ingredient_code__startswith='ING'
                            ).values_list('ingredient_code', flat=True)
                            
                            max_number = 0
                            for code in existing_codes:
                                try:
                                    number_part = int(code.replace('ING', ''))
                                    if number_part > max_number:
                                        max_number = number_part
                                except:
                                    continue
                            
                            next_number = max_number + 1
                            if next_number > 999:
                                error_count += 1
                                errors.append(f'Row {idx+2}: Maximum ingredient code limit reached')
                                continue
                            
                            ingredient_code = f"ING{next_number:03d}"
                        
                        is_active = _parse_boolean(row.get('is_active', True))
                        
                        ingredient, created = IngredientMaster.objects.get_or_create(
                            ingredient_code=ingredient_code,
                            defaults={
                                'ingredient_name': ingredient_name,
                                'description': str(row.get('description', '')).strip() or None,
                                'is_active': is_active,
                            }
                        )
                        
                        if not created:
                            ingredient.ingredient_name = ingredient_name
                            ingredient.description = str(row.get('description', '')).strip() or None
                            ingredient.is_active = is_active
                            ingredient.save()
                            updated_count += 1
                        else:
                            created_count += 1
                    except Exception as e:
                        error_count += 1
                        errors.append(f'Row {idx+2}: {str(e)}')
            
            elif master_type == 'treatmentroom' or master_type == 'treatment_room':
                # room_no is PK, but we might check floor/desc if needed
                # Actually user wants auto-gen for NEW.
                # So we don't require room_no in Excel, but if it's there we use it for update.
                
                for idx, row in df.iterrows():
                    try:
                        # Required if creating new? No, we auto-gen.
                        # But we need some data to create a room. Floor/Desc?
                        floor = str(row.get('floor', '')).strip() or None
                        
                        # Logic: Look for room_no
                        input_room_no = str(row.get('room_no', '')).strip()
                        room = None
                        if input_room_no:
                            try:
                                room = TreatmentRoom.objects.get(room_no=input_room_no)
                            except TreatmentRoom.DoesNotExist:
                                room = None
                        
                        if room:
                             # Update
                             room.floor = floor
                             room.description = str(row.get('description', '')).strip() or None
                             room.tr_code = str(row.get('tr_code', '')).strip() or None
                             room.is_active = _parse_boolean(row.get('is_active', True))
                             room.save()
                             updated_count += 1
                        else:
                             # Create new with TR code
                             new_no = generate_unique_code('TR', TreatmentRoom, 'room_no')
                             TreatmentRoom.objects.create(
                                 room_no=new_no,
                                 floor=floor,
                                 description=str(row.get('description', '')).strip() or None,
                                 tr_code=str(row.get('tr_code', '')).strip() or None,
                                 is_active=_parse_boolean(row.get('is_active', True))
                             )
                             created_count += 1
                             
                    except Exception as e:
                        error_count += 1
                        errors.append(f'Row {idx+2}: {str(e)}')

            
            elif master_type == 'procured':
                if 'name' not in df.columns:
                    return JsonResponse({'success': False, 'error': 'Required column missing: name'}, status=400)
                
                for idx, row in df.iterrows():
                    try:
                        name = str(row.get('name', '')).strip()
                        
                        if not name:
                            error_count += 1
                            errors.append(f'Row {idx+2}: Missing required field (name)')
                            continue
                        
                        is_active = _parse_boolean(row.get('is_active', True))
                        
                        procured, created = Procured.objects.get_or_create(
                            name=name,
                            defaults={'is_active': is_active}
                        )
                        
                        if not created:
                            procured.is_active = is_active
                            procured.save()
                            updated_count += 1
                        else:
                            created_count += 1
                    except Exception as e:
                        error_count += 1
                        errors.append(f'Row {idx+2}: {str(e)}')
            
            elif master_type == 'oilclass' or master_type == 'oil_class':
                if 'name' not in df.columns:
                    return JsonResponse({'success': False, 'error': 'Required column missing: name'}, status=400)
                
                for idx, row in df.iterrows():
                    try:
                        name = str(row.get('name', '')).strip()
                        
                        if not name:
                            error_count += 1
                            errors.append(f'Row {idx+2}: Missing required field (name)')
                            continue
                        
                        is_active = _parse_boolean(row.get('is_active', True))
                        
                        oil_class, created = OilClass.objects.get_or_create(
                            name=name,
                            defaults={'is_active': is_active}
                        )
                        
                        if not created:
                            oil_class.is_active = is_active
                            oil_class.save()
                            updated_count += 1
                        else:
                            created_count += 1
                    except Exception as e:
                        error_count += 1
                        errors.append(f'Row {idx+2}: {str(e)}')
            
            elif master_type == 'usagetype' or master_type == 'usage_type':
                if 'name' not in df.columns:
                    return JsonResponse({'success': False, 'error': 'Required column missing: name'}, status=400)
                
                for idx, row in df.iterrows():
                    try:
                        name = str(row.get('name', '')).strip()
                        
                        if not name:
                            error_count += 1
                            errors.append(f'Row {idx+2}: Missing required field (name)')
                            continue
                        
                        is_active = _parse_boolean(row.get('is_active', True))
                        
                        usage_type, created = UsageType.objects.get_or_create(
                            name=name,
                            defaults={'is_active': is_active}
                        )
                        
                        if not created:
                            usage_type.is_active = is_active
                            usage_type.save()
                            updated_count += 1
                        else:
                            created_count += 1
                    except Exception as e:
                        error_count += 1
                        errors.append(f'Row {idx+2}: {str(e)}')
            
            elif master_type == 'prescriptiontime' or master_type == 'prescription_time':
                if 'name' not in df.columns:
                    return JsonResponse({'success': False, 'error': 'Required column missing: name'}, status=400)
                
                for idx, row in df.iterrows():
                    try:
                        name = str(row.get('name', '')).strip()
                        
                        if not name:
                            error_count += 1
                            errors.append(f'Row {idx+2}: Missing required field (name)')
                            continue
                        
                        is_active = _parse_boolean(row.get('is_active', True))
                        
                        pres_time, created = PrescriptionTime.objects.get_or_create(
                            name=name,
                            defaults={'is_active': is_active}
                        )
                        
                        if not created:
                            pres_time.is_active = is_active
                            pres_time.save()
                            updated_count += 1
                        else:
                            created_count += 1
                    except Exception as e:
                        error_count += 1
                        errors.append(f'Row {idx+2}: {str(e)}')
            
            elif master_type == 'prescriptionscope' or master_type == 'prescription_scope':
                if 'name' not in df.columns:
                    return JsonResponse({'success': False, 'error': 'Required column missing: name'}, status=400)
                
                for idx, row in df.iterrows():
                    try:
                        name = str(row.get('name', '')).strip()
                        
                        if not name:
                            error_count += 1
                            errors.append(f'Row {idx+2}: Missing required field (name)')
                            continue
                        
                        is_active = _parse_boolean(row.get('is_active', True))
                        
                        pres_scope, created = PrescriptionScope.objects.get_or_create(
                            name=name,
                            defaults={'is_active': is_active}
                        )
                        
                        if not created:
                            pres_scope.is_active = is_active
                            pres_scope.save()
                            updated_count += 1
                        else:
                            created_count += 1
                    except Exception as e:
                        error_count += 1
                        errors.append(f'Row {idx+2}: {str(e)}')
            
            elif master_type == 'unitno' or master_type == 'unit_no':
                if 'unit_name' not in df.columns:
                    return JsonResponse({'success': False, 'error': 'Required column missing: unit_name'}, status=400)
                
                for idx, row in df.iterrows():
                    try:
                        unit_name = str(row.get('unit_name', '')).strip()
                        
                        if not unit_name:
                            error_count += 1
                            errors.append(f'Row {idx+2}: Missing required field (unit_name)')
                            continue
                        
                        is_active = _parse_boolean(row.get('is_active', True))
                        
                        unit, created = UnitNo.objects.get_or_create(
                            unit_name=unit_name,
                            defaults={'is_active': is_active}
                        )
                        
                        if not created:
                            unit.is_active = is_active
                            unit.save()
                            updated_count += 1
                        else:
                            created_count += 1
                    except Exception as e:
                        error_count += 1
                        errors.append(f'Row {idx+2}: {str(e)}')
            
            elif master_type == 'nursetreatment' or master_type == 'nurse_treatment':
                if 'treatment_code' not in df.columns or 'name' not in df.columns:
                    return JsonResponse({'success': False, 'error': 'Required columns missing: treatment_code, name'}, status=400)
                
                for idx, row in df.iterrows():
                    try:
                        treatment_code = str(row.get('treatment_code', '')).strip()
                        name = str(row.get('name', '')).strip()
                        
                        if not treatment_code or not name:
                            error_count += 1
                            errors.append(f'Row {idx+2}: Missing required fields (treatment_code, name)')
                            continue
                        
                        is_active = _parse_boolean(row.get('is_active', True))
                        number_of_nurse_required = _parse_int(row.get('number_of_nurse_required', 1))
                        
                        treatment, created = NurseTreatmentMaster.objects.get_or_create(
                            treatment_code=treatment_code,
                            defaults={
                                'name': name,
                                'number_of_nurse_required': number_of_nurse_required,
                                'is_active': is_active,
                            }
                        )
                        
                        if not created:
                            treatment.name = name
                            treatment.number_of_nurse_required = number_of_nurse_required
                            treatment.is_active = is_active
                            treatment.save()
                            updated_count += 1
                        else:
                            created_count += 1
                    except Exception as e:
                        error_count += 1
                        errors.append(f'Row {idx+2}: {str(e)}')
            
            elif master_type == 'nursemaster' or master_type == 'nurse_master':
                if 'nurse_name' not in df.columns:
                     return JsonResponse({'success': False, 'error': 'Required column missing: nurse_name'}, status=400)
                
                for idx, row in df.iterrows():
                    try:
                        nurse_name = str(row.get('nurse_name', '')).strip()
                        if not nurse_name:
                            error_count += 1
                            errors.append(f'Row {idx+2}: Missing required field (nurse_name)')
                            continue

                        input_code = str(row.get('nurse_code', '')).strip()
                        nurse = None
                        if input_code:
                            try:
                                nurse = NurseMaster.objects.get(nurse_code=input_code)
                            except NurseMaster.DoesNotExist:
                                nurse = None
                        
                        is_active = _parse_boolean(row.get('is_active', True))
                        designation = str(row.get('designation', '')).strip() or None
                        
                        if nurse:
                            # Update
                            nurse.nurse_name = nurse_name
                            nurse.designation = designation
                            nurse.is_active = is_active
                            nurse.save()
                            updated_count += 1
                        else:
                            # Create new
                            new_code = generate_numeric_code(NurseMaster, 'nurse_code', start_from=100)
                            NurseMaster.objects.create(
                                nurse_code=new_code,
                                nurse_name=nurse_name,
                                designation=designation,
                                is_active=is_active
                            )
                            created_count += 1

                    except Exception as e:
                        error_count += 1
                        errors.append(f'Row {idx+2}: {str(e)}')

            
            elif master_type == 'prescriptionusage' or master_type == 'prescription_usage':
                if 'name' not in df.columns:
                    return JsonResponse({'success': False, 'error': 'Required column missing: name'}, status=400)
                
                for idx, row in df.iterrows():
                    try:
                        name = str(row.get('name', '')).strip()
                        
                        if not name:
                            error_count += 1
                            errors.append(f'Row {idx+2}: Missing required field (name)')
                            continue
                        
                        is_active = _parse_boolean(row.get('is_active', True))
                        
                        pres_usage, created = PrescriptionUsage.objects.get_or_create(
                            name=name,
                            defaults={'is_active': is_active}
                        )
                        
                        if not created:
                            pres_usage.is_active = is_active
                            pres_usage.save()
                            updated_count += 1
                        else:
                            created_count += 1
                    except Exception as e:
                        error_count += 1
                        errors.append(f'Row {idx+2}: {str(e)}')
            
            elif master_type == 'therapist' or master_type == 'therapistmaster':
                if 'therapist_code' not in df.columns or 'therapist_name' not in df.columns:
                    return JsonResponse({'success': False, 'error': 'Required columns missing: therapist_code, therapist_name'}, status=400)
                
                for idx, row in df.iterrows():
                    try:
                        therapist_code = str(row.get('therapist_code', '')).strip()
                        therapist_name = str(row.get('therapist_name', '')).strip()
                        
                        if not therapist_code or not therapist_name:
                            error_count += 1
                            errors.append(f'Row {idx+2}: Missing required fields (therapist_code, therapist_name)')
                            continue
                        
                        is_active = _parse_boolean(row.get('is_active', True))
                        is_bathing = _parse_boolean(row.get('is_bathing_therapist', False))
                        is_helping = _parse_boolean(row.get('is_helping_therapist', False))
                        therapist_gender = str(row.get('therapist_gender', '')).strip() or None
                        employee_code = str(row.get('employee_code', '')).strip() or None
                        
                        # Note: Therapist master has relationships (grade, user, etc.) that are not handled in bulk upload
                        # This is a basic implementation that only handles core fields
                        therapist, created = TherapistMaster.objects.get_or_create(
                            therapist_code=therapist_code,
                            defaults={
                                'therapist_name': therapist_name,
                                'employee_code': employee_code,
                                'therapist_gender': therapist_gender,
                                'is_bathing_therapist': is_bathing,
                                'is_helping_therapist': is_helping,
                                'is_active': is_active,
                            }
                        )
                        
                        if not created:
                            therapist.therapist_name = therapist_name
                            therapist.employee_code = employee_code
                            therapist.therapist_gender = therapist_gender
                            therapist.is_bathing_therapist = is_bathing
                            therapist.is_helping_therapist = is_helping
                            therapist.is_active = is_active
                            therapist.save()
                            _sync_patient_therapist(therapist)
                            updated_count += 1
                        else:
                            _sync_patient_therapist(therapist)
                            created_count += 1
                    except Exception as e:
                        error_count += 1
                        errors.append(f'Row {idx+2}: {str(e)}')
            
            else:
                return JsonResponse({'success': False, 'error': f'Unknown master type: {master_type}'}, status=400)
        
        # Prepare response
        message = f'Successfully processed {created_count + updated_count} records. Created: {created_count}, Updated: {updated_count}'
        if error_count > 0:
            message += f', Errors: {error_count}'
        
        result = {
            'success': True,
            'message': message,
            'created': created_count,
            'updated': updated_count,
            'errors': error_count,
            'total': len(df),
            'error_details': errors[:10]  # Limit to first 10 errors
        }
        
        return JsonResponse(result)
        
    except Exception as e:
        import traceback
        return JsonResponse({
            'success': False,
            'error': f'Unexpected error: {str(e)}',
            'traceback': traceback.format_exc()
        }, status=500)

def _parse_boolean(value):
    """Parse various boolean representations"""
    if value is None or pd.isna(value):
        return True
    if isinstance(value, bool):
        return value
    value_str = str(value).lower().strip()
    return value_str in ('true', '1', 'yes', 'active', 'y', 'on')

def _parse_int(value, default=0):
    """Parse integer value"""
    if value is None or pd.isna(value):
        return default
    try:
        return int(float(value))
    except:
        return default

def _parse_decimal(value):
    """Parse decimal value"""
    if value is None or pd.isna(value):
        return None
    try:
        from decimal import Decimal
        return Decimal(str(value))
    except:
        return None

@login_required
@_master_module_access('therapist_master_manage')
def therapist_master_delete(request, pk):
    """Delete a therapist - function-based view to handle GET requests properly"""
    therapist = get_object_or_404(TherapistMaster, pk=pk)
    therapist_name = therapist.therapist_name
    therapist_code = therapist.therapist_code
    _release_deleted_therapist_profile(therapist)
    therapist.delete()
    _log_master_audit(request, 'delete', 'TherapistMaster', str(pk), f'Deleted TherapistMaster: {therapist_name} ({therapist_code})')
    messages.success(request, f'Therapist "{therapist_name}" ({therapist_code}) deleted successfully.')
    return redirect_back_to_master(request, 'therapist_master_manage')


@login_required
@_master_module_access('therapist_master_manage')
def therapist_master_enable(request, pk):
    """Enable a therapist master record."""
    therapist = get_object_or_404(TherapistMaster, pk=pk)
    therapist.is_active = True
    therapist.save()
    _log_master_audit(request, 'update', 'TherapistMaster', str(pk), f'Enabled TherapistMaster: {therapist.therapist_name} ({therapist.therapist_code})')
    messages.success(request, f'Therapist "{therapist.therapist_name}" ({therapist.therapist_code}) enabled successfully.')
    return redirect_back_to_master(request, 'therapist_master_manage')


@login_required
@_master_module_access('therapist_master_manage')
def therapist_master_disable(request, pk):
    """Disable a therapist master record."""
    therapist = get_object_or_404(TherapistMaster, pk=pk)
    therapist.is_active = False
    therapist.save()
    _log_master_audit(request, 'update', 'TherapistMaster', str(pk), f'Disabled TherapistMaster: {therapist.therapist_name} ({therapist.therapist_code})')
    messages.success(request, f'Therapist "{therapist.therapist_name}" ({therapist.therapist_code}) disabled successfully.')
    return redirect_back_to_master(request, 'therapist_master_manage')

# Therapist Grade CRUD Views
@method_decorator(login_required, name='dispatch')
@method_decorator(_master_module_access('therapistgrade_manage'), name='dispatch')
class TherapistGradeManagementView(MasterListQueryMixin, ListView):
    model = TherapistGrade
    template_name = 'masters/therapistgrade_manage.html'
    context_object_name = 'grade_list'
    paginate_by = 20

    def get_queryset(self):
        queryset = TherapistGrade.objects.all()
        
        # Search filter
        search = self.request.GET.get('search', '').strip()
        if search:
            queryset = queryset.filter(
                db_models.Q(name__icontains=search)
            )
        
        # Status filter
        status = self.request.GET.get('status', '')
        if status == 'active':
            queryset = queryset.filter(is_active=True)
        elif status == 'inactive':
            queryset = queryset.filter(is_active=False)

        # Usage filter (assigned to TherapistMaster)
        usage = self.request.GET.get('usage', '').strip().lower()
        if usage in ('used', 'unused'):
            linked = Exists(TherapistMaster.objects.filter(therapist_grade=OuterRef('pk')))
            queryset = queryset.annotate(_is_used=linked).filter(_is_used=(usage == 'used'))

        return self.apply_sort(
            queryset,
            {
                'order_asc': ('display_order', 'name'),
                'order_desc': ('-display_order', 'name'),
                'name_asc': ('name',),
                'name_desc': ('-name',),
                'newest': ('-created_at',),
            },
            ('display_order', 'name'),
        )
    
    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context['search'] = self.request.GET.get('search', '')
        context['status_filter'] = self.request.GET.get('status', '')
        context['usage_filter'] = self.request.GET.get('usage', '')
        return context

@method_decorator(login_required, name='dispatch')
@method_decorator(_master_module_access('therapistgrade_manage'), name='dispatch')
class TherapistGradeCreateView(MasterReturnUrlMixin, CreateView):
    model = TherapistGrade
    fields = ['name', 'display_order', 'is_active']
    template_name = 'masters/therapistgrade_form.html'
    success_url = reverse_lazy('therapistgrade_manage')
    
    def form_valid(self, form):
        response = super().form_valid(form)
        _log_master_audit(self.request, 'create', 'TherapistGrade', str(self.object.pk), f'Created TherapistGrade: {self.object.name}')
        messages.success(self.request, 'Therapist grade created successfully.')
        return response

@method_decorator(login_required, name='dispatch')
@method_decorator(_master_module_access('therapistgrade_manage'), name='dispatch')
class TherapistGradeUpdateView(MasterReturnUrlMixin, UpdateView):
    model = TherapistGrade
    fields = ['name', 'display_order', 'is_active']
    template_name = 'masters/therapistgrade_form.html'
    success_url = reverse_lazy('therapistgrade_manage')
    
    def form_valid(self, form):
        _log_master_audit(self.request, 'update', 'TherapistGrade', str(self.object.pk), f'Updated TherapistGrade: {self.object.name}')
        messages.success(self.request, 'Therapist grade updated successfully.')
        return super().form_valid(form)

@login_required
@_master_module_access('therapistgrade_manage')
def therapist_grade_delete(request, pk):
    """Delete a therapist grade - function-based view"""
    grade = get_object_or_404(TherapistGrade, pk=pk)
    grade_name = grade.name
    # Check if any therapists are using this grade
    if TherapistMaster.objects.filter(therapist_grade=grade).exists():
        messages.error(request, f'Cannot delete grade "{grade_name}" because it is assigned to one or more therapists.')
        return redirect_back_to_master(request, 'therapistgrade_manage')
    grade.delete()
    _log_master_audit(request, 'delete', 'TherapistGrade', str(pk), f'Deleted TherapistGrade: {grade_name}')
    messages.success(request, f'Therapist grade "{grade_name}" deleted successfully.')
    return redirect_back_to_master(request, 'therapistgrade_manage')


@login_required
@_master_module_access('therapistgrade_manage')
def therapist_grade_enable(request, pk):
    """Enable a therapist grade record."""
    grade = get_object_or_404(TherapistGrade, pk=pk)
    grade.is_active = True
    grade.save()
    _log_master_audit(request, 'update', 'TherapistGrade', str(pk), f'Enabled TherapistGrade: {grade.name}')
    messages.success(request, f'Therapist grade "{grade.name}" enabled successfully.')
    return redirect_back_to_master(request, 'therapistgrade_manage')


@login_required
@_master_module_access('therapistgrade_manage')
def therapist_grade_disable(request, pk):
    """Disable a therapist grade record."""
    grade = get_object_or_404(TherapistGrade, pk=pk)
    grade.is_active = False
    grade.save()
    _log_master_audit(request, 'update', 'TherapistGrade', str(pk), f'Disabled TherapistGrade: {grade.name}')
    messages.success(request, f'Therapist grade "{grade.name}" disabled successfully.')
    return redirect_back_to_master(request, 'therapistgrade_manage')

# Therapist Management API endpoints
@login_required
@_master_module_access('therapist_master_manage')
@require_http_methods(["POST"])
@csrf_exempt
def create_therapist(request):
    """API endpoint to create therapist (Super Admin only) - Creates user account and profile"""
    try:
        data = json.loads(request.body)
        
        therapist_code = data['therapist_code']
        therapist_name = data['therapist_name']
        therapist_grade = data.get('therapist_grade', 'Junior')
        employee_code = data['employee_code']
        is_bathing_therapist = data.get('is_bathing_therapist', True)
        is_helping_therapist = data.get('is_helping_therapist', False)
        is_active = data.get('is_active', True)
        
        # Check if therapist already exists
        if TherapistMaster.objects.filter(therapist_code=therapist_code).exists():
            return JsonResponse({'error': f'Therapist with code "{therapist_code}" already exists'}, status=400)
        
        # Generate username from therapist name or code
        username = data.get('username') or therapist_code.lower().replace(' ', '_')
        email = data.get('email') or f"{username}@avcri.local"
        password = data.get('password') or f"{therapist_code}@{employee_code}"  # Default password
        
        # Create user account
        from authentication.models import CustomUser, TherapistProfile
        from django.contrib.auth import get_user_model
        User = get_user_model()
        
        # Check if username already exists
        if User.objects.filter(username=username).exists():
            username = f"{username}_{therapist_code}"  # Append code if duplicate
        
        # Split name into first and last name
        name_parts = therapist_name.split(maxsplit=1)
        first_name = name_parts[0] if name_parts else therapist_name
        last_name = name_parts[1] if len(name_parts) > 1 else ''
        
        user = User.objects.create_user(
            username=username,
            email=email,
            password=password,
            first_name=first_name,
            last_name=last_name,
            role='therapist',
            mobile=data.get('mobile', ''),
            gender=data.get('gender', 'male')
        )
        
        # Create therapist profile
        therapist_profile = TherapistProfile.objects.create(
            user=user,
            therapist_code=therapist_code,
            employee_code=employee_code,
            therapist_grade=therapist_grade,
            is_bathing_therapist=is_bathing_therapist,
            department=data.get('department', ''),
            specialization=data.get('specialization', 'General Therapy')
        )
        
        # Create therapist master record
        therapist = TherapistMaster.objects.create(
            user=user,
            therapist_profile=therapist_profile,
            therapist_code=therapist_code,
            therapist_name=therapist_name,
            therapist_grade=therapist_grade,
            employee_code=employee_code,
            is_bathing_therapist=is_bathing_therapist,
            is_helping_therapist=is_helping_therapist,
            is_active=is_active
        )
        _log_master_audit(request, 'create', 'TherapistMaster', str(therapist.id), f'Created TherapistMaster (API): {therapist_name} ({therapist_code})')
        
        return JsonResponse({
            'success': True, 
            'id': therapist.id,
            'user_id': user.id,
            'username': username,
            'message': f'Therapist user account created. Default password: {password}'
        })
        
    except Exception as e:
        import traceback
        traceback.print_exc()
        return JsonResponse({'error': str(e)}, status=500)

@login_required
@_master_module_access('therapist_master_manage')
@require_http_methods(["POST"])
@csrf_exempt
def create_therapist_leave(request):
    """API endpoint to create therapist leave (Super Admin only)"""
    try:
        data = json.loads(request.body)
        
        therapist = get_object_or_404(TherapistMaster, therapist_code=data['therapist_code'])
        
        leave = TherapistLeaveMaster.objects.create(
            therapist=therapist,
            leave_day=data['leave_day'],
            is_active=data.get('is_active', True)
        )
        _log_master_audit(request, 'create', 'TherapistLeaveMaster', str(leave.id), f'Created TherapistLeaveMaster (API): therapist {therapist.therapist_code}, day {leave.leave_day}')
        
        return JsonResponse({'success': True, 'id': leave.id})
        
    except Exception as e:
        return JsonResponse({'error': str(e)}, status=500)

@login_required
@_master_module_access('therapist_master_manage')
@require_http_methods(["PUT", "POST"])
@csrf_exempt
def update_therapist(request, therapist_id):
    """API endpoint to update therapist (Super Admin only)"""
    try:
        data = json.loads(request.body)
        therapist = get_object_or_404(TherapistMaster, id=therapist_id)
        
        therapist.therapist_name = data.get('therapist_name', therapist.therapist_name)
        therapist.therapist_grade = data.get('therapist_grade', therapist.therapist_grade)
        therapist.employee_code = data.get('employee_code', therapist.employee_code)
        therapist.is_bathing_therapist = data.get('is_bathing_therapist', therapist.is_bathing_therapist)
        therapist.is_helping_therapist = data.get('is_helping_therapist', therapist.is_helping_therapist)
        therapist.is_active = data.get('is_active', therapist.is_active)
        therapist.save()
        _log_master_audit(request, 'update', 'TherapistMaster', str(therapist_id), f'Updated TherapistMaster (API): {therapist.therapist_name} ({therapist.therapist_code}), is_helping_therapist={therapist.is_helping_therapist}')
        
        return JsonResponse({'success': True, 'is_helping_therapist': therapist.is_helping_therapist})
        
    except Exception as e:
        return JsonResponse({'error': str(e)}, status=500)

@login_required
@_master_module_access('therapist_master_manage')
@require_http_methods(["GET", "POST"])
@csrf_exempt
def toggle_helping_therapist_status(request, pk):
    """API/View endpoint to toggle or explicitly set 'Mark as Helping Therapist' status."""
    try:
        therapist = get_object_or_404(TherapistMaster, pk=pk)
        if request.body:
            try:
                data = json.loads(request.body)
                if 'is_helping_therapist' in data:
                    therapist.is_helping_therapist = bool(data['is_helping_therapist'])
                else:
                    therapist.is_helping_therapist = not therapist.is_helping_therapist
            except Exception:
                therapist.is_helping_therapist = not therapist.is_helping_therapist
        else:
            therapist.is_helping_therapist = not therapist.is_helping_therapist
            
        therapist.save(update_fields=['is_helping_therapist', 'updated_at'])
        
        status_str = "Helping Therapist" if therapist.is_helping_therapist else "Normal/Primary Therapist"
        _log_master_audit(request, 'update', 'TherapistMaster', str(pk), f'Changed TherapistMaster designation: {therapist.therapist_name} ({therapist.therapist_code}) to {status_str}')
        
        if request.headers.get('x-requested-with') == 'XMLHttpRequest' or request.content_type == 'application/json':
            return JsonResponse({'success': True, 'is_helping_therapist': therapist.is_helping_therapist, 'message': f'Therapist {therapist.therapist_name} is now designated as {status_str}.'})
        
        messages.success(request, f'Therapist "{therapist.therapist_name}" ({therapist.therapist_code}) updated to {status_str}.')
        return redirect_back_to_master(request, 'therapist_master_manage')
    except Exception as e:
        if request.headers.get('x-requested-with') == 'XMLHttpRequest' or request.content_type == 'application/json':
            return JsonResponse({'error': str(e)}, status=500)
        messages.error(request, f'Error updating therapist: {str(e)}')
        return redirect_back_to_master(request, 'therapist_master_manage')

@login_required
@_master_module_access('therapist_master_manage')
@require_http_methods(["DELETE"])
@csrf_exempt
def delete_therapist(request, therapist_id):
    """API endpoint to delete therapist (Super Admin only)"""
    try:
        therapist = get_object_or_404(TherapistMaster, id=therapist_id)
        name, code = therapist.therapist_name, therapist.therapist_code
        _release_deleted_therapist_profile(therapist)
        therapist.delete()
        _log_master_audit(request, 'delete', 'TherapistMaster', str(therapist_id), f'Deleted TherapistMaster (API): {name} ({code})')
        return JsonResponse({'success': True})
        
    except Exception as e:
        return JsonResponse({'error': str(e)}, status=500)

@login_required
@_master_module_access('therapist_master_manage')
@require_http_methods(["DELETE"])
@csrf_exempt
def delete_therapist_leave(request, leave_id):
    """API endpoint to delete therapist leave (Super Admin only)"""
    try:
        leave = get_object_or_404(TherapistLeaveMaster, id=leave_id)
        info = f'therapist {leave.therapist.therapist_code}, day {leave.leave_day}'
        leave.delete()
        _log_master_audit(request, 'delete', 'TherapistLeaveMaster', str(leave_id), f'Deleted TherapistLeaveMaster (API): {info}')
        return JsonResponse({'success': True})
        
    except Exception as e:
        return JsonResponse({'error': str(e)}, status=500)


# ── Room Name Master CRUD ──

@method_decorator(login_required, name='dispatch')
@method_decorator(_master_module_access('roomname_manage'), name='dispatch')
class RoomNameManagementView(MasterListQueryMixin, ListView):
    model = RoomName
    template_name = 'masters/roomname_manage.html'
    context_object_name = 'roomname_list'
    paginate_by = 20

    def get_queryset(self):
        queryset = RoomName.objects.all()
        search = self.request.GET.get('search', '').strip()
        if search:
            queryset = queryset.filter(name__icontains=search)
        status = self.request.GET.get('status', '').strip().lower()
        if status == 'active':
            queryset = queryset.filter(is_active=True)
        elif status == 'inactive':
            queryset = queryset.filter(is_active=False)
        usage = self.request.GET.get('usage', '').strip().lower()
        if usage in ('used', 'unused'):
            linked = Exists(TreatmentRoom.objects.filter(room_name=OuterRef('pk')))
            queryset = queryset.annotate(_is_used=linked).filter(_is_used=(usage == 'used'))
        return self.apply_sort(
            queryset,
            {
                'name_asc': ('name',),
                'name_desc': ('-name',),
                'newest': ('-created_at', 'name'),
                'oldest': ('created_at', 'name'),
            },
            ('name',),
        )

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context['search'] = self.request.GET.get('search', '')
        context['status_filter'] = self.request.GET.get('status', '')
        context['usage_filter'] = self.request.GET.get('usage', '')
        context['master_type'] = 'roomname'
        return context

    def post(self, request, *args, **kwargs):
        name = request.POST.get('name', '').strip()
        is_active = request.POST.get('is_active') == 'on'
        if not name:
            messages.error(request, 'Room name is required.')
            return redirect_back_to_master(request, 'roomname_manage')
        if RoomName.objects.filter(name__iexact=name).exists():
            messages.error(request, f'Room name "{name}" already exists.')
            return redirect_back_to_master(request, 'roomname_manage')
        obj = RoomName.objects.create(name=name, is_active=is_active)
        _log_master_audit(request, 'create', 'RoomName', str(obj.pk), f'Created RoomName: {obj.name}')
        messages.success(request, f'Room name "{obj.name}" created successfully.')
        return redirect_back_to_master(request, 'roomname_manage')


@method_decorator(login_required, name='dispatch')
@method_decorator(_master_module_access('roomname_manage'), name='dispatch')
class RoomNameUpdateView(MasterReturnUrlMixin, UpdateView):
    model = RoomName
    fields = ['name', 'is_active']
    template_name = 'masters/roomname_form.html'
    success_url = reverse_lazy('roomname_manage')

    def form_valid(self, form):
        _log_master_audit(self.request, 'update', 'RoomName', str(self.object.pk), f'Updated RoomName: {self.object.name}')
        messages.success(self.request, 'Room name updated successfully.')
        return super().form_valid(form)


@login_required
@_master_module_access('roomname_manage')
def roomname_delete(request, pk):
    obj = get_object_or_404(RoomName, pk=pk)
    name = obj.name
    obj.delete()
    _log_master_audit(request, 'delete', 'RoomName', str(pk), f'Deleted RoomName: {name}')
    messages.success(request, f'Room name "{name}" deleted successfully.')
    return redirect_back_to_master(request, 'roomname_manage')


@login_required
@_master_module_access('roomname_manage')
def roomname_enable(request, pk):
    obj = get_object_or_404(RoomName, pk=pk)
    obj.is_active = True
    obj.save()
    _log_master_audit(request, 'update', 'RoomName', str(pk), f'Enabled RoomName: {obj.name}')
    messages.success(request, f'Room name "{obj.name}" enabled successfully.')
    return redirect_back_to_master(request, 'roomname_manage')


@login_required
@_master_module_access('roomname_manage')
def roomname_disable(request, pk):
    obj = get_object_or_404(RoomName, pk=pk)
    obj.is_active = False
    obj.save()
    _log_master_audit(request, 'update', 'RoomName', str(pk), f'Disabled RoomName: {obj.name}')
    messages.success(request, f'Room name "{obj.name}" disabled successfully.')
    return redirect_back_to_master(request, 'roomname_manage')


# ── Floor Master CRUD ──

@method_decorator(login_required, name='dispatch')
@method_decorator(_master_module_access('floor_manage'), name='dispatch')
class FloorManagementView(MasterListQueryMixin, ListView):
    model = Floor
    template_name = 'masters/floor_manage.html'
    context_object_name = 'floor_list'
    paginate_by = 20

    def get_queryset(self):
        queryset = Floor.objects.all()
        search = self.request.GET.get('search', '').strip()
        if search:
            queryset = queryset.filter(name__icontains=search)
        status = self.request.GET.get('status', '').strip().lower()
        if status == 'active':
            queryset = queryset.filter(is_active=True)
        elif status == 'inactive':
            queryset = queryset.filter(is_active=False)
        usage = self.request.GET.get('usage', '').strip().lower()
        if usage in ('used', 'unused'):
            linked = Exists(TreatmentRoom.objects.filter(floor_master=OuterRef('pk')))
            queryset = queryset.annotate(_is_used=linked).filter(_is_used=(usage == 'used'))
        return self.apply_sort(
            queryset,
            {
                'name_asc': ('name',),
                'name_desc': ('-name',),
                'newest': ('-created_at', 'name'),
                'oldest': ('created_at', 'name'),
            },
            ('name',),
        )

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context['search'] = self.request.GET.get('search', '')
        context['status_filter'] = self.request.GET.get('status', '')
        context['usage_filter'] = self.request.GET.get('usage', '')
        context['master_type'] = 'floor'
        return context

    def post(self, request, *args, **kwargs):
        name = request.POST.get('name', '').strip()
        is_active = request.POST.get('is_active') == 'on'
        if not name:
            messages.error(request, 'Floor name is required.')
            return redirect_back_to_master(request, 'floor_manage')
        if Floor.objects.filter(name__iexact=name).exists():
            messages.error(request, f'Floor "{name}" already exists.')
            return redirect_back_to_master(request, 'floor_manage')
        obj = Floor.objects.create(name=name, is_active=is_active)
        _log_master_audit(request, 'create', 'Floor', str(obj.pk), f'Created Floor: {obj.name}')
        messages.success(request, f'Floor "{obj.name}" created successfully.')
        return redirect_back_to_master(request, 'floor_manage')


@method_decorator(login_required, name='dispatch')
@method_decorator(_master_module_access('floor_manage'), name='dispatch')
class FloorUpdateView(MasterReturnUrlMixin, UpdateView):
    model = Floor
    fields = ['name', 'is_active']
    template_name = 'masters/floor_form.html'
    success_url = reverse_lazy('floor_manage')

    def form_valid(self, form):
        _log_master_audit(self.request, 'update', 'Floor', str(self.object.pk), f'Updated Floor: {self.object.name}')
        messages.success(self.request, 'Floor updated successfully.')
        return super().form_valid(form)


@login_required
@_master_module_access('floor_manage')
def floor_delete(request, pk):
    obj = get_object_or_404(Floor, pk=pk)
    name = obj.name
    obj.delete()
    _log_master_audit(request, 'delete', 'Floor', str(pk), f'Deleted Floor: {name}')
    messages.success(request, f'Floor "{name}" deleted successfully.')
    return redirect_back_to_master(request, 'floor_manage')


@login_required
@_master_module_access('floor_manage')
def floor_enable(request, pk):
    obj = get_object_or_404(Floor, pk=pk)
    obj.is_active = True
    obj.save()
    _log_master_audit(request, 'update', 'Floor', str(pk), f'Enabled Floor: {obj.name}')
    messages.success(request, f'Floor "{obj.name}" enabled successfully.')
    return redirect_back_to_master(request, 'floor_manage')


@login_required
@_master_module_access('floor_manage')
def floor_disable(request, pk):
    obj = get_object_or_404(Floor, pk=pk)
    obj.is_active = False
    obj.save()
    _log_master_audit(request, 'update', 'Floor', str(pk), f'Disabled Floor: {obj.name}')
    messages.success(request, f'Floor "{obj.name}" disabled successfully.')
    return redirect_back_to_master(request, 'floor_manage')

@login_required
@require_http_methods(["GET", "POST"])
@csrf_exempt
def toggle_on_call_status_view(request, pk):
    """
    API and web view to turn ON (available for scheduling) or turn OFF (standby)
    an on-call therapist whenever required.
    """
    from django.http import HttpResponseRedirect
    try:
        therapist = get_object_or_404(TherapistMaster, pk=pk)
        import datetime

        # Parse desired status or toggle
        req_status = request.POST.get('status') or request.GET.get('status')
        if req_status is not None:
            new_status = str(req_status).strip().lower() in ['on', '1', 'true', 'active', 'turn_on']
        else:
            new_status = not therapist.on_call_status

        # If not already on-call, mark as on-call
        if not therapist.is_on_call:
            therapist.is_on_call = True

        start_date = None
        end_date = None
        if new_status:
            st_str = (request.POST.get('start_date') or request.GET.get('start_date') or '').strip()
            if st_str:
                try:
                    start_date = datetime.datetime.strptime(st_str[:10], '%Y-%m-%d').date()
                except ValueError:
                    start_date = datetime.date.today()
            else:
                start_date = datetime.date.today()

            en_str = (request.POST.get('end_date') or request.GET.get('end_date') or '').strip()
            if en_str:
                try:
                    end_date = datetime.datetime.strptime(en_str[:10], '%Y-%m-%d').date()
                except ValueError:
                    end_date = None

            therapist.on_call_start_date = start_date
            therapist.on_call_end_date = end_date
        else:
            therapist.on_call_start_date = None
            therapist.on_call_end_date = None

        therapist.on_call_status = new_status
        therapist.save(update_fields=['is_on_call', 'on_call_status', 'on_call_start_date', 'on_call_end_date', 'updated_at'])

        # Handle slot-wise configuration when turning ON / OFF
        selected_slot_ids = []
        if new_status:
            raw_slots = request.POST.getlist('on_call_slot_ids') or request.GET.getlist('on_call_slot_ids')
            if not raw_slots and (request.POST.get('slots') or request.GET.get('slots')):
                raw_slots = str(request.POST.get('slots') or request.GET.get('slots')).split(',')
            parsed_slot_ids = []
            for sid in raw_slots:
                try:
                    parsed_slot_ids.append(int(str(sid).strip()))
                except (ValueError, TypeError):
                    continue
            selected_slot_ids = list(
                _on_call_eligible_slots_qs().filter(id__in=parsed_slot_ids).values_list('id', flat=True)
            )
            therapist.on_call_slots.set(selected_slot_ids)
        else:
            therapist.on_call_slots.clear()

        remarks = (request.POST.get('remarks') or request.GET.get('remarks') or '').strip()
        slot_summary = ""
        if selected_slot_ids:
            sm_objs = SlotMaster.objects.filter(id__in=selected_slot_ids).order_by('slot_number')
            slot_summary = f" [Slots: {', '.join(f'Slot {s.slot_number}' for s in sm_objs)}]"

        if not remarks:
            if new_status:
                if start_date and end_date:
                    remarks = f"Turned ON from {start_date.strftime('%d %b %Y')} to {end_date.strftime('%d %b %Y')}{slot_summary}"
                elif start_date:
                    remarks = f"Turned ON from {start_date.strftime('%d %b %Y')}{slot_summary}"
                else:
                    remarks = f"Turned ON (Available for scheduling){slot_summary}"
            else:
                remarks = "Turned OFF (Standby)"
        elif slot_summary and slot_summary not in remarks:
            remarks += slot_summary

        t_log = TherapistOnCallLog.objects.create(
            therapist=therapist,
            status='turned_on' if new_status else 'turned_off',
            start_date=start_date,
            end_date=end_date,
            changed_by=request.user,
            remarks=remarks
        )
        if selected_slot_ids:
            t_log.slots.set(selected_slot_ids)

        action_label = "Turned ON (Available for scheduling)" if new_status else "Turned OFF (Standby)"
        msg = f"Therapist {therapist.therapist_name} has been {action_label}."
        _log_master_audit(request, 'update', 'TherapistMaster', str(pk), f'On-Call status of {therapist.therapist_name} changed to {action_label}')

        if request.headers.get('x-requested-with') == 'XMLHttpRequest' or request.GET.get('ajax') == '1':
            return JsonResponse({
                'success': True,
                'is_on_call': therapist.is_on_call,
                'on_call_status': therapist.on_call_status,
                'status_display': 'ON (Available)' if new_status else 'OFF (Standby)',
                'message': msg
            })

        messages.success(request, msg)
        return redirect_back_to_master(request, 'therapist_master_manage')
    except Exception as e:
        if request.headers.get('x-requested-with') == 'XMLHttpRequest' or request.GET.get('ajax') == '1':
            return JsonResponse({'success': False, 'error': str(e)}, status=500)
        messages.error(request, f"Error toggling on-call status: {str(e)}")
        return redirect_back_to_master(request, 'therapist_master_manage')



@login_required
def therapist_on_call_dates_api(request, pk):
    """
    Returns dates-only history for an on-call therapist.
    Shows the date range they were turned on (e.g. October 10 to 25)
    and the exact dates they did treatments / were in scheduling.
    """
    from masters.models import sync_expired_on_call_therapists
    sync_expired_on_call_therapists()
    from Patient.models import TherapistBooking

    therapist = get_object_or_404(TherapistMaster, pk=pk)

    if not therapist.is_on_call:
        return JsonResponse({
            'success': False,
            'is_on_call': False,
            'message': f"'{therapist.therapist_name}' is a regular therapist. On-call history is only for on-call therapists."
        }, status=400)

    # All bookings for this on-call therapist
    bookings_qs = TherapistBooking.objects.filter(
        therapist=therapist
    ).exclude(status='CANCELED').select_related('time_slot').order_by('-date')

    # Distinct dates worked
    distinct_dates = list(bookings_qs.values_list('date', flat=True).distinct().order_by('-date'))

    dates_details = []
    for d in distinct_dates:
        day_bookings = bookings_qs.filter(date=d)
        therapy_names = list(day_bookings.values_list('therapy_name', flat=True).distinct())
        clean_therapies = [t for t in therapy_names if t]
        dates_details.append({
            'date': d.strftime('%Y-%m-%d'),
            'date_formatted': d.strftime('%d %b %Y'),
            'day_name': d.strftime('%A'),
            'session_count': day_bookings.count(),
            'therapies': clean_therapies
        })

    logs_data = []
    for log in therapist.on_call_logs.select_related('changed_by').prefetch_related('slots').order_by('-created_at'):
        date_range_str = '-'
        if log.start_date and log.end_date:
            date_range_str = f"{log.start_date.strftime('%d %b %Y')} to {log.end_date.strftime('%d %b %Y')}"
        elif log.start_date:
            date_range_str = f"From {log.start_date.strftime('%d %b %Y')}"

        log_slots_str = ', '.join(f"Slot {s.slot_number}" for s in log.slots.all().order_by('slot_number')) if log.slots.exists() else ('All Slots' if log.status == 'turned_on' else '-')

        logs_data.append({
            'status': log.status,
            'status_label': 'Turned ON (Available)' if log.status == 'turned_on' else 'Turned OFF (Standby)',
            'date_range': date_range_str,
            'slots_summary': log_slots_str,
            'changed_by': log.changed_by.get_full_name() or log.changed_by.username if log.changed_by else 'System',
            'created_at': log.created_at.strftime('%d %b %Y, %I:%M %p'),
            'remarks': log.remarks or '-'
        })

    current_period = None
    if therapist.on_call_status:
        if therapist.on_call_start_date and therapist.on_call_end_date:
            current_period = f"{therapist.on_call_start_date.strftime('%d %b %Y')} to {therapist.on_call_end_date.strftime('%d %b %Y')}"
        elif therapist.on_call_start_date:
            current_period = f"From {therapist.on_call_start_date.strftime('%d %b %Y')} (Ongoing)"
        else:
            current_period = "Turned ON (Active)"
    else:
        current_period = "Turned OFF (Standby)"

    return JsonResponse({
        'success': True,
        'therapist_name': therapist.therapist_name,
        'therapist_code': therapist.therapist_code,
        'is_on_call': therapist.is_on_call,
        'on_call_status': therapist.on_call_status,
        'current_period': current_period,
        'on_call_start_date': therapist.on_call_start_date.strftime('%Y-%m-%d') if therapist.on_call_start_date else '',
        'on_call_end_date': therapist.on_call_end_date.strftime('%Y-%m-%d') if therapist.on_call_end_date else '',
        'total_days_worked': len(distinct_dates),
        'total_sessions': bookings_qs.count(),
        'configured_slots': [{'id': s.id, 'slot_number': s.slot_number, 'time': s.slot_time.strftime('%I:%M %p')} for s in therapist.on_call_slots.all().order_by('slot_number')],
        'slots_summary': ', '.join(f"Slot {s.slot_number} ({s.slot_time.strftime('%I:%M %p')})" for s in therapist.on_call_slots.all().order_by('slot_number')) if therapist.on_call_slots.exists() else 'All Slots (Full Day)',
        'dates': dates_details,
        'logs': logs_data
    })


@login_required
def therapist_on_call_history_view(request, pk):
    """
    History is ONLY for on-call therapists. If accessed, redirects to therapist master list
    and opens the on-call dates modal directly on the page ('dont want this page').
    """
    from django.urls import reverse
    therapist = get_object_or_404(TherapistMaster, pk=pk)

    if not therapist.is_on_call:
        messages.warning(request, f"'{therapist.therapist_name}' is a regular therapist. Scheduling and on-call date tracking is only available for on-call therapists.")
        return redirect('therapist_master_manage')

    return redirect(f"{reverse('therapist_master_manage')}?open_oncall_history={pk}")

@login_required
def therapist_on_call_history_export_excel(request, pk):
    """Export therapist's treatment and scheduling history to Excel."""
    import openpyxl
    from openpyxl.styles import Font, PatternFill, Alignment, Border, Side
    from Patient.models import TherapistBooking
    from Sheduling.models import PatientSnapshot

    therapist = get_object_or_404(TherapistMaster, pk=pk)
    bookings_qs = TherapistBooking.objects.filter(
        therapist=therapist
    ).select_related('time_slot', 'visit', 'therapy').order_by('-date', 'time_slot__slot_time')

    patient_ids = set(b.patient_id for b in bookings_qs if b.patient_id)
    patients_map = {p.id: p for p in PatientSnapshot.objects.filter(id__in=patient_ids)}

    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Treatment History"

    # Header styling
    header_font = Font(name="Calibri", size=11, bold=True, color="FFFFFF")
    header_fill = PatternFill(start_color="1F497D", end_color="1F497D", fill_type="solid")
    center_align = Alignment(horizontal="center", vertical="center")

    headers = [
        "Date", "Day", "Time Slot", "Therapy Name",
        "Patient Reg No", "Patient Name", "Room", "Status",
        "Bathing", "Helping", "Created At"
    ]
    ws.append(headers)
    for col_num in range(1, len(headers) + 1):
        cell = ws.cell(row=1, column=col_num)
        cell.font = header_font
        cell.fill = header_fill
        cell.alignment = center_align

    for b in bookings_qs:
        p = patients_map.get(b.patient_id)
        if not p and b.visit and getattr(b.visit, 'patient', None):
            p = b.visit.patient
        reg_no = p.pat_reg_no if p else '-'
        pat_name = p.pat_name if p else '-'
        room_no = b.visit.room.room_no if (b.visit and getattr(b.visit, 'room', None)) else '-'
        slot_str = str(getattr(b.time_slot, 'slot_name', '') or b.time_slot)
        therapy_str = b.therapy_name or (b.therapy.therapy_name if b.therapy else '-')

        ws.append([
            b.date.strftime('%Y-%m-%d'),
            b.date.strftime('%A'),
            slot_str,
            therapy_str,
            reg_no,
            pat_name,
            room_no,
            b.status,
            "Yes" if b.is_bathing else "No",
            "Yes" if b.is_helping_therapist_assignment else "No",
            b.created_at.strftime('%Y-%m-%d %H:%M') if b.created_at else '-'
        ])

    for col in ws.columns:
        max_len = max(len(str(cell.value or '')) for cell in col)
        col_letter = openpyxl.utils.get_column_letter(col[0].column)
        ws.column_dimensions[col_letter].width = max(max_len + 3, 12)

    response = HttpResponse(
        content_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet'
    )
    safe_name = therapist.therapist_name.replace(' ', '_')
    response['Content-Disposition'] = f'attachment; filename="treatment_history_{safe_name}_{therapist.therapist_code}.xlsx"'
    wb.save(response)
    return response
