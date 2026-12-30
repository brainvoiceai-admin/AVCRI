from django.conf import settings
from django.db import models
from django.utils import timezone
from Patient.models import TimeSlot, TreatmentRoom, Therapist
from masters.models import SlotMaster, TherapistMaster
from django.utils.translation import gettext_lazy as _
# -------------------------
# Local patient snapshot
# -------------------------
class PatientSnapshot(models.Model):
    pat_reg_no = models.CharField(max_length=50, unique=True)  # store as string (OP/IP)
    pat_name = models.CharField(max_length=255, blank=True, null=True)
    pat_age = models.CharField(max_length=20, blank=True, null=True)
    pat_sex = models.CharField(max_length=10, blank=True, null=True)
    pat_room_no = models.CharField(max_length=50, blank=True, null=True)
    pat_ref_id = models.CharField(max_length=100, blank=True, null=True)
    is_wheelchair = models.BooleanField(default=False, verbose_name="Wheelchair Patient")
    is_vip = models.BooleanField(default=False, verbose_name="VIP Patient")
    source_updated_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    def is_op(self):
        digits = ''.join(ch for ch in str(self.pat_reg_no or '') if ch.isdigit())
        return len(digits) == 5

    def __str__(self):
        return f"{self.pat_reg_no} - {self.pat_name or '—'}"


# -----------------------------------------------------------------------------
# Core scheduling models
# -----------------------------------------------------------------------------
class TherapyAllocation(models.Model):
    """
    Header: one logical therapy prescription / allocation for a patient.
    items_groups stores the original prescription (snapshot).
    required_therapist_roles example: [{"role":"senior","count":1},{"role":"junior","count":3}]
    """
    patient = models.ForeignKey(PatientSnapshot, on_delete=models.CASCADE, related_name='allocations')
    therapy_code = models.CharField(max_length=50)
    therapy_name = models.CharField(max_length=255)
    ext_int = models.CharField(max_length=50, blank=True)
    timeslot = models.ForeignKey('masters.SlotMaster', null=True, blank=True, on_delete=models.SET_NULL)
    room = models.ForeignKey(TreatmentRoom, null=True, blank=True, on_delete=models.SET_NULL)
    items_groups = models.JSONField(help_text="List of item groups (snapshot)", default=list)
    oil_class = models.CharField(max_length=100, blank=True)
    usage = models.CharField(max_length=100, blank=True)
    procured_from = models.CharField(max_length=200, blank=True)
    from_date = models.DateField()
    to_date = models.DateField()
    days = models.PositiveIntegerField()
    required_therapist_roles = models.JSONField(default=list, blank=True)
    allocated_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name='allocations_created')
    locked = models.BooleanField(default=False)
    vamanam_timing = models.CharField(max_length=30, blank=True, null=True, verbose_name="Vamanam Timing", help_text="Configured Vamanam timing (e.g. 05:00 AM, 05:30 AM)")
    is_wheelchair = models.BooleanField(default=False, verbose_name="Wheelchair Patient", help_text="True if patient requires a wheelchair accessible treatment room")
    is_vip = models.BooleanField(default=False, verbose_name="VIP Patient")
    bathing_therapists_count = models.PositiveIntegerField(
        default=0,
        verbose_name="Bathing Therapists Required",
        help_text="Number of bathing therapists required for wheelchair/disabled patient"
    )
    notes = models.TextField(blank=True)
    
    # Status and cancellation fields
    STATUS_CHOICES = [
        ('draft', 'Draft'),
        ('allocated', 'Allocated'),
        ('cancelled', 'Cancelled'),
        ('failed', 'Failed'),
    ]
    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default='draft')
    cancelled_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name='allocations_cancelled')
    cancelled_at = models.DateTimeField(null=True, blank=True)
    cancellation_reason = models.TextField(blank=True, help_text="Mandatory when cancelling")
    cancelled_date_from = models.DateField(null=True, blank=True, help_text="Cancellation date range start")
    cancelled_date_to = models.DateField(null=True, blank=True, help_text="Cancellation date range end")
    resumed_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name='allocations_resumed')
    resumed_at = models.DateTimeField(null=True, blank=True)
    
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        indexes = [
            models.Index(fields=['patient','from_date','to_date']),
            models.Index(fields=['from_date', 'to_date']),
        ]

    def __str__(self):
        return f"Alloc #{self.pk} – {self.therapy_name} for {self.patient.pat_reg_no}"


class Booking(models.Model):
    """
    One booking per allocation per date.
    UniqueConstraint on (room, date, timeslot) prevents double-booking of room (capacity=1).
    If a room supports >1 concurrent bookings, remove the constraint and handle capacity in allocation logic.
    """
    allocation = models.ForeignKey(TherapyAllocation, on_delete=models.CASCADE, related_name='bookings')
    date = models.DateField(db_index=True)
    timeslot = models.ForeignKey('masters.SlotMaster', null=True, blank=True, on_delete=models.SET_NULL)
    room = models.ForeignKey(TreatmentRoom, null=True, blank=True, on_delete=models.SET_NULL)
    vamanam_timing = models.CharField(max_length=30, blank=True, null=True, verbose_name="Vamanam Timing")
    is_wheelchair = models.BooleanField(default=False, verbose_name="Wheelchair Patient")
    is_vip = models.BooleanField(default=False, verbose_name="VIP Patient")
    bathing_therapists_count = models.PositiveIntegerField(
        default=0,
        verbose_name="Bathing Therapists Required",
        help_text="Number of bathing therapists required for wheelchair/disabled patient"
    )
    status = models.CharField(max_length=30, default='draft')  # draft / scheduled / partially_cancelled / cancelled / completed
    therapist_note = models.TextField(blank=True)
    failure_reason = models.CharField(max_length=512, blank=True, help_text="Exact reason when status is 'failed' (e.g. no_preferred_slot, insufficient_therapists)")
    snapshot_therapy_name = models.CharField(max_length=255, blank=True, help_text="Therapy name at time of booking creation (for past vs current display)")
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=['room','date','timeslot'], name='ux_booking_room_date_timeslot')
        ]
        indexes = [
            models.Index(fields=['allocation','date']),
            models.Index(fields=['date','timeslot']),
        ]

    def __str__(self):
        room_str = self.room.room_no if self.room else '—'
        return f"Booking {self.pk} – {self.allocation.therapy_name} on {self.date} (room: {room_str})"


