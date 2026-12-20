"""
Anti-Matrix — Public Employee ID Verification Service
===================================================
Resolves and validates static image/PDF verification files stored under:
    <project_root>/employee_verification/<EMPLOYEE_ID>/

Designed for permanent QR-code URLs with zero database dependency,
zero public upload surface, strict path confinement, magic-byte file
validation, and immediate cache-busted updates when maintainers replace files.
"""

import os
from collections import OrderedDict
from datetime import datetime, timedelta, timezone


# Immutable mapping of verified employees and their permanent QR routes
VERIFIED_EMPLOYEES = OrderedDict([
    ('AM2008', {
        'id': 'AM2008',
        'name': 'ROHIT R',
        'email': 'rohit@antimatrix.co.in',
        'company': 'Anti-Matrix',
        'website': 'https://www.antimatrix.co.in',
        'route': '/rohit-AM2008',
        'canonical_url': 'https://www.antimatrix.co.in/rohit-AM2008',
        'qr_svg_path': 'images/qr_AM2008.svg',
        'verification_ref': 'AM-VER-AM2008',
        'use_corporate_card': True,
        'separate_status_fields': True,
        'show_authenticity_checks': True,
    }),
    ('AM0907', {
        'id': 'AM0907',
        'name': 'PRAVEEN R',
        'email': 'praveen@antimatrix.co.in',
        'company': 'Anti-Matrix',
        'website': 'https://www.antimatrix.co.in',
        'route': '/praveen-AM0907',
        'canonical_url': 'https://www.antimatrix.co.in/praveen-AM0907',
        'qr_svg_path': 'images/qr_AM0907.svg',
        'verification_ref': 'AM-VER-AM0907',
        'photo_aspect': '7 / 9',
        'use_corporate_card': True,
        'separate_status_fields': True,
        'show_authenticity_checks': True,
    }),
    ('AM0503', {
        'id': 'AM0503',
        'name': 'BHARATH BABU N',
        'email': 'bharath@antimatrix.co.in',
        'company': 'Anti-Matrix',
        'website': 'https://www.antimatrix.co.in',
        'route': '/bharath-babu-AM0503',
        'canonical_url': 'https://www.antimatrix.co.in/bharath-babu-AM0503',
        'qr_svg_path': 'images/qr_AM0503.svg',
        'verification_ref': 'AM-VER-AM0503',
        'use_corporate_card': True,
        'separate_status_fields': True,
        'show_authenticity_checks': True,
    }),
    ('AM1405', {
        'id': 'AM1405',
        'name': 'SATHISH KUMAR',
        'email': 'satishkumar@antimatrix.co.in',
        'company': 'Anti-Matrix',
        'website': 'https://www.antimatrix.co.in',
        'route': '/sathish-kumar-AM1405',
        'canonical_url': 'https://www.antimatrix.co.in/sathish-kumar-AM1405',
        'qr_svg_path': 'images/qr_AM1405.svg',
        'verification_ref': 'AM-VER-AM1405',
        'photo_aspect': '401 / 519',
        'use_corporate_card': True,
        'separate_status_fields': True,
        'show_authenticity_checks': True,
    }),
])

# Private server-only personal metadata (NEVER exposed publicly unless explicitly authorized)
_EMPLOYEE_PRIVATE_CONTACTS = {
    'AM0503': {'mobile_number': '+91 7401592018', 'blood_group': 'O+'},
    'AM1405': {'mobile_number': '+91 8608849130', 'blood_group': 'O+'},
    'AM0907': {'mobile_number': '+91 88254 18639', 'blood_group': 'B+'},
    'AM2008': {'mobile_number': '+91 94980 50929', 'blood_group': 'O+'},
}

SUPPORTED_VERIFICATION_EXTENSIONS = {
    '.png': 'image/png',
    '.jpg': 'image/jpeg',
    '.jpeg': 'image/jpeg',
    '.webp': 'image/webp',
    '.pdf': 'application/pdf',
}


