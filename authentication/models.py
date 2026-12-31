from django.db import models

# Create your models here.
from django.contrib.auth.models import AbstractUser
from django.db import models

class NavSection(models.Model):
    """Configurable sidebar navigation sections (headings)"""
    name = models.CharField(max_length=100, unique=True)
    display_name = models.CharField(max_length=100)
    icon = models.CharField(max_length=50, default="📌")
    order = models.PositiveIntegerField(default=0, help_text="Display order in sidebar")
    is_active = models.BooleanField(default=True)

    class Meta:
        ordering = ['order', 'name']

    def __str__(self):
        return self.display_name


class Module(models.Model):
    """Model to define available modules in the system"""
    name = models.CharField(max_length=100, unique=True)
    display_name = models.CharField(max_length=100)
    description = models.TextField(blank=True)
    url_name = models.CharField(max_length=100, help_text="Django URL name (used if url_path is empty)")
    url_path = models.CharField(
        max_length=255, blank=True, default="",
        help_text="Direct URL path (e.g. /sheduling/scheduling/). Takes priority over url_name."
    )
    icon = models.CharField(max_length=50, default="📋", help_text="Icon for the module")
    is_active = models.BooleanField(default=True)
    order = models.PositiveIntegerField(default=0, help_text="Display order within its section")
    nav_section = models.ForeignKey(
        NavSection, on_delete=models.SET_NULL, null=True, blank=True,
        related_name='modules',
        help_text="Sidebar section this module appears under"
    )

    class Meta:
        ordering = ['order', 'name']

    def __str__(self):
        return self.display_name

    def get_url(self):
        """Return the resolved URL for this module."""
        if self.url_path:
            return self.url_path
        from django.urls import reverse, NoReverseMatch
        try:
            return reverse(self.url_name)
        except NoReverseMatch:
            try:
                return reverse(f'authentication:{self.url_name}')
            except NoReverseMatch:
                try:
                    return reverse(f'sheduling:{self.url_name}')
                except NoReverseMatch:
                    return '#'

class Role(models.Model):
    """Model to define user roles with module permissions"""
    name = models.CharField(max_length=100, unique=True)
    display_name = models.CharField(max_length=100)
    description = models.TextField(blank=True)
    modules = models.ManyToManyField(Module, blank=True, help_text="Modules accessible to this role")
    is_active = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)
    
    class Meta:
        ordering = ['name']
    
    def __str__(self):
        return self.display_name