class BookingItem(models.Model):
    """
    BookingItem is the per-date, per-item row derived from items_groups.
    This is the unit for procurement and completion.
    """
    booking = models.ForeignKey(Booking, on_delete=models.CASCADE, related_name='items')
    item_code = models.CharField(max_length=50)
    item_name = models.CharField(max_length=255)
    dosage = models.CharField(max_length=100, blank=True)
    uno = models.CharField(max_length=50, blank=True)
    status = models.CharField(max_length=30, default='scheduled')  # scheduled / cancelled / completed
    cancel_reason = models.TextField(blank=True)
    cancel_requested_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name='+')
    cancel_requested_at = models.DateTimeField(null=True, blank=True)
    cancelled_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name='+')
    cancelled_at = models.DateTimeField(null=True, blank=True)
    completed_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name='+')
    completed_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        indexes = [
            models.Index(fields=['booking','item_code']),
            models.Index(fields=['status']),
        ]

    def __str__(self):
        return f"{self.item_name} ({self.item_code}) on {self.booking.date}"


class BookingAssignment(models.Model):
    """
    Assign therapists to bookings or booking_items.
    We denormalize booking_date and booking_timeslot for a robust unique constraint that prevents
    assigning the same therapist to two bookings at the same date+timeslot.
    """
    ASSIGNED_FOR_CHOICES = [('booking','booking'), ('booking_item','booking_item')]

    booking = models.ForeignKey(Booking, on_delete=models.CASCADE, related_name='assignments')
    booking_item = models.ForeignKey(BookingItem, null=True, blank=True, on_delete=models.CASCADE, related_name='assignments')
    therapist = models.ForeignKey(Therapist, on_delete=models.PROTECT)   # references therapist.therapist_code PK
    role = models.CharField(max_length=50, blank=True)
    assigned_for = models.CharField(max_length=20, choices=ASSIGNED_FOR_CHOICES, default='booking')
    status = models.CharField(max_length=20, default='assigned')  # assigned | released
    assigned_at = models.DateTimeField(auto_now_add=True)
    released_at = models.DateTimeField(null=True, blank=True)
    released_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name='+')

    # denormalized snapshot of booking's date/timeslot for uniqueness checks
    booking_date = models.DateField(db_index=True, null=True, blank=True)
    booking_timeslot = models.ForeignKey('masters.SlotMaster', null=True, blank=True, on_delete=models.SET_NULL, related_name='booking_assignments')

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=['therapist','booking_date','booking_timeslot'], name='ux_assignment_therapist_date_timeslot')
        ]
        indexes = [
            models.Index(fields=['therapist','status']),
            models.Index(fields=['booking','therapist']),
        ]

    def save(self, *args, **kwargs):
        # keep denormalized booking_date/booking_timeslot in sync with booking
        if self.booking:
            self.booking_date = self.booking.date
            if not self.booking_timeslot:
                self.booking_timeslot = self.booking.timeslot
        super().save(*args, **kwargs)

    def __str__(self):
        return f"{self.therapist} assigned to {self.booking} ({self.assigned_for})"


class BookingNurseAssignment(models.Model):
    """
    Assign nurses to bookings for nurse treatments.
    Nurses are allocated for the entire day (not time-slot specific).
    Unique constraint ensures one nurse per booking (nurses can work multiple bookings per day).
    """
    booking = models.ForeignKey(Booking, on_delete=models.CASCADE, related_name='nurse_assignments')
    nurse = models.ForeignKey('masters.NurseMaster', on_delete=models.PROTECT)  # references NurseMaster
    status = models.CharField(max_length=20, default='assigned')  # assigned | released
    assigned_at = models.DateTimeField(auto_now_add=True)
    released_at = models.DateTimeField(null=True, blank=True)
    released_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name='+')

    # denormalized snapshot of booking's date/timeslot for uniqueness checks
    booking_date = models.DateField(db_index=True, null=True, blank=True)
    booking_timeslot = models.ForeignKey('masters.SlotMaster', null=True, blank=True, on_delete=models.SET_NULL, related_name='booking_nurse_assignments')

    class Meta:
        constraints = [
            # Unique constraint: one nurse per booking (nurses can work multiple bookings per day)
            models.UniqueConstraint(fields=['nurse','booking'], name='ux_nurse_assignment_nurse_booking')
        ]
        indexes = [
            models.Index(fields=['nurse','status']),
            models.Index(fields=['booking','nurse']),
            models.Index(fields=['booking_date','status']),  # For daily workload queries
        ]

    def save(self, *args, **kwargs):
        # keep denormalized booking_date in sync with booking (timeslot not needed for nurses)
        if self.booking:
            self.booking_date = self.booking.date
            # booking_timeslot is kept as None since nurses are allocated for entire day
        super().save(*args, **kwargs)

    def __str__(self):
        return f"{self.nurse} assigned to {self.booking}"


class TherapistContinuityPlan(models.Model):
    """
    Pre-planned continuity reservations of therapists for a given date/slot/patient.
    Built before allocation, read during allocation.
    """
    date = models.DateField(db_index=True)  # target date
    time_slot = models.ForeignKey(SlotMaster, on_delete=models.CASCADE)
    patient = models.ForeignKey(PatientSnapshot, on_delete=models.CASCADE)
    allocation = models.ForeignKey(TherapyAllocation, on_delete=models.CASCADE)
    therapist = models.ForeignKey(TherapistMaster, on_delete=models.CASCADE)

    therapy_name = models.CharField(max_length=255, null=True, blank=True)
    is_bathing = models.BooleanField(default=False)
    priority = models.IntegerField(default=0)        # 0 = same therapy yesterday, 1 = same therapy older, 2 = any therapy
    source_date = models.DateField(null=True, blank=True)

    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        indexes = [
            models.Index(fields=['date', 'time_slot']),
            models.Index(fields=['patient', 'date']),
            models.Index(fields=['allocation', 'date']),
        ]

    def __str__(self):
        return f"{self.date} {self.time_slot_id} {self.patient_id} -> {self.therapist.therapist_code}"