def get_employee_by_id(employee_id):
    """Returns verified employee metadata dictionary or None if invalid."""
    if not employee_id:
        return None
    return VERIFIED_EMPLOYEES.get(str(employee_id).strip())


def get_verification_base_dir(app_root_path, configured_dir=None):
    """Returns the real canonical base directory for employee_verification assets."""
    raw_dir = configured_dir or os.path.join(app_root_path, 'employee_verification')
    return os.path.realpath(raw_dir)


def is_valid_verification_file_bytes(file_path, ext):
    """
    Verifies file magic bytes match the declared extension so corrupted or
    disguised files (e.g., HTML/scripts renamed to .png) are never served.
    """
    try:
        with open(file_path, 'rb') as f:
            header = f.read(16)
    except OSError:
        return False

    if not header:
        return False

    if ext == '.png':
        return header.startswith(b'\x89PNG\r\n\x1a\n')
    if ext in ('.jpg', '.jpeg'):
        return header.startswith(b'\xff\xd8\xff')
    if ext == '.webp':
        return len(header) >= 12 and header[:4] == b'RIFF' and header[8:12] == b'WEBP'
    if ext == '.pdf':
        return header.startswith(b'%PDF-')
    return False


def _is_strictly_inside_directory(base_dir, target_path):
    """Guards against directory traversal and symlinks pointing outside base_dir."""
    try:
        real_base = os.path.realpath(base_dir)
        real_target = os.path.realpath(target_path)
        return os.path.commonpath([real_base, real_target]) == real_base and real_target != real_base
    except Exception:
        return False


def resolve_employee_verification_file(employee_id, app_root_path, configured_dir=None):
    """
    Finds the active, valid verification file for a given verified employee ID.

    Priority rules if multiple valid files exist in `employee_verification/<ID>/`:
    1. Non-placeholder files (stem != 'sample') take precedence over 'sample.*'.
       This ensures maintainer replacements persist even if a deploy later syncs 'sample.png'.
    2. Most recently modified file (`st_mtime_ns`) breaks ties cleanly.

    Returns:
        dict with keys: path, filename, ext, mimetype, media_type ('image'|'pdf'), version, size_bytes
        or None if no valid file exists.
    """
    employee = get_employee_by_id(employee_id)
    if not employee:
        return None

    base_dir = get_verification_base_dir(app_root_path, configured_dir=configured_dir)
    emp_dir = os.path.realpath(os.path.join(base_dir, employee['id']))

    if not _is_strictly_inside_directory(base_dir, emp_dir) or not os.path.isdir(emp_dir):
        return None

    candidates = []
    try:
        entries = list(os.scandir(emp_dir))
    except OSError:
        return None

    for entry in entries:
        name = entry.name
        if name.startswith('.'):
            continue

        candidate_path = os.path.join(emp_dir, name)
        # Ensure entry is a regular file strictly inside this employee's own directory
        if not os.path.isfile(candidate_path) or not _is_strictly_inside_directory(emp_dir, candidate_path):
            continue

        stem, ext_raw = os.path.splitext(name)
        ext = ext_raw.lower()
        mimetype = SUPPORTED_VERIFICATION_EXTENSIONS.get(ext)
        if not mimetype:
            continue

        if not is_valid_verification_file_bytes(candidate_path, ext):
            continue

        try:
            st = os.stat(candidate_path)
        except OSError:
            continue

        if st.st_size <= 0:
            continue

        is_custom = (stem.lower() != 'sample')
        candidates.append({
            'is_custom': is_custom,
            'mtime_ns': getattr(st, 'st_mtime_ns', int(st.st_mtime * 1_000_000_000)),
            'size_bytes': st.st_size,
            'path': os.path.realpath(candidate_path),
            'filename': name,
            'ext': ext,
            'mimetype': mimetype,
            'media_type': 'pdf' if ext == '.pdf' else 'image',
            'version': f"{int(getattr(st, 'st_mtime_ns', st.st_mtime))}-{st.st_size}",
        })

    if not candidates:
        return None

    candidates.sort(key=lambda item: (item['is_custom'], item['mtime_ns'], item['filename']), reverse=True)
    return candidates[0]


