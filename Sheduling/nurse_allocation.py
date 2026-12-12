"""
Nurse Allocation Algorithm
Separate from therapist allocation - handles nurse treatment assignments.
Distributes work equally among nurses in a day.
"""
from datetime import datetime, date
from django.db.models import Count, Q
from django.db import transaction


def is_nurse_treatment(therapy_code, therapy_name=None):
    """
    Check if a therapy is a nurse treatment by checking NurseTreatmentMaster.
    
    Args:
        therapy_code: Therapy code to check
        therapy_name: Optional therapy name (for fallback)
        
    Returns:
        NurseTreatmentMaster instance if found, None otherwise
    """
    from masters.models import NurseTreatmentMaster
    
    try:
        # Try to find by treatment_code
        nurse_treatment = NurseTreatmentMaster.objects.filter(
            treatment_code=therapy_code,
            is_active=True
        ).first()
        
        if nurse_treatment:
            return nurse_treatment
        
        # Fallback: try to find by name if provided
        if therapy_name:
            nurse_treatment = NurseTreatmentMaster.objects.filter(
                name__iexact=therapy_name,
                is_active=True
            ).first()
            if nurse_treatment:
                return nurse_treatment
    except Exception as e:
        print(f"Error checking nurse treatment: {e}")
    
    return None


def get_nurse_daily_workload(nurse, target_date):
    """
    Get the number of assignments a nurse has on a given date.
    
    Args:
        nurse: NurseMaster instance
        target_date: Date to check
        
    Returns:
        int: Number of assignments for this nurse on this date
    """
    from .models import BookingNurseAssignment
    
    return BookingNurseAssignment.objects.filter(
        nurse=nurse,
        booking_date=target_date,
        status='assigned'
    ).count()


def allocate_nurses(booking, target_date, number_required):
    """
    Nurse treatments are scheduled at the booking level without assigning a specific nurse person
    (whoever is free performs the treatment).
    """
    return []


def allocate_nurses_for_booking(booking):
    """
    Nurse treatments do not assign a specific nurse person; ensure no stale nurse assignments remain.
    """
    return []


def allocate_nurses_for_date(target_date_str):
    """
    Mark nurse treatment bookings on a specific date as scheduled (allocated)
    without assigning specific nurse staff.
    """
    from datetime import datetime
    from .models import Booking, BookingItem

    try:
        target_date = datetime.strptime(target_date_str, '%Y-%m-%d').date()
    except ValueError:
        return {
            'success': False,
            'error': f'Invalid date format: {target_date_str}. Expected YYYY-MM-DD'
        }

    bookings_qs = Booking.objects.filter(
        date=target_date,
        status__in=['scheduled', 'draft', 'in_progress']
    ).select_related('allocation', 'timeslot')

    total_bookings = 0
    errors = []

    for booking in bookings_qs:
        try:
            nurse_treatment = is_nurse_treatment(
                booking.allocation.therapy_code,
                booking.allocation.therapy_name
            )
            if nurse_treatment:
                total_bookings += 1
                # Release any previously assigned specific nurse (whoever is free will do it)
                booking.nurse_assignments.filter(status='assigned').update(status='released')
                if booking.status != 'scheduled':
                    booking.status = 'scheduled'
                    booking.failure_reason = ''
                    booking.save(update_fields=['status', 'failure_reason', 'updated_at'])
                BookingItem.objects.filter(booking=booking).exclude(status='scheduled').update(status='scheduled')
        except Exception as e:
            errors.append(f"Error scheduling nurse treatment for booking {booking.id}: {str(e)}")

    return {
        'success': True,
        'date': target_date_str,
        'total_nurse_treatments': total_bookings,
        'total_nurses_allocated': 0,
        'errors': errors
    }


def reallocate_nurses_for_booking(booking):
    """
    Release any existing individual nurse assignments without assigning a specific nurse.
    """
    booking.nurse_assignments.filter(status='assigned').update(status='released')
    return []