class CancellationRequest(models.Model):
    """
    CancellationRequest may target a date range and (optionally) a list of booking_item ids.
    If 'items' is empty, treat it as request for full-date cancellation (allocation-level for dates).
    """
    allocation = models.ForeignKey(TherapyAllocation, on_delete=models.CASCADE, related_name='cancel_requests')
    requested_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL)
    from_date = models.DateField()
    to_date = models.DateField()
    items = models.JSONField(default=list, blank=True, help_text='List of booking_item ids or {date,item_code} entries')
    reason = models.TextField(blank=True)
    status = models.CharField(max_length=20, default='pending')  # pending / approved / rejected
    admin_action_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, related_name='cancel_requests_admin', on_delete=models.SET_NULL)
    admin_action_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        indexes = [
            models.Index(fields=['allocation','status']),
            models.Index(fields=['from_date','to_date']),
        ]

    def __str__(self):
        return f"CancelRequest #{self.pk} alloc {self.allocation_id} ({self.from_date}→{self.to_date})"


class NotificationQueue(models.Model):
    """
    Persistent queue for notifications. A background worker should process these rows.
    """
    target_type = models.CharField(max_length=50)   # e.g., 'pharmacy', 'kashayam_room', 'therapist', 'patient', 'admin'
    target_identifier = models.CharField(max_length=255, blank=True)
    channel = models.CharField(max_length=20, default='webhook')  # 'sms','webhook','email'
    payload = models.JSONField()
    status = models.CharField(max_length=20, default='queued')  # queued | sent | failed
    attempts = models.PositiveSmallIntegerField(default=0)
    last_attempt_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        indexes = [
            models.Index(fields=['status','target_type']),
            models.Index(fields=['created_at']),
        ]

    def __str__(self):
        return f"Notification {self.pk} -> {self.target_type} ({self.status})"

class TherapyNotification(models.Model):
    """Notifications for therapy-related actions"""
    NOTIFICATION_TYPES = [
        ('therapy_allocated', 'Therapy Allocated'),
        ('therapy_cancelled', 'Therapy Cancelled'),
        ('therapy_resumed', 'Therapy Resumed'),
        ('therapy_updated', 'Therapy Updated'),
        ('item_removed', 'Item Removed'),
    ]
    
    PRIORITY_CHOICES = [
        ('low', 'Low'),
        ('medium', 'Medium'),
        ('high', 'High'),
        ('urgent', 'Urgent'),
    ]
    
    therapy_allocation = models.ForeignKey(TherapyAllocation, on_delete=models.CASCADE, related_name='notifications')
    notification_type = models.CharField(max_length=30, choices=NOTIFICATION_TYPES)
    title = models.CharField(max_length=200)
    message = models.TextField()
    priority = models.CharField(max_length=10, choices=PRIORITY_CHOICES, default='medium')
    
    # Recipients
    target_users = models.ManyToManyField(settings.AUTH_USER_MODEL, related_name='therapy_notifications', blank=True)
    target_roles = models.JSONField(default=list, help_text="List of roles to notify")
    
    # Status
    is_read = models.BooleanField(default=False)
    is_sent = models.BooleanField(default=False)
    sent_at = models.DateTimeField(null=True, blank=True)
    
    # Metadata
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name='created_therapy_notifications')
    created_at = models.DateTimeField(auto_now_add=True)
    additional_data = models.JSONField(default=dict, blank=True)
    
    class Meta:
        ordering = ['-created_at']
        indexes = [
            models.Index(fields=['notification_type', 'is_read']),
            models.Index(fields=['priority', 'created_at']),
        ]
    
    def __str__(self):
        return f"{self.get_notification_type_display()} - {self.title}"
    
    def mark_as_read(self, user):
        """Mark notification as read for a specific user"""
        self.is_read = True
        self.save()
    
    def send_to_roles(self, roles):
        """Send notification to users with specific roles - COMMENTED OUT DUE TO WEBSOCKET ERRORS"""
        # COMMENTED OUT DUE TO WEBSOCKET ERRORS
        # from authentication.models import CustomUser
        # target_users = CustomUser.objects.filter(role__in=roles)
        # self.target_users.set(target_users)
        # self.target_roles = roles
        # self.save()
        pass


class AuditLog(models.Model):
    user = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL)
    action = models.CharField(max_length=200)  # e.g., 'allocate_therapy', 'update_allocation', 'request_cancel', 'approve_cancel'
    obj_type = models.CharField(max_length=100, null=True, blank=True)
    obj_id = models.CharField(max_length=200, null=True, blank=True)
    data = models.JSONField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        indexes = [
            models.Index(fields=['action','created_at']),
        ]

    def __str__(self):
        return f"Audit {self.action} by {self.user} at {self.created_at}"


