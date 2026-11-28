# Anti-Matrix — Candidate Recruitment Status Visibility Removal Report

**Document Reference:** `audit-reports/CANDIDATE_RECRUITMENT_STATUS_VISIBILITY_REMOVAL_REPORT.md`  
**Platform:** Anti-Matrix (`https://antimatrix.co.in`)  
**Target Candidate Routes:**  
- `/my-applications/<application_id>` (Candidate Application Detail & Submission Dossier)  
- `/my-applications` (Candidate Applications Hub)  
**Operating Environment:** Ubuntu 24.04 LTS, Python 3.12, Flask 3.x, Gunicorn, Nginx  
**Author:** Anti-Matrix Engineering & Technical Architecture Team  
**Date:** 28 November 2026  
**Status:** Implementation Complete & Fully Verified in Working Copy (Deployment Hold Active)

---

## 1. Executive Summary

This report documents the complete removal of candidate-facing recruitment status and pipeline visibility from the Anti-Matrix applicant portal.

In accordance with Anti-Matrix's operational policy, candidate evaluation is conducted privately by the recruitment team. Candidates can review their submitted dossier, verify application details, and download their uploaded documents at any time, but cannot track internal recruitment stages (Applied, Under Review, Shortlisted, Rejected) through the web portal.

All candidate communication is handled strictly via email:
1. **Application Submission:** Candidate successfully submits their application.
2. **Database Persistence:** Candidate application is assigned a permanent unique Application ID (`AM-APP-######`) and saved to the database.
3. **5-Minute Acknowledgment Email:** Exactly five minutes after submission, the single automated `Application Submitted Successfully` email is dispatched. This email confirms that the application has been received, is currently under review by the recruitment team, and that shortlisted candidates will receive further instructions via a separate email.
4. **Subsequent Communication:** Any future shortlisting or interview invitations will be communicated exclusively via dedicated, authorized direct email channels.
5. **No Portal Leakage:** Internal recruitment stage changes never trigger automated emails, never create rejection emails, and are never exposed in the candidate portal.

---

## 2. Elements Removed from Candidate Portal

### 2.1 Candidate Application Detail Page (`/my-applications/<application_id>`)

The entire **Recruitment Pipeline Status** card and all associated indicators were completely excised from `templates/pages/my_application_detail.html`:

| Component Removed | Code / Visual Representation | Verification |
| :--- | :--- | :---: |
| **Recruitment Pipeline Status Heading** | `Recruitment Pipeline Status` uppercase section header | **Removed** |
| **Submitted Stage Indicator** | Step 1 numbered/checked circle (`✓ Submitted`) | **Removed** |
| **Under Review Stage Indicator** | Step 2 numbered/checked circle (`2 Under Review`) | **Removed** |
| **Shortlisted Stage Indicator** | Step 3 numbered/starred circle (`3 Shortlisted` / `★ Shortlisted`) | **Removed** |
| **Pending Evaluation Message** | Subtitle text: `Pending Evaluation` | **Removed** |
| **Awaiting Decision Message** | Subtitle text: `Awaiting Decision` | **Removed** |
| **In Evaluation / Current Stage Badge** | Subtitle text: `In Evaluation • Current Stage` and `Current` chip | **Removed** |
| **Offer / Hired / Concluded States** | Subtitles: `Offer Process`, `Offer Formalized`, `Hired as Intern`, `Application Concluded` | **Removed** |
| **Header Status Badge** | `<span class="badge-status {{ app.status_badge_class }}">` displaying `app.status_display` | **Removed** |
| **Alternative Status Components** | Zero replacement status components rendered | **Confirmed Absent** |

### 2.2 Candidate Applications Hub (`/my-applications`)

The main listing page `templates/pages/my_applications.html` was updated to remove all recruitment decision indicators from application cards:

| Component Removed | Location | Reason for Removal |
| :--- | :--- | :--- |
| **Header Evaluation Copy** | Hero subtitle text | Changed from *"Track your submitted applications, review evaluation stages..."* to *"View your submitted applications and uploaded documents."* |
| **Card Status Badge** | Top right of application card | Removed `<span class="badge-status {{ app.status_badge_class }}">` displaying `Applied`, `Under Review`, `Shortlisted`, or `Rejected`. |
| **Current Stage Metadata** | Card footer metadata row | Removed `<div><span>Current Stage</span><div>{{ app.status_display }}</div></div>`. |

---

## 3. Retained Candidate-Facing Features & Layout

The candidate application details view (`/my-applications/<application_id>`) now focuses entirely on confirming submitted application data and providing access to uploaded documents:

