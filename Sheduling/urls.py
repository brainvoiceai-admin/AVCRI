from django.urls import path
from . import views, prescription_views, procurement_views, patient_views, therapist_views, availability_views, matrix_views, preference_views, doctor_preferred_views, manual_editor_views

urlpatterns = [
   
    path('therapy-entry/', views.therapy_entry, name='patient_therapy'),
    path('api/allocate_therapy/', views.allocate_therapy, name='allocate_therapy'),
    path('prescriptions/', views.prescription_entry_page, name='prescription_entry_page'),
    path('scheduling/', views.scheduling_dashboard, name='scheduling_dashboard'),
    path('user-therapy-entry/', views.user_therapy_entry_dashboard, name='user_therapy_entry_dashboard'),
    path('doctor-patients-therapy/', views.doctor_patients_therapy_dashboard, name='doctor_patients_therapy_dashboard'),
    path('scheduling/api/schedule-therapies/', views.schedule_therapies_api, name='schedule_therapies_api'),
    path('scheduling/api/final-schedule/', views.final_schedule_api, name='final_schedule_api'),
    path('scheduling/api/draft-conflicts/', views.draft_conflicts_api, name='draft_conflicts_api'),
    path('scheduling/api/draft-slots/', views.draft_booking_slots_api, name='draft_booking_slots_api'),
    path('scheduling/api/draft-update-slot/', views.draft_update_slot_api, name='draft_update_slot_api'),
    path('scheduling/api/draft-cancel-booking/', views.draft_cancel_booking_api, name='draft_cancel_booking_api'),
    path('scheduling/api/therapy-data/', views.get_therapy_data_api, name='get_therapy_data_api'),
    path('scheduling/api/sync-version/', views.scheduling_sync_version_api, name='scheduling_sync_version_api'),
    path('scheduling/api/final-schedule/status/', views.final_schedule_status_api, name='final_schedule_status_api'),
    path('scheduling/api/reschedule-therapy/', views.reschedule_therapy_api, name='reschedule_therapy_api'),
    path('scheduling/api/reschedule-options/', views.reschedule_options_api, name='reschedule_options_api'),
    path('scheduling/api/reschedule-all-failed/', views.reschedule_all_failed_api, name='reschedule_all_failed_api'),
    path('scheduling/api/therapy-change-log/', views.therapy_change_log_api, name='therapy_change_log_api'),

    # Emergency Rescheduling & Audit Logs
    path('scheduling/audit-logs/', views.scheduling_audit_logs_view, name='scheduling_audit_logs'),
    path('scheduling/api/audit-logs-data/', views.scheduling_audit_logs_data_api, name='scheduling_audit_logs_data_api'),
    path('scheduling/api/emergency-filter-treatments/', views.emergency_filter_treatments_api, name='emergency_filter_treatments_api'),
    path('scheduling/api/emergency-available-therapists/', views.emergency_available_therapists_api, name='emergency_available_therapists_api'),
    path('scheduling/api/emergency-replace-therapist/', views.emergency_replace_therapist_api, name='emergency_replace_therapist_api'),
    path('scheduling/api/patient-emergency-filter-treatments/', views.patient_emergency_filter_treatments_api, name='patient_emergency_filter_treatments_api'),
    path('scheduling/api/patient-emergency-afternoon-slots/', views.patient_emergency_afternoon_slots_api, name='patient_emergency_afternoon_slots_api'),
    path('scheduling/api/patient-emergency-confirm-reschedule/', views.patient_emergency_confirm_reschedule_api, name='patient_emergency_confirm_reschedule_api'),

    # Therapist Preference & Doctor Approval URLs
    path('therapist-preference-approvals/', preference_views.therapist_preference_approvals_view, name='therapist_preference_approvals'),
    path('api/therapist-preference/request/', preference_views.create_therapist_preference_api, name='create_therapist_preference_api'),
    path('api/therapist-preference/patient/<str:patient_id>/', preference_views.get_patient_therapist_preference_api, name='get_patient_therapist_preference_api'),
    path('api/therapist-preference/pending-list/', preference_views.get_pending_preference_requests_api, name='get_pending_preference_requests_api'),
    path('api/therapist-preference/<int:request_id>/approve/', preference_views.doctor_approve_therapist_preference_api, name='doctor_approve_therapist_preference_api'),
    path('api/therapist-preference/<int:request_id>/reject/', preference_views.doctor_reject_therapist_preference_api, name='doctor_reject_therapist_preference_api'),
    path('api/therapist-preference/<str:patient_id>/history/', preference_views.therapist_preference_history_api, name='therapist_preference_history_api'),

    # VIP & Repeated Patients Preferred Therapist URLs (Doctor Quota & Scheduling Assignment)
    path('doctor-patients-vip-repeated/', doctor_preferred_views.doctor_patients_vip_repeated_view, name='doctor_patients_vip_repeated'),
    path('api/doctor-patients-vip-repeated/', doctor_preferred_views.get_doctor_patients_vip_repeated_api, name='doctor_patients_vip_repeated_api'),
    path('api/doctor/toggle-patient-allowance/', doctor_preferred_views.toggle_doctor_patient_allowance_api, name='toggle_doctor_patient_allowance_api'),
    path('api/update-patient-vip/', views.update_patient_vip_status_api, name='update_patient_vip_status_api'),
    path('scheduling/preferred-therapists/', doctor_preferred_views.scheduling_preferred_therapists_view, name='scheduling_preferred_therapists'),
    path('scheduling/api/allowed-patients-preferred-therapists/', doctor_preferred_views.get_allowed_patients_preferred_therapists_api, name='get_allowed_patients_preferred_therapists_api'),
    path('scheduling/api/therapists-with-leaves/', doctor_preferred_views.get_therapists_with_leaves_api, name='get_therapists_with_leaves_api'),
    path('scheduling/api/save-preferred-therapist-roster/', doctor_preferred_views.save_patient_preferred_roster_api, name='save_patient_preferred_roster_api'),



    # Continuity Matrix API
    path('scheduling/api/continuity-matrix/', matrix_views.continuity_matrix_api, name='continuity_matrix_api'),
    
    # Prescription Scheduling URLs
    path('prescription-scheduling/', prescription_views.prescription_scheduling_dashboard, name='prescription_scheduling_dashboard'),
    path('prescription/api/prescription-data/', prescription_views.get_prescription_data_api, name='get_prescription_data_api'),
    path('prescription/api/prescription-details/', prescription_views.get_prescription_details_api, name='get_prescription_details_api'),
    path('prescription/api/send-final-prescription/', prescription_views.send_final_prescription_api, name='send_final_prescription_api'),
    path('prescription/api/change-log/', prescription_views.get_change_log_api, name='get_change_log_api'),
    path('prescription/api/update-status/', prescription_views.update_prescription_status_api, name='update_prescription_status_api'),
    path('prescription/api/previous-history/', prescription_views.get_previous_prescriptions_api, name='get_previous_prescriptions_api'),
    path('prescription/api/download-history/', prescription_views.download_prescription_history_api, name='download_prescription_history_api'),
    
    # Procurement Dashboard URLs
    path('procurement/', procurement_views.procurement_dashboard, name='procurement_dashboard'),
    path('procurement/api/prescriptions/', procurement_views.get_procurement_prescriptions_api, name='get_procurement_prescriptions_api'),
    path('procurement/api/mark-dispatched/', procurement_views.mark_as_dispatched_api, name='mark_as_dispatched_api'),
    path('procurement/api/prescription-details/', procurement_views.get_prescription_details_api, name='get_procurement_prescription_details_api'),
    path('procurement/api/prescription-items/', procurement_views.get_prescription_details_api, name='get_procurement_prescription_items_api'),
    path('procurement/api/change-log/', procurement_views.get_prescription_change_log_api, name='get_procurement_change_log_api'),
    
    # Patient Dashboard URLs (more specific patterns first)
    path('patient/api/patient-data/', patient_views.get_patient_data_api, name='get_patient_data_api'),
    path('patient/api/prescriptions/', patient_views.get_patient_prescriptions_api, name='get_patient_prescriptions_api'),
    path('patient/', patient_views.patient_dashboard, name='patient_dashboard'),
    
    # Therapist Dashboard URLs (more specific patterns first)
    path('therapist/api/therapist-data/', therapist_views.get_therapist_data_api, name='get_therapist_data_api'),
    path('therapist/api/sessions-by-date/', therapist_views.get_therapist_sessions_by_date_api, name='get_therapist_sessions_by_date_api'),
    path('therapist/', therapist_views.therapist_dashboard, name='therapist_dashboard'),
    path('therapist-difficulty/', therapist_views.therapist_difficulty_dashboard, name='therapist_difficulty_dashboard'),
    path('therapist-difficulty/api/data/', therapist_views.get_therapist_difficulty_data, name='therapist_difficulty_data'),
    
    # Therapist Availability URLs
    path('therapist-availability/', availability_views.therapist_availability_dashboard, name='therapist_availability_dashboard'),
    path('therapist-availability/api/available-therapists/', availability_views.get_available_therapists_api, name='get_available_therapists_api'),
    path('therapist-availability/api/therapists-on-leave/', availability_views.get_therapists_on_leave_api, name='get_therapists_on_leave_api'),
    path('therapist-availability/api/time-slots/', availability_views.get_time_slots_api, name='get_time_slots_api'),
    path('therapist-availability/api/required-summary/', availability_views.get_therapist_required_summary_api, name='get_therapist_required_summary_api'),
    
    # Treatment Room Availability URLs
    path('room-availability/', availability_views.room_availability_dashboard, name='room_availability_dashboard'),
    path('room-availability/api/available-rooms/', availability_views.get_available_rooms_api, name='get_available_rooms_api'),
    path('room-availability/api/occupied-rooms/', availability_views.get_occupied_rooms_api, name='get_occupied_rooms_api'),
    path('room-availability/api/time-slots/', availability_views.get_time_slots_api, name='get_room_time_slots_api'),
    
    # Bulk Excel Upload/Download for Testing
    path('therapy-bulk-excel/', views.therapy_bulk_excel, name='therapy_bulk_excel'),

    # Super-Admin Manual DB Schedule Editor
    path('scheduling/manual-db-editor/', manual_editor_views.manual_db_editor_view, name='manual_db_editor'),
    path('scheduling/api/manual-db/list/', manual_editor_views.manual_db_list_api, name='manual_db_list_api'),
    path('scheduling/api/manual-db/patient-lookup/', manual_editor_views.manual_db_patient_lookup_api, name='manual_db_patient_lookup_api'),
    path('scheduling/api/manual-db/save/', manual_editor_views.manual_db_save_api, name='manual_db_save_api'),
    path('scheduling/api/manual-db/update-booking/', manual_editor_views.manual_db_update_booking_api, name='manual_db_update_booking_api'),
    path('scheduling/api/manual-db/delete/', manual_editor_views.manual_db_delete_api, name='manual_db_delete_api'),
    path('scheduling/api/manual-db/bulk-action/', manual_editor_views.manual_db_bulk_action_api, name='manual_db_bulk_action_api'),
]