class CustomUser(AbstractUser):
    ROLE_CHOICES = [
    ("super_admin", "Super Admin (IT Department)"),
    ("admin", "Admin (Administrative GM / Management)"),
    ("doctor", "Doctor"),
    ("scheduling_staff", "Scheduling Staff"),
    ("therapist", "Therapist"),
    ("therapist_hod", "Therapist HOD"),
    ("nurse", "Nurse"),
    ("patient", "Patient"),
    ("ip_pharmacy_staff", "IP Pharmacy Staff"),
    ("imu_staff", "IMU Staff (Instant Medical Unit)"),
    ("finance_staff", "Finance Staff"),
    ("hr", "HR"),
    ("housekeeping_staff", "Housekeeping Staff"),
]
    role = models.CharField(max_length=20, choices=ROLE_CHOICES, default="therapist")
    custom_role = models.ForeignKey(Role, on_delete=models.SET_NULL, null=True, blank=True, 
                                   help_text="Custom role with specific module permissions")
    mobile = models.CharField(max_length=15, null=True, blank=True)
    profile_picture = models.ImageField(upload_to='profile_pictures/', null=True, blank=True, 
                                        help_text="User profile picture")
    
    GENDER_CHOICES = [
        ('male', 'Male'),
        ('female', 'Female'),
        ('other', 'Other'),
    ]
    gender = models.CharField(max_length=10, choices=GENDER_CHOICES, default='male', 
                             help_text="User's gender")
    
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)
    
    def get_accessible_modules(self):
        """Get modules accessible to this user"""
        if self.role == "super_admin":
            # Check if a Role object exists with name "super_admin" - if so, use its modules
            # Try exact match first, then try case-insensitive match
            try:
                role = Role.objects.prefetch_related('modules').get(name="super_admin", is_active=True)
                # If a Role object exists, use its modules (allows managing super_admin modules)
                modules = role.modules.filter(is_active=True).order_by('order', 'name')
                return modules
            except Role.DoesNotExist:
                # Try case-insensitive lookup as fallback
                try:
                    from django.db.models import Q
                    role = Role.objects.prefetch_related('modules').filter(
                        Q(name__iexact="super_admin") | Q(display_name__icontains="super admin"),
                        is_active=True
                    ).first()
                    if role:
                        modules = role.modules.filter(is_active=True).order_by('order', 'name')
                        return modules
                except:
                    pass
                # No Role object exists, so super admin has access to all modules
                return Module.objects.filter(is_active=True).order_by('order', 'name')
            except Role.MultipleObjectsReturned:
                # Multiple roles found, use the first one
                role = Role.objects.prefetch_related('modules').filter(name="super_admin", is_active=True).first()
                if role:
                    return role.modules.filter(is_active=True).order_by('order', 'name')
                return Module.objects.filter(is_active=True).order_by('order', 'name')
        elif self.custom_role_id:
            # User has a custom role with specific module permissions
            # Fetch the role fresh from database to ensure we get latest modules
            try:
                # Use prefetch_related to ensure fresh data and optimize query
                role = Role.objects.prefetch_related('modules').get(id=self.custom_role_id, is_active=True)
                # Get modules with proper ordering
                modules = role.modules.filter(is_active=True).order_by('order', 'name')
                return modules
            except Role.DoesNotExist:
                return Module.objects.none()
        else:
            # Use default role-based module access
            return self.get_default_modules_for_role()
    
    def get_default_modules_for_role(self):
        """Get default modules for standard roles"""
        # First, check if a Role object exists with the same name as the default role
        # This allows admins to manage modules for default roles through the Role management system
        try:
            role = Role.objects.prefetch_related('modules').get(name=self.role, is_active=True)
            # If a Role object exists with this name, use its modules
            modules = role.modules.filter(is_active=True).order_by('order', 'name')
            return modules
        except (Role.DoesNotExist, Role.MultipleObjectsReturned):
            # Fall back to hardcoded mapping if no Role object exists or multiple found
            module_mapping = {
                "doctor": [
                    "add_therapy",
                    "add_prescription",
                    "doctor_patients_vip_repeated",
                    "scheduling_preferred_therapists",
                    "scheduling_audit_logs",
                ],
                "therapist": ["therapy_schedule"],
                "therapist_hod": ["therapy_schedule", "master_tables"],
                "patient": ["patient_profiles", "patient_dashboard", "patient_feedback"],
                "nurse": ["nurse_dashboard"],
                "ip_pharmacy_staff": ["ip_pharmacy", "procurement_dashboard"],
                "hr": ["hr_dashboard"],
                "housekeeping_staff": ["housekeeping"],
                "scheduling_staff": [
                    "scheduling_dashboard",
                    "prescription_scheduling",
                    "scheduling_preferred_therapists",
                    "scheduling_audit_logs",
                ],
                "admin": [
                    "user_management",
                    "demand_prediction",
                    "audit_log",
                    "master_tables",
                    "doctor_patients_vip_repeated",
                    "scheduling_preferred_therapists",
                    "scheduling_audit_logs",
                ],
            }
            
            accessible_modules = module_mapping.get(self.role, [])
            if accessible_modules:
                return Module.objects.filter(name__in=accessible_modules, is_active=True).order_by('order', 'name')
            else:
                return Module.objects.none()
    
    def clean(self):
        """Custom validation for the model"""
        super().clean()
        
        # Validate mobile number uniqueness when provided
        if self.mobile:
            # Check if another user has the same mobile number
            existing_user = CustomUser.objects.filter(mobile=self.mobile).exclude(pk=self.pk)
            if existing_user.exists():
                from django.core.exceptions import ValidationError
                raise ValidationError({'mobile': 'A user with this mobile number already exists.'})
    
    def has_module_access(self, module_name):
        """Check if user has access to a specific module (case-insensitive)."""
        if not module_name:
            return False
        accessible_modules = self.get_accessible_modules()
        return accessible_modules.filter(name__iexact=module_name).exists()

