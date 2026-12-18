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


# Immutable mapping of verified employees and their permanent QR routes
VERIFIED_EMPLOYEES = OrderedDict([
    ('AM2008', {'id': 'AM2008', 'name': 'ROHIT R', 'route': '/rohit-AM2008'}),
    ('AM0907', {'id': 'AM0907', 'name': 'PRAVEEN R', 'route': '/praveen-AM0907'}),
    ('AM0503', {'id': 'AM0503', 'name': 'BHARATH BABU N', 'route': '/bharath-babu-AM0503'}),
    ('AM1405', {'id': 'AM1405', 'name': 'SATHISH KUMAR D', 'route': '/sathish-kumar-AM1405'}),
])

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
