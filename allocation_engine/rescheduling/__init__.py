"""
Rescheduling orchestrator package (Layer 3B).

Must NEVER import `allocation_engine.scheduling`, `final_allocation`,
`reshedule`, or `resheduleMorningandNight`.
"""

from allocation_engine.rescheduling.slot_attempter import attempt_allocate_slot
from allocation_engine.rescheduling.visit_rescheduler import (
    allocate_therapy_for_visit,
    expand_therapies_for_visit,
)
from allocation_engine.rescheduling.options_preview import (
    compute_reschedule_options_preview,
    preview_continuity_for_booking,
    preview_slot_reschedule,
)
from allocation_engine.rescheduling.leave_reassignment import process_reassignments
from allocation_engine.rescheduling.senior_swap_rescheduler import (
    execute_available_grade_or_swap_reschedule,
    is_donor_booking_excluded,
    is_lower_grade_therapist,
    is_senior_grade_name,
    is_senior_therapist,
    preview_available_grade_and_swap_options,
)

__all__ = [
    'attempt_allocate_slot',
    'expand_therapies_for_visit',
    'allocate_therapy_for_visit',
    'preview_continuity_for_booking',
    'preview_slot_reschedule',
    'compute_reschedule_options_preview',
    'process_reassignments',
    'is_senior_grade_name',
    'is_senior_therapist',
    'is_lower_grade_therapist',
    'is_donor_booking_excluded',
    'preview_available_grade_and_swap_options',
    'execute_available_grade_or_swap_reschedule',
]
