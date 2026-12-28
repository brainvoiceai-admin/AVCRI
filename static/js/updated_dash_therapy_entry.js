$(function () {

  // --- cross-window live sync broadcaster ---
  const THERAPY_SYNC_CHANNEL_NAME = 'avcri_therapy_schedule_sync';
  const THERAPY_SYNC_STORAGE_KEY = 'avcri_therapy_schedule_sync_event';
  let _therapySyncChannel = null;

  function broadcastTherapyScheduleChange(action, details = {}) {
    const payload = {
      type: 'therapy_changed',
      action: action || 'updated',
      allocation_id: details.allocation_id || null,
      from_date: details.from_date || '',
      to_date: details.to_date || '',
      therapy_name: details.therapy_name || '',
      patient_name: details.patient_name || '',
      ts: Date.now()
    };
    try {
      if (typeof BroadcastChannel !== 'undefined') {
        if (!_therapySyncChannel) {
          _therapySyncChannel = new BroadcastChannel(THERAPY_SYNC_CHANNEL_NAME);
        }
        _therapySyncChannel.postMessage(payload);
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

  // --- config/fallbacks ---
  const API_URL = window.location.pathname;
  const FALLBACK_PROCURED = [{ name: 'IP Pharmacy' }, { name: 'Kashaya room' }];
  const FALLBACK_OIL = [{ name: 'Dhara' }, { name: 'Pizichil' }, { name: 'Head' }];
  const FALLBACK_SLOTS = [
    { start_time: '06:30', is_vamanam_slot: true, is_vasthi_slot: false },
    { start_time: '08:30', is_vamanam_slot: false, is_vasthi_slot: true },
    { start_time: '10:00', is_vamanam_slot: false, is_vasthi_slot: false },
    { start_time: '11:30', is_vamanam_slot: false, is_vasthi_slot: false },
    { start_time: '14:30', is_vamanam_slot: false, is_vasthi_slot: false },
    { start_time: '16:00', is_vamanam_slot: false, is_vasthi_slot: false },
    { start_time: '17:30', is_vamanam_slot: false, is_vasthi_slot: false }
  ];

  // --- helpers ---
  function ajax(params) {
    const url = API_URL + '?' + $.param(params);
    return fetch(url).then(r => { if (!r.ok) throw new Error('Network'); return r.json(); });
  }
  function esc(s) { return String(s || ''); }
  function getDateRange(from, to) { const out = []; let cur = new Date(from + 'T00:00:00'), end = new Date(to + 'T00:00:00'); while (cur <= end) { out.push(cur.toISOString().slice(0, 10)); cur.setDate(cur.getDate() + 1); } return out; }
  function getCookie(name) { let v = document.cookie.match('(^|;)\\s*' + name + '\\s*=\\s*([^;]+)'); return v ? v.pop() : ''; }
  function toYYYYMMDD(d) {
    if (!d) return '';
    const s = String(d).trim();
    // Support YYYY-MM-DD, YYYY/MM/DD, DD-MM-YYYY, DD/MM/YYYY
    const ymd = s.match(/^(\d{4})[/-](\d{1,2})[/-](\d{1,2})/);
    if (ymd) return `${ymd[1]}-${String(ymd[2]).padStart(2, '0')}-${String(ymd[3]).padStart(2, '0')}`;
    const dmy = s.match(/^(\d{1,2})[/-](\d{1,2})[/-](\d{4})/);
    if (dmy) return `${dmy[3]}-${String(dmy[2]).padStart(2, '0')}-${String(dmy[1]).padStart(2, '0')}`;
    // Handle ISO strings with time
    if (s.includes('T')) return s.split('T')[0];
    if (s.length >= 10 && s.includes('-')) return s.slice(0, 10);
    return s;
  }

  function parseUsageInput(s) {
    if (!s) return [];
    if (Array.isArray(s)) return s;
    const str = String(s);
    return str.split(',').map(u => u.trim()).filter(Boolean);
  }

  function buildUsageTextFromData(u) {
    if (!u) return '';
    if (Array.isArray(u)) return u.join(', ');
    return String(u);
  }

  // Load UnitNo options from master table
  function loadUnitNumbers() {
    fetch('/unit_numbers/')
      .then(response => response.json())
      .then(data => {
        const $unitSelect = $('#item-builder-uno');
        $unitSelect.find('option').not(':first').remove(); // Keep first option
        if (data.units && data.units.length > 0) {
          data.units.forEach(unit => {
            $unitSelect.append(`<option value="${unit.unit_name}">${unit.unit_name}</option>`);
          });
        }
      })
      .catch(error => {
        console.error('Error loading unit numbers:', error);
      });
  }

  // --- DOM refs ---
  const $patientSelect = $('#header-patient-select');
  const $therapySelect = $('#therapy-select'), $slotSelect = $('#slot-select'), $fromDate = $('#from-date-input'), $toDate = $('#to-date-input'), $daysInput = $('#days-input');
  const $vamanamTimingGroup = $('#vamanam-timing-group'), $vamanamTimingSelect = $('#vamanam-timing-select');
  const $wheelchairSelect = $('#wheelchair-select');
  const $vipSelect = $('#vip-select');
  const $bathingTherapistsGroup = $('#bathing-therapists-group');
  const $bathingTherapistsCount = $('#bathing-therapists-count');
  const $bathingTherapistsNote = $('#bathing-therapists-disabled-note');

  function getSelectedTherapyData() {
    try {
      const selData = $therapySelect.select2('data');
      if (selData && selData.length > 0 && selData[0].id) {
        return selData[0];
      }
    } catch (e) { /* Select2 may not be initialized yet */ }
    const val = $therapySelect.val();
    if (val) {
      return $therapySelect.find('option:selected').data('data') || null;
    }
    return null;
  }

  function getSelectedTherapyRequiresBathing() {
    const th = getSelectedTherapyData();
    if (!th) return true;
    if (String(th.therapy_category || '').trim().toLowerCase() === 'nurse treatment') {
      return false;
    }
    if (th.bathing_required !== undefined && th.bathing_required !== null && String(th.bathing_required).trim() !== '') {
      return String(th.bathing_required).trim().toLowerCase() === 'yes';
    }
    return true;
  }

  function syncBathingTherapistsField(preferredCount) {
    const isWc = ($wheelchairSelect.val() === 'Yes');
    if (!isWc) {
      $bathingTherapistsGroup.slideUp(150).removeClass('opacity-75');
      $bathingTherapistsCount.prop('disabled', false).attr('placeholder', 'e.g. 2').removeAttr('title').val(1);
      $bathingTherapistsNote.hide();
      return;
    }

    $bathingTherapistsGroup.slideDown(150);
    if (!getSelectedTherapyRequiresBathing()) {
      $bathingTherapistsCount
        .prop('disabled', true)
        .val('')
        .attr('placeholder', 'Not required')
        .attr('title', 'Bathing therapists are not required for the selected treatment');
      $bathingTherapistsGroup.addClass('opacity-75');
      $bathingTherapistsNote.show();
      return;
    }

    $bathingTherapistsCount.prop('disabled', false).attr('placeholder', 'e.g. 2').removeAttr('title');
    $bathingTherapistsGroup.removeClass('opacity-75');
    $bathingTherapistsNote.hide();
    if (preferredCount !== undefined && preferredCount !== null && parseInt(preferredCount, 10) >= 1) {
      $bathingTherapistsCount.val(parseInt(preferredCount, 10));
    } else if (!$bathingTherapistsCount.val() || parseInt($bathingTherapistsCount.val(), 10) < 1) {
      $bathingTherapistsCount.val(1);
    }
  }

  function getEffectiveBathingTherapistsCount() {
    if ($wheelchairSelect.val() !== 'Yes') return 0;
    if ($bathingTherapistsCount.prop('disabled') || !getSelectedTherapyRequiresBathing()) return 0;
    return parseInt($bathingTherapistsCount.val(), 10) || 1;
  }

  $wheelchairSelect.on('change', function () {
    syncBathingTherapistsField();
  });

  $vipSelect.on('change', function () {
    const isVip = ($(this).val() === 'Yes');
    if (isVip) {
      $('#hdr-pat-vip-badge').show();
    } else {
      $('#hdr-pat-vip-badge').hide();
    }

    if (selectedPatient) {
      selectedPatient.is_vip = isVip;
      selectedPatient.vip_status = isVip ? 'Yes' : 'No';
      const regNo = selectedPatient.pat_reg_no || selectedPatient.pat_op_reg_no;
      if (regNo) {
        fetch('/api/update-patient-vip/', {
          method: 'POST',
          headers: {
            'Content-Type': 'application/json',
            'X-CSRFToken': getCookie('csrftoken') || ''
          },
          body: JSON.stringify({
            patient_reg_no: regNo,
            patient_name: selectedPatient.pat_name || '',
            is_vip: isVip
          })
        }).catch(err => console.error('Error updating VIP status:', err));
      }
    }
  });

  let cachedVamanamTimings = [];
  let vamanamSlotUnavailableMsg = '';
  const $vamanamTimingUnavailableMsg = $('#vamanam-timing-unavailable-msg');

  function getOrdinal(n) {
    const s = ["th", "st", "nd", "rd"], v = n % 100;
    return n + (s[(v - 20) % 10] || s[v] || s[0]);
  }

  function clearVamanamTimingUnavailable() {
    vamanamSlotUnavailableMsg = '';
    $vamanamTimingUnavailableMsg.hide().text('');
    $vamanamTimingSelect.prop('disabled', false);
  }

  function setVamanamTimingUnavailable(msg) {
    vamanamSlotUnavailableMsg = msg || 'Vamanam slot is not available for the selected date.';
    $vamanamTimingSelect.val('').prop('disabled', true);
    $vamanamTimingUnavailableMsg.text(vamanamSlotUnavailableMsg).show();
  }

  // Load Vamanam Timings options from master table
  function loadVamanamTimings() {
    return ajax({ action: 'vamanam_timings' })
      .then(resp => {
        if (resp && Array.isArray(resp.timings)) {
          cachedVamanamTimings = resp.timings;
          $vamanamTimingSelect.empty();
          resp.timings.forEach((item, index) => {
            const name = item.timing_name;
            const priority = item.display_order || (index + 1);
            const personLabel = getOrdinal(priority) + ' Person';
            $vamanamTimingSelect.append(`<option value="${name}" data-order="${priority}">${name} (Priority #${priority} - ${personLabel})</option>`);
          });
        }
      })
      .catch(error => {
        console.error('Error loading vamanam timings:', error);
      });
  }

  // Check Vamanam slot availability across [fromDate .. toDate] and auto-assign next free timing,
  // or block submission with a clear message if no Nth Vamanam timing slot is configured/available.
  function checkAndAutoAssignVamanamTiming(dateStr, toDateStr, excludeAllocationId, preferredTiming) {
    if (!dateStr) dateStr = _todayStr();
    const effectiveTo = (toDateStr && toDateStr >= dateStr) ? toDateStr : dateStr;
    const params = {
      action: 'vamanam_count_for_date',
      date: dateStr,
      to_date: effectiveTo
    };
    if (excludeAllocationId) {
      params.exclude_allocation_id = excludeAllocationId;
    }

    return ajax(params)
      .then(resp => {
        const count = (resp && typeof resp.count === 'number') ? resp.count : 0;
        const maxTimings = (resp && typeof resp.max_timings === 'number')
          ? resp.max_timings
          : (cachedVamanamTimings.length > 0 ? cachedVamanamTimings.length : $vamanamTimingSelect.find('option').length);

        let localCount = 0;
        if (Array.isArray(addedTherapies)) {
          addedTherapies.forEach(t => {
            if (excludeAllocationId && String(t.allocation_id || '') === String(excludeAllocationId)) {
              return;
            }
            const isVam = (t.therapy_code === 'THEB126') || !!t.is_vamanam || /vamanam|vamana/i.test(t.therapy_name || '');
            if (isVam && t.from_date && t.to_date && t.status !== 'cancelled') {
              // Overlap with [dateStr .. effectiveTo]
              if (t.from_date <= effectiveTo && t.to_date >= dateStr) {
                localCount++;
              }
            }
          });
        }
        const effectiveCount = Math.max(count, localCount);
        const isFull = Boolean(resp && resp.is_full) || (maxTimings >= 0 && effectiveCount >= maxTimings);

        if (isFull) {
          const nextOrd = (resp && resp.next_slot_ordinal) ? resp.next_slot_ordinal : getOrdinal(maxTimings + 1);
          const msg = (resp && resp.message)
            ? resp.message
            : `${nextOrd} Vamanam slot is not available for ${dateStr} (only ${maxTimings} Vamanam timing(s) configured).`;
          setVamanamTimingUnavailable(msg);
          return;
        }

        clearVamanamTimingUnavailable();

        // Keep preferred timing when editing an existing Vamanam allocation if valid
        if (preferredTiming && $vamanamTimingSelect.find(`option[value="${preferredTiming}"]`).length > 0) {
          $vamanamTimingSelect.val(preferredTiming);
          return;
        }

        // Prefer the first unused configured timing (handles cancellations cleanly)
        if (resp && Array.isArray(resp.available_timings) && resp.available_timings.length > 0) {
          const nextFree = resp.available_timings[0];
          if ($vamanamTimingSelect.find(`option[value="${nextFree}"]`).length > 0) {
            $vamanamTimingSelect.val(nextFree);
            return;
          }
        }

        // Fallback: assign by priority index (0 -> 1st, 1 -> 2nd, 2 -> 3rd, ...)
        if (cachedVamanamTimings && cachedVamanamTimings.length > effectiveCount) {
          const timingObj = cachedVamanamTimings[effectiveCount];
          if (timingObj && timingObj.timing_name) {
            $vamanamTimingSelect.val(timingObj.timing_name);
            return;
          }
        }

        if ($vamanamTimingSelect.find('option').length > effectiveCount) {
          $vamanamTimingSelect.val($vamanamTimingSelect.find('option').eq(effectiveCount).val());
        }
      })
      .catch(() => {
        clearVamanamTimingUnavailable();
        if ($vamanamTimingSelect.find('option').length > 0) {
          $vamanamTimingSelect.val($vamanamTimingSelect.find('option').eq(0).val());
        }
      });
  }

  // From date: allow today or future (no past dates), default to tomorrow
  function _todayStr() {
    const d = new Date();
    return d.getFullYear() + '-' + String(d.getMonth() + 1).padStart(2, '0') + '-' + String(d.getDate()).padStart(2, '0');
  }
  function _tomorrowStr() {
    const d = new Date();
    d.setDate(d.getDate() + 1);
    return d.getFullYear() + '-' + String(d.getMonth() + 1).padStart(2, '0') + '-' + String(d.getDate()).padStart(2, '0');
  }
  function _defaultFromDate() {
    return _tomorrowStr();
  }
  (function setFromDateMin() {
    const today = _todayStr();
    $fromDate.attr('min', today);
    $toDate.attr('min', today);
  })();
  const $therapyUsageInput = $('#therapy-usage-input');
  const $procuredSelect = $('#procured-select');
  const $itemBuilder = $('#item-builder-select'), $itemGroupsList = $('#item-groups-list');
  const $itemBuilderOilClass = $('#item-builder-oil-class');
  const $allocateBtn = $('#allocate-therapy-btn'), $updateBtn = $('#update-therapy-btn'), $clearBtn = $('#clear-form');
  const $therapiesTableBody = $('#therapies-table-body');

  const $cancelModal = $('#cancel-modal-backdrop'), $cancelFrom = $('#cancel-from'), $cancelTo = $('#cancel-to'), $cancelReason = $('#cancel-reason');
  const $cancelSubmitBtn = $('#cancel-submit'), $cancelCloseBtn = $('#cancel-modal-close'), $cancelModalInfo = $('#cancel-modal-info');

  const $statusModal = $('#status-modal-backdrop'), $statusDatesList = $('#status-dates-list'), $statusModalInfo = $('#status-modal-info');
  const $statusCloseBtn = $('#status-modal-close');

  const $resumeModal = $('#resume-modal-backdrop');
  const $resumeCloseBtn = $('#resume-modal-close');

  const $historyModal = $('#patient-history-modal-backdrop');
  const $historyList = $('#patient-history-list');
  const $historyInfo = $('#patient-history-info');

  // --- Confirmation Modal Logic ---
  const $confirmModal = $('#confirmation-modal-backdrop');
  const $confirmTitle = $('#confirmation-modal-title');
  const $confirmMessage = $('#confirmation-modal-message');
  const $confirmBtn = $('#confirmation-modal-confirm');
  const $confirmCancel = $('#confirmation-modal-cancel');
  let onConfirmAction = null;

  function showConfirm(title, message, btnText, callback) {
    $confirmTitle.text(title);
    $confirmMessage.html(message.replace(/\n/g, '<br>'));
    $confirmBtn.text(btnText);
    onConfirmAction = callback;
    $confirmModal.show();
  }

  $confirmCancel.on('click', function () {
    $confirmModal.hide();
    onConfirmAction = null;
  });

  $confirmBtn.on('click', function () {
    if (onConfirmAction) onConfirmAction();
    $confirmModal.hide();
    onConfirmAction = null;
  });

  // --- state ---
  let itemGroups = [];
  let addedTherapies = [];
  let bookings = []; // local cache mapping of bookings (keeps UI responsive)
  let editTherapyIndex = null;
  let viewingStatusTherapyIndex = null;
  let cancelingTherapyIndex = null;
  let resumingTherapyIndex = null;
  let selectedPatient = null;
  let therapyActionById = {};
  let editTherapyBaseline = null;
  // Track insertion index for item groups to preserve order during edits
  let editingGroupInsertionIndex = null;

  function canonicalTherapyKey(t) {
    if (!t) return '';
    const raw = (t.allocation_id != null && String(t.allocation_id).trim() !== '') ? t.allocation_id : t.id;
    if (raw == null || String(raw).trim() === '') return '';
    const s = String(raw).trim();
    if (s === 'undefined' || s === 'null') return '';
    return s;
  }

  // Track the last action performed on each therapy so we can color-code rows
  // This in-memory dict is only used as an immediate-session override (e.g. right after an
  // edit action so the row turns yellow before the page re-fetches from the DB).
  function rememberTherapyAction(id, action) {
    if (!id) return;
    const key = String(id).trim();
    if (!key || key === 'undefined' || key === 'null') return;
    therapyActionById[key] = action;
  }

  // Derive the row colour action from DB-persisted timestamps (today only).
  // Colors: Added -> Blue, Updated (today) -> Yellow, Resumed (today) -> Green, Cancelled (today) -> Red.
  function deriveTherapyActionFromDB(t) {
    const todayStr = _todayStr();

    function dateOf(ts) {
      if (!ts || ts === 'null') return null;
      return String(ts).slice(0, 10);
    }
    function tsMs(ts) {
      if (!ts || ts === 'null') return 0;
      const ms = new Date(ts).getTime();
      return isNaN(ms) ? 0 : ms;
    }

    const todayIsCancelled = (t.today_is_cancelled !== undefined)
      ? Boolean(t.today_is_cancelled)
      : !!(t.cancelled_date_from && t.cancelled_date_to &&
           t.cancelled_date_from !== 'null' && t.cancelled_date_to !== 'null' &&
           todayStr >= t.cancelled_date_from && todayStr <= t.cancelled_date_to);
    const todayIsResumed = (t.today_is_resumed !== undefined)
      ? Boolean(t.today_is_resumed)
      : (!todayIsCancelled && !!(t.resumed_at && t.resumed_at !== 'null' && dateOf(t.resumed_at) === todayStr));

    const resumeMs = todayIsResumed ? tsMs(t.resumed_at) : 0;
    const rawCancelMs = tsMs(t.cancelled_at);
    const rawResumeMs = tsMs(t.resumed_at);
    const upMs = tsMs(t.updated_at);
    const crMs = tsMs(t.created_at);
    const saveFromCancelOrResume =
      (rawCancelMs > 0 && Math.abs(upMs - rawCancelMs) <= 2000) ||
      (rawResumeMs > 0 && Math.abs(upMs - rawResumeMs) <= 2000);
    const updatedToday = !!(
      dateOf(t.updated_at) === todayStr &&
      upMs > 0 && crMs > 0 &&
      (upMs - crMs) > 10000 &&
      !saveFromCancelOrResume
    );

    // 1. Today's date is cancelled -> Red
    if (todayIsCancelled) {
      return 'cancelled';
    }

    // 2. Today's date was resumed today (unless meaningfully edited afterwards today) -> Green
    if (todayIsResumed && (!updatedToday || (upMs - resumeMs) <= 2000)) {
      return 'resumed';
    }

    // 3. Updated today with actual changes (save timestamp > 10s after creation) -> Yellow
    if (updatedToday) {
      return 'updated';
    }

    // 4. Added / Active (Default: Blue)
    return 'added';
  }

  function decorateTherapyList(list) {
    return (list || []).map(t => {
      const thKey = canonicalTherapyKey(t);
      const sessionOverride = thKey ? (therapyActionById[thKey] || '') : '';

      // DB-derived action (persistent, survives navigation)
      const dbDerived = deriveTherapyActionFromDB(t);

      // Session wins for immediate feedback, but stale 'added' must not hide cancel/resume
      let action = sessionOverride || dbDerived;
      if (sessionOverride === 'added' && (dbDerived === 'cancelled' || dbDerived === 'resumed')) {
        action = dbDerived;
      }
      if (sessionOverride === 'updated' && dbDerived === 'cancelled') {
        action = dbDerived;
      }
      return { ...t, last_action: action };
    });
  }

  // Patient search with auto-fill functionality
  let searchTimeout;
  let initialPatientsLoaded = false;

  // Tab switching functionality
  $('.search-tab-btn').on('click', function () {
    const tab = $(this).data('tab');

    // Update active tab
    $('.search-tab-btn').removeClass('active').css({
      'border-bottom-color': 'transparent',
      'color': 'var(--text-medium)'
    });
    $(this).addClass('active').css({
      'border-bottom-color': 'var(--primary)',
      'color': 'var(--primary)'
    });

    // Show/hide tab content
    $('.search-tab-content').hide();
    if (tab === 'name-reg') {
      $('#name-reg-search-tab').show();
      $('#header-patient-select').focus();
    } else if (tab === 'room') {
      $('#room-search-tab').show();
      $('#header-room-search').focus();
      $('#search-results').hide();
    }
  });

  // Show 10 active patients when search box is focused/clicked (Name/Reg No search)
  $('#header-patient-select').on('focus', function () {
    const query = $(this).val().trim();
    // If search box is empty, show 10 active patients
    if (query.length === 0 && !initialPatientsLoaded) {
      searchPatients('', true); // true = initial load (show 10 patients)
      initialPatientsLoaded = true;
    }
  });

  $('#header-patient-select').on('input', function () {
    const query = $(this).val().trim();

    clearTimeout(searchTimeout);

    // If query is cleared, show initial 10 again
    if (query.length === 0) {
      if (initialPatientsLoaded) {
        searchPatients('', true);
      } else {
        $('#search-results').hide();
      }
      return;
    }

    // Filter as user types (no minimum character restriction)
    searchTimeout = setTimeout(() => {
      searchPatients(query, false); // false = filtered search
      initialPatientsLoaded = false; // Reset flag when filtering
    }, 300);
  });

  // Room number search functionality
  $('#search-room-btn').on('click', function () {
    const roomNumber = $('#header-room-search').val().trim();
    if (!roomNumber) {
      alert('Please enter a room number');
      return;
    }
    searchPatientsByRoom(roomNumber);
  });

  // Allow Enter key to trigger room search
  $('#header-room-search').on('keypress', function (e) {
    if (e.which === 13) {
      e.preventDefault();
      $('#search-room-btn').click();
    }
  });

  // Clear room search
  $('#clear-room-btn').on('click', function () {
    $('#header-room-search').val('');
    $('#search-results').hide();
  });

  // Function to search patients by room number
  function searchPatientsByRoom(roomNumber) {
    $('#search-results').html('<div style="padding:10px;color:#666;">Searching...</div>').show();

    fetch('/authentication/api/search-patients-by-room/?room=' + encodeURIComponent(roomNumber))
      .then(response => response.json())
      .then(data => {
        const patients = data.patients || [];
        displaySearchResults(patients);
      })
      .catch(error => {
        console.error('Room search error:', error);
        $('#search-results').html('<div style="padding:10px;color:#d9534f;">Error searching patients by room number</div>').show();
      });
  }

  function searchPatients(query, isInitialLoad = false) {
    // isInitialLoad: true = show 10 active patients, false = filter based on query
    // For initial load, pass empty query with a flag
    const url = isInitialLoad
      ? '/authentication/api/search-patients/?q=&initial=true'
      : '/authentication/api/search-patients/?q=' + encodeURIComponent(query);

    fetch(url)
      .then(response => response.json())
      .then(data => {
        // Handle both response formats: {patients: [...]} or [...]
        const patients = data.patients || data || [];
        displaySearchResults(patients);
      })
      .catch(error => {
        console.error('Search error:', error);
        $('#search-results').html('<div style="padding:10px;color:#d9534f;">Error searching patients</div>').show();
      });
  }

  function displaySearchResults(patients) {
    const resultsContainer = $('#search-results');
    resultsContainer.empty();

    if (patients.length === 0) {
      resultsContainer.html('<div style="padding:10px;color:#666;">No patients found</div>').show();
      return;
    }

    patients.forEach(patient => {
      // Handle both field name formats: pat_reg_no/registration_number, pat_name/patient_name
      const regNo = patient.pat_reg_no || patient.registration_number;
      const patName = patient.pat_name || patient.patient_name;
      const patientType = patient.patient_type || (patient.source === 'IP' ? 'IP' : 'OP');
      const roomNo = patient.room_number || patient.pat_room_no || null;

      const resultItem = $(`
        <div style="padding:10px;border-bottom:1px solid #eee;cursor:pointer;" class="search-result-item" data-reg-no="${regNo}">
          <div style="display:flex;justify-content:space-between;align-items:center;">
            <div>
              <strong>${patName || 'Unknown'}</strong>
              <div style="font-size:0.9em;color:#666;margin-top:2px;">
                Reg: ${regNo}${roomNo ? ' | Room: ' + roomNo : ''}
              </div>
            </div>
            <div>
              ${patientType === 'IP' ? '<span style="background:#007bff;color:white;padding:2px 6px;border-radius:3px;font-size:0.8em;">IP</span>' : '<span style="background:#28a745;color:white;padding:2px 6px;border-radius:3px;font-size:0.8em;">OP</span>'}
            </div>
          </div>
        </div>
      `);
      resultsContainer.append(resultItem);
    });

    resultsContainer.show();
  }

  // Handle patient selection
  $(document).on('click', '.search-result-item', function () {
    const regNo = $(this).data('reg-no');
    loadPatientDetails(regNo);
  });

  // Hide search results when clicking outside
  $(document).on('click', function (e) {
    if (!$(e.target).closest('#header-patient-select, #header-room-search, #search-results, #search-room-btn').length) {
      $('#search-results').hide();
    }
  });

  function loadPatientDetails(regNo) {
    $('#search-results').hide();

    fetch('/get-patient-details/?pat_reg_no=' + encodeURIComponent(regNo))
      .then(response => response.json())
      .then(data => {
        if (data.pat_name) {
          selectedPatient = data;
          populatePatientInfo(selectedPatient);
        } else {
          alert('Patient details not found');
        }
      })
      .catch(error => {
        console.error('Error loading patient details:', error);
        alert('Error loading patient details');
      });
  }

  function updatePatientAvatar(patient) {
    if (!patient) {
      $('#patient-avatar').text('?').css('background', '#6c757d');
      return;
    }

    const name = patient.pat_name || '';
    const initials = name.split(' ').map(n => n[0]).join('').toUpperCase().substring(0, 2);
    $('#patient-avatar').text(initials || '?');

    // Set VIP status badge
    if (patient.vip_status && patient.vip_status.toLowerCase() === 'yes') {
      $('#hdr-pat-vip-badge').show();
    } else {
      $('#hdr-pat-vip-badge').hide();
    }

    // Set IP/OP status badge
    if (patient.patient_type === 'IP') {
      $('#hdr-pat-ip-badge').show();
    } else {
      $('#hdr-pat-ip-badge').hide();
    }

    // Update patient info fields with bold/highlighted styling
    const regNo = patient.pat_reg_no || patient.pat_op_reg_no || '—';
    const room = patient.pat_room_no || '—';
    const age = patient.pat_age || '—';
    const gender = patient.pat_sex || '—';
    const type = patient.patient_type || '—';
    const treatingDoctor = patient.doctor_name || '—';

    $('#hdr-pat-reg').html(`<strong style="font-weight: bold; color: var(--primary);">${regNo}</strong>`);
    $('#hdr-pat-room').html(`<strong style="font-weight: bold; color: var(--primary);">${room}</strong>`);
    $('#hdr-pat-age').html(`<strong style="font-weight: bold; color: var(--primary);">${age}</strong>`);
    $('#hdr-pat-gender').html(`<strong style="font-weight: bold; color: var(--primary);">${gender}</strong>`);
    $('#hdr-pat-type').html(`<strong style="font-weight: bold; color: var(--primary);">${type}</strong>`);
    $('#hdr-pat-doctor').empty().append($('<strong style="font-weight: bold; color: var(--primary);"></strong>').text(treatingDoctor));
  }

  function populatePatientInfo(patient) {
    // ALWAYS clear form completely whenever a patient is loaded
    // This ensures all fields are empty and fresh, like a page refresh

    // Complete reset - clear everything
    editTherapyIndex = null;
    cancelingTherapyIndex = null;
    resumingTherapyIndex = null;
    resumingTherapyIndex = null;
    viewingStatusTherapyIndex = null;
    pendingSlotValue = null;
    editingGroupInsertionIndex = null;
    // Clear remembered actions when switching patients to avoid stale data
    therapyActionById = {};

    // Close any open modals
    $cancelModal.hide();
    $resumeModal.hide();
    $statusModal.hide();

    // Clear all form fields completely
    $('#form-title').text('Create New Therapy');
    $therapySelect.val(null).trigger('change').prop('disabled', false);
    $slotSelect.val('').prop('disabled', false);
    $('#ext-int-select').val('').prop('value', '');
    updateSlotRequirement();
    // Set from date: tomorrow after 5:30 PM, otherwise today
    var _defDate = _defaultFromDate();
    $fromDate.val(_defDate).prop('value', _defDate).prop('disabled', false);
    $toDate.val('').prop('value', '').prop('disabled', false);
    $daysInput.val('').prop('value', '');
    $therapyUsageInput.val('').prop('value', '');

    // Clear procured select
    $procuredSelect.val('').prop('value', '');
    if ($procuredSelect.hasClass('select2-hidden-accessible')) {
      $procuredSelect.trigger('change');
    }

    // Clear item builder fields
    if ($itemBuilder.hasClass('select2-hidden-accessible')) {
      $itemBuilder.val(null).trigger('change');
    } else {
      $itemBuilder.val(null);
    }
    $('#item-builder-dosage').val('').prop('value', '');
    $('#item-builder-uno').val('').prop('value', '');
    $itemBuilderOilClass.val('').prop('value', '');
    if ($itemBuilderOilClass.hasClass('select2-hidden-accessible')) {
      $itemBuilderOilClass.trigger('change');
    }

    // Clear item groups
    itemGroups = [];
    renderItemGroups();

    // Reset buttons
    $allocateBtn.show();
    $updateBtn.hide();

    // Clear therapies and bookings - will be reloaded for new patient
    therapyActionById = {};
    addedTherapies = [];
    bookings = [];

    selectedPatient = patient; // Store patient globally
    // Set wheelchair patient select based on selected patient's status
    const isWc = !!(patient && (patient.is_wheelchair === true || patient.is_wheelchair === 'Yes'));
    $wheelchairSelect.val(isWc ? 'Yes' : 'No').trigger('change');

    // Set VIP patient select based on selected patient's status
    const isVip = !!(patient && (patient.is_vip === true || patient.is_vip === 'Yes' || (patient.vip_status && patient.vip_status.toLowerCase() === 'yes')));
    $vipSelect.val(isVip ? 'Yes' : 'No').trigger('change');

    $('#header-patient-select').val(patient.pat_reg_no || patient.pat_op_reg_no);
    // Make patient name bold/highlighted
    $('#hdr-pat-name').html(`<strong style="font-weight: bold; color: var(--primary);">${patient.pat_name || 'Unknown'}</strong>`);
    updatePatientAvatar(patient);

    // Clear therapy select to refresh with new patient type filter
    if ($therapySelect.length) {
      $therapySelect.val(null).trigger('change');
    }

    // Load patient therapies - this will refresh the entire therapy list
    // Use pat_reg_no consistently (or pat_op_reg_no if pat_reg_no doesn't exist)
    const patientRegNo = selectedPatient.pat_reg_no || selectedPatient.pat_op_reg_no;
    ajax({ action: 'patient_therapies', patient_reg_no: patientRegNo }).then(list => {
      // Completely replace therapies list with new patient's data
      addedTherapies = decorateTherapyList(list);
      // If any existing therapy is marked wheelchair, preserve Yes
      if (addedTherapies.some(t => t.is_wheelchair)) {
        $wheelchairSelect.val('Yes').trigger('change');
      }
      // If any existing therapy is marked VIP, preserve Yes
      if (addedTherapies.some(t => t.is_vip)) {
        $vipSelect.val('Yes').trigger('change');
      }
      bookings = [];
      addedTherapies.forEach((t, idx) => {
        if (t.from_date && t.to_date) getDateRange(t.from_date, t.to_date).forEach(d => bookings.push({ id: Math.random().toString(36).slice(2, 9), allocation_id: t.allocation_id || t.allocation_id || t.allocation_id, therapyIndex: idx, date: d, slot: t.slot || '', room: t.room || '', therapist: t.therapist || '', status: 'scheduled' }));
      });
      renderAll();
    }).catch(() => {
      // On error, still render to show empty state
      therapyActionById = {};
      addedTherapies = [];
      bookings = [];
      renderAll();
    });
  }

  // Clear patient selection functionality
  function clearPatientSelection() {
    selectedPatient = null;
    $wheelchairSelect.val('No').trigger('change');
    $vipSelect.val('No').trigger('change');
    syncBathingTherapistsField(1);
    $('#header-patient-select').val('');
    $('#hdr-pat-name').text('No patient selected');
    updatePatientAvatar(null);
    $('#hdr-pat-vip-badge').hide();
    $('#hdr-pat-ip-badge').hide();
    $('#hdr-pat-reg').html('—');
    $('#hdr-pat-room').html('—');
    $('#hdr-pat-age').html('—');
    $('#hdr-pat-gender').html('—');
    $('#hdr-pat-type').html('—');
    $('#hdr-pat-doctor').html('—');
    therapyActionById = {};
    addedTherapies = [];
    bookings = [];
    renderAll();
  }

  // Clear button event handler
  $('#clear-patient-btn').on('click', function () {
    clearPatientSelection();
    $('#search-results').hide();
  });

  // --- Patient history (live Scheduling + local Bookings + PatientHistory fallback) ---
  function escapeHistoryHtml(val) {
    return String(val == null ? '' : val)
      .replace(/&/g, '&amp;')
      .replace(/</g, '&lt;')
      .replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;')
      .replace(/'/g, '&#39;');
  }

  function openPatientHistoryModal() {
    if (!selectedPatient) {
      alert('Please select a patient first.');
      return;
    }
    const regNo = selectedPatient.pat_reg_no || selectedPatient.pat_op_reg_no;
    if (!regNo) {
      alert('Patient registration number is missing.');
      return;
    }

    $historyInfo.text(`Loading history for Reg No: ${regNo} ...`);
    $historyList.html('<div style="padding:10px;color:#666;">Loading...</div>');
    $historyModal.css('display', 'flex');

    fetch('/patient-history/?pat_reg_no=' + encodeURIComponent(regNo))
      .then(resp => {
        const ct = resp.headers.get('content-type') || '';
        if (!ct.includes('application/json')) {
          throw new Error(resp.ok ? 'Invalid server response. Please refresh and try again.' : `Server error (${resp.status}).`);
        }
        return resp.json().then(body => {
          if (!resp.ok) {
            throw new Error((body && body.error) || `Server error (${resp.status}).`);
          }
          return body;
        });
      })
      .then(data => {
        const history = (data && data.history) || [];
        if (!history.length) {
          $historyInfo.text(`No treatment history found for Reg No: ${regNo}.`);
          $historyList.html('<div style="padding:10px;color:#666;">No history records found.</div>');
          return;
        }

        const patName = history[0].pat_name || selectedPatient.pat_name || '';
        const prevDoaSuffix = data.previous_doa ? ` | Previous DOA: ${data.previous_doa}` : '';
        $historyInfo.text(`History for ${patName} (Reg No: ${regNo})${prevDoaSuffix}`);

        // Sort by date DESC (Latest first)
        history.sort((a, b) => {
          return new Date(b.date || '') - new Date(a.date || '');
        });

        // Grouping: If Date and Treatment are same, combine therapists
        const grouped = [];
        const seen = new Map();

        history.forEach(item => {
          const rawTreatment = String(item.treatment || '').trim() || '—';
          const rawThName = String(item.therapist_name || '').trim();
          const isBathing = rawTreatment.startsWith('*') || rawThName.endsWith('*');
          const cleanedTreatment = rawTreatment.startsWith('*') ? rawTreatment.substring(1).trim() : rawTreatment;
          const thName = rawThName.replace(/\*+$/, '').trim();
          const thCode = String(item.therapist_code || '').trim();

          const key = `${item.date}_${cleanedTreatment}`;
          let fullTh = '';
          if (thName && thCode) {
            fullTh = `${thName} (${thCode})`;
          } else if (thName) {
            fullTh = thName;
          } else if (thCode) {
            fullTh = thCode;
          } else {
            fullTh = '—';
          }

          if (isBathing && fullTh !== '—') {
            fullTh = `*${fullTh}`;
          }

          if (seen.has(key)) {
            const group = seen.get(key);
            if (fullTh !== '—' && !group.therapists.includes(fullTh)) {
              if (group.therapists.length === 1 && group.therapists[0] === '—') {
                group.therapists = [fullTh];
              } else {
                group.therapists.push(fullTh);
              }
            }
          } else {
            const newGroup = {
              date: item.date,
              treatment: cleanedTreatment,
              therapists: [fullTh],
              room_no: item.room_no,
              t_room: item.t_room
            };
            seen.set(key, newGroup);
            grouped.push(newGroup);
          }
        });

        let tableHtml = `
          <table class="history-table">
            <thead>
              <tr>
                <th class="col-date">Date</th>
                <th class="col-treatment">Treatment</th>
                <th class="col-therapist">Therapist(s)</th>
                <th class="col-room">Patient Room</th>
                <th class="col-troom">Treatment Room</th>
              </tr>
            </thead>
            <tbody>
        `;

        grouped.forEach(row => {
          const displayDate = formatDate(row.date) || '—';
          const therapistList = row.therapists.join(', ');

          tableHtml += `
            <tr>
              <td><strong>${escapeHistoryHtml(displayDate)}</strong></td>
              <td>${escapeHistoryHtml(row.treatment || '—')}</td>
              <td>${escapeHistoryHtml(therapistList)}</td>
              <td>${escapeHistoryHtml(row.room_no || '—')}</td>
              <td>${escapeHistoryHtml(row.t_room || '—')}</td>
            </tr>
          `;
        });

        tableHtml += '</tbody></table>';
        $historyList.html(tableHtml);
      })
      .catch(err => {
        console.error('Error loading patient history:', err);
        $historyInfo.text('Error loading history.');
        $historyList.html(`<div style="padding:10px;color:#d9534f;">Error loading patient history: ${escapeHistoryHtml(err.message || 'Unknown error')}</div>`);
      });
  }

  $('#view-history-btn').on('click', function () {
    openPatientHistoryModal();
  });

  $('#patient-history-close').on('click', function () {
    $historyModal.hide();
  });

  // Close history modal when clicking outside the modal content
  $historyModal.on('click', function (e) {
    if (e.target === this) {
      $historyModal.hide();
    }
  });

  // Helper function to convert 24-hour time to 12-hour format
  function format12Hour(time24) {
    if (!time24) return '';
    const parts = String(time24).split(':');
    if (parts.length !== 2) return time24;
    let hours = parseInt(parts[0], 10);
    const minutes = parts[1];
    const period = hours >= 12 ? 'PM' : 'AM';
    hours = hours % 12;
    hours = hours ? hours : 12; // 0 should be 12
    return `${hours}:${minutes} ${period}`;
  }

  function formatStaffNames(staffList, isTherapist = true) {
    if (!Array.isArray(staffList) || staffList.length === 0) return '—';
    const names = staffList.map(entry => {
      if (!entry) return null;
      let rawName = '';
      let isBathing = false;
      if (typeof entry === 'string') {
        rawName = entry;
        const trimmed = rawName.trim();
        isBathing = trimmed.startsWith('*') || /\(bathing\)/i.test(trimmed);
      } else if (typeof entry === 'object') {
        rawName = entry.name || entry.code || '';
        isBathing = entry.is_bathing === true;
      }
      const cleaned = rawName.replace(/\(bathing\)/gi, '').replace(/^\*/, '').trim();
      if (!cleaned) return null;
      return (isTherapist && isBathing) ? `*${cleaned}` : cleaned;
    }).filter(Boolean);
    return names.length ? names.join(', ') : '—';
  }

  // --- init select2s ---
  $therapySelect.select2({
    placeholder: 'Search therapy (2+)',
    minimumInputLength: 2,
    ajax: {
      transport: function (p, s, f) {
        // Get patient type from selected patient
        const patientType = selectedPatient ? (selectedPatient.patient_type || 'IP') : '';
        ajax({ action: 'search_therapies', q: p.data.q, patient_type: patientType })
          .then(s)
          .catch(function (err) {
            console.error('Therapy search failed:', err);
            s([]);
          });
      },
      processResults: data => ({
        results: (data || []).map(t => ({
          id: t.therapy_code,
          text: t.therapy_name,
          therapy_name: t.therapy_name,
          therapy_code: t.therapy_code,
          therapy_category: t.therapy_category || '',
          total_no_of_therapist: t.total_no_of_therapist !== undefined ? t.total_no_of_therapist : 1,
          bathing_required: t.bathing_required || '',
          is_vamanam: !!t.is_vamanam,
          is_vasthi: !!t.is_vasthi,
          is_lepam: !!t.is_lepam
        }))
      }),
      cache: true
    }
  });

  // Function to update slots based on selected therapy (Vamanam vs Vasthi vs Normal) and difficulty
  function updateSlotsForTherapy() {
    const selectedTherapy = $therapySelect.select2('data');
    if (!selectedTherapy || selectedTherapy.length === 0) {
      $('#vamanam-slot-badge').hide();
      $('#vasthi-slot-badge').hide();
      $vamanamTimingGroup.hide();
      clearVamanamTimingUnavailable();
      // No therapy selected, show normal slots
      return populateSlots([], 'regular');
    }

    const therapy = selectedTherapy[0];
    const therapyCategory = (therapy.therapy_category || '').toLowerCase();
    const therapyName = therapy.therapy_name || therapy.text || '';
    const therapyCode = therapy.therapy_code || therapy.id || '';

    // Check if Vamanam treatment (recognized by code THEB126, name, or code)
    const isVamanam = (therapyCode === 'THEB126') ||
      !!therapy.is_vamanam ||
      /vamanam|vamana/i.test(therapyName) ||
      /vamanam|vamana/i.test(therapyCode);

    // Check if Vasthi treatment (exempt Mathra Vasthi THEB037)
    const isMathraVasthi = (therapyCode === 'THEB037') || /mathra\s*vasthi/i.test(therapyName);
    const isVasthi = !isMathraVasthi && (
      !!therapy.is_vasthi ||
      /vasthi|basti/i.test(therapyName) ||
      /vasthi|basti/i.test(therapyCode)
    );

    // Check if Lepam treatment (toggled in Therapy Master)
    const isLepam = !!therapy.is_lepam;

    if (isVamanam) {
      $('#vamanam-slot-badge').show();
      $('#vasthi-slot-badge').hide();
      $vamanamTimingGroup.show();
      const editAllocId = (editTherapyIndex !== null && addedTherapies[editTherapyIndex])
        ? addedTherapies[editTherapyIndex].allocation_id
        : null;
      checkAndAutoAssignVamanamTiming($fromDate.val() || _todayStr(), $toDate.val() || $fromDate.val() || _todayStr(), editAllocId);

      // Vamanam treatment: show 6:30 AM slot and automatically fill it
      return populateSlots([], 'vamanam_only').then(() => {
        let targetSlot = null;
        $slotSelect.find('option').each(function () {
          const val = $(this).val();
          if (normalizeSlotTime(val) === '06:30' || normalizeSlotTime(val) === '6:30') {
            targetSlot = val;
            return false;
          }
        });
        if (targetSlot) {
          $slotSelect.val(targetSlot);
        } else if ($slotSelect.find('option').length > 1) {
          $slotSelect.val($slotSelect.find('option').eq(1).val());
        }
      });
    } else if (isVasthi) {
      $('#vamanam-slot-badge').hide();
      $('#vasthi-slot-badge').show();
      $vamanamTimingGroup.hide();
      clearVamanamTimingUnavailable();
      // Vasthi treatment: show ONLY Vasthi slots (e.g. 8:30 AM)
      return populateSlots([], 'vasthi_only');
    } else {
      $('#vamanam-slot-badge').hide();
      $('#vasthi-slot-badge').hide();
      $vamanamTimingGroup.hide();
      clearVamanamTimingUnavailable();
      // Normal treatment: show slots (exclude Lepam-restricted slots dynamically if therapy is marked as Lepam)
      const excludeList = therapyCategory === 'hard' ? ['17:30', '11:30'] : [];
      return populateSlots(excludeList, isLepam ? 'regular_exclude_lepam' : 'regular');
    }
  }

  // Helper function to normalize slot time to HH:MM format
  function normalizeSlotTime(slotTime) {
    if (!slotTime) return '';
    const timeStr = String(slotTime).trim();
    if (!timeStr.includes(':')) return timeStr;
    const [hours, minutes] = timeStr.split(':');
    return `${hours.padStart(2, '0')}:${minutes}`;
  }

  // Known zero-therapist / internal therapy codes
  const KNOWN_INTERNAL_CODES = new Set([
    'THEB114', // Snehapaanam
    'THEB128', // Virechanam
    'THEB236', // Virechanam
    'THEB037', // Mathra Vasthi
    'THEB155', // NASYAM (NO TPT)
    'THEB210', // Uttaravasthi
    'THEB145', // Lepam(f)
    'THEB237', // Putapakam
    'THEB238', // Tharpanam
    'THEB226', // dhoopanam
    'THEB235', // jalouka
    'THEB225'  // kshalanam
  ]);

  // Helper function to check if the current therapy or selection is an internal treatment
  function isInternalTreatment(extraData) {
    const extIntVal = ($('#ext-int-select').val() || (extraData && extraData.ext_int) || '').trim().toLowerCase();
    if (extIntVal === 'internal') {
      return true;
    }
    const selectedTherapy = $therapySelect.select2('data');
    const th = (selectedTherapy && selectedTherapy.length > 0) ? selectedTherapy[0] : (extraData || null);
    if (th) {
      const code = String(th.therapy_code || th.id || '').trim().toUpperCase();
      const name = String(th.therapy_name || th.text || '').trim().toLowerCase();
      const category = String(th.therapy_category || '').trim().toLowerCase();

      if (category === 'internal' || category === 'nurse treatment') {
        return true;
      }
      if (code.startsWith('NT')) {
        return true;
      }
      if (KNOWN_INTERNAL_CODES.has(code)) {
        return true;
      }
      if (th.total_no_of_therapist !== undefined && Number(th.total_no_of_therapist) === 0) {
        return true;
      }
      if (/virechanam|snehapaan|snehapan|mathra\s*vasthi|matra\s*vasthi|uttaravasthi|uttara\s*vasthi|putapakam|tharpanam|tarpanam|jalouka|jalooka|kshalanam|dhoopanam|no\s*tpt/i.test(name)) {
        return true;
      }
    }
    return false;
  }

  // Update visual indicators and requirement state for the slot select element
  function updateSlotRequirement(extraData) {
    const isInternal = isInternalTreatment(extraData);
    $slotSelect.prop('required', !isInternal);
  }

  // Function to populate slots with optional exclusion list and Vamanam/Vasthi filtering
  function populateSlots(excludeSlots = [], slotMode = 'regular') {
    if (slotMode === true) slotMode = 'vamanam_only';
    if (slotMode === false) slotMode = 'regular';

    const params = { action: 'slots' };
    if (slotMode === 'vamanam_only') {
      params.filter_type = 'vamanam_only';
    } else if (slotMode === 'vasthi_only') {
      params.filter_type = 'vasthi_only';
    } else {
      params.filter_type = 'regular_only';
      if (slotMode === 'regular_exclude_lepam') {
        params.is_lepam = '1';
      }
    }

    return ajax(params).then(resp => {
      const slots = (resp && resp.slots) || resp || FALLBACK_SLOTS;
      $slotSelect.find('option').not(':first').remove();
      $slotSelect.find('option:first').text('-- Select --');
      (slots || FALLBACK_SLOTS).forEach(s => {
        const st = s.start_time || s.slot_time || s;
        const slotTime = typeof st === 'string' ? st : (st.strftime ? st.strftime('%H:%M') : String(st));

        // Normalize slot time to HH:MM format for comparison
        let normalizedSlotTime = normalizeSlotTime(slotTime);

        // Check if slot is a Vamanam slot (6:30 AM)
        const isVamSlot = (s.is_vamanam_slot === true || s.is_vamanam_slot === 'true' || s.is_vamanam_slot === 1 ||
          normalizedSlotTime === '06:30' || normalizedSlotTime === '6:30');

        // Check if slot is a Vasthi slot
        const isVasthiSlot = (s.is_vasthi_slot === true || s.is_vasthi_slot === 'true' || s.is_vasthi_slot === 1 ||
          normalizedSlotTime === '08:30' || normalizedSlotTime === '8:30');

        // Check if slot is restricted for Lepam treatments (configured in Slot Master)
        const isLepamRestrictedSlot = (s.is_lepam_restricted === true || s.is_lepam_restricted === 'true' || s.is_lepam_restricted === 1);

        if (slotMode === 'vamanam_only') {
          // Show ONLY Vamanam slots (6:30 AM)
          if (!isVamSlot) return;
        } else if (slotMode === 'vasthi_only') {
          // Show ONLY Vasthi slots
          if (!isVasthiSlot) return;
        } else {
          // Normal treatment: do not exclude 06:30; exclude 05:00 / 05:30 if present
          if (normalizedSlotTime === '05:00' || normalizedSlotTime === '05:30' || normalizedSlotTime === '5:00' || normalizedSlotTime === '5:30') return;
          if (slotMode === 'regular_exclude_lepam' && isLepamRestrictedSlot) return;
        }

        // Check if this slot should be excluded
        const shouldExclude = excludeSlots.some(exclude => {
          let normalizedExclude = normalizeSlotTime(exclude);
          return normalizedSlotTime === normalizedExclude;
        });

        if (!shouldExclude) {
          const displayText = format12Hour(slotTime);
          $slotSelect.append(`<option value="${slotTime}">${displayText}</option>`);
        }
      });
      return Promise.resolve(); // Return promise for chaining
    }).catch(() => {
      $slotSelect.find('option').not(':first').remove();
      $slotSelect.find('option:first').text('-- Select --');
      FALLBACK_SLOTS.forEach(s => {
        const st = s.start_time || s;
        const slotTime = typeof st === 'string' ? st : (st.strftime ? st.strftime('%H:%M') : String(st));
        let normalizedSlotTime = normalizeSlotTime(slotTime);

        const isVamSlot = (s.is_vamanam_slot === true || normalizedSlotTime === '06:30' || normalizedSlotTime === '6:30');
        const isVasthiSlot = (s.is_vasthi_slot === true || normalizedSlotTime === '08:30' || normalizedSlotTime === '8:30');

        if (slotMode === 'vamanam_only') {
          if (!isVamSlot) return;
        } else if (slotMode === 'vasthi_only') {
          if (!isVasthiSlot) return;
        } else {
          if (normalizedSlotTime === '05:00' || normalizedSlotTime === '05:30' || normalizedSlotTime === '5:00' || normalizedSlotTime === '5:30') return;
        }

        const shouldExclude = excludeSlots.some(exclude => {
          let normalizedExclude = normalizeSlotTime(exclude);
          return normalizedExclude === normalizedSlotTime;
        });

        if (!shouldExclude) {
          const displayText = format12Hour(slotTime);
          $slotSelect.append(`<option value="${slotTime}">${displayText}</option>`);
        }
      });
      return Promise.resolve(); // Return promise for chaining
    });
  }

  // Store the slot value that should be restored after slot repopulation (for edit mode)
  let pendingSlotValue = null;

  $('#ext-int-select').on('change', function () {
    updateSlotRequirement();
  });

  // Listen for therapy selection changes
  $therapySelect.on('change', function () {
    const currentVal = $slotSelect.val();
    const selData = $therapySelect.select2('data');
    if (selData && selData.length > 0) {
      const isInternal = isInternalTreatment();
      if (isInternal && !$('#ext-int-select').val()) {
        $('#ext-int-select').val('Internal');
      }
    }
    updateSlotRequirement();
    syncBathingTherapistsField();
    updateSlotsForTherapy().then(() => {
      // If there's a pending slot value (from edit mode), restore it after slots are populated
      if (pendingSlotValue) {
        setTimeout(() => {
          const normalizedPending = normalizeSlotTime(pendingSlotValue);
          let foundValue = null;

          // Try to find exact match
          let foundOption = $slotSelect.find(`option[value="${pendingSlotValue}"]`);
          if (foundOption.length > 0) {
            foundValue = foundOption.val();
          } else {
            // Try to find by normalized value
            $slotSelect.find('option').each(function () {
              const optionValue = $(this).val();
              if (optionValue && normalizeSlotTime(optionValue) === normalizedPending) {
                foundValue = optionValue;
                return false;
              }
            });
          }

          if (foundValue) {
            $slotSelect.val(foundValue);
          } else {
            $slotSelect.val('');
          }
          pendingSlotValue = null; // Clear after setting
        }, 50);
      } else if (currentVal) {
        // If the current slot is not among the newly populated options, clear it
        if (!$slotSelect.find(`option[value="${currentVal}"]`).length) {
          $slotSelect.val('');
        }
      }
    });
  });

  $itemBuilder.select2({
    placeholder: 'Search or type items (multi)',
    minimumInputLength: 0,
    tags: true,
    tokenSeparators: [','],
    ajax: {
      transport: function (p, s, f) {
        ajax({ action: 'search_items', q: p.data.q }).then(s).catch(function () { s({ results: [] }); });
      },
      processResults: data => ({ results: (data || []).map(i => ({ id: i.item_code, text: i.item_name, unit: (i.item_uom || '').trim() })) }),
      cache: true
    }
  });

  // Intercept Select2 Unselect (Item Removal from Group Builder)
  $itemBuilder.on('select2:unselecting', function (e) {
    // Removal of single item should NOT show confirmation popup
    const data = (e.params.args && e.params.args.data) || e.params.data;
    const itemId = data.id;

    // Manually remove item immediately
    let currentInfo = $itemBuilder.val() || [];
    if (!Array.isArray(currentInfo)) currentInfo = [currentInfo];
    const newValue = currentInfo.filter(x => x !== itemId);
    $itemBuilder.val(newValue).trigger('change');

    // Manually trigger update logic
    setTimeout(updateUnitFromSelectedItems, 0);
  });

  // Autofill unit from Item Master UOM when therapy item(s) are selected
  function updateUnitFromSelectedItems() {
    const selected = $itemBuilder.select2('data') || [];
    const units = selected.map(s => (s.unit || '').trim()).filter(Boolean);
    const uniqueUnits = [...new Set(units)];
    const $unitSelect = $('#item-builder-uno');
    if (uniqueUnits.length === 0) {
      $unitSelect.val('');
    } else if (uniqueUnits.length === 1) {
      const u = uniqueUnits[0];
      const hasOption = $unitSelect.find('option').filter(function () { return $(this).val() === u; }).length > 0;
      if (!hasOption) {
        $unitSelect.append($('<option></option>').attr('value', u).text(u));
      }
      $unitSelect.val(u);
    } else {
      $unitSelect.val('');
    }
  }
  $itemBuilder.on('select2:select select2:unselect', function () {
    setTimeout(updateUnitFromSelectedItems, 0);
  });

  // populate masters & slots with fallback
  function populateMasters() {
    ajax({ action: 'masters', type: 'procured' }).then(list => { $procuredSelect.empty().append('<option value="">-- Select --</option>'); (list || FALLBACK_PROCURED).forEach(p => $procuredSelect.append(new Option(p.name, p.name))); }).catch(() => { $procuredSelect.empty().append('<option value="">-- Select --</option>'); FALLBACK_PROCURED.forEach(p => $procuredSelect.append(new Option(p.name, p.name))); });
    // Populate Oil Class in item builder section
    ajax({ action: 'masters', type: 'oil' }).then(list => { $itemBuilderOilClass.empty().append('<option value="">-- Select --</option>'); (list || FALLBACK_OIL).forEach(o => $itemBuilderOilClass.append(new Option(o.name, o.name))); }).catch(() => { $itemBuilderOilClass.empty().append('<option value="">-- Select --</option>'); FALLBACK_OIL.forEach(o => $itemBuilderOilClass.append(new Option(o.name, o.name))); });
    // Use updateSlotsForTherapy to populate slots (respects therapy difficulty)
    updateSlotsForTherapy();
  }
  populateMasters();

  // Add Group
  $('#add-item-group-btn').on('click', function () {
    const selected = $itemBuilder.select2('data') || [];
    const dosage = $('#item-builder-dosage').val().trim();
    const uno = $('#item-builder-uno').val().trim();
    const oilClass = $itemBuilderOilClass.val() || ''; // Get Oil Class from item builder

    // Validate that at least one field is selected/filled
    const hasItems = selected && selected.length > 0;
    const hasDosage = dosage && dosage.length > 0;
    const hasUnit = uno && uno.length > 0;
    const hasOilClass = oilClass && oilClass.length > 0;

    // Check if all fields are empty
    if (!hasItems && !hasDosage && !hasUnit && !hasOilClass) {
      alert('Please select any field and add');
      return;
    }

    // Deduplicate items to ensure uniqueness within the group
    const uniqueItemsMap = new Map();
    if (selected && selected.length > 0) {
      selected.forEach(s => {
        if (!uniqueItemsMap.has(s.id)) {
          uniqueItemsMap.set(s.id, { item_code: s.id, item_name: s.text || s.id });
        }
      });
    }
    const items = Array.from(uniqueItemsMap.values());
    const grp = { id: Math.random().toString(36).slice(2, 9), items, dosage, uno, oil_class: oilClass };

    // If we are editing (insertion index is set), insert at that position
    if (editingGroupInsertionIndex !== null && editingGroupInsertionIndex >= 0 && editingGroupInsertionIndex <= itemGroups.length) {
      itemGroups.splice(editingGroupInsertionIndex, 0, grp);
      editingGroupInsertionIndex = null; // Reset after insertion
    } else {
      itemGroups.push(grp);
    }

    $itemBuilder.val(null).trigger('change');
    $('#item-builder-dosage').val('');
    $('#item-builder-uno').val('');
    $itemBuilderOilClass.val(''); // Clear Oil Class after adding
    renderItemGroups();
  });

  function renderItemGroups() {
    $itemGroupsList.empty();
    if (!itemGroups.length) {
      $itemGroupsList.html(`
        <div class="empty-state" style="padding:20px;">
          <i class="fas fa-pills"></i>
          <p>No therapy items added yet</p>
        </div>
      `);
      return;
    }
    itemGroups.forEach((g, i) => {
      const itemsHtml = g.items && g.items.length > 0 ? g.items.map(it => `<span class="tag">${esc(it.item_name)}</span>`).join(' ') : '<span class="tag" style="color:#999;">No items</span>';
      const $div = $(`
        <div style="padding:12px;border:1px solid var(--border-light);margin-bottom:12px;border-radius:8px;display:flex;justify-content:space-between;align-items:center;background:white;">
          <div style="flex:1;">
            <div style="font-weight:600;color:var(--text-dark);margin-bottom:6px;">Group ${i + 1}</div>
            <div style="margin-bottom:6px;">${itemsHtml}</div>
            <div class="small-muted">Dosage: ${esc(g.dosage || '—')} • UNO: ${esc(g.uno || '—')} • Oil Class: ${esc(g.oil_class || '—')}</div>
          </div>
          <div>
            <button class="edit-group action-btn btn btn-outline" data-id="${g.id}" style="margin-right:6px;">
              <i class="fas fa-edit"></i> Edit
            </button>
            <button class="remove-group action-btn btn btn-danger" data-id="${g.id}">
              <i class="fas fa-trash"></i> Remove
            </button>
          </div>
        </div>
      `);
      $itemGroupsList.append($div);
    });
  }

  $itemGroupsList.on('click', '.remove-group', function (e) {
    e.preventDefault();
    const id = $(this).data('id');
    showConfirm(
      "Confirm Group Removal",
      "Are you sure you want to remove this entire group and all its medicines?\nThis action cannot be undone.",
      "Yes, Remove Group",
      function () {
        itemGroups = itemGroups.filter(g => g.id !== id);
        renderItemGroups();
      }
    );
  });

  $itemGroupsList.on('click', '.edit-group', function () {
    const id = $(this).data('id');
    const index = itemGroups.findIndex(x => x.id === id);
    if (index === -1) return;
    const g = itemGroups[index];

    // Store index to preserve order
    editingGroupInsertionIndex = index;

    $itemBuilder.val(null).trigger('change');
    const codesToSelect = [];
    g.items.forEach(it => {
      // Check if option already exists to prevent duplicates
      let exists = false;
      $itemBuilder.find('option').each(function () {
        if ($(this).val() == it.item_code) {
          exists = true;
          return false; // break
        }
      });

      if (!exists) {
        // Create unselected option first
        const opt = new Option(it.item_name, it.item_code, false, false);
        $itemBuilder.append(opt);
      }
      codesToSelect.push(it.item_code);
    });
    // Set values and trigger change to update selection
    $itemBuilder.val(codesToSelect).trigger('change');
    $('#item-builder-dosage').val(g.dosage || '');
    $('#item-builder-uno').val(g.uno || '');
    // Set Oil Class in item builder
    $itemBuilderOilClass.val(g.oil_class || '');

    // Use splice to remove proper index
    itemGroups.splice(index, 1);
    renderItemGroups();
  });

  // Auto-calculate To Date from From Date and Days
  function calcToDate() {
    const fromDate = $fromDate.val();
    const days = parseInt($daysInput.val()) || 0;

    if (!fromDate || days <= 0) {
      $toDate.val('');
      return;
    }

    const from = new Date(fromDate);
    if (isNaN(from.getTime())) {
      $toDate.val('');
      return;
    }

    // Calculate end date: from date + (days - 1) since the from date is day 1
    const to = new Date(from);
    to.setDate(to.getDate() + (days - 1));

    // Format as YYYY-MM-DD
    const year = to.getFullYear();
    const month = String(to.getMonth() + 1).padStart(2, '0');
    const day = String(to.getDate()).padStart(2, '0');
    $toDate.val(`${year}-${month}-${day}`);
  }

  // Calculate days from From Date and To Date (backward compatibility)
  function calcDays() {
    const f = $fromDate.val(), t = $toDate.val();
    if (!f || !t) {
      $daysInput.val('');
      return;
    }
    const fd = new Date(f), td = new Date(t);
    if (fd <= td)
      $daysInput.val(Math.ceil((td.getTime() - fd.getTime()) / (1000 * 60 * 60 * 24)) + 1);
    else
      $daysInput.val('');
  }

  function _refreshVamanamTimingIfSelected() {
    const selectedTherapy = $therapySelect.select2('data');
    if (selectedTherapy && selectedTherapy.length > 0) {
      const therapy = selectedTherapy[0];
      const isVam = (therapy.id === 'THEB126' || therapy.therapy_code === 'THEB126') ||
        !!therapy.is_vamanam ||
        /vamanam|vamana/i.test(therapy.therapy_name || therapy.text || '');
      if (isVam) {
        const editAllocId = (editTherapyIndex !== null && addedTherapies[editTherapyIndex])
          ? addedTherapies[editTherapyIndex].allocation_id
          : null;
        checkAndAutoAssignVamanamTiming($fromDate.val(), $toDate.val() || $fromDate.val(), editAllocId);
      }
    }
  }

  // Auto-calculate To Date when From Date or Days changes
  $fromDate.on('change', function () {
    const fVal = $fromDate.val();
    const today = _todayStr();
    $toDate.attr('min', (fVal && fVal >= today) ? fVal : today);
    calcDays(); // Calculate days if To Date is set
    if ($daysInput.val()) {
      calcToDate(); // Auto-calculate To Date if Days is set
    }
    _refreshVamanamTimingIfSelected();
  });

  $daysInput.on('input change', function () {
    if ($fromDate.val()) {
      calcToDate(); // Auto-calculate To Date when Days changes
      _refreshVamanamTimingIfSelected();
    }
  });

  // Keep backward compatibility for To Date changes (manual entry disabled but kept for calculation)
  $toDate.on('change', function () {
    calcDays();
    _refreshVamanamTimingIfSelected();
  });

  // add therapy - auto-save to server as draft
  let isSavingTherapy = false;
  $allocateBtn.on('click', function () {
    if (isSavingTherapy) {
      console.warn('Therapy save already in progress, ignoring duplicate click.');
      return;
    }

    if (!selectedPatient) {
      alert('Please select a patient first');
      return;
    }

    const therapy = $therapySelect.select2('data')[0];
    if (!therapy) { alert('Select a therapy'); return; }
    const from = $fromDate.val(), to = $toDate.val();
    if (!from || !to) { alert('Please set From and To dates'); return; }
    if (from < _todayStr() || to < _todayStr()) {
      alert('Previous dates cannot be selected. Please choose today or a future date.');
      $fromDate.focus();
      return;
    }
    if (from > to) { alert('From must be <= To'); return; }

    const isInternal = isInternalTreatment();
    const slotVal = ($slotSelect.val() || '').trim();
    if (!isInternal && !slotVal) {
      alert('Time slot is mandatory for this treatment. Please select a time slot.');
      $slotSelect.focus();
      return;
    }

    const isVamanam = (therapy.id === 'THEB126' || therapy.therapy_code === 'THEB126') ||
      !!therapy.is_vamanam ||
      /vamanam|vamana/i.test(therapy.text || therapy.therapy_name || '');

    if (isVamanam && vamanamSlotUnavailableMsg) {
      alert(vamanamSlotUnavailableMsg);
      return;
    }

    // Prepare therapy data for server
    // Use pat_reg_no consistently for IP patients (or pat_op_reg_no if pat_reg_no doesn't exist)
    const patientRegNo = selectedPatient.pat_reg_no || selectedPatient.pat_op_reg_no;

    const therapyUsageText = ($therapyUsageInput.val() || '').trim();
    const therapyUsageArray = parseUsageInput(therapyUsageText);

    const therapyData = {
      patient_reg_no: patientRegNo,
      patient_name: selectedPatient.pat_name || '',
      patient_age: selectedPatient.pat_age || '',
      patient_sex: selectedPatient.pat_sex || '',
      patient_room_no: selectedPatient.pat_room_no || '',
      pat_ref_id: selectedPatient.pat_ref_id || '',
      therapy_code: therapy.id,
      therapy_name: therapy.text,
      usage: therapyUsageText,
      usage_array: therapyUsageArray,
      usage_text: therapyUsageText,
      ext_int: $('#ext-int-select').val(),
      slot: $slotSelect.val() || '',
      vamanam_timing: isVamanam ? ($vamanamTimingSelect.val() || '') : '',
      is_wheelchair: ($wheelchairSelect.val() === 'Yes'),
      is_vip: ($vipSelect.val() === 'Yes'),
      bathing_therapists_count: getEffectiveBathingTherapistsCount(),
      from_date: from,
      to_date: to,
      days: Math.ceil((new Date(to).getTime() - new Date(from).getTime()) / (1000 * 60 * 60 * 24)) + 1,
      procured: $procuredSelect.val() || '',
      items_groups: itemGroups.map(g => ({
        items: g.items || [],
        dosage: g.dosage,
        uno: g.uno,
        oil_class: g.oil_class || '' // Oil Class is now per item group
      })),
      notes: ''
    };

    // Lock button and set in-progress flag to prevent duplicate submissions
    isSavingTherapy = true;
    const originalBtnHtml = $allocateBtn.html();
    $allocateBtn.prop('disabled', true).addClass('disabled').css('pointer-events', 'none').html('<i class="fas fa-spinner fa-spin me-1"></i> Saving...');

    // Send to server immediately
    fetch(API_URL + '?action=allocate', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(therapyData)
    })
      .then(async response => {
        // Check if response is ok before parsing JSON
        if (!response.ok) {
          let errorMsg = `Server error: ${response.status} ${response.statusText}`;
          try {
            const data = await response.json();
            errorMsg = data.message || data.error || errorMsg;
          } catch (e) {
            // If JSON parsing fails, keep default errorMsg
          }
          throw new Error(errorMsg);
        }
        return response.json();
      })
      .then(data => {
        if (data.status === 'ok') {
          // Add to local list with server response
          const newTherapy = {
            ...therapyData,
            allocation_id: data.allocation_id,
            status: data.overall_status || 'draft', // Use overall status from server
            status_counts: data.status_counts || {},
            status_summary: data.status_summary || {},
            date_status_map: data.date_status_map || {},
            last_action: 'added'
          };
          // Remember the action with string key BEFORE adding to list
          const allocationKey = String(newTherapy.allocation_id || newTherapy.therapy_code || newTherapy.id || '');
          if (allocationKey) {
            rememberTherapyAction(allocationKey, 'added');
          }
          addedTherapies.push(newTherapy);

          // Notify open Scheduling Dashboard windows/tabs immediately
          broadcastTherapyScheduleChange('allocate', {
            allocation_id: data.allocation_id,
            from_date: therapyData.from_date,
            to_date: therapyData.to_date,
            therapy_name: therapyData.therapy_name,
            patient_name: (selectedPatient && selectedPatient.pat_name) || therapyData.patient_name || ''
          });

          // Reset form
          itemGroups = []; renderItemGroups();
          const _defDateAfterSave = _defaultFromDate();
          $therapySelect.val(null).trigger('change'); $('#ext-int-select').val(''); $slotSelect.val(''); $fromDate.val(_defDateAfterSave).prop('value', _defDateAfterSave); $toDate.val(''); $daysInput.val(''); $therapyUsageInput.val(''); $procuredSelect.val('');

          renderAll();

          // Reload patient therapies from server
          // Use the same registration number that was used for saving
          if (selectedPatient) {
            const patientRegNo = selectedPatient.pat_reg_no || selectedPatient.pat_op_reg_no;
            ajax({ action: 'patient_therapies', patient_reg_no: patientRegNo }).then(list => {
              // Ensure newly added therapy is remembered as 'added' before decorating
              const newAllocationId = String(data.allocation_id || '');
              if (newAllocationId) {
                rememberTherapyAction(newAllocationId, 'added');
              }
              addedTherapies = decorateTherapyList(list || []);
              bookings = [];
              addedTherapies.forEach((t, idx) => {
                if (t.from_date && t.to_date) getDateRange(t.from_date, t.to_date).forEach(d => bookings.push({ id: Math.random().toString(36).slice(2, 9), allocation_id: t.allocation_id || t.allocation_id || t.allocation_id, therapyIndex: idx, date: d, slot: t.slot || '', room: t.room || '', therapist: t.therapist || '', status: 'scheduled' }));
              });
              renderAll();
            }).catch(() => { renderAll(); });
          }

          alert('Therapy added and saved to server as Draft.');
        } else {
          alert('Error: ' + (data.message || data.error || 'Failed to save therapy'));
        }
      })
      .catch(error => {
        console.error('Error saving therapy:', error);
        // Show more detailed error message
        const errorMessage = error.message || 'Error saving therapy to server. Please check your connection and try again.';
        alert('Error saving therapy to server: ' + errorMessage);
      })
      .finally(() => {
        isSavingTherapy = false;
        $allocateBtn.prop('disabled', false).removeClass('disabled').css('pointer-events', '').html(originalBtnHtml);
      });
  });

  // Build color class for today's status:
  // - Added -> blue
  // - Updated -> yellow
  // - Resumed (today) -> green
  // - Cancelled (today) -> red
  function getTodayTherapyColorClass(t) {
    if (!t) return '';
    // Priority 1: Session Action
    const action = String(t.last_action || '').toLowerCase().trim();
    if (action && action !== '' && action !== 'null' && action !== 'undefined') {
      return 'action-' + action;
    }

    // Priority 2: DB today's-date derivation
    return 'action-' + deriveTherapyActionFromDB(t);
  }

  // render therapies table
  function renderTherapies() {
    $therapiesTableBody.empty();
    if (!addedTherapies.length) {
      $therapiesTableBody.append(`
        <tr>
          <td colspan="12">
            <div class="empty-state">
              <i class="fas fa-spa"></i>
              <h3>No Therapies Found</h3>
              <p>Select a patient and create a new therapy to get started</p>
            </div>
          </td>
        </tr>
      `);
      return;
    }
    addedTherapies.forEach((t, i) => {
      // Format therapy-level usage for display
      let therapyUsageDisplay = '—';
      let usageList = [];
      if (Array.isArray(t.usage_array) && t.usage_array.length > 0) {
        usageList = t.usage_array;
      } else {
        const usageSource =
          (t.usage_text && t.usage_text.trim()) ||
          buildUsageTextFromData(t.usage) ||
          '';
        usageList = parseUsageInput(usageSource);
      }
      if (usageList.length > 0) {
        therapyUsageDisplay = esc(usageList.join(', '));
      }

      const groupsHtml = (t.items_groups || []).map(g => {
        const itemsHtml = (g.items || []).length > 0 ? (g.items || []).map(it => `<span class="tag">${esc(it.item_name)}</span>`).join(' ') : '<span class="tag" style="color:#999;">No items</span>';
        // Oil Class is now per item group, usage is at therapy level
        return itemsHtml + `<div class="small-muted">Dosage:${esc(g.dosage || '—')} • UNO:${esc(g.uno || '—')} • Oil Class:${esc(g.oil_class || '—')}</div>`;
      }).join('<hr style="margin:8px 0;border:none;border-top:1px solid var(--border-light);"/>');

      // Status logic - show counts if available
      let statusHtml = '';
      let statusClass = 'status-scheduled';

      // Check if therapy has cancelled dates
      const hasCancelledDates = t.cancelled_date_from && t.cancelled_date_to && t.cancelled_date_from !== 'null' && t.cancelled_date_to !== 'null';

      // Build status display with counts - format: "2 Draft / 3 Allocated"
      // Use status_summary from backend which is based on actual booking statuses
      const statusSummary = t.status_summary || {};
      const statusParts = [];

      // Order: Draft, Allocated, Failed, Cancelled
      // Use status_summary values which are calculated from actual booking statuses
      if (statusSummary.draft) {
        statusParts.push(`${statusSummary.draft} Draft`);
      }
      if (statusSummary.allocated) {
        statusParts.push(`${statusSummary.allocated} Allocated`);
      }
      if (statusSummary.failed) {
        statusParts.push(`${statusSummary.failed} Failed`);
      }
      // Use status_summary.cancelled if available (based on actual booking statuses)
      // Only fall back to date range calculation if status_summary is not available
      if (statusSummary.cancelled !== undefined && statusSummary.cancelled > 0) {
        statusParts.push(`${statusSummary.cancelled} Cancelled`);
      } else if (hasCancelledDates && Object.keys(statusSummary).length === 0) {
        // Fallback: Calculate cancelled days from date range only if status_summary doesn't have cancelled count
        // This handles cases where status_summary might not be populated yet
        const fromParts = t.cancelled_date_from.split('-');
        const toParts = t.cancelled_date_to.split('-');
        if (fromParts.length === 3 && toParts.length === 3) {
          const cancelledFrom = new Date(parseInt(fromParts[0]), parseInt(fromParts[1]) - 1, parseInt(fromParts[2]));
          const cancelledTo = new Date(parseInt(toParts[0]), parseInt(toParts[1]) - 1, parseInt(toParts[2]));
          const cancelledDays = Math.floor((cancelledTo - cancelledFrom) / (1000 * 60 * 60 * 24)) + 1;
          if (cancelledDays > 0) {
            statusParts.push(`${cancelledDays} Cancelled`);
          }
        }
      }

      // If we have detailed counts, show them with slashes
      if (statusParts.length > 0) {
        statusHtml = `<span class="status-pill status-mixed">${statusParts.join(' / ')}</span>`;
        statusClass = 'status-mixed';
      } else {
        // Fallback to overall status if no counts available
        // Also check cancelled dates for immediate feedback
        if (hasCancelledDates) {
          statusHtml = '<span class="status-pill status-cancelled">Cancelled</span>';
          statusClass = 'status-cancelled';
        } else if (t.status === 'draft') {
          statusHtml = '<span class="status-pill status-draft">Draft</span>';
          statusClass = 'status-draft';
        } else if (t.status === 'cancelled') {
          statusHtml = '<span class="status-pill status-cancelled">Cancelled</span>';
          statusClass = 'status-cancelled';
        } else if (t.status === 'allocated') {
          statusHtml = '<span class="status-pill status-scheduled">Allocated</span>';
          statusClass = 'status-scheduled';
        } else if (t.status === 'failed') {
          statusHtml = '<span class="status-pill status-cancelled">Failed</span>';
          statusClass = 'status-cancelled';
        } else {
          // Default to draft for any unknown status
          statusHtml = '<span class="status-pill status-draft">Draft</span>';
          statusClass = 'status-draft';
        }
      }

      const rowActionClass = getTodayTherapyColorClass(t);
      const row = `<tr class="${rowActionClass}">
        <td>${i + 1}</td>
        <td>${esc(t.therapy_name)}${t.is_vip ? `<br><span class="badge bg-warning text-dark" style="font-size:11px; font-weight:600;"><i class="fas fa-crown me-1"></i>VIP</span>` : ''}${t.is_wheelchair ? `<br><span class="badge bg-primary text-white" style="font-size:11px; font-weight:600;"><i class="fas fa-wheelchair me-1"></i>Wheelchair</span>` : ''}${t.bathing_therapists_count ? `<br><span class="badge bg-info text-white" style="font-size:11px; font-weight:600;"><i class="fas fa-bath me-1"></i>Bathing Therapists: ${t.bathing_therapists_count}</span>` : ''}</td>
        <td>${therapyUsageDisplay !== '—' ? esc(therapyUsageDisplay) : '—'}</td>
        <td>${esc(t.ext_int || '')}</td>
        <td>${esc(format12Hour(t.slot || ''))}${t.vamanam_timing ? `<br><span class="badge bg-danger text-white" style="font-size:11px; font-weight:600;"><i class="fas fa-stopwatch me-1"></i>${esc(t.vamanam_timing)}</span>` : ''}</td>
        <td>${groupsHtml}</td>
        <td>${esc(t.procured || '—')}</td>
        <td>${formatDate(t.from_date)}</td>
        <td>${formatDate(t.to_date)}</td>
        <td>${esc(t.days || '')}</td>
        <td>${statusHtml}</td>
        <td>
          <button class="view-status action-btn btn btn-outline" data-i="${i}">
            <i class="fas fa-eye"></i> Status
          </button>
          <button class="edit-therapy action-btn btn btn-outline" data-i="${i}">
            <i class="fas fa-edit"></i> Edit
          </button>
          <button class="update-therapy action-btn btn btn-success" data-i="${i}" style="display:none">
            <i class="fas fa-sync-alt"></i> Update
          </button>
          ${(() => {
          // Check for cancelled dates - EXACTLY like prescription entry
          const hasCancelledDates = t.cancelled_date_from && t.cancelled_date_to;
          const hasDateRange = t.from_date && t.to_date;
          let buttons = '';
          // Show resume button if there are cancelled dates
          if (hasCancelledDates) {
            buttons += `<button class="resume-therapy action-btn btn btn-success" data-i="${i}">
                <i class="fas fa-play-circle"></i> Resume
              </button>`;
          }
          // Show cancel button if there's a date range (can always cancel, will merge with existing)
          if (hasDateRange) {
            buttons += `<button class="cancel-therapy action-btn btn btn-warning" data-i="${i}">
                <i class="fas fa-ban"></i> Cancel
              </button>`;
          }
          return buttons;
        })()}
        </td>
      </tr>`;
      $therapiesTableBody.append(row);
    });
  }

  function renderAll() { renderItemGroups(); renderTherapies(); }

  // Allocation Status (server-backed) — show date, slot, room, therapist, status; Mark as Completed allowed
  $therapiesTableBody.on('click', '.view-status', function () { const i = $(this).data('i'); openStatusModal(i); });

  function openStatusModal(index) {
    viewingStatusTherapyIndex = index;
    const t = addedTherapies[index]; if (!t) return;
    if (!t.allocation_id) {
      // fallback: show local bookings (existing behavior)
      $statusModalInfo.text(`Therapy: ${t.therapy_name} — ${formatDate(t.from_date)} → ${formatDate(t.to_date)}`);
      $statusDatesList.empty();
      const rows = bookings.filter(b => b.therapyIndex === index).sort((a, b) => a.date.localeCompare(b.date));
      if (!rows.length) $statusDatesList.append('<div class="empty-state" style="padding:20px;"><i class="fas fa-calendar-times"></i><p>No per-day allocations for this therapy.</p></div>');
      rows.forEach(b => {
        const pillClass = ({ scheduled: 'status-scheduled', draft: 'status-draft', pending: 'status-draft', cancel_requested: 'status-cancelreq', cancelled: 'status-cancelled', completed: 'status-completed' })[b.status] || 'status-scheduled';
        const statusText = ({ scheduled: 'Scheduled', draft: 'Draft', pending: 'Pending', cancel_requested: 'Cancel Requested', cancelled: 'Cancelled', completed: 'Completed' })[b.status] || b.status;
        const $row = $(`
          <div class="status-date-row" data-id="${b.id}">
            <div style="display:flex;gap:8px;align-items:center;min-width:1110px;">
              <div style="width:140px"><strong>${formatDate(b.date)}</strong></div>
              <div style="width:120px">${esc(format12Hour(b.slot || ''))}</div>
              <div style="width:200px">${esc(t.therapy_name || '—')}</div>
              <div style="width:200px">${esc(b.room || '—')}</div>
              <div style="width:150px">${esc(b.patient_room_no || '—')}</div>
              <div style="width:200px">${esc(b.therapist || '—')}</div>
              <div style="width:140px"><span class="status-pill ${pillClass}">${statusText}</span></div>
            </div>
          </div>`);
        $statusDatesList.append($row);
      });
      $statusModal.show();
      return;
    }

    // fetch server allocation_status
    ajax({ action: 'allocation_status', allocation_id: t.allocation_id }).then(data => {
      // Check if this is a nurse treatment
      const isNurseTreatment = data.is_nurse_treatment || false;

      // Update header based on treatment type
      const $staffHeader = $('#status-header-row').find('#staff-header');
      if (isNurseTreatment) {
        $staffHeader.text('Nurse');
      } else {
        $staffHeader.text('Therapist');
      }

      // Show status summary at top
      const statusSummary = data.status_summary || {};
      const summaryParts = [];
      if (statusSummary.allocated) summaryParts.push(`${statusSummary.allocated} Allocated`);
      if (statusSummary.failed) summaryParts.push(`${statusSummary.failed} Failed`);
      if (statusSummary.cancelled) summaryParts.push(`${statusSummary.cancelled} Cancelled`);
      if (statusSummary.draft) summaryParts.push(`${statusSummary.draft} Draft`);

      $statusModalInfo.html(`
        <strong>Therapy: ${esc(data.therapy_name)}</strong> — ${formatDate(data.from_date)} → ${formatDate(data.to_date)}<br/>
        <small style="color:#6c757d;margin-top:4px;display:block;">
          ${summaryParts.length > 0 ? summaryParts.join(', ') : 'Status: ' + (data.overall_status || 'Unknown')}
          &nbsp;|&nbsp; <em>Edits apply from the next editable date; past/locked sessions remain unchanged.</em>
        </small>
      `);
      $statusDatesList.empty();

      const allBookings = (data.bookings || []).slice().sort((a, b) => a.date.localeCompare(b.date));
      const todayStr = new Date().toISOString().slice(0, 10);
      const pastBookings = allBookings.filter(b => b.date < todayStr);
      const futureBookings = allBookings.filter(b => b.date >= todayStr);

      const currentTherapyName = (data.therapy_name || '').trim();

      function renderSection(title, bookingsArr) {
        if (!bookingsArr.length) return;

        const $section = $(`
          <div class="status-section">
            <h4>${title} (${bookingsArr.length})</h4>
          </div>
        `);
        $statusDatesList.append($section);

        bookingsArr.forEach(b => {
          const pillClass = ({
            scheduled: 'status-scheduled',
            allocated: 'status-scheduled',
            draft: 'status-draft',
            pending: 'status-draft',
            failed: 'status-cancelled',
            cancel_requested: 'status-cancelreq',
            cancelled: 'status-cancelled',
            completed: 'status-completed'
          })[b.status] || 'status-scheduled';

          const statusText = ({
            scheduled: 'Scheduled',
            allocated: 'Allocated',
            draft: 'Draft',
            failed: 'Failed',
            pending: 'Pending',
            cancel_requested: 'Cancel Requested',
            cancelled: 'Cancelled',
            completed: 'Completed'
          })[b.display_status || b.status] || b.status;

          const staffNames = isNurseTreatment
            ? formatStaffNames((b.nurses || []), false)
            : formatStaffNames((b.therapists || []), true);

          const treatmentName = (b.therapy_name_snapshot || '').trim() || currentTherapyName || '—';

          const $row = $(`
            <div class="status-date-row" data-id="${b.booking_id}">
              <div style="display:flex;gap:8px;align-items:center;min-width:1110px;">
                <div style="width:140px"><strong>${formatDate(b.date)}</strong></div>
                <div style="width:120px">${esc(format12Hour(b.slot || ''))}${b.vamanam_timing ? `<br><small class="text-danger" style="font-weight:600;"><i class="fas fa-stopwatch me-1"></i>${esc(b.vamanam_timing)}</small>` : (data.vamanam_timing ? `<br><small class="text-danger" style="font-weight:600;"><i class="fas fa-stopwatch me-1"></i>${esc(data.vamanam_timing)}</small>` : '')}</div>
                <div style="width:200px">${esc(treatmentName)}</div>
                <div style="width:200px">${esc(b.room || '—')}</div>
                <div style="width:150px">${esc(b.patient_room_no || '—')}</div>
                <div style="width:200px">${esc(staffNames)}</div>
                <div style="width:140px"><span class="status-pill ${pillClass}">${statusText}</span></div>
              </div>
            </div>`);
          $statusDatesList.append($row);
        });
      }

      // First show past sessions (unchanged), then upcoming (affected by edits).
      renderSection('Past sessions (unchanged)', pastBookings);
      renderSection('Upcoming sessions (affected by edits)', futureBookings);

      $statusModal.show();
    }).catch(() => { alert('Could not load allocation status'); });
  }


  $statusCloseBtn.on('click', function () { $statusModal.hide(); viewingStatusTherapyIndex = null; });

  // Request cancel flow (server)
  $therapiesTableBody.on('click', '.cancel-therapy', function () { const i = $(this).data('i'); openCancelModal(i); });

  function openCancelModal(index) {
    cancelingTherapyIndex = index;
    const t = addedTherapies[index];
    if (!t) return;

    const todayStr = _todayStr();
    const allowedStart = (t.from_date && t.from_date > todayStr) ? t.from_date : todayStr;
    const hasEditableRange = !t.to_date || allowedStart <= t.to_date;
    const allowedRangeText = (t.from_date && t.to_date)
      ? (hasEditableRange ? `${allowedStart} → ${t.to_date}` : `Locked (can cancel from ${todayStr} onwards)`)
      : `${t.from_date || '—'} → ${t.to_date || '—'}`;

    let infoText = `Therapy: ${t.therapy_name} — Allowed cancel range: ${allowedRangeText}`;

    // Set initial info text (will be updated with cancelled dates if available)
    $('#cancel-modal-info').html(infoText.replace(/\n/g, '<br>'));

    // Fetch booking statuses to show individual cancelled dates (not just the range)
    if (t.allocation_id && t.cancelled_date_from && t.cancelled_date_to &&
      t.cancelled_date_from !== 'null' && t.cancelled_date_to !== 'null') {
      // Fetch booking statuses to get actual cancelled dates
      ajax({ action: 'allocation_status', allocation_id: t.allocation_id }).then(data => {
        const bookings = data.bookings || [];
        // Get all dates in the cancelled range
        const cancelledRangeDates = getDateRange(t.cancelled_date_from, t.cancelled_date_to);
        // Filter to only dates that are actually cancelled
        const actuallyCancelledDates = cancelledRangeDates.filter(date => {
          const booking = bookings.find(b => b.date === date);
          const status = booking ? (booking.status || booking.display_status || 'draft') : 'cancelled';
          return status === 'cancelled';
        });

        // Update info text with individual cancelled dates
        let updatedInfoText = `Therapy: ${t.therapy_name} — Allowed cancel range: ${allowedRangeText}`;
        if (actuallyCancelledDates.length > 0) {
          // Show individual cancelled dates
          const datesList = actuallyCancelledDates.map(d => formatDate(d)).join(', ');
          updatedInfoText += `<br>Already cancelled dates: ${datesList}`;
        }
        $('#cancel-modal-info').html(updatedInfoText);
      }).catch(() => {
        // Fallback: show range if we can't fetch booking statuses
        let fallbackText = infoText;
        fallbackText += `<br>Already cancelled: ${formatDate(t.cancelled_date_from)} → ${formatDate(t.cancelled_date_to)}`;
        $('#cancel-modal-info').html(fallbackText);
      });
    }

    // ALWAYS reset and set the date inputs to the current therapy's cancellable date range (>= today)
    // Clear any previous values first
    $cancelFrom.val('');
    $cancelTo.val('');

    // Set min/max based on therapy date range clamped to today onwards
    $cancelFrom.attr('min', allowedStart);
    $cancelTo.attr('min', allowedStart);
    if (t.to_date) {
      $cancelFrom.attr('max', t.to_date);
      $cancelTo.attr('max', t.to_date);
    } else {
      $cancelFrom.removeAttr('max');
      $cancelTo.removeAttr('max');
    }

    // ALWAYS set default values to the current cancellable date range
    if (t.from_date && t.to_date && hasEditableRange) {
      $cancelFrom.val(allowedStart);
      $cancelTo.val(t.to_date);
    }

    $cancelReason.val('');
    $cancelModal.show();
  }

  $cancelCloseBtn.on('click', function () { $cancelModal.hide(); cancelingTherapyIndex = null; });

  $cancelSubmitBtn.on('click', function () {
    if (cancelingTherapyIndex === null) return;
    const t = addedTherapies[cancelingTherapyIndex];
    if (!t) return;
    const cfrom = $cancelFrom.val(), cto = $cancelTo.val(), reason = $cancelReason.val().trim();
    const todayStr = _todayStr();
    if (!cfrom || !cto) { alert('Pick both Cancel From and Cancel To'); return; }
    if (cfrom > cto) { alert('Cancel From must be <= Cancel To'); return; }
    if (t.from_date && cfrom < t.from_date) { alert('Cancel From < therapy start'); return; }
    if (t.to_date && cto > t.to_date) { alert('Cancel To > therapy end'); return; }
    if (cfrom < todayStr) { alert(`Past schedules are locked. You can cancel from ${todayStr} onwards.`); return; }
    if (!reason) { alert('Cancellation reason is mandatory'); return; }

    if (t.allocation_id) {
      // Server-side cancellation: wait for confirmation (important for schedule lock rules)
      fetch(API_URL + '?action=cancel_therapy', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ allocation_id: t.allocation_id, cancel_from: cfrom, cancel_to: cto, reason: reason })
      }).then(r => r.json()).then(j => {
        if (j.status !== 'ok') {
          alert(j.message || j.error || ('Failed: ' + JSON.stringify(j)));
          return;
        }

        // Apply accurate status counts from server when returned
        if (j.status_summary && typeof j.status_summary === 'object') {
          t.status_summary = j.status_summary;
          if (j.status_counts) t.status_counts = j.status_counts;
          if (j.overall_status) t.status = j.overall_status;
          if ('cancelled_date_from' in j) t.cancelled_date_from = j.cancelled_date_from || null;
          if ('cancelled_date_to' in j) t.cancelled_date_to = j.cancelled_date_to || null;
        } else {
          // Fallback optimistic calculation if server did not return status_summary
          const cancelledDates = getDateRange(cfrom, cto);
          const cancelledDaysCount = cancelledDates.length;

          if (!t.status_summary) t.status_summary = {};

          let alreadyCancelledInRange = 0;
          if (t.cancelled_date_from && t.cancelled_date_to) {
            const existingCancelledDates = getDateRange(t.cancelled_date_from, t.cancelled_date_to);
            alreadyCancelledInRange = cancelledDates.filter(d => existingCancelledDates.includes(d)).length;
          }

          const newlyCancelledDays = cancelledDaysCount - alreadyCancelledInRange;
          if (newlyCancelledDays > 0) {
            t.status_summary.cancelled = (t.status_summary.cancelled || 0) + newlyCancelledDays;
            const currentDraft = t.status_summary.draft || 0;
            const currentAllocated = t.status_summary.allocated || 0;

            if (currentDraft >= newlyCancelledDays) {
              t.status_summary.draft = currentDraft - newlyCancelledDays;
              if (t.status_summary.draft === 0) delete t.status_summary.draft;
            } else {
              const remainingToCancel = newlyCancelledDays - currentDraft;
              if (currentDraft > 0) delete t.status_summary.draft;
              if (currentAllocated >= remainingToCancel) {
                t.status_summary.allocated = currentAllocated - remainingToCancel;
                if (t.status_summary.allocated === 0) delete t.status_summary.allocated;
              } else {
                if (currentAllocated > 0) delete t.status_summary.allocated;
              }
            }
          }

          if (!t.cancelled_date_from || cfrom < t.cancelled_date_from) t.cancelled_date_from = cfrom;
          if (!t.cancelled_date_to || cto > t.cancelled_date_to) t.cancelled_date_to = cto;
          t.status = 'cancelled';
        }
        t.cancellation_reason = reason;
        const todayStrCancel = _todayStr();
        const cancelsToday = !!(cfrom && cto && todayStrCancel >= cfrom && todayStrCancel <= cto);
        const thCancelKey = canonicalTherapyKey(t);
        if (cancelsToday || t.today_is_cancelled) {
          t.today_is_cancelled = true;
          t.today_is_resumed = false;
          t.last_action = 'cancelled';
          if (thCancelKey) rememberTherapyAction(thCancelKey, 'cancelled');
        } else {
          t.today_is_cancelled = false;
          t.last_action = deriveTherapyActionFromDB(t);
        }

        $cancelModal.hide();
        renderAll();
        broadcastTherapyScheduleChange('cancel_therapy', {
          allocation_id: t.allocation_id,
          from_date: cfrom,
          to_date: cto,
          therapy_name: t.therapy_name || '',
          patient_name: (selectedPatient && selectedPatient.pat_name) || t.patient_name || ''
        });
        alert('Therapy cancelled successfully.');

        // Reload from server in background for merged cancellation range / accurate counts
        if (selectedPatient) {
          const patientRegNo = t.patient_reg_no || selectedPatient.pat_reg_no || selectedPatient.pat_op_reg_no;
          if (patientRegNo) {
            ajax({ action: 'patient_therapies', patient_reg_no: patientRegNo }).then(therapies => {
              if (therapies && Array.isArray(therapies)) {
                const updated = therapies.find(th => th.allocation_id === t.allocation_id);
                if (updated) {
                  Object.assign(t, updated);
                  t.cancelled_date_from = (updated.cancelled_date_from && updated.cancelled_date_from !== 'null') ? updated.cancelled_date_from : null;
                  t.cancelled_date_to = (updated.cancelled_date_to && updated.cancelled_date_to !== 'null') ? updated.cancelled_date_to : null;
                  t.cancellation_reason = updated.cancellation_reason || '';
                  if (updated.status_summary) t.status_summary = updated.status_summary;
                  t.last_action = decorateTherapyList([t])[0].last_action;
                  renderAll();
                }
              }
            }).catch(() => { /* ignore */ });
          }
        }
      }).catch(() => alert('Network error'));
    } else {
      // Local cancellation (no server-side lock rules)
      $cancelModal.hide();
      renderAll();
      alert('Therapy cancelled locally.');
    }
  });

  function normalizeTherapyGroupsForDiff(groups) {
    return (groups || []).map(g => ({
      items: (g.items || []).map(it => String(it.item_code || it.id || it.item_name || '').trim()),
      dosage: String(g.dosage || '').trim(),
      uno: String(g.uno || '').trim(),
      oil_class: String(g.oil_class || '').trim()
    }));
  }

  function buildTherapySnapshotFromRecord(t) {
    const isVam = (t.therapy_code === 'THEB126') || !!t.is_vamanam || /vamanam|vamana/i.test(t.therapy_name || '');
    const isWc = !!t.is_wheelchair;
    const bathCount = !isWc
      ? 0
      : (t.bathing_required === 'No' ? 0 : (parseInt(t.bathing_therapists_count, 10) || 1));
    const usageText =
      (t.usage_text && t.usage_text.trim()) ||
      buildUsageTextFromData(t.usage) ||
      buildUsageTextFromData(t.usage_array) ||
      '';
    return JSON.stringify({
      therapy_code: String(t.therapy_code || '').trim(),
      therapy_name: String(t.therapy_name || '').trim(),
      ext_int: String(t.ext_int || '').trim(),
      slot: normalizeSlotTime(t.slot || ''),
      vamanam_timing: isVam ? String(t.vamanam_timing || '').trim() : '',
      is_wheelchair: isWc,
      is_vip: !!t.is_vip,
      bathing_therapists_count: bathCount,
      from_date: String(t.from_date || '').trim(),
      to_date: String(t.to_date || '').trim(),
      usage: usageText.trim(),
      procured: String(t.procured || '').trim(),
      items_groups: normalizeTherapyGroupsForDiff(t.items_groups)
    });
  }

  function buildCurrentTherapyFormSnapshot(t) {
    const selTherapy = $therapySelect.select2('data')[0];
    const effCode = String((selTherapy && selTherapy.id) ? selTherapy.id : (t.therapy_code || '')).trim();
    const effName = String((selTherapy && selTherapy.text) ? selTherapy.text : (t.therapy_name || '')).trim();
    const isVam = (effCode === 'THEB126') || !!t.is_vamanam || /vamanam|vamana/i.test(effName);
    return JSON.stringify({
      therapy_code: effCode,
      therapy_name: effName,
      ext_int: String($('#ext-int-select').val() || '').trim(),
      slot: normalizeSlotTime($slotSelect.val() || ''),
      vamanam_timing: isVam ? String($vamanamTimingSelect.val() || '').trim() : '',
      is_wheelchair: ($wheelchairSelect.val() === 'Yes'),
      is_vip: ($vipSelect.val() === 'Yes'),
      bathing_therapists_count: getEffectiveBathingTherapistsCount(),
      from_date: String($fromDate.val() || t.from_date || '').trim(),
      to_date: String($toDate.val() || t.to_date || '').trim(),
      usage: String($therapyUsageInput.val() || '').trim(),
      procured: String($procuredSelect.val() || '').trim(),
      items_groups: normalizeTherapyGroupsForDiff(itemGroups)
    });
  }

  // Edit therapy (allow editing therapy, slot, and dates per dynamic re-scheduling rules)
  $therapiesTableBody.on('click', '.edit-therapy', function () { const i = $(this).data('i'); loadTherapyForEdit(i); });
  function loadTherapyForEdit(index) {
    const t = addedTherapies[index]; if (!t) return;
    editTherapyIndex = index;
    editTherapyBaseline = buildTherapySnapshotFromRecord(t);
    $('#form-title').text('Edit Therapy');

    // Store the slot value to set after slots are populated
    const savedSlotValue = t.slot || '';
    const normalizedSavedSlot = normalizeSlotTime(savedSlotValue);

    // Set therapy first.
    // Prefer existing option text from master list (so renamed therapies show current name).
    let $existingOpt = $therapySelect.find(`option[value="${t.therapy_code}"]`);
    if (!$existingOpt.length && t.therapy_code) {
      // Fallback: create an option if none exists (e.g. legacy allocation)
      const opt = new Option(t.therapy_name, t.therapy_code, true, true);
      $(opt).data('data', {
        id: t.therapy_code,
        text: t.therapy_name,
        therapy_name: t.therapy_name,
        therapy_code: t.therapy_code,
        therapy_category: t.therapy_category || '',
        bathing_required: t.bathing_required || '',
        is_vamanam: !!t.is_vamanam || /vamanam|vamana/i.test(t.therapy_name || ''),
        is_vasthi: !!t.is_vasthi || (/vasthi/i.test(t.therapy_name || '') && !/mathra/i.test(t.therapy_name || '')),
        is_lepam: !!t.is_lepam
      });
      $therapySelect.append(opt);
      $existingOpt = $therapySelect.find(`option[value="${t.therapy_code}"]`);
    } else if ($existingOpt.length && t.bathing_required) {
      const existingData = $existingOpt.data('data') || {};
      if (existingData.bathing_required === undefined || existingData.bathing_required === '') {
        existingData.bathing_required = t.bathing_required;
        $existingOpt.data('data', existingData);
      }
    }
    if (t.therapy_code) {
      $therapySelect.val(t.therapy_code);
    }
    $therapySelect.prop('disabled', false);

    // Store the slot value to restore after slot repopulation
    pendingSlotValue = savedSlotValue;

    // Helper function to set slot value after slots are populated
    const setSlotValue = () => {
      if (!savedSlotValue) {
        $slotSelect.prop('disabled', false);
        return;
      }

      // Normalize the saved slot value for comparison
      const normalizedSaved = normalizeSlotTime(savedSlotValue);
      let foundValue = null;

      // Try to find exact match first (by value attribute)
      let foundOption = $slotSelect.find(`option[value="${savedSlotValue}"]`);
      if (foundOption.length > 0) {
        foundValue = foundOption.val();
      } else {
        // Try to find by normalized value (compare all options)
        $slotSelect.find('option').each(function () {
          const optionValue = $(this).val();
          if (optionValue && normalizeSlotTime(optionValue) === normalizedSaved) {
            foundValue = optionValue;
            return false; // break
          }
        });
      }

      // Set the value if found
      if (foundValue) {
        $slotSelect.val(foundValue);
      } else {
        // If no match found, try to set by value anyway (might work if format matches)
        $slotSelect.val(savedSlotValue);
      }
      $slotSelect.prop('disabled', false);
    };

    // Populate slots based on therapy, then set the slot value
    updateSlotsForTherapy().then(() => {
      // Wait a bit for DOM to update, then set slot value
      setTimeout(() => {
        setSlotValue();
      }, 50);
    }).catch(() => {
      // If slot population fails, still try to set the value
      setSlotValue();
    });

    // Trigger change after a small delay to avoid race condition
    setTimeout(() => {
      $therapySelect.trigger('change');
    }, 100);

    $('#ext-int-select').val(t.ext_int || '');
    $fromDate.val(t.from_date || '').prop('disabled', false);
    $toDate.val(t.to_date || '').prop('disabled', false);
    $daysInput.val(t.days || '');
    const usageText =
      (t.usage_text && t.usage_text.trim()) ||
      buildUsageTextFromData(t.usage) ||
      buildUsageTextFromData(t.usage_array);
    $therapyUsageInput.val(usageText);
    $procuredSelect.val(t.procured || '');
    itemGroups = (t.items_groups || []).map(g => ({
      id: Math.random().toString(36).slice(2, 9),
      items: g.items || [],
      dosage: g.dosage || '',
      uno: g.uno || '',
      oil_class: g.oil_class || '' // Load Oil Class from item group
    }));
    renderItemGroups();

    const isVam = (t.therapy_code === 'THEB126') || !!t.is_vamanam || /vamanam|vamana/i.test(t.therapy_name || '');
    if (isVam) {
      $vamanamTimingGroup.show();
      checkAndAutoAssignVamanamTiming(t.from_date, t.to_date || t.from_date, t.allocation_id, t.vamanam_timing);
    } else {
      $vamanamTimingGroup.hide();
      clearVamanamTimingUnavailable();
    }
    $wheelchairSelect.val(t.is_wheelchair ? 'Yes' : 'No').trigger('change');
    $vipSelect.val(t.is_vip ? 'Yes' : 'No').trigger('change');
    syncBathingTherapistsField(t.bathing_therapists_count || 1);
    updateSlotRequirement();

    $allocateBtn.hide(); $updateBtn.show(); window.scrollTo({ top: 0, behavior: 'smooth' });
  }
  $updateBtn.on('click', function () {
    if (editTherapyIndex === null) { alert('No therapy in edit mode'); return; }
    const t = addedTherapies[editTherapyIndex]; if (!t) return;

    if (editTherapyBaseline && buildCurrentTherapyFormSnapshot(t) === editTherapyBaseline) {
      alert('No changes detected. Therapy was not updated.');
      resetFormState();
      return;
    }

    const fromVal = $fromDate.val() || t.from_date;
    const toVal = $toDate.val() || t.to_date;
    if (fromVal && toVal && fromVal > toVal) { alert('From must be <= To'); return; }

    const isInternal = isInternalTreatment(t);

    const slotVal = ($slotSelect.val() || '').trim();
    if (!isInternal && !slotVal) {
      alert('Time slot is mandatory for this treatment. Please select a time slot.');
      $slotSelect.focus();
      return;
    }

    const selTherapyCheck = $therapySelect.select2('data')[0];
    const effCodeCheck = (selTherapyCheck && selTherapyCheck.id) ? selTherapyCheck.id : t.therapy_code;
    const effNameCheck = (selTherapyCheck && selTherapyCheck.text) ? selTherapyCheck.text : t.therapy_name;
    const isVamUpdateCheck = (effCodeCheck === 'THEB126') || !!t.is_vamanam || /vamanam|vamana/i.test(effNameCheck || '');
    if (isVamUpdateCheck && vamanamSlotUnavailableMsg) {
      alert(vamanamSlotUnavailableMsg);
      return;
    }

    // Update local data
    t.ext_int = $('#ext-int-select').val();
    const isWc = ($wheelchairSelect.val() === 'Yes');
    t.is_wheelchair = isWc;
    const isVip = ($vipSelect.val() === 'Yes');
    t.is_vip = isVip;
    t.bathing_therapists_count = getEffectiveBathingTherapistsCount();
    // reflect potential edits
    const selTherapy = $therapySelect.select2('data')[0];
    if (selTherapy && selTherapy.id) {
      t.therapy_code = selTherapy.id;
      t.therapy_name = selTherapy.text;
    }
    t.slot = $slotSelect.val() || '';
    const isVam = (t.therapy_code === 'THEB126') || !!t.is_vamanam || /vamanam|vamana/i.test(t.therapy_name || '');
    t.vamanam_timing = isVam ? ($vamanamTimingSelect.val() || '') : '';
    const oldFromDate = t.from_date;
    const oldToDate = t.to_date;
    t.from_date = $fromDate.val() || t.from_date;
    t.to_date = $toDate.val() || t.to_date;

    // Adjust cancelled dates if they fall outside the new date range
    if (t.cancelled_date_from && t.cancelled_date_to &&
      t.cancelled_date_from !== 'null' && t.cancelled_date_to !== 'null') {
      const cancelledFrom = new Date(t.cancelled_date_from + 'T00:00:00');
      const cancelledTo = new Date(t.cancelled_date_to + 'T00:00:00');
      const newFrom = new Date(t.from_date + 'T00:00:00');
      const newTo = new Date(t.to_date + 'T00:00:00');

      // If cancelled range is completely outside new date range, clear it
      if (cancelledTo < newFrom || cancelledFrom > newTo) {
        t.cancelled_date_from = null;
        t.cancelled_date_to = null;
        t.cancellation_reason = '';
      } else {
        // Adjust cancelled range to fit within new date range
        if (cancelledFrom < newFrom) {
          t.cancelled_date_from = t.from_date;
        }
        if (cancelledTo > newTo) {
          t.cancelled_date_to = t.to_date;
        }
      }
    }

    // Recalculate days from the updated dates
    if (t.from_date && t.to_date) {
      const fd = new Date(t.from_date);
      const td = new Date(t.to_date);
      if (fd <= td) {
        t.days = Math.ceil((td.getTime() - fd.getTime()) / (1000 * 60 * 60 * 24)) + 1;
      } else {
        t.days = '';
      }
    } else {
      t.days = '';
    }
    const updatedUsageText = ($therapyUsageInput.val() || '').trim();
    const updatedUsageArray = parseUsageInput(updatedUsageText);
    t.usage = updatedUsageText;
    t.usage_array = updatedUsageArray;
    t.usage_text = updatedUsageText;
    t.procured = $procuredSelect.val() || '';
    t.items_groups = itemGroups.map(g => ({
      items: g.items || [],
      dosage: g.dosage,
      uno: g.uno,
      oil_class: g.oil_class || '' // Include Oil Class in item group
    }));

    // Send update to server if therapy has allocation_id
    if (t.allocation_id) {
      const updatePayload = {
        allocation_id: t.allocation_id,
        therapy_code: t.therapy_code || '',
        therapy_name: t.therapy_name,
        slot: t.slot,
        vamanam_timing: t.vamanam_timing || '',
        is_wheelchair: !!t.is_wheelchair,
        is_vip: !!t.is_vip,
        bathing_therapists_count: t.bathing_therapists_count || 0,
        from_date: t.from_date,
        to_date: t.to_date,
        days: t.days, // Include updated days in payload
        ext_int: t.ext_int,
        usage: updatedUsageText,
        usage_array: updatedUsageArray,
        items_groups: t.items_groups.map(g => ({
          items: g.items || [],
          dosage: g.dosage,
          uno: g.uno,
          usage: g.usage || (g.usage_array ? g.usage_array.join(', ') : ''),
          usage_array: g.usage_array || (g.usage ? g.usage.split(',').map(u => u.trim()) : []),
          oil_class: g.oil_class || '' // Include Oil Class in item group
        })),
        usage_should: t.usage_should || '', // Therapy-level usage
        procured_from: t.procured,
        notes: t.notes || ''
      };

      fetch(API_URL + '?action=update_therapy', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(updatePayload)
      }).then(r => r.json()).then(j => {
        if (j.status === 'ok') {
          if (j.status_summary && typeof j.status_summary === 'object') {
            t.status_summary = j.status_summary;
            if (j.status_counts) t.status_counts = j.status_counts;
            if (j.overall_status) t.status = j.overall_status;
          }
          if (j.unchanged) {
            alert('No changes detected. Therapy was not updated.');
            resetFormState();
            renderAll();
            return;
          }
          alert('Therapy updated successfully on server.');
          broadcastTherapyScheduleChange('update_therapy', {
            allocation_id: t.allocation_id,
            from_date: updatePayload.from_date || t.from_date || '',
            to_date: updatePayload.to_date || t.to_date || '',
            therapy_name: updatePayload.therapy_name || t.therapy_name || '',
            patient_name: (selectedPatient && selectedPatient.pat_name) || t.patient_name || ''
          });
          t.last_action = 'updated';
          const thUpdKey = canonicalTherapyKey(t);
          if (thUpdKey) rememberTherapyAction(thUpdKey, 'updated');
          resetFormState();

          // Reload therapy data from server to get accurate days and other fields
          if (t.allocation_id && selectedPatient) {
            const patientRegNo = t.patient_reg_no || selectedPatient.pat_reg_no || selectedPatient.pat_op_reg_no;
            if (patientRegNo) {
              ajax({ action: 'patient_therapies', patient_reg_no: patientRegNo }).then(therapies => {
                if (therapies && Array.isArray(therapies)) {
                  const merged = decorateTherapyList(therapies);
                  const updated = merged.find(th => th.allocation_id === t.allocation_id);
                  if (updated) {
                    // Update all fields from server response, including days
                    Object.assign(t, updated);
                    // Ensure days is set correctly
                    if (updated.days) {
                      t.days = updated.days;
                    }
                  }
                }
                renderAll();
              }).catch(() => {
                // If reload fails, use local values
                renderAll();
              });
            } else {
              renderAll();
            }
          } else {
            renderAll();
          }
        } else {
          alert('Failed to update therapy: ' + (j.message || j.error || JSON.stringify(j)));
          renderAll();
        }
      }).catch(() => {
        alert('Network error. Therapy updated locally only.');
        resetFormState();
        renderAll();
      });
    } else {
      // Local update only (for unsaved therapies)
      t.last_action = 'updated';
      rememberTherapyAction(t.allocation_id || t.therapy_code || t.id, 'updated');
      alert('Therapy updated locally.');
      resetFormState();
      renderAll();
    }
  });

  function resetFormState() {
    editTherapyIndex = null;
    editTherapyBaseline = null;
    $('#form-title').text('Create New Therapy');

    // Clear all form fields completely
    $therapySelect.val(null).trigger('change').prop('disabled', false);
    $slotSelect.val('').prop('disabled', false);
    $vamanamTimingGroup.hide();
    clearVamanamTimingUnavailable();
    $vamanamTimingSelect.val('05:00 AM');
    $('#vamanam-slot-badge').hide();
    $('#vasthi-slot-badge').hide();
    $('#ext-int-select').val('');
    updateSlotRequirement();
    if (addedTherapies.some(t => t.is_wheelchair) || (selectedPatient && (selectedPatient.is_wheelchair === true || selectedPatient.is_wheelchair === 'Yes'))) {
      $wheelchairSelect.val('Yes').trigger('change');
    } else {
      $wheelchairSelect.val('No').trigger('change');
    }
    syncBathingTherapistsField(1);

    // Clear date fields - set from date: tomorrow after 5:30 PM, otherwise today
    var _defDate2 = _defaultFromDate();
    $fromDate.val(_defDate2).prop('value', _defDate2).prop('disabled', false);
    $toDate.val('').prop('value', '').prop('disabled', false);
    $daysInput.val('').prop('value', '');

    // Clear usage field explicitly
    $therapyUsageInput.val('').prop('value', '');

    // Clear procured select - handle both regular select and select2
    if ($procuredSelect.hasClass('select2-hidden-accessible')) {
      $procuredSelect.val('').trigger('change');
    } else {
      $procuredSelect.val('').prop('value', '');
    }

    // Clear item builder fields
    if ($itemBuilder.hasClass('select2-hidden-accessible')) {
      $itemBuilder.val(null).trigger('change');
    } else {
      $itemBuilder.val(null);
    }
    $('#item-builder-dosage').val('').prop('value', '');
    $('#item-builder-uno').val('').prop('value', '');
    $itemBuilderOilClass.val('').prop('value', '');
    if ($itemBuilderOilClass.hasClass('select2-hidden-accessible')) {
      $itemBuilderOilClass.trigger('change');
    }

    // Clear item groups
    itemGroups = [];
    renderItemGroups();

    // Reset buttons
    $allocateBtn.show();
    $updateBtn.hide();

    // Clear any pending slot value
    pendingSlotValue = null;
  }

  // Helper function to format date as DD/MM/YYYY
  function formatDate(dateStr) {
    if (!dateStr) return '';
    const date = new Date(dateStr + 'T00:00:00');
    if (isNaN(date.getTime())) return dateStr;
    const day = String(date.getDate()).padStart(2, '0');
    const month = String(date.getMonth() + 1).padStart(2, '0');
    const year = date.getFullYear();
    return `${day}/${month}/${year}`;
  }

  // Helper function to generate date range (avoiding timezone issues)
  function getDateRange(fromDate, toDate) {
    const dates = [];
    if (!fromDate || !toDate) return dates;

    // Parse dates directly without timezone conversion
    const startParts = fromDate.split('-');
    const endParts = toDate.split('-');
    if (startParts.length !== 3 || endParts.length !== 3) return dates;

    const start = new Date(parseInt(startParts[0]), parseInt(startParts[1]) - 1, parseInt(startParts[2]));
    const end = new Date(parseInt(endParts[0]), parseInt(endParts[1]) - 1, parseInt(endParts[2]));

    const current = new Date(start);
    while (current <= end) {
      // Format as YYYY-MM-DD without timezone conversion
      const year = current.getFullYear();
      const month = String(current.getMonth() + 1).padStart(2, '0');
      const day = String(current.getDate()).padStart(2, '0');
      dates.push(`${year}-${month}-${day}`);
      current.setDate(current.getDate() + 1);
    }
    return dates;
  }

  // Resume modal handlers
  $therapiesTableBody.on('click', '.resume-therapy', function () { const i = $(this).data('i'); openResumeModal(i); });

  function openResumeModal(index) {
    resumingTherapyIndex = index;
    const t = addedTherapies[index];
    if (!t) return;

    // Get fresh data from the therapy object (ensure we have latest cancelled dates)
    const cancelledFrom = t.cancelled_date_from;
    const cancelledTo = t.cancelled_date_to;

    $('#resume-modal-info').html(`<strong>Therapy:</strong> ${t.therapy_name || 'N/A'}<br/><strong>Cancelled Range:</strong> ${formatDate(cancelledFrom) || '—'} → ${formatDate(cancelledTo) || '—'}`);

    const $datesList = $('#resume-dates-list');
    $datesList.empty();
    $datesList.html('<p style="color: #666; padding: 16px; text-align: center;">Loading cancelled dates...</p>');
    $resumeModal.show();

    // Check if cancelled dates exist and are valid
    if (!cancelledFrom || !cancelledTo || cancelledFrom === 'null' || cancelledTo === 'null') {
      $datesList.html('<p style="color: #666; padding: 16px; text-align: center;">No cancelled dates found.</p>');
      return;
    }

    const cancelledDates = getDateRange(cancelledFrom, cancelledTo);

    if (cancelledDates.length === 0) {
      $datesList.html('<p style="color: #666; padding: 16px; text-align: center;">No cancelled dates found.</p>');
      return;
    }

    // If we have an allocation_id, fetch booking statuses to show only dates that are still cancelled
    if (t.allocation_id) {
      ajax({ action: 'allocation_status', allocation_id: t.allocation_id }).then(data => {
        const bookings = data.bookings || [];
        // Create a map of date -> booking status
        const bookingStatusMap = {};
        bookings.forEach(b => {
          bookingStatusMap[b.date] = b.status || b.display_status || 'draft';
        });

        // Filter to show only dates that are still cancelled
        const stillCancelledDates = cancelledDates.filter(date => {
          const status = bookingStatusMap[date];
          // Show date if it's cancelled or if we don't have booking info for it
          return status === 'cancelled' || !status;
        });

        if (stillCancelledDates.length === 0) {
          $datesList.html('<p style="color: #666; padding: 16px; text-align: center;">No cancelled dates found (all dates have been resumed).</p>');
          return;
        }

        $datesList.empty();
        stillCancelledDates.forEach(date => {
          const $dateItem = $(`
            <div style="display: flex; justify-content: space-between; align-items: center; padding: 12px; margin-bottom: 8px; background: #f8f9fa; border: 1px solid #dee2e6; border-radius: 6px;">
              <div style="font-weight: 500; color: #333;">
                <i class="fas fa-calendar-alt" style="margin-right: 8px; color: #6c757d;"></i>
                ${formatDate(date)}
              </div>
              <button class="btn btn-sm btn-success resume-date-btn" data-date="${date}" style="min-width: 100px;">
                <i class="fas fa-play"></i> Resume
              </button>
            </div>
          `);
          $datesList.append($dateItem);
        });
      }).catch(() => {
        // Fallback: show all dates in cancelled range if we can't fetch booking statuses
        $datesList.empty();
        cancelledDates.forEach(date => {
          const $dateItem = $(`
            <div style="display: flex; justify-content: space-between; align-items: center; padding: 12px; margin-bottom: 8px; background: #f8f9fa; border: 1px solid #dee2e6; border-radius: 6px;">
              <div style="font-weight: 500; color: #333;">
                <i class="fas fa-calendar-alt" style="margin-right: 8px; color: #6c757d;"></i>
                ${formatDate(date)}
              </div>
              <button class="btn btn-sm btn-success resume-date-btn" data-date="${date}" style="min-width: 100px;">
                <i class="fas fa-play"></i> Resume
              </button>
            </div>
          `);
          $datesList.append($dateItem);
        });
      });
    } else {
      // No allocation_id - show all dates in cancelled range
      $datesList.empty();
      cancelledDates.forEach(date => {
        const $dateItem = $(`
          <div style="display: flex; justify-content: space-between; align-items: center; padding: 12px; margin-bottom: 8px; background: #f8f9fa; border: 1px solid #dee2e6; border-radius: 6px;">
            <div style="font-weight: 500; color: #333;">
              <i class="fas fa-calendar-alt" style="margin-right: 8px; color: #6c757d;"></i>
              ${formatDate(date)}
            </div>
            <button class="btn btn-sm btn-success resume-date-btn" data-date="${date}" style="min-width: 100px;">
              <i class="fas fa-play"></i> Resume
            </button>
          </div>
        `);
        $datesList.append($dateItem);
      });
    }
  }

  // Handle individual date resume
  $(document).on('click', '.resume-date-btn', function () {
    const date = $(this).data('date');
    if (!date || resumingTherapyIndex === null) return;

    const therapy = addedTherapies[resumingTherapyIndex];
    if (!therapy) return;

    if (!confirm(`Are you sure you want to resume therapy for ${formatDate(date)}?`)) {
      return;
    }

    // Mark as resumed for color coding ONLY when today's date itself was resumed
    const isResumingToday = (date === _todayStr());
    const thResumeKey = canonicalTherapyKey(therapy);
    if (isResumingToday) {
      therapy.today_is_cancelled = false;
      therapy.today_is_resumed = true;
      therapy.last_action = 'resumed';
      if (thResumeKey) rememberTherapyAction(thResumeKey, 'resumed');
    } else {
      therapy.last_action = deriveTherapyActionFromDB(therapy);
    }

    // IMMEDIATELY update local data BEFORE server call
    // Update status_summary optimistically to reflect the resume action
    if (!therapy.status_summary) {
      therapy.status_summary = {};
    }

    // Decrease cancelled count and increase draft count optimistically
    if (therapy.status_summary.cancelled && therapy.status_summary.cancelled > 0) {
      therapy.status_summary.cancelled = (therapy.status_summary.cancelled || 0) - 1;
      if (therapy.status_summary.cancelled === 0) {
        delete therapy.status_summary.cancelled;
      }
    }
    // Increase draft count (the resumed booking will be draft)
    therapy.status_summary.draft = (therapy.status_summary.draft || 0) + 1;

    // For middle dates, we don't update cancelled_date_from/to optimistically
    // We wait for server response to get the correct updated range
    if (therapy.cancelled_date_from === date && therapy.cancelled_date_to === date) {
      // Resuming the only cancelled date - clear cancellation
      therapy.status = 'draft';
      therapy.cancelled_date_from = null;
      therapy.cancelled_date_to = null;
      therapy.cancellation_reason = '';
      renderAll();
    } else if (therapy.cancelled_date_from === date) {
      // Resuming from start - move start date forward
      const nextDate = new Date(date);
      nextDate.setDate(nextDate.getDate() + 1);
      therapy.cancelled_date_from = nextDate.toISOString().split('T')[0];
      renderAll();
    } else if (therapy.cancelled_date_to === date) {
      // Resuming from end - move end date backward
      const prevDate = new Date(date);
      prevDate.setDate(prevDate.getDate() - 1);
      therapy.cancelled_date_to = prevDate.toISOString().split('T')[0];
      renderAll();
    } else {
      // Resuming a date in the middle - DON'T update cancelled_date_from/to optimistically
      // Keep the range unchanged and wait for server response
      // The server will keep the range unchanged, only resuming the specific date's bookings
      // We'll update the UI after getting the server response
      const dateObj = new Date(date + 'T00:00:00');
      const fromObj = new Date(therapy.cancelled_date_from + 'T00:00:00');
      const toObj = new Date(therapy.cancelled_date_to + 'T00:00:00');

      if (dateObj > fromObj && dateObj < toObj) {
        // Middle date - don't update cancelled_date_from/to, wait for server
        // Just update status_summary optimistically and render
        renderAll();
      } else if (dateObj <= fromObj) {
        // Resumed date is at or before the start - clear cancellation entirely
        therapy.cancelled_date_from = null;
        therapy.cancelled_date_to = null;
        therapy.cancellation_reason = '';
        therapy.status = 'draft';
        renderAll();
      }
    }

    // Update resume modal if still open - check if there are still cancelled dates
    if (resumingTherapyIndex !== null) {
      const currentTherapy = addedTherapies[resumingTherapyIndex];
      if (currentTherapy && currentTherapy.cancelled_date_from && currentTherapy.cancelled_date_to) {
        // Still has cancelled dates - refresh the modal
        setTimeout(() => {
          openResumeModal(resumingTherapyIndex);
        }, 50);
      } else {
        // No more cancelled dates - close modal
        $resumeModal.hide();
        resumingTherapyIndex = null;
      }
    }
    alert('Therapy resumed successfully for ' + formatDate(date) + '.');

    if (therapy.allocation_id) {
      // Server-side resume (happens in background)
      fetch(API_URL + '?action=resume_therapy', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ allocation_id: therapy.allocation_id, resume_date: date })
      }).then(r => r.json()).then(j => {
        if (j.status === 'ok') {
          broadcastTherapyScheduleChange('resume_therapy', {
            allocation_id: therapy.allocation_id,
            from_date: date || therapy.from_date || '',
            to_date: therapy.to_date || date || '',
            therapy_name: therapy.therapy_name || '',
            patient_name: (selectedPatient && selectedPatient.pat_name) || therapy.patient_name || ''
          });
          if (j.status_summary && typeof j.status_summary === 'object') {
            therapy.status_summary = j.status_summary;
            if (j.status_counts) therapy.status_counts = j.status_counts;
            if (j.overall_status) therapy.status = j.overall_status;
            if ('cancelled_date_from' in j) therapy.cancelled_date_from = j.cancelled_date_from || null;
            if ('cancelled_date_to' in j) therapy.cancelled_date_to = j.cancelled_date_to || null;
            renderAll();
          }
          // Reload from server to get accurate updated cancelled dates and status_summary (in background)
          if (selectedPatient && therapy.allocation_id) {
            const patientRegNo = therapy.patient_reg_no || selectedPatient.pat_reg_no || selectedPatient.pat_op_reg_no;
            if (patientRegNo) {
              ajax({ action: 'patient_therapies', patient_reg_no: patientRegNo }).then(therapies => {
                if (therapies && Array.isArray(therapies)) {
                  const updated = therapies.find(th => th.allocation_id === therapy.allocation_id);
                  if (updated) {
                    // Preserve last_action before updating only when relevant to today
                    const thResKey = canonicalTherapyKey(therapy);
                    const rememberedAction = thResKey ? (therapyActionById[thResKey] || '') : '';
                    // Update all fields from server response
                    Object.assign(therapy, updated);
                    // Derive canonical today action (server today_is_cancelled / today_is_resumed wins)
                    if (updated.today_is_cancelled) {
                      therapy.last_action = 'cancelled';
                      if (thResKey) rememberTherapyAction(thResKey, 'cancelled');
                    } else if (updated.today_is_resumed || isResumingToday) {
                      therapy.last_action = 'resumed';
                      if (thResKey) rememberTherapyAction(thResKey, 'resumed');
                    } else if (rememberedAction) {
                      therapy.last_action = rememberedAction;
                    } else {
                      therapy.last_action = deriveTherapyActionFromDB(therapy);
                    }
                    // Re-render to show updated color
                    renderAll();
                    // Explicitly set cancelled dates (handle null/undefined/string 'null')
                    therapy.cancelled_date_from = (updated.cancelled_date_from && updated.cancelled_date_from !== 'null') ? updated.cancelled_date_from : null;
                    therapy.cancelled_date_to = (updated.cancelled_date_to && updated.cancelled_date_to !== 'null') ? updated.cancelled_date_to : null;
                    therapy.cancellation_reason = updated.cancellation_reason || '';
                    therapy.status = updated.status || therapy.status;
                    // Update status_summary if available
                    if (updated.status_summary) {
                      therapy.status_summary = updated.status_summary;
                    }
                  }
                }
                // Update the table with server data
                renderAll();

                // Reload the modal to show updated dates (with a small delay to ensure renderAll completes)
                setTimeout(() => {
                  const currentTherapy = addedTherapies[resumingTherapyIndex];
                  if (currentTherapy && currentTherapy.cancelled_date_from && currentTherapy.cancelled_date_to &&
                    currentTherapy.cancelled_date_from !== 'null' && currentTherapy.cancelled_date_to !== 'null') {
                    openResumeModal(resumingTherapyIndex);
                  } else {
                    $resumeModal.hide();
                    resumingTherapyIndex = null;
                  }
                }, 100);
              }).catch(() => {
                // Silently fail - UI already updated with local values
                console.log('Failed to reload therapy data from server, using local values');
                // Close modal if no cancelled dates remain
                setTimeout(() => {
                  const currentTherapy = addedTherapies[resumingTherapyIndex];
                  if (currentTherapy && currentTherapy.cancelled_date_from && currentTherapy.cancelled_date_to &&
                    currentTherapy.cancelled_date_from !== 'null' && currentTherapy.cancelled_date_to !== 'null') {
                    openResumeModal(resumingTherapyIndex);
                  } else {
                    $resumeModal.hide();
                    resumingTherapyIndex = null;
                  }
                }, 100);
              });
            } else {
              // No patient reg number - close modal and refresh
              $resumeModal.hide();
              resumingTherapyIndex = null;
            }
          } else {
            // No patient selected or local therapy - close modal
            $resumeModal.hide();
            resumingTherapyIndex = null;
          }
        } else {
          alert('Failed: ' + (j.error || JSON.stringify(j)));
        }
      }).catch(() => alert('Network error'));
    } else {
      // Local resume - data already updated above, just show message and handle modal
      alert('Therapy resumed successfully for ' + formatDate(date) + '.');

      // Check if there are still cancelled dates to show in modal
      if (therapy.cancelled_date_from && therapy.cancelled_date_to &&
        therapy.cancelled_date_from !== 'null' && therapy.cancelled_date_to !== 'null') {
        openResumeModal(resumingTherapyIndex);
      } else {
        $resumeModal.hide();
        resumingTherapyIndex = null;
      }
    }
  });

  $resumeCloseBtn.on('click', function () { $resumeModal.hide(); resumingTherapyIndex = null; });

  // export JSON
  $('#export-json').on('click', function () {
    const patient = $patientSelect.val() || '';
    const payload = { patient_reg_no: patient, therapies: addedTherapies, bookings };
    const blob = new Blob([JSON.stringify(payload, null, 2)], { type: 'application/json' });
    const url = URL.createObjectURL(blob);
    const a = document.createElement('a'); a.href = url; a.download = (patient ? patient + '-' : 'therapies-') + (new Date().toISOString().slice(0, 10)) + '.json'; document.body.appendChild(a); a.click(); a.remove(); URL.revokeObjectURL(url);
  });

  // initial render
  renderAll();

  // Initialize UnitNo dropdown
  loadUnitNumbers();

  // Initialize Vamanam Timings
  loadVamanamTimings();

  // Set from date: tomorrow after 5:30 PM, otherwise today
  $fromDate.val(_defaultFromDate());

  // Initialize slot requirement indicator
  updateSlotRequirement();

  // Clear form button
  $('#clear-form').on('click', function () {
    resetFormState();
  });

  // expose for debug
  window._therapyApp = { addedTherapies, bookings, itemGroups, renderAll };
});