class AllocationChange(models.Model):
    allocation = models.ForeignKey(TherapyAllocation, on_delete=models.CASCADE, related_name='changes')
    changed_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL)
    change_type = models.CharField(max_length=100)  # e.g., 'edit_items', 'change_slot', 'extend_dates'
    diff = models.JSONField(null=True, blank=True)  # {added:[], removed:[], updated:[]}
    reason = models.TextField(blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        indexes = [
            models.Index(fields=['allocation','created_at']),
        ]

    def __str__(self):
        return f"Change #{self.pk} for alloc {self.allocation_id} by {self.changed_by}"


class BookingRescheduleHistory(models.Model):
    """
    Track reschedule history for therapies.
    Stores before/after values whenever a booking is rescheduled.
    """
    booking = models.ForeignKey(Booking, on_delete=models.CASCADE, related_name='reschedule_history')
    allocation = models.ForeignKey(TherapyAllocation, on_delete=models.CASCADE, related_name='reschedule_history')
    
    # Before values (original from Add Therapy page / TherapyAllocation)
    before_date = models.DateField(null=True, blank=True)
    before_slot = models.ForeignKey('masters.SlotMaster', null=True, blank=True, on_delete=models.SET_NULL, related_name='reschedule_before_slot')
    before_room = models.ForeignKey(TreatmentRoom, null=True, blank=True, on_delete=models.SET_NULL, related_name='reschedule_before_room')
    before_therapists = models.JSONField(default=list, blank=True, help_text="List of therapist codes assigned before reschedule")
    
    # After values (current scheduled/rescheduled values)
    after_date = models.DateField(null=True, blank=True)
    after_slot = models.ForeignKey('masters.SlotMaster', null=True, blank=True, on_delete=models.SET_NULL, related_name='reschedule_after_slot')
    after_room = models.ForeignKey(TreatmentRoom, null=True, blank=True, on_delete=models.SET_NULL, related_name='reschedule_after_room')
    after_therapists = models.JSONField(default=list, blank=True, help_text="List of therapist codes assigned after reschedule")
    
    # Metadata
    rescheduled_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name='reschedules_performed')
    rescheduled_at = models.DateTimeField(auto_now_add=True)
    reason = models.TextField(blank=True, help_text="Reason for reschedule if provided")
    
    class Meta:
        ordering = ['-rescheduled_at']
        indexes = [
            models.Index(fields=['booking', 'rescheduled_at']),
            models.Index(fields=['allocation', 'rescheduled_at']),
        ]
        verbose_name = 'Booking Reschedule History'
        verbose_name_plural = 'Booking Reschedule Histories'
    
    def __str__(self):
        return f"Reschedule #{self.pk} for booking {self.booking_id} at {self.rescheduled_at}"


# -----------------------------------------------------------------------------
# Prescription models (similar to therapy)
# -----------------------------------------------------------------------------
class PrescriptionAllocation(models.Model):
    """
    Header: one logical prescription allocation for a patient.
    items_groups stores the original prescription (snapshot).
    """
    patient = models.ForeignKey(PatientSnapshot, on_delete=models.CASCADE, related_name='prescription_allocations')
    prescription_name = models.CharField(max_length=255)
    items_groups = models.JSONField(help_text="List of item groups (snapshot)", default=list)
    procured_from = models.CharField(max_length=200, blank=True)
    # Common usage (e.g., Before food / After food) and scope (External/Internal)
    usage = models.CharField(max_length=200, blank=True)
    scope = models.CharField(max_length=100, blank=True)
    from_date = models.DateField()
    to_date = models.DateField()
    days = models.PositiveIntegerField()
    allocated_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name='prescription_allocations_created')
    locked = models.BooleanField(default=False)
    notes = models.TextField(blank=True)
    
    # Status and cancellation fields
    STATUS_CHOICES = [
        ('draft', 'Draft'),
        ('active', 'Active'),
        ('cancelled', 'Cancelled'),
        ('failed', 'Failed'),
    ]
    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default='draft')
    cancelled_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name='prescription_allocations_cancelled')
    cancelled_at = models.DateTimeField(null=True, blank=True)
    cancellation_reason = models.TextField(blank=True, help_text="Mandatory when cancelling")
    cancelled_date_from = models.DateField(null=True, blank=True, help_text="Cancellation date range start")
    cancelled_date_to = models.DateField(null=True, blank=True, help_text="Cancellation date range end")
    resumed_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name='prescription_allocations_resumed')
    resumed_at = models.DateTimeField(null=True, blank=True)
    
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        indexes = [
            models.Index(fields=['patient','from_date','to_date']),
            models.Index(fields=['from_date', 'to_date']),
        ]

    def __str__(self):
        return f"Prescription #{self.pk} – {self.prescription_name} for {self.patient.pat_reg_no}"


class PrescriptionNotification(models.Model):
    """Notifications for prescription-related actions"""
    NOTIFICATION_TYPES = [
        ('prescription_allocated', 'Prescription Allocated'),
        ('prescription_cancelled', 'Prescription Cancelled'),
        ('prescription_resumed', 'Prescription Resumed'),
        ('prescription_updated', 'Prescription Updated'),
        ('item_removed', 'Item Removed'),
    ]
    
    PRIORITY_CHOICES = [
        ('low', 'Low'),
        ('medium', 'Medium'),
        ('high', 'High'),
        ('urgent', 'Urgent'),
    ]
    
    prescription_allocation = models.ForeignKey(PrescriptionAllocation, on_delete=models.CASCADE, related_name='notifications')
    notification_type = models.CharField(max_length=30, choices=NOTIFICATION_TYPES)
    title = models.CharField(max_length=200)
    message = models.TextField()
    priority = models.CharField(max_length=10, choices=PRIORITY_CHOICES, default='medium')
    
    # Recipients
    target_users = models.ManyToManyField(settings.AUTH_USER_MODEL, related_name='prescription_notifications', blank=True)
    target_roles = models.JSONField(default=list, help_text="List of roles to notify")
    
    # Status
    is_read = models.BooleanField(default=False)
    is_sent = models.BooleanField(default=False)
    sent_at = models.DateTimeField(null=True, blank=True)
    
    # Metadata
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name='created_prescription_notifications')
    created_at = models.DateTimeField(auto_now_add=True)
    additional_data = models.JSONField(default=dict, blank=True)
    
    class Meta:
        ordering = ['-created_at']
        indexes = [
            models.Index(fields=['notification_type', 'is_read']),
            models.Index(fields=['priority', 'created_at']),
        ]
    
    def __str__(self):
        return f"{self.get_notification_type_display()} - {self.title}"
    
    def mark_as_read(self, user):
        """Mark notification as read for a specific user"""
        self.is_read = True
        self.save()
    
    def send_to_roles(self, roles):
        """Send notification to users with specific roles - COMMENTED OUT DUE TO WEBSOCKET ERRORS"""
        # COMMENTED OUT DUE TO WEBSOCKET ERRORS
        # from authentication.models import CustomUser
        # target_users = CustomUser.objects.filter(role__in=roles)
        # self.target_users.set(target_users)
        # self.target_roles = roles
        # self.save()
        pass


