// State: allocation run in progress (Final Schedule)
let allocationInProgress = false;
// State: Final Schedule already run for the currently selected draft date (from status API)
let finalScheduleAlreadyRun = false;
// State: Pre-schedule conflict & duplicate check report for the selected draft date
let currentDraftConflictReport = null;
let draftConflictDetailsExpanded = true;
let pendingChangeSlotBookingId = null;
let pendingChangeSlotSelectedId = null;
let pendingChangeSlotIsReviewContext = false;

// Show/hide full-page overlay while long-running scheduling tasks execute
function showPageOverlay(message) {
    const overlay = document.getElementById('page-overlay');
    if (!overlay) {
        return;
    }
    const messageEl = overlay.querySelector('.overlay-message');
    if (messageEl && message) {
        messageEl.textContent = message;
    }
    overlay.style.display = 'flex';
}

function hidePageOverlay() {
    const overlay = document.getElementById('page-overlay');
    if (!overlay) {
        return;
    }
    overlay.style.display = 'none';
}

// Central helper to toggle allocation state + overlay + navigation warning
function setAllocationInProgress(value, overlayMessage) {
    allocationInProgress = !!value;

    if (allocationInProgress) {
        const msg = overlayMessage || 'Scheduling is running. Please do not refresh or close this page.';
        showPageOverlay(msg);
        window.onbeforeunload = function (e) {
            e = e || window.event;
            // Standard beforeunload message (exact text may be ignored by some browsers)
            const warning = 'Scheduling is running. If you leave or refresh, the operation may be interrupted.';
            if (e) {
                e.returnValue = warning;
            }
            return warning;
        };
    } else {
        hidePageOverlay();
        window.onbeforeunload = null;
    }

    updateScheduleButtonsState();
}

// True if dateStr (YYYY-MM-DD) is before today (local date).
function isPastDate(dateStr) {
    if (!dateStr) return false;
    const today = new Date();
    const y = today.getFullYear(), m = String(today.getMonth() + 1).padStart(2, '0'), d = String(today.getDate()).padStart(2, '0');
    const todayStr = y + '-' + m + '-' + d;
    return dateStr < todayStr;
}

// Single place to enable/disable Final Schedule (past date + allocation running).
function updateScheduleButtonsState() {
    const draftDate = document.getElementById('draft-date') && document.getElementById('draft-date').value;
    const finalScheduleBtn = document.getElementById('final-schedule-btn');

    if (finalScheduleBtn) {
        const past = isPastDate(draftDate);
        const disabled = allocationInProgress || !draftDate || past || finalScheduleAlreadyRun;
        finalScheduleBtn.disabled = disabled;
        if (disabled) {
            finalScheduleBtn.setAttribute('disabled', 'disabled');
        } else {
            finalScheduleBtn.removeAttribute('disabled');
        }
        if (finalScheduleAlreadyRun) {
            finalScheduleBtn.innerHTML = '<span>🎯</span> Final Schedule (Already Run)';
            finalScheduleBtn.title = 'Final Schedule has already been run for this date.';
            finalScheduleBtn.classList.remove('btn-primary');
            finalScheduleBtn.classList.add('btn-secondary');
        } else if (past) {
            finalScheduleBtn.innerHTML = '<span>🎯</span> Final Schedule';
            finalScheduleBtn.title = 'Not available for past dates. Select today or a future date.';
            finalScheduleBtn.classList.remove('btn-secondary');
            finalScheduleBtn.classList.add('btn-primary');
        } else if (allocationInProgress) {
            finalScheduleBtn.innerHTML = '<span>🎯</span> Final Schedule';
            finalScheduleBtn.title = 'Scheduling in progress. Please wait.';
            finalScheduleBtn.classList.remove('btn-secondary');
            finalScheduleBtn.classList.add('btn-primary');
        } else {
            finalScheduleBtn.innerHTML = '<span>🎯</span> Final Schedule';
            finalScheduleBtn.title = '';
            finalScheduleBtn.classList.remove('btn-secondary');
            finalScheduleBtn.classList.add('btn-primary');
        }
    }

    const checkConflictsBtn = document.getElementById('check-conflicts-btn');
    if (checkConflictsBtn) {
        checkConflictsBtn.disabled = !!allocationInProgress;
        if (allocationInProgress) {
            checkConflictsBtn.setAttribute('disabled', 'disabled');
        } else {
            checkConflictsBtn.removeAttribute('disabled');
        }
    }
}

function syncScheduledDateOnLoad() {
    const scheduledDateInput = document.getElementById('scheduled-date');
    if (!scheduledDateInput) return;
    if (scheduledDateInput.defaultValue && scheduledDateInput.value !== scheduledDateInput.defaultValue) {
        scheduledDateInput.value = scheduledDateInput.defaultValue;
    }
    const expectedDate = (scheduledDateInput.value || '').trim();
    if (!expectedDate) return;
    const renderedLinks = document.querySelectorAll(
        '#therapist-scheduled-body .patient-name-link[data-schedule-date], #nurse-scheduled-body .patient-name-link[data-schedule-date]'
    );
    const hasMismatchedRow = Array.from(renderedLinks).some(el => {
        const rowDate = (el.getAttribute('data-schedule-date') || '').trim();
        return rowDate && rowDate !== expectedDate;
    });
    if (hasMismatchedRow) {
        loadTherapyData('allocated', expectedDate, getPatientSearchValue());
    }
}

// Initialize the dashboard
document.addEventListener('DOMContentLoaded', function () {
    // Delegated handler so draft PDF works even if setupEventListeners fails partway (missing ids, etc.)
    if (!window.__schedulingDraftPdfDelegated) {
        window.__schedulingDraftPdfDelegated = true;
        document.addEventListener('click', function (e) {
            const pdfBtn = e.target.closest && e.target.closest('#export-draft-pdf');
            if (!pdfBtn || pdfBtn.disabled) return;
            e.preventDefault();
            exportDraftTherapyTimeslotPDF();
        });
    }
    setupEventListeners();
    syncScheduledDateOnLoad();
    updateScheduleButtonsState();
    setTimeout(updateScheduleButtonsState, 50);
    initSchedulingLiveSync();
});

window.addEventListener('pageshow', function (event) {
    if (event.persisted) {
        syncScheduledDateOnLoad();
    }
});

function _bindClick(id, handler) {
    const el = document.getElementById(id);
    if (el) {
        el.addEventListener('click', handler);
    } else {
        console.warn('[Therapy scheduling] Missing #' + id + ' — skip click binding');
    }
}

function _bindChange(id, handler) {
    const el = document.getElementById(id);
    if (el) {
        el.addEventListener('change', handler);
    } else {
        console.warn('[Therapy scheduling] Missing #' + id + ' — skip change binding');
    }
}

// Tab switching
function setupEventListeners() {
    // User therapy entry / doctor patients pages reuse draft PDF export only — no scheduling UI.
    if (!document.getElementById('draft-loading')) {
        return;
    }
    // Tab switching
    document.querySelectorAll('.tab').forEach(tab => {
        tab.addEventListener('click', function () {
            document.querySelectorAll('.tab').forEach(t => t.classList.remove('active'));
            document.querySelectorAll('.tab-content').forEach(c => c.classList.remove('active'));
            this.classList.add('active');
            const panelId = this.dataset.tab;
            const panel = panelId ? document.getElementById(panelId) : null;
            if (panel) {
                panel.classList.add('active');
            } else {
                console.warn('[Therapy scheduling] Missing tab panel #' + panelId);
            }
            updateScheduleButtonsState();
        });
    });

    // Check Conflicts button (standalone in Draft Therapies)
    _bindClick('check-conflicts-btn', triggerCheckDraftConflicts);

    // Final Schedule button
    _bindClick('final-schedule-btn', triggerFinalSchedule);

    // Schedule all drafts (hidden by default)
    _bindClick('schedule-all', scheduleAllDrafts);

    // Modal event listeners
    _bindClick('confirmScheduleBtn', confirmSchedule);
    // Reschedule no longer uses modal - it uses the date filter directly
    // document.getElementById('confirmRescheduleBtn') is kept for potential future use

    // Date filters - show therapies scheduled for the selected date
    _bindChange('draft-date', function () {
        finalScheduleAlreadyRun = false;
        clearDraftConflictPanel();
        updateScheduleButtonsState();
        if (this.value) {
            loadTherapyData('draft', this.value);
            checkFinalScheduleStatus(this.value);
        } else {
            loadTherapyData('draft', '');
        }
    });

    // Draft search - Enter key
    var draftSearchInput = document.getElementById('draft-search');
    if (draftSearchInput) {
        draftSearchInput.addEventListener('keydown', function (e) {
            if (e.key === 'Enter') {
                e.preventDefault();
                draftSearchClick();
            }
        });
    }
    const failedDateInput = document.getElementById('failed-date');
    if (failedDateInput) {
        failedDateInput.addEventListener('change', function () {
            if (this.value) {
                loadTherapyData('failed', this.value);
            } else {
                loadTherapyData('failed', '');
            }
            updateScheduleButtonsState();
        });
        failedDateInput.addEventListener('input', function () {
            updateScheduleButtonsState();
        });
    }
    _bindChange('scheduled-date', function () {
        const selectedDate = this.value || '';
        activateScheduledTab();
        const patientFilter = getPatientSearchValue();
        loadTherapyData('allocated', selectedDate, patientFilter);
    });

    const patientSearchInput = document.getElementById('patient-search');
    const patientSearchBtn = document.getElementById('patient-search-btn');
    const clearPatientSearchBtn = document.getElementById('clear-patient-search');

    if (patientSearchBtn) {
        patientSearchBtn.addEventListener('click', () => applyPatientNameFilter());
    }
    if (patientSearchInput) {
        patientSearchInput.addEventListener('keyup', (event) => {
            if (event.key === 'Enter') {
                event.preventDefault();
                applyPatientNameFilter();
            }
        });
    }
    if (clearPatientSearchBtn) {
        clearPatientSearchBtn.addEventListener('click', () => {
            if (patientSearchInput) {
                patientSearchInput.value = '';
            }
            applyPatientNameFilter('');
        });
    }

    // Export to Excel button
    _bindClick('export-therapy-excel', function () {
        exportTherapyScheduleToExcel();
    });

    // Print to PDF button
    _bindClick('print-therapy-pdf', function () {
        printTherapyScheduleToPDF();
    });

    // Draft PDF: bound via document delegation in DOMContentLoaded (avoids double-fire / duplicate)

    // Individual reschedule buttons (schedule buttons removed)
    document.addEventListener('click', function (e) {
        // Use closest to handle clicks on button children (text, icons, etc.)
        const rescheduleBtn = e.target.closest ? e.target.closest('.reschedule-single') : null;
        if (rescheduleBtn) {
            const id = parseInt(rescheduleBtn.dataset.id);
            if (!isNaN(id)) {
                rescheduleSingleFailed(id);
            } else {
                console.error('Invalid allocation ID:', rescheduleBtn.dataset.id);
                alert('Error: Invalid therapy ID. Please refresh the page and try again.');
            }
            return;
        }

        const patientLink = e.target.closest ? e.target.closest('.patient-name-link') : null;
        if (patientLink) {
            const patientName = patientLink.dataset.patientName || '';
            const scheduleDate = patientLink.dataset.scheduleDate || '';
            if (patientName) {
                applyPatientNameFilter(patientName, scheduleDate);
            }
        }
    });
}

function getPatientSearchValue() {
    const input = document.getElementById('patient-search');
    return input ? input.value.trim() : '';
}

function activateScheduledTab() {
    document.querySelectorAll('.tab').forEach(t => t.classList.remove('active'));
    document.querySelectorAll('.tab-content').forEach(c => c.classList.remove('active'));
    const scheduledTab = document.querySelector('[data-tab="scheduled"]');
    const scheduledContent = document.getElementById('scheduled');
    if (scheduledTab) {
        scheduledTab.classList.add('active');
    }
    if (scheduledContent) {
        scheduledContent.classList.add('active');
    }
}

function applyPatientNameFilter(patientNameOverride = null, scheduleDateOverride = null) {
    const searchInput = document.getElementById('patient-search');
    const patientValue = patientNameOverride !== null ? patientNameOverride : getPatientSearchValue();
    if (patientNameOverride !== null && searchInput) {
        searchInput.value = patientNameOverride;
    }

    const dateInput = document.getElementById('scheduled-date');
    let targetDate = scheduleDateOverride || (dateInput ? dateInput.value : '');
    if (dateInput && scheduleDateOverride && dateInput.value !== scheduleDateOverride) {
        dateInput.value = scheduleDateOverride;
    }

    activateScheduledTab();
    loadTherapyData('allocated', targetDate, patientValue);
}

function loadTherapyData(status, date, patientName = '', options = {}) {
    const params = new URLSearchParams();
    params.append('status', status || '');
    if (date) {
        params.append('date', date);
    }
    if (patientName) {
        params.append('patient_name', patientName);
    }
    const queryString = params.toString();
    const url = `/sheduling/scheduling/api/therapy-data/?${queryString}`;

    return fetch(url, { cache: 'no-store' })
        .then(response => response.json())
        .then(data => {
            if (data.success) {
                updateTable(status, data.data);
                if (options && options.skipStats) {
                    return data;
                }
                if (options && options.updateOnlyOwnStat) {
                    updateSingleStat(status, data.data.length);
                } else {
                    updateStats(data.data);
                }
            }
            return data;
        })
        .catch(error => {
            if (!(options && options.silent)) {
                console.error('Error loading therapy data:', error);
            }
            return null;
        });
}

function updateSingleStat(status, count) {
    const targetId =
        status === 'draft'
            ? 'draft-count'
            : status === 'failed'
                ? 'failed-count'
                : (status === 'allocated' || status === 'scheduled')
                    ? 'allocated-count'
                    : null;
    if (!targetId) return;
    const el = document.getElementById(targetId);
    if (el) el.textContent = String(count);
}

// Helper function to convert 24-hour time to 12-hour format
function format12Hour(time24) {
    if (!time24) return '—';
    const parts = String(time24).split(':');
    if (parts.length !== 2) return time24;
    let hours = parseInt(parts[0], 10);
    const minutes = parts[1];
    const period = hours >= 12 ? 'PM' : 'AM';
    hours = hours % 12;
    hours = hours ? hours : 12; // 0 should be 12
    return `${hours}:${minutes} ${period}`;
}

// Helper to get sort key for room hierarchy
function getRoomSortKey(roomNo) {
    if (!roomNo) return [99, 999999, ""];
    
    const s = String(roomNo).trim().toUpperCase();
    const priorities = {
        'DS': 1,
        'NR': 2,
        'CT': 3,
        'MG': 4,
        'FG': 5,
        'CB': 6
    };
    
    // Match prefix (letters) and number (digits) separately for robustness
    const prefixMatch = s.match(/([A-Z]{2,})/);
    const numMatch = s.match(/([0-9]+)/);
    
    if (prefixMatch) {
        const prefix = prefixMatch[1];
        const priority = priorities[prefix] || 90;
        const num = numMatch ? parseInt(numMatch[1], 10) : 0;
        return [priority, num, s];
    }
    
    // Fallback for single letter codes
    const singleMatch = s.match(/([A-Z])/);
    if (singleMatch) {
        const prefix = singleMatch[1];
        const priority = priorities[prefix] || 90;
        const num = numMatch ? parseInt(numMatch[1], 10) : 0;
        return [priority, num, s];
    }
    return [95, 0, s];
}

// Comparison function for rooms
function compareRooms(a, b) {
    const keyA = getRoomSortKey(a);
    const keyB = getRoomSortKey(b);
    
    if (keyA[0] !== keyB[0]) return keyA[0] - keyB[0];
    if (keyA[1] !== keyB[1]) return keyA[1] - keyB[1];
    return keyA[2].localeCompare(keyB[2]);
}