class AuditLog(models.Model):
    """Model to track system audit logs"""
    ACTION_CHOICES = [
        ('login', 'Login'),
        ('logout', 'Logout'),
        ('create', 'Create'),
        ('update', 'Update'),
        ('delete', 'Delete'),
        ('access', 'Access'),
        ('export', 'Export'),
        ('import', 'Import'),
        ('error', 'Error'),
        # Therapy-specific actions
        ('allocate_therapy', 'Allocate Therapy'),
        ('update_therapy', 'Update Therapy'),
        ('cancel_therapy', 'Cancel Therapy'),
        ('resume_therapy', 'Resume Therapy'),
        ('remove_item', 'Remove Item'),
        ('view_therapy', 'View Therapy'),
        # Scheduling actions (final schedule runs)
        ('final_sched_th', 'Final Schedule (Therapy)'),
        ('final_sched_rx', 'Final Schedule (Prescription)'),
        # External API calls
        ('external_api', 'External API Call'),
    ]
    
    STATUS_CHOICES = [
        ('success', 'Success'),
        ('failed', 'Failed'),
        ('warning', 'Warning'),
    ]
    
    user = models.ForeignKey(CustomUser, on_delete=models.SET_NULL, null=True, blank=True, related_name='auth_audit_logs')
    action = models.CharField(max_length=20, choices=ACTION_CHOICES)
    description = models.TextField()
    ip_address = models.GenericIPAddressField(null=True, blank=True)
    user_agent = models.TextField(blank=True)
    status = models.CharField(max_length=10, choices=STATUS_CHOICES, default='success')
    timestamp = models.DateTimeField(auto_now_add=True)
    object_type = models.CharField(max_length=100, blank=True, help_text="Type of object affected (e.g., User, Role, Module)")
    object_id = models.CharField(max_length=100, blank=True, help_text="ID of the affected object")
    additional_data = models.JSONField(null=True, blank=True, help_text="Additional data in JSON format")
    
    class Meta:
        ordering = ['-timestamp']
        verbose_name = 'Audit Log'
        verbose_name_plural = 'Audit Logs'
    
    def __str__(self):
        return f"{self.user.username if self.user else 'System'} - {self.get_action_display()} - {self.timestamp}"


# Profile Models for Different User Roles
class PatientProfile(models.Model):
    """Profile model for Patient users"""
    user = models.OneToOneField(CustomUser, on_delete=models.CASCADE, related_name='patient_profile')
    patient_reg_no = models.CharField(max_length=50, unique=True, verbose_name="Patient Registration Number")
    date_of_birth = models.DateField(null=True, blank=True, verbose_name="Date of Birth")
    gender = models.CharField(max_length=10, choices=[('male', 'Male'), ('female', 'Female'), ('other', 'Other')], null=True, blank=True)
    address = models.TextField(null=True, blank=True, verbose_name="Address")
    emergency_contact = models.CharField(max_length=100, null=True, blank=True, verbose_name="Emergency Contact")
    emergency_phone = models.CharField(max_length=15, null=True, blank=True, verbose_name="Emergency Phone")
    medical_history = models.TextField(null=True, blank=True, verbose_name="Medical History")
    allergies = models.TextField(null=True, blank=True, verbose_name="Allergies")
    is_vip = models.BooleanField(default=False, verbose_name="VIP Patient")
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = "Patient Profile"
        verbose_name_plural = "Patient Profiles"
        ordering = ['patient_reg_no']

    def __str__(self):
        return f"{self.user.get_full_name()} ({self.patient_reg_no})"