def sync_existing_employee_personal_fields():
    """
    Safely updates mobile_number and blood_group on existing Employee database
    records matching verified corporate IDs without creating duplicates or
    overwriting explicit privacy disclosure flags.
    """
    from models import db
    from models.employee import Employee

    changed = False
    for emp_id, priv in _EMPLOYEE_PRIVATE_CONTACTS.items():
        db_emp = Employee.query.filter_by(employee_id=emp_id).first()
        if not db_emp:
            continue
        if db_emp.mobile_number != priv['mobile_number']:
            db_emp.mobile_number = priv['mobile_number']
            changed = True
        if db_emp.blood_group != priv['blood_group']:
            db_emp.blood_group = priv['blood_group']
            changed = True

    if changed:
        db.session.commit()


def is_authorized_employee_viewer(employee, viewer_user):
    """
    Returns True only when viewer_user is an authenticated administrator or
    the authenticated employee owning this verification record.
    """
    if not employee or not viewer_user or not getattr(viewer_user, 'is_authenticated', False):
        return False

    viewer_role = (getattr(viewer_user, 'role', '') or '').strip().lower()
    if viewer_role == 'admin':
        return True

    viewer_email = (getattr(viewer_user, 'email', '') or '').strip().lower()
    emp_email = (employee.get('email') or '').strip().lower()
    return bool(viewer_email and emp_email and viewer_email == emp_email)


def update_employee_privacy_preferences(employee_id, show_mobile_publicly, show_blood_group_publicly, updated_by_user_id=None):
    """
    Persists public visibility toggles for Mobile Number and Blood Group in the
    database (both EmployeeVerificationPreference and matching Employee record if present).
    """
    employee = get_employee_by_id(employee_id)
    if not employee:
        return None

    from models import db
    from models.employee import Employee, EmployeeVerificationPreference

    pref = EmployeeVerificationPreference.query.filter_by(employee_id=employee['id']).first()
    if not pref:
        pref = EmployeeVerificationPreference(employee_id=employee['id'])
        db.session.add(pref)

    pref.show_mobile_publicly = bool(show_mobile_publicly)
    pref.show_blood_group_publicly = bool(show_blood_group_publicly)
    pref.updated_by_user_id = updated_by_user_id

    db_emp = Employee.query.filter_by(employee_id=employee['id']).first()
    if db_emp is not None:
        db_emp.show_mobile_publicly = bool(show_mobile_publicly)
        db_emp.show_blood_group_publicly = bool(show_blood_group_publicly)
        priv = _EMPLOYEE_PRIVATE_CONTACTS.get(employee['id'])
        if priv:
            if not db_emp.mobile_number:
                db_emp.mobile_number = priv['mobile_number']
            if not db_emp.blood_group:
                db_emp.blood_group = priv['blood_group']

    db.session.commit()
    return pref


