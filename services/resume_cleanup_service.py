"""
Anti-Matrix — Automatic Resume Storage Cleanup Service
======================================================
Deletes uploaded candidate resume files from server storage strictly AFTER
the application acknowledgment email has been successfully delivered.

Design invariants:
1. Never delete before `application_success_email_status` is 'SENT' / 'Sent'.
2. Never delete if email delivery failed, is pending, or is processing.
3. Confine deletions strictly inside the configured `UPLOAD_FOLDER_RESUMES` directory.
4. Preserve all database application records, candidate profiles, logs, and unrelated files.
5. Idempotent execution: repeated cleanup calls do not error or alter completed records.
6. Transient deletion errors are recorded safely and retried in the background.
"""

import os
from datetime import datetime, timezone
from flask import current_app
from sqlalchemy import inspect, text
from models import db, JobApplication


_RESUME_CLEANUP_SCHEMA_READY = False


def ensure_resume_cleanup_schema():
    """
    Non-destructively ensures resume cleanup tracking columns exist on `job_applications`.
    Safe for both SQLite and PostgreSQL without modifying app.py startup guards.
    """
    global _RESUME_CLEANUP_SCHEMA_READY
    if _RESUME_CLEANUP_SCHEMA_READY:
        return True

    try:
        inspector = inspect(db.engine)
        if 'job_applications' not in inspector.get_table_names():
            return False

        cols = {c['name'] for c in inspector.get_columns('job_applications')}
        is_sqlite = (db.engine.dialect.name == 'sqlite')
        dt_type = "DATETIME" if is_sqlite else "TIMESTAMP"

        statements = []
        if 'resume_cleanup_status' not in cols:
            if is_sqlite:
                statements.append("ALTER TABLE job_applications ADD COLUMN resume_cleanup_status VARCHAR(30) DEFAULT 'NOT_DELETED' NOT NULL")
            else:
                statements.append("ALTER TABLE job_applications ADD COLUMN IF NOT EXISTS resume_cleanup_status VARCHAR(30) DEFAULT 'NOT_DELETED' NOT NULL")

        if 'resume_deleted_at' not in cols:
            if is_sqlite:
                statements.append(f"ALTER TABLE job_applications ADD COLUMN resume_deleted_at {dt_type}")
            else:
                statements.append(f"ALTER TABLE job_applications ADD COLUMN IF NOT EXISTS resume_deleted_at {dt_type}")

        if 'resume_cleanup_error' not in cols:
            if is_sqlite:
                statements.append("ALTER TABLE job_applications ADD COLUMN resume_cleanup_error TEXT")
            else:
                statements.append("ALTER TABLE job_applications ADD COLUMN IF NOT EXISTS resume_cleanup_error TEXT")

        if 'resume_cleanup_attempts' not in cols:
            if is_sqlite:
                statements.append("ALTER TABLE job_applications ADD COLUMN resume_cleanup_attempts INTEGER DEFAULT 0 NOT NULL")
            else:
                statements.append("ALTER TABLE job_applications ADD COLUMN IF NOT EXISTS resume_cleanup_attempts INTEGER DEFAULT 0 NOT NULL")

        if statements:
            with db.engine.begin() as conn:
                for stmt in statements:
                    conn.execute(text(stmt))

        _RESUME_CLEANUP_SCHEMA_READY = True
        return True
    except Exception as exc:
        if current_app:
            current_app.logger.warning(f"[ResumeCleanup] Schema self-heal note: {exc}")
        return False


def get_resumes_upload_dir():
    """Returns the canonical, absolute path to the resumes upload directory."""
    if current_app:
        raw_dir = current_app.config.get(
            'UPLOAD_FOLDER_RESUMES',
            os.path.join(current_app.root_path, 'uploads', 'resumes')
        )
    else:
        raw_dir = os.path.join(os.getcwd(), 'uploads', 'resumes')
    return os.path.realpath(raw_dir)


def _is_within_directory(base_dir, target_path):
    """Prevents directory traversal or accidental deletion outside the resumes folder."""
    try:
        real_base = os.path.realpath(base_dir)
        real_target = os.path.realpath(target_path)
        return os.path.commonpath([real_base, real_target]) == real_base and real_target != real_base
    except Exception:
        return False


