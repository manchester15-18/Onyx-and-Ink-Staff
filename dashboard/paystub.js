/* Paystub checker: its own login, shows only the signed-in employee's stub. */
(function () {
  var loginForm = document.getElementById('paystubLogin');
  var view = document.getElementById('paystubView');
  var notice = document.getElementById('paystubNotice');

  function showLogin() {
    view.hidden = true;
    loginForm.hidden = false;
  }
  var currentData = null;
  var periodSelect = document.getElementById('periodSelect');

  function showPeriod(item, isCurrent, e, p) {
    var warn = document.getElementById('stubWarn');
    if (isCurrent) {
      document.getElementById('stubPayDay').textContent = p.pay_day || '—';
      document.getElementById('stubEarlyDate').textContent = p.early_deposit_date || '—';
      document.getElementById('stubEarly').textContent = e.early_deposit || '—';
      document.getElementById('stubRate').textContent = e.hourly_rate || '—';
      document.getElementById('stubHours').textContent = e.paid_hours || '—';
      document.getElementById('stubGross').textContent = e.gross_pay || '—';
      document.getElementById('stubWithholding').textContent = (e.withholding_amount || e.withholding_pct || '—');
      document.getElementById('stubNet').textContent = e.net_pay || '—';
      if (e.punch_check && e.punch_check !== 'OK') {
        warn.hidden = false;
        warn.textContent = e.punch_check === 'Enter hourly rate'
          ? 'Your hourly rate is not set yet — ask James to add it so your pay can be calculated.'
          : 'Punch check: ' + e.punch_check + '. A clock in or out may be missing — check your punches before pay day.';
      } else {
        warn.hidden = true;
      }
      document.getElementById('stubNote').textContent = (p.payout_run ? 'Payout run: ' + p.payout_run + '. ' : '') + 'Questions about your pay? Ask James.';
    } else {
      document.getElementById('stubPayDay').textContent = item.pay_day || '—';
      document.getElementById('stubEarlyDate').textContent = item.early_deposit || '—';
      document.getElementById('stubEarly').textContent = '—';
      document.getElementById('stubRate').textContent = item.hourly_rate || '—';
      document.getElementById('stubHours').textContent = item.hours || '—';
      document.getElementById('stubGross').textContent = item.gross || '—';
      document.getElementById('stubWithholding').textContent = item.withholding || '—';
      document.getElementById('stubNet').textContent = item.net || '—';
      warn.hidden = true;
      document.getElementById('stubNote').textContent = 'Paid on ' + (item.pay_day || '') + '. Questions about your pay? Ask James.';
    }
  }
  function showStub(data) {
    loginForm.hidden = true;
    view.hidden = false;
    currentData = data;
    var e = data.employee || {};
    var p = data.period || {};
    var history = data.history || [];
    var ytd = data.ytd || {};
    document.getElementById('stubName').textContent = e.name || '';
    document.getElementById('stubId').textContent = data.employee_id || '';
    // Build the pay-period dropdown (most recent first), default to current.
    periodSelect.innerHTML = '';
    var currentIndex = 0;
    history.forEach(function (item, index) {
      var opt = document.createElement('option');
      opt.value = String(index);
      opt.textContent = (item.start || '') + ' – ' + (item.end || '') + ' · Pay day ' + (item.pay_day || '');
      if (item.is_current) { currentIndex = index; opt.textContent += ' (current)'; }
      periodSelect.appendChild(opt);
    });
    if (history.length) {
      periodSelect.value = String(currentIndex);
      showPeriod(history[currentIndex], history[currentIndex].is_current, e, p);
    } else {
      showPeriod(null, true, e, p);
    }
    var section = document.getElementById('historySection');
    var timeoffSection = document.getElementById('timeoffSection');
    var timeoff = data.timeoff || null;
    if (timeoff) {
      timeoffSection.hidden = false;
      document.getElementById('toSick').textContent = (timeoff.sick_available || '0.00') + ' hrs';
      document.getElementById('toSickDetail').textContent = (timeoff.sick_accrued || '0.00') + ' hrs accrued · ' + (timeoff.sick_used || '0.00') + ' hrs used';
      document.getElementById('toPersonal').textContent = (timeoff.personal_available || '0.00') + ' hrs';
      document.getElementById('toPersonalDetail').textContent = (timeoff.personal_accrued || '0.00') + ' hrs accrued · ' + (timeoff.personal_used || '0.00') + ' hrs used';
    } else {
      timeoffSection.hidden = true;
    }
    if (history.length) {
      section.hidden = false;
      var body = document.getElementById('historyBody');
      body.innerHTML = '';
      history.forEach(function (item) {
        var tr = document.createElement('tr');
        var period = document.createElement('td');
        period.textContent = (item.start || '') + ' – ' + (item.end || '');
        var payDay = document.createElement('td');
        payDay.textContent = item.pay_day || '—';
        var hours = document.createElement('td');
        hours.textContent = item.hours || '—';
        var gross = document.createElement('td');
        gross.textContent = item.gross || '—';
        var withheld = document.createElement('td');
        withheld.textContent = item.withholding || '—';
        var net = document.createElement('td');
        net.textContent = item.net || '—';
        tr.appendChild(period); tr.appendChild(payDay); tr.appendChild(hours);
        tr.appendChild(gross); tr.appendChild(withheld); tr.appendChild(net);
        body.appendChild(tr);
      });
      document.getElementById('ytdLabel').textContent = (ytd.year || '') + ' YTD · Hours';
      document.getElementById('ytdHours').textContent = ytd.hours || '—';
      document.getElementById('ytdGross').textContent = ytd.gross || '—';
      document.getElementById('ytdWithheld').textContent = ytd.withholding || '—';
      document.getElementById('ytdNet').textContent = ytd.net || '—';
    } else {
      section.hidden = true;
    }
  }
  periodSelect.addEventListener('change', function () {
    if (!currentData) { return; }
    var item = (currentData.history || [])[Number(periodSelect.value)];
    if (!item) { return; }
    showPeriod(item, !!item.is_current, currentData.employee || {}, currentData.period || {});
  });
  document.getElementById('printBtn').addEventListener('click', function () {
    window.print();
  });
  document.getElementById('downloadBtn').addEventListener('click', function () {
    if (!currentData) { return; }
    var lines = ['Pay period,Pay day,Hours,Gross pay,Withheld,Net pay'];
    (currentData.history || []).forEach(function (item) {
      lines.push([
        '"' + (item.start || '') + ' - ' + (item.end || '') + '"',
        '"' + (item.pay_day || '') + '"',
        item.hours || '', item.gross || '', item.withholding || '', item.net || ''
      ].join(','));
    });
    var ytd = currentData.ytd || {};
    lines.push(['"' + (ytd.year || '') + ' YTD"', '', ytd.hours || '', ytd.gross || '', ytd.withholding || '', ytd.net || ''].join(','));
    var blob = new Blob([lines.join('\r\n')], { type: 'text/csv' });
    var a = document.createElement('a');
    a.href = URL.createObjectURL(blob);
    a.download = 'pay-history-' + (currentData.employee_id || 'employee') + '.csv';
    document.body.appendChild(a);
    a.click();
    document.body.removeChild(a);
    setTimeout(function () { URL.revokeObjectURL(a.href); }, 1000);
  });
  async function loadStub() {
    try {
      var res = await fetch('/api/paystub', { credentials: 'same-origin' });
      if (!res.ok) { showLogin(); return; }
      showStub(await res.json());
    } catch (err) { showLogin(); }
  }
  loginForm.addEventListener('submit', async function (ev) {
    ev.preventDefault();
    notice.textContent = '';
    var btn = loginForm.querySelector('button[type=submit]');
    btn.disabled = true;
    try {
      var res = await fetch('/api/paystub/login', {
        method: 'POST', credentials: 'same-origin',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          employeeId: document.getElementById('paystubEmployeeId').value,
          password: document.getElementById('paystubPassword').value
        })
      });
      if (!res.ok) {
        var data = await res.json().catch(function () { return {}; });
        notice.textContent = (data && data.error) || 'Incorrect Employee ID or password.';
        return;
      }
      document.getElementById('paystubPassword').value = '';
      await loadStub();
    } catch (err) {
      notice.textContent = 'Could not sign in. Try again.';
    } finally { btn.disabled = false; }
  });
  document.getElementById('logoutBtn').addEventListener('click', async function () {
    try { await fetch('/api/paystub/logout', { method: 'POST', credentials: 'same-origin' }); } catch (err) {}
    showLogin();
  });
  var changeBtn = document.getElementById('changePwBtn');
  var changeForm = document.getElementById('changePwForm');
  changeBtn.addEventListener('click', function () {
    changeForm.hidden = !changeForm.hidden;
  });
  changeForm.addEventListener('submit', async function (ev) {
    ev.preventDefault();
    var pwNotice = document.getElementById('pwNotice');
    pwNotice.textContent = '';
    var next = document.getElementById('pwNew').value;
    if (next.length < 6) { pwNotice.textContent = 'New password must be at least 6 characters.'; return; }
    try {
      var res = await fetch('/api/paystub/change-password', {
        method: 'POST', credentials: 'same-origin',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          currentPassword: document.getElementById('pwCurrent').value,
          newPassword: next
        })
      });
      var data = await res.json().catch(function () { return {}; });
      if (!res.ok) { pwNotice.textContent = (data && data.error) || 'Could not change the password.'; return; }
      pwNotice.textContent = 'Password changed.';
      document.getElementById('pwCurrent').value = '';
      document.getElementById('pwNew').value = '';
      changeForm.hidden = true;
    } catch (err) { pwNotice.textContent = 'Could not change the password. Try again.'; }
  });
  loadStub();
})();
