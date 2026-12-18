# Anti-Matrix — Automatic Resume Storage Cleanup & Audit Report

**Document Reference:** `audit-reports/RESUME_STORAGE_CLEANUP_REPORT.md`  
**Platform:** Anti-Matrix (`https://antimatrix.co.in`)  
**Production Host Target:** `/var/www/anti-matrix`  
**Audit Date:** 03 December 2026  
**Status:** Automatic Post-Acknowledgment Cleanup Implemented & Tested in Working Copy (76/76 Tests Passing; Deployment & Existing Bulk Deletion Held Pending Explicit Approval)

---

## 1. Executive Summary

This report documents the storage audit and implementation of automatic, idempotent resume cleanup for the Anti-Matrix Careers & Recruitment Portal.

Under the new architecture:
1. Uploaded candidate resumes are stored securely in `UPLOAD_FOLDER_RESUMES` (`<app_root>/uploads/resumes`) while the application is saved and scheduled for the 5-minute acknowledgment delay.
2. While `application_success_email_status` is `Pending`, `Processing`, `Failed`, or `Failed_Max_Retries`, the resume remains available on disk and downloadable.
3. Strictly **after** the `Application Submitted Successfully` email is dispatched via Brevo (`SENT`), the cleanup engine atomically removes only that application's resume file, records `resume_cleanup_status = 'DELETED'` and the UTC `resume_deleted_at` timestamp, and preserves 100% of candidate records, Application IDs, email logs, and payment history.
4. Any transient filesystem deletion errors are recorded safely (`resume_cleanup_status = 'FAILED'`) without rolling back the email `SENT` state and are retried automatically in subsequent background scheduler cycles.
5. No existing production files were deleted during this audit.

---

## 2. Current Resume Storage Architecture & Audit Findings

### 2.1 Storage Location & Path Configuration (`config.py`)
- **Storage Type:** Local filesystem storage on the application host (`config.py` lines 328–330); no external object storage (e.g. S3/GCS) is configured.
- **Configured Directories:**
  - Resumes: `UPLOAD_FOLDER_RESUMES = os.path.join(BASE_DIR, 'uploads', 'resumes')`
  - Identity Documents (`aadhaar`, `pan`, `college_id`): `UPLOAD_FOLDER_DOCUMENTS = os.path.join(BASE_DIR, 'uploads', 'documents')`
  - Offer Letters / Generated PDFs/DOCX: `<BASE_DIR>/uploads/generated_documents`
  - Preview Cache: `<BASE_DIR>/uploads/preview_cache`
  - Document Templates: `<BASE_DIR>/uploads/templates`

### 2.2 Direct Audit Results (Working Environment + Connected PostgreSQL Database)

Executed via the read-only inspection script `scripts/audit_resume_storage.py`:

| Directory / Scope | File Count | Total Size (Bytes) | Total Size (MB) | Notes |
| :--- | :---: | :---: | :---: | :--- |
| **`uploads/resumes`** *(local workspace, excl. `.gitkeep`)* | **956** | 24,828 | 0.024 MB | Test-generated dummy PDFs (`dummy_patch_resume.pdf`, `resume_178875*.pdf`); 0 match active DB rows. |
| **`uploads/documents`** *(local workspace)* | **382** | 8,825 | 0.008 MB | Identity verification test stubs (`aadhaar_*.pdf`, `pan_*.pdf`). |
| **`uploads/generated_documents`** *(local workspace)* | **280** | 67,452,560 | 64.328 MB | Legacy generated `.docx` offer letters (`AM-APP-*_Offer_Letter.docx`). |
| **`uploads/preview_cache`** *(local workspace)* | **32** | 5,722,659 | 5.458 MB | Cached template preview outputs. |
| **`uploads/templates`** *(local workspace)* | **56** | 4,352,777 | 4.151 MB | Uploaded `.docx` master and job-specific templates. |

### 2.3 Connected PostgreSQL Database Classification (`job_applications`)

Inspection of the connected PostgreSQL database found **3** active `job_applications` rows:

| Application ID | Ack Email Status | Stored Directory Prefix (`resume_path`) | Present in Local `uploads/resumes` | Eligible for Post-Ack Cleanup? |
| :--- | :--- | :--- | :---: | :---: |
| `AM-APP-000588` | `Processing` | `/app/uploads/resumes` | No (hosted on server) | **No** (email not `SENT`) |
| `AM-APP-000589` | `Processing` | `/app/uploads/resumes` | No (hosted on server) | **No** (email not `SENT`) |
| `AM-APP-000590` | `Failed_Max_Retries` | `/app/uploads/resumes` | No (hosted on server) | **No** (email not `SENT`) |

