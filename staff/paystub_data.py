"""Read an employee's paystub from the live Payroll sheet.

The dashboard's Google token covers Drive only (no Sheets scope), so
the Payroll tab is read through the Drive CSV export. The Payroll tab
is the first tab of the workbook, which is what Drive exports as CSV.
Values come back formatted for display, so the stub shows exactly
what the sheet shows. Results are cached for 60 seconds.
"""
import csv
import io
import re
import time
from datetime import date, timedelta

import requests

# Clock - In/Out Sheet (Responses) workbook. The Payroll tab is its first tab.
PAYROLL_SPREADSHEET_ID = '1eeWDCee2lPVF2T6dnRbtvZyTQH445bKNNhZkNnFTB2k'

_cache = {'at': 0.0, 'rows': None}


def _serial_to_date(value):
    """Convert an Excel serial day number to an ISO date string, or ''."""
    try:
        serial = float(value)
    except (TypeError, ValueError):
        return ''
    if serial < 20000 or serial > 80000:
        return ''
    # Excel epoch: serial 1 = 1900-01-01 (with the 1900 leap-year bug);
    # for serials past Feb 1900, base is 1899-12-30.
    return (date(1899, 12, 30) + timedelta(days=int(serial))).isoformat()


def _clean_date(value):
    value = (value or '').strip()
    if not value:
        return ''
    if re.fullmatch(r'\d+(\.\d+)?', value):
        return _serial_to_date(value)
    return value


def fetch_payroll_rows(root):
    """Return the Payroll tab as a list of CSV rows (cached 60s)."""
    now = time.monotonic()
    if _cache['rows'] is not None and now - _cache['at'] < 60:
        return _cache['rows']
    from staff.workspace_tools import Workspace
    token = Workspace(root).token()
    url = (
        'https://www.googleapis.com/drive/v3/files/'
        + PAYROLL_SPREADSHEET_ID
        + '/export?mimeType=text/csv'
    )
    response = requests.get(
        url, headers={'Authorization': 'Bearer ' + token}, timeout=45
    )
    if not response.ok:
        raise RuntimeError('Payroll sheet could not be read.')
    rows = list(csv.reader(io.StringIO(response.text)))
    _cache['at'] = now
    _cache['rows'] = rows
    return rows


def parse_payroll(rows):
    """Split Payroll CSV rows into period info and per-employee rows."""
    period = {'start': '', 'end': '', 'pay_day': '', 'early_deposit_date': '', 'payout_run': ''}
    labels = {
        'pay period start': 'start',
        'pay period end': 'end',
        'pay day': 'pay_day',
        'early deposit date': 'early_deposit_date',
        'payout run for bulk file (early/standard)': 'payout_run',
    }
    employees = []
    header_seen = False
    for row in rows:
        if not row:
            continue
        first = (row[0] or '').strip()
        key = first.lower()
        if key in labels:
            value = row[1] if len(row) > 1 else ''
            period[labels[key]] = (
                _clean_date(value) if labels[key] != 'payout_run' else value.strip()
            )
            continue
        if first.lower() == 'employee':
            header_seen = True
            continue
        if not header_seen:
            continue
        if not first:
            continue
        if first.lower().startswith('total'):
            break
        def cell(index):
            return (row[index] if len(row) > index else '').strip()
        employees.append({
            'name': first,
            'hourly_rate': cell(1),
            'paid_hours': cell(2),
            'gross_pay': cell(3),
            'withholding_pct': cell(4),
            'net_pay': cell(5),
            'early_deposit': cell(6),
            'punch_check': cell(8),
        })
    return period, employees


def _money(value):
    """Parse a formatted money string like '$1,234.56' to a float, or None."""
    if value is None:
        return None
    text = str(value).strip().replace('$', '').replace(',', '')
    if not text or text == '-':
        return 0.0 if text == '-' else None
    try:
        return float(text)
    except ValueError:
        return None


def withholding_display(employee):
    """Format the withholding as '$X.XX (Y%)' for the stub."""
    pct = (employee.get('withholding_pct') or '').strip()
    gross = _money(employee.get('gross_pay'))
    net = _money(employee.get('net_pay'))
    if gross is not None and net is not None:
        amount = gross - net
        if pct:
            return '${:,.2f} ({})'.format(amount, pct)
        return '${:,.2f}'.format(amount)
    return pct or ''


def paystub_for(root, employee_name):
    """Return the stub dict for one employee, or None when not found."""
    period, employees = parse_payroll(fetch_payroll_rows(root))
    target = (employee_name or '').strip().lower()
    for employee in employees:
        if employee['name'].strip().lower() == target:
            return {'employee': employee, 'period': period}
    return None


