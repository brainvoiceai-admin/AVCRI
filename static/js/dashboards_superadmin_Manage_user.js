// Get CSRF token from meta tag, form input, or cookie
function getCsrfToken() {
  const metaTag = document.querySelector('meta[name="csrf-token"]');
  if (metaTag && metaTag.getAttribute('content')) {
    return metaTag.getAttribute('content');
  }
  const formInput = document.querySelector('input[name="csrfmiddlewaretoken"]');
  if (formInput && formInput.value) {
    return formInput.value;
  }
  const name = 'csrftoken';
  let cookieValue = null;
  if (document.cookie && document.cookie !== '') {
    const cookies = document.cookie.split(';');
    for (let i = 0; i < cookies.length; i++) {
      const cookie = cookies[i].trim();
      if (cookie.substring(0, name.length + 1) === (name + '=')) {
        cookieValue = decodeURIComponent(cookie.substring(name.length + 1));
        break;
      }
    }
  }
  return cookieValue;
}

function deleteUser(userId, username) {
  if (confirm(`Are you sure you want to delete user "${username}"? This action cannot be undone.`)) {
    const csrfToken = getCsrfToken();
    if (!csrfToken) {
      alert('Error: CSRF token not found. Please refresh the page and try again.');
      return;
    }
    const actionUrl = (window.manageUserConfig && window.manageUserConfig.manageUserActionUrl)
      ? window.manageUserConfig.manageUserActionUrl
      : window.location.pathname;
    const form = document.createElement('form');
    form.method = 'POST';
    form.action = actionUrl;
    form.innerHTML = `
      <input type="hidden" name="csrfmiddlewaretoken" value="${csrfToken}">
      <input type="hidden" name="action" value="delete_user">
      <input type="hidden" name="user_id" value="${userId}">
    `;
    document.body.appendChild(form);
    form.submit();
  }
}

function toggleUserStatus(userId, username, activate) {
  console.log('toggleUserStatus called with:', { userId, username, activate });
  try {
    // Ensure username is a string and escape it for display
    const safeUsername = String(username || 'Unknown');
    const action = activate ? 'activate' : 'deactivate';
    const confirmMsg = activate 
      ? `Are you sure you want to activate user "${safeUsername}"?`
      : `Are you sure you want to deactivate user "${safeUsername}"?`;
    
    if (confirm(confirmMsg)) {
      const csrfToken = getCsrfToken();
      if (!csrfToken) {
        alert('Error: CSRF token not found. Please refresh the page and try again.');
        console.error('CSRF token not found');
        return false;
      }
      
      // Create form element
      const form = document.createElement('form');
      form.method = 'POST';
      form.action = window.location.pathname + window.location.search; // Preserve query parameters
      form.style.display = 'none';
      
      // Create CSRF token input
      const csrfInput = document.createElement('input');
      csrfInput.type = 'hidden';
      csrfInput.name = 'csrfmiddlewaretoken';
      csrfInput.value = csrfToken;
      form.appendChild(csrfInput);
      
      // Create action input
      const actionInput = document.createElement('input');
      actionInput.type = 'hidden';
      actionInput.name = 'action';
      actionInput.value = 'toggle_user_status';
      form.appendChild(actionInput);
      
      // Create user_id input
      const userIdInput = document.createElement('input');
      userIdInput.type = 'hidden';
      userIdInput.name = 'user_id';
      userIdInput.value = String(userId);
      form.appendChild(userIdInput);
      
      // Create is_active input
      const isActiveInput = document.createElement('input');
      isActiveInput.type = 'hidden';
      isActiveInput.name = 'is_active';
      isActiveInput.value = activate ? 'true' : 'false';
      form.appendChild(isActiveInput);
      
      // Append form to body and submit
      document.body.appendChild(form);
      console.log('Submitting toggle user status form:', {
        user_id: userId,
        username: safeUsername,
        is_active: activate ? 'true' : 'false'
      });
      form.submit();
    }
  } catch (error) {
    console.error('Error in toggleUserStatus:', error);
    alert('An error occurred. Please check the console for details.');
  }
  return false;
}