def resolve_application_resume_path(application):
    """
    Safely resolves the on-disk file path for an application's resume.
    Only returns paths strictly inside the configured resumes directory.
    Prevents deleting files shared with any other application or special files like '.gitkeep'.
    Returns: (target_path: str | None, reason: str | None)
    """
    if not application:
        return None, "Invalid application record."

    raw_fname = (application.resume_filename or '').strip()
    raw_path = (application.resume_path or '').strip()

    if not raw_fname or raw_fname == 'NOT_PROVIDED':
        return None, "No resume filename recorded for this application."

    safe_fname = os.path.basename(raw_fname)
    if not safe_fname or safe_fname.startswith('.'):
        return None, "Invalid or protected resume filename."

    resumes_dir = get_resumes_upload_dir()

    # Prefer explicit stored resume_path ONLY if it resides strictly inside resumes_dir
    candidate_paths = []
    if raw_path:
        norm_raw_dir = os.path.dirname(raw_path).replace('\\', '/')
        if _is_within_directory(resumes_dir, raw_path):
            candidate_paths.append(os.path.realpath(raw_path))
        elif os.path.isabs(raw_path) and norm_raw_dir.endswith('/uploads/resumes'):
            # Legacy container path mapping (e.g. /app/uploads/resumes/<file> -> local resumes_dir/<file>)
            mapped = os.path.realpath(os.path.join(resumes_dir, os.path.basename(raw_path)))
            if _is_within_directory(resumes_dir, mapped):
                candidate_paths.append(mapped)
        else:
            return None, "Security block: resume_path falls outside allowed resumes upload directory."
    else:
        fallback = os.path.realpath(os.path.join(resumes_dir, safe_fname))
        if _is_within_directory(resumes_dir, fallback):
            candidate_paths.append(fallback)

    if not candidate_paths:
        return None, "Security block: resume path falls outside allowed resumes upload directory."

    # Pick existing path first, otherwise primary candidate path inside resumes_dir
    target_path = next((p for p in candidate_paths if os.path.exists(p)), candidate_paths[0])

    # Shared-file safety guard: do not delete if another application row references the same filename
    target_basename = os.path.basename(target_path)
    try:
        other_refs = JobApplication.query.filter(
            JobApplication.id != application.id,
            JobApplication.resume_filename == target_basename
        ).count()
        if other_refs > 0:
            return None, f"Skipped deletion: resume filename '{target_basename}' is referenced by another application."
    except Exception:
        pass

    return target_path, None