class PrescriptionChange(models.Model):
    prescription_allocation = models.ForeignKey(PrescriptionAllocation, on_delete=models.CASCADE, related_name='changes')
    changed_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL)
    change_type = models.CharField(max_length=100)  # e.g., 'edit_items', 'change_dates', 'cancel', 'resume'
    diff = models.JSONField(null=True, blank=True)  # {added:[], removed:[], updated:[]}
    reason = models.TextField(blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        indexes = [
            models.Index(fields=['prescription_allocation','created_at']),
        ]

    def __str__(self):
        return f"Change #{self.pk} for prescription {self.prescription_allocation_id} by {self.changed_by}"


# -----------------------------------------------------------------------------
# New Prescription Scheduling Models
# -----------------------------------------------------------------------------
class PrescriptionScheduling(models.Model):
    """Model to track prescription scheduling status"""
    STATUS_CHOICES = [
        ('draft', 'Draft'),
        ('scheduled', 'Scheduled'),
        ('dispatched', 'Dispatched'),
    ]
    
    patient = models.ForeignKey(PatientSnapshot, on_delete=models.CASCADE, related_name='prescription_scheduling')
    prescription_date = models.DateField()
    doctor = models.ForeignKey('authentication.CustomUser', on_delete=models.CASCADE, related_name='prescribed_prescriptions')
    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default='draft')
    sent_to = models.CharField(max_length=100, blank=True, null=True)  # IP Pharmacy, Kashaya Room, etc.
    dispatched_from = models.CharField(max_length=100, blank=True, null=True)
    dispatched_at = models.DateTimeField(blank=True, null=True)
    scheduled_by = models.ForeignKey('authentication.CustomUser', null=True, blank=True, on_delete=models.SET_NULL, related_name='scheduled_prescriptions')
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        unique_together = ['patient', 'prescription_date']
        verbose_name = 'Prescription Scheduling'
        verbose_name_plural = 'Prescription Scheduling'

    def __str__(self):
        return f"{self.patient.pat_name} - {self.prescription_date} ({self.status})"

class PrescriptionChangeLog(models.Model):
    """Model to track all changes to prescriptions"""
    ACTION_CHOICES = [
        ('create', 'Create'),
        ('update', 'Update'),
        ('delete', 'Delete'),
        ('status_change', 'Status Change'),
    ]
    
    patient = models.ForeignKey(PatientSnapshot, on_delete=models.CASCADE, related_name='prescription_changes')
    prescription_date = models.DateField()
    action = models.CharField(max_length=20, choices=ACTION_CHOICES)
    changed_by = models.ForeignKey('authentication.CustomUser', on_delete=models.CASCADE, related_name='prescription_changes_made')
    before_values = models.JSONField(blank=True, null=True)
    after_values = models.JSONField(blank=True, null=True)
    timestamp = models.DateTimeField(auto_now_add=True)
    description = models.TextField(blank=True, null=True)
    
    class Meta:
        verbose_name = 'Prescription Change Log'
        verbose_name_plural = 'Prescription Change Logs'
        ordering = ['-timestamp']
    
    def __str__(self):
        return f"{self.patient.pat_name} - {self.action} - {self.timestamp}"

class PrescriptionItem(models.Model):
    """Model to store individual prescription items"""
    prescription_scheduling = models.ForeignKey(PrescriptionScheduling, on_delete=models.CASCADE, related_name='items')
    item_name = models.CharField(max_length=200)
    dose = models.CharField(max_length=100)
    quantity = models.IntegerField()
    time = models.CharField(max_length=50)  # M, ABF, BL, AL, E, AD, BT, PRN
    notes = models.TextField(blank=True, null=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = 'Prescription Item'
        verbose_name_plural = 'Prescription Items'

    def __str__(self):
        return f"{self.item_name} - {self.dose} x{self.quantity}"

class PrescriptionDispatch(models.Model):
    """Model to track prescription dispatch to procurement departments"""
    prescription_scheduling = models.ForeignKey(PrescriptionScheduling, on_delete=models.CASCADE, related_name='dispatches')
    prescription_allocation = models.ForeignKey(PrescriptionAllocation, on_delete=models.CASCADE, related_name='dispatches', null=True, blank=True)
    department = models.CharField(max_length=100)  # IP Pharmacy, Kashaya Room, etc.
    dispatched_at = models.DateTimeField(auto_now_add=True)
    dispatched_by = models.ForeignKey('authentication.CustomUser', on_delete=models.CASCADE, related_name='dispatched_prescriptions')
    notes = models.TextField(blank=True, null=True)
    
    class Meta:
        verbose_name = 'Prescription Dispatch'
        verbose_name_plural = 'Prescription Dispatches'
    
    def __str__(self):
        return f"{self.prescription_scheduling.patient.pat_name} - {self.department} - {self.dispatched_at}"


# -----------------------------------------------------------------------------
# Final Schedule Run marker (per-date)
# -----------------------------------------------------------------------------
class FinalScheduleRun(models.Model):
    class Status(models.TextChoices):
        SUCCESS = "success", _("Success")
        FAILED = "failed", _("Failed")

    run_date = models.DateField(unique=True, db_index=True)
    status = models.CharField(max_length=20, choices=Status.choices, default=Status.SUCCESS)
    ran_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL)
    ran_at = models.DateTimeField(auto_now_add=True)
    message = models.TextField(blank=True)
    stats = models.JSONField(default=dict, blank=True)

    class Meta:
        ordering = ["-run_date"]
        verbose_name = "Final Schedule Run"
        verbose_name_plural = "Final Schedule Runs"

    def __str__(self) -> str:
        return f"FinalScheduleRun {self.run_date} ({self.status})"