function updateTable(status, data) {
    // For draft status, separate into therapist and nurse treatments
    if (status === 'draft') {
        const therapistTbody = document.getElementById('draft-therapist-body');
        const nurseTbody = document.getElementById('draft-nurse-body');

        if (!therapistTbody || !nurseTbody) {
            console.error('Table bodies not found for draft therapies');
            return;
        }

        // Separate therapist and nurse treatments
        const therapistData = [];
        const nurseData = [];

        data.forEach(item => {
            const nurseFlag = typeof item.is_nurse_treatment !== 'undefined'
                ? (item.is_nurse_treatment === true || item.is_nurse_treatment === 'true')
                : false;
            const isNurseTreatment = nurseFlag;

            if (isNurseTreatment) {
                nurseData.push(item);
            } else {
                therapistData.push(item);
            }
        });

        // Keep same-patient draft therapies contiguous:
        // room hierarchy first, then patient, then slot/therapy inside that patient.
        const draftSort = (a, b) => {
            // 1. Room Hierarchy
            const roomA = a.patient_room_no || '';
            const roomB = b.patient_room_no || '';
            const roomCompare = compareRooms(roomA, roomB);
            if (roomCompare !== 0) return roomCompare;

            // 2. Patient Reg No (primary patient grouping key)
            const regA = String(a.patient_reg_no || '');
            const regB = String(b.patient_reg_no || '');
            if (regA !== regB) return regA.localeCompare(regB);

            // 3. Patient Name (secondary grouping key)
            const nameA = (a.patient_name || '').toLowerCase();
            const nameB = (b.patient_name || '').toLowerCase();
            if (nameA !== nameB) return nameA.localeCompare(nameB);

            // 4. Timeslot (inside same patient)
            const timeA = a.timeslot || '23:59';
            const timeB = b.timeslot || '23:59';
            if (timeA !== timeB) return timeA.localeCompare(timeB);

            // 5. Therapy name (stable ordering for same patient+slot)
            const thA = (a.therapy_name || '').toLowerCase();
            const thB = (b.therapy_name || '').toLowerCase();
            return thA.localeCompare(thB);
        };
        therapistData.sort(draftSort);
        nurseData.sort(draftSort);

        // Render therapist table with patient grouping
        therapistTbody.innerHTML = '';
        if (therapistData.length === 0) {
            therapistTbody.innerHTML = `
                        <tr>
                            <td colspan="6" class="empty-state">
                                <div class="empty-state-icon">📋</div>
                                <div>No draft therapist treatments found for this date.</div>
                            </td>
                        </tr>
                    `;
        } else {
            let prevPatient = null;
            let groupIdx = 0;
            therapistData.forEach(item => {
                const patientKey = (item.patient_name || '') + '|' + (item.patient_reg_no || '');
                if (patientKey !== prevPatient) {
                    groupIdx++;
                    prevPatient = patientKey;
                }
                const fromVal = item.from_date ? formatDateDMYForDraftPdf(item.from_date) : '—';
                const toVal = item.to_date ? formatDateDMYForDraftPdf(item.to_date) : '—';
                const bookingIdAttr = item.booking_id ? String(item.booking_id) : '';
                const row = document.createElement('tr');
                row.className = 'draft-row' + (groupIdx % 2 === 0 ? ' patient-group-alt' : '');
                if (bookingIdAttr) {
                    row.setAttribute('data-booking-id', bookingIdAttr);
                }
                row.setAttribute('data-patient', (item.patient_name || '').toLowerCase());
                row.setAttribute('data-therapy', (item.therapy_name || '').toLowerCase());
                row.setAttribute('data-regno', (item.patient_reg_no || '').toLowerCase());
                row.innerHTML = `
                            <td>
                                <div style="font-weight: 500;">${escapeHtml(item.patient_name)}</div>
                                <div style="font-size: 12px; color: var(--gray);">${escapeHtml(item.patient_reg_no)}</div>
                            </td>
                            <td>
                                <div>${escapeHtml(item.therapy_name)}</div>
                                <div class="draft-row-conflict-badges"></div>
                            </td>
                            <td>${fromVal}</td>
                            <td>${toVal}</td>
                            <td>${format12Hour(item.timeslot) || '—'}${item.vamanam_timing ? `<br><span class="badge bg-danger text-white" style="font-size:11px; font-weight:600; padding:2px 6px; border-radius:4px;"><i class="fas fa-stopwatch me-1"></i>Start: ${escapeHtml(item.vamanam_timing)}</span>` : ''}</td>
                            <td>${item.patient_room_no || '—'}</td>
                        `;
                therapistTbody.appendChild(row);
            });
        }

        // Render nurse table with patient grouping
        nurseTbody.innerHTML = '';
        if (nurseData.length === 0) {
            nurseTbody.innerHTML = `
                        <tr>
                            <td colspan="5" class="empty-state">
                                <div class="empty-state-icon">📋</div>
                                <div>No draft nurse treatments found for this date.</div>
                            </td>
                        </tr>
                    `;
        } else {
            let prevPatient = null;
            let groupIdx = 0;
            nurseData.forEach(item => {
                const patientKey = (item.patient_name || '') + '|' + (item.patient_reg_no || '');
                if (patientKey !== prevPatient) {
                    groupIdx++;
                    prevPatient = patientKey;
                }
                const fromVal = item.from_date ? formatDateDMYForDraftPdf(item.from_date) : '—';
                const toVal = item.to_date ? formatDateDMYForDraftPdf(item.to_date) : '—';
                const bookingIdAttr = item.booking_id ? String(item.booking_id) : '';
                const row = document.createElement('tr');
                row.className = 'draft-row' + (groupIdx % 2 === 0 ? ' patient-group-alt' : '');
                if (bookingIdAttr) {
                    row.setAttribute('data-booking-id', bookingIdAttr);
                }
                row.setAttribute('data-patient', (item.patient_name || '').toLowerCase());
                row.setAttribute('data-therapy', (item.therapy_name || '').toLowerCase());
                row.setAttribute('data-regno', (item.patient_reg_no || '').toLowerCase());
                row.innerHTML = `
                            <td>
                                <div style="font-weight: 500;">${escapeHtml(item.patient_name)}</div>
                                <div style="font-size: 12px; color: var(--gray);">${escapeHtml(item.patient_reg_no)}</div>
                            </td>
                            <td>
                                <div>${escapeHtml(item.therapy_name)}</div>
                                <div class="draft-row-conflict-badges"></div>
                            </td>
                            <td>${fromVal}</td>
                            <td>${toVal}</td>
                            <td>${item.patient_room_no || '—'}</td>
                        `;
                nurseTbody.appendChild(row);
            });
        }

        // Update counts
        document.getElementById('draft-therapist-count').textContent = therapistData.length;
        document.getElementById('draft-nurse-count').textContent = nurseData.length;

        // Re-apply search filter if active
        const searchVal = document.getElementById('draft-search');
        if (searchVal && searchVal.value.trim()) {
            filterDraftTables(searchVal.value.trim().toLowerCase());
        }

        // Re-apply conflict badges if report is already loaded for this date
        const selectedDraftDate = document.getElementById('draft-date')?.value || '';
        if (currentDraftConflictReport && currentDraftConflictReport.date === selectedDraftDate) {
            applyConflictFlagsToDraftTables(currentDraftConflictReport);
        }

        return;
    }

    // For scheduled/allocated status, separate into therapist and nurse schedules
    if (status === 'allocated' || status === 'scheduled') {
        const therapistTbody = document.getElementById('therapist-scheduled-body');
        const nurseTbody = document.getElementById('nurse-scheduled-body');

        if (!therapistTbody || !nurseTbody) {
            console.error('Table bodies not found for scheduled therapies');
            return;
        }

        // Strictly display only treatments matching the selected Scheduled Therapies date
        const activeScheduledDate = (document.getElementById('scheduled-date')?.value || '').trim();
        const dateFilteredData = activeScheduledDate
            ? data.filter(item => ((item.date || item.from_date || '').trim() === activeScheduledDate))
            : [];

        // Separate therapist and nurse treatments
        // Filter out zero-therapist therapies (not nurse treatments) from scheduled display
        const therapistData = [];
        const nurseData = [];

        dateFilteredData.forEach(item => {
            const hasNurses = item.nurses && item.nurses.length > 0;
            const hasTherapists = item.therapists && item.therapists.length > 0;
            const nurseFlag = typeof item.is_nurse_treatment !== 'undefined'
                ? (item.is_nurse_treatment === true || item.is_nurse_treatment === 'true')
                : false;
            const isNurseTreatment = nurseFlag || (hasNurses && !hasTherapists);

            // Skip zero-therapist therapies (not nurse treatments) - they appear only in prescription PDF
            if (!isNurseTreatment && (!hasTherapists || item.therapists.length === 0)) {
                // This is a zero-therapist therapy (not a nurse treatment), skip it from scheduled display
                return; // Skip this item
            }

            if (isNurseTreatment) {
                nurseData.push(item);
            } else {
                therapistData.push(item);
            }
        });

        // Sort both arrays: 1. Timeslot (Chronological), 2. Room Hierarchy (STRICT), 3. Name
        const scheduledSort = (a, b) => {
            // 1. Timeslot (Chronological)
            const timeA = (a.timeslot && a.timeslot !== '00:00') ? a.timeslot : '23:59';
            const timeB = (b.timeslot && b.timeslot !== '00:00') ? b.timeslot : '23:59';
            if (timeA !== timeB) return timeA.localeCompare(timeB);

            // 2. Room Hierarchy
            const roomA = a.patient_room_no || '';
            const roomB = b.patient_room_no || '';
            const roomCompare = compareRooms(roomA, roomB);
            if (roomCompare !== 0) return roomCompare;

            // 3. Patient Name
            return (a.patient_name || '').toLowerCase().localeCompare((b.patient_name || '').toLowerCase());
        };
        therapistData.sort(scheduledSort);
        nurseData.sort(scheduledSort);

        // Update therapist table
        therapistTbody.innerHTML = '';
        if (therapistData.length === 0) {
            therapistTbody.innerHTML = `
                        <tr>
                            <td colspan="8" class="empty-state">
                                <div class="empty-state-icon">✅</div>
                                <div>No therapist schedules found for this date.</div>
                            </td>
                        </tr>
                    `;
        } else {
            therapistData.forEach(item => {
                const hasNurses = item.nurses && item.nurses.length > 0;
                const hasTherapists = item.therapists && item.therapists.length > 0;
                const nurseFlag = typeof item.is_nurse_treatment !== 'undefined'
                    ? (item.is_nurse_treatment === true || item.is_nurse_treatment === 'true')
                    : false;
                const isNurseTreatment = nurseFlag || (hasNurses && !hasTherapists);
                let slotDisplay = (isNurseTreatment && (!item.timeslot || item.timeslot === '00:00'))
                    ? '—'
                    : format12Hour(item.timeslot);
                if (item.vamanam_timing) {
                    slotDisplay += `<br><span class="badge bg-danger text-white" style="font-size:11px; font-weight:600; padding:2px 6px; border-radius:4px;"><i class="fas fa-stopwatch me-1"></i>Start: ${escapeHtml(item.vamanam_timing)}</span>`;
                }
                const scheduleDate = item.date || item.from_date || '';
                const therapistsHtml = item.therapists && item.therapists.length > 0
                    ? `<div class="therapist-list">${item.therapists.map(t => {
                        const rawName = t.name || t.code || t;
                        const cleanedName = rawName.replace(/\(bathing\)/gi, '').replace(/^\*/, '').trim();
                        const isBathing = t.is_bathing === true || rawName.startsWith('*') || /\(bathing\)/i.test(rawName);
                        const isSenior = t.is_senior === true;
                        let displayName = cleanedName;
                        // Add (senior) prefix for Dhara & Pizichil senior therapists
                        if (isSenior) {
                            displayName = `${cleanedName} (senior)`;
                        }
                        if (isBathing) {
                            displayName = `*${displayName}`;
                        }
                        let badgeClass = 'therapist-badge';
                        if (isSenior) {
                            badgeClass += ' senior-therapist';
                        }
                        if (isBathing) {
                            badgeClass += ' bathing-therapist';
                        }
                        return `<span class="${badgeClass}">${escapeHtml(displayName)}</span>`;
                    }).join('')}</div>`
                    : '<span class="muted">Not assigned</span>';

                // Generate therapy name with Change Log button if rescheduled
                let therapyNameHtml = escapeHtml(item.therapy_name);
                if (item.is_rescheduled) {
                    therapyNameHtml = `
                        <div style="display: flex; align-items: center; gap: 8px;">
                            <span>${escapeHtml(item.therapy_name)}</span>
                            <button class="btn-change-log" data-allocation-id="${item.id}" data-booking-id="${item.booking_id}" data-date="${escapeHtml(scheduleDate)}" title="View Change Log" style="background: #3b82f6; color: white; border: none; padding: 4px 10px; border-radius: 4px; cursor: pointer; font-size: 11px; font-weight: 600; white-space: nowrap;">
                                📋 Change Log
                            </button>
                        </div>
                    `;
                }

                const row = document.createElement('tr');
                if (item.is_rescheduled) {
                    row.classList.add('row-rescheduled');
                }
                row.innerHTML = `
                            <td>
                                <button type="button" class="patient-name-link" data-patient-name="${escapeHtml(item.patient_name)}" data-schedule-date="${escapeHtml(scheduleDate)}">
                                    <div style="font-weight: 500;">${escapeHtml(item.patient_name)}</div>
                                    <div style="font-size: 12px; color: var(--gray);">${escapeHtml(item.patient_reg_no)}</div>
                                </button>
                            </td>
                            <td>${therapyNameHtml}</td>
                            <td>${slotDisplay}</td>
                            <td>${formatDateDMYForDraftPdf(item.date || item.from_date)}</td>
                            <td>${escapeHtml(item.room_no || '—')}</td>
                            <td>${escapeHtml(item.patient_room_no || '—')}</td>
                            <td>${therapistsHtml}</td>
                            <td>${escapeHtml(item.allocated_by || 'System')}</td>
                        `;
                therapistTbody.appendChild(row);
            });
        }


        // Update nurse table
        nurseTbody.innerHTML = '';
        if (nurseData.length === 0) {
            nurseTbody.innerHTML = `
                        <tr>
                            <td colspan="4" class="empty-state">
                                <div class="empty-state-icon">✅</div>
                                <div>No nurse schedules found for this date.</div>
                            </td>
                        </tr>
                    `;
        } else {
            nurseData.forEach(item => {
                const scheduleDate = item.date || item.from_date || '';

                // Generate therapy name with Change Log button if rescheduled
                let therapyNameHtml = escapeHtml(item.therapy_name);
                if (item.is_rescheduled) {
                    therapyNameHtml = `
                        <div style="display: flex; align-items: center; gap: 8px;">
                            <span>${escapeHtml(item.therapy_name)}</span>
                            <button class="btn-change-log" data-allocation-id="${item.id}" data-booking-id="${item.booking_id}" data-date="${escapeHtml(scheduleDate)}" title="View Change Log" style="background: #3b82f6; color: white; border: none; padding: 4px 10px; border-radius: 4px; cursor: pointer; font-size: 11px; font-weight: 600; white-space: nowrap;">
                                📋 Change Log
                            </button>
                        </div>
                    `;
                }

                const row = document.createElement('tr');
                if (item.is_rescheduled) {
                    row.classList.add('row-rescheduled');
                }
                row.innerHTML = `
                            <td>
                                <button type="button" class="patient-name-link" data-patient-name="${escapeHtml(item.patient_name)}" data-schedule-date="${escapeHtml(scheduleDate)}">
                                    <div style="font-weight: 500;">${escapeHtml(item.patient_name)}</div>
                                    <div style="font-size: 12px; color: var(--gray);">${escapeHtml(item.patient_reg_no)}</div>
                                </button>
                            </td>
                            <td>${therapyNameHtml}</td>
                            <td>${formatDateDMYForDraftPdf(scheduleDate) || '—'}</td>
                            <td>${escapeHtml(item.patient_room_no || '—')}</td>
                        `;
                nurseTbody.appendChild(row);
            });
        }


        return;
    }

    // For other statuses (failed), use the original logic
    let tbodyId = `${status}-body`;
    const tbody = document.getElementById(tbodyId);
    if (!tbody) {
        console.error(`Table body not found: ${tbodyId}`);
        return;
    }

    tbody.innerHTML = '';

    if (data.length === 0) {
        let message = '';
        let colspan = 7;
        if (status === 'failed') {
            message = 'No failed therapies found. Failed therapies will appear here after scheduling attempts.';
            colspan = 7;
        } else {
            message = `No ${status} therapies found. Use date filter to view therapies for specific dates.`;
            colspan = 6;
        }

        tbody.innerHTML = `
                    <tr>
                        <td colspan="${colspan}" class="empty-state">
                            <div class="empty-state-icon">📋</div>
                            <div>${message}</div>
                        </td>
                    </tr>
                `;
        return;
    }

    data.forEach(item => {
        const row = document.createElement('tr');
        const therapistsHtml = item.therapists && item.therapists.length > 0
            ? `<div class="therapist-list">${item.therapists.map(t => {
                const rawName = t.name || t.code || t;
                const cleanedName = rawName.replace(/\(bathing\)/gi, '').replace(/^\*/, '').trim();
                const isBathing = t.is_bathing === true || rawName.startsWith('*') || /\(bathing\)/i.test(rawName);
                const isSenior = t.is_senior === true;
                let displayName = cleanedName;
                // Add (senior) prefix for Dhara & Pizichil senior therapists
                if (isSenior) {
                    displayName = `${cleanedName} (senior)`;
                }
                if (isBathing) {
                    displayName = `*${displayName}`;
                }
                let badgeClass = 'therapist-badge';
                if (isSenior) {
                    badgeClass += ' senior-therapist';
                }
                if (isBathing) {
                    badgeClass += ' bathing-therapist';
                }
                return `<span class="${badgeClass}">${escapeHtml(displayName)}</span>`;
            }).join('')}</div>`
            : '<span class="muted">Not assigned</span>';

        if (status === 'failed') {
            const failureReason = (item.failure_reason && String(item.failure_reason).trim()) ? escapeHtml(item.failure_reason) : '—';
            row.innerHTML = `
                        <td>
                            <div style="font-weight: 500;">${escapeHtml(item.patient_name)}</div>
                            <div style="font-size: 12px; color: var(--gray);">${escapeHtml(item.patient_reg_no)}</div>
                        </td>
                        <td>${escapeHtml(item.therapy_name)}</td>
                        <td>${format12Hour(item.timeslot) || '—'}${item.vamanam_timing ? `<br><span class="badge bg-danger text-white" style="font-size:11px; font-weight:600; padding:2px 6px; border-radius:4px;"><i class="fas fa-stopwatch me-1"></i>Start: ${escapeHtml(item.vamanam_timing)}</span>` : ''}</td>
                        <td>${item.patient_room_no || '—'}</td>
                        <td>
                            <span class="status-badge status-failed" title="${escapeHtml(item.failure_reason || '')}">${failureReason}</span>
                        </td>
                        <td>Try different time slot</td>
                        <td>
                            <button class="btn btn-outline btn-small reschedule-single" data-id="${item.id}">
                                Reschedule
                            </button>
                        </td>
                    `;
        } else if (status === 'allocated' || status === 'scheduled') {
            // Show booking date if available, otherwise show from_date
            const displayDate = item.date || item.from_date;
            row.innerHTML = `
                        <td>
                            <div style="font-weight: 500;">${escapeHtml(item.patient_name)}</div>
                            <div style="font-size: 12px; color: var(--gray);">${escapeHtml(item.patient_reg_no)}</div>
                        </td>
                        <td>${escapeHtml(item.therapy_name)}</td>
                        <td>${format12Hour(item.timeslot) || '—'}${item.vamanam_timing ? `<br><span class="badge bg-danger text-white" style="font-size:11px; font-weight:600; padding:2px 6px; border-radius:4px;"><i class="fas fa-stopwatch me-1"></i>Start: ${escapeHtml(item.vamanam_timing)}</span>` : ''}</td>
                        <td>${formatDateDMYForDraftPdf(displayDate)}</td>
                        <td>${item.room_no || '—'}</td>
                        <td>${item.patient_room_no || '—'}</td>
                        <td>${therapistsHtml}</td>
                        <td>${escapeHtml(item.allocated_by || 'System')}</td>
                    `;
        }

        tbody.appendChild(row);
    });
}

function draftSearchClick() {
    var input = document.getElementById('draft-search');
    var query = input ? input.value.trim().toLowerCase() : '';
    filterDraftTables(query);
}

function draftSearchClear() {
    var input = document.getElementById('draft-search');
    if (input) input.value = '';
    filterDraftTables('');
}

function filterDraftTables(query) {
    ['draft-therapist-body', 'draft-nurse-body'].forEach(tbodyId => {
        const tbody = document.getElementById(tbodyId);
        if (!tbody) return;
        const rows = tbody.querySelectorAll('tr.draft-row');
        let visibleCount = 0;
        rows.forEach(row => {
            const patient = row.getAttribute('data-patient') || '';
            const therapy = row.getAttribute('data-therapy') || '';
            const regno = row.getAttribute('data-regno') || '';
            const match = !query || patient.includes(query) || therapy.includes(query) || regno.includes(query);
            row.style.display = match ? '' : 'none';
            if (match) visibleCount++;
        });
        const countId = tbodyId === 'draft-therapist-body' ? 'draft-therapist-count' : 'draft-nurse-count';
        document.getElementById(countId).textContent = visibleCount;
    });
}

function updateStats(data) {
    const draftCount = data.filter(item => item.status === 'draft').length;
    const failedCount = data.filter(item => item.status === 'failed').length;
    const scheduledCount = data.filter(item => item.status === 'allocated' || item.status === 'scheduled').length;

    document.getElementById('draft-count').textContent = draftCount;
    document.getElementById('failed-count').textContent = failedCount;
    document.getElementById('allocated-count').textContent = scheduledCount;
}

let currentScheduleId = null;

function scheduleSingleDraft(id) {
    currentScheduleId = id;
    document.getElementById('scheduleDate').value = '';
    document.getElementById('scheduleModal').style.display = 'block';
}

function confirmSchedule() {
    const targetDate = document.getElementById('scheduleDate').value;

    if (!targetDate) {
        alert('Please select a date');
        return;
    }

    closeScheduleModal();

    showLoading('draft');

    fetch('/sheduling/scheduling/api/schedule-therapies/', {
        method: 'POST',
        headers: {
            'Content-Type': 'application/json',
        },
        body: JSON.stringify({
            date: targetDate,
            allocation_ids: currentScheduleId ? [currentScheduleId] : []
        })
    })
        .then(response => response.json())
        .then(data => {
            hideLoading('draft');
            if (data.success) {
                showAlert('success', data.message);
                // Reload the data
                const schedDateInput = document.getElementById('scheduled-date');
                if (schedDateInput && targetDate) {
                    schedDateInput.value = targetDate;
                }
                loadTherapyData('draft', targetDate);
                loadTherapyData('failed', targetDate);
                loadTherapyData('allocated', targetDate, getPatientSearchValue());
                broadcastSchedulingChange('schedule_single', { from_date: targetDate, to_date: targetDate });
            } else {
                showAlert('error', data.error || 'Scheduling failed');
            }
        })
        .catch(error => {
            hideLoading('draft');
            showAlert('error', 'Error scheduling therapy: ' + error.message);
        });
}

function clearDraftConflictPanel() {
    currentDraftConflictReport = null;
    const panel = document.getElementById('draft-conflict-panel');
    if (panel) {
        panel.style.display = 'none';
        panel.innerHTML = '';
        panel.className = 'draft-conflict-panel';
    }
    applyConflictFlagsToDraftTables(null);
}

function triggerCheckDraftConflicts() {
    const selectedDate = document.getElementById('draft-date')?.value || '';
    if (!selectedDate) {
        alert('Please select a date first using the date filter');
        return;
    }
    if (allocationInProgress) {
        return;
    }
    checkDraftConflicts(selectedDate, { showEmptyMessage: true });
}

function checkDraftConflicts(selectedDate, options = {}) {
    if (!selectedDate) {
        clearDraftConflictPanel();
        return Promise.resolve(null);
    }

    const checkBtn = document.getElementById('check-conflicts-btn');
    const originalBtnHtml = '<span>⚠️</span> Check Conflicts';
    if (checkBtn) {
        checkBtn.disabled = true;
        checkBtn.innerHTML = '<span>⏳</span> Checking...';
    }

    return fetch(`/sheduling/scheduling/api/draft-conflicts/?date=${encodeURIComponent(selectedDate)}`)
        .then(response => response.json())
        .then(data => {
            if (!data || !data.success) {
                if (options.showEmptyMessage) {
                    showAlert('error', (data && data.error) || 'Failed to check draft conflicts');
                }
                return null;
            }
            const activeDate = document.getElementById('draft-date')?.value || '';
            if (activeDate && activeDate !== selectedDate) {
                return data;
            }
            currentDraftConflictReport = data;
            renderDraftConflictPanel(data, options);
            applyConflictFlagsToDraftTables(data);
            const reviewModal = document.getElementById('draftConflictReviewModal');
            if (reviewModal && reviewModal.style.display === 'flex') {
                renderDraftConflictReviewModal(data);
            }
            return data;
        })
        .catch(err => {
            console.error('Error checking draft conflicts:', err);
            if (options.showEmptyMessage) {
                showAlert('error', 'Error checking draft conflicts: ' + (err && err.message ? err.message : 'Unknown error'));
            }
            return null;
        })
        .finally(() => {
            if (checkBtn) {
                checkBtn.disabled = !!allocationInProgress;
                checkBtn.innerHTML = originalBtnHtml;
            }
        });
}