# Monthly tabs (pay days grouped by month). Add a new month here when one
# is created in the workbook, with its sheet gid from the spreadsheet.
MONTH_TABS = [('Oct 2026', 1007), ('Nov 2026', 1010), ('Dec 2026', 1011)]

_month_cache = {}


def fetch_month_rows(root, gid):
    """Return one monthly tab as CSV rows (cached 60s)."""
    now = time.monotonic()
    cached = _month_cache.get(gid)
    if cached and now - cached[0] < 60:
        return cached[1]
    from staff.workspace_tools import Workspace
    token = Workspace(root).token()
    url = (
        'https://docs.google.com/spreadsheets/d/'
        + PAYROLL_SPREADSHEET_ID
        + '/export?format=csv&gid=' + str(gid)
    )
    response = requests.get(
        url, headers={'Authorization': 'Bearer ' + token}, timeout=45
    )
    if not response.ok:
        raise RuntimeError('Monthly payroll tab could not be read.')
    rows = list(csv.reader(io.StringIO(response.text)))
    _month_cache[gid] = (now, rows)
    return rows


def _hours(value):
    """Parse a formatted hours string ('1.03' or '-') to a float."""
    if value is None:
        return 0.0
    text = str(value).strip().replace(',', '')
    if not text or text == '-':
        return 0.0
    try:
        return float(text)
    except ValueError:
        return 0.0


def _fmt_money(amount):
    return '${:,.2f}'.format(amount)


def parse_month(rows):
    """Split a monthly tab into its pay periods and per-employee figures.

    Returns (periods, by_employee) where periods is a list of
    {start, end, pay_day} and by_employee maps a lowercased name to a
    list of {hours, gross, net} aligned with periods.
    """
    periods = []
    by_employee = {}
    header_seen = False
    for row in rows:
        if not row:
            continue
        first = (row[0] or '').strip()

        def cell(index):
            return (row[index] if len(row) > index else '').strip()

        if re.fullmatch(r'Period \d+', first, re.IGNORECASE):
            start = _clean_date(cell(1))
            if not start:
                continue
            periods.append({
                'start': start,
                'end': _clean_date(cell(2)),
                'pay_day': _clean_date(cell(3)),
                'early_deposit': _clean_date(cell(4)),
            })
            continue
        if first.lower() == 'employee':
            header_seen = True
            continue
        if not header_seen:
            continue
        if not first or first.lower().startswith('total'):
            continue
        figures = []
        for i in range(len(periods)):
            base = 1 + 3 * i
            figures.append({
                'hours': _hours(cell(base)),
                'gross': _money(cell(base + 1)) or 0.0,
                'net': _money(cell(base + 2)) or 0.0,
            })
        by_employee[first.lower()] = figures
    return periods, by_employee


def _parse_period_date(value):
    """Parse a 'Sun, Nov 22' style date into a sortable (month, day)."""
    text = (value or '').strip()
    match = re.search(
        r'(Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)\w*\s+(\d{1,2})',
        text, re.IGNORECASE,
    )
    if not match:
        return (0, 0)
    months = {name: i + 1 for i, name in enumerate(
        ['jan', 'feb', 'mar', 'apr', 'may', 'jun', 'jul', 'aug', 'sep', 'oct', 'nov', 'dec'])}
    return (months[match.group(1).lower()[:3]], int(match.group(2)))


# Employees tab (job info, W-4, direct deposit). gid 1003.
EMPLOYEES_GID = 1003

_employees_cache = {}
_employees_last_good = {}


def fetch_employees_rows(root):
    """Return the Employees tab as CSV rows (cached 60s).

    On a failed fetch, returns the last good copy (even if stale)
    instead of raising, so a transient Google error never blanks the
    dashboard. Only raises when no copy has ever been fetched.
    """
    now = time.monotonic()
    cached = _employees_cache.get('rows')
    if cached and now - cached[0] < 60:
        return cached[1]
    from staff.workspace_tools import Workspace
    token = Workspace(root).token()
    url = (
        'https://docs.google.com/spreadsheets/d/'
        + PAYROLL_SPREADSHEET_ID
        + '/export?format=csv&gid=' + str(EMPLOYEES_GID)
    )
    response = requests.get(
        url, headers={'Authorization': 'Bearer ' + token}, timeout=45
    )
    if not response.ok:
        if _employees_last_good.get('rows') is not None:
            return _employees_last_good['rows']
        raise RuntimeError('Employees tab could not be read.')
    rows = list(csv.reader(io.StringIO(response.text)))
    _employees_cache['rows'] = (now, rows)
    _employees_last_good['rows'] = rows
    return rows


