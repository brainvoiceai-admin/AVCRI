// Global variables
    let timeSlots = [];

    // Initialize the dashboard
    document.addEventListener('DOMContentLoaded', function() {
      // Set today's local date as default (avoid UTC toISOString() date shift)
      const today = getLocalISODate(0);
      document.getElementById('date').value = today;
      document.getElementById('leaveDate').value = today;
      
      // Default summary date = tomorrow, but allow user to change it.
      const summaryDateEl = document.getElementById('summaryDate');
      if (summaryDateEl) {
        summaryDateEl.value = getTomorrowISODate();
        summaryDateEl.addEventListener('change', function () {
          generateTherapistAvailabilitySummary();
        });
      }

      // Load actual time slots first, then generate the summary once.
      loadTimeSlots().then(function () {
        generateTherapistAvailabilitySummary();
      });
    });

    function loadTimeSlots() {
      return fetch('/sheduling/therapist-availability/api/time-slots/')
        .then(response => response.json())
        .then(data => {
          if (data.success) {
            timeSlots = data.time_slots || [];
            populateTimeSlots();
          } else {
            console.error('Error loading time slots:', data.error);
            populateDefaultTimeSlots();
          }
        })
        .catch(error => {
          console.error('Error loading time slots:', error);
          populateDefaultTimeSlots();
        });
    }

    function populateTimeSlots() {
      const timeSelect = document.getElementById('time');
      timeSelect.innerHTML = '<option value="">-- Select Time Slot --</option>';
      
      timeSlots.forEach(slot => {
        const option = document.createElement('option');
        option.value = slot.start_time;
        option.textContent = slot.display_name;
        timeSelect.appendChild(option);
      });
    }

    function populateDefaultTimeSlots() {
      // Keep `timeSlots` in sync with the select options for summary rendering.
      timeSlots = [
        { id: 1, start_time: '09:00', slot_name: 'Morning Slot', display_name: '9:00 AM', slot_number: 1 },
        { id: 2, start_time: '10:00', slot_name: 'Late Morning', display_name: '10:00 AM', slot_number: 2 },
        { id: 3, start_time: '14:00', slot_name: 'Afternoon Slot', display_name: '2:00 PM', slot_number: 3 },
        { id: 4, start_time: '15:00', slot_name: 'Late Afternoon', display_name: '3:00 PM', slot_number: 4 },
      ];
      const timeSelect = document.getElementById('time');
      timeSelect.innerHTML = `
        <option value="">-- Select Time Slot --</option>
        <option value="09:00">09:00 AM - 10:00 AM</option>
        <option value="10:00">10:00 AM - 11:00 AM</option>
        <option value="14:00">02:00 PM - 03:00 PM</option>
        <option value="15:00">03:00 PM - 04:00 PM</option>
      `;
    }

    function getLocalISODate(offsetDays = 0) {
      const t = new Date();
      t.setDate(t.getDate() + offsetDays);
      const y = t.getFullYear();
      const m = String(t.getMonth() + 1).padStart(2, '0');
      const d = String(t.getDate()).padStart(2, '0');
      return `${y}-${m}-${d}`;
    }

    function getTomorrowISODate() {
      return getLocalISODate(1);
    }

    function normalizeRequiredSex(sexVal) {
      const x = String(sexVal || '').trim().toUpperCase();
      if (!x) return 'Other';
      if (x.startsWith('F')) return 'Female';
      if (x.startsWith('M')) return 'Male';
      return 'Other';
    }

    function resolveRequiredTherapistGender(item) {
      if (!item) return 'Other';
      const backendGender = normalizeRequiredSex(item.required_therapist_gender);
      if (backendGender === 'Female' || backendGender === 'Male') {
        return backendGender;
      }
      // Fallback matching scheduler rule: children below age 5 -> Female therapist
      const ageRaw = item.patient_age !== null && typeof item.patient_age !== 'undefined'
        ? String(item.patient_age).trim()
        : '';
      const ageMatch = ageRaw.match(/(\d+(?:\.\d+)?)/);
      if (ageMatch) {
        const ageNum = parseFloat(ageMatch[1]);
        if (Number.isFinite(ageNum) && ageNum < 5) {
          return 'Female';
        }
      }
      return normalizeRequiredSex(item.patient_sex);
    }

    function isNurseTreatmentFlag(item) {
      const nurseFlag = typeof item.is_nurse_treatment !== 'undefined'
        ? (item.is_nurse_treatment === true || item.is_nurse_treatment === 'true')
        : false;
      return nurseFlag;
    }

    function parseIntSafe(v) {
      const s = v === null || typeof v === 'undefined' ? '' : String(v).trim();
      if (!s || s === '—') return 0;
      const n = parseInt(s, 10);
      return Number.isFinite(n) ? n : 0;
    }

    async function fetchJsonWithTimeout(url, timeoutMs = 60000) {
      const controller = new AbortController();
      const timer = setTimeout(() => controller.abort(), timeoutMs);
      try {
        const resp = await fetch(url, { signal: controller.signal });
        if (!resp.ok) {
          throw new Error(`Request failed (${resp.status})`);
        }
        return await resp.json();
      } finally {
        clearTimeout(timer);
      }
    }

    async function fetchTherapistRequiredBySlot(dateIso) {
      // Dedicated lightweight backend summary covering unallocated demand for the date:
      // draft (not yet scheduled) and failed (pending reschedule).
      // Already-scheduled/completed bookings return 0 required; never swallows errors into fake 0s.
      const url = `/sheduling/therapist-availability/api/required-summary/?date=${encodeURIComponent(dateIso)}`;
      const json = await fetchJsonWithTimeout(url, 30000);
      if (!json || !json.success) {
        throw new Error((json && json.error) || 'Failed to load required therapist summary');
      }
      return {
        requiredTotals: json.required_totals || { Female: 0, Male: 0 },
        requiredBySlot: json.required_by_slot || {},
        statusBreakdown: json.status_breakdown || {},
        bookingCounts: json.booking_counts || {},
      };
    }

    async function fetchAvailableTherapistStats(dateIso, gender, timeSlotStart) {
      let apiUrl = `/sheduling/therapist-availability/api/available-therapists/?date=${encodeURIComponent(dateIso)}&gender=${encodeURIComponent(gender)}`;
      if (timeSlotStart) {
        apiUrl += `&time=${encodeURIComponent(timeSlotStart)}`;
      }
      const json = await fetchJsonWithTimeout(apiUrl, 30000);
      if (json && json.success) {
        return {
          total_count: json.total_count || 0,
          half_day_leave_count: json.half_day_leave_count || 0,
        };
      }
      return { total_count: 0, half_day_leave_count: 0 };
    }

    async function fetchAvailableTherapists(dateIso, gender, timeSlotStart) {
      const stats = await fetchAvailableTherapistStats(dateIso, gender, timeSlotStart);
      return stats.total_count || 0;
    }

    async function generateTherapistAvailabilitySummary() {
      const box = document.getElementById('tomorrowSummary');
      if (!box) return;

      const summaryDateEl = document.getElementById('summaryDate');
      const dateIso = (summaryDateEl && summaryDateEl.value) ? summaryDateEl.value : getTomorrowISODate();
      const btn = document.getElementById('summaryGenerateBtn');
      if (btn) {
        btn.disabled = true;
        btn.innerHTML = '<i class="fas fa-spinner fa-spin"></i> Generating...';
      }

      box.innerHTML = `
        <h3><i class="fas fa-chart-bar"></i> Therapist Availability Summary</h3>
        <p style="color: var(--gray); font-style: italic; margin-bottom: 15px;">For: ${dateIso}</p>
        <div class="loading"><i class="fas fa-spinner fa-spin"></i> Loading required therapists...</div>
      `;

      try {
        const required = await fetchTherapistRequiredBySlot(dateIso);
        box.innerHTML = `
          <h3><i class="fas fa-chart-bar"></i> Therapist Availability Summary</h3>
          <p style="color: var(--gray); font-style: italic; margin-bottom: 15px;">For: ${dateIso}</p>
          <div class="loading"><i class="fas fa-spinner fa-spin"></i> Loading therapist availability totals...</div>
        `;
        const requiredBySlot = required.requiredBySlot || {};
        const failedBreakdown = (required.statusBreakdown && required.statusBreakdown.failed) || { Female: 0, Male: 0 };
        const failedBookingCount = (required.bookingCounts && required.bookingCounts.failed) || 0;
        const failedTotalTherapists = (failedBreakdown.Female || 0) + (failedBreakdown.Male || 0);
        const rescheduleNoteHtml = failedBookingCount > 0 && failedTotalTherapists > 0
          ? `<div style="margin-bottom:12px; padding:8px 12px; background:#fffbeb; border:1px solid #fcd34d; border-radius:8px; font-size:0.88em; color:#92400e;">
               <i class="fas fa-info-circle"></i> Required counts include <b>${failedTotalTherapists}</b> therapist(s) (Female: <b>${failedBreakdown.Female || 0}</b>, Male: <b>${failedBreakdown.Male || 0}</b>) from <b>${failedBookingCount}</b> therapy booking(s) pending reschedule.
             </div>`
          : '';

        const [femaleStats, maleStats] = await Promise.all([
          fetchAvailableTherapistStats(dateIso, 'female', null),
          fetchAvailableTherapistStats(dateIso, 'male', null),
        ]);
        const femaleAvailTotal = femaleStats.total_count || 0;
        const maleAvailTotal = maleStats.total_count || 0;
        const femaleHalfDayNote = femaleStats.half_day_leave_count > 0
          ? ` <span style="font-size:0.85em;color:#6b7280;">(${femaleStats.half_day_leave_count} half-day)</span>`
          : '';
        const maleHalfDayNote = maleStats.half_day_leave_count > 0
          ? ` <span style="font-size:0.85em;color:#6b7280;">(${maleStats.half_day_leave_count} half-day)</span>`
          : '';

        box.innerHTML = `
          <h3><i class="fas fa-chart-bar"></i> Therapist Availability Summary</h3>
          <p style="color: var(--gray); font-style: italic; margin-bottom: 15px;">For: ${dateIso}</p>
          <div class="loading"><i class="fas fa-spinner fa-spin"></i> Preparing required slot-wise tables...</div>
        `;

        // Render slot tables
        function slotDisplayName(slot) {
          return slot.display_name || slot.slot_name || slot.start_time || '';
        }

        // Slot-wise availability (male/female available counts per time slot).
        // This does NOT require scheduling; it uses leave filters + existing BOOKED TherapistBooking rows.
        box.innerHTML = `
          <h3><i class="fas fa-chart-bar"></i> Therapist Availability Summary</h3>
          <p style="color: var(--gray); font-style: italic; margin-bottom: 15px;">For: ${dateIso}</p>
          <div class="loading"><i class="fas fa-spinner fa-spin"></i> Loading slot-wise availability...</div>
        `;

        const slotStarts = (timeSlots || []).map(s => s.start_time).filter(Boolean);
        const availableFemaleBySlot = {};
        const availableMaleBySlot = {};
        const availableCache = { Female: {}, Male: {} };

        await Promise.all((slotStarts || []).map(async (start) => {
          if (!start) return;
          if (availableCache.Female[start] === undefined) {
            availableCache.Female[start] = await fetchAvailableTherapists(dateIso, 'female', start);
          }
          if (availableCache.Male[start] === undefined) {
            availableCache.Male[start] = await fetchAvailableTherapists(dateIso, 'male', start);
          }
          availableFemaleBySlot[start] = availableCache.Female[start] || 0;
          availableMaleBySlot[start] = availableCache.Male[start] || 0;
        }));

        const femaleTableRows = (timeSlots || []).map(s => {
          const start = s.start_time;
          const display = slotDisplayName(s);
          const req = requiredBySlot[start] ? requiredBySlot[start].Female : 0;
          const avail = availableFemaleBySlot[start] || 0;
          return `
            <tr>
              <td>${escapeHtml(display)}</td>
              <td><b>${req}</b></td>
              <td><b>${avail}</b></td>
            </tr>
          `;
        }).join('');

        const maleTableRows = (timeSlots || []).map(s => {
          const start = s.start_time;
          const display = slotDisplayName(s);
          const req = requiredBySlot[start] ? requiredBySlot[start].Male : 0;
          const avail = availableMaleBySlot[start] || 0;
          return `
            <tr>
              <td>${escapeHtml(display)}</td>
              <td><b>${req}</b></td>
              <td><b>${avail}</b></td>
            </tr>
          `;
        }).join('');

        box.innerHTML = `
          <div style="display:flex; gap:20px; flex-wrap:wrap; margin-bottom: 15px;">
            <div style="flex:1; min-width:220px;">
              <h4 style="margin-bottom:8px;">Therapist Available</h4>
              <div style="display:flex; gap:10px; flex-wrap:wrap;">
                <div style="padding:8px 12px; background:#fde2e9; border-radius:8px;">
                  Female available: <b>${femaleAvailTotal || 0}</b>${femaleHalfDayNote}
                </div>
                <div style="padding:8px 12px; background:#e0e7ff; border-radius:8px;">
                  Male available: <b>${maleAvailTotal || 0}</b>${maleHalfDayNote}
                </div>
              </div>
            </div>
          </div>
          ${rescheduleNoteHtml}

          <div style="margin-top:10px;">
            <h4 style="margin-bottom:8px;">Female Therapist Required (Slot-wise)</h4>
            <table style="width:100%; border-collapse:collapse;">
              <thead>
                <tr>
                  <th style="text-align:left; border-bottom:1px solid #ddd; padding:6px;">Time Slot</th>
                  <th style="text-align:center; border-bottom:1px solid #ddd; padding:6px;">Required</th>
                  <th style="text-align:center; border-bottom:1px solid #ddd; padding:6px;">Available</th>
                </tr>
              </thead>
              <tbody>${femaleTableRows}</tbody>
            </table>
          </div>

          <div style="margin-top:20px;">
            <h4 style="margin-bottom:8px;">Male Therapist Required (Slot-wise)</h4>
            <table style="width:100%; border-collapse:collapse;">
              <thead>
                <tr>
                  <th style="text-align:left; border-bottom:1px solid #ddd; padding:6px;">Time Slot</th>
                  <th style="text-align:center; border-bottom:1px solid #ddd; padding:6px;">Required</th>
                  <th style="text-align:center; border-bottom:1px solid #ddd; padding:6px;">Available</th>
                </tr>
              </thead>
              <tbody>${maleTableRows}</tbody>
            </table>
          </div>
        `;
      } catch (e) {
        const msg = e && e.name === 'AbortError'
          ? 'Request timed out. Please try again (this can happen when the date has many draft therapies or scheduling hasn’t been processed yet).'
          : (e && e.message ? e.message : String(e));
        box.innerHTML = `
          <h3><i class="fas fa-exclamation-circle"></i> Summary could not be generated</h3>
          <p style="color: var(--gray);">Error: ${escapeHtml(msg)}</p>
        `;
      } finally {
        if (btn) {
          btn.disabled = false;
          btn.innerHTML = '<i class="fas fa-redo"></i> Generate';
        }
      }
    }

    // Expose for template `onclick` usage.
    window.generateTherapistAvailabilitySummary = generateTherapistAvailabilitySummary;

    // Simple HTML escape for dynamic HTML injection.
    function escapeHtml(str) {
      return String(str || '')
        .replace(/&/g, '&amp;')
        .replace(/</g, '&lt;')
        .replace(/>/g, '&gt;')
        .replace(/"/g, '&quot;')
        .replace(/'/g, '&#039;');
    }

    function findAvailability() {
      const date = document.getElementById('date').value;
      const time = document.getElementById('time').value;
      const gender = document.getElementById('gender').value;
      const resultDiv = document.getElementById('availableTherapists');
      const btn = document.getElementById('availabilityBtn');

      if (!date || !time || !gender) {
        alert('Please fill all filters');
        return;
      }

      // Show loading state
      btn.disabled = true;
      btn.innerHTML = '<i class="fas fa-spinner fa-spin"></i> Checking...';
      
      resultDiv.innerHTML = `
        <h3><i class="fas fa-list"></i> Available Therapists</h3>
        <div class="loading">
          <i class="fas fa-spinner fa-spin"></i>
          <p>Searching for available therapists...</p>
        </div>
      `;

      // Build API URL
      const apiUrl = `/sheduling/therapist-availability/api/available-therapists/?date=${date}&time=${time}&gender=${gender}`;
      
      fetch(apiUrl)
        .then(response => response.json())
        .then(data => {
          if (data.success) {
            displayAvailableTherapists(data.therapists, data.total_count);
          } else {
            showError(resultDiv, data.error || 'Failed to fetch available therapists');
          }
        })
        .catch(error => {
          console.error('Error fetching available therapists:', error);
          showError(resultDiv, 'Error fetching available therapists');
        })
        .finally(() => {
          // Reset button state
          btn.disabled = false;
          btn.innerHTML = '<i class="fas fa-search"></i> Check Availability';
        });
    }

    function displayAvailableTherapists(therapists, totalCount) {
      const resultDiv = document.getElementById('availableTherapists');
      
      if (therapists.length > 0) {
        resultDiv.innerHTML = `
          <h3><i class="fas fa-list"></i> Available Therapists (${totalCount})</h3>
          <p style="font-size: 0.85rem; color: var(--gray); margin-bottom: 15px; font-style: italic;">
            <i class="fas fa-info-circle"></i> Results exclude therapists on Week Off, Emergency Leave, Deputation, or at the 6-session daily limit
          </p>
          <ul class="therapist-list">
            ${therapists.map(t => {
              // Get gender from API response (should be 'Male', 'Female', or 'Unknown')
              const genderLower = (t.gender || '').toLowerCase();
              const isMale = genderLower === 'male' || genderLower === 'm';
              const isFemale = genderLower === 'female' || genderLower === 'f';
              const genderDisplay = isMale ? 'Male' : (isFemale ? 'Female' : (t.gender || 'Unknown'));
              const genderClass = isMale ? 'male' : (isFemale ? 'female' : 'male');
              const avatarLetter = isMale ? 'M' : (isFemale ? 'F' : '?');
              const gradeDisplay = t.grade || 'N/A';
              const sessionsNote = (typeof t.daily_sessions === 'number' && t.daily_sessions > 0)
                ? ` • ${t.daily_sessions}/6 sessions`
                : '';
              const halfDayBadge = t.is_half_day_leave
                ? ' • <span class="therapist-badge">Half-Day Leave</span>'
                : '';
              
              return `
              <li class="therapist-item">
                <div class="therapist-avatar ${genderClass}">
                  ${avatarLetter}
                </div>
                <div class="therapist-info">
                  <div class="therapist-name">${escapeHtml(t.name)}</div>
                  <div class="therapist-details">
                    ${escapeHtml(genderDisplay)} Therapist • ${escapeHtml(gradeDisplay)}${sessionsNote}
                    ${t.is_bathing ? ' • <span class="therapist-badge">Bathing Specialist</span>' : ''}${halfDayBadge}
                  </div>
                </div>
              </li>
            `;
            }).join('')}
          </ul>
        `;
        resultDiv.className = 'result success';
      } else {
        resultDiv.innerHTML = `
          <h3><i class="fas fa-list"></i> Available Therapists</h3>
          <div class="no-result">
            <i class="far fa-frown"></i>
            <p>No therapists available for selected filters.</p>
          </div>
        `;
        resultDiv.className = 'result';
      }
    }

    function checkLeaves() {
      const date = document.getElementById('leaveDate').value;
      const gender = document.getElementById('leaveGender').value;
      const leaveType = document.getElementById('leaveType').value;
      const resultDiv = document.getElementById('therapistLeaves');
      const btn = document.getElementById('leaveBtn');

      if (!date || !gender || !leaveType) {
        alert('Please select all filters');
        return;
      }

      // Show loading state
      btn.disabled = true;
      btn.innerHTML = '<i class="fas fa-spinner fa-spin"></i> Checking...';
      
      resultDiv.innerHTML = `
        <h3><i class="fas fa-list"></i> Therapists on Leave</h3>
        <div class="loading">
          <i class="fas fa-spinner fa-spin"></i>
          <p>Checking leave schedules...</p>
        </div>
      `;

      // Build API URL
      const apiUrl = `/sheduling/therapist-availability/api/therapists-on-leave/?date=${date}&gender=${gender}&leave_type=${leaveType}`;
      
      fetch(apiUrl)
        .then(response => response.json())
        .then(data => {
          if (data.success) {
            displayTherapistsOnLeave(data.leaves, data.total_count, data.full_day_count, data.half_day_count);
          } else {
            showError(resultDiv, data.error || 'Failed to fetch leave information');
          }
        })
        .catch(error => {
          console.error('Error fetching leave information:', error);
          showError(resultDiv, 'Error fetching leave information');
        })
        .finally(() => {
          // Reset button state
          btn.disabled = false;
          btn.innerHTML = '<i class="fas fa-search"></i> Check Leaves';
        });
    }

    function displayTherapistsOnLeave(leaves, totalCount, fullDayCount, halfDayCount) {
      const resultDiv = document.getElementById('therapistLeaves');
      const halfDaySummary = (typeof halfDayCount === 'number' && halfDayCount > 0)
        ? ` <span style="font-size:0.8em;font-weight:500;color:#6b7280;">(${fullDayCount || 0} Full-Day, ${halfDayCount} Half-Day)</span>`
        : '';
      
      if (leaves.length > 0) {
        resultDiv.innerHTML = `
          <h3><i class="fas fa-list"></i> Therapists on Leave (${totalCount})${halfDaySummary}</h3>
          <ul class="therapist-list">
            ${leaves.map(t => {
              // Get gender from API response (should be 'Male', 'Female', or 'Unknown')
              const genderLower = (t.gender || '').toLowerCase();
              const isMale = genderLower === 'male' || genderLower === 'm';
              const isFemale = genderLower === 'female' || genderLower === 'f';
              const genderDisplay = isMale ? 'Male' : (isFemale ? 'Female' : (t.gender || 'Unknown'));
              const genderClass = isMale ? 'male' : (isFemale ? 'female' : 'male');
              const avatarLetter = isMale ? 'M' : (isFemale ? 'F' : '?');
              const gradeDisplay = t.grade || 'N/A';
              
              // Render one badge per leave category (handles Week Off, Emergency Leave, Deputed, or combined)
              const leaveTypesList = Array.isArray(t.leave_types) && t.leave_types.length
                ? t.leave_types
                : (t.leave_type ? [t.leave_type] : []);
              const leaveTypeBadges = leaveTypesList.map(lt => {
                if (lt === 'Week Off') return '<span class="leave-badge week-off">Week Off</span>';
                if (lt === 'Emergency Leave') return '<span class="leave-badge emergency-leave">Emergency Leave</span>';
                if (lt === 'Deputed') return '<span class="leave-badge deputed" style="background:#fef3c7;color:#92400e;">Deputed</span>';
                return `<span class="leave-badge">${escapeHtml(lt)}</span>`;
              }).join(' ');

              const halfDayBadge = t.is_half_day
                ? ` <span class="leave-badge half-day" style="background:#e0f2fe;color:#075985;">Half-Day${t.half_day_session && t.half_day_session !== 'Half Day' ? ` (${escapeHtml(t.half_day_session)})` : ''}</span>`
                : '';
              
              // Show date range if different from single date
              const dateRange = (t.from_date && t.to_date && t.from_date !== t.to_date)
                ? ` (${escapeHtml(t.from_date)} to ${escapeHtml(t.to_date)})`
                : '';

              const hasConflict = Boolean(t.has_scheduled_conflict && t.scheduled_conflict_count > 0);
              const conflictSlotsText = Array.isArray(t.scheduled_conflict_slots) && t.scheduled_conflict_slots.length
                ? `: ${t.scheduled_conflict_slots.map(s => escapeHtml(s)).join(', ')}`
                : '';
              const conflictHighlightStyle = hasConflict
                ? ' style="background:#fef2f2;border:1.5px solid #ef4444;border-left:5px solid #dc2626;"'
                : '';
              const conflictBadgeHtml = hasConflict
                ? `<div style="margin-top:6px;">
                     <span class="leave-badge" style="background:#fee2e2;color:#b91c1c;border:1px solid #fca5a5;font-weight:600;display:inline-flex;align-items:center;gap:5px;padding:3px 8px;border-radius:6px;">
                       <i class="fas fa-exclamation-triangle"></i>
                       Treatment Scheduled (${t.scheduled_conflict_count} slot${t.scheduled_conflict_count > 1 ? 's' : ''}${conflictSlotsText})
                     </span>
                   </div>`
                : '';
              
              return `
              <li class="therapist-item"${conflictHighlightStyle}>
                <div class="therapist-avatar ${genderClass}">
                  ${avatarLetter}
                </div>
                <div class="therapist-info">
                  <div class="therapist-name">${escapeHtml(t.name)}</div>
                  <div class="therapist-details">
                    ${escapeHtml(genderDisplay)} Therapist • ${escapeHtml(gradeDisplay)}
                    ${leaveTypeBadges}${halfDayBadge}
                    ${dateRange}
                    ${t.reason ? ` • ${escapeHtml(t.reason)}` : ''}
                    ${t.leave_day_name ? ` • ${escapeHtml(t.leave_day_name)}` : ''}
                  </div>
                  ${conflictBadgeHtml}
                </div>
              </li>
            `;
            }).join('')}
          </ul>
        `;
        resultDiv.className = 'result';
      } else {
        resultDiv.innerHTML = `
          <h3><i class="fas fa-list"></i> Therapists on Leave</h3>
          <div class="no-result">
            <i class="far fa-smile"></i>
            <p>No therapists on leave for selected date.</p>
          </div>
        `;
        resultDiv.className = 'result success';
      }
    }

    function showError(resultDiv, message) {
      resultDiv.innerHTML = `
        <h3><i class="fas fa-exclamation-triangle"></i> Error</h3>
        <div class="no-result">
          <i class="fas fa-exclamation-circle"></i>
          <p>${message}</p>
        </div>
      `;
      resultDiv.className = 'result error';
    }