function buildConflictItemHtml(c, fromReviewModal) {
    const categoryLabelMap = {
        duplicate_entry: 'Duplicate Entry',
        slot_conflict: 'Slot Conflict',
        room_conflict: 'Room Conflict',
    };
    const categoryLabel = categoryLabelMap[c.category] || 'Conflict';
    const actions = Array.isArray(c.actions) ? c.actions : [];
    const safeTherapy = escapeHtml(c.therapy_name || '').replace(/'/g, "\\'");
    const safePatient = escapeHtml(c.patient_name || '').replace(/'/g, "\\'");
    const modalFlag = fromReviewModal ? 'true' : 'false';

    const hasGroupedEntries = Array.isArray(c.entries) && c.entries.length > 0;
    let actionsHtml = '';
    let entriesHtml = '';

    if (hasGroupedEntries) {
        entriesHtml = `<div class="draft-dup-entries-list">` + c.entries.map((entry, idx) => {
            const isSched = entry.status === 'scheduled';
            const entryTherapyName = entry.therapy_name || c.therapy_name || '';
            const safeEntryTherapy = escapeHtml(entryTherapyName).replace(/'/g, "\\'");
            const statusPill = isSched
                ? '<span class="dup-entry-status sched">Already Scheduled</span>'
                : `<span class="dup-entry-status draft">Draft #${idx + 1}</span>`;
            const therapySpan = entryTherapyName
                ? `<span class="dup-entry-therapy"><strong>${escapeHtml(entryTherapyName)}</strong></span>`
                : '';
            const constraintSpan = (!isSched && entry.is_fixed_slot && entry.constraint_label)
                ? `<span class="dup-entry-constraint">${escapeHtml(entry.constraint_label)}</span>`
                : '';
            const dateSpan = (entry.from_date && entry.from_date !== '—')
                ? `<span class="dup-entry-dates">${escapeHtml(entry.from_date)} – ${escapeHtml(entry.to_date)}</span>`
                : '';
            let entryBtns = '';
            if (!isSched && entry.booking_id) {
                if (entry.can_change_slot) {
                    entryBtns += `<button type="button" class="btn-conflict-fix" onclick="openDraftChangeSlotModal(${entry.booking_id}, ${modalFlag})">Change Slot</button>`;
                }
                if (entry.can_remove) {
                    entryBtns += `<button type="button" class="btn-conflict-remove" onclick="cancelDraftBookingWithConfirm(${entry.booking_id}, '${safeEntryTherapy}', '${safePatient}', ${modalFlag})">Remove</button>`;
                }
            }
            return `
                <div class="draft-dup-entry-row">
                    <div class="draft-dup-entry-info">
                        ${statusPill}
                        ${therapySpan}
                        <span class="dup-entry-slot">Slot: <strong>${escapeHtml(entry.slot_display || '—')}</strong></span>
                        ${constraintSpan}
                        ${dateSpan}
                    </div>
                    <div class="draft-dup-entry-actions">${entryBtns}</div>
                </div>
            `;
        }).join('') + `</div>`;
    } else if (c.booking_id) {
        if (actions.includes('change_slot')) {
            actionsHtml += `<button type="button" class="btn-conflict-fix" onclick="openDraftChangeSlotModal(${c.booking_id}, ${modalFlag})">Change Slot</button>`;
        }
        if (actions.includes('remove_draft')) {
            const removeLabel = c.category === 'duplicate_entry' ? 'Remove Duplicate' : 'Remove Draft';
            actionsHtml += `<button type="button" class="btn-conflict-remove" onclick="cancelDraftBookingWithConfirm(${c.booking_id}, '${safeTherapy}', '${safePatient}', ${modalFlag})">${removeLabel}</button>`;
        }
    }

    const slotInfo = (!hasGroupedEntries && c.effective_slot_display && c.effective_slot_display !== '—')
        ? ` • Slot: ${escapeHtml(c.effective_slot_display)}`
        : '';
    const roomInfo = c.patient_room_no && c.patient_room_no !== '—'
        ? ` • Staying Room: ${escapeHtml(c.patient_room_no)}`
        : '';
    const headerTitlePart = (hasGroupedEntries && c.category !== 'duplicate_entry')
        ? escapeHtml(c.title || 'Slot Conflict')
        : escapeHtml(c.therapy_name);

    return `
        <div class="draft-conflict-item cat-${escapeHtml(c.category || 'slot_conflict')}">
            <div class="draft-conflict-item-main">
                <div class="draft-conflict-item-top">
                    <span class="conflict-type-badge cat-${escapeHtml(c.category || 'slot_conflict')}">${escapeHtml(categoryLabel)}</span>
                    <span class="draft-conflict-meta">${escapeHtml(c.patient_name)} (${escapeHtml(c.patient_reg_no)}) — ${headerTitlePart}${slotInfo}${roomInfo}</span>
                </div>
                <div class="draft-conflict-msg">${escapeHtml(c.message)}</div>
                ${entriesHtml}
                ${c.recommendation ? `<div class="draft-conflict-rec">Suggestion: ${escapeHtml(c.recommendation)}</div>` : ''}
            </div>
            ${actionsHtml ? `<div class="draft-conflict-item-actions">${actionsHtml}</div>` : ''}
        </div>
    `;
}

function buildConflictSummaryPillsHtml(summary) {
    if (!summary) return '';
    const pills = [];
    if (summary.duplicate_count > 0) {
        pills.push(`<span class="conflict-summary-pill pill-dup">${summary.duplicate_count} Duplicate${summary.duplicate_count > 1 ? 's' : ''}</span>`);
    }
    if (summary.slot_conflict_count > 0) {
        pills.push(`<span class="conflict-summary-pill pill-slot">${summary.slot_conflict_count} Slot Conflict${summary.slot_conflict_count > 1 ? 's' : ''}</span>`);
    }
    if (summary.room_conflict_count > 0) {
        pills.push(`<span class="conflict-summary-pill pill-room">${summary.room_conflict_count} Room Conflict${summary.room_conflict_count > 1 ? 's' : ''}</span>`);
    }
    return pills.join('');
}

function toggleDraftConflictDetails() {
    draftConflictDetailsExpanded = !draftConflictDetailsExpanded;
    if (currentDraftConflictReport) {
        renderDraftConflictPanel(currentDraftConflictReport);
    }
}

function renderDraftConflictPanel(report, options = {}) {
    const panel = document.getElementById('draft-conflict-panel');
    if (!panel) return;

    if (!report || !report.total_draft_count) {
        if (options.showEmptyMessage && report && report.date) {
            const formattedDate = formatDateDMYForDraftPdf(report.date);
            panel.className = 'draft-conflict-panel status-clear';
            panel.style.display = 'block';
            panel.innerHTML = `
                <div class="draft-conflict-clear-bar">
                    <div class="draft-conflict-clear-left">
                        <span class="draft-conflict-clear-icon">✓</span>
                        <div>
                            <strong>No Draft Therapies</strong> — There are no draft treatments for ${escapeHtml(formattedDate)} to check.
                        </div>
                    </div>
                    <button type="button" class="btn btn-outline btn-small" onclick="clearDraftConflictPanel()">Dismiss</button>
                </div>
            `;
            return;
        }
        panel.style.display = 'none';
        panel.innerHTML = '';
        return;
    }

    const formattedDate = formatDateDMYForDraftPdf(report.date);
    if (!report.has_conflicts) {
        panel.className = 'draft-conflict-panel status-clear';
        panel.style.display = 'block';
        panel.innerHTML = `
            <div class="draft-conflict-clear-bar">
                <div class="draft-conflict-clear-left">
                    <span class="draft-conflict-clear-icon">✓</span>
                    <div>
                        <strong>Pre-Schedule Check Passed</strong> — No slot conflicts, room conflicts, or duplicate entries detected for ${escapeHtml(formattedDate)} (${report.total_draft_count} draft treatment${report.total_draft_count > 1 ? 's' : ''}).
                    </div>
                </div>
                <button type="button" class="btn btn-outline btn-small" onclick="checkDraftConflicts('${escapeHtml(report.date)}')">Re-check</button>
            </div>
        `;
        return;
    }

    const hasError = (report.conflicts || []).some(c => c.severity === 'error');
    panel.className = 'draft-conflict-panel ' + (hasError ? 'status-danger' : 'status-warning');
    panel.style.display = 'block';

    const summary = report.summary || {};
    const pillsHtml = buildConflictSummaryPillsHtml(summary);
    const itemsHtml = (report.conflicts || []).map(c => buildConflictItemHtml(c, false)).join('');
    const toggleText = draftConflictDetailsExpanded ? 'Hide Details' : `Show Details (${summary.total_issues || 0})`;

    panel.innerHTML = `
        <div class="draft-conflict-header">
            <div class="draft-conflict-title-wrap">
                <span class="draft-conflict-icon">!</span>
                <div>
                    <h4 class="draft-conflict-title">Pre-Schedule Conflicts &amp; Duplicate Entries Detected (${escapeHtml(formattedDate)})</h4>
                    <div class="draft-conflict-subtitle">
                        Found ${summary.total_issues || 0} issue(s) across ${summary.affected_booking_count || 0} draft treatment(s). Review and resolve before running Final Schedule.
                    </div>
                </div>
            </div>
            <div style="display: flex; align-items: center; gap: 10px; flex-wrap: wrap;">
                <div class="draft-conflict-pills">${pillsHtml}</div>
                <div class="draft-conflict-header-actions">
                    <button type="button" class="btn btn-outline btn-small" onclick="checkDraftConflicts('${escapeHtml(report.date)}')">Re-check</button>
                    <button type="button" class="btn btn-outline btn-small" onclick="toggleDraftConflictDetails()">${toggleText}</button>
                </div>
            </div>
        </div>
        ${draftConflictDetailsExpanded ? `<div class="draft-conflict-body">${itemsHtml}</div>` : ''}
    `;
}

function applyConflictFlagsToDraftTables(report) {
    const flags = (report && report.booking_flags) ? report.booking_flags : {};
    ['draft-therapist-body', 'draft-nurse-body'].forEach(tbodyId => {
        const tbody = document.getElementById(tbodyId);
        if (!tbody) return;
        tbody.querySelectorAll('tr.draft-row').forEach(row => {
            const bid = row.getAttribute('data-booking-id');
            const badgeBox = row.querySelector('.draft-row-conflict-badges');
            const info = bid ? flags[String(bid)] : null;
            if (info && info.categories && info.categories.length > 0) {
                row.classList.add('draft-row-conflict');
                row.title = (info.messages || []).join('\n');
                if (badgeBox) {
                    const labelMap = {
                        duplicate_entry: 'Duplicate',
                        slot_conflict: 'Slot Conflict',
                        room_conflict: 'Room Conflict',
                    };
                    badgeBox.innerHTML = info.categories.map(cat =>
                        `<span class="draft-row-badge badge-${escapeHtml(cat)}">${escapeHtml(labelMap[cat] || cat)}</span>`
                    ).join('');
                }
            } else {
                row.classList.remove('draft-row-conflict');
                row.removeAttribute('title');
                if (badgeBox) {
                    badgeBox.innerHTML = '';
                }
            }
        });
    });
}

function openDraftConflictReviewModal(report) {
    const modal = document.getElementById('draftConflictReviewModal');
    if (!modal) return;
    renderDraftConflictReviewModal(report);
    modal.style.display = 'flex';
}

function closeDraftConflictReviewModal() {
    const modal = document.getElementById('draftConflictReviewModal');
    if (modal) modal.style.display = 'none';
}

function renderDraftConflictReviewModal(report) {
    const subtitleEl = document.getElementById('draftConflictModalSubtitle');
    const summaryEl = document.getElementById('draftConflictModalSummary');
    const listEl = document.getElementById('draftConflictModalList');
    const proceedBtn = document.getElementById('draftConflictProceedAnywayBtn');
    const confirmBtn = document.getElementById('draftConflictConfirmScheduleBtn');
    if (!summaryEl || !listEl) return;

    const formattedDate = report && report.date ? formatDateDMYForDraftPdf(report.date) : '';
    if (!report || !report.has_conflicts) {
        if (subtitleEl) {
            subtitleEl.textContent = `All conflicts and duplicate entries for ${formattedDate} have been resolved.`;
        }
        summaryEl.innerHTML = `
            <div class="draft-conflict-panel status-clear" style="margin-bottom: 0;">
                <div class="draft-conflict-clear-bar">
                    <div class="draft-conflict-clear-left">
                        <span class="draft-conflict-clear-icon">✓</span>
                        <div><strong>Ready to Schedule</strong> — No remaining slot conflicts, room conflicts, or duplicate entries.</div>
                    </div>
                </div>
            </div>
        `;
        listEl.innerHTML = '';
        if (proceedBtn) proceedBtn.style.display = 'none';
        if (confirmBtn) confirmBtn.style.display = 'inline-flex';
        return;
    }

    const summary = report.summary || {};
    if (subtitleEl) {
        subtitleEl.textContent = `Found ${summary.total_issues || 0} issue(s) for ${formattedDate}. Please review and correct them before running Final Schedule.`;
    }
    summaryEl.innerHTML = `<div class="draft-conflict-pills">${buildConflictSummaryPillsHtml(summary)}</div>`;
    listEl.innerHTML = (report.conflicts || []).map(c => buildConflictItemHtml(c, true)).join('');
    if (proceedBtn) proceedBtn.style.display = 'inline-flex';
    if (confirmBtn) confirmBtn.style.display = 'none';
}

function openDraftChangeSlotModal(bookingId, fromReviewModal) {
    const modal = document.getElementById('draftChangeSlotModal');
    const bannerEl = document.getElementById('draftChangeSlotPatientBanner');
    const loadingEl = document.getElementById('draftChangeSlotLoading');
    const listEl = document.getElementById('draftChangeSlotList');
    const dateLabelEl = document.getElementById('draftChangeSlotDateLabel');
    if (!modal) return;

    pendingChangeSlotBookingId = bookingId;
    pendingChangeSlotSelectedId = null;
    pendingChangeSlotIsReviewContext = !!fromReviewModal;

    const singleRadio = document.querySelector('input[name="draft_slot_apply_to"][value="single_date"]');
    if (singleRadio) singleRadio.checked = true;

    if (bannerEl) bannerEl.innerHTML = '';
    if (listEl) listEl.innerHTML = '';
    if (loadingEl) loadingEl.style.display = 'block';
    modal.style.display = 'flex';

    fetch(`/sheduling/scheduling/api/draft-slots/?booking_id=${encodeURIComponent(bookingId)}`)
        .then(r => r.json())
        .then(data => {
            if (loadingEl) loadingEl.style.display = 'none';
            if (!data || !data.success) {
                showAlert('error', (data && data.error) || 'Could not load slot options');
                closeDraftChangeSlotModal();
                return;
            }
            if (bannerEl) {
                bannerEl.innerHTML = `
                    <div style="font-weight: 700; color: #0f172a; font-size: 15px;">${escapeHtml(data.patient_name)} (${escapeHtml(data.patient_reg_no)})</div>
                    <div style="font-size: 13.5px; color: #475569; margin-top: 3px;">
                        Therapy: <strong>${escapeHtml(data.therapy_name)}</strong> • Current Slot: <strong>${escapeHtml(data.current_slot_display)}</strong>
                    </div>
                `;
            }
            if (dateLabelEl) {
                dateLabelEl.textContent = formatDateDMYForDraftPdf(data.date);
            }
            if (listEl) {
                const slots = data.slots || [];
                if (!slots.length) {
                    listEl.innerHTML = '<div style="padding: 16px; text-align: center; color: #64748b;">No active slots configured.</div>';
                    return;
                }
                listEl.innerHTML = slots.map(s => {
                    const disabled = !s.allowed || s.is_current || s.patient_busy || s.hard_conflict;
                    let tagClass = 'avail';
                    let tagText = s.status_label || 'Available';
                    if (s.is_current) {
                        tagClass = 'warn';
                        tagText = 'Current Slot';
                    } else if (!s.allowed || s.patient_busy || s.hard_conflict) {
                        tagClass = 'busy';
                    } else if (!s.room_available) {
                        tagClass = 'warn';
                    }
                    return `
                        <label class="slot-option-row ${disabled ? 'disabled' : ''}" data-slot-id="${s.slot_id}">
                            <div style="display: flex; align-items: center; gap: 10px;">
                                <input type="radio" name="draft_new_slot_choice" value="${s.slot_id}" ${disabled ? 'disabled' : ''} onchange="selectDraftSlotChoice(${s.slot_id})">
                                <span style="font-weight: 600; color: #0f172a; font-size: 14px;">${escapeHtml(s.display)}</span>
                            </div>
                            <span class="slot-status-tag ${tagClass}">${escapeHtml(tagText)}</span>
                        </label>
                    `;
                }).join('');
            }
        })
        .catch(err => {
            if (loadingEl) loadingEl.style.display = 'none';
            showAlert('error', 'Error loading slots: ' + err.message);
            closeDraftChangeSlotModal();
        });
}

function selectDraftSlotChoice(slotId) {
    pendingChangeSlotSelectedId = slotId;
    document.querySelectorAll('#draftChangeSlotList .slot-option-row').forEach(el => {
        el.classList.toggle('selected', Number(el.dataset.slotId) === Number(slotId));
    });
}

function closeDraftChangeSlotModal() {
    const modal = document.getElementById('draftChangeSlotModal');
    if (modal) modal.style.display = 'none';
    pendingChangeSlotBookingId = null;
    pendingChangeSlotSelectedId = null;
}

function submitDraftSlotChange() {
    if (!pendingChangeSlotBookingId) return;
    if (!pendingChangeSlotSelectedId) {
        alert('Please select a new time slot.');
        return;
    }
    const applyToEl = document.querySelector('input[name="draft_slot_apply_to"]:checked');
    const applyTo = applyToEl ? applyToEl.value : 'single_date';
    const saveBtn = document.getElementById('saveDraftSlotChangeBtn');
    if (saveBtn) {
        saveBtn.disabled = true;
        saveBtn.textContent = 'Saving...';
    }

    fetch('/sheduling/scheduling/api/draft-update-slot/', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
            booking_id: pendingChangeSlotBookingId,
            timeslot_id: pendingChangeSlotSelectedId,
            apply_to: applyTo,
        }),
    })
        .then(r => r.json().then(d => ({ ok: r.ok, data: d })))
        .then(({ ok, data }) => {
            if (!ok || !data.success) {
                throw new Error((data && data.error) || 'Failed to update slot');
            }
            closeDraftChangeSlotModal();
            const draftDate = document.getElementById('draft-date')?.value || '';
            if (draftDate) {
                loadTherapyData('draft', draftDate);
                if (currentDraftConflictReport && currentDraftConflictReport.date === draftDate) {
                    checkDraftConflicts(draftDate);
                }
            }
            broadcastSchedulingChange('draft_update_slot', { from_date: draftDate, to_date: draftDate });
        })
        .catch(err => {
            showAlert('error', err.message || 'Error updating slot');
        })
        .finally(() => {
            if (saveBtn) {
                saveBtn.disabled = false;
                saveBtn.textContent = 'Save New Slot';
            }
        });
}

function cancelDraftBookingWithConfirm(bookingId, therapyName, patientName, fromReviewModal) {
    const draftDate = document.getElementById('draft-date')?.value || '';
    const dateTxt = draftDate ? formatDateDMYForDraftPdf(draftDate) : 'selected date';
    const ok = confirm(`Remove draft therapy "${therapyName}" for ${patientName} on ${dateTxt}?`);
    if (!ok) return;

    fetch('/sheduling/scheduling/api/draft-cancel-booking/', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
            booking_id: bookingId,
            scope: 'single_date',
            reason: 'Removed during Draft Schedule review',
        }),
    })
        .then(r => r.json().then(d => ({ ok: r.ok, data: d })))
        .then(({ ok: resOk, data }) => {
            if (!resOk || !data.success) {
                throw new Error((data && data.error) || 'Failed to remove draft booking');
            }
            if (draftDate) {
                loadTherapyData('draft', draftDate);
                if (currentDraftConflictReport && currentDraftConflictReport.date === draftDate) {
                    checkDraftConflicts(draftDate);
                }
            }
            broadcastSchedulingChange('draft_cancel_booking', { from_date: draftDate, to_date: draftDate });
        })
        .catch(err => {
            showAlert('error', err.message || 'Error removing draft booking');
        });
}

function triggerFinalSchedule() {
    const selectedDate = document.getElementById('draft-date').value;

    if (!selectedDate) {
        alert('Please select a date first using the date filter');
        return;
    }
    if (isPastDate(selectedDate)) {
        alert('You cannot make schedule for past days.');
        return;
    }
    if (allocationInProgress) {
        return;
    }

    confirmAndRunFinalSchedule(selectedDate);
}

function confirmAndRunFinalSchedule(selectedDate) {
    if (!confirm(`Are you sure you want to run Final Schedule for ${selectedDate}? This will update emergency leave data and allocate all draft therapies for this date.`)) {
        return;
    }
    executeFinalSchedule(selectedDate);
}

function proceedFinalScheduleDespiteConflicts() {
    const selectedDate = document.getElementById('draft-date')?.value;
    if (!selectedDate) return;
    const issueCount = (currentDraftConflictReport && currentDraftConflictReport.summary && currentDraftConflictReport.summary.total_issues) || 0;
    if (!confirm(`There are still ${issueCount} unresolved scheduling conflict(s) or duplicate entry(ies) for ${selectedDate}. Conflicting entries may fail during scheduling. Do you still want to proceed?`)) {
        return;
    }
    closeDraftConflictReviewModal();
    executeFinalSchedule(selectedDate);
}

function confirmFinalScheduleAfterReview() {
    const selectedDate = document.getElementById('draft-date')?.value;
    if (!selectedDate) return;
    closeDraftConflictReviewModal();
    executeFinalSchedule(selectedDate);
}

function executeFinalSchedule(selectedDate) {
    setAllocationInProgress(true, `Final Schedule is running for ${selectedDate}. Please do not refresh or close this page.`);
    showLoading('draft');

    fetch('/sheduling/scheduling/api/final-schedule/', {
        method: 'POST',
        headers: {
            'Content-Type': 'application/json',
        },
        body: JSON.stringify({
            date: selectedDate
        })
    })
        .then(response => {
            hideLoading('draft');
            if (!response.ok) {
                return response.json().then(data => {
                    const isPastError = response.status === 400 && data && data.error && (data.error.toLowerCase().indexOf('past') !== -1);
                    const errMsg = isPastError ? 'You cannot make schedule for past days.' : (data && data.error ? data.error : `Server error: ${response.status}`);
                    throw new Error(errMsg);
                }).catch(function (parseErr) {
                    if (response.status === 400) {
                        throw new Error('You cannot make schedule for past days.');
                    }
                    throw new Error(parseErr.message || `Server error: ${response.status}`);
                });
            }
            return response.json();
        })
        .then(data => {
            if (data && data.already_run) {
                finalScheduleAlreadyRun = true;
            }

            if (data.success) {
                const statsSource = (data.stats && (data.stats.allocation || data.stats)) || {};
                const total = statsSource.total_processed ?? statsSource.total ?? 0;
                const successful = statsSource.successful ?? 0;
                const failed = statsSource.failed ?? Math.max(total - successful, 0);

                let message = data.message;
                if (!message) {
                    message = `Final Schedule completed for ${selectedDate}.`;
                    if (total) {
                        message += ` Processed ${total} therapies: ${successful} successful, ${failed} failed.`;
                    }
                }

                showAlert('success', message);
                const schedDateInput = document.getElementById('scheduled-date');
                if (schedDateInput && selectedDate) {
                    schedDateInput.value = selectedDate;
                }
                const failedDateInput = document.getElementById('failed-date');
                if (failedDateInput && selectedDate) {
                    failedDateInput.value = selectedDate;
                }
                loadTherapyData('draft', selectedDate);
                clearDraftConflictPanel();
                loadTherapyData('failed', selectedDate);
                loadTherapyData('allocated', selectedDate, getPatientSearchValue());
                broadcastSchedulingChange('final_schedule', { from_date: selectedDate, to_date: selectedDate });
            } else {
                if (data && data.already_run) {
                    showAlert('warning', data.error || 'Final Schedule has already been run for this date.');
                } else {
                    showAlert('error', (data && data.error) || 'Final Schedule failed');
                }
            }
        })
        .catch(error => {
            const msg = (error && error.message && (error.message.indexOf('past') !== -1 || error.message.indexOf('400') !== -1))
                ? 'You cannot make schedule for past days.'
                : ('Error running Final Schedule: ' + (error && error.message ? error.message : 'Unknown error'));
            showAlert('error', msg);
        })
        .finally(() => {
            hideLoading('draft');
            setAllocationInProgress(false);
        });
}