class TherapistProfile(models.Model):
    """Profile model for Therapist users"""
    user = models.OneToOneField(CustomUser, on_delete=models.CASCADE, related_name='therapist_profile')
    therapist_code = models.CharField(max_length=20, unique=True, verbose_name="Therapist Code")
    employee_code = models.CharField(max_length=50, unique=True, null=True, blank=True, verbose_name="Employee Code")
    therapist_grade = models.CharField(max_length=100, verbose_name="Therapist Grade")
    department = models.CharField(max_length=100, null=True, blank=True, verbose_name="Department")
    specialization = models.CharField(max_length=200, null=True, blank=True, verbose_name="Specialization")
    is_bathing_therapist = models.BooleanField(default=True, verbose_name="Bathing Therapist")
    joining_date = models.DateField(null=True, blank=True, verbose_name="Joining Date")
    qualification = models.TextField(null=True, blank=True, verbose_name="Qualification")
    experience_years = models.IntegerField(null=True, blank=True, verbose_name="Experience (Years)")
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = "Therapist Profile"
        verbose_name_plural = "Therapist Profiles"
        ordering = ['therapist_code']

    def save(self, *args, **kwargs):
        if not self.employee_code:
            self.employee_code = None
        super().save(*args, **kwargs)

    def __str__(self):
        return f"{self.user.get_full_name()} ({self.therapist_code})"


class DoctorProfile(models.Model):
    """Profile model for Doctor users"""
    user = models.OneToOneField(CustomUser, on_delete=models.CASCADE, related_name='doctor_profile')
    doctor_id = models.CharField(max_length=20, unique=True, verbose_name="Doctor ID")
    specialization = models.CharField(max_length=200, verbose_name="Specialization")
    department = models.CharField(max_length=100, verbose_name="Department")
    qualification = models.TextField(verbose_name="Qualification")
    experience_years = models.IntegerField(verbose_name="Experience (Years)")
    license_number = models.CharField(max_length=50, null=True, blank=True, verbose_name="Medical License Number")
    consultation_fee = models.DecimalField(max_digits=10, decimal_places=2, null=True, blank=True, verbose_name="Consultation Fee")
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = "Doctor Profile"
        verbose_name_plural = "Doctor Profiles"
        ordering = ['doctor_id']

    def __str__(self):
        return f"Dr. {self.user.get_full_name()} ({self.doctor_id})"


class AdminProfile(models.Model):
    """Profile model for Admin users"""
    user = models.OneToOneField(CustomUser, on_delete=models.CASCADE, related_name='admin_profile')
    admin_id = models.CharField(max_length=20, unique=True, verbose_name="Admin ID")
    department = models.CharField(max_length=100, verbose_name="Department")
    designation = models.CharField(max_length=100, verbose_name="Designation")
    reporting_manager = models.CharField(max_length=100, null=True, blank=True, verbose_name="Reporting Manager")
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = "Admin Profile"
        verbose_name_plural = "Admin Profiles"
        ordering = ['admin_id']

    def __str__(self):
        return f"{self.user.get_full_name()} ({self.admin_id})"


class NurseProfile(models.Model):
    """Profile model for Nurse users"""
    user = models.OneToOneField(CustomUser, on_delete=models.CASCADE, related_name='nurse_profile')
    nurse_id = models.CharField(max_length=20, unique=True, verbose_name="Nurse ID")
    department = models.CharField(max_length=100, verbose_name="Department")
    qualification = models.CharField(max_length=200, verbose_name="Qualification")
    experience_years = models.IntegerField(null=True, blank=True, verbose_name="Experience (Years)")
    shift = models.CharField(max_length=50, null=True, blank=True, verbose_name="Shift")
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = "Nurse Profile"
        verbose_name_plural = "Nurse Profiles"
        ordering = ['nurse_id']

    def __str__(self):
        return f"{self.user.get_full_name()} ({self.nurse_id})"


class StaffProfile(models.Model):
    """Profile model for other staff users (Scheduling, Pharmacy, Finance, HR, Housekeeping)"""
    user = models.OneToOneField(CustomUser, on_delete=models.CASCADE, related_name='staff_profile')
    staff_id = models.CharField(max_length=20, unique=True, verbose_name="Staff ID")
    department = models.CharField(max_length=100, verbose_name="Department")
    designation = models.CharField(max_length=100, verbose_name="Designation")
    reporting_manager = models.CharField(max_length=100, null=True, blank=True, verbose_name="Reporting Manager")
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = "Staff Profile"
        verbose_name_plural = "Staff Profiles"
        ordering = ['staff_id']

    def __str__(self):
        return f"{self.user.get_full_name()} ({self.staff_id})"