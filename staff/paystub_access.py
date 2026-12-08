"""Paystub-only sign-in for employees.

Separate from the main dashboard login: employees sign in with their
Employee ID (e.g. ONYX-001) and a password. Passwords are stored as
PBKDF2-HMAC-SHA256 hashes in work/paystub-access.json -- never in
plaintext, never in chat. Sessions are 12-hour HttpOnly cookies
named onyx_paystub_session. A paystub session grants access ONLY to
that employee's own paystub; it does not unlock the main dashboard.
"""
import hashlib
import hmac
import json
import secrets
import time
from pathlib import Path
from http.cookies import SimpleCookie


class PaystubAccess:
    def __init__(self, root):
        self.root = Path(root)
        self.path = self.root / 'work' / 'paystub-access.json'
        self.sessions = {}
        self.failures = {}

    def _load(self):
        try:
            return json.loads(self.path.read_text())
        except (OSError, ValueError):
            return {}

    def _save(self, data):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        temporary = self.path.with_suffix('.tmp')
        temporary.write_text(json.dumps(data))
        temporary.chmod(0o600)
        temporary.replace(self.path)

    def set_password(self, employee_id, name, password):
        """Create or reset an employee's paystub password. Stores only the hash."""
        data = self._load()
        salt = secrets.token_bytes(16)
        data[employee_id.strip().upper()] = {
            'name': name,
            'salt': salt.hex(),
            'hash': hashlib.pbkdf2_hmac('sha256', password.encode(), salt, 300000).hex(),
        }
        self._save(data)

    def employee_name(self, employee_id):
        return self._load().get(employee_id.strip().upper(), {}).get('name', '')

    def change_password(self, employee_id, old_password, new_password):
        """Change an employee's password after verifying the old one."""
        employee_id = employee_id.strip().upper()
        data = self._load()
        entry = data.get(employee_id)
        if not entry:
            return False
        derived = hashlib.pbkdf2_hmac(
            'sha256', old_password.encode(), bytes.fromhex(entry.get('salt', '')), 300000
        ).hex()
        if not entry.get('hash') or not hmac.compare_digest(derived, entry['hash']):
            return False
        salt = secrets.token_bytes(16)
        entry['salt'] = salt.hex()
        entry['hash'] = hashlib.pbkdf2_hmac('sha256', new_password.encode(), salt, 300000).hex()
        self._save(data)
        return True

    def _session_entry(self, handler):
        cookie = SimpleCookie()
        try:
            cookie.load(handler.headers.get('Cookie', ''))
            value = cookie.get('onyx_paystub_session')
        except Exception:
            return None
        if not value:
            return None
        entry = self.sessions.get(value.value)
        if isinstance(entry, tuple):
            return entry
        if isinstance(entry, (int, float)):
            return (entry, '')
        return None

    def session_employee(self, handler):
        """Return the logged-in Employee ID, or '' when not signed in."""
        entry = self._session_entry(handler)
        if not entry or entry[0] <= time.monotonic():
            return ''
        return entry[1]

    def authenticated(self, handler):
        return bool(self.session_employee(handler))

    def login(self, employee_id, password, ip=''):
        employee_id = (employee_id or '').strip().upper()
        failures = self.failures.get(ip, [])
        failures = [t for t in failures if time.monotonic() - t < 600]
        if len(failures) >= 10:
            return None
        data = self._load()
        entry = data.get(employee_id)
        if not entry:
            failures.append(time.monotonic())
            self.failures[ip] = failures
            return None
        derived = hashlib.pbkdf2_hmac(
            'sha256', password.encode(), bytes.fromhex(entry.get('salt', '')), 300000
        ).hex()
        if not entry.get('hash') or not hmac.compare_digest(derived, entry['hash']):
            failures.append(time.monotonic())
            self.failures[ip] = failures
            return None
        token = secrets.token_urlsafe(32)
        self.sessions[token] = (time.monotonic() + 12 * 3600, employee_id)
        self.failures.pop(ip, None)
        return token

    def logout(self, handler):
        cookie = SimpleCookie()
        try:
            cookie.load(handler.headers.get('Cookie', ''))
            value = cookie.get('onyx_paystub_session')
        except Exception:
            return
        if value:
            self.sessions.pop(value.value, None)