function scheduleAllDrafts() {
    currentScheduleId = null; // null means schedule all
    document.getElementById('scheduleDate').value = '';
    document.getElementById('scheduleModalMessage').textContent = 'Select the date when you want to schedule all draft therapies.';
    document.getElementById('scheduleModal').style.display = 'block';
}

let currentSingleRescheduleId = null;
let currentRegisteredSlotId = null;
let currentGradeSwapOptions = null;
let currentGradeSwapSubMode = null; // 'direct_available_grades' | 'senior_swap'
let currentSingleReschedulePatientName = '';
let currentSingleRescheduleTherapyName = '';

function _escapeGradeSwapHtml(str) {
    return String(str == null ? '' : str)
        .replace(/&/g, '&amp;')
        .replace(/</g, '&lt;')
        .replace(/>/g, '&gt;')
        .replace(/"/g, '&quot;')
        .replace(/'/g, '&#39;');
}

function _formatTherapistOptionLabel(t) {
    const parts = [`${t.name} (${t.code})`, t.grade || 'General', `${t.daily_sessions || 0}/6 sessions`];
    if (t.is_helping) parts.push('Helping');
    if (t.is_bathing_therapist) parts.push('Bathing');
    return parts.join(' • ');
}

function _getSelectedGradeSwapSlot() {
    if (!currentGradeSwapOptions || !Array.isArray(currentGradeSwapOptions.slots)) return null;
    const dd = document.getElementById('gradeSwapSlotDropdown');
    if (!dd || !dd.value) return null;
    const sid = parseInt(dd.value, 10);
    return currentGradeSwapOptions.slots.find(s => s.slot_id === sid) || null;
}

function _getGroupedDonorsForSlot(slotObj) {
    if (!slotObj) return [];
    if (Array.isArray(slotObj.grouped_donor_treatments)) {
        return slotObj.grouped_donor_treatments;
    }
    // Fallback if older flat payload is ever encountered
    const byId = {};
    (slotObj.swap_options || []).forEach(sw => {
        if (!byId[sw.donor_booking_id]) {
            byId[sw.donor_booking_id] = {
                donor_booking_id: sw.donor_booking_id,
                donor_allocation_id: sw.donor_allocation_id,
                donor_patient_name: sw.donor_patient_name,
                donor_patient_reg_no: sw.donor_patient_reg_no,
                donor_therapy_name: sw.donor_therapy_name,
                donor_slot_id: sw.donor_slot_id,
                donor_slot_time: sw.donor_slot_time,
                donor_room_no: sw.donor_room_no,
                donor_senior_count: sw.donor_senior_count,
                swap_type: sw.swap_type,
                donor_current_therapists: sw.donor_current_therapists,
                pullable_seniors: [],
            };
        }
        byId[sw.donor_booking_id].pullable_seniors.push({
            senior: sw.donor_senior,
            eligible_lower_replacements: sw.eligible_lower_replacements,
        });
    });
    return Object.values(byId);
}

function _getSelectedGroupedDonor(slotObj) {
    const donors = _getGroupedDonorsForSlot(slotObj);
    const dd = document.getElementById('gradeSwapDonorBookingSelect');
    if (!dd || dd.value === '') return null;
    const idx = parseInt(dd.value, 10);
    if (isNaN(idx) || idx < 0 || idx >= donors.length) return null;
    return donors[idx];
}

function _getSelectedPullableSenior(donorObj) {
    if (!donorObj || !Array.isArray(donorObj.pullable_seniors)) return null;
    const dd = document.getElementById('gradeSwapPullSeniorSelect');
    if (!dd || dd.value === '') return null;
    const idx = parseInt(dd.value, 10);
    if (isNaN(idx) || idx < 0 || idx >= donorObj.pullable_seniors.length) return null;
    return donorObj.pullable_seniors[idx];
}

function _renderGradeBreakdownBox(slotObj) {
    const box = document.getElementById('gradeSwapBreakdownBox');
    if (!box) return;
    if (!slotObj || !currentGradeSwapOptions) {
        box.style.display = 'none';
        return;
    }

    const req = currentGradeSwapOptions.required_grades || {
        super_senior: 0,
        senior: 0,
        junior: 0,
        trainee: 0,
        total: currentGradeSwapOptions.req_total || 1,
    };
    const av = slotObj.available_grades || {
        super_senior: 0,
        senior: 0,
        junior: 0,
        trainee: 0,
        other: 0,
        total: (slotObj.direct_available_therapists || []).length,
        primary_seniors: 0,
        helping_seniors: 0,
        primary_lower: 0,
        helping_lower: 0,
    };

    const reqParts = [];
    if (req.super_senior > 0) reqParts.push(`<span class="grade-chip senior-ok">Super Senior: ${req.super_senior}</span>`);
    if (req.senior > 0) reqParts.push(`<span class="grade-chip senior-ok">Senior: ${req.senior}</span>`);
    if (req.junior > 0) reqParts.push(`<span class="grade-chip">Junior: ${req.junior}</span>`);
    if (req.trainee > 0) reqParts.push(`<span class="grade-chip">Trainee: ${req.trainee}</span>`);
    if (reqParts.length === 0) reqParts.push(`<span class="grade-chip">Any Grade: ${req.total}</span>`);

    const totalAvailSeniors = (av.super_senior || 0) + (av.senior || 0);
    const srChipClass = totalAvailSeniors > 0 ? 'senior-ok' : 'senior-zero';
    const availParts = [
        `<span class="grade-chip ${srChipClass}">Super Senior: ${av.super_senior || 0}</span>`,
        `<span class="grade-chip ${srChipClass}">Senior: ${av.senior || 0}</span>`,
        `<span class="grade-chip ${(av.junior || 0) > 0 ? 'lower-ok' : ''}">Junior: ${av.junior || 0}</span>`,
        `<span class="grade-chip ${(av.trainee || 0) > 0 ? 'lower-ok' : ''}">Trainee: ${av.trainee || 0}</span>`,
    ];
    if (av.other > 0) {
        availParts.push(`<span class="grade-chip">Other: ${av.other}</span>`);
    }
    const helpingTotal = (av.helping_seniors || 0) + (av.helping_lower || 0);
    if (helpingTotal > 0) {
        availParts.push(`<span class="grade-chip helping-note">Includes ${helpingTotal} Helping (${av.helping_seniors || 0} Sr, ${av.helping_lower || 0} Lower)</span>`);
    }

    const totalLower = (av.junior || 0) + (av.trainee || 0) + (av.other || 0);
    const ruleHint = totalAvailSeniors === 0
        ? `0 Seniors free in ${_escapeGradeSwapHtml(slotObj.slot_time)} (${totalLower} lower-grade free) — swap 1 Senior from a multi-Senior treatment.`
        : `Reschedule rule: Min. 1 Senior/Super Senior + ${Math.max(0, (req.total || 1) - 1)} remaining therapist(s) of any available grade.`;

    box.innerHTML = `
        <div class="grade-breakdown-row">
            <span class="grade-breakdown-label">Required (${req.total}):</span>
            ${reqParts.join('')}
        </div>
        <div class="grade-breakdown-row">
            <span class="grade-breakdown-label">Available (${av.total}):</span>
            ${availParts.join('')}
        </div>
        <div style="font-size: 11.8px; color: ${totalAvailSeniors === 0 ? '#b45309' : '#475569'}; font-weight: 600;">
            ${ruleHint}
        </div>
    `;
    box.style.display = 'flex';
}

function _renderAdditionalTherapistChecklist(containerId, labelId, slotObj, excludedCodesSet, preselectedCodes, maxCheckCount) {
    const listEl = document.getElementById(containerId);
    const labelEl = document.getElementById(labelId);
    if (!listEl) return;

    const reqTotal = (currentGradeSwapOptions && currentGradeSwapOptions.req_total) || 1;
    const needed = Math.max(0, reqTotal - 1);
    const needsBath = Boolean(currentGradeSwapOptions && currentGradeSwapOptions.needs_bath);

    const candidates = (slotObj && Array.isArray(slotObj.direct_available_therapists))
        ? slotObj.direct_available_therapists.filter(t => !excludedCodesSet.has(t.code))
        : [];

    // Pick smart default checked set of size `needed`
    let chosenSet = new Set();
    if (Array.isArray(preselectedCodes) && preselectedCodes.length > 0) {
        for (const c of preselectedCodes) {
            if (!excludedCodesSet.has(c) && candidates.some(t => t.code === c) && chosenSet.size < needed) {
                chosenSet.add(c);
            }
        }
    }
    if (chosenSet.size < needed) {
        // Prefer bathing-capable first when therapy needs bathing
        const ordered = [...candidates].sort((a, b) => {
            if (needsBath && a.is_bathing_therapist !== b.is_bathing_therapist) {
                return a.is_bathing_therapist ? -1 : 1;
            }
            return 0;
        });
        for (const t of ordered) {
            if (chosenSet.size >= needed) break;
            chosenSet.add(t.code);
        }
    }

    if (candidates.length === 0) {
        listEl.innerHTML = '<div style="color:#b91c1c;font-size:12.5px;padding:4px;">No eligible additional therapists available in this slot.</div>';
    } else {
        listEl.innerHTML = candidates.map(t => {
            const checked = chosenSet.has(t.code);
            const badges = [];
            badges.push(`<span style="color:#334155;">${_escapeGradeSwapHtml(t.grade || 'General')}</span>`);
            badges.push(`<span style="color:#64748b;">${t.daily_sessions || 0}/6</span>`);
            if (t.is_helping) badges.push('<span style="color:#b45309;font-weight:700;">Helping</span>');
            if (t.is_bathing_therapist) badges.push('<span style="color:#0369a1;font-weight:600;">Bathing</span>');
            return `
                <label class="grade-swap-check-item ${checked ? 'checked' : ''}" onclick="event.stopPropagation();">
                    <input type="checkbox" class="grade-swap-add-cb" value="${_escapeGradeSwapHtml(t.code)}" ${checked ? 'checked' : ''} onchange="onGradeSwapAdditionalCheckChange('${containerId}', '${labelId}', ${maxCheckCount}, this)">
                    <div>
                        <div style="font-weight:700;color:#0f172a;">${_escapeGradeSwapHtml(t.name)} <span style="font-weight:500;color:#64748b;">(${_escapeGradeSwapHtml(t.code)})</span></div>
                        <div style="font-size:11.5px;margin-top:2px;">${badges.join(' • ')}</div>
                    </div>
                </label>
            `;
        }).join('');
    }

    _updateAdditionalChecklistLabel(containerId, labelId, needed);
}

function _updateAdditionalChecklistLabel(containerId, labelId, needed) {
    const listEl = document.getElementById(containerId);
    const labelEl = document.getElementById(labelId);
    if (!listEl || !labelEl) return;
    const checkedCount = listEl.querySelectorAll('input.grade-swap-add-cb:checked').length;
    const prefix = containerId === 'gradeDirectAdditionalList'
        ? `2. Select ${needed} Additional Therapist(s) (Any Available Grade)`
        : `4. Pick ${needed} Remaining Therapist(s) for Failed Treatment (Any Available Grade)`;
    labelEl.textContent = `${prefix} — Selected ${checkedCount}/${needed}`;
}

function onGradeSwapAdditionalCheckChange(containerId, labelId, needed, checkboxEl) {
    const listEl = document.getElementById(containerId);
    if (!listEl) return;
    const checked = listEl.querySelectorAll('input.grade-swap-add-cb:checked');
    if (checkboxEl && checkboxEl.checked && checked.length > needed) {
        checkboxEl.checked = false;
        showAlert('error', `You can only select ${needed} additional therapist(s) for this treatment.`);
        return;
    }
    listEl.querySelectorAll('.grade-swap-check-item').forEach(lbl => {
        const cb = lbl.querySelector('input.grade-swap-add-cb');
        if (cb && cb.checked) lbl.classList.add('checked');
        else lbl.classList.remove('checked');
    });
    _updateAdditionalChecklistLabel(containerId, labelId, needed);
    updateGradeSwapSummaryBox();
}

function populateGradeSwapOptionsUI(gradeSwapOpts) {
    currentGradeSwapOptions = gradeSwapOpts || null;
    currentGradeSwapSubMode = null;

    const container = document.getElementById('optionGradeSwapContainer');
    const radio = document.getElementById('choice_grade_swap');
    const controls = document.getElementById('gradeSwapControls');
    const noMsg = document.getElementById('noGradeSwapOptionsMsg');
    const diagBanner = document.getElementById('gradeSwapSlotDiagnosticBanner');
    const slotDd = document.getElementById('gradeSwapSlotDropdown');
    const reasonInput = document.getElementById('gradeSwapReasonInput');

    if (!container || !radio) return;
    if (reasonInput) reasonInput.value = '';
    if (diagBanner) {
        diagBanner.style.display = 'none';
        diagBanner.innerHTML = '';
    }

    if (!gradeSwapOpts || !gradeSwapOpts.applicable) {
        container.style.display = 'none';
        radio.disabled = true;
        radio.checked = false;
        return;
    }

    container.style.display = 'block';
    const slots = Array.isArray(gradeSwapOpts.slots) ? gradeSwapOpts.slots : [];
    const diagnostics = Array.isArray(gradeSwapOpts.slot_diagnostics) ? gradeSwapOpts.slot_diagnostics : [];

    if (!gradeSwapOpts.has_any_option || slots.length === 0) {
        radio.disabled = true;
        radio.checked = false;
        if (controls) controls.style.display = 'none';
        if (noMsg) noMsg.style.display = 'block';
        if (diagBanner && diagnostics.length > 0) {
            const lines = diagnostics.slice(0, 5).map(d => {
                const tag = d.is_registered_slot ? ' (Registered Slot)' : '';
                return `<div>• <strong>${_escapeGradeSwapHtml(d.slot_time)}${tag}:</strong> ${_escapeGradeSwapHtml(d.reason)}</div>`;
            }).join('');
            diagBanner.innerHTML = `<div style="font-weight:700;margin-bottom:3px;">Why slots are unavailable:</div>${lines}`;
            diagBanner.style.display = 'block';
        }
        return;
    }

    radio.disabled = false;
    if (noMsg) noMsg.style.display = 'none';
    if (controls) controls.style.display = 'flex';

    // If the registered slot itself failed (e.g. no room / not enough lower-grade therapists), tell the user clearly
    const regDiag = diagnostics.find(d => d.is_registered_slot);
    if (diagBanner && regDiag) {
        diagBanner.innerHTML = `<strong>Registered Slot (${_escapeGradeSwapHtml(regDiag.slot_time)}) Unavailable:</strong> ${_escapeGradeSwapHtml(regDiag.reason)}`;
        diagBanner.style.display = 'block';
    }

    if (slotDd) {
        slotDd.innerHTML = '';
        slots.forEach(s => {
            const opt = document.createElement('option');
            opt.value = s.slot_id;
            opt.textContent = s.display || s.slot_time;
            slotDd.appendChild(opt);
        });
    }

    onGradeSwapSlotChange();
}

function onGradeSwapSlotChange() {
    const slotObj = _getSelectedGradeSwapSlot();
    const toggleWrap = document.getElementById('gradeSwapModeToggle');
    const directCountEl = document.getElementById('btnGradeDirectCount');
    const swapCountEl = document.getElementById('btnGradeSwapCount');

    if (!slotObj) return;

    _renderGradeBreakdownBox(slotObj);

    const canDirect = Boolean(slotObj.can_direct_reschedule);
    const canSwap = Boolean(slotObj.can_swap_reschedule);
    const donors = _getGroupedDonorsForSlot(slotObj);

    // Always keep BOTH tabs visible with live counts so staff can inspect either mode & diagnostics
    if (toggleWrap) toggleWrap.style.display = 'flex';
    if (directCountEl) directCountEl.textContent = String((slotObj.direct_seniors || []).length);
    if (swapCountEl) swapCountEl.textContent = String(donors.length);

    if (canDirect) {
        setGradeSwapSubMode('direct_available_grades');
    } else if (canSwap) {
        setGradeSwapSubMode('senior_swap');
    } else {
        setGradeSwapSubMode('senior_swap');
    }
}

function setGradeSwapSubMode(subMode) {
    const slotObj = _getSelectedGradeSwapSlot();
    if (!slotObj) return;

    currentGradeSwapSubMode = subMode;
    const directPanel = document.getElementById('gradeDirectPanel');
    const swapPanel = document.getElementById('gradeSwapPanel');
    const btnDirect = document.getElementById('btnGradeDirectMode');
    const btnSwap = document.getElementById('btnGradeSwapMode');

    if (btnDirect) btnDirect.classList.toggle('active', subMode === 'direct_available_grades');
    if (btnSwap) btnSwap.classList.toggle('active', subMode === 'senior_swap');

    const reqTotal = (currentGradeSwapOptions && currentGradeSwapOptions.req_total) || 1;
    const neededAdditional = Math.max(0, reqTotal - 1);

    if (subMode === 'direct_available_grades') {
        if (directPanel) directPanel.style.display = 'flex';
        if (swapPanel) swapPanel.style.display = 'none';

        const unavailMsg = document.getElementById('gradeDirectUnavailableMsg');
        const fieldsWrap = document.getElementById('gradeDirectFieldsWrap');
        const canDirect = Boolean(slotObj.can_direct_reschedule);

        if (!canDirect) {
            if (unavailMsg) {
                unavailMsg.textContent = slotObj.direct_unavailable_reason || 'No free Senior / Super Senior therapist available in this slot. Switch to the Senior Swap tab.';
                unavailMsg.style.display = 'block';
            }
            if (fieldsWrap) fieldsWrap.style.display = 'none';
            updateGradeSwapSummaryBox();
            return;
        }

        if (unavailMsg) unavailMsg.style.display = 'none';
        if (fieldsWrap) fieldsWrap.style.display = 'flex';

        const seniorDd = document.getElementById('gradeDirectSeniorSelect');
        if (seniorDd) {
            seniorDd.innerHTML = '';
            (slotObj.direct_seniors || []).forEach(s => {
                const opt = document.createElement('option');
                opt.value = s.code;
                opt.textContent = _formatTherapistOptionLabel(s);
                seniorDd.appendChild(opt);
            });
            if (Array.isArray(slotObj.suggested_direct_codes) && slotObj.suggested_direct_codes.length > 0) {
                const firstCode = slotObj.suggested_direct_codes[0];
                if ((slotObj.direct_seniors || []).some(s => s.code === firstCode)) {
                    seniorDd.value = firstCode;
                }
            }
        }
        const addField = document.getElementById('gradeDirectAdditionalField');
        if (addField) addField.style.display = neededAdditional > 0 ? 'block' : 'none';
        onGradeDirectSeniorChange();
    } else {
        if (directPanel) directPanel.style.display = 'none';
        if (swapPanel) swapPanel.style.display = 'flex';

        const unavailMsg = document.getElementById('gradeSwapUnavailableMsg');
        const fieldsWrap = document.getElementById('gradeSwapFieldsWrap');
        const donors = _getGroupedDonorsForSlot(slotObj);

        if (!slotObj.can_swap_reschedule || donors.length === 0) {
            if (unavailMsg) {
                unavailMsg.textContent = slotObj.swap_unavailable_reason || 'No eligible scheduled multi-Senior treatment is available to swap in this slot.';
                unavailMsg.style.display = 'block';
            }
            if (fieldsWrap) fieldsWrap.style.display = 'none';
            updateGradeSwapSummaryBox();
            return;
        }

        if (unavailMsg) unavailMsg.style.display = 'none';
        if (fieldsWrap) fieldsWrap.style.display = 'flex';

        const donorBookingDd = document.getElementById('gradeSwapDonorBookingSelect');
        if (donorBookingDd) {
            donorBookingDd.innerHTML = '';
            donors.forEach((d, idx) => {
                const opt = document.createElement('option');
                opt.value = String(idx);
                const swapTag = d.swap_type === 'same_slot' ? 'Same Slot' : 'Daily Cap Relief (6/6)';
                const roomLabel = d.donor_room_no && d.donor_room_no !== '—' ? `, Room ${d.donor_room_no}` : '';
                opt.textContent = `${d.donor_patient_name} — ${d.donor_therapy_name} (${d.donor_slot_time}${roomLabel}) • ${d.donor_senior_count} Seniors [${swapTag}]`;
                donorBookingDd.appendChild(opt);
            });
        }
        const addField = document.getElementById('gradeSwapAdditionalField');
        if (addField) addField.style.display = neededAdditional > 0 ? 'block' : 'none';
        onGradeSwapDonorBookingChange();
    }
}

function onGradeDirectSeniorChange() {
    const slotObj = _getSelectedGradeSwapSlot();
    if (!slotObj || !slotObj.can_direct_reschedule) return;
    const reqTotal = (currentGradeSwapOptions && currentGradeSwapOptions.req_total) || 1;
    const neededAdditional = Math.max(0, reqTotal - 1);
    const seniorDd = document.getElementById('gradeDirectSeniorSelect');
    const selectedSenior = seniorDd ? seniorDd.value : '';

    if (neededAdditional > 0) {
        const excluded = new Set(selectedSenior ? [selectedSenior] : []);
        _renderAdditionalTherapistChecklist(
            'gradeDirectAdditionalList',
            'gradeDirectAdditionalLabel',
            slotObj,
            excluded,
            slotObj.suggested_direct_codes || [],
            neededAdditional
        );
    }
    updateGradeSwapSummaryBox();
}

function onGradeSwapDonorBookingChange() {
    const slotObj = _getSelectedGradeSwapSlot();
    const donorObj = _getSelectedGroupedDonor(slotObj);
    const pullSeniorDd = document.getElementById('gradeSwapPullSeniorSelect');
    const detailsBox = document.getElementById('gradeSwapDonorDetails');
    const replDd = document.getElementById('gradeSwapReplacementSelect');

    if (!slotObj || !donorObj) {
        if (detailsBox) detailsBox.style.display = 'none';
        if (pullSeniorDd) pullSeniorDd.innerHTML = '';
        if (replDd) replDd.innerHTML = '';
        updateGradeSwapSummaryBox();
        return;
    }

    if (pullSeniorDd) {
        pullSeniorDd.innerHTML = '';
        (donorObj.pullable_seniors || []).forEach((ps, idx) => {
            const opt = document.createElement('option');
            opt.value = String(idx);
            const s = ps.senior;
            const bathTag = s.is_bathing ? ' • ★ Currently Bathing' : '';
            opt.textContent = `${s.name} (${s.code}) — ${s.grade} • ${s.daily_sessions || 0}/6 sessions${bathTag}`;
            pullSeniorDd.appendChild(opt);
        });
    }

    onGradeSwapPullSeniorChange();
}

function onGradeSwapPullSeniorChange() {
    const slotObj = _getSelectedGradeSwapSlot();
    const donorObj = _getSelectedGroupedDonor(slotObj);
    const pullEntry = _getSelectedPullableSenior(donorObj);
    const detailsBox = document.getElementById('gradeSwapDonorDetails');
    const replDd = document.getElementById('gradeSwapReplacementSelect');

    if (!slotObj || !donorObj || !pullEntry) {
        if (detailsBox) detailsBox.style.display = 'none';
        if (replDd) replDd.innerHTML = '';
        updateGradeSwapSummaryBox();
        return;
    }

    if (detailsBox) {
        const pillsHtml = (donorObj.donor_current_therapists || []).map(t => {
            const isPulled = t.code === pullEntry.senior.code;
            const cls = isPulled ? 'pulled' : (t.is_senior ? 'senior' : '');
            const bathTag = t.is_bathing ? ' ★ Bathing' : '';
            const pulledTag = isPulled ? ' (Pulling)' : '';
            return `<span class="grade-swap-pill ${cls}">${_escapeGradeSwapHtml(t.name)} — ${_escapeGradeSwapHtml(t.grade)}${bathTag}${pulledTag}</span>`;
        }).join('');
        detailsBox.innerHTML = `
            <div><strong>Donor Treatment:</strong> ${_escapeGradeSwapHtml(donorObj.donor_patient_name)} (${_escapeGradeSwapHtml(donorObj.donor_patient_reg_no)}) — ${_escapeGradeSwapHtml(donorObj.donor_therapy_name)} | Slot: ${_escapeGradeSwapHtml(donorObj.donor_slot_time)} | Room: ${_escapeGradeSwapHtml(donorObj.donor_room_no)}</div>
            <div style="margin-top:4px;font-size:12px;">Currently assigned (${donorObj.donor_senior_count} Senior(s) — keeps &ge; 1 Senior after swap):</div>
            <div class="grade-swap-pills">${pillsHtml}</div>
        `;
        detailsBox.style.display = 'block';
    }

    if (replDd) {
        replDd.innerHTML = '';
        (pullEntry.eligible_lower_replacements || []).forEach(r => {
            const opt = document.createElement('option');
            opt.value = r.code;
            opt.textContent = _formatTherapistOptionLabel(r);
            replDd.appendChild(opt);
        });
    }

    onGradeSwapReplacementChange();
}

function onGradeSwapReplacementChange() {
    const slotObj = _getSelectedGradeSwapSlot();
    const donorObj = _getSelectedGroupedDonor(slotObj);
    const pullEntry = _getSelectedPullableSenior(donorObj);
    if (!slotObj || !donorObj || !pullEntry) return;

    const reqTotal = (currentGradeSwapOptions && currentGradeSwapOptions.req_total) || 1;
    const neededAdditional = Math.max(0, reqTotal - 1);
    const replDd = document.getElementById('gradeSwapReplacementSelect');
    const selectedReplCode = replDd ? replDd.value : '';

    if (neededAdditional > 0) {
        const excluded = new Set([pullEntry.senior.code]);
        if (selectedReplCode) {
            if (donorObj.swap_type === 'same_slot') {
                excluded.add(selectedReplCode);
            } else {
                const replObj = (pullEntry.eligible_lower_replacements || []).find(r => r.code === selectedReplCode);
                if (replObj && ((replObj.daily_sessions || 0) + 2 > 6)) {
                    excluded.add(selectedReplCode);
                }
            }
        }
        _renderAdditionalTherapistChecklist(
            'gradeSwapAdditionalList',
            'gradeSwapAdditionalLabel',
            slotObj,
            excluded,
            [],
            neededAdditional
        );
    }
    updateGradeSwapSummaryBox();
}

function updateGradeSwapSummaryBox() {
    const summaryBox = document.getElementById('gradeSwapSummaryBox');
    if (!summaryBox) return;

    const slotObj = _getSelectedGradeSwapSlot();
    if (!slotObj || !currentGradeSwapSubMode) {
        summaryBox.style.display = 'none';
        return;
    }

    const roomPart = (currentGradeSwapOptions && currentGradeSwapOptions.needs_room && slotObj.room_no && slotObj.room_no !== '—')
        ? `, Room ${slotObj.room_no}`
        : '';

    const therapistNameByCode = (code) => {
        const found = (slotObj.direct_available_therapists || []).find(t => t.code === code);
        return found ? `${found.name} (${found.grade})` : code;
    };

    if (currentGradeSwapSubMode === 'direct_available_grades') {
        if (!slotObj.can_direct_reschedule) {
            summaryBox.style.display = 'none';
            return;
        }
        const seniorDd = document.getElementById('gradeDirectSeniorSelect');
        const seniorCode = seniorDd ? seniorDd.value : '';
        const addCodes = Array.from(document.querySelectorAll('#gradeDirectAdditionalList input.grade-swap-add-cb:checked')).map(cb => cb.value);
        const teamLabels = [therapistNameByCode(seniorCode), ...addCodes.map(therapistNameByCode)].filter(Boolean);
        summaryBox.innerHTML = `
            <div><strong>Action Summary (Direct Available Grades):</strong></div>
            <div>• Schedule <strong>${_escapeGradeSwapHtml(currentSingleRescheduleTherapyName)}</strong> at <strong>${_escapeGradeSwapHtml(slotObj.slot_time)}${_escapeGradeSwapHtml(roomPart)}</strong></div>
            <div>• Assigned Team: ${_escapeGradeSwapHtml(teamLabels.join(' + '))}</div>
        `;
        summaryBox.style.display = 'block';
    } else if (currentGradeSwapSubMode === 'senior_swap') {
        if (!slotObj.can_swap_reschedule) {
            summaryBox.style.display = 'none';
            return;
        }
        const donorObj = _getSelectedGroupedDonor(slotObj);
        const pullEntry = _getSelectedPullableSenior(donorObj);
        const replDd = document.getElementById('gradeSwapReplacementSelect');
        const replCode = replDd ? replDd.value : '';
        if (!donorObj || !pullEntry) {
            summaryBox.style.display = 'none';
            return;
        }
        const replObj = (pullEntry.eligible_lower_replacements || []).find(r => r.code === replCode);
        const replLabel = replObj ? `${replObj.name} (${replObj.grade})` : replCode;
        const pulledLabel = `${pullEntry.senior.name} (${pullEntry.senior.grade})`;
        const addCodes = Array.from(document.querySelectorAll('#gradeSwapAdditionalList input.grade-swap-add-cb:checked')).map(cb => cb.value);
        const targetTeamLabels = [pulledLabel, ...addCodes.map(therapistNameByCode)].filter(Boolean);

        summaryBox.innerHTML = `
            <div><strong>Action Summary (Atomic Senior Swap + Reschedule):</strong></div>
            <div>1. Donor (${_escapeGradeSwapHtml(donorObj.donor_patient_name)} — ${_escapeGradeSwapHtml(donorObj.donor_therapy_name)}, ${_escapeGradeSwapHtml(donorObj.donor_slot_time)}): Replace <strong>${_escapeGradeSwapHtml(pulledLabel)}</strong> &rarr; <strong>${_escapeGradeSwapHtml(replLabel)}</strong></div>
            <div>2. Failed Therapy (${_escapeGradeSwapHtml(currentSingleRescheduleTherapyName)} at <strong>${_escapeGradeSwapHtml(slotObj.slot_time)}${_escapeGradeSwapHtml(roomPart)}</strong>): Assign <strong>${_escapeGradeSwapHtml(targetTeamLabels.join(' + '))}</strong></div>
        `;
        summaryBox.style.display = 'block';
    }
}

function rescheduleSingleFailed(id) {
    // Get the selected date from the date filter
    const targetDate = document.getElementById('failed-date').value;

    if (!targetDate) {
        alert('Please select a date using the date filter first');
        return;
    }

    if (!id || isNaN(id)) {
        console.error('Invalid allocation ID:', id);
        alert('Error: Invalid therapy ID. Please refresh the page and try again.');
        return;
    }

    currentSingleRescheduleId = id;
    openSingleRescheduleModal(id, targetDate);
}

function openSingleRescheduleModal(id, targetDate) {
    const modal = document.getElementById('singleRescheduleModal');
    const loading = document.getElementById('singleRescheduleLoading');
    const content = document.getElementById('singleRescheduleContent');
    
    if (!modal) return;

    modal.style.display = 'flex';
    loading.style.display = 'block';
    content.style.display = 'none';

    fetch('/sheduling/scheduling/api/reschedule-options/', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ allocation_id: id, date: targetDate })
    })
    .then(response => {
        if (!response.ok) throw new Error(`Server error: ${response.status}`);
        return response.json();
    })
    .then(data => {
        loading.style.display = 'none';
        content.style.display = 'block';

        if (!data.success) {
            showAlert('error', data.error || 'Failed to fetch reschedule options');
            closeSingleRescheduleModal();
            return;
        }

        currentRegisteredSlotId = data.registered_slot_id || null;
        currentSingleReschedulePatientName = data.patient_name || 'Patient';
        currentSingleRescheduleTherapyName = data.therapy_name || 'Therapy';

        // Set patient & therapy details
        document.getElementById('singleReschedulePatient').textContent = data.patient_name || 'Patient';
        document.getElementById('singleRescheduleTherapy').textContent = `${data.therapy_name || 'Therapy'}${data.vamanam_timing ? ` (Start: ${data.vamanam_timing})` : ''} | Registered Slot: ${data.registered_slot_time || '—'}`;
        document.getElementById('singleRescheduleReason').textContent = `Reason: ${data.failure_reason || '—'}`;
        document.getElementById('registeredSlotLabel').textContent = data.registered_slot_time || 'Registered Slot';

        const helpingContainer = document.getElementById('optionHelpingTherapistContainer');
        const choiceHelping = document.getElementById('choice_helping');
        const choiceAvailableSlot = document.getElementById('choice_available_slot');
        const choiceGradeSwap = document.getElementById('choice_grade_swap');
        const dropdown = document.getElementById('availableSlotsDropdown');
        const noSlotsMsg = document.getElementById('noAvailableSlotsMsg');

        // Reset dropdown
        dropdown.innerHTML = '<option value="">-- Select Time Slot --</option>';

        const hasAvailableSlots = Boolean(data.available_slots && data.available_slots.length > 0);
        if (hasAvailableSlots) {
            data.available_slots.forEach(slot => {
                const opt = document.createElement('option');
                opt.value = slot.slot_id;
                opt.textContent = slot.display || slot.slot_time;
                opt.dataset.usesHelping = slot.uses_helping_therapist ? '1' : '0';
                dropdown.appendChild(opt);
            });
            noSlotsMsg.style.display = 'none';
            dropdown.disabled = false;
        } else {
            noSlotsMsg.style.display = 'block';
            dropdown.disabled = true;
        }

        // Populate Option C (Available Grades with 1 Mandatory Senior / Senior Swap)
        populateGradeSwapOptionsUI(data.grade_swap_options);
        const hasGradeSwapOption = Boolean(data.grade_swap_options && data.grade_swap_options.applicable && data.grade_swap_options.has_any_option);

        // Show/hide and enable/disable Option 1 (Helping Therapist) based on shortage & availability
        const helpingMsg = document.getElementById('helpingNotAvailableMsg');
        const availableHelpingListEl = document.getElementById('availableHelpingList');
        const availHelpingList = Array.isArray(data.available_helping_therapists) ? data.available_helping_therapists : [];
        const canUseHelping = data.is_shortage_failure && data.can_use_helping_in_registered_slot;

        if (availableHelpingListEl) {
            if (availHelpingList.length > 0 && canUseHelping) {
                const badgesHtml = availHelpingList.map(h => {
                    const bathTag = h.is_bathing ? ' • Bathing' : '';
                    const recTag = h.selected_by_engine ? ' (Recommended)' : '';
                    const escName = escapeHtml(h.name || h.code || 'Helping Therapist');
                    const escCode = escapeHtml(h.code || '');
                    return `<span style="display:inline-flex;align-items:center;gap:4px;background:#fff;border:1px solid #86efac;border-radius:4px;padding:2px 7px;margin:2px 4px 2px 0;font-weight:600;color:#14532d;">${escName} (${escCode})${bathTag}${recTag}</span>`;
                }).join('');
                availableHelpingListEl.innerHTML = `<div style="font-weight:600;margin-bottom:4px;">Available Helping Therapists (${availHelpingList.length}):</div><div>${badgesHtml}</div>`;
                availableHelpingListEl.style.display = 'block';
            } else {
                availableHelpingListEl.innerHTML = '';
                availableHelpingListEl.style.display = 'none';
            }
        }

        if (choiceGradeSwap) choiceGradeSwap.checked = false;

        if (data.is_shortage_failure) {
            helpingContainer.style.display = 'block';
            if (canUseHelping) {
                choiceHelping.disabled = false;
                choiceHelping.checked = true;
                choiceAvailableSlot.checked = false;
                if (helpingMsg) helpingMsg.style.display = 'none';
            } else {
                choiceHelping.disabled = true;
                choiceHelping.checked = false;
                if (hasAvailableSlots) {
                    choiceAvailableSlot.checked = true;
                } else if (hasGradeSwapOption && choiceGradeSwap) {
                    choiceAvailableSlot.checked = false;
                    choiceGradeSwap.checked = true;
                } else {
                    choiceAvailableSlot.checked = true;
                }
                if (helpingMsg) {
                    helpingMsg.style.display = 'inline-block';
                    helpingMsg.textContent = data.helping_unavailable_reason || 'Helping therapist not available in registered slot';
                }
            }
        } else {
            helpingContainer.style.display = 'none';
            choiceHelping.disabled = true;
            choiceHelping.checked = false;
            if (hasAvailableSlots) {
                choiceAvailableSlot.checked = true;
            } else if (hasGradeSwapOption && choiceGradeSwap) {
                choiceAvailableSlot.checked = false;
                choiceGradeSwap.checked = true;
            } else {
                choiceAvailableSlot.checked = true;
            }
            if (helpingMsg) helpingMsg.style.display = 'none';
        }

        syncRescheduleCardStyles();
    })
    .catch(error => {
        loading.style.display = 'none';
        console.error('Error fetching reschedule options:', error);
        showAlert('error', 'Error loading reschedule options: ' + error.message);
        closeSingleRescheduleModal();
    });
}