def cleanup_application_resume(application, force=False):
    """
    Automatically deletes the resume file for an application ONLY after its
    acknowledgment email has been successfully delivered (`SENT`).

    Idempotent, audit-logged on the JobApplication row, and safe on failures.
    Returns: (success: bool, message: str)
    """
    if not application:
        return False, "Invalid application record."

    ensure_resume_cleanup_schema()

    ack_status = (application.application_success_email_status or '').strip().upper()
    if ack_status != 'SENT':
        return False, (
            f"Resume cleanup blocked for {application.formatted_code}: "
            f"acknowledgment email status is '{application.application_success_email_status}', not SENT."
        )

    cleanup_status = (application.resume_cleanup_status or 'NOT_DELETED').strip().upper()
    if cleanup_status in ('DELETED', 'ALREADY_MISSING') and not force:
        return True, f"Resume cleanup already completed for {application.formatted_code}."

    target_path, err_reason = resolve_application_resume_path(application)
    if target_path is None:
        if err_reason and 'No resume filename' in err_reason:
            return False, err_reason
        application.resume_cleanup_attempts = (application.resume_cleanup_attempts or 0) + 1
        application.resume_cleanup_status = 'FAILED'
        application.resume_cleanup_error = err_reason or "Could not resolve safe resume path."
        try:
            db.session.commit()
        except Exception:
            db.session.rollback()
        if current_app:
            current_app.logger.warning(f"[ResumeCleanup] {application.formatted_code}: {application.resume_cleanup_error}")
        return False, application.resume_cleanup_error

    application.resume_cleanup_attempts = (application.resume_cleanup_attempts or 0) + 1
    now_utc = datetime.now(timezone.utc)

    if os.path.exists(target_path):
        try:
            if os.path.isfile(target_path):
                os.remove(target_path)
            else:
                raise OSError("Target resume path is not a regular file.")

            application.resume_cleanup_status = 'DELETED'
            application.resume_deleted_at = now_utc
            application.resume_cleanup_error = None
            db.session.commit()

            if current_app:
                current_app.logger.info(
                    f"[ResumeCleanup] Deleted resume for {application.formatted_code} "
                    f"at {now_utc.isoformat()} (file={os.path.basename(target_path)})."
                )
            return True, f"Resume automatically deleted for {application.formatted_code}."

        except Exception as exc:
            try:
                application.resume_cleanup_status = 'FAILED'
                application.resume_cleanup_error = str(exc)[:500]
                db.session.commit()
            except Exception:
                db.session.rollback()

            if current_app:
                current_app.logger.warning(
                    f"[ResumeCleanup] Failed deleting resume for {application.formatted_code}: {exc}"
                )
            return False, f"Resume deletion failed for {application.formatted_code}: {exc}"
    else:
        application.resume_cleanup_status = 'ALREADY_MISSING'
        application.resume_deleted_at = now_utc
        application.resume_cleanup_error = None
        try:
            db.session.commit()
        except Exception:
            db.session.rollback()

        if current_app:
            current_app.logger.info(
                f"[ResumeCleanup] Resume file already absent on disk for {application.formatted_code}; "
                f"marked ALREADY_MISSING at {now_utc.isoformat()}."
            )
        return True, f"Resume file already absent on disk for {application.formatted_code}."


def retry_failed_resume_cleanups(max_attempts=5, exclude_ids=None):
    """
    Background retry worker for resume deletions that previously failed (status='FAILED').
    Strictly avoids bulk-deleting pre-existing legacy rows whose status is 'NOT_DELETED'.
    Returns count of newly succeeded cleanups.
    """
    ensure_resume_cleanup_schema()
    cleaned_count = 0
    excluded = set(exclude_ids or [])
    try:
        failed_apps = JobApplication.query.filter(
            JobApplication.application_success_email_status.in_(['Sent', 'SENT']),
            JobApplication.resume_cleanup_status == 'FAILED',
            JobApplication.resume_cleanup_attempts < max_attempts
        ).all()

        for app_record in failed_apps:
            if app_record.id in excluded:
                continue
            ok, _ = cleanup_application_resume(app_record)
            if ok:
                cleaned_count += 1
    except Exception as exc:
        if current_app:
            current_app.logger.warning(f"[ResumeCleanupRetry] Error during retry cycle: {exc}")
    return cleaned_count


def remove_temporary_files(paths):
    """
    Safely cleans up temporary/orphan files saved during rejected or duplicate form submissions.
    Confined strictly to `uploads/resumes` and `uploads/documents`.
    """
    if not paths:
        return 0
    allowed_dirs = []
    if current_app:
        allowed_dirs.append(os.path.realpath(current_app.config.get('UPLOAD_FOLDER_RESUMES', os.path.join(current_app.root_path, 'uploads', 'resumes'))))
        allowed_dirs.append(os.path.realpath(current_app.config.get('UPLOAD_FOLDER_DOCUMENTS', os.path.join(current_app.root_path, 'uploads', 'documents'))))
    else:
        allowed_dirs.append(os.path.realpath(os.path.join(os.getcwd(), 'uploads', 'resumes')))
        allowed_dirs.append(os.path.realpath(os.path.join(os.getcwd(), 'uploads', 'documents')))

    removed = 0
    for fpath in paths:
        if not fpath:
            continue
        try:
            real_f = os.path.realpath(fpath)
            if any(_is_within_directory(d, real_f) for d in allowed_dirs) and os.path.isfile(real_f):
                os.remove(real_f)
                removed += 1
        except Exception:
            pass
    return removed