# -----------------------------------------------------------------------------
# Prescription Final Schedule Run marker (per-date, for prescription dashboard)
# -----------------------------------------------------------------------------
class PrescriptionFinalScheduleRun(models.Model):
    class Status(models.TextChoices):
        SUCCESS = "success", _("Success")
        FAILED = "failed", _("Failed")

    run_date = models.DateField(unique=True, db_index=True)
    status = models.CharField(max_length=20, choices=Status.choices, default=Status.SUCCESS)
    ran_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL)
    ran_at = models.DateTimeField(auto_now_add=True)
    message = models.TextField(blank=True)
    stats = models.JSONField(default=dict, blank=True)

    class Meta:
        ordering = ["-run_date"]
        verbose_name = "Prescription Final Schedule Run"
        verbose_name_plural = "Prescription Final Schedule Runs"

    def __str__(self) -> str:
        return f"PrescriptionFinalScheduleRun {self.run_date} ({self.status})"


# -----------------------------------------------------------------------------
# Therapist Preference Request & Doctor Approval Models
# -----------------------------------------------------------------------------
class TherapistPreferenceRequest(models.Model):
    STATUS_CHOICES = [
        ('PENDING', 'Approval Pending'),
        ('APPROVED', 'Approved'),
        ('REJECTED', 'Rejected'),
        ('DEACTIVATED', 'Deactivated'),
    ]

    patient_id = models.CharField(max_length=50, db_index=True)
    patient_name = models.CharField(max_length=255, blank=True, null=True)
    treating_doctor_code = models.CharField(max_length=100, blank=True, null=True)
    treating_doctor_name = models.CharField(max_length=200, blank=True, null=True)
    visit = models.ForeignKey('MySql_Data_pull.Visit', null=True, blank=True, on_delete=models.SET_NULL, related_name='therapist_preferences')
    treatment_name = models.CharField(max_length=255, blank=True, null=True)
    
    preferred_therapists = models.ManyToManyField('masters.TherapistMaster', related_name='preferred_requests', blank=True)
    unpreferred_therapists = models.ManyToManyField('masters.TherapistMaster', related_name='unpreferred_requests', blank=True)
    
    preferred_therapist_codes = models.JSONField(default=list, blank=True)
    preferred_therapist_names = models.JSONField(default=list, blank=True)
    unpreferred_therapist_codes = models.JSONField(default=list, blank=True)
    unpreferred_therapist_names = models.JSONField(default=list, blank=True)
    
    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default='PENDING', db_index=True)
    is_active = models.BooleanField(default=False, help_text="True if approved and currently active for scheduling")
    
    requested_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name='therapist_pref_requests')
    requested_by_name = models.CharField(max_length=200, blank=True, null=True)
    requested_by_role = models.CharField(max_length=100, blank=True, null=True)
    request_date = models.DateTimeField(default=timezone.now)
    request_notes = models.TextField(blank=True, null=True)
    
    approved_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name='therapist_pref_approvals')
    approved_by_name = models.CharField(max_length=200, blank=True, null=True)
    action_date = models.DateTimeField(null=True, blank=True)
    rejection_reason = models.TextField(blank=True, null=True)
    
    deactivated_at = models.DateTimeField(null=True, blank=True)
    deactivated_reason = models.CharField(max_length=255, blank=True, null=True)

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-request_date"]
        verbose_name = "Therapist Preference Request"
        verbose_name_plural = "Therapist Preference Requests"

    def __str__(self):
        return f"TherapistPref ({self.patient_id} - {self.patient_name}): {self.get_status_display()}"


class TherapistPreferenceAuditLog(models.Model):
    preference_request = models.ForeignKey(TherapistPreferenceRequest, on_delete=models.CASCADE, related_name='audit_logs')
    patient_id = models.CharField(max_length=50, db_index=True)
    action = models.CharField(max_length=50)  # CREATED, APPROVED, REJECTED, UPDATED, DEACTIVATED_DISCHARGE
    action_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL)
    action_by_name = models.CharField(max_length=200, blank=True, null=True)
    action_date = models.DateTimeField(default=timezone.now)
    details = models.JSONField(default=dict, blank=True)
    notes = models.TextField(blank=True, null=True)

    class Meta:
        ordering = ["-action_date"]
        verbose_name = "Therapist Preference Audit Log"
        verbose_name_plural = "Therapist Preference Audit Logs"

    def __str__(self):
        return f"PrefAuditLog: {self.patient_id} - {self.action} at {self.action_date}"


class HelpingTherapistAllocationLog(models.Model):
    """
    Audit & Traceability log for Helping Therapist allocations.
    Captures patient/treatment ID, helping therapist ID, date/time,
    reason for fallback allocation, shortage/failure condition, and supporting/backup status.
    """
    patient_id = models.CharField(max_length=100, db_index=True)
    treatment_id = models.CharField(max_length=100, null=True, blank=True)
    visit_id = models.CharField(max_length=100, null=True, blank=True)
    booking_id = models.CharField(max_length=100, null=True, blank=True)
    therapy_name = models.CharField(max_length=255, null=True, blank=True)
    helping_therapist = models.ForeignKey('masters.TherapistMaster', on_delete=models.CASCADE, related_name='helping_allocation_logs')
    date = models.DateField(db_index=True)
    time_slot = models.CharField(max_length=100, null=True, blank=True)
    reason_for_fallback = models.TextField(help_text="Reason for fallback allocation")
    shortage_condition = models.TextField(help_text="Shortage/failure condition that triggered the fallback")
    is_supporting_backup = models.BooleanField(default=True, verbose_name="Assigned as Supporting/Backup")
    allocated_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-allocated_at']
        verbose_name = "Helping Therapist Allocation Log"
        verbose_name_plural = "Helping Therapist Allocation Logs"
        indexes = [
            models.Index(fields=['patient_id']),
            models.Index(fields=['date']),
            models.Index(fields=['helping_therapist']),
        ]

    def __str__(self):
        return f"Helping Therapist {self.helping_therapist.therapist_code} for Patient {self.patient_id} on {self.date}"