function syncRescheduleCardStyles() {
    const helpingContainer = document.getElementById('optionHelpingTherapistContainer');
    const slotContainer = document.getElementById('optionAvailableSlotContainer');
    const gradeSwapContainer = document.getElementById('optionGradeSwapContainer');
    const choiceHelping = document.getElementById('choice_helping');
    const choiceSlot = document.getElementById('choice_available_slot');
    const choiceGradeSwap = document.getElementById('choice_grade_swap');

    if (helpingContainer) {
        if (choiceHelping && choiceHelping.disabled) {
            helpingContainer.classList.add('disabled');
            helpingContainer.classList.remove('selected');
        } else if (choiceHelping && choiceHelping.checked) {
            helpingContainer.classList.add('selected');
            helpingContainer.classList.remove('disabled');
        } else {
            helpingContainer.classList.remove('selected', 'disabled');
        }
    }

    if (slotContainer) {
        if (choiceSlot && choiceSlot.checked) {
            slotContainer.classList.add('selected');
        } else {
            slotContainer.classList.remove('selected');
        }
    }

    if (gradeSwapContainer) {
        if (choiceGradeSwap && choiceGradeSwap.disabled) {
            gradeSwapContainer.classList.add('disabled');
            gradeSwapContainer.classList.remove('selected');
        } else if (choiceGradeSwap && choiceGradeSwap.checked) {
            gradeSwapContainer.classList.add('selected');
            gradeSwapContainer.classList.remove('disabled');
        } else {
            gradeSwapContainer.classList.remove('selected', 'disabled');
        }
    }
}

function selectRescheduleChoice(choice, quiet) {
    const choiceHelping = document.getElementById('choice_helping');
    const choiceSlot = document.getElementById('choice_available_slot');
    const choiceGradeSwap = document.getElementById('choice_grade_swap');
    const dropdown = document.getElementById('availableSlotsDropdown');

    if (choice === 'helping') {
        if (choiceHelping && !choiceHelping.disabled) {
            choiceHelping.checked = true;
            if (choiceSlot) choiceSlot.checked = false;
            if (choiceGradeSwap) choiceGradeSwap.checked = false;
            syncRescheduleCardStyles();
        }
    } else if (choice === 'slot') {
        if (choiceSlot) {
            choiceSlot.checked = true;
            if (choiceHelping) choiceHelping.checked = false;
            if (choiceGradeSwap) choiceGradeSwap.checked = false;
            syncRescheduleCardStyles();
            if (!quiet && dropdown && !dropdown.disabled) {
                dropdown.focus();
            }
        }
    } else if (choice === 'grade_swap') {
        if (choiceGradeSwap && !choiceGradeSwap.disabled) {
            choiceGradeSwap.checked = true;
            if (choiceHelping) choiceHelping.checked = false;
            if (choiceSlot) choiceSlot.checked = false;
            syncRescheduleCardStyles();
        }
    }
}

function onAvailableSlotDropdownChange(e) {
    if (e && e.stopPropagation) e.stopPropagation();
    const choiceSlot = document.getElementById('choice_available_slot');
    const choiceHelping = document.getElementById('choice_helping');
    const choiceGradeSwap = document.getElementById('choice_grade_swap');
    if (choiceSlot) {
        choiceSlot.checked = true;
        if (choiceHelping) choiceHelping.checked = false;
        if (choiceGradeSwap) choiceGradeSwap.checked = false;
        syncRescheduleCardStyles();
    }
}

function closeSingleRescheduleModal() {
    const modal = document.getElementById('singleRescheduleModal');
    if (modal) modal.style.display = 'none';
    currentSingleRescheduleId = null;
    currentRegisteredSlotId = null;
    currentGradeSwapOptions = null;
    currentGradeSwapSubMode = null;
}