- **Matched & Acknowledgment `SENT` (Eligible for cleanup):** **0** DB applications.
- **Matched & Email Pending / Processing / Failed (Must retain):** **3** DB rows (`AM-APP-000588`, `AM-APP-000589`, `AM-APP-000590`).
- **Orphaned / Unmatched Files (Local Workspace Disk):** **956** resume files (`24,828` bytes), **0** matched to active DB rows.

### 2.4 Live VPS `/var/www/anti-matrix` Access Scope Note
Direct SSH inspection from this local Windows workstation to `145.223.23.169` failed authentication (`root@145.223.23.169: Permission denied (publickey,password)`), as VPS access is provisioned exclusively via GitHub Actions deployment secrets (`VPS_SSH_PRIVATE_KEY` / `VPS_USER` in `.github/workflows/deploy.yml`).  
Consequently, exact on-disk file counts inside `/var/www/anti-matrix/uploads/` on the Hostinger VPS could not be directly enumerated from this environment. Once deployed, running the included strictly read-only script:

```bash
cd /var/www/anti-matrix
.venv/bin/python scripts/audit_resume_storage.py
```

will immediately output the exact VPS disk inventory for `/var/www/anti-matrix/uploads/` without modifying or deleting any files.

---

## 3. Automatic Email & Resume Cleanup Workflow

```
[Candidate Submits Application + Resume]
                  |
                  v
[Resume Saved to UPLOAD_FOLDER_RESUMES]
[JobApplication Committed (Ack Status: Pending, Cleanup Status: NOT_DELETED)]
                  |
                  v
[5-Minute Delay Window] -> Resume stays downloadable via Admin & Candidate portals
                  |
                  v
[Scheduler Worker OR Admin Manual/Retry Send Dispatches via Brevo API]
                  |
        +---------+---------+
        |                   |
   Delivery FAILED     Delivery SENT
        |                   |
        v                   v
[Status = FAILED]    [Commit Ack Status = SENT & EmailLog = SENT]
[Resume KEPT Safe]          |
                            v
                     [cleanup_application_resume(app)]
                       1. Verifies ack_status == 'SENT'
                       2. Checks idempotency (skip if already DELETED / ALREADY_MISSING)
                       3. Confines path strictly inside UPLOAD_FOLDER_RESUMES
                       4. Confirms no other application shares the filename
                       5. Removes exact resume file via os.remove()
                            |
                  +---------+---------+
                  |                   |
            OSError / Lock        Deleted OK
                  |                   |
                  v                   v
        [cleanup_status = FAILED]  [cleanup_status = DELETED]
        [Error & attempts logged]  [resume_deleted_at = UTC now]
        [Retried in next worker]   [Admin UI shows 'Resume: Automatically Deleted']
```

---

## 4. Implementation Summary & Files Changed