def employee_info_for(root, employee_name):
    """Return job/W-4/direct-deposit info for one employee, or None."""
    target = (employee_name or '').strip().lower()
    rows = fetch_employees_rows(root)
    header_seen = False
    for row in rows:
        if not row:
            continue
        first = (row[0] or '').strip()

        def cell(index):
            return (row[index] if len(row) > index else '').strip()

        if first.lower() == 'employee':
            header_seen = True
            continue
        if not header_seen or not first:
            continue
        if first.lower() == target:
            return {
                'name': first,
                'payee_email': cell(1),
                'hourly_rate': cell(2),
                'withholding_pct': cell(3),
                'early_deposit': cell(4),
                'employee_id': cell(5),
                'job_title': cell(6),
                'hire_date': _clean_date(cell(7)),
                'filing_status': cell(8),
                'allowances': cell(9),
                'direct_deposit_bank': cell(10),
                'direct_deposit_acct_last4': cell(11),
            }
    return None


# Time Off tab (sick + personal accrual). 30 min of each per 4 hours worked.
TIME_OFF_GID = 320597292

_timeoff_cache = {}
_timeoff_last_good = {}


def fetch_timeoff_rows(root):
    """Return the Time Off tab as CSV rows (cached 60s).

    On a failed fetch, returns the last good copy (even if stale)
    instead of raising, so a transient Google error never blanks the
    dashboard. Only raises when no copy has ever been fetched.
    """
    now = time.monotonic()
    cached = _timeoff_cache.get('rows')
    if cached and now - cached[0] < 60:
        return cached[1]
    from staff.workspace_tools import Workspace
    token = Workspace(root).token()
    url = (
        'https://docs.google.com/spreadsheets/d/'
        + PAYROLL_SPREADSHEET_ID
        + '/export?format=csv&gid=' + str(TIME_OFF_GID)
    )
    response = requests.get(
        url, headers={'Authorization': 'Bearer ' + token}, timeout=45
    )
    if not response.ok:
        if _timeoff_last_good.get('rows') is not None:
            return _timeoff_last_good['rows']
        raise RuntimeError('Time Off tab could not be read.')
    rows = list(csv.reader(io.StringIO(response.text)))
    _timeoff_cache['rows'] = (now, rows)
    _timeoff_last_good['rows'] = rows
    return rows


def timeoff_for(root, employee_name):
    """Return sick/personal balances for one employee, or None."""
    target = (employee_name or '').strip().lower()
    rows = fetch_timeoff_rows(root)
    header_seen = False
    for row in rows:
        if not row:
            continue
        first = (row[0] or '').strip()

        def cell(index):
            return (row[index] if len(row) > index else '').strip()

        if first.lower() == 'employee':
            header_seen = True
            continue
        if not header_seen or not first:
            continue
        if first.lower().startswith('usage log') or first.lower() == 'date':
            break
        if first.lower() == target:
            def hrs(index):
                return '{:.2f}'.format(_hours(cell(index)))
            # Sheet log (form requests) + dashboard requests both count as used.
            sheet_sick_used = _hours(cell(3))
            sheet_personal_used = _hours(cell(6))
            dash_sick, dash_personal = _dashboard_used(root, employee_name)
            sick_used = sheet_sick_used + dash_sick
            personal_used = sheet_personal_used + dash_personal
            sick_accrued = _hours(cell(2))
            personal_accrued = _hours(cell(5))
            return {
                'hours_worked': hrs(1),
                'sick_accrued': hrs(2),
                'sick_used': '{:.2f}'.format(sick_used),
                'sick_available': '{:.2f}'.format(sick_accrued - sick_used),
                'personal_accrued': hrs(5),
                'personal_used': '{:.2f}'.format(personal_used),
                'personal_available': '{:.2f}'.format(personal_accrued - personal_used),
            }
    return None


# Dashboard time-off requests. The dashboard token has Drive scope only
# (no Sheets scope), so dashboard requests are recorded in a local JSON
# file and folded into the balances below. Form-based requests (if any)
# still flow through the Time Off tab's usage log.
import json as _json
import os as _os

TIMEOFF_REQUESTS_FILE = 'timeoff-requests.json'


def _requests_path(root):
    return _os.path.join(str(root), 'work', TIMEOFF_REQUESTS_FILE)


def _load_requests(root):
    path = _requests_path(root)
    try:
        with open(path, encoding='utf-8') as handle:
            data = _json.load(handle)
        if isinstance(data, list):
            return data
    except (OSError, ValueError):
        pass
    return []


def _save_requests(root, requests):
    path = _requests_path(root)
    _os.makedirs(_os.path.dirname(path), exist_ok=True)
    tmp = path + '.tmp'
    with open(tmp, 'w', encoding='utf-8') as handle:
        _json.dump(requests, handle, indent=2)
    _os.replace(tmp, path)