function submitSingleReschedule() {
    if (!currentSingleRescheduleId) return;

    const targetDate = document.getElementById('failed-date').value;
    const choiceHelping = document.getElementById('choice_helping');
    const choiceSlot = document.getElementById('choice_available_slot');
    const choiceGradeSwap = document.getElementById('choice_grade_swap');
    const dropdown = document.getElementById('availableSlotsDropdown');

    let requestData = {
        allocation_id: currentSingleRescheduleId,
        date: targetDate
    };

    const helpingContainer = document.getElementById('optionHelpingTherapistContainer');
    const isHelpingVisible = helpingContainer && helpingContainer.style.display !== 'none';
    const gradeSwapContainer = document.getElementById('optionGradeSwapContainer');
    const isGradeSwapVisible = gradeSwapContainer && gradeSwapContainer.style.display !== 'none';

    if (choiceHelping && choiceHelping.checked && !choiceHelping.disabled && isHelpingVisible) {
        requestData.use_registered_slot = true;
        requestData.allow_helping_fallback = true;
        if (currentRegisteredSlotId) {
            requestData.registered_slot_id = currentRegisteredSlotId;
        }
    } else if (choiceSlot && choiceSlot.checked) {
        const selectedSlotId = dropdown.value;
        if (!selectedSlotId) {
            alert('Please select an available time slot from the dropdown.');
            return;
        }
        const selectedOpt = dropdown.options[dropdown.selectedIndex];
        const usesHelping = Boolean(selectedOpt && selectedOpt.dataset && selectedOpt.dataset.usesHelping === '1');
        requestData.target_slot_id = parseInt(selectedSlotId, 10);
        requestData.use_registered_slot = false;
        requestData.allow_helping_fallback = usesHelping;
    } else if (choiceGradeSwap && choiceGradeSwap.checked && !choiceGradeSwap.disabled && isGradeSwapVisible) {
        const slotObj = _getSelectedGradeSwapSlot();
        if (!slotObj) {
            alert('Please select a target time slot.');
            return;
        }
        const reqTotal = (currentGradeSwapOptions && currentGradeSwapOptions.req_total) || 1;
        const neededAdditional = Math.max(0, reqTotal - 1);
        const reasonInput = document.getElementById('gradeSwapReasonInput');
        const userNote = reasonInput ? reasonInput.value.trim() : '';

        requestData.target_slot_id = slotObj.slot_id;
        requestData.reschedule_mode = currentGradeSwapSubMode;
        requestData.reason = userNote;

        if (currentGradeSwapSubMode === 'direct_available_grades') {
            if (!slotObj.can_direct_reschedule) {
                alert(slotObj.direct_unavailable_reason || 'No free Senior therapist is available in this slot. Please switch to the Senior Swap tab.');
                return;
            }
            const seniorDd = document.getElementById('gradeDirectSeniorSelect');
            const selectedSeniorCode = seniorDd ? seniorDd.value : '';
            if (!selectedSeniorCode) {
                alert('Please select a mandatory Senior / Super Senior therapist.');
                return;
            }
            const addCodes = Array.from(
                document.querySelectorAll('#gradeDirectAdditionalList input.grade-swap-add-cb:checked')
            ).map(cb => cb.value);
            if (neededAdditional > 0 && addCodes.length !== neededAdditional) {
                alert(`Please select exactly ${neededAdditional} additional therapist(s) (total required: ${reqTotal}).`);
                return;
            }
            requestData.selected_senior_code = selectedSeniorCode;
            requestData.selected_additional_codes = addCodes;
        } else if (currentGradeSwapSubMode === 'senior_swap') {
            if (!slotObj.can_swap_reschedule) {
                alert(slotObj.swap_unavailable_reason || 'No multi-Senior donor treatment is available to swap in this slot. Please switch to the Free Senior tab or pick another slot.');
                return;
            }
            const donorObj = _getSelectedGroupedDonor(slotObj);
            const pullEntry = _getSelectedPullableSenior(donorObj);
            const replDd = document.getElementById('gradeSwapReplacementSelect');
            const replCode = replDd ? replDd.value : '';
            if (!donorObj || !pullEntry || !replCode) {
                alert('Please select a scheduled multi-Senior donor treatment, a Senior therapist to pull, and an available lower-grade replacement therapist.');
                return;
            }
            const addCodes = Array.from(
                document.querySelectorAll('#gradeSwapAdditionalList input.grade-swap-add-cb:checked')
            ).map(cb => cb.value);
            if (neededAdditional > 0 && addCodes.length !== neededAdditional) {
                alert(`Please select exactly ${neededAdditional} remaining therapist(s) for the failed treatment (total required: ${reqTotal}).`);
                return;
            }
            requestData.donor_booking_id = donorObj.donor_booking_id;
            requestData.donor_senior_code = pullEntry.senior.code;
            requestData.donor_replacement_code = replCode;
            requestData.selected_additional_codes = addCodes;
        } else {
            alert('Please select a valid Available Grades / Senior Swap option.');
            return;
        }
    } else {
        alert('Please select a reschedule option.');
        return;
    }

    closeSingleRescheduleModal();
    showLoading('failed');

    fetch('/sheduling/scheduling/api/reschedule-therapy/', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(requestData)
    })
    .then(response => {
        if (!response.ok) {
            return response.json().then(err => {
                throw new Error(err.error || `Server error: ${response.status}`);
            });
        }
        return response.json();
    })
    .then(data => {
        hideLoading('failed');
        if (data.success) {
            let message = data.message || 'Therapy successfully rescheduled';
            if (data.tasks && data.tasks.length > 0) {
                message += ` (${data.tasks.length} booking(s) created)`;
            }
            showAlert('success', message);
            const schedDateInput = document.getElementById('scheduled-date');
            if (schedDateInput && targetDate) {
                schedDateInput.value = targetDate;
            }
            loadTherapyData('failed', targetDate);
            loadTherapyData('draft', targetDate);
            loadTherapyData('allocated', targetDate, getPatientSearchValue());
        } else {
            showAlert('error', data.error || 'Rescheduling failed');
            loadTherapyData('failed', targetDate);
        }
    })
    .catch(error => {
        hideLoading('failed');
        console.error('Error rescheduling therapy:', error);
        showAlert('error', 'Error rescheduling therapy: ' + (error.message || error));
        if (targetDate) {
            loadTherapyData('failed', targetDate);
        }
    });
}

function showLoading(tab) {
    const loading = document.getElementById(`${tab}-loading`);
    if (loading) {
        loading.classList.add('show');
    }
}

function hideLoading(tab) {
    const loading = document.getElementById(`${tab}-loading`);
    if (loading) {
        loading.classList.remove('show');
    }
}

function showAlert(type, message) {
    // Always show as a popup dialog so the user clearly sees the result
    try {
        window.alert(message);
    } catch (e) {
        // Fallback to inline banner if alert is blocked or unavailable
        document.querySelectorAll('.alert').forEach(alert => alert.remove());

        const alert = document.createElement('div');
        alert.className = `alert alert-${type}`;
        alert.textContent = message;

        const dashboard = document.querySelector('.dashboard');
        if (dashboard) {
            dashboard.insertBefore(alert, dashboard.firstChild);
        }

        setTimeout(() => {
            alert.remove();
        }, 5000);
    }
}

function escapeHtml(text) {
    const div = document.createElement('div');
    div.textContent = text;
    return div.innerHTML;
}

// Modal functions
function closeScheduleModal() {
    document.getElementById('scheduleModal').style.display = 'none';
    currentScheduleId = null;
}

function closeRescheduleModal() {
    document.getElementById('rescheduleModal').style.display = 'none';
    currentRescheduleId = null;
}

function checkFinalScheduleStatus(selectedDate) {
    fetch(`/sheduling/scheduling/api/final-schedule/status/?date=${encodeURIComponent(selectedDate)}`)
        .then(response => response.json())
        .then(data => {
            finalScheduleAlreadyRun = !!data.already_run;
            updateScheduleButtonsState();
        })
        .catch(error => {
            console.error('Error checking Final Schedule status:', error);
            finalScheduleAlreadyRun = false;
            updateScheduleButtonsState();
        });
}

function resetFinalScheduleButton() {
    const finalScheduleBtn = document.getElementById('final-schedule-btn');
    finalScheduleBtn.disabled = false;
    finalScheduleBtn.innerHTML = '<span>🎯</span> Final Schedule';
    finalScheduleBtn.classList.remove('btn-secondary');
    finalScheduleBtn.classList.add('btn-primary');
}

// Close modals when clicking outside
window.onclick = function (event) {
    const scheduleModal = document.getElementById('scheduleModal');
    const rescheduleModal = document.getElementById('rescheduleModal');
    const singleRescheduleModal = document.getElementById('singleRescheduleModal');
    const draftConflictReviewModal = document.getElementById('draftConflictReviewModal');
    const draftChangeSlotModal = document.getElementById('draftChangeSlotModal');

    if (event.target === scheduleModal) {
        closeScheduleModal();
    }
    if (event.target === rescheduleModal) {
        closeRescheduleModal();
    }
    if (event.target === singleRescheduleModal) {
        closeSingleRescheduleModal();
    }
    if (event.target === draftConflictReviewModal) {
        closeDraftConflictReviewModal();
    }
    if (event.target === draftChangeSlotModal) {
        closeDraftChangeSlotModal();
    }
}

// Export Therapy Schedule to Excel
function exportTherapyScheduleToExcel() {
    const selectedDate = document.getElementById('scheduled-date').value;
    const patientFilter = getPatientSearchValue();

    if (!selectedDate) {
        alert('Please select a date first using the date filter');
        return;
    }

    // Show loading
    const exportBtn = document.getElementById('export-therapy-excel');
    const originalText = exportBtn.innerHTML;
    exportBtn.disabled = true;
    exportBtn.innerHTML = '<span>⏳</span> Exporting...';

    // Fetch scheduled therapies data
    const patientQuery = patientFilter ? `&patient_name=${encodeURIComponent(patientFilter)}` : '';
    fetch(`/sheduling/scheduling/api/therapy-data/?status=allocated&date=${selectedDate}${patientQuery}`)
        .then(response => response.json())
        .then(data => {
            exportBtn.disabled = false;
            exportBtn.innerHTML = originalText;

            if (data.success && data.data.length > 0) {
                generateTherapyExcel(data.data, selectedDate, patientFilter);
            } else {
                alert('No scheduled therapies found for the selected date.');
            }
        })
        .catch(error => {
            exportBtn.disabled = false;
            exportBtn.innerHTML = originalText;
            alert('Error exporting to Excel: ' + error.message);
        });
}

function generateTherapyExcel(therapyData, date, patientFilter) {
    // Separate therapist and nurse treatments
    const therapistData = [];
    const nurseData = [];

    therapyData.forEach(item => {
        const hasNurses = item.nurses && item.nurses.length > 0;
        const hasTherapists = item.therapists && item.therapists.length > 0;
        const nurseFlag = typeof item.is_nurse_treatment !== 'undefined'
            ? (item.is_nurse_treatment === true || item.is_nurse_treatment === 'true')
            : false;
        const isNurseTreatment = nurseFlag || (hasNurses && !hasTherapists);

        if (isNurseTreatment) {
            nurseData.push(item);
        } else {
            therapistData.push(item);
        }
    });

    // Helper function to format time in 12-hour format
    function format12Hour(time24) {
        if (!time24) return '—';
        const parts = String(time24).split(':');
        if (parts.length !== 2) return time24;
        let hours = parseInt(parts[0], 10);
        const minutes = parts[1];
        const period = hours >= 12 ? 'PM' : 'AM';
        hours = hours % 12;
        hours = hours ? hours : 12;
        return `${hours}:${minutes} ${period}`;
    }

    // Prepare therapist schedule data
    const therapistRows = therapistData.map(item => {
        const hasNurses = item.nurses && item.nurses.length > 0;
        const hasTherapists = item.therapists && item.therapists.length > 0;
        const nurseFlag = typeof item.is_nurse_treatment !== 'undefined'
            ? (item.is_nurse_treatment === true || item.is_nurse_treatment === 'true')
            : false;
        const isNurseTreatment = nurseFlag || (hasNurses && !hasTherapists);
        let slotDisplay = (isNurseTreatment && (!item.timeslot || item.timeslot === '00:00'))
            ? '—'
            : format12Hour(item.timeslot);
        if (item.vamanam_timing) {
            slotDisplay += ` (Start: ${item.vamanam_timing})`;
        }
        const therapists = item.therapists && item.therapists.length > 0
            ? item.therapists.map(t => {
                const rawName = t.name || t.code || t;
                const cleanedName = rawName.replace(/\(bathing\)/gi, '').replace(/^\*/, '').trim();
                const isBathing = t.is_bathing === true || rawName.startsWith('*') || /\(bathing\)/i.test(rawName);
                const isSenior = t.is_senior === true;
                let displayName = cleanedName;
                // Add (senior) prefix for Dhara & Pizichil senior therapists
                if (isSenior) {
                    displayName = `${cleanedName} (senior)`;
                }
                if (isBathing) {
                    displayName = `*${displayName}`;
                }
                return displayName;
            }).join(', ')
            : 'Not assigned';

        return {
            'Patient Name': item.patient_name || '—',
            'Patient Reg No': item.patient_reg_no || '—',
            'Therapy': item.therapy_name || '—',
            'Time Slot': slotDisplay,
            'Date': item.date || item.from_date || '—',
            'Treatment Room No': item.room_no || '—',
            'Patient Room No': item.patient_room_no || '—',
            'Therapist Assigned': therapists,
            'Scheduled By': item.allocated_by || 'System'
        };
    });

    // Prepare nurse schedule data
    const nurseRows = nurseData.map(item => {
        return {
            'Patient Name': item.patient_name || '—',
            'Patient Reg No': item.patient_reg_no || '—',
            'Treatment Name': item.therapy_name || '—',
            'Date': item.date || item.from_date || '—',
            'Patient Room No': item.patient_room_no || '—'
        };
    });

    // Create workbook
    const wb = XLSX.utils.book_new();

    // Add therapist schedule sheet
    if (therapistRows.length > 0) {
        const therapistWs = XLSX.utils.json_to_sheet(therapistRows);
        XLSX.utils.book_append_sheet(wb, therapistWs, 'Therapist Schedule');
    }

    // Add nurse schedule sheet
    if (nurseRows.length > 0) {
        const nurseWs = XLSX.utils.json_to_sheet(nurseRows);
        XLSX.utils.book_append_sheet(wb, nurseWs, 'Nurse Schedule');
    }

    // Generate filename
    let filename = `Therapy_Schedule_${date.replace(/-/g, '_')}`;
    if (patientFilter) {
        filename += `_${patientFilter.replace(/[^a-zA-Z0-9]/g, '_')}`;
    }
    filename += '.xlsx';

    // Write and download
    XLSX.writeFile(wb, filename);
}

function draftItemMatchesSearch(item, q) {
    if (!q) return true;
    const patient = (item.patient_name || '').toLowerCase();
    const therapy = (item.therapy_name || '').toLowerCase();
    const regno = String(item.patient_reg_no || '').toLowerCase();
    return patient.includes(q) || therapy.includes(q) || regno.includes(q);
}

function formatDateDMYForDraftPdf(iso) {
    if (!iso) return '—';
    const p = String(iso).split('T')[0].split('-');
    if (p.length !== 3) return String(iso);
    return `${p[2]}/${p[1]}/${p[0]}`;
}

function draftWardCategoryFromRoom(roomNo) {
    const s = String(roomNo || '').trim().toUpperCase().replace(/[^A-Z0-9-]/g, '');
    if (!s) return 'Other';
    if (s.startsWith('CT')) return 'Cottage';
    if (s.startsWith('DS')) return 'Deluxe Suite';
    if (s.startsWith('NR')) return 'Normal Room';
    if (s.startsWith('FG')) return 'Female Ward';
    if (s.startsWith('MG')) return 'Male Ward';
    if (s.startsWith('OP')) return 'OP Ward';
    if (s.startsWith('CB')) return 'Cabin';
    return 'Other';
}

const DRAFT_WARD_ORDER = {
    Cottage: 1,
    'Deluxe Suite': 2,
    'Normal Room': 3,
    'Female Ward': 4,
    'Male Ward': 5,
    'OP Ward': 6,
    Cabin: 7,
    Other: 99,
};

function normalizeDraftSexLabel(patSex) {
    const x = String(patSex || '').trim().toUpperCase();
    if (!x) return 'Other';
    if (x.startsWith('F')) return 'Female';
    if (x.startsWith('M')) return 'Male';
    return 'Other';
}

function exportDraftTherapyTimeslotPDF() {
    const draftDate = document.getElementById('draft-date')?.value;
    if (!draftDate) {
        alert('Please select a date for draft therapies first.');
        return;
    }
    if (typeof window.jspdf === 'undefined') {
        alert('PDF library not loaded. Please refresh the page.');
        return;
    }
    const searchQ = (document.getElementById('draft-search')?.value || '').trim().toLowerCase();
    const btn = document.getElementById('export-draft-pdf');
    const originalHtml = btn ? btn.innerHTML : '';
    const restoreBtn = () => {
        if (btn) {
            btn.disabled = false;
            btn.innerHTML = originalHtml;
        }
    };
    if (btn) {
        btn.disabled = true;
        btn.innerHTML = '<span>⏳</span> Generating...';
    }
    let therapyDraftUrl = `/sheduling/scheduling/api/therapy-data/?status=draft&date=${encodeURIComponent(draftDate)}`;
    if (typeof window.THERAPY_DATA_API_SCOPE === 'string' && window.THERAPY_DATA_API_SCOPE.trim()) {
        therapyDraftUrl += `&scope=${encodeURIComponent(window.THERAPY_DATA_API_SCOPE.trim())}`;
    }
    fetch(therapyDraftUrl)
        .then(r => r.json())
        .then(data => {
            if (!data.success) {
                alert(data.error || 'Could not load draft therapies.');
                return;
            }
            let rows = data.data || [];
            if (searchQ) {
                rows = rows.filter(it => draftItemMatchesSearch(it, searchQ));
            }
            try {
                generateDraftTherapyTimeslotPDF(rows, draftDate);
            } catch (genErr) {
                console.error(genErr);
                alert('Error generating PDF: ' + (genErr.message || String(genErr)));
            }
        })
        .catch(err => {
            alert('Error generating PDF: ' + err.message);
        })
        .finally(() => {
            restoreBtn();
        });
}

function generateDraftTherapyTimeslotPDF(therapyData, dateIso) {
    try {
        const { jsPDF } = window.jspdf;
        const doc = new jsPDF('l', 'mm', 'a4');
        if (typeof doc.autoTable !== 'function') {
            alert('PDF table plugin not loaded.');
            return;
        }

        const pageWidth = doc.internal.pageSize.getWidth();
        const pageHeight = doc.internal.pageSize.getHeight();
        const margin = 12;
        let yPos = margin;
        let currentPage = 1;

        const NO_SLOT_KEY = '—';

        const unique = [];
        const seen = new Set();
        (therapyData || []).forEach(item => {
            const bid = item.booking_id || item.id;
            if (seen.has(bid)) return;
            seen.add(bid);
            unique.push(item);
        });

        const nurseRows = [];
        const therapistRows = [];
        unique.forEach(item => {
            const nurseFlag = item.is_nurse_treatment === true || item.is_nurse_treatment === 'true';
            if (nurseFlag) nurseRows.push(item);
            else therapistRows.push(item);
        });

        if (therapistRows.length === 0 && nurseRows.length === 0) {
            alert('No draft therapies to export for the selected filters.');
            return;
        }

        const scheduleLabel = formatDateDMYForDraftPdf(dateIso);

        function addFooterPage(pageNum) {
            doc.setFontSize(8);
            doc.setFont(undefined, 'normal');
            doc.text(`Page ${pageNum}`, pageWidth / 2, pageHeight - 8, { align: 'center' });
            doc.text(scheduleLabel, margin, pageHeight - 8);
        }

        function checkNewPage(neededMm) {
            if (yPos + neededMm > pageHeight - 12) {
                addFooterPage(currentPage);
                doc.addPage();
                currentPage++;
                yPos = margin;
                return true;
            }
            return false;
        }

        function drawReportHeader() {
            doc.setFontSize(12);
            doc.setFont(undefined, 'bold');
            doc.text('Draft therapy', pageWidth / 2, yPos, { align: 'center' });
            yPos += 6;
            doc.setFontSize(10);
            doc.setFont(undefined, 'normal');
            doc.text(scheduleLabel, pageWidth / 2, yPos, { align: 'center' });
            yPos += 6;
            doc.setTextColor(0, 0, 0);
        }

        drawReportHeader();

        // Draw centered column heading UNDER the main header (once),
        // then print time slots and room tables.
        const draftColumnHeaders = ['Treatment', 'Patient', 'Room No', 'From Date', 'To Date', 'Therapists req.'];
        const draftColWidths = [56, 44, 18, 24, 24, 22];
        // Client requested: larger + black column heading.
        doc.setFontSize(10);
        doc.setFont(undefined, 'bold');
        doc.setTextColor(0, 0, 0);
        let headerX = margin;
        draftColumnHeaders.forEach((h, i) => {
            const cx = headerX + (draftColWidths[i] / 2);
            doc.text(h, cx, yPos, { align: 'center' });
            headerX += draftColWidths[i];
        });
        doc.setTextColor(0, 0, 0);
        doc.setFont(undefined, 'normal');
        yPos += 4;

        function sortItemsInGroup(arr) {
            return arr.slice().sort((a, b) => {
                const roomA = a.patient_room_no || a.room_no || '';
                const roomB = b.patient_room_no || b.room_no || '';
                const rc = compareRooms(roomA, roomB);
                if (rc !== 0) return rc;
                return (a.patient_name || '').localeCompare(b.patient_name || '');
            });
        }

        const slotGroups = {};
        therapistRows.forEach(item => {
            const raw = item.timeslot;
            const slot = raw && String(raw).trim() && String(raw) !== '00:00' ? String(raw) : NO_SLOT_KEY;
            if (!slotGroups[slot]) slotGroups[slot] = [];
            slotGroups[slot].push(item);
        });

        const sortedSlots = Object.keys(slotGroups).sort((a, b) => {
            if (a === NO_SLOT_KEY) return 1;
            if (b === NO_SLOT_KEY) return -1;
            const ta = a.split(':').map(Number);
            const tb = b.split(':').map(Number);
            const ma = (ta[0] || 0) * 60 + (ta[1] || 0);
            const mb = (tb[0] || 0) * 60 + (tb[1] || 0);
            return ma - mb;
        });

        const sexOrder = ['Female', 'Male', 'Other'];
        // Keep "Therapists req." as the last column (client-requested).
        const draftTableHead = [['Treatment', 'Patient', 'Room No', 'From Date', 'To Date', 'Therapists req.']];
        let draftTherapistColumnHeadShown = true; // manual header drawn above

        sortedSlots.forEach((slot, slotIdx) => {
            const items = sortItemsInGroup(slotGroups[slot]);
            checkNewPage(18);
            doc.setFontSize(10);
            doc.setFont(undefined, 'bold');
            const slotLabel = slot === NO_SLOT_KEY ? 'No time slot' : format12Hour(slot);
            doc.text(`Time: ${slotLabel}`, margin, yPos);
            yPos += 5;

            sexOrder.forEach(sexLabel => {
                const sexItems = items.filter(it => normalizeDraftSexLabel(it.patient_sex) === sexLabel);
                if (!sexItems.length) return;
                checkNewPage(12);
                doc.setFontSize(9);
                doc.setFont(undefined, 'bold');
                doc.text(sexLabel, margin + 2, yPos);
                yPos += 4;

                // Total therapists required for this time slot + sex.
                // Printed AFTER all ward tables for this sex (not at the start).
                const sexTotalReq = sexItems.reduce((acc, it) => {
                    const raw = it.therapists_required;
                    if (raw === null || typeof raw === 'undefined') return acc;
                    const s = String(raw).trim();
                    if (!s || s === '—') return acc;
                    const n = parseInt(s, 10);
                    return acc + (Number.isFinite(n) ? n : 0);
                }, 0);
                // Column widths match the autoTable columnStyles below:
                // [Treatment, Patient, Room No, From Date, To Date, Therapists req]
                const colWidths = [56, 44, 18, 24, 24, 22];
                const lastColCenterX =
                    margin + colWidths.slice(0, 5).reduce((a, b) => a + b, 0) + (colWidths[5] / 2);

                const byWard = {};
                sexItems.forEach(it => {
                    const roomDisp = it.patient_room_no || it.room_no || '';
                    const w = draftWardCategoryFromRoom(roomDisp);
                    if (!byWard[w]) byWard[w] = [];
                    byWard[w].push(it);
                });
                const wards = Object.keys(byWard).sort(
                    (a, b) => (DRAFT_WARD_ORDER[a] || 99) - (DRAFT_WARD_ORDER[b] || 99)
                );

                wards.forEach(ward => {
                    const wardItems = sortItemsInGroup(byWard[ward]);
                    checkNewPage(14);
                    doc.setFontSize(8);
                    doc.setFont(undefined, 'bold');
                    doc.setTextColor(55, 65, 81);
                    doc.text(ward, margin + 4, yPos);
                    yPos += 3.5;
                    doc.setTextColor(0, 0, 0);

                    const body = wardItems.map(it => {
                        const tr =
                            it.therapists_required != null && it.therapists_required !== ''
                                ? String(it.therapists_required)
                                : '—';
                        const vamanamDraftSuffix = it.vamanam_timing ? ` (Start: ${it.vamanam_timing})` : '';
                        return [
                            (it.therapy_name || '—') + vamanamDraftSuffix,
                            it.patient_name || '—',
                            it.patient_room_no || it.room_no || '—',
                            formatDateDMYForDraftPdf(it.from_date),
                            formatDateDMYForDraftPdf(it.to_date),
                            tr, // last column
                        ];
                    });

                    const tableStartPage = doc.internal.getNumberOfPages();
                    const showColumnHead = !draftTherapistColumnHeadShown;
                    doc.autoTable({
                        head: showColumnHead ? draftTableHead : [],
                        showHead: showColumnHead ? 'firstPage' : 'never',
                        body: body,
                        startY: yPos,
                        margin: { left: margin, right: margin },
                        styles: { fontSize: 7, cellPadding: 1.2, overflow: 'linebreak' },
                        headStyles: { fillColor: [71, 85, 105], fontSize: 7 },
                        alternateRowStyles: { fillColor: [248, 250, 252] },
                        columnStyles: {
                            0: { cellWidth: 56 },
                            1: { cellWidth: 44 },
                            2: { cellWidth: 18 },
                            3: { cellWidth: 24 },
                            4: { cellWidth: 24 },
                            5: { cellWidth: 22, halign: 'center' }, // Therapists req last
                        },
                        didDrawPage: (data) => {
                            const actual = tableStartPage + data.pageNumber - 1;
                            addFooterPage(actual);
                            currentPage = actual;
                        },
                    });
                    draftTherapistColumnHeadShown = true;
                    yPos = doc.lastAutoTable.finalY + 3;
                });
                // Sex total required after finishing all wards for this sex.
                checkNewPage(6);
                doc.setFontSize(8);
                doc.setFont(undefined, 'bold');
                doc.setTextColor(0, 0, 0);
                doc.text(String(sexTotalReq), lastColCenterX, yPos, { align: 'center' });
                doc.setFont(undefined, 'normal');
                yPos += 3.5;
            });

            if (slotIdx < sortedSlots.length - 1) {
                checkNewPage(6);
                doc.setDrawColor(200, 200, 200);
                doc.line(margin, yPos, pageWidth - margin, yPos);
                yPos += 4;
            }
        });

        if (therapistRows.length === 0 && nurseRows.length > 0) {
            doc.setFontSize(9);
            doc.setFont(undefined, 'italic');
            doc.text('No draft therapist treatments for this date (nurse list follows).', margin, yPos);
            yPos += 6;
            doc.setFont(undefined, 'normal');
        }

        if (nurseRows.length > 0) {
            addFooterPage(currentPage);
            doc.addPage();
            currentPage = doc.internal.getNumberOfPages();
            yPos = margin;
            doc.setFontSize(11);
            doc.setFont(undefined, 'bold');
            doc.text('Draft — Nurse treatments', pageWidth / 2, yPos, { align: 'center' });
            yPos += 6;
            doc.setFontSize(9);
            doc.setFont(undefined, 'normal');
            doc.text(scheduleLabel, pageWidth / 2, yPos, { align: 'center' });
            yPos += 8;

            const nurseBody = sortItemsInGroup(nurseRows).map(it => [
                it.patient_name || '—',
                it.patient_room_no || it.room_no || '—',
                it.therapy_name || '—',
                formatDateDMYForDraftPdf(it.date || it.from_date),
            ]);
            const nurseTableStart = doc.internal.getNumberOfPages();
            doc.autoTable({
                head: [['Patient', 'Room No', 'Therapy', 'Date']],
                showHead: 'firstPage',
                body: nurseBody,
                startY: yPos,
                margin: { left: margin, right: margin },
                styles: { fontSize: 8, cellPadding: 2 },
                headStyles: { fillColor: [16, 185, 129] },
                didDrawPage: (data) => {
                    const actual = nurseTableStart + data.pageNumber - 1;
                    addFooterPage(actual);
                    currentPage = actual;
                },
            });
        }

        const fname = `Draft_Therapy_${dateIso}.pdf`;
        doc.save(fname);
    } catch (e) {
        console.error(e);
        alert('Error generating draft PDF: ' + e.message);
    }
}