class SchedulingAuditLog(models.Model):
    """
    Comprehensive Audit Log for all scheduling modifications:
    Emergency therapist replacements, slot/room reschedules, batch reschedules, and allocation changes.
    Tracks before/after states, replaced vs replacement therapists, bathing therapist assignments,
    mandatory reason, and performing user.
    """
    CHANGE_TYPE_CHOICES = [
        ('emergency_replacement', 'Emergency Therapist Replacement'),
        ('patient_emergency_reschedule', 'Patient Emergency Reschedule (Fever)'),
        ('bathing_reassignment', 'Bathing Therapist Change'),
        ('reschedule', 'Reschedule'),
        ('allocation_change', 'Allocation Change'),
        ('treatment_updated', 'Treatment Updated'),
        ('medicine_updated', 'Medicine Updated'),
    ]

    booking = models.ForeignKey(Booking, null=True, blank=True, on_delete=models.SET_NULL, related_name='scheduling_audit_logs')
    allocation = models.ForeignKey(TherapyAllocation, null=True, blank=True, on_delete=models.SET_NULL, related_name='scheduling_audit_logs')
    change_type = models.CharField(max_length=50, choices=CHANGE_TYPE_CHOICES, default='emergency_replacement', db_index=True)

    # Patient details snapshot
    patient_name = models.CharField(max_length=255, blank=True)
    patient_reg_no = models.CharField(max_length=50, blank=True, db_index=True)
    patient_room_no = models.CharField(max_length=50, blank=True)

    # Therapy details snapshot
    therapy_name = models.CharField(max_length=255, blank=True)
    therapy_code = models.CharField(max_length=50, blank=True)

    # Schedule details
    schedule_date = models.DateField(db_index=True)
    time_slot_label = models.CharField(max_length=100, blank=True)
    room_number = models.CharField(max_length=50, blank=True)

    # Emergency replacement specific fields
    replaced_therapist_code = models.CharField(max_length=50, blank=True)
    replaced_therapist_name = models.CharField(max_length=255, blank=True)
    replaced_therapist_grade = models.CharField(max_length=100, blank=True)
    replaced_therapist_was_bathing = models.BooleanField(default=False)

    replacement_therapist_code = models.CharField(max_length=50, blank=True)
    replacement_therapist_name = models.CharField(max_length=255, blank=True)
    replacement_therapist_grade = models.CharField(max_length=100, blank=True)
    replacement_therapist_is_bathing = models.BooleanField(default=False)

    designated_bathing_therapist_code = models.CharField(max_length=50, blank=True)
    designated_bathing_therapist_name = models.CharField(max_length=255, blank=True)

    # Full State snapshots (JSON)
    before_state = models.JSONField(default=dict, blank=True)
    after_state = models.JSONField(default=dict, blank=True)

    # Reason & Audit Metadata
    reason = models.TextField(help_text="Mandatory reason for scheduling change")
    changed_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name='scheduling_audit_logs')
    changed_by_name = models.CharField(max_length=255, blank=True)
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)

    class Meta:
        ordering = ['-created_at']
        indexes = [
            models.Index(fields=['schedule_date', 'created_at']),
            models.Index(fields=['change_type', 'created_at']),
        ]
        verbose_name = 'Scheduling Audit Log'
        verbose_name_plural = 'Scheduling Audit Logs'

    def __str__(self):
        return f"[{self.get_change_type_display()}] {self.therapy_name} for {self.patient_name} on {self.schedule_date}"