```
+-------------------------------------------------------------------------------------------------------+
|  <- Back to My Applications                                                                           |
|                                                                                                       |
|  [AM-APP-000601]  [1 Month]                                                                           |
|  Autonomous Systems Engineer                                                                          |
|  Job Code: JB2001 • Autonomous Systems • Applied on 28 November 2026                                   |
|                                                                                                       |
|  +----------------------------------------------------+  +-----------------------------------------+  |
|  | Personal Information                               |  | Uploaded Documents                      |  |
|  | Full Name: Priya Sundaram                          |  | [icon] Resume / CV         [Download]   |  |
|  | Email Address: priya@example.com                   |  | [icon] Aadhaar Card        [Download]   |  |
|  | Phone Number: 9876543210                           |  | [icon] College ID          [Download]   |  |
|  | College / University: IIT Madras                   |  +-----------------------------------------+  |
|  +----------------------------------------------------+  | Online Profiles                         |  |
|  | Statements & Cover Letter                          |  | [icon] Portfolio Website    [link]      |  |
|  | Why Anti-Matrix?                                   |  | [icon] LinkedIn Profile     [link]      |  |
|  | ...                                                |  | [icon] GitHub Profile       [link]      |  |
|  +----------------------------------------------------+  +-----------------------------------------+  |
+-------------------------------------------------------------------------------------------------------+
```

### Complete Inventory of Retained Information:
1. **Application ID:** Prominently displayed in monospace (`AM-APP-######`, e.g. `AM-APP-000601`).
2. **Job Title:** The official title of the opening applied for.
3. **Job Code:** Formatted code (`JB####`, e.g. `JB2001`).
4. **Job Domain / Department:** Department tag (e.g. `Autonomous Systems`).
5. **Application Date:** Exact submission date formatted as `DD MMMM YYYY`.
6. **Program Duration:** Structured duration badge (`1 Month` or `3 Months`).
7. **Personal Information:** Candidate full name, verified email address, phone number, and college/university.
8. **Professional Statements:** Cover letter and "Why Anti-Matrix?" answers (when provided).
9. **Uploaded Documents:** Structured list of submitted documents (Resume/CV, Aadhaar card, PAN card, College ID) with secure direct download action buttons.
10. **Resume Download Action:** Secure endpoint `/my-applications/<app_id>/document/resume` verifying candidate ownership before delivery.
11. **Online Profiles:** Links to external portfolio, LinkedIn, and GitHub profiles.
12. **Navigation:** Back button returning to `/my-applications`.

---

## 4. Email-Only Communication Workflow Specification

The recruitment architecture operates strictly on an asynchronous, email-driven communication model:

```
[Candidate Submits Application]
              |
              v
[Database Commit: AM-APP-###### generated]
              |
              v (Wait exactly 5 minutes)
[Restart-Safe Scheduler Worker]
              |
              v
[Dispatches Single Acknowledgment Email via Brevo API]
  Subject: Application Received Successfully - Anti-Matrix | {{application_id}}
  Body: Confirms submission, states application is under review,
        advises candidate they will be contacted if shortlisted.
              |
              v
[Internal Administrative Review (/admin/applications)]
  Admin evaluates credentials, reviews resume, and manages stage.
  NO automated emails dispatched on stage change (Under Review / Shortlisted / Rejected).
              |
              v
[Candidate Portal (/my-applications)]
  Displays ONLY submitted data and documents.
  Zero visibility into internal review decisions or recruitment stage.
```

- **Single Automated Email:** Only one automated recruitment email exists in Anti-Matrix: `Application Submitted Successfully`, sent 5 minutes after submission.
- **Stage Isolation:** Changing stages internally between `Applied`, `Under Review`, `Shortlisted`, and `Rejected` triggers zero outbound emails.
- **No Rejection Emails:** Rejection decisions remain internal and do not dispatch automated rejection emails.
- **Future Shortlisting:** If a candidate is shortlisted for technical interviews, communication is initiated through a separate authorized email workflow.

---

## 5. Preservation of Admin Functionality & Database Records

The status removal is strictly isolated to candidate-facing views. All administrative workflows and database integrity remain completely untouched:

1. **Admin Applications Hub (`/admin/applications`):**
   - Administrators retain complete visibility of all candidate submissions.
   - 7 clean columns: Application ID, Candidate Name, Position, Duration, Acknowledgment Email status (`Scheduled — 04:59` live countdown, `Sent`, `Failed`), Applied Date, and Actions.
2. **Admin Candidate Detail Dossier (`/admin/applications/<app_id>`):**
   - Retains full candidate contact info, academic records, resume download link, and internal recruitment stage manager.
   - Administrators can update candidate stage internally (`Applied`, `Under Review`, `Shortlisted`, `Rejected`).
3. **Database Records Fully Preserved:**
   - `JobApplication.status` and `JobApplication.application_status` preserve historical stage values.
   - `JobApplication.payment_status` preserves payment state (`paid`, `pending`, `failed`).
   - `JobApplication.application_fee` preserves fee records (199, 399).
   - Zero database columns or tables dropped; `ALLOW_STARTUP_DB_INIT=false` remains enforced.
4. **Security & Ownership:**
   - Authentication and authorization checks in `routes/main.py` continue ensuring candidates can only access their own applications (`application.user_id == current_user.id`).

---

## 6. Files Changed