def _dashboard_used(root, employee_name):
    """Hours used via dashboard requests, by type, for one employee."""
    target = (employee_name or '').strip().lower()
    sick = 0.0
    personal = 0.0
    for entry in _load_requests(root):
        if (entry.get('employee') or '').strip().lower() != target:
            continue
        hours = entry.get('hours')
        try:
            hours = float(hours)
        except (TypeError, ValueError):
            continue
        if (entry.get('type') or '').strip().lower() == 'sick':
            sick += hours
        elif (entry.get('type') or '').strip().lower() == 'personal':
            personal += hours
    return sick, personal


def request_timeoff(root, employee_name, time_type, hours, date_str):
    """Validate + record a time-off request. Returns (ok, message, balances).

    Rejects the request when hours exceed the employee's available
    balance for that type. On success the request is recorded and the
    updated balances are returned.
    """
    kind = (time_type or '').strip().lower()
    if kind not in ('sick', 'personal'):
        return False, 'Pick Sick or Personal time.', None
    try:
        hours = float(hours)
    except (TypeError, ValueError):
        return False, 'Enter the hours as a number.', None
    if hours <= 0:
        return False, 'Hours must be more than 0.', None
    if hours > 24:
        return False, 'One request is at most 24 hours.', None
    balances = timeoff_for(root, employee_name)
    if balances is None:
        return False, 'Your time-off balance could not be read. Try again.', None
    key = 'sick_available' if kind == 'sick' else 'personal_available'
    available = float(balances.get(key) or 0.0)
    if hours > available:
        return False, (
            'You only have {:.2f} hrs of {} time available — '
            'that request is {:.2f} hrs over.'.format(
                available, kind, hours - available)
        ), balances
    requests = _load_requests(root)
    requests.append({
        'employee': employee_name,
        'type': kind.capitalize(),
        'hours': hours,
        'date': (date_str or '').strip(),
        'requested_at': time.strftime('%Y-%m-%dT%H:%M:%S'),
    })
    _save_requests(root, requests)
    _timeoff_cache.pop('rows', None)
    # Compute the updated balances from the pre-save figures instead of
    # re-fetching: a transient Google error must not turn a recorded
    # request into a reported failure.
    updated = dict(balances)
    if kind == 'sick':
        updated['sick_used'] = '{:.2f}'.format(float(balances['sick_used']) + hours)
        updated['sick_available'] = '{:.2f}'.format(float(balances['sick_available']) - hours)
    else:
        updated['personal_used'] = '{:.2f}'.format(float(balances['personal_used']) + hours)
        updated['personal_available'] = '{:.2f}'.format(float(balances['personal_available']) - hours)
    return True, 'Request recorded.', updated


def history_for(root, employee_name, current_start=None):
    """Return every pay period + YTD totals for one employee.

    Periods come from the monthly tabs (pay days grouped by month).
    YTD sums every period in those tabs (all of 2026 so far).
    Each period also carries its early-deposit date, its effective
    hourly rate (gross / hours), and is_current for the period whose
    start matches current_start (the Payroll tab's current period).
    """
    target = (employee_name or '').strip().lower()
    current_key = _parse_period_date(current_start) if current_start else (0, 0)
    history = []
    ytd_hours = 0.0
    ytd_gross = 0.0
    ytd_net = 0.0
    for _title, gid in MONTH_TABS:
        periods, by_employee = parse_month(fetch_month_rows(root, gid))
        figures = by_employee.get(target)
        if figures is None:
            continue
        for period, figure in zip(periods, figures):
            gross = figure['gross']
            net = figure['net']
            hours = figure['hours']
            rate = _fmt_money(gross / hours) if hours > 0 else ''
            history.append({
                'start': period['start'],
                'end': period['end'],
                'pay_day': period['pay_day'],
                'early_deposit': period.get('early_deposit', ''),
                'hourly_rate': rate,
                'hours': '{:.2f}'.format(hours),
                'gross': _fmt_money(gross),
                'withholding': _fmt_money(gross - net),
                'net': _fmt_money(net),
                'is_current': _parse_period_date(period['start']) == current_key and current_key != (0, 0),
            })
            ytd_hours += hours
            ytd_gross += gross
            ytd_net += net
    # Most recent pay period first.
    history.sort(key=lambda item: _parse_period_date(item['start']), reverse=True)
    ytd = {
        'year': 2026,
        'hours': '{:.2f}'.format(ytd_hours),
        'gross': _fmt_money(ytd_gross),
        'withholding': _fmt_money(ytd_gross - ytd_net),
        'net': _fmt_money(ytd_net),
    }
    return {'history': history, 'ytd': ytd}