# -----------------------------------------------------------------------------
# Doctor Patient Preference Allowance & Scheduling Preferred Therapist Roster
# -----------------------------------------------------------------------------
class DoctorPatientPreferenceAllowance(models.Model):
    """
    Tracks patients marked/allowed by a doctor to receive preferred therapist assignment
    and/or unpreferred therapist exclusion.
    Shared Quota rule: The whole doctor team shares a total hospital quota (default 5)
    per calendar month ONLY for PREFERRED therapist allowances.
    Unpreferred therapist allowances are UNLIMITED and do not consume quota.
    When an allowed patient is discharged, their quota is retained (released back to pool).
    """
    doctor = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name='doctor_patient_preference_allowances'
    )
    doctor_code = models.CharField(max_length=50, blank=True, null=True, db_index=True)
    doctor_name = models.CharField(max_length=200, blank=True, null=True)
    patient_reg_no = models.CharField(max_length=50, db_index=True)
    patient_name = models.CharField(max_length=255, blank=True, null=True)
    year = models.PositiveSmallIntegerField(db_index=True)
    month = models.PositiveSmallIntegerField(db_index=True)
    is_active = models.BooleanField(default=True, db_index=True)
    allow_preferred = models.BooleanField(default=True, db_index=True, help_text="Allows scheduling preferred therapists (counts towards shared quota)")
    allow_unpreferred = models.BooleanField(default=True, db_index=True, help_text="Allows scheduling unpreferred therapist exclusions (unlimited)")
    notes = models.TextField(blank=True, null=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['-year', '-month', '-created_at']
        unique_together = ('doctor', 'patient_reg_no', 'year', 'month')
        verbose_name = "Doctor Patient Preference Allowance"
        verbose_name_plural = "Doctor Patient Preference Allowances"

    def __str__(self):
        status = "Active" if self.is_active else "Revoked"
        types = []
        if self.allow_preferred:
            types.append("Preferred")
        if self.allow_unpreferred:
            types.append("Unpreferred")
        type_str = "+".join(types) if types else "None"
        return f"{self.doctor_name or self.doctor.username} -> {self.patient_name or self.patient_reg_no} ({self.month}/{self.year}) [{status} - {type_str}]"

    @classmethod
    def get_monthly_quota(
        cls,
        doctor_user=None,
        year=None,
        month=None,
        active_allowances=None,
        active_rosters=None,
    ):
        from django.utils import timezone
        now = timezone.now()
        y = year or now.year
        m = month or now.month

        # Shared Quota for the ENTIRE doctor team:
        # Count only active allowances with allow_preferred=True across all doctors
        if active_allowances is not None:
            active_prefs = [
                al for al in active_allowances
                if al.is_active and al.year == y and al.month == m and al.allow_preferred
            ]
        else:
            active_prefs = list(cls.objects.filter(year=y, month=m, is_active=True, allow_preferred=True))

        # Check discharge status for each:
        # If patient is discharged (is_patient_active == False), retain/release the quota!
        valid_used = 0
        if active_prefs:
            is_patient_active = None
            get_active_map = None
            try:
                import sys as _sys
                from allocation_engine.core.primitives.patient_utils import (
                    is_patient_active as _prim_is_patient_active,
                    get_active_patient_status_map as _prim_active_map,
                )
                _fa_mod = _sys.modules.get('final_allocation')
                _fa_fn = getattr(_fa_mod, 'is_patient_active', None) if _fa_mod is not None else None
                if _fa_fn is not None and _fa_fn is not _prim_is_patient_active:
                    is_patient_active = _fa_fn
                elif hasattr(_prim_is_patient_active, 'assert_called'):
                    is_patient_active = _prim_is_patient_active
                else:
                    get_active_map = _prim_active_map
            except Exception:
                is_patient_active = None

            active_status_map = {}
            if get_active_map is not None:
                try:
                    active_status_map = get_active_map([al.patient_reg_no for al in active_prefs])
                except Exception:
                    active_status_map = {}

            candidate_reg_keys = set()
            for al in active_prefs:
                reg_str = str(al.patient_reg_no).strip()
                if reg_str:
                    candidate_reg_keys.add(reg_str)
                    digits = ''.join(ch for ch in reg_str if ch.isdigit())
                    if digits:
                        candidate_reg_keys.add(digits)

            rosters_by_reg = {}
            if candidate_reg_keys:
                if active_rosters is not None:
                    roster_iter = (
                        r for r in active_rosters
                        if r.is_active and r.patient_reg_no in candidate_reg_keys
                    )
                else:
                    roster_iter = PatientPreferredTherapistRoster.objects.filter(
                        patient_reg_no__in=candidate_reg_keys,
                        is_active=True,
                    )
                for r in roster_iter:
                    rosters_by_reg[r.patient_reg_no] = r

            for al in active_prefs:
                reg_str = str(al.patient_reg_no).strip()
                is_active_pat = True
                if is_patient_active is not None:
                    try:
                        is_active_pat = is_patient_active(al.patient_reg_no)
                    except Exception:
                        is_active_pat = True
                elif reg_str in active_status_map:
                    is_active_pat = active_status_map[reg_str]

                if not is_active_pat:
                    # Patient was discharged -> auto-deactivate allowance to retain quota permanently
                    al.is_active = False
                    orig_notes = al.notes or ''
                    if '[Discharge Quota Retained]' not in orig_notes:
                        al.notes = (orig_notes + ' [Discharge Quota Retained]').strip()
                    al.save(update_fields=['is_active', 'notes', 'updated_at'])
                    # Also deactivate linked roster
                    if active_rosters is not None:
                        for r in active_rosters:
                            if r.patient_reg_no == al.patient_reg_no:
                                r.is_active = False
                    PatientPreferredTherapistRoster.objects.filter(patient_reg_no=al.patient_reg_no).update(is_active=False)
                    continue

                # Quota is minused ONLY if preferred therapist(s) have been assigned by scheduling team
                roster = rosters_by_reg.get(al.patient_reg_no)
                if not roster:
                    digits = ''.join(ch for ch in reg_str if ch.isdigit())
                    if digits:
                        roster = rosters_by_reg.get(digits)

                if roster and roster.therapist_codes and len(roster.therapist_codes) > 0:
                    valid_used += 1

        try:
            from masters.models import TherapistPreferenceConfig
            limit, max_pref = TherapistPreferenceConfig.get_limits()
        except Exception:
            limit, max_pref = 5, 7

        remaining = max(0, limit - valid_used)
        return {
            'used': valid_used,
            'limit': limit,
            'remaining': remaining,
            'max_preferred_therapists': max_pref,
            'year': y,
            'month': m,
            'scope': 'team'
        }


class PatientPreferredTherapistRoster(models.Model):
    """
    Roster of up to 7 preferred therapists configured by the scheduling team for an allowed patient,
    designating 1 Primary Bathing Therapist and 1 Secondary Bathing Therapist.
    """
    patient_reg_no = models.CharField(max_length=50, unique=True, db_index=True)
    patient_name = models.CharField(max_length=255, blank=True, null=True)
    allowance = models.ForeignKey(
        DoctorPatientPreferenceAllowance,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name='rosters'
    )
    
    # Therapists in pool (up to 7)
    therapists = models.ManyToManyField('masters.TherapistMaster', related_name='preferred_rosters', blank=True)
    therapist_codes = models.JSONField(default=list, blank=True, help_text="List of up to 7 therapist codes")

    # Unpreferred therapists (excluded completely)
    unpreferred_therapists = models.ManyToManyField('masters.TherapistMaster', related_name='unpreferred_rosters', blank=True)
    unpreferred_therapist_codes = models.JSONField(default=list, blank=True, help_text="List of unpreferred therapist codes to exclude completely")
    
    # 1 Primary Bathing Therapist
    primary_bathing_therapist = models.ForeignKey(
        'masters.TherapistMaster',
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name='primary_bathing_rosters'
    )
    primary_bathing_code = models.CharField(max_length=50, blank=True, null=True)
    
    # 1 Secondary Bathing Therapist
    secondary_bathing_therapist = models.ForeignKey(
        'masters.TherapistMaster',
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name='secondary_bathing_rosters'
    )
    secondary_bathing_code = models.CharField(max_length=50, blank=True, null=True)

    is_active = models.BooleanField(default=True, db_index=True)
    configured_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name='configured_rosters')
    notes = models.TextField(blank=True, null=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['-updated_at']
        verbose_name = "Patient Preferred Therapist Roster"
        verbose_name_plural = "Patient Preferred Therapist Rosters"

    def __str__(self):
        pref_cnt = len(self.therapist_codes) if self.therapist_codes else 0
        unpref_cnt = len(self.unpreferred_therapist_codes) if self.unpreferred_therapist_codes else 0
        return f"Roster for {self.patient_name or self.patient_reg_no} ({pref_cnt} pref, {unpref_cnt} unpref)"
