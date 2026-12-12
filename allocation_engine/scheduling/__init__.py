"""
Scheduling orchestrator package (Layer 3A).

Must NEVER import `allocation_engine.rescheduling`, `reshedule`, or `resheduleMorningandNight`.
"""

from allocation_engine.scheduling.continuity_plan import build_continuity_plan_for_date
from allocation_engine.scheduling.visit_allocator import expand_therapies_for_visit
from allocation_engine.scheduling.bulk_allocator import bulk_allocate_for_date
from allocation_engine.scheduling.hard_conflict_recovery import (
    retry_hard_conflict_bookings_for_patient_date,
    retry_hard_conflict_bookings_for_therapy_downgrade,
)

__all__ = [
    'build_continuity_plan_for_date',
    'expand_therapies_for_visit',
    'bulk_allocate_for_date',
    'retry_hard_conflict_bookings_for_patient_date',
    'retry_hard_conflict_bookings_for_therapy_downgrade',
]