// Print Therapy Schedule to PDF
function printTherapyScheduleToPDF() {
    const selectedDate = document.getElementById('scheduled-date').value;
    const patientFilter = getPatientSearchValue();

    if (!selectedDate) {
        alert('Please select a date first using the date filter');
        return;
    }

    // Show loading
    const printBtn = document.getElementById('print-therapy-pdf');
    const originalText = printBtn.innerHTML;
    printBtn.disabled = true;
    printBtn.innerHTML = '<span>⏳</span> Generating PDF...';

    // Fetch scheduled therapies data
    const patientQuery = patientFilter ? `&patient_name=${encodeURIComponent(patientFilter)}` : '';
    fetch(`/sheduling/scheduling/api/therapy-data/?status=allocated&date=${selectedDate}${patientQuery}`)
        .then(response => response.json())
        .then(data => {
            printBtn.disabled = false;
            printBtn.innerHTML = originalText;

            if (data.success && data.data.length > 0) {
                generateTherapyPDF(data.data, selectedDate);
            } else {
                alert('No scheduled therapies found for the selected date.');
            }
        })
        .catch(error => {
            printBtn.disabled = false;
            printBtn.innerHTML = originalText;
            alert('Error generating PDF: ' + error.message);
        });
}

function generateTherapyPDF(therapyData, date) {
    try {
        // Check if jsPDF is loaded
        if (typeof window.jspdf === 'undefined') {
            alert('PDF library not loaded. Please refresh the page and try again.');
            console.error('jsPDF library not found');
            return;
        }

        const { jsPDF } = window.jspdf;
        const doc = new jsPDF('l', 'mm', 'a4');

        const pageWidth = doc.internal.pageSize.getWidth();
        const pageHeight = doc.internal.pageSize.getHeight();
        const margin = 15;
        const contentWidth = pageWidth - (margin * 2);
        let yPos = margin;
        let currentPage = 1;

        // Remove duplicates based on booking_id
        const uniqueData = [];
        const seenBookingIds = new Set();
        therapyData.forEach(item => {
            const bookingId = item.booking_id || item.id;
            if (!seenBookingIds.has(bookingId)) {
                seenBookingIds.add(bookingId);
                uniqueData.push(item);
            }
        });

        // Separate therapist and nurse treatments
        const therapistTreatments = [];
        const nurseTreatments = [];
        uniqueData.forEach(item => {
            const hasNurses = item.nurses && item.nurses.length > 0;
            const hasTherapists = item.therapists && item.therapists.length > 0;
            const nurseFlag = typeof item.is_nurse_treatment !== 'undefined'
                ? (item.is_nurse_treatment === true || item.is_nurse_treatment === 'true')
                : false;
            const isNurseTreatment = nurseFlag || (hasNurses && !hasTherapists);

            if (isNurseTreatment) {
                nurseTreatments.push(item);
            } else {
                // Do not print therapist therapies that require zero therapists.
                const rawReq = item.therapists_required;
                const reqVal = rawReq === null || typeof rawReq === 'undefined' || String(rawReq).trim() === ''
                    ? 0
                    : parseInt(String(rawReq).trim(), 10);
                if (!Number.isFinite(reqVal) || reqVal <= 0) {
                    return;
                }
                therapistTreatments.push(item);
            }
        });

        // Group therapist treatments by time slot. Use placeholder for treatments with no slot (e.g. Mathra Vasthi).
        const NO_SLOT_KEY = '—';
        const slotGroups = {};
        therapistTreatments.forEach(item => {
            const raw = item.timeslot;
            const slot = (raw && String(raw).trim() && String(raw) !== '00:00') ? String(raw) : NO_SLOT_KEY;
            if (!slotGroups[slot]) {
                slotGroups[slot] = [];
            }
            slotGroups[slot].push(item);
        });

        // Helper function to format time in 12-hour format for PDF. Returns '—' for empty or placeholder.
        function format12HourPDF(time24) {
            if (!time24 || time24 === NO_SLOT_KEY) return '—';
            const parts = String(time24).split(':');
            if (parts.length !== 2) return time24;
            let hours = parseInt(parts[0], 10);
            const minutes = parts[1];
            if (isNaN(hours)) return '—';
            const period = hours >= 12 ? 'PM' : 'AM';
            hours = hours % 12;
            hours = hours ? hours : 12; // 0 should be 12
            return `${hours}:${minutes} ${period}`;
        }

        // Sort slots chronologically (morning to evening). Put "—" (no slot) at the end.
        const sortedSlots = Object.keys(slotGroups).sort((a, b) => {
            if (a === NO_SLOT_KEY) return 1;
            if (b === NO_SLOT_KEY) return -1;
            const timeA = a.split(':').map(Number);
            const timeB = b.split(':').map(Number);
            const minutesA = timeA[0] * 60 + (timeA[1] || 0);
            const minutesB = timeB[0] * 60 + (timeB[1] || 0);
            return minutesA - minutesB;
        });

        // Sort treatments within each slot by room hierarchy, then patient name
        sortedSlots.forEach(slot => {
            slotGroups[slot].sort((a, b) => {
                // 1. Room Hierarchy
                const roomA = a.patient_room_no || '';
                const roomB = b.patient_room_no || '';
                const roomCompare = compareRooms(roomA, roomB);
                if (roomCompare !== 0) return roomCompare;

                // 2. Patient Name
                return (a.patient_name || '').localeCompare(b.patient_name || '');
            });
        });

        // Helper function to format date
        function formatDate(dateStr) {
            if (!dateStr) return '—';
            const parts = dateStr.split('T')[0].split('-');
            if (parts.length !== 3) return dateStr;
            return `${parts[2]}/${parts[1]}/${parts[0]}`;
        }

        // Header function
        function addHeader() {
            doc.setFontSize(20);
            doc.setFont(undefined, 'bold');
            doc.text('Therapy Final Schedule', pageWidth / 2, yPos, { align: 'center' });
            yPos += 8;

            doc.setFontSize(16);
            doc.setFont(undefined, 'bold');
            doc.text(`Date: ${formatDate(date)}`, pageWidth / 2, yPos, { align: 'center' });
            yPos += 10;

            // Draw line
            doc.setLineWidth(0.5);
            doc.line(margin, yPos, pageWidth - margin, yPos);
            yPos += 8;
        }

        // Footer function
        function addFooter(pageNum) {
            const footerY = pageHeight - 10;
            doc.setFontSize(8);
            doc.setFont(undefined, 'normal');
            doc.text(`Page ${pageNum}`, pageWidth / 2, footerY, { align: 'center' });
            doc.text(`Date: ${date}`, margin, footerY);
        }

        // Check if new page needed
        function checkNewPage(requiredSpace) {
            if (yPos + requiredSpace > pageHeight - 20) {
                addFooter(currentPage);
                doc.addPage();
                currentPage++;
                yPos = margin;
                addHeader();
                return true;
            }
            return false;
        }

        // Add header
        addHeader();

        // ========== THERAPIST TREATMENTS SECTION ==========
        if (therapistTreatments.length > 0) {
            // Section heading for Therapist Treatments
            checkNewPage(15);
            doc.setFontSize(16);
            doc.setFont(undefined, 'bold');
            doc.setFillColor(59, 130, 246);
            doc.rect(margin, yPos - 5, contentWidth, 10, 'F');
            doc.setTextColor(255, 255, 255);
            doc.text('Therapist Treatments', margin + 5, yPos + 3);
            yPos += 12;
            doc.setTextColor(0, 0, 0);

            // Process each time slot for therapist treatments
            sortedSlots.forEach((slot, slotIndex) => {
                const treatments = slotGroups[slot];
                if (!treatments || treatments.length === 0) return;

                // Check if we need a new page for the slot header
                checkNewPage(15);

                // Slot header
                doc.setFontSize(14);
                doc.setFont(undefined, 'bold');
                doc.setFillColor(59, 130, 246);
                doc.rect(margin, yPos - 5, contentWidth, 8, 'F');
                doc.setTextColor(255, 255, 255);
                doc.text(`Time Slot: ${format12HourPDF(slot)}`, margin + 5, yPos);
                yPos += 10;
                doc.setTextColor(0, 0, 0);

                // Prepare table data for this slot
                const tableData = treatments.map(item => {
                    // Build therapist string with senior highlighting
                    // This matches the dashboard display logic exactly
                    let therapistStr = '—';
                    if (item.therapists && item.therapists.length > 0) {
                        therapistStr = item.therapists.map(t => {
                            const rawName = t.name || t.code || t;
                            const cleanedName = rawName.replace(/\(bathing\)/gi, '').replace(/^\*/, '').trim();
                            const isBathing = t.is_bathing === true || rawName.startsWith('*') || /\(bathing\)/i.test(rawName);
                            // Check for senior tag - only one senior (non-bathing) should have is_senior=true
                            const isSenior = t.is_senior === true;
                            let displayName = cleanedName;
                            // Add (senior) prefix for special treatments (Dhara & Pizhichil, Thakradhara, etc.)
                            // Only one senior therapist who is NOT bathing will have is_senior=true
                            if (isSenior) {
                                displayName = `${cleanedName} (senior)`;
                            }
                            // Add * prefix for bathing therapist
                            if (isBathing) {
                                displayName = `*${displayName}`;
                            }
                            return displayName;
                        }).join(', ');
                    }

                    const vamanamSuffix = item.vamanam_timing ? ` (Start: ${item.vamanam_timing})` : '';
                    return [
                        item.patient_room_no || '—',
                        item.patient_name || 'N/A',
                        item.room_no || '—',
                        (item.therapy_name || 'N/A') + vamanamSuffix,
                        therapistStr
                    ];
                });

                // Generate table for this slot with custom cell styling for senior therapists (landscape)
                const columnStyles = {
                    0: { cellWidth: 28 },
                    1: { cellWidth: 42 },
                    2: { cellWidth: 22 },
                    3: { cellWidth: 52 },
                    4: { cellWidth: 'auto' },
                };

                // Custom cell styling function to highlight senior therapists
                const didParseCell = function (data) {
                    // Check if this cell contains (senior) marker
                    if (data.column.index === 4 && data.cell.text && data.cell.text[0]) {
                        const cellText = data.cell.text[0];
                        if (typeof cellText === 'string' && cellText.includes('(senior)')) {
                            // Highlight senior therapist cells with yellow background
                            data.cell.styles.fillColor = [254, 243, 199]; // Light yellow/amber
                            data.cell.styles.textColor = [146, 64, 14]; // Dark brown text
                            data.cell.styles.fontStyle = 'bold';
                        }
                    }
                };

                // Store the starting page number before this table
                // Get current page number from the document
                const tableStartPage = doc.internal.getNumberOfPages();

                doc.autoTable({
                    head: [['Patient Room', 'Patient Name', 'Treatment Room', 'Therapy', 'Therapist Assigned']],
                    body: tableData,
                    startY: yPos,
                    margin: { left: margin, right: margin },
                    styles: {
                        fontSize: 8,
                        cellPadding: 2.5,
                    },
                    headStyles: {
                        fillColor: [100, 116, 139],
                        textColor: 255,
                        fontStyle: 'bold',
                        fontSize: 9,
                    },
                    alternateRowStyles: {
                        fillColor: [248, 250, 252],
                    },
                    columnStyles: columnStyles,
                    didParseCell: didParseCell,
                    didDrawPage: function (data) {
                        // Calculate actual page number: tableStartPage is the page we're starting on
                        // data.pageNumber is 1-based relative to the table start
                        // So actual page = tableStartPage + data.pageNumber - 1
                        const actualPageNumber = tableStartPage + data.pageNumber - 1;
                        // Add footer on each page with correct page number
                        addFooter(actualPageNumber);
                        // Update currentPage to the last page of this table
                        currentPage = actualPageNumber;
                    },
                });

                // Update yPos after table
                yPos = doc.lastAutoTable.finalY + 8;
                // Update currentPage to reflect the actual number of pages after this table
                currentPage = doc.internal.getNumberOfPages();

                // Add spacing between slots (except for last slot)
                if (slotIndex < sortedSlots.length - 1) {
                    yPos += 5;
                    doc.setLineWidth(0.3);
                    doc.setDrawColor(200, 200, 200);
                    doc.line(margin, yPos, pageWidth - margin, yPos);
                    yPos += 8;
                }
            });
        }

        // ========== NURSE TREATMENTS SECTION ==========
        if (nurseTreatments.length > 0) {
            // Add spacing before nurse section
            checkNewPage(20);
            yPos += 10;
            doc.setLineWidth(0.5);
            doc.setDrawColor(100, 100, 100);
            doc.line(margin, yPos, pageWidth - margin, yPos);
            yPos += 10;

            // Section heading for Nurse Treatments
            checkNewPage(15);
            doc.setFontSize(16);
            doc.setFont(undefined, 'bold');
            doc.setFillColor(16, 185, 129); // Green color for nurse section
            doc.rect(margin, yPos - 5, contentWidth, 10, 'F');
            doc.setTextColor(255, 255, 255);
            doc.text('Nurse Treatments', margin + 5, yPos + 3);
            yPos += 12;
            doc.setTextColor(0, 0, 0);

            // Sort nurse treatments by patient name
            nurseTreatments.sort((a, b) => {
                return (a.patient_name || '').localeCompare(b.patient_name || '');
            });

            // Prepare table data for nurse treatments
            const nurseTableData = nurseTreatments.map(item => [
                item.patient_room_no || '—',
                item.patient_name || 'N/A',
                item.therapy_name || 'N/A',
                item.date || item.from_date || '—'
            ]);

            // Store the starting page number before this table
            // Get current page number from the document
            const nurseTableStartPage = doc.internal.getNumberOfPages();

            // Generate table for nurse treatments
            doc.autoTable({
                head: [['Patient Room', 'Patient Name', 'Treatment Name', 'Date']],
                body: nurseTableData,
                startY: yPos,
                margin: { left: margin, right: margin },
                styles: {
                    fontSize: 8,
                    cellPadding: 2.5,
                },
                headStyles: {
                    fillColor: [16, 185, 129], // Green header for nurse section
                    textColor: 255,
                    fontStyle: 'bold',
                    fontSize: 9,
                },
                alternateRowStyles: {
                    fillColor: [240, 253, 244], // Light green alternate rows
                },
                columnStyles: {
                    0: { cellWidth: 35 },
                    1: { cellWidth: 65 },
                    2: { cellWidth: 'auto' },
                    3: { cellWidth: 35 },
                },
                didDrawPage: function (data) {
                    // Calculate actual page number: nurseTableStartPage is the page we're starting on
                    // data.pageNumber is 1-based relative to the table start
                    // So actual page = nurseTableStartPage + data.pageNumber - 1
                    const actualPageNumber = nurseTableStartPage + data.pageNumber - 1;
                    // Add footer on each page with correct page number
                    addFooter(actualPageNumber);
                    // Update currentPage to the last page of this table
                    currentPage = actualPageNumber;
                },
            });

            // Update yPos after table
            yPos = doc.lastAutoTable.finalY + 8;
            // Update currentPage to reflect the actual number of pages after this table
            currentPage = doc.internal.getNumberOfPages();
        }

        // Save PDF
        const fileName = `Therapy_Schedule_${date.replace(/-/g, '_')}.pdf`;
        doc.save(fileName);
    } catch (error) {
        console.error('Error generating PDF:', error);
        alert('Error generating PDF: ' + error.message + '\nPlease check the browser console for details.');
    }
}

// ====================================================================
// CHANGE LOG FUNCTIONALITY
// ====================================================================

// Event delegation for Change Log buttons
document.addEventListener('click', function (e) {
    const changeLogBtn = e.target.closest('.btn-change-log');
    if (changeLogBtn) {
        const allocationId = changeLogBtn.dataset.allocationId;
        const bookingId = changeLogBtn.dataset.bookingId;
        const date = changeLogBtn.dataset.date;
        showTherapyChangeLog(allocationId, bookingId, date);
    }
});