def build_employee_verification_context(employee_id, app_root_path, configured_dir=None, viewer_user=None):
    """
    Assembles validated verification metadata from the registry, database (if present),
    and local verification media directory without exposing sensitive fields.

    Personal details (mobile_number, blood_group) are withheld from returned data unless
    explicitly enabled for public disclosure or accessed by an authorized employee/admin.
    """
    base_employee = get_employee_by_id(employee_id)
    if not base_employee:
        return None

    employee = dict(base_employee)
    private_defaults = _EMPLOYEE_PRIVATE_CONTACTS.get(employee['id'], {})
    resolved_mobile = private_defaults.get('mobile_number')
    resolved_blood_group = private_defaults.get('blood_group')
    show_mobile_publicly = False
    show_blood_group_publicly = False

    designation = None
    department = None
    date_of_joining = None
    db_valid = True

    try:
        from models.employee import Employee, EmployeeVerificationPreference
        db_emp = Employee.query.filter_by(employee_id=employee['id']).first()
        pref = EmployeeVerificationPreference.query.filter_by(employee_id=employee['id']).first()

        if db_emp is not None:
            status_norm = (db_emp.account_status or '').strip().lower()
            db_valid = (status_norm == 'active')
            if db_emp.job:
                if getattr(db_emp.job, 'title', None):
                    designation = db_emp.job.title.strip() or None
                if getattr(db_emp.job, 'department', None):
                    department = db_emp.job.department.strip() or None
            if db_emp.application:
                if not department and getattr(db_emp.application, 'department', None):
                    department = db_emp.application.department.strip() or None
                if getattr(db_emp.application, 'joining_date', None):
                    date_of_joining = db_emp.application.joining_date.strip() or None
            if not employee.get('email') and db_emp.candidate_email:
                employee['email'] = db_emp.candidate_email.strip().lower()
            if getattr(db_emp, 'mobile_number', None):
                resolved_mobile = db_emp.mobile_number.strip()
            if getattr(db_emp, 'blood_group', None):
                resolved_blood_group = db_emp.blood_group.strip()
            show_mobile_publicly = bool(getattr(db_emp, 'show_mobile_publicly', False))
            show_blood_group_publicly = bool(getattr(db_emp, 'show_blood_group_publicly', False))

        # Dedicated preference table overrides if present (e.g., when no onboarding Employee row exists)
        if pref is not None:
            show_mobile_publicly = bool(pref.show_mobile_publicly)
            show_blood_group_publicly = bool(pref.show_blood_group_publicly)
    except Exception:
        # Preserve verification availability even if DB tables are uninitialized
        pass

    employee['designation'] = designation
    employee['department'] = department
    employee['date_of_joining'] = date_of_joining

    doc_info = resolve_employee_verification_file(
        employee['id'],
        app_root_path,
        configured_dir=configured_dir,
    )

    is_verified = bool(doc_info is not None and db_valid)
    is_authorized_viewer = is_authorized_employee_viewer(employee, viewer_user)

    can_view_mobile = bool(is_verified and resolved_mobile and (is_authorized_viewer or show_mobile_publicly))
    can_view_blood_group = bool(is_verified and resolved_blood_group and (is_authorized_viewer or show_blood_group_publicly))

    # Strict security boundary: only populate private values in template context when authorized
    employee['mobile_number'] = resolved_mobile if can_view_mobile else None
    employee['blood_group'] = resolved_blood_group if can_view_blood_group else None
    employee['show_mobile_publicly'] = show_mobile_publicly
    employee['show_blood_group_publicly'] = show_blood_group_publicly

    employee['verification_status'] = 'VERIFIED' if is_verified else 'Unavailable'
    employee['employment_status'] = 'ACTIVE' if db_valid and doc_info is not None else 'INACTIVE'

    ist_now = datetime.now(timezone(timedelta(hours=5, minutes=30)))
    employee['verified_at_display'] = ist_now.strftime('%d %b %Y, %I:%M %p IST')

    authenticity_checks = [
        {
            'label': 'Employee record successfully verified',
            'passed': bool(is_verified),
        },
        {
            'label': 'Employee ID matches company records',
            'passed': bool(base_employee and base_employee.get('id') == str(employee_id).strip() and db_valid),
        },
        {
            'label': 'Official email associated with employee record',
            'passed': bool(employee.get('email')),
        },
        {
            'label': 'Employee photograph associated with the record',
            'passed': bool(doc_info is not None and doc_info.get('media_type') == 'image'),
        },
    ]

    return {
        'employee': employee,
        'doc_info': doc_info,
        'is_verified': is_verified,
        'is_authorized_viewer': is_authorized_viewer,
        'can_view_mobile': can_view_mobile,
        'can_view_blood_group': can_view_blood_group,
        'authenticity_checks': authenticity_checks,
    }