### 6.1 Modified Templates
- **`templates/pages/my_application_detail.html`**
  - Removed top status badge `<span class="badge-status {{ app.status_badge_class }}">`.
  - Removed entire `Recruitment Pipeline Status` timeline card (110 lines of timeline HTML, steps 1-3, checkmarks, current badges, and evaluation messages).
- **`templates/pages/my_applications.html`**
  - Updated header copy to focus on application viewing and document access.
  - Removed top card status badge `<span class="badge-status {{ app.status_badge_class }}">`.
  - Removed `Current Stage` metadata block from application card footer.

### 6.2 Updated & Created Test Suites
- **`tests/test_candidate_pipeline_and_payment_ui.py` (Modified)**
  - Updated 4 test methods to assert that `Recruitment Pipeline Status`, `Current Stage`, and stage labels are strictly absent from candidate-facing pages.
  - Updated stage change tests to verify internal DB transitions without candidate portal leakage.
- **`tests/test_candidate_recruitment_status_visibility_removal.py` (Created)**
  - 9 dedicated verification tests verifying pipeline removal, information retention, listing card cleanup, stage transition isolation, cross-user security, and admin dossier integrity.

---

## 7. Testing & Verification Audit Matrix

All 9 dedicated tests in `tests/test_candidate_recruitment_status_visibility_removal.py` passed with 100% success:

| Test ID | Test Scope | Verification Target | Result | Evidence |
| :---: | :--- | :--- | :---: | :--- |
| **TC-01** | Pipeline Removal | `Recruitment Pipeline Status`, stages, evaluation messages, and circles absent from detail view. | **PASSED** | `test_01_recruitment_pipeline_status_section_completely_removed` |
| **TC-02** | Retained Details | Application ID, Job Title, Job Code, Department, Date, Duration, Personal Info, and Resume link accessible. | **PASSED** | `test_02_candidate_details_page_retains_all_required_information` |
| **TC-03** | My Applications Listing | Stage badges and `Current Stage` labels absent from candidate application cards. | **PASSED** | `test_03_my_applications_listing_removes_recruitment_stage_indicators` |
| **TC-04** | Under Review Privacy | Admin changes stage to `Under Review` -> DB updates internally; candidate portal displays zero stage info. | **PASSED** | `test_04_admin_stage_changes_to_under_review_not_visible_to_candidate` |
| **TC-05** | Shortlisted Privacy | Admin changes stage to `Shortlisted` -> DB updates internally; candidate portal displays zero stage info. | **PASSED** | `test_05_admin_stage_changes_to_shortlisted_not_visible_to_candidate` |
| **TC-06** | Rejected Privacy | Admin changes stage to `Rejected` -> DB updates internally; candidate portal displays zero stage info. | **PASSED** | `test_06_admin_stage_changes_to_rejected_not_visible_to_candidate` |
| **TC-07** | Authorization Security | User B (Bob) receives HTTP 404 when attempting to view User A's (Priya's) application. | **PASSED** | `test_07_candidate_cannot_view_another_candidates_application` |
| **TC-08** | Admin Dossier Integrity | Administrator accessing `/admin/applications/<id>` retains full access to internal stage and resume. | **PASSED** | `test_08_admin_can_view_candidate_detail_and_internal_stage` |
| **TC-09** | Database Preservation | Database records, stage values, user IDs, and fee records remain 100% intact. | **PASSED** | `test_09_database_records_and_stages_fully_preserved` |

### Combined Test Suite Execution (66/66 Passed)

The full verification suite across all modified modules was executed:

```powershell
python -m pytest tests/test_candidate_recruitment_status_visibility_removal.py tests/test_candidate_pipeline_and_payment_ui.py tests/test_candidate_applications_table_cleanup.py tests/test_single_acknowledgment_automation.py tests/test_single_acknowledgment_template.py tests/test_email_scheduler_worker_and_timezone.py tests/test_email_retry_event_keys.py -q
..................................................................       [100%]
66 passed in 58.74s
```

- `test_candidate_recruitment_status_visibility_removal.py`: **9/9 PASSED**
- `test_candidate_pipeline_and_payment_ui.py`: **7/7 PASSED**
- `test_candidate_applications_table_cleanup.py`: **12/12 PASSED**
- `test_single_acknowledgment_automation.py`: **16/16 PASSED**
- `test_single_acknowledgment_template.py`: **9/9 PASSED**
- `test_email_scheduler_worker_and_timezone.py`: **6/6 PASSED**
- `test_email_retry_event_keys.py`: **7/7 PASSED**

---

## 8. Production Safety & Deployment Hold

1. **Environment State:** All changes are committed to the local working copy.
2. **Production Safeguards:**
   - Production host `/var/www/anti-matrix` was not touched.
   - `ALLOW_STARTUP_DB_INIT=false` remains active.
   - `.env` and production secrets remain untouched.
   - No deployment or Gunicorn restart has been executed.
3. **Deployment Readiness:** All candidate-facing recruitment stage visibility is cleanly removed, all core candidate features and admin controls remain intact, and all 66 tests pass. Ready for deployment upon explicit user approval.