function showTherapyChangeLog(allocationId, bookingId, date) {
    if (!allocationId) {
        alert('Missing allocation ID');
        return;
    }

    // Build API URL
    const params = new URLSearchParams();
    params.append('allocation_id', allocationId);
    if (bookingId) params.append('booking_id', bookingId);
    if (date) params.append('date', date);

    const url = `/sheduling/scheduling/api/therapy-change-log/?${params.toString()}`;

    // Show loading state
    const modalHtml = `
        <div id="changeLogModal" class="modal" style="display: flex; align-items: center; justify-content: center; padding: 20px; box-sizing: border-box; z-index: 10000;">
            <div class="modal-content" style="margin: 0; max-width: 820px; width: 92%; max-height: 88vh; display: flex; flex-direction: column; overflow: hidden; padding: 0;">
                <div class="modal-header" style="padding: 18px 24px; margin-bottom: 0; flex-shrink: 0;">
                    <h3 class="modal-title" style="margin: 0;">Therapy Change Log</h3>
                    <span class="close" onclick="closeChangeLogModal()">&times;</span>
                </div>
                <div class="modal-body" style="padding: 20px 24px; margin-bottom: 0; overflow-y: auto; flex: 1;">
                    <div style="text-align: center; padding: 40px;">
                        <div class="loading-spinner"></div>
                        <p>Loading change log...</p>
                    </div>
                </div>
            </div>
        </div>
    `;

    // Remove existing modal if any
    const existingModal = document.getElementById('changeLogModal');
    if (existingModal) {
        existingModal.remove();
    }

    // Add modal to body
    document.body.insertAdjacentHTML('beforeend', modalHtml);

    // Fetch change log data
    fetch(url)
        .then(response => {
            if (!response.ok) {
                throw new Error(`HTTP ${response.status}: ${response.statusText}`);
            }
            return response.json();
        })
        .then(data => {
            displayChangeLog(data);
        })
        .catch(error => {
            console.error('Error fetching change log:', error);
            const modalBody = document.querySelector('#changeLogModal .modal-body');
            if (modalBody) {
                modalBody.innerHTML = `
                    <div style="text-align: center; padding: 40px; color: #ef4444;">
                        <p style="font-weight: 600; font-size: 18px;">⚠️  Error Loading Change Log</p>
                        <p>${escapeHtml(error.message)}</p>
                        <button class="btn btn-secondary" onclick="closeChangeLogModal()" style="margin-top: 16px;">Close</button>
                    </div>
                `;
            }
        });
}

function displayChangeLog(data) {
    const modalBody = document.querySelector('#changeLogModal .modal-body');
    if (!modalBody) return;

    // Build header info
    let headerHtml = `
        <div style="background: #f9fafb; padding: 16px; border-radius: 8px; margin-bottom: 20px;">
            <div style="display: grid; grid-template-columns: repeat(auto-fit, minmax(200px, 1fr)); gap: 12px;">
                <div>
                    <div style="font-size: 12px; color: #6b7280; font-weight: 600; text-transform: uppercase; margin-bottom: 4px;">Patient</div>
                    <div style="font-size: 14px; font-weight: 600; color: #111827;">${escapeHtml(data.patient_name)} (${escapeHtml(data.patient_reg_no)})</div>
                </div>
                <div>
                    <div style="font-size: 12px; color: #6b7280; font-weight: 600; text-transform: uppercase; margin-bottom: 4px;">Therapy</div>
                    <div style="font-size: 14px; font-weight: 600; color: #111827;">${escapeHtml(data.therapy_name)}</div>
                </div>
            </div>
        </div>
    `;

    // Check if there are any changes
    if (!data.change_log || data.change_log.length === 0) {
        modalBody.innerHTML = headerHtml + `
            <div style="text-align: center; padding: 40px; color: #6b7280;">
                <p>📋 No reschedule history found for this therapy.</p>
                <p style="font-size: 14px; margin-top: 8px;">This therapy was scheduled as per the original entry.</p>
            </div>
        `;
        return;
    }

    // Build change log table
    let changeLogHtml = `
        <div style="overflow-x: auto; margin-top: 20px;">
            <div style="font-size: 14px; font-weight: 600; color: #111827; margin-bottom: 12px;">
                Change History ${data.has_history_records ? '(Audit Records)' : '(Current vs Original)'}
            </div>
    `;

    data.change_log.forEach((log, index) => {
        const reasonBanner = log.reason
            ? `<div style="margin-top: 10px; padding: 8px 12px; background: #f8fafc; border-left: 3px solid #3b82f6; border-radius: 4px; font-size: 12.5px; color: #334155;">
                   <strong style="color: #1e293b;">Reason:</strong> ${escapeHtml(log.reason)}
               </div>`
            : '';

        changeLogHtml += `
            <div style="border: 1px solid #e5e7eb; border-radius: 8px; padding: 16px; margin-bottom: 16px; background: white;">
                <div style="display: flex; justify-content: space-between; align-items: center; margin-bottom: 12px; padding-bottom: 8px; border-bottom: 1px solid #f3f4f6;">
                    <div>
                        <span style="font-weight: 600; color: #111827;">Entry #${index + 1}</span>
                        ${log.date ? `<span style="color: #6b7280; margin-left: 12px;">Date: ${log.date}</span>` : ''}
                    </div>
                    <div style="font-size: 12px; color: #6b7280;">
                        ${log.rescheduled_by ? `By: ${escapeHtml(log.rescheduled_by)}` : ''}
                        ${log.rescheduled_at ? `<span style="margin-left: 8px;">${new Date(log.rescheduled_at).toLocaleString()}</span>` : ''}
                    </div>
                </div>
                
                <table style="width: 100%; border-collapse: separate; border-spacing: 0;">
                    <thead>
                        <tr style="background: #f9fafb;">
                            <th style="padding: 10px; text-align: left; font-size: 12px; font-weight: 600; color: #374151; border-bottom: 2px solid #e5e7eb;">Field</th>
                            <th style="padding: 10px; text-align: left; font-size: 12px; font-weight: 600; color: #374151; border-bottom: 2px solid #e5e7eb;">Before (Original Entry)</th>
                            <th style="padding: 10px; text-align: left; font-size: 12px; font-weight: 600; color: #374151; border-bottom: 2px solid #e5e7eb;">After (Updated)</th>
                        </tr>
                    </thead>
                    <tbody>
        `;

        // Add rows for each change
        log.changes.forEach((change, idx) => {
            const rowStyle = idx % 2 === 0 ? 'background: white;' : 'background: #f9fafb;';
            const highlightStyle = change.changed ? 'background: #fef3c7; font-weight: 600;' : '';

            changeLogHtml += `
                <tr style="${rowStyle}">
                    <td style="padding: 10px; border-bottom: 1px solid #e5e7eb; font-size: 13px; color: #374151;">
                        ${escapeHtml(change.field)}
                    </td>
                    <td style="padding: 10px; border-bottom: 1px solid #e5e7eb; font-size: 13px; ${highlightStyle}">
                        ${escapeHtml(change.before)}
                    </td>
                    <td style="padding: 10px; border-bottom: 1px solid #e5e7eb; font-size: 13px; ${highlightStyle}">
                        ${escapeHtml(change.after)}
                        ${change.changed ? ' <span style="color: #ef4444; font-weight: 700;">●</span>' : ''}
                    </td>
                </tr>
            `;
        });

        changeLogHtml += `
                    </tbody>
                </table>
                ${reasonBanner}
            </div>
        `;
    });

    changeLogHtml += '</div>';

    modalBody.innerHTML = headerHtml + changeLogHtml;
}

function closeChangeLogModal() {
    const modal = document.getElementById('changeLogModal');
    if (modal) {
        modal.remove();
    }
}

// Close modal on outside click
window.addEventListener('click', function (e) {
    const modal = document.getElementById('changeLogModal');
    if (modal && e.target === modal) {
        closeChangeLogModal();
    }
});

// -----------------------------------------------------------------------------
// Live Cross-Window & Cross-User Sync (Add Therapy <-> Scheduling Dashboard)
// -----------------------------------------------------------------------------
const THERAPY_SYNC_CHANNEL_NAME = 'avcri_therapy_schedule_sync';
const THERAPY_SYNC_STORAGE_KEY = 'avcri_therapy_schedule_sync_event';
const LIVE_SYNC_POLL_INTERVAL_MS = 3000;

let _schedSyncChannel = null;
let _liveSyncPollTimer = null;
let _liveSyncInFlight = false;
let _liveSyncPending = false;
let _liveSyncDebounceTimer = null;
let _lastSyncSnapshot = null;
let _liveToastTimer = null;

function broadcastSchedulingChange(action, details = {}) {
    const payload = {
        type: 'therapy_changed',
        action: action || 'updated',
        allocation_id: details.allocation_id || null,
        from_date: details.from_date || '',
        to_date: details.to_date || '',
        therapy_name: details.therapy_name || '',
        patient_name: details.patient_name || '',
        source: 'scheduling',
        ts: Date.now(),
    };
    try {
        if (typeof BroadcastChannel !== 'undefined') {
            if (!_schedSyncChannel) {
                _schedSyncChannel = new BroadcastChannel(THERAPY_SYNC_CHANNEL_NAME);
            }
            _schedSyncChannel.postMessage(payload);
        }
    } catch (e) {
        // Ignore BroadcastChannel errors
    }
    try {
        localStorage.setItem(THERAPY_SYNC_STORAGE_KEY, JSON.stringify(payload));
    } catch (e) {
        // Ignore localStorage quota/privacy errors
    }
}

function _isAnySchedulingModalOpen() {
    const modalIds = [
        'draftConflictReviewModal',
        'draftChangeSlotModal',
        'singleRescheduleModal',
        'scheduleModal',
        'changeLogModal',
    ];
    return modalIds.some(id => {
        const el = document.getElementById(id);
        if (!el) return false;
        const styleDisp = (el.style && el.style.display) || '';
        return styleDisp === 'block' || styleDisp === 'flex';
    });
}

function _dateInRange(targetDate, fromDate, toDate) {
    if (!targetDate) return false;
    if (fromDate && toDate) {
        return targetDate >= fromDate && targetDate <= toDate;
    }
    if (fromDate) return targetDate === fromDate;
    if (toDate) return targetDate === toDate;
    return true;
}

function _jumpToDraftDateFromToast(targetDate) {
    if (!targetDate) return;
    const draftDateEl = document.getElementById('draft-date');
    if (draftDateEl) {
        draftDateEl.value = targetDate;
        finalScheduleAlreadyRun = false;
        clearDraftConflictPanel();
        updateScheduleButtonsState();
        loadTherapyData('draft', targetDate, '', { updateOnlyOwnStat: true });
        checkFinalScheduleStatus(targetDate);
    }
    document.querySelectorAll('.tab').forEach(t => t.classList.remove('active'));
    document.querySelectorAll('.tab-content').forEach(c => c.classList.remove('active'));
    const draftTab = document.querySelector('[data-tab="draft"]');
    const draftPanel = document.getElementById('draft');
    if (draftTab) draftTab.classList.add('active');
    if (draftPanel) draftPanel.classList.add('active');
    const toast = document.getElementById('scheduling-live-sync-toast');
    if (toast) toast.style.display = 'none';
}

function showLiveSyncToast(message, jumpDate = '') {
    let toast = document.getElementById('scheduling-live-sync-toast');
    if (!toast) {
        toast = document.createElement('div');
        toast.id = 'scheduling-live-sync-toast';
        toast.style.cssText = [
            'position: fixed',
            'bottom: 20px',
            'right: 20px',
            'z-index: 11000',
            'background: #065f46',
            'color: #ffffff',
            'padding: 12px 16px',
            'border-radius: 10px',
            'box-shadow: 0 10px 25px rgba(0,0,0,0.2)',
            'display: none',
            'align-items: center',
            'gap: 12px',
            'font-size: 13.5px',
            'font-weight: 500',
            'max-width: 420px',
        ].join(';');
        document.body.appendChild(toast);
    }
    let btnHtml = '';
    if (jumpDate) {
        const safeDate = escapeHtml(jumpDate);
        const dispDate = escapeHtml(formatDateDMYForDraftPdf(jumpDate) || jumpDate);
        btnHtml = `<button type="button" data-jump-date="${safeDate}" style="background:#ffffff;color:#065f46;border:none;border-radius:6px;padding:4px 10px;font-size:12px;font-weight:700;cursor:pointer;white-space:nowrap;">View ${dispDate}</button>`;
    }
    toast.innerHTML = `<span style="display:inline-flex;align-items:center;gap:6px;"><span aria-hidden="true">🔄</span><span>${escapeHtml(message)}</span></span>${btnHtml}`;
    toast.style.display = 'flex';
    const jumpBtn = toast.querySelector('[data-jump-date]');
    if (jumpBtn) {
        jumpBtn.onclick = function () {
            _jumpToDraftDateFromToast(jumpBtn.getAttribute('data-jump-date'));
        };
    }
    if (_liveToastTimer) clearTimeout(_liveToastTimer);
    _liveToastTimer = setTimeout(() => {
        if (toast) toast.style.display = 'none';
    }, jumpDate ? 7000 : 3500);
}

function _applyLiveCounts(snapshot, skipCards = {}) {
    if (!snapshot) return;
    const draftDate = (document.getElementById('draft-date')?.value || '').trim();
    const failedDate = (document.getElementById('failed-date')?.value || '').trim();
    const scheduledDate = (document.getElementById('scheduled-date')?.value || '').trim();

    const draftEl = document.getElementById('draft-count');
    const failedEl = document.getElementById('failed-count');
    const schedEl = document.getElementById('allocated-count');

    // Only apply raw local-DB counts when a date-filtered API table is NOT already managing that card.
    // Date-filtered therapy-data API excludes inactive/discharged patients (and under-staffed rows),
    // so overwriting with raw local-DB counts would cause mismatches (e.g. 47+2=49 shown vs 65 raw).
    if (draftEl && typeof snapshot.draft_count === 'number' && !skipCards.draft && !draftDate) {
        draftEl.textContent = String(snapshot.draft_count);
    }
    if (failedEl && typeof snapshot.failed_count === 'number' && !skipCards.failed && !failedDate) {
        failedEl.textContent = String(snapshot.failed_count);
    }
    if (schedEl && typeof snapshot.scheduled_count === 'number' && !skipCards.scheduled && !scheduledDate) {
        schedEl.textContent = String(snapshot.scheduled_count);
    }
}

function _actionLabel(action) {
    if (action === 'allocate') return 'New therapy added';
    if (action === 'update_therapy') return 'Therapy updated';
    if (action === 'cancel_therapy') return 'Therapy cancelled';
    if (action === 'resume_therapy') return 'Therapy resumed';
    if (action === 'final_schedule') return 'Final schedule completed';
    return 'Therapy schedule updated';
}

function checkSchedulingSyncVersion(options = {}) {
    if (!document.getElementById('draft-loading')) {
        return Promise.resolve(null);
    }
    if (allocationInProgress) {
        _liveSyncPending = true;
        return Promise.resolve(null);
    }
    if (_isAnySchedulingModalOpen() && !options.force) {
        _liveSyncPending = true;
        return Promise.resolve(null);
    }
    if (_liveSyncInFlight) {
        _liveSyncPending = true;
        return Promise.resolve(null);
    }

    const draftDate = (document.getElementById('draft-date')?.value || '').trim();
    const failedDate = (document.getElementById('failed-date')?.value || '').trim();
    const scheduledDate = (document.getElementById('scheduled-date')?.value || '').trim();

    const params = new URLSearchParams();
    if (draftDate) params.append('draft_date', draftDate);
    if (failedDate) params.append('failed_date', failedDate);
    if (scheduledDate) params.append('scheduled_date', scheduledDate);

    _liveSyncInFlight = true;
    return fetch(`/sheduling/scheduling/api/sync-version/?${params.toString()}`, {
        cache: 'no-store',
        headers: { 'X-Requested-With': 'XMLHttpRequest' },
    })
        .then(r => (r.ok ? r.json() : null))
        .then(snapshot => {
            if (!snapshot || !snapshot.success) return null;

            const prev = _lastSyncSnapshot;
            _lastSyncSnapshot = {
                draftDate,
                failedDate,
                scheduledDate,
                version: snapshot.version,
                draft_version: snapshot.draft_version,
                failed_version: snapshot.failed_version,
                scheduled_version: snapshot.scheduled_version,
                final_schedule_version: snapshot.final_schedule_version,
                draft_count: snapshot.draft_count,
                failed_count: snapshot.failed_count,
                scheduled_count: snapshot.scheduled_count,
            };

            // First baseline fetch (or user changed one of the date pickers): record snapshot only
            if (
                !prev ||
                prev.draftDate !== draftDate ||
                prev.failedDate !== failedDate ||
                prev.scheduledDate !== scheduledDate
            ) {
                return snapshot;
            }

            const eventInfo = options.eventInfo || null;
            const draftChanged = prev.draft_version !== snapshot.draft_version;
            const failedChanged = prev.failed_version !== snapshot.failed_version;
            const scheduledChanged = prev.scheduled_version !== snapshot.scheduled_version;
            const finalChanged = prev.final_schedule_version !== snapshot.final_schedule_version;

            if (!draftChanged && !failedChanged && !scheduledChanged && !finalChanged && !eventInfo) {
                return snapshot;
            }

            const refreshPromises = [];
            let refreshedDraftTable = false;
            let refreshedFailedTable = false;
            let refreshedScheduledTable = false;

            if (draftChanged || (eventInfo && _dateInRange(draftDate, eventInfo.from_date, eventInfo.to_date))) {
                if (draftDate) {
                    refreshedDraftTable = true;
                    refreshPromises.push(
                        loadTherapyData('draft', draftDate, '', { updateOnlyOwnStat: true, silent: true }).then(() => {
                            if (currentDraftConflictReport && currentDraftConflictReport.date === draftDate) {
                                checkDraftConflicts(draftDate, { showEmptyMessage: false });
                            }
                        })
                    );
                }
            }

            if (failedChanged && failedDate) {
                refreshedFailedTable = true;
                refreshPromises.push(
                    loadTherapyData('failed', failedDate, '', { updateOnlyOwnStat: true, silent: true })
                );
            }

            if (scheduledChanged && scheduledDate) {
                refreshedScheduledTable = true;
                refreshPromises.push(
                    loadTherapyData('allocated', scheduledDate, getPatientSearchValue(), { updateOnlyOwnStat: true, silent: true })
                );
            }

            if (finalChanged && draftDate) {
                checkFinalScheduleStatus(draftDate);
            }

            _applyLiveCounts(snapshot, {
                draft: refreshedDraftTable,
                failed: refreshedFailedTable,
                scheduled: refreshedScheduledTable,
            });

            Promise.allSettled(refreshPromises).then(() => {
                // Only update cards that do not have an active date-filtered API table
                _applyLiveCounts(snapshot, {
                    draft: refreshedDraftTable,
                    failed: refreshedFailedTable,
                    scheduled: refreshedScheduledTable,
                });
            });

            // Build non-intrusive toast message
            const label = _actionLabel(eventInfo && eventInfo.action);
            if (draftChanged && !draftDate) {
                const latest = snapshot.latest_allocation || {};
                const jumpDate = (eventInfo && eventInfo.from_date) || latest.from_date || '';
                const detailName = (eventInfo && eventInfo.therapy_name) || latest.therapy_name || '';
                const msg = detailName
                    ? `${label}: ${detailName}`
                    : `${label} — select a date to view`;
                showLiveSyncToast(msg, jumpDate);
            } else if (refreshedDraftTable) {
                const detailName = (eventInfo && eventInfo.therapy_name) || '';
                showLiveSyncToast(
                    detailName ? `${label}: ${detailName} (Draft list updated)` : `${label} — list updated live`
                );
            } else if (
                eventInfo &&
                eventInfo.from_date &&
                draftDate &&
                !_dateInRange(draftDate, eventInfo.from_date, eventInfo.to_date)
            ) {
                const detailName = eventInfo.therapy_name ? `: ${eventInfo.therapy_name}` : '';
                showLiveSyncToast(`${label}${detailName}`, eventInfo.from_date);
            } else if (failedChanged || scheduledChanged || finalChanged) {
                showLiveSyncToast(`${label} — list updated live`);
            }

            return snapshot;
        })
        .catch(() => null)
        .finally(() => {
            _liveSyncInFlight = false;
            if (_liveSyncPending && !_isAnySchedulingModalOpen() && !allocationInProgress) {
                _liveSyncPending = false;
                setTimeout(() => checkSchedulingSyncVersion(), 250);
            }
        });
}

function _handleExternalTherapyChangeEvent(eventInfo) {
    if (!eventInfo || eventInfo.type !== 'therapy_changed') return;
    if (_liveSyncDebounceTimer) clearTimeout(_liveSyncDebounceTimer);
    _liveSyncDebounceTimer = setTimeout(() => {
        checkSchedulingSyncVersion({ eventInfo });
    }, 150);
}

function initSchedulingLiveSync() {
    if (!document.getElementById('draft-loading')) {
        return;
    }
    if (window.__schedulingLiveSyncInitialized) {
        return;
    }
    window.__schedulingLiveSyncInitialized = true;

    // 1. Instant cross-window sync via BroadcastChannel (same browser, multiple tabs/windows)
    try {
        if (typeof BroadcastChannel !== 'undefined') {
            if (!_schedSyncChannel) {
                _schedSyncChannel = new BroadcastChannel(THERAPY_SYNC_CHANNEL_NAME);
            }
            _schedSyncChannel.addEventListener('message', function (ev) {
                if (ev && ev.data) {
                    _handleExternalTherapyChangeEvent(ev.data);
                }
            });
        }
    } catch (e) {
        // Ignore BroadcastChannel errors
    }

    // 2. Fallback cross-window sync via localStorage 'storage' event
    window.addEventListener('storage', function (ev) {
        if (!ev || ev.key !== THERAPY_SYNC_STORAGE_KEY || !ev.newValue) return;
        try {
            const data = JSON.parse(ev.newValue);
            _handleExternalTherapyChangeEvent(data);
        } catch (e) {
            // Ignore malformed JSON
        }
    });

    // 3. Reset baseline snapshot whenever user manually switches any date picker
    ['draft-date', 'failed-date', 'scheduled-date'].forEach(id => {
        const el = document.getElementById(id);
        if (el) {
            el.addEventListener('change', function () {
                _lastSyncSnapshot = null;
                setTimeout(() => checkSchedulingSyncVersion({ force: true }), 400);
            });
        }
    });

    // 4. Instant check when returning to this tab/window
    document.addEventListener('visibilitychange', function () {
        if (document.visibilityState === 'visible') {
            checkSchedulingSyncVersion();
        }
    });
    window.addEventListener('focus', function () {
        checkSchedulingSyncVersion();
    });

    // 5. Initial baseline snapshot + 3-second polling for cross-PC/cross-user updates
    checkSchedulingSyncVersion({ force: true });
    _liveSyncPollTimer = setInterval(function () {
        if (document.visibilityState === 'visible') {
            checkSchedulingSyncVersion();
        }
    }, LIVE_SYNC_POLL_INTERVAL_MS);
}