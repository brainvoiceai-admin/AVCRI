from django.db import migrations


def seed_scheduling_audit_and_preference_modules(apps, schema_editor):
    NavSection = apps.get_model('authentication', 'NavSection')
    Module = apps.get_model('authentication', 'Module')
    Role = apps.get_model('authentication', 'Role')

    pref_section, _ = NavSection.objects.get_or_create(
        name='doctor_scheduling_preferences',
        defaults={
            'display_name': 'Doctor & Scheduling Preferences',
            'icon': '👨\u200d⚕️',
            'order': 25,
            'is_active': True,
        },
    )
    audit_section, _ = NavSection.objects.get_or_create(
        name='scheduling_audits',
        defaults={
            'display_name': 'Scheduling Audits',
            'icon': '📋',
            'order': 26,
            'is_active': True,
        },
    )

    mod_vip_patients, _ = Module.objects.get_or_create(
        name='doctor_patients_vip_repeated',
        defaults={
            'display_name': 'My Patients (VIP & Quota)',
            'description': 'View assigned VIP & repeated patients and manage preferred therapist monthly quota.',
            'url_path': '/sheduling/doctor-patients-vip-repeated/',
            'url_name': 'doctor_patients_vip_repeated',
            'icon': '👑',
            'order': 1,
            'nav_section': pref_section,
            'is_active': True,
        },
    )
    if not mod_vip_patients.nav_section_id:
        mod_vip_patients.nav_section = pref_section
        mod_vip_patients.save(update_fields=['nav_section'])

    mod_pref_assign, _ = Module.objects.get_or_create(
        name='scheduling_preferred_therapists',
        defaults={
            'display_name': 'Therapist Preference Assignment',
            'description': 'Assign preferred therapists and bathing therapists for allowed patients.',
            'url_path': '/sheduling/scheduling/preferred-therapists/',
            'url_name': 'scheduling_preferred_therapists',
            'icon': '✨',
            'order': 2,
            'nav_section': pref_section,
            'is_active': True,
        },
    )
    if not mod_pref_assign.nav_section_id:
        mod_pref_assign.nav_section = pref_section
        mod_pref_assign.save(update_fields=['nav_section'])

    mod_sched_audit, _ = Module.objects.get_or_create(
        name='scheduling_audit_logs',
        defaults={
            'display_name': 'Scheduling Change Logs',
            'description': 'View scheduling audit trail (reschedules, emergency replacements, bathing reassignments).',
            'url_path': '/sheduling/scheduling/audit-logs/',
            'url_name': 'scheduling_audit_logs',
            'icon': '📋',
            'order': 1,
            'nav_section': audit_section,
            'is_active': True,
        },
    )
    if not mod_sched_audit.nav_section_id:
        mod_sched_audit.nav_section = audit_section
        mod_sched_audit.save(update_fields=['nav_section'])

    # Assign to existing roles only (do not create new Role rows in empty test DBs)
    full_access_role_names = {
        'super_admin',
        'super_admin_role',
        'admin',
        'admin_role',
        'doctor',
        'doctor team',
        'doctor_role',
        'custom_doctor',
    }
    scheduling_role_names = {
        'scheduling_staff',
        'scheduling_staff_role',
        'sheduling team',
        'sheduling-tpps',
    }

    for role in Role.objects.all():
        lname = (role.name or '').strip().lower()
        if lname in full_access_role_names:
            role.modules.add(mod_vip_patients, mod_pref_assign, mod_sched_audit)
        elif lname in scheduling_role_names:
            role.modules.add(mod_pref_assign, mod_sched_audit)


def noop_reverse(apps, schema_editor):
    pass


class Migration(migrations.Migration):

    dependencies = [
        ('authentication', '0020_alter_therapistprofile_employee_code'),
    ]

    operations = [
        migrations.RunPython(seed_scheduling_audit_and_preference_modules, noop_reverse),
    ]