// Make sure function is globally accessible
window.toggleUserStatus = toggleUserStatus;

    // Validation for add user form
    let usernameCheckTimeout;
    let emailCheckTimeout;
    
    document.addEventListener('DOMContentLoaded', function() {
      const usernameInput = document.getElementById('username');
      const emailInput = document.getElementById('email');
      const usernameError = document.getElementById('username-error');
      const emailError = document.getElementById('email-error');
      const addUserForm = document.querySelector('#addUserModal form');
      
      // Check username availability
      if (usernameInput) {
        usernameInput.addEventListener('input', function() {
          clearTimeout(usernameCheckTimeout);
          const username = this.value.trim();
          
          if (username.length < 3) {
            usernameError.style.display = 'none';
            return;
          }
          
          usernameCheckTimeout = setTimeout(function() {
            checkUsernameExists(username);
          }, 500); // Debounce for 500ms
        });
      }
      
      // Check email availability
      if (emailInput) {
        emailInput.addEventListener('blur', function() {
          const email = this.value.trim();
          if (email) {
            checkEmailExists(email);
          }
        });
        
        emailInput.addEventListener('input', function() {
          clearTimeout(emailCheckTimeout);
          const email = this.value.trim();
          
          if (!email) {
            emailError.style.display = 'none';
            return;
          }
          
          // Basic email validation
          const emailRegex = /^[^\s@]+@[^\s@]+\.[^\s@]+$/;
          if (!emailRegex.test(email)) {
            emailError.textContent = 'Please enter a valid email address.';
            emailError.style.display = 'block';
            emailInput.classList.add('is-invalid');
            return;
          } else {
            emailError.style.display = 'none';
            emailInput.classList.remove('is-invalid');
          }
          
          emailCheckTimeout = setTimeout(function() {
            checkEmailExists(email);
          }, 500); // Debounce for 500ms
        });
      }
      
      // Prevent form submission if validation fails
      if (addUserForm) {
        addUserForm.addEventListener('submit', function(e) {
          const username = usernameInput.value.trim();
          const email = emailInput.value.trim();
          
          // Check if there are any visible errors
          const doctorIdError = document.getElementById('doctor_id-error');
          if (
            usernameError.style.display === 'block' ||
            emailError.style.display === 'block' ||
            (doctorIdError && doctorIdError.style.display === 'block')
          ) {
            e.preventDefault();
            alert('Please fix the errors before submitting the form.');
            return false;
          }
          
          // Final synchronous check before submission
          if (username && email) {
            e.preventDefault();
            
            // Show loading state
            const submitBtn = addUserForm.querySelector('button[type="submit"]');
            const originalText = submitBtn.innerHTML;
            submitBtn.disabled = true;
            submitBtn.innerHTML = '<i class="fas fa-spinner fa-spin"></i> Checking...';
            
            checkUserExistsSync(username, email, function(result) {
              submitBtn.disabled = false;
              submitBtn.innerHTML = originalText;
              
              if (result.username_exists || result.email_exists) {
                if (result.username_exists) {
                  usernameError.textContent = result.username_message;
                  usernameError.style.display = 'block';
                  usernameInput.classList.add('is-invalid');
                }
                if (result.email_exists) {
                  emailError.textContent = result.email_message;
                  emailError.style.display = 'block';
                  emailInput.classList.add('is-invalid');
                }
                alert('Username or email already exists. Please use different values.');
                return false;
              } else {
                // No errors, allow submission
                addUserForm.submit();
              }
            });
            return false;
          }
        });
      }
    });
    
    function checkUsernameExists(username) {
      if (!username || username.length < 3) return;
      
      var manageUrl = (window.manageUserConfig && window.manageUserConfig.manageUserActionUrl) || window.location.pathname;
      fetch(`${manageUrl}?action=check_user_exists&username=${encodeURIComponent(username)}`)
        .then(response => response.json())
        .then(data => {
          const usernameInput = document.getElementById('username');
          const usernameError = document.getElementById('username-error');
          
          if (data.username_exists) {
            usernameError.textContent = data.username_message;
            usernameError.style.display = 'block';
            usernameInput.classList.add('is-invalid');
          } else {
            usernameError.style.display = 'none';
            usernameInput.classList.remove('is-invalid');
          }
        })
        .catch(error => {
          console.error('Error checking username:', error);
        });
    }
    
    function checkEmailExists(email) {
      if (!email) return;
      
      // Basic email validation
      const emailRegex = /^[^\s@]+@[^\s@]+\.[^\s@]+$/;
      if (!emailRegex.test(email)) {
        return;
      }
      
      var manageUrl = (window.manageUserConfig && window.manageUserConfig.manageUserActionUrl) || window.location.pathname;
      fetch(`${manageUrl}?action=check_user_exists&email=${encodeURIComponent(email)}`)
        .then(response => response.json())
        .then(data => {
          const emailInput = document.getElementById('email');
          const emailError = document.getElementById('email-error');
          
          if (data.email_exists) {
            emailError.textContent = data.email_message;
            emailError.style.display = 'block';
            emailInput.classList.add('is-invalid');
          } else {
            emailError.style.display = 'none';
            emailInput.classList.remove('is-invalid');
          }
        })
        .catch(error => {
          console.error('Error checking email:', error);
        });
    }
    
    function checkUserExistsSync(username, email, callback) {
      var manageUrl = (window.manageUserConfig && window.manageUserConfig.manageUserActionUrl) || window.location.pathname;
      fetch(`${manageUrl}?action=check_user_exists&username=${encodeURIComponent(username)}&email=${encodeURIComponent(email)}`)
        .then(response => response.json())
        .then(data => {
          callback(data);
        })
        .catch(error => {
          console.error('Error checking user exists:', error);
          callback({username_exists: false, email_exists: false});
        });
    }
    
    // Clear errors when modal is closed
    document.addEventListener('DOMContentLoaded', function() {
      const addUserModal = document.getElementById('addUserModal');
      if (addUserModal) {
        addUserModal.addEventListener('hidden.bs.modal', function() {
          // Clear form and errors
          const form = this.querySelector('form');
          if (form) {
            form.reset();
          }
          document.getElementById('username-error').style.display = 'none';
          document.getElementById('email-error').style.display = 'none';
          document.getElementById('username').classList.remove('is-invalid');
          document.getElementById('email').classList.remove('is-invalid');
          toggleRoleSpecificFields('add_role');
        });
      }
    });

    // Handle role-specific fields
    function toggleRoleSpecificFields(roleSelectId) {
      const roleSelect = document.getElementById(roleSelectId);
      if (!roleSelect) return;
      const roleSpecificFields = document.getElementById('roleSpecificFields');
      if (!roleSpecificFields) return;
      const patientField = document.getElementById('patientRegistrationField');
      const therapistField = document.getElementById('therapistCodeField');
      const employeeField = document.getElementById('employeeCodeField');
      const pharmacyField = document.getElementById('pharmacyDepartmentField');
      const doctorField = document.getElementById('doctorProfileField');
      const deptSelect = document.getElementById('department');
      const doctorIdInput = document.getElementById('doctor_id');

      if (roleSelect.value === 'patient') {
        roleSpecificFields.style.display = 'block';
        patientField.style.display = 'block';
        therapistField.style.display = 'none';
        employeeField.style.display = 'none';
        if (pharmacyField) pharmacyField.style.display = 'none';
        if (doctorField) doctorField.style.display = 'none';
        document.getElementById('patient_registration_number').required = true;
        document.getElementById('therapist_code').required = false;
        document.getElementById('employee_code').required = false;
        if (deptSelect) deptSelect.required = false;
        if (doctorIdInput) doctorIdInput.required = false;
      } else if (roleSelect.value === 'therapist') {
        roleSpecificFields.style.display = 'block';
        patientField.style.display = 'none';
        therapistField.style.display = 'block';
        employeeField.style.display = 'block';
        if (pharmacyField) pharmacyField.style.display = 'none';
        if (doctorField) doctorField.style.display = 'none';
        document.getElementById('patient_registration_number').required = false;
        document.getElementById('therapist_code').required = true;
        document.getElementById('employee_code').required = true;
        if (deptSelect) deptSelect.required = false;
        if (doctorIdInput) doctorIdInput.required = false;
      } else if (roleSelect.value === 'doctor') {
        roleSpecificFields.style.display = 'block';
        patientField.style.display = 'none';
        therapistField.style.display = 'none';
        employeeField.style.display = 'none';
        if (pharmacyField) pharmacyField.style.display = 'none';
        if (doctorField) doctorField.style.display = 'block';
        document.getElementById('patient_registration_number').required = false;
        document.getElementById('therapist_code').required = false;
        document.getElementById('employee_code').required = false;
        if (deptSelect) deptSelect.required = false;
        if (doctorIdInput) doctorIdInput.required = false;
      } else if (roleSelect.value === 'ip_pharmacy_staff') {
        roleSpecificFields.style.display = 'block';
        patientField.style.display = 'none';
        therapistField.style.display = 'none';
        employeeField.style.display = 'none';
        if (pharmacyField) pharmacyField.style.display = 'block';
        if (doctorField) doctorField.style.display = 'none';
        document.getElementById('patient_registration_number').required = false;
        document.getElementById('therapist_code').required = false;
        document.getElementById('employee_code').required = false;
        if (deptSelect) deptSelect.required = true;
        if (doctorIdInput) doctorIdInput.required = false;
      } else {
        roleSpecificFields.style.display = 'none';
        patientField.style.display = 'none';
        therapistField.style.display = 'none';
        employeeField.style.display = 'none';
        if (pharmacyField) pharmacyField.style.display = 'none';
        if (doctorField) doctorField.style.display = 'none';
        document.getElementById('patient_registration_number').required = false;
        document.getElementById('therapist_code').required = false;
        document.getElementById('employee_code').required = false;
        if (deptSelect) deptSelect.required = false;
        if (doctorIdInput) doctorIdInput.required = false;
      }
    }

    // Add event listeners when page loads (add-user modal uses #add_role, not filter #role)
    document.addEventListener('DOMContentLoaded', function() {
      const addRoleSelect = document.getElementById('add_role');
      if (addRoleSelect) {
        addRoleSelect.addEventListener('change', function() {
          toggleRoleSpecificFields('add_role');
        });
        toggleRoleSpecificFields('add_role');
      }
      
      // Handle toggle status buttons using event delegation
      // Use event delegation on the document body to catch all clicks
      document.body.addEventListener('click', function(e) {
        // Check if clicked element or its parent has the toggle-status-btn class
        let button = e.target;
        while (button && !button.classList.contains('toggle-status-btn')) {
          button = button.parentElement;
        }
        
        if (button && button.classList.contains('toggle-status-btn')) {
          e.preventDefault();
          e.stopPropagation();
          
          console.log('Toggle status button clicked:', button);
          
          const userId = button.getAttribute('data-user-id');
          const username = button.getAttribute('data-username');
          const activate = button.getAttribute('data-activate') === 'true';
          
          console.log('Button data:', { userId, username, activate });
          
          if (userId && username !== null) {
            // Verify function exists
            if (typeof toggleUserStatus === 'function') {
              console.log('Calling toggleUserStatus function');
              toggleUserStatus(parseInt(userId), username, activate);
            } else {
              console.error('toggleUserStatus function not found!');
              alert('Error: Function not loaded. Please refresh the page.');
            }
          } else {
            console.error('Missing data attributes on toggle button:', button);
            alert('Error: Missing user information. Please refresh the page.');
          }
          return false;
        }
      });
      
      // Also add direct event listeners to all existing toggle buttons as backup
      const toggleButtons = document.querySelectorAll('.toggle-status-btn');
      console.log('Found toggle buttons:', toggleButtons.length);
      toggleButtons.forEach(function(button) {
        button.addEventListener('click', function(e) {
          e.preventDefault();
          e.stopPropagation();
          console.log('Direct click handler triggered on button:', this);
          const userId = this.getAttribute('data-user-id');
          const username = this.getAttribute('data-username');
          const activate = this.getAttribute('data-activate') === 'true';
          
          console.log('Button data:', { userId, username, activate });
          console.log('toggleUserStatus function exists:', typeof toggleUserStatus);
          
          if (userId && username !== null) {
            if (typeof toggleUserStatus === 'function') {
              toggleUserStatus(parseInt(userId), username, activate);
            } else {
              console.error('toggleUserStatus is not a function!');
              alert('Error: Function not loaded. Please refresh the page.');
            }
          } else {
            console.error('Missing data on button:', { userId, username });
          }
          return false;
        }, true); // Use capture phase to catch event early
      });
      
      // Handle edit modals - use event delegation (no Django template in static JS)
      document.querySelectorAll('[id^="edit_role"]').forEach(function(editRoleSelect) {
        var match = editRoleSelect.id.match(/edit_role(\d+)/);
        var userId = match ? match[1] : null;
        if (userId) {
          editRoleSelect.addEventListener('change', function() {
            toggleEditRoleSpecificFields('edit_role' + userId, userId);
          });
          toggleEditRoleSpecificFields('edit_role' + userId, userId);
        }
      });

      // Live username/email validation for edit user modals (exclude current user)
      var editUsernameTimeouts = {};
      var editEmailTimeouts = {};
      document.querySelectorAll('[id^="editUserModal"]').forEach(function(modal) {
        var match = modal.id.match(/editUserModal(\d+)/);
        var userId = match ? match[1] : null;
        if (!userId) return;
        var usernameInput = document.getElementById('edit_username' + userId);
        var emailInput = document.getElementById('edit_email' + userId);
        var usernameError = document.getElementById('edit_username_error_' + userId);
        var emailError = document.getElementById('edit_email_error_' + userId);
        if (!usernameInput || !emailInput) return;
        var manageUrl = (window.manageUserConfig && window.manageUserConfig.manageUserActionUrl) || window.location.pathname;
        function checkEditUsername() {
          var username = usernameInput.value.trim();
          if (username.length < 3) {
            if (usernameError) { usernameError.style.display = 'none'; usernameInput.classList.remove('is-invalid'); }
            return;
          }
          fetch(manageUrl + '?action=check_user_exists&username=' + encodeURIComponent(username) + '&exclude_user_id=' + encodeURIComponent(userId))
            .then(function(r) { return r.json(); })
            .then(function(data) {
              if (usernameError) {
                if (data.username_exists) {
                  usernameError.textContent = data.username_message || 'Username already exists.';
                  usernameError.style.display = 'block';
                  usernameInput.classList.add('is-invalid');
                } else {
                  usernameError.style.display = 'none';
                  usernameInput.classList.remove('is-invalid');
                }
              }
            })
            .catch(function() {});
        }
        function checkEditEmail() {
          var email = emailInput.value.trim();
          if (!email) {
            if (emailError) { emailError.style.display = 'none'; emailInput.classList.remove('is-invalid'); }
            return;
          }
          fetch(manageUrl + '?action=check_user_exists&email=' + encodeURIComponent(email) + '&exclude_user_id=' + encodeURIComponent(userId))
            .then(function(r) { return r.json(); })
            .then(function(data) {
              if (emailError) {
                if (data.email_exists) {
                  emailError.textContent = data.email_message || 'Email already exists.';
                  emailError.style.display = 'block';
                  emailInput.classList.add('is-invalid');
                } else {
                  emailError.style.display = 'none';
                  emailInput.classList.remove('is-invalid');
                }
              }
            })
            .catch(function() {});
        }
        usernameInput.addEventListener('input', function() {
          clearTimeout(editUsernameTimeouts[userId]);
          editUsernameTimeouts[userId] = setTimeout(checkEditUsername, 500);
        });
        usernameInput.addEventListener('blur', checkEditUsername);
        emailInput.addEventListener('input', function() {
          clearTimeout(editEmailTimeouts[userId]);
          editEmailTimeouts[userId] = setTimeout(checkEditEmail, 500);
        });
        emailInput.addEventListener('blur', checkEditEmail);
      });
    });

    // Handle edit role-specific fields
    function toggleEditRoleSpecificFields(roleSelectId, userId) {
      const roleSelect = document.getElementById(roleSelectId);
      if (!roleSelect) return;
      const roleSpecificFields = document.getElementById('editRoleSpecificFields' + userId);
      if (!roleSpecificFields) return;
      const patientField = document.getElementById('editPatientRegistrationField' + userId);
      const therapistField = document.getElementById('editTherapistCodeField' + userId);
      const employeeField = document.getElementById('editEmployeeCodeField' + userId);
      const pharmacyField = document.getElementById('editPharmacyDepartmentField' + userId);
      const doctorField = document.getElementById('editDoctorProfileField' + userId);
      const editDept = document.getElementById('edit_department' + userId);
      const editDoctorId = document.getElementById('edit_doctor_id' + userId);

      if (roleSelect.value === 'patient') {
        roleSpecificFields.style.display = 'block';
        patientField.style.display = 'block';
        therapistField.style.display = 'none';
        if (employeeField) employeeField.style.display = 'none';
        if (pharmacyField) pharmacyField.style.display = 'none';
        if (doctorField) doctorField.style.display = 'none';
        document.getElementById('edit_patient_registration_number' + userId).required = true;
        document.getElementById('edit_therapist_code' + userId).required = false;
        if (document.getElementById('edit_employee_code' + userId)) document.getElementById('edit_employee_code' + userId).required = false;
        if (editDept) editDept.required = false;
        if (editDoctorId) editDoctorId.required = false;
      } else if (roleSelect.value === 'therapist') {
        roleSpecificFields.style.display = 'block';
        patientField.style.display = 'none';
        therapistField.style.display = 'block';
        if (employeeField) employeeField.style.display = 'block';
        if (pharmacyField) pharmacyField.style.display = 'none';
        if (doctorField) doctorField.style.display = 'none';
        document.getElementById('edit_patient_registration_number' + userId).required = false;
        document.getElementById('edit_therapist_code' + userId).required = true;
        if (document.getElementById('edit_employee_code' + userId)) document.getElementById('edit_employee_code' + userId).required = true;
        if (editDept) editDept.required = false;
        if (editDoctorId) editDoctorId.required = false;
      } else if (roleSelect.value === 'doctor') {
        roleSpecificFields.style.display = 'block';
        patientField.style.display = 'none';
        therapistField.style.display = 'none';
        if (employeeField) employeeField.style.display = 'none';
        if (pharmacyField) pharmacyField.style.display = 'none';
        if (doctorField) doctorField.style.display = 'block';
        document.getElementById('edit_patient_registration_number' + userId).required = false;
        document.getElementById('edit_therapist_code' + userId).required = false;
        if (document.getElementById('edit_employee_code' + userId)) document.getElementById('edit_employee_code' + userId).required = false;
        if (editDept) editDept.required = false;
        if (editDoctorId) editDoctorId.required = false;
      } else if (roleSelect.value === 'ip_pharmacy_staff') {
        roleSpecificFields.style.display = 'block';
        patientField.style.display = 'none';
        therapistField.style.display = 'none';
        if (employeeField) employeeField.style.display = 'none';
        if (pharmacyField) pharmacyField.style.display = 'block';
        if (doctorField) doctorField.style.display = 'none';
        document.getElementById('edit_patient_registration_number' + userId).required = false;
        document.getElementById('edit_therapist_code' + userId).required = false;
        if (document.getElementById('edit_employee_code' + userId)) document.getElementById('edit_employee_code' + userId).required = false;
        if (editDept) editDept.required = true;
        if (editDoctorId) editDoctorId.required = false;
      } else {
        roleSpecificFields.style.display = 'none';
        patientField.style.display = 'none';
        therapistField.style.display = 'none';
        if (employeeField) employeeField.style.display = 'none';
        if (pharmacyField) pharmacyField.style.display = 'none';
        if (doctorField) doctorField.style.display = 'none';
        document.getElementById('edit_patient_registration_number' + userId).required = false;
        document.getElementById('edit_therapist_code' + userId).required = false;
        if (document.getElementById('edit_employee_code' + userId)) document.getElementById('edit_employee_code' + userId).required = false;
        if (editDept) editDept.required = false;
        if (editDoctorId) editDoctorId.required = false;
      }
    }

    function changeRole(userId, username, currentRole) {
      // Show role change modal
      const modal = new bootstrap.Modal(document.getElementById('roleChangeModal'));
      document.getElementById('roleChangeUserId').value = userId;
      document.getElementById('roleChangeUsername').textContent = username;
      document.getElementById('roleChangeCurrentRole').textContent = currentRole;
      modal.show();
    }

    function confirmRoleChange() {
      const userId = document.getElementById('roleChangeUserId').value;
      const newRole = document.getElementById('newRole').value;
      
      if (!newRole) {
        alert('Please select a new role');
        return;
      }
      
      if (newRole === document.getElementById('roleChangeCurrentRole').textContent) {
        alert('Please select a different role');
        return;
      }

      var urlTemplate = (window.manageUserConfig && window.manageUserConfig.confirmRoleChangeUrl)
        ? window.manageUserConfig.confirmRoleChangeUrl
        : '/authentication/confirm-role-change/0/';
      window.location.href = urlTemplate.replace(/\/0\/?$/, '/' + userId + '/') + '?new_role=' + encodeURIComponent(newRole);
    }

  window.deleteUser = deleteUser;
  window.changeRole = changeRole;
  window.confirmRoleChange = confirmRoleChange;

  // =========================================================================
  // Hospital Doctor Master Searchable Dropdown & Live Unique Validation
  // =========================================================================
  (function initHospitalDoctorPickers() {
    var openPickerCloser = null;

    function loadCatalog() {
      var el = document.getElementById('hospital-doctors-data');
      if (!el) return { online: false, doctors: [] };
      try {
        return JSON.parse(el.textContent || '{}');
      } catch (e) {
        return { online: false, doctors: [] };
      }
    }

    function wirePicker(container, catalog) {
      if (!container || container.dataset.pickerInitialized === '1') return;
      container.dataset.pickerInitialized = '1';

      var targetInputId = container.getAttribute('data-target-input');
      var errorElId = container.getAttribute('data-error-el');
      var currentUserId = container.getAttribute('data-current-user-id') || '';
      var codeInput = targetInputId ? document.getElementById(targetInputId) : null;
      var errorEl = errorElId ? document.getElementById(errorElId) : null;

      var combobox = container.querySelector('.hospital-doc-combobox');
      var triggerBtn = container.querySelector('.hospital-doc-trigger');
      var triggerLabel = container.querySelector('.hospital-doc-trigger-label');
      var clearBtn = container.querySelector('.hospital-doc-clear-btn');
      var menuEl = container.querySelector('.hospital-doc-menu');
      var searchInput = container.querySelector('.hospital-doctor-search');
      var countBar = container.querySelector('.hospital-doc-count-bar');
      var listEl = container.querySelector('.hospital-doc-list');
      var statusEl = container.querySelector('.hospital-doctor-status');

      var doctors = Array.isArray(catalog.doctors) ? catalog.doctors : [];
      var doctorsByCode = {};
      for (var k = 0; k < doctors.length; k++) {
        doctorsByCode[doctors[k].code] = doctors[k];
      }

      var activeIdx = -1;
      var filteredSelectable = [];

      function updateTriggerDisplay() {
        if (!triggerLabel) return;
        var val = codeInput ? codeInput.value.trim() : '';
        var match = val ? doctorsByCode[val] : null;
        if (match) {
          triggerLabel.textContent = match.code + ' — ' + match.name;
          triggerLabel.classList.remove('placeholder');
          if (clearBtn) clearBtn.style.display = 'inline-block';
        } else if (val) {
          triggerLabel.textContent = val + ' (Manual / Unlisted Code)';
          triggerLabel.classList.remove('placeholder');
          if (clearBtn) clearBtn.style.display = 'inline-block';
        } else {
          triggerLabel.textContent = doctors.length
            ? '-- Search & select hospital doctor --'
            : '-- Hospital Master offline (type code below) --';
          triggerLabel.classList.add('placeholder');
          if (clearBtn) clearBtn.style.display = 'none';
        }
      }

      function closeMenu() {
        if (!menuEl || !triggerBtn) return;
        menuEl.classList.remove('show');
        triggerBtn.classList.remove('open');
        triggerBtn.setAttribute('aria-expanded', 'false');
        activeIdx = -1;
        if (openPickerCloser === closeMenu) {
          openPickerCloser = null;
        }
      }

      function openMenu() {
        if (!menuEl || !triggerBtn) return;
        if (openPickerCloser && openPickerCloser !== closeMenu) {
          openPickerCloser();
        }
        openPickerCloser = closeMenu;
        menuEl.classList.add('show');
        triggerBtn.classList.add('open');
        triggerBtn.setAttribute('aria-expanded', 'true');
        if (searchInput) {
          searchInput.value = '';
          renderList('');
          setTimeout(function () { searchInput.focus(); }, 20);
        } else {
          renderList('');
        }
      }

      function setHighlight(newIdx) {
        if (!listEl) return;
        var items = listEl.querySelectorAll('.hospital-doc-item:not(.disabled)');
        if (!items.length) {
          activeIdx = -1;
          return;
        }
        if (newIdx < 0) newIdx = items.length - 1;
        if (newIdx >= items.length) newIdx = 0;
        for (var i = 0; i < items.length; i++) {
          items[i].classList.toggle('active-opt', i === newIdx);
        }
        activeIdx = newIdx;
        items[newIdx].scrollIntoView({ block: 'nearest' });
      }

      function selectDoctor(doc) {
        if (!doc) return;
        if (codeInput) {
          codeInput.value = doc.code;
        }
        updateTriggerDisplay();
        checkDoctorIdUnique();
        closeMenu();
      }

      function renderList(queryText) {
        if (!listEl) return;
        var rawQ = (queryText || '').trim().toLowerCase();
        var tokens = rawQ ? rawQ.split(/\s+/).filter(Boolean) : [];
        var currentVal = codeInput ? codeInput.value.trim() : '';

        listEl.innerHTML = '';
        filteredSelectable = [];
        activeIdx = -1;

        var matchedCount = 0;
        for (var i = 0; i < doctors.length; i++) {
          var d = doctors[i];
          var haystack = (d.code + ' ' + d.name).toLowerCase();
          var allMatch = true;
          for (var t = 0; t < tokens.length; t++) {
            if (haystack.indexOf(tokens[t]) === -1) {
              allMatch = false;
              break;
            }
          }
          if (!allMatch) continue;
          matchedCount++;

          var assignedToOther =
            d.assigned_user_id &&
            String(d.assigned_user_id) !== String(currentUserId);
          var isCurrentUser =
            d.assigned_user_id &&
            String(d.assigned_user_id) === String(currentUserId);
          var isSelected = currentVal && d.code === currentVal;

          var li = document.createElement('li');
          li.className = 'hospital-doc-item' +
            (assignedToOther ? ' disabled' : '') +
            (isSelected ? ' selected' : '');
          li.setAttribute('data-code', d.code);

          var mainSpan = document.createElement('span');
          mainSpan.className = 'hospital-doc-item-main';

          var codePill = document.createElement('span');
          codePill.className = 'hospital-doc-code-pill';
          codePill.textContent = d.code;

          var nameSpan = document.createElement('span');
          nameSpan.className = 'hospital-doc-item-name';
          nameSpan.textContent = d.name;
          nameSpan.title = d.code + ' — ' + d.name;

          mainSpan.appendChild(codePill);
          mainSpan.appendChild(nameSpan);
          li.appendChild(mainSpan);

          if (assignedToOther) {
            var lockBadge = document.createElement('span');
            lockBadge.className = 'badge bg-secondary';
            lockBadge.textContent = 'Assigned: ' + d.assigned_username;
            li.appendChild(lockBadge);
          } else if (isCurrentUser) {
            var curBadge = document.createElement('span');
            curBadge.className = 'badge bg-primary';
            curBadge.textContent = 'Current';
            li.appendChild(curBadge);
          }

          if (!assignedToOther) {
            filteredSelectable.push(d);
            (function (docObj) {
              li.addEventListener('click', function (ev) {
                ev.preventDefault();
                ev.stopPropagation();
                selectDoctor(docObj);
              });
            })(d);
          }

          listEl.appendChild(li);
        }

        if (matchedCount === 0) {
          var emptyLi = document.createElement('li');
          emptyLi.className = 'hospital-doc-empty';
          emptyLi.textContent = doctors.length
            ? 'No hospital doctor matched "' + queryText.trim() + '".'
            : 'Hospital Doctor Master is offline. Enter the code manually below.';
          listEl.appendChild(emptyLi);
        }

        if (countBar) {
          if (!catalog.online) {
            countBar.textContent = 'Hospital SQL Server offline — manual code entry available below.';
          } else if (rawQ) {
            countBar.textContent = 'Showing ' + matchedCount + ' of ' + doctors.length + ' hospital doctors';
          } else {
            countBar.textContent = doctors.length + ' hospital doctors available (assigned codes are locked)';
          }
        }
      }

      var checkTimer = null;
      function checkDoctorIdUnique() {
        if (!codeInput || !errorEl) return;
        var val = codeInput.value.trim();
        if (!val) {
          errorEl.style.display = 'none';
          errorEl.textContent = '';
          codeInput.classList.remove('is-invalid');
          return;
        }
        var manageUrl = (window.manageUserConfig && window.manageUserConfig.manageUserActionUrl) || window.location.pathname;
        var url = manageUrl + '?action=check_doctor_id_exists&doctor_id=' + encodeURIComponent(val);
        if (currentUserId) {
          url += '&exclude_user_id=' + encodeURIComponent(currentUserId);
        }
        fetch(url)
          .then(function (r) { return r.json(); })
          .then(function (data) {
            if (data && data.exists) {
              errorEl.textContent = data.message || 'Doctor ID is already assigned to another user.';
              errorEl.style.display = 'block';
              codeInput.classList.add('is-invalid');
            } else {
              errorEl.style.display = 'none';
              errorEl.textContent = '';
              codeInput.classList.remove('is-invalid');
            }
          })
          .catch(function () {});
      }

      if (statusEl) {
        statusEl.textContent = catalog.online
          ? doctors.length + ' active hospital doctors loaded from Doctor_Master_New. Click above to search by name or code.'
          : 'Hospital SQL Server is offline; you can enter the Hospital Doctor Code manually below.';
      }
      updateTriggerDisplay();

      if (triggerBtn) {
        triggerBtn.addEventListener('click', function (ev) {
          ev.preventDefault();
          ev.stopPropagation();
          if (menuEl && menuEl.classList.contains('show')) {
            closeMenu();
          } else {
            openMenu();
          }
        });
      }

      if (clearBtn) {
        clearBtn.addEventListener('click', function (ev) {
          ev.preventDefault();
          ev.stopPropagation();
          if (codeInput) codeInput.value = '';
          updateTriggerDisplay();
          checkDoctorIdUnique();
        });
      }

      if (searchInput) {
        searchInput.addEventListener('input', function () {
          renderList(this.value);
        });
        searchInput.addEventListener('keydown', function (ev) {
          if (ev.key === 'ArrowDown') {
            ev.preventDefault();
            setHighlight(activeIdx + 1);
          } else if (ev.key === 'ArrowUp') {
            ev.preventDefault();
            setHighlight(activeIdx - 1);
          } else if (ev.key === 'Enter') {
            ev.preventDefault();
            if (activeIdx >= 0 && filteredSelectable[activeIdx]) {
              selectDoctor(filteredSelectable[activeIdx]);
            } else if (filteredSelectable.length === 1) {
              selectDoctor(filteredSelectable[0]);
            }
          } else if (ev.key === 'Escape') {
            ev.preventDefault();
            closeMenu();
          }
        });
      }

      if (codeInput) {
        codeInput.addEventListener('input', function () {
          updateTriggerDisplay();
          clearTimeout(checkTimer);
          checkTimer = setTimeout(checkDoctorIdUnique, 350);
        });
        codeInput.addEventListener('blur', checkDoctorIdUnique);
      }

      // Close when clicking outside this combobox
      document.addEventListener('click', function (ev) {
        if (combobox && !combobox.contains(ev.target)) {
          closeMenu();
        }
      });

      // Expose reset helper on container
      container._resetHospitalPicker = function () {
        closeMenu();
        updateTriggerDisplay();
      };

      // Prevent submitting edit form while duplicate doctor_id error is active
      var parentForm = container.closest('form');
      if (parentForm && currentUserId) {
        parentForm.addEventListener('submit', function (e) {
          if (errorEl && errorEl.style.display === 'block') {
            e.preventDefault();
            alert(errorEl.textContent || 'Doctor ID is already assigned to another user.');
            return false;
          }
        });
      }
    }

    document.addEventListener('DOMContentLoaded', function () {
      var catalog = loadCatalog();

      // Wire Create User modal picker eagerly
      var addPicker = document.querySelector('[data-hospital-doctor-picker="add"]');
      if (addPicker) {
        wirePicker(addPicker, catalog);
      }

      // Reset Add modal picker when modal closes
      var addModal = document.getElementById('addUserModal');
      if (addModal && addPicker) {
        addModal.addEventListener('hidden.bs.modal', function () {
          var err = document.getElementById('doctor_id-error');
          var inp = document.getElementById('doctor_id');
          if (inp) { inp.value = ''; inp.classList.remove('is-invalid'); }
          if (err) { err.style.display = 'none'; err.textContent = ''; }
          if (typeof addPicker._resetHospitalPicker === 'function') {
            addPicker._resetHospitalPicker();
          }
        });
      }

      // Lazily wire each Edit User modal picker ONLY when that modal opens
      document.querySelectorAll('[id^="editUserModal"]').forEach(function (modalEl) {
        modalEl.addEventListener('show.bs.modal', function () {
          var picker = modalEl.querySelector('[data-hospital-doctor-picker="edit"]');
          if (picker) {
            wirePicker(picker, catalog);
            if (typeof picker._resetHospitalPicker === 'function') {
              picker._resetHospitalPicker();
            }
          }
        });
        modalEl.addEventListener('hidden.bs.modal', function () {
          if (openPickerCloser) openPickerCloser();
        });
      });
    });
  })();

  // =========================================================================
  // Password Show/Hide Toggle & Copy Helpers (User Management)
  // =========================================================================
  (function initPasswordHelpers() {
    var EYE_OPEN_SVG =
      '<svg xmlns="http://www.w3.org/2000/svg" width="16" height="16" fill="currentColor" viewBox="0 0 16 16">' +
      '<path d="M16 8s-3-5.5-8-5.5S0 8 0 8s3 5.5 8 5.5S16 8 16 8M1.173 8a13 13 0 0 1 1.66-2.043C4.12 4.668 5.88 3.5 8 3.5s3.879 1.168 5.168 2.457A13 13 0 0 1 14.828 8q-.086.13-.195.288c-.335.48-.83 1.12-1.465 1.755C11.879 11.332 10.119 12.5 8 12.5s-3.879-1.168-5.168-2.457A13 13 0 0 1 1.172 8z"/>' +
      '<path d="M8 5.5a2.5 2.5 0 1 0 0 5 2.5 2.5 0 0 0 0-5M4.5 8a3.5 3.5 0 1 1 7 0 3.5 3.5 0 0 1-7 0"/>' +
      '</svg>';

    var EYE_SLASH_SVG =
      '<svg xmlns="http://www.w3.org/2000/svg" width="16" height="16" fill="currentColor" viewBox="0 0 16 16">' +
      '<path d="M13.359 11.238C15.06 9.72 16 8 16 8s-3-5.5-8-5.5a7 7 0 0 0-2.79.588l.77.771A6 6 0 0 1 8 3.5c2.12 0 3.879 1.168 5.168 2.457A13 13 0 0 1 14.828 8q-.086.13-.195.288c-.335.48-.83 1.12-1.465 1.755q-.247.248-.517.486z"/>' +
      '<path d="M11.297 9.176a3.5 3.5 0 0 0-4.474-4.474l.823.823a2.5 2.5 0 0 1 2.829 2.829zm-2.943 1.299.822.822a3.5 3.5 0 0 1-4.474-4.474l.823.823a2.5 2.5 0 0 0 2.829 2.829"/>' +
      '<path d="M3.35 5.47q-.27.24-.518.487A13 13 0 0 0 1.172 8l.195.288c.335.48.83 1.12 1.465 1.755C4.121 11.332 5.881 12.5 8 12.5c.716 0 1.39-.133 2.02-.36l.77.772A7 7 0 0 1 8 13.5C3 13.5 0 8 0 8s.939-1.721 2.641-3.238l.708.709zm10.296 8.884-12-12 .708-.708 12 12z"/>' +
      '</svg>';

    function syncEyeIcon(btn, input) {
      if (!btn || !input) return;
      var isVisible = input.type === 'text';
      btn.innerHTML = isVisible ? EYE_SLASH_SVG : EYE_OPEN_SVG;
      btn.setAttribute('title', isVisible ? 'Hide password' : 'Show password');
      btn.setAttribute('aria-label', isVisible ? 'Hide password' : 'Show password');
    }

    document.addEventListener('DOMContentLoaded', function () {
      document.querySelectorAll('[data-toggle-password]').forEach(function (btn) {
        var target = document.getElementById(btn.getAttribute('data-toggle-password'));
        if (target) syncEyeIcon(btn, target);
      });
    });

    document.addEventListener('click', function (ev) {
      var toggleBtn = ev.target.closest('[data-toggle-password]');
      if (toggleBtn) {
        ev.preventDefault();
        var inputId = toggleBtn.getAttribute('data-toggle-password');
        var input = document.getElementById(inputId);
        if (input) {
          input.type = input.type === 'password' ? 'text' : 'password';
          syncEyeIcon(toggleBtn, input);
        }
        return;
      }

      var copyBtn = ev.target.closest('[data-copy-password]');
      if (copyBtn) {
        ev.preventDefault();
        var cId = copyBtn.getAttribute('data-copy-password');
        var cInput = document.getElementById(cId);
        if (cInput && cInput.value) {
          var originalText = copyBtn.textContent;
          if (navigator.clipboard && navigator.clipboard.writeText) {
            navigator.clipboard.writeText(cInput.value).catch(function () {});
          } else {
            cInput.select();
            try { document.execCommand('copy'); } catch (e) {}
          }
          copyBtn.textContent = 'Copied!';
          setTimeout(function () { copyBtn.textContent = originalText; }, 1500);
        }
      }
    });
  })();