### 4.1 Model & Schema Tracking
- **[`models/job.py`](file:///c:/Users/Prave/Desktop/ANTI-MATRIX/ANTI-MATRIX-website/models/job.py)**:
  - Added non-destructive tracking fields on `JobApplication`:
    - `resume_cleanup_status` (`VARCHAR(30)`, default `'NOT_DELETED'`; values: `'NOT_DELETED'`, `'DELETED'`, `'ALREADY_MISSING'`, `'FAILED'`)
    - `resume_deleted_at` (`DateTime`, UTC timestamp of deletion)
    - `resume_cleanup_error` (`Text`, safe failure diagnostic)
    - `resume_cleanup_attempts` (`Integer`, default `0`)
  - Added properties `is_resume_deleted`, `has_downloadable_resume`, and `resume_deleted_at_ist`.

### 4.2 Cleanup Service & Schema Self-Healing
- **[`services/resume_cleanup_service.py`](file:///c:/Users/Prave/Desktop/ANTI-MATRIX/ANTI-MATRIX-website/services/resume_cleanup_service.py)** *(New)*:
  - `ensure_resume_cleanup_schema()`: Safely inspects `job_applications` and adds missing cleanup columns on SQLite or PostgreSQL without touching `app.py` startup guards (`ALLOW_STARTUP_DB_INIT=false`).
  - `resolve_application_resume_path()`: Enforces strict containment inside `UPLOAD_FOLDER_RESUMES` (`os.path.commonpath`), rejects traversal/external directories, maps legacy `/app/uploads/resumes/...` prefixes safely, and prevents deletion if any other `JobApplication` references the same filename.
  - `cleanup_application_resume()`: Strictly gated on `application_success_email_status == 'SENT'`, idempotent for already-cleaned rows, records timestamp & attempt count, and isolates filesystem errors from email status commits.
  - `retry_failed_resume_cleanups()`: Retries only `resume_cleanup_status == 'FAILED'` rows (attempts `< 5`), never bulk-deleting historical `'NOT_DELETED'` rows without approval.
  - `remove_temporary_files()`: Safely deletes orphaned files created during validation-rejected or duplicate-rejected submissions.

### 4.3 Email Dispatch & Route Integration
- **[`services/email_scheduler_service.py`](file:///c:/Users/Prave/Desktop/ANTI-MATRIX/ANTI-MATRIX-website/services/email_scheduler_service.py)**:
  - Invokes `ensure_resume_cleanup_schema()` before processing due emails, calls `cleanup_application_resume(app_instance)` immediately after committing a `Sent` acknowledgment email, and runs `retry_failed_resume_cleanups(exclude_ids=processed_cleanup_ids)` at the end of each cycle.
- **[`services/email_service.py`](file:///c:/Users/Prave/Desktop/ANTI-MATRIX/ANTI-MATRIX-website/services/email_service.py)**:
  - Calls `cleanup_application_resume(application)` immediately after `send_application_successful_email()` commits a `SENT` acknowledgment.
- **[`routes/main.py`](file:///c:/Users/Prave/Desktop/ANTI-MATRIX/ANTI-MATRIX-website/routes/main.py)**:
  - Registers `ensure_resume_cleanup_schema()` inside `ensure_core_database_schema()`.
  - Cleans up temporary uploaded files on form validation errors, duplicate-submission `IntegrityError`, and replaced draft resumes.
  - Updates `my_application_document()` to redirect cleanly with an informative notice if the resume was already automatically deleted or is missing on disk.
- **[`routes/admin.py`](file:///c:/Users/Prave/Desktop/ANTI-MATRIX/ANTI-MATRIX-website/routes/admin.py)**:
  - Updates `download_document()` to prevent dead file responses when `application.is_resume_deleted` is True or missing on disk, flashing a clear status message instead.

### 4.4 Admin & Candidate UI Updates
- **[`templates/admin/applications.html`](file:///c:/Users/Prave/Desktop/ANTI-MATRIX/ANTI-MATRIX-website/templates/admin/applications.html)**:
  - Keeps `Application Acknowledgment Sent` badge and adds `Resume: Automatically Deleted` underneath when `app.is_resume_deleted` is True.
  - Hides the resume icon download link in `Actions` once deleted (`{% if app.has_downloadable_resume %}`).
- **[`templates/admin/application_detail.html`](file:///c:/Users/Prave/Desktop/ANTI-MATRIX/ANTI-MATRIX-website/templates/admin/application_detail.html)**:
  - Header: Replaces `Download Resume` button with `Resume: Automatically Deleted` pill once deleted.
  - Card 2 (`Acknowledgment Email`): Displays `Acknowledgment Email Sent` badge and `Resume Storage: Resume: Automatically Deleted`.
  - Card 4 (`Position & Fee Details`): Replaces `View Resume` link with `Resume: Automatically Deleted` when deleted.
- **[`templates/pages/my_application_detail.html`](file:///c:/Users/Prave/Desktop/ANTI-MATRIX/ANTI-MATRIX-website/templates/pages/my_application_detail.html)**:
  - Replaces the `Download` link next to `Resume / CV` with a non-clickable `Automatically Deleted` pill once deleted (without exposing any recruitment stage information).

### 4.5 Audit Tooling & Verification Suite
- **[`scripts/audit_resume_storage.py`](file:///c:/Users/Prave/Desktop/ANTI-MATRIX/ANTI-MATRIX-website/scripts/audit_resume_storage.py)** *(New)*: Strictly read-only inventory audit script.
- **[`tests/test_resume_cleanup_after_acknowledgment.py`](file:///c:/Users/Prave/Desktop/ANTI-MATRIX/ANTI-MATRIX-website/tests/test_resume_cleanup_after_acknowledgment.py)** *(New)*: 10 comprehensive end-to-end verification tests.

---

## 5. Verification & Test Results

All 10 new cleanup tests and 66 existing regression tests passed cleanly after the final edit (**76/76 passed in 63.09s**):

```powershell
python -m pytest tests/test_resume_cleanup_after_acknowledgment.py tests/test_candidate_recruitment_status_visibility_removal.py tests/test_candidate_pipeline_and_payment_ui.py tests/test_candidate_applications_table_cleanup.py tests/test_single_acknowledgment_automation.py tests/test_single_acknowledgment_template.py tests/test_email_scheduler_worker_and_timezone.py tests/test_email_retry_event_keys.py -v
```

| Test Case (`test_resume_cleanup_after_acknowledgment.py`) | Scope Verified | Status |
| :--- | :--- | :---: |
| `test_01_submit_application_saves_resume_and_waits_five_minutes` | Submission saves resume; 0m scheduler run does not send email or delete file. | **PASSED** |
| `test_02_resume_remains_downloadable_while_email_pending` | Admin and candidate resume downloads succeed while email is Pending. | **PASSED** |
| `test_03_resume_deleted_only_after_scheduler_email_sent_and_other_files_untouched` | Due email triggers deletion of target resume only; Aadhaar & pending candidate resumes intact. | **PASSED** |
| `test_04_failed_email_delivery_does_not_delete_resume` | Brevo delivery failure leaves resume intact; direct cleanup call refuses when not `SENT`. | **PASSED** |
| `test_05_manual_or_retry_email_send_deletes_resume_on_success` | Direct `send_application_successful_email` triggers deletion on `SENT`. | **PASSED** |
| `test_06_application_data_and_email_logs_preserved_after_deletion` | Candidate profile, ID, job, duration, payment, and `EmailLog` preserved after deletion. | **PASSED** |
| `test_07_idempotent_cleanup_does_not_fail_or_overwrite_timestamp` | Repeated cleanup calls succeed as safe no-ops without modifying `resume_deleted_at`. | **PASSED** |
| `test_08_cleanup_failure_logged_safely_and_retried_in_background` | Mocked `PermissionError` marks `FAILED` without rolling back `SENT` email; next worker cycle deletes file cleanly. | **PASSED** |
| `test_09_security_blocks_deletion_outside_resumes_folder` | Path traversal / external path rejected; external file untouched. | **PASSED** |
| `test_10_admin_ui_displays_deleted_status_and_hides_download_links` | Admin list/detail views display `Acknowledgment Email Sent` and `Resume: Automatically Deleted`, hide download buttons, and redirect direct resume download calls safely. | **PASSED** |

**Existing Regression Suites Verified Together:**
- `test_candidate_recruitment_status_visibility_removal.py`: **9/9 PASSED**
- `test_candidate_pipeline_and_payment_ui.py`: **7/7 PASSED**
- `test_candidate_applications_table_cleanup.py`: **12/12 PASSED**
- `test_single_acknowledgment_automation.py`: **16/16 PASSED**
- `test_single_acknowledgment_template.py`: **9/9 PASSED**
- `test_email_scheduler_worker_and_timezone.py`: **6/6 PASSED**
- `test_email_retry_event_keys.py`: **7/7 PASSED**

---

## 6. Legacy Bulk Cleanup Plan (Awaiting Explicit Approval)

No bulk deletion of existing files has been performed. Upon your approval:

1. **Step 1 — Production VPS Inventory:** Run `scripts/audit_resume_storage.py` on `/var/www/anti-matrix` after deployment to capture exact VPS counts across `/var/www/anti-matrix/uploads/*`.
2. **Step 2 — Eligible Legacy Resumes:** For any pre-existing applications where `application_success_email_status = 'SENT'`, delete only their matched resume files inside `/var/www/anti-matrix/uploads/resumes` and update `resume_cleanup_status = 'DELETED'`.
3. **Step 3 — Orphaned Local/Test Resumes:** In the local workspace (`uploads/resumes`), 956 unmatched test files (`24,828` bytes) can be purged safely while preserving `.gitkeep`. On VPS, any unmatched files in `uploads/resumes` should be reviewed by modification timestamp before removal.
4. **Step 4 — Additional Storage Optimization Opportunities:**
   - **`uploads/generated_documents` (~64.33 MB locally, 280 files):** Offer letter `.docx` copies are retained indefinitely; archiving or deleting old preview/superseded copies after email dispatch can reclaim substantial disk space.
   - **`uploads/preview_cache` (~5.46 MB locally, 32 files):** Safe candidate for periodic TTL cleanup (e.g., files older than 24 hours).
   - **Future Validation Guard (`routes/main.py`):** Implemented — temporary files from rejected or duplicate-blocked submissions are now removed immediately instead of accumulating on disk.

---

## 7. Production Safety Checklist

- `app.py` was **not** modified; `ALLOW_STARTUP_DB_INIT=false` and startup guards remain untouched.
- `.env`, Brevo secrets, Cashfree configuration, and other hosted websites were **not** modified.
- No database tables were dropped or truncated; schema evolution uses idempotent `ADD COLUMN IF NOT EXISTS`.
- No `git reset --hard`, `rsync --delete`, production deployment, or Gunicorn restart was executed.
