"""
Anti-Matrix — Read-Only Resume & Upload Storage Audit Script
===========================================================
Inspects local or VPS upload directories without deleting or modifying any files
or database records. Classifies:
  - Total files and byte/MB usage across all upload folders
  - Database-matched resumes (eligible SENT vs. non-eligible PENDING/FAILED)
  - Orphaned/unmatched files on disk
"""

import os
import sys

# Ensure project root is on sys.path when invoked as `python scripts/audit_resume_storage.py`
ROOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT_DIR not in sys.path:
    sys.path.insert(0, ROOT_DIR)

from app import create_app
from models import JobApplication


def dir_stats(folder_path):
    if not folder_path or not os.path.exists(folder_path):
        return [], 0
    files = []
    total_bytes = 0
    for entry in os.scandir(folder_path):
        if entry.is_file() and not entry.name.startswith('.'):
            sz = entry.stat().st_size
            files.append((entry.name, sz))
            total_bytes += sz
    return files, total_bytes


def run_read_only_audit():
    app = create_app()
    with app.app_context():
        uploads_root = os.path.join(app.root_path, 'uploads')
        resumes_dir = app.config.get('UPLOAD_FOLDER_RESUMES', os.path.join(uploads_root, 'resumes'))
        docs_dir = app.config.get('UPLOAD_FOLDER_DOCUMENTS', os.path.join(uploads_root, 'documents'))
        gen_dir = os.path.join(uploads_root, 'generated_documents')
        preview_dir = os.path.join(uploads_root, 'preview_cache')
        tmpl_dir = os.path.join(uploads_root, 'templates')

        print("=== ANTI-MATRIX STORAGE AUDIT (READ-ONLY) ===")
        print(f"Resumes Dir: {resumes_dir}")

        for label, dpath in [
            ('resumes', resumes_dir),
            ('documents', docs_dir),
            ('generated_documents', gen_dir),
            ('preview_cache', preview_dir),
            ('templates', tmpl_dir),
        ]:
            flist, total_b = dir_stats(dpath)
            print(f"DIR [{label}]: files={len(flist)}, bytes={total_b} ({total_b / (1024 * 1024):.3f} MB)")

        from sqlalchemy import text
        from models import db

        rows = db.session.execute(text("""
            SELECT id, application_code, application_success_email_status, resume_filename, resume_path
            FROM job_applications
            ORDER BY id
        """)).fetchall()

        db_by_fname = {}
        for row in rows:
            app_id, app_code, ack_st, r_fname, r_path = row
            fname = os.path.basename((r_fname or '').strip())
            code = app_code or f"AM-APP-{app_id:06d}"
            if fname and fname != 'NOT_PROVIDED':
                db_by_fname.setdefault(fname, []).append((app_id, code, ack_st, r_path))

        resume_files, _ = dir_stats(resumes_dir)
        matched_sent = []
        matched_pending_or_other = []
        orphaned = []

        for fname, sz in resume_files:
            matched_apps = db_by_fname.get(fname)
            if not matched_apps:
                orphaned.append((fname, sz))
            else:
                all_sent = all(
                    (item[2] or '').strip().upper() == 'SENT'
                    for item in matched_apps
                )
                if all_sent:
                    matched_sent.append((fname, sz, [item[1] for item in matched_apps]))
                else:
                    matched_pending_or_other.append((fname, sz, [(item[1], item[2]) for item in matched_apps]))

        print("\n--- RESUME CLASSIFICATION ---")
        print(f"DB JobApplication rows: {len(rows)}")
        print(f"Disk resume files (excluding dotfiles): {len(resume_files)}")
        print(f"Matched & Acknowledgment SENT (Eligible): {len(matched_sent)} files ({sum(x[1] for x in matched_sent)} bytes)")
        print(f"Matched & Email Pending/Processing/Failed (Retain): {len(matched_pending_or_other)} files ({sum(x[1] for x in matched_pending_or_other)} bytes)")
        print(f"Orphaned / Unmatched on Disk: {len(orphaned)} files ({sum(x[1] for x in orphaned)} bytes)")

        if rows:
            print("\n--- DB APPLICATION RESUME RECORDS ---")
            for app_id, app_code, ack_st, r_fname, r_path in rows:
                code = app_code or f"AM-APP-{app_id:06d}"
                path_dir = os.path.dirname(r_path or '')
                exists_local = bool(r_fname and os.path.exists(os.path.join(resumes_dir, os.path.basename(r_fname))))
                print(f"  {code}: ack={ack_st}, stored_dir={path_dir}, present_in_current_resumes_dir={exists_local}")


if __name__ == '__main__':
    run_read_only_audit()
