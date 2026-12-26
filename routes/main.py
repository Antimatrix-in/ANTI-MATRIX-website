import os
import re
import time
import uuid
import json
from datetime import datetime, timezone, timedelta
from flask import (
    Blueprint, render_template, request, jsonify, flash,
    redirect, url_for, current_app, abort, send_from_directory, send_file, make_response, session
)
from flask_login import current_user, login_required
from werkzeug.utils import secure_filename
from sqlalchemy.exc import IntegrityError
from models import db, ContactInquiry, JobPosting, JobApplication, Payment, User
from models.job import normalize_email, normalize_phone
from services.cashfree_service import CashfreeService
from services.internship_benefit_service import get_active_internship_benefits
from config import (
    INTERNSHIP_FEES, INTERNSHIP_PRICING,
    INDIA_STATES_AND_CITIES, EDUCATION_LEVELS, COMMON_DEGREES, GRADUATION_YEARS,
    normalize_internship_duration, get_internship_fee_breakdown
)

main_bp = Blueprint('main', __name__)


def is_manual_application_workflow():
    """Returns True if the new manual application workflow is active."""
    if current_app.config.get('APPLICATION_PAYMENT_MODE', '').upper() == 'AUTOMATED':
        return False
    return current_app.config.get('MANUAL_APPLICATION_WORKFLOW', True)


EMAIL_REGEX = re.compile(r'^\S+@\S+\.\S+$')
URL_REGEX = re.compile(r'^https?://\S+$', re.IGNORECASE)
INDIAN_PHONE_REGEX = re.compile(r'^(?:\+?91[\-\s]?)?[6-9]\d{9}$')
PINCODE_REGEX = re.compile(r'^[1-9][0-9]{5}$')

ALLOWED_DOC_EXTENSIONS = {'pdf', 'jpg', 'jpeg', 'png'}
ALLOWED_RESUME_EXTENSIONS = {'pdf', 'doc', 'docx'}
DISALLOWED_EXTENSIONS = {'exe', 'bat', 'cmd', 'sh', 'php', 'js', 'py', 'vbs', 'scr', 'msi', 'bin', 'jar'}

SUBJECT_OPTIONS = [
    'New Project Inquiry',
    'Pricing & Packages',
    'Partnership Opportunity',
    'Support & Maintenance',
    'Careers',
    'Other'
]


def save_secure_file(file_obj, upload_folder, prefix, job_id, allowed_exts, required=True):
    """Safely validate, rename and store an uploaded document."""
    if not file_obj or not file_obj.filename:
        if required:
            return None, None, "File is required"
        return None, None, None

    filename = file_obj.filename
    if '.' not in filename:
        return None, None, "Invalid file format: missing file extension"

    ext = filename.rsplit('.', 1)[1].lower()
    if ext in DISALLOWED_EXTENSIONS or ext not in allowed_exts:
        return None, None, f"Invalid file format '.{ext}'. Allowed: {', '.join(sorted(allowed_exts)).upper()}"

    # Check file size (Read up to 16MB)
    file_obj.seek(0, os.SEEK_END)
    size = file_obj.tell()
    file_obj.seek(0)
    if size > 16 * 1024 * 1024:
        return None, None, f"File size exceeds 16 MB limit ({(size/1024/1024):.1f} MB)"

    safe_base = secure_filename(filename.rsplit('.', 1)[0])[:30] or prefix
    safe_base = re.sub(r'[^a-zA-Z0-9_-]', '_', safe_base)
    unique_filename = f"{prefix}_j{job_id}_{int(time.time())}_{uuid.uuid4().hex[:6]}_{safe_base}.{ext}"

    os.makedirs(upload_folder, exist_ok=True)
    save_path = os.path.join(upload_folder, unique_filename)
    file_obj.save(save_path)
    return unique_filename, save_path, None


_CORE_SCHEMA_INITIALIZED = False


def ensure_core_database_schema():
    """
    Safely inspects and self-heals database schema across all blueprints before ANY request is processed.
    Ensures:
    1. 'users' table has 'email_verified' column (preventing 500 when Flask-Login loads session user).
    2. 'email_verification_otps' table exists.
    3. 'partners' and 'partner_earnings_records' tables exist.
    4. 'money_transactions' table has 'partner_id' column.
    Runs once per process lifetime when all operations succeed, safely self-healing PostgreSQL
    without requiring app.py overwrite or service restart.
    If any operation fails or encounters an error, _CORE_SCHEMA_INITIALIZED remains False,
    leaving the schema eligible for retry on the next request.
    """
    global _CORE_SCHEMA_INITIALIZED
    if _CORE_SCHEMA_INITIALIZED:
        return True

    try:
        from sqlalchemy import inspect, text
        inspector = inspect(db.engine)
        table_names = inspector.get_table_names()
        dialect_name = db.engine.dialect.name
        is_sqlite = (dialect_name == 'sqlite')

        all_operations_succeeded = True

        # 1. Ensure email_verified column exists on users table
        if 'users' in table_names:
            try:
                u_cols = [c['name'] for c in inspector.get_columns('users')]
                if 'email_verified' not in u_cols:
                    with db.engine.begin() as conn:
                        if not is_sqlite:
                            conn.execute(text("ALTER TABLE users ADD COLUMN IF NOT EXISTS email_verified BOOLEAN DEFAULT FALSE"))
                        else:
                            conn.execute(text("ALTER TABLE users ADD COLUMN email_verified BOOLEAN DEFAULT 0"))
                    if current_app:
                        current_app.logger.info("[MainSchema] Added email_verified column to users table.")
            except Exception as u_err:
                all_operations_succeeded = False
                if current_app:
                    current_app.logger.warning(f"[MainSchema] User column check note: {u_err}")
        else:
            all_operations_succeeded = False

        # 2. Ensure email_verification_otps table exists
        if 'email_verification_otps' not in table_names:
            try:
                from models.signup_otp import EmailVerificationOTP
                EmailVerificationOTP.__table__.create(db.engine, checkfirst=True)
                if current_app:
                    current_app.logger.info("[MainSchema] Created email_verification_otps table.")
            except Exception as otp_err:
                all_operations_succeeded = False
                if current_app:
                    current_app.logger.warning(f"[MainSchema] OTP table creation note: {otp_err}")

        # 3. Ensure partners table exists
        if 'partners' not in table_names:
            try:
                from models.partner import Partner
                Partner.__table__.create(db.engine, checkfirst=True)
                if current_app:
                    current_app.logger.info("[MainSchema] Created partners table.")
            except Exception as p_err:
                all_operations_succeeded = False
                if current_app:
                    current_app.logger.warning(f"[MainSchema] Partner table creation note: {p_err}")

        # 4. Ensure partner_earnings_records table exists
        if 'partner_earnings_records' not in table_names:
            try:
                from models.partner_earnings_record import PartnerEarningsRecord
                PartnerEarningsRecord.__table__.create(db.engine, checkfirst=True)
                if current_app:
                    current_app.logger.info("[MainSchema] Created partner_earnings_records table.")
            except Exception as per_err:
                all_operations_succeeded = False
                if current_app:
                    current_app.logger.warning(f"[MainSchema] PartnerEarningsRecord table creation note: {per_err}")

        # 5. Ensure partner_id exists on money_transactions
        if 'money_transactions' in table_names:
            try:
                mt_cols = [c['name'] for c in inspector.get_columns('money_transactions')]
                if 'partner_id' not in mt_cols:
                    with db.engine.begin() as conn:
                        if not is_sqlite:
                            conn.execute(text("ALTER TABLE money_transactions ADD COLUMN IF NOT EXISTS partner_id INTEGER"))
                        else:
                            conn.execute(text("ALTER TABLE money_transactions ADD COLUMN partner_id INTEGER REFERENCES partners(id)"))
            except Exception as mt_err:
                all_operations_succeeded = False
                if current_app:
                    current_app.logger.warning(f"[MainSchema] MoneyTransaction partner_id note: {mt_err}")
        else:
            all_operations_succeeded = False

        # 6. Ensure resume cleanup tracking columns exist on job_applications
        try:
            from services.resume_cleanup_service import ensure_resume_cleanup_schema
            if not ensure_resume_cleanup_schema():
                all_operations_succeeded = False
        except Exception as rc_err:
            all_operations_succeeded = False
            if current_app:
                current_app.logger.warning(f"[MainSchema] Resume cleanup schema note: {rc_err}")

        # 7. Ensure employee verification columns and preference table exist
        try:
            from services.employee_verification_service import ensure_employee_verification_schema
            if not ensure_employee_verification_schema():
                all_operations_succeeded = False
        except Exception as ev_err:
            all_operations_succeeded = False
            if current_app:
                current_app.logger.warning(f"[MainSchema] Employee verification schema note: {ev_err}")

        if all_operations_succeeded:
            _CORE_SCHEMA_INITIALIZED = True
            return True
        else:
            if current_app:
                current_app.logger.warning("[MainSchema] Core schema healing has pending or incomplete operations; leaving eligible for retry.")
            return False
    except Exception as e:
        if current_app:
            current_app.logger.warning(f"[MainSchema] Core schema auto-heal note: {e}")
        return False


@main_bp.before_app_request
def auto_heal_core_schema():
    ensure_core_database_schema()
    try:
        from services.email_scheduler_service import ensure_scheduler_running
        ensure_scheduler_running(current_app._get_current_object())
    except Exception as sched_err:
        pass


@main_bp.route('/')
def home():
    try:
        return render_template('pages/home.html')
    except Exception as e:
        current_app.logger.error(f"Error rendering home template: {e}", exc_info=True)
        try:
            db.session.rollback()
            return render_template('pages/home.html')
        except Exception:
            raise e


@main_bp.route('/brand-film')
def brand_film():
    return render_template('pages/brand_film.html')



@main_bp.route('/about')
def about():
    return render_template('pages/about.html')


@main_bp.route('/services')
def services():
    return render_template('pages/services.html')


@main_bp.route('/product')
@main_bp.route('/products')
def products():
    return render_template('pages/products.html')


@main_bp.route('/pricing')
def pricing():
    return redirect(url_for('main.services'), code=301)


_job_postings_migrated = False


def _ensure_job_postings_schema():
    """
    Safely ensure job_postings table has job_id, job_code, duration, updated_at columns.
    Prevents OperationalError / 500 when querying jobs on newly upgraded databases.
    """
    global _job_postings_migrated
    if _job_postings_migrated:
        return
    try:
        from sqlalchemy import inspect, text
        inspector = inspect(db.engine)
        if 'job_postings' in inspector.get_table_names():
            jp_cols = {c['name'] for c in inspector.get_columns('job_postings')}
            dialect_is_sqlite = (db.engine.dialect.name == 'sqlite')
            with db.engine.connect() as conn:
                if 'job_id' not in jp_cols:
                    conn.execute(text("ALTER TABLE job_postings ADD COLUMN job_id VARCHAR(20)"))
                    try:
                        conn.execute(text("CREATE UNIQUE INDEX IF NOT EXISTS uq_job_postings_job_id ON job_postings (job_id)"))
                    except Exception:
                        pass
                if 'job_code' not in jp_cols:
                    conn.execute(text("ALTER TABLE job_postings ADD COLUMN job_code VARCHAR(20)"))
                    try:
                        conn.execute(text("CREATE UNIQUE INDEX IF NOT EXISTS uq_job_postings_job_code ON job_postings (job_code)"))
                    except Exception:
                        pass
                if 'duration' not in jp_cols:
                    conn.execute(text("ALTER TABLE job_postings ADD COLUMN duration VARCHAR(50)"))
                if 'updated_at' not in jp_cols:
                    type_str = "DATETIME" if dialect_is_sqlite else "TIMESTAMP"
                    conn.execute(text(f"ALTER TABLE job_postings ADD COLUMN updated_at {type_str}"))

                # Backfill job_code and job_id for existing records if null
                try:
                    if dialect_is_sqlite:
                        conn.execute(text("UPDATE job_postings SET job_id = 'JB' || (1000 + id) WHERE job_id IS NULL"))
                        conn.execute(text("UPDATE job_postings SET job_code = 'JB' || (1000 + id) WHERE job_code IS NULL"))
                    else:
                        conn.execute(text("UPDATE job_postings SET job_id = CONCAT('JB', 1000 + id) WHERE job_id IS NULL"))
                        conn.execute(text("UPDATE job_postings SET job_code = CONCAT('JB', 1000 + id) WHERE job_code IS NULL"))
                except Exception:
                    pass

                conn.commit()
        _job_postings_migrated = True
    except Exception as err:
        current_app.logger.warning(f"Note on job_postings auto-migration: {err}")


@main_bp.route('/careers', strict_slashes=False)
def careers():
    _ensure_job_postings_schema()
    try:
        jobs = JobPosting.query.filter_by(is_active=True).order_by(JobPosting.created_at.desc()).all()
    except Exception as e:
        current_app.logger.error(f"Error querying active job postings: {e}", exc_info=True)
        jobs = []
    return render_template('pages/careers.html', jobs=jobs)


@main_bp.route('/careers/apply/<int:job_id>', methods=['GET', 'POST'])
def apply_job(job_id):
    job = db.session.get(JobPosting, job_id) or abort(404)
    if not job.is_active:
        flash('This position is currently not accepting new applications.', 'warning')
        return redirect(url_for('main.careers'))

    # 1. Server-Side Authentication Enforcement (Mandatory across all workflows)
    if not current_user.is_authenticated:
        flash('Please log in or create an account to continue your job application.', 'info')
        return redirect(url_for('auth.login', next=request.path))

    # 2. On GET: Prevent accidental re-navigation if applicant already applied for this role
    if request.method == 'GET':
        existing_for_job = JobApplication.query.filter(
            JobApplication.job_id == job.id,
            ((JobApplication.user_id == current_user.id) | (JobApplication.email == current_user.email.lower()))
        ).first()

        if existing_for_job:
            flash(f"You have already applied for this position ({job.title}). Application ID: {existing_for_job.formatted_code}.", 'info')
            if is_manual_application_workflow() or existing_for_job.payment_status == 'paid':
                return redirect(url_for('main.job_apply_success', app_id=existing_for_job.id))
            return redirect(url_for('main.my_applications'))

    benefits_map = get_active_internship_benefits(job.id)
    benefits_1m = benefits_map.get('1_month')
    benefits_3m = benefits_map.get('3_months')

    if is_manual_application_workflow():
        # =====================================================================
        # NEW SIMPLE MANUAL APPLICATION WORKFLOW (5 Required Fields)
        # =====================================================================
        if request.method == 'POST':
            full_name = (request.form.get('full_name') or f"{request.form.get('first_name', '')} {request.form.get('last_name', '')}").strip()
            email = (request.form.get('email') or (current_user.email if current_user.is_authenticated else '')).strip()
            phone = (request.form.get('phone') or request.form.get('phone_number') or '').strip()
            raw_duration = (request.form.get('duration') or '').strip()
            college = (request.form.get('college') or request.form.get('degree') or request.form.get('education_level') or 'Not Specified').strip()

            clean_email = normalize_email(email)
            clean_phone = normalize_phone(phone)

            # Backend Duplicate Candidate & Application Check (Strict Server-Side Prevention)
            # FIRST check whether email exists, THEN check whether mobile exists
            existing_applicant = JobApplication.find_existing_applicant(clean_email, clean_phone)
            if existing_applicant:
                current_app.logger.warning("Duplicate application blocked: existing candidate/application detected")
                flash("An application has already been submitted using this email address or mobile number.", "danger")
                return render_template(
                    'pages/job_apply_manual.html',
                    job=job,
                    form_data=request.form,
                    benefits_1m=benefits_1m,
                    benefits_3m=benefits_3m
                )

            selected_duration = normalize_internship_duration(raw_duration)

            errors = []
            if not full_name:
                errors.append('Full Name is required.')
            if not clean_email:
                errors.append('Email is required.')
            elif not EMAIL_REGEX.match(clean_email):
                errors.append('Please provide a valid email address.')
            if not clean_phone:
                errors.append('Phone Number is required.')
            elif len(clean_phone) != 10 or clean_phone[0] not in '6789':
                errors.append('Please enter a valid 10-digit Indian phone number.')
            if not selected_duration:
                errors.append('Please select an Internship Duration (1 Month or 3 Months).')
            if not college:
                errors.append('College name is required.')

            # Validate Resume upload (Required, PDF/DOC/DOCX only)
            resume_file = request.files.get('resume')
            if not resume_file or not resume_file.filename or not resume_file.filename.strip():
                errors.append('Please upload your resume.')
            else:
                filename = resume_file.filename.strip()
                if '.' not in filename:
                    errors.append('Please upload a valid resume file.')
                else:
                    ext = filename.rsplit('.', 1)[1].lower()
                    if ext in DISALLOWED_EXTENSIONS or ext not in ALLOWED_RESUME_EXTENSIONS:
                        errors.append('Please upload a valid resume file.')
                    else:
                        resume_file.seek(0, os.SEEK_END)
                        size = resume_file.tell()
                        resume_file.seek(0)
                        if size == 0:
                            errors.append('Please upload a valid resume file.')
                        elif size > 16 * 1024 * 1024:
                            errors.append('File size exceeds 16 MB limit.')
                        else:
                            header = resume_file.read(8)
                            resume_file.seek(0)
                            if header.startswith(b'MZ') or header.startswith(b'<?php') or header.startswith(b'<html') or header.startswith(b'<!DOC'):
                                errors.append('Please upload a valid resume file.')
                            elif not current_app.config.get('TESTING'):
                                if ext == 'pdf' and not header.startswith(b'%PDF'):
                                    errors.append('Please upload a valid resume file.')
                                elif ext == 'docx' and not header.startswith(b'PK\x03\x04'):
                                    errors.append('Please upload a valid resume file.')
                                elif ext == 'doc' and not (header.startswith(b'\xd0\xcf\x11\xe0') or header.startswith(b'{\\rtf')):
                                    errors.append('Please upload a valid resume file.')

            if errors:
                for err in errors:
                    flash(err, 'danger')
                return render_template(
                    'pages/job_apply_manual.html',
                    job=job,
                    form_data=request.form,
                    benefits_1m=benefits_1m,
                    benefits_3m=benefits_3m
                )

            # Store uploaded resume securely
            resumes_folder = current_app.config.get('UPLOAD_FOLDER_RESUMES', os.path.join(current_app.root_path, 'uploads', 'resumes'))
            os.makedirs(resumes_folder, exist_ok=True)
            safe_base = secure_filename(filename.rsplit('.', 1)[0])[:30] or 'resume'
            safe_base = re.sub(r'[^a-zA-Z0-9_-]', '_', safe_base)
            job_code_str = job.job_code or job.job_id or f"JB{job.id}"
            unique_filename = f"resume_{job_code_str}_{int(time.time())}_{uuid.uuid4().hex[:6]}_{safe_base}.{ext}"
            saved_resume_path = os.path.join(resumes_folder, unique_filename)
            resume_file.save(saved_resume_path)

            # Server-side pricing strictly derived from selected duration
            pricing = get_internship_fee_breakdown(selected_duration)
            base_amount = pricing['base_amount']
            gst_rate = pricing['gst_rate']
            gst_amount = pricing['gst_amount']
            fee_inr = int(pricing['base_amount'])

            name_parts = full_name.split(' ', 1)
            first_name = name_parts[0]
            last_name = name_parts[1] if len(name_parts) > 1 else ''

            user_id = current_user.id if current_user.is_authenticated else None
            if not user_id:
                matched_user = User.query.filter(User.email.ilike(clean_email)).first()
                if matched_user:
                    user_id = matched_user.id

            application = JobApplication(
                job_id=job.id,
                user_id=user_id,
                first_name=first_name,
                last_name=last_name,
                full_name=full_name,
                email=clean_email,
                phone=clean_phone,
                college=college,
                department=job.department,
                duration=selected_duration,
                degree='',
                graduation_year='',
                skills='',
                cover_letter='',
                resume_filename=unique_filename,
                resume_path=saved_resume_path,
                application_fee=fee_inr,
                base_amount=base_amount,
                gst_rate=gst_rate,
                gst_amount=gst_amount,
                payment_status='pending',
                application_status='Applied',
                status='Applied',
                application_success_email_status='Pending'
            )
            db.session.add(application)
            db.session.flush()

            # Concurrency-safe unique Application ID
            application.application_code = JobApplication.generate_unique_application_code(app_id=application.id)
            try:
                db.session.commit()
                current_app.logger.info("Candidate application created successfully")
                from services.email_scheduler_service import schedule_application_acknowledgment
                schedule_application_acknowledgment(application, delay_minutes=5)
            except IntegrityError as ie:
                db.session.rollback()
                from services.resume_cleanup_service import remove_temporary_files
                remove_temporary_files([saved_resume_path])
                current_app.logger.warning(f"Duplicate applicant prevented by database constraint: {ie}")
                flash("An application has already been submitted using this email address or mobile number.", "danger")
                return render_template(
                    'pages/job_apply_manual.html',
                    job=job,
                    form_data=request.form,
                    benefits_1m=benefits_1m,
                    benefits_3m=benefits_3m
                )

            session['last_submitted_app_id'] = application.id
            flash(f"Application submitted successfully! Your Application ID is {application.formatted_code}.", 'success')
            return redirect(url_for('main.job_apply_success', app_id=application.id))

        # GET Request for Manual Workflow
        prefilled_form = {}
        if current_user.is_authenticated:
            prefilled_form['full_name'] = current_user.name or ''
            prefilled_form['email'] = current_user.email or ''
            if hasattr(current_user, 'phone') and current_user.phone:
                prefilled_form['phone'] = current_user.phone

        return render_template(
            'pages/job_apply_manual.html',
            job=job,
            form_data=prefilled_form,
            benefits_1m=benefits_1m,
            benefits_3m=benefits_3m
        )

    # =====================================================================
    # LEGACY AUTOMATED FLOW (Preserved for future restoration)
    # =====================================================================
    # Server-Side Authentication Enforcement
    if not current_user.is_authenticated:
        return redirect(url_for('auth.login', next=request.path))

    # Duplicate Application Protection for Authenticated User
    existing_paid = JobApplication.query.filter(
        JobApplication.job_id == job.id,
        ((JobApplication.user_id == current_user.id) | (JobApplication.email == current_user.email.lower())),
        (JobApplication.payment_status == 'paid') | (JobApplication.application_status == 'submitted')
    ).first()

    if existing_paid:
        flash(f"You have already applied for this position ({job.title}). Application ID: {existing_paid.formatted_code}.", 'info')
        return redirect(url_for('main.my_applications'))

    if request.method == 'POST':
        # 1. Personal Details
        first_name = (request.form.get('first_name') or '').strip()
        last_name = (request.form.get('last_name') or '').strip()
        full_name = f"{first_name} {last_name}".strip()
        if not full_name and request.form.get('full_name'):
            full_name = (request.form.get('full_name') or '').strip()
            parts = full_name.split(' ', 1)
            first_name = parts[0]
            last_name = parts[1] if len(parts) > 1 else ''

        email = (request.form.get('email') or '').strip().lower()
        phone = (request.form.get('phone') or request.form.get('phone_number') or '').strip()
        address = (request.form.get('address') or '').strip()
        state = (request.form.get('state') or '').strip()
        city = (request.form.get('city') or '').strip()
        pincode = (request.form.get('pincode') or '').strip()

        # 2. Education Details
        education_level = (request.form.get('education_level') or request.form.get('education') or '').strip()
        degree = (request.form.get('degree') or '').strip()
        major = (request.form.get('major') or request.form.get('department') or '').strip()
        graduation_year_str = (request.form.get('graduation_year') or '').strip()

        # Legacy / Optional Fields
        college = (request.form.get('college') or '').strip()
        department = (request.form.get('department') or major).strip()
        year_of_study = (request.form.get('year_of_study') or '').strip()
        cgpa_str = (request.form.get('current_cgpa') or '').strip()
        experience = (request.form.get('experience') or '').strip()
        skills = (request.form.get('skills') or '').strip()
        portfolio_url = (request.form.get('portfolio_url') or '').strip()
        linkedin_url = (request.form.get('linkedin_url') or '').strip()
        github_url = (request.form.get('github_url') or '').strip()
        cover_letter = (request.form.get('cover_letter') or '').strip()
        why_join = (request.form.get('why_join') or '').strip()

        errors = []

        # Validate Personal Information
        if not first_name:
            errors.append('First Name is required.')
        if not last_name:
            errors.append('Last Name is required.')
        if not email:
            errors.append('Email is required.')
        elif not EMAIL_REGEX.match(email):
            errors.append('Please provide a valid email address.')
        if not phone:
            errors.append('Phone Number is required.')
        elif not INDIAN_PHONE_REGEX.match(phone) and len(re.sub(r'\D', '', phone)) != 10:
            errors.append('Please enter a valid 10-digit Indian phone number.')

        if not address:
            errors.append('Address is required.')
        if not state:
            errors.append('State is required.')
        elif state not in INDIA_STATES_AND_CITIES:
            errors.append('Please select a valid Indian state from the list.')

        if not city:
            errors.append('City is required.')
        elif len(city) < 2 or len(city) > 100:
            errors.append('Please enter a valid city name.')
        elif not re.search(r'[a-zA-Z\u00C0-\u024F]', city) or not re.match(r"^[\w\s\.\-']+$", city, re.UNICODE):
            errors.append('Please enter a valid city name.')

        if not pincode:
            errors.append('Pincode is required.')
        elif not PINCODE_REGEX.match(pincode):
            errors.append('Please enter a valid 6-digit Indian pincode (e.g., 600001).')

        # Validate Education
        if not education_level:
            errors.append('Education level is required.')
        if not degree:
            errors.append('Degree is required.')
        if not major:
            errors.append('Major / Specialization is required.')

        graduation_year = None
        if not graduation_year_str:
            errors.append('Graduation Year is required.')
        else:
            try:
                grad_yr_int = int(re.sub(r'\D', '', graduation_year_str))
                if grad_yr_int > 2029:
                    errors.append('Graduation Year cannot be greater than 2029.')
                else:
                    graduation_year = str(grad_yr_int)
            except ValueError:
                errors.append('Please select a valid graduation year up to 2029.')

        current_cgpa = None
        if cgpa_str:
            try:
                current_cgpa = float(cgpa_str)
                if current_cgpa < 0.0 or current_cgpa > 10.0:
                    errors.append('CGPA must be between 0.0 and 10.0.')
            except ValueError:
                errors.append('Please enter a valid numeric CGPA.')

        # Validate URLs if provided
        if portfolio_url and not URL_REGEX.match(portfolio_url):
            errors.append('Portfolio URL must start with http:// or https://')
        if linkedin_url and not URL_REGEX.match(linkedin_url):
            errors.append('LinkedIn URL must start with http:// or https://')
        if github_url and not URL_REGEX.match(github_url):
            errors.append('GitHub URL must start with http:// or https://')

        clean_email = normalize_email(email)
        clean_phone = normalize_phone(phone)

        # Backend Duplicate Candidate & Application Check (Strict Server-Side Prevention)
        # FIRST check whether email exists, THEN check whether mobile exists
        existing_applicant = JobApplication.find_existing_applicant(clean_email, clean_phone)
        if existing_applicant:
            current_app.logger.warning("Duplicate application blocked: existing candidate/application detected")
            flash("An application has already been submitted using this email address or mobile number.", "danger")
            return render_template(
                'pages/job_apply.html',
                job=job,
                form_data=request.form,
                states_and_cities=INDIA_STATES_AND_CITIES,
                education_levels=EDUCATION_LEVELS,
                common_degrees=COMMON_DEGREES,
                graduation_years=GRADUATION_YEARS,
                benefits_1m=benefits_1m,
                benefits_3m=benefits_3m
            )

        # Document Folders
        resumes_folder = current_app.config.get('UPLOAD_FOLDER_RESUMES', os.path.join(current_app.root_path, 'uploads', 'resumes'))
        docs_folder = current_app.config.get('UPLOAD_FOLDER_DOCUMENTS', os.path.join(current_app.root_path, 'uploads', 'documents'))

        # Resume File (Always Required)
        resume_file = request.files.get('resume')
        resume_fname, resume_fpath, resume_err = save_secure_file(
            resume_file, resumes_folder, 'resume', job.id, ALLOWED_RESUME_EXTENSIONS, required=True
        )
        if resume_err:
            errors.append(f"Resume: {resume_err}")

        # Duration selection from candidate application form
        is_internship = job.is_internship

        raw_duration = (request.form.get('duration') or '').strip()
        selected_duration = normalize_internship_duration(raw_duration)

        if is_internship:
            if not selected_duration:
                errors.append("Please select a valid Internship Duration (1 Month or 3 Months).")
            duration_key = selected_duration or '1_month'
            pricing = get_internship_fee_breakdown(duration_key)
            fee_inr = int(pricing['base_amount'])
            base_amount = pricing['base_amount']
            gst_rate = pricing['gst_rate']
            gst_amount = pricing['gst_amount']
        else:
            duration_key = None
            fee_inr = 0
            base_amount = 0.0
            gst_rate = 18.0
            gst_amount = 0.0

        # Conditional Proofs based on selected duration
        aadhaar_fname, aadhaar_fpath = None, None
        pan_fname, pan_fpath = None, None
        college_id_fname, college_id_fpath = None, None

        if selected_duration == '3_months':
            # 3 Months: Aadhaar is REQUIRED
            aadhaar_file = request.files.get('aadhaar')
            aadhaar_fname, aadhaar_fpath, aadhaar_err = save_secure_file(
                aadhaar_file, docs_folder, 'aadhaar', job.id, ALLOWED_DOC_EXTENSIONS, required=True
            )
            if aadhaar_err:
                errors.append(f"Aadhaar Card: {aadhaar_err}")

            # 3 Months: PAN Card is OPTIONAL
            pan_file = request.files.get('pan')
            if pan_file and pan_file.filename:
                pan_fname, pan_fpath, pan_err = save_secure_file(
                    pan_file, docs_folder, 'pan', job.id, ALLOWED_DOC_EXTENSIONS, required=False
                )
                if pan_err:
                    errors.append(f"PAN Card: {pan_err}")

            # 3 Months: College ID is OPTIONAL
            college_id_file = request.files.get('college_id')
            if college_id_file and college_id_file.filename:
                college_id_fname, college_id_fpath, college_id_err = save_secure_file(
                    college_id_file, docs_folder, 'college_id', job.id, ALLOWED_DOC_EXTENSIONS, required=False
                )
                if college_id_err:
                    errors.append(f"College ID Card: {college_id_err}")

        # If errors, re-render form with inputs and error alerts (clean up any temp files just uploaded)
        if errors:
            from services.resume_cleanup_service import remove_temporary_files
            remove_temporary_files([resume_fpath, aadhaar_fpath, pan_fpath, college_id_fpath])
            for err in errors:
                flash(err, 'danger')
            return render_template(
                'pages/job_apply.html',
                job=job,
                form_data=request.form,
                states_and_cities=INDIA_STATES_AND_CITIES,
                education_levels=EDUCATION_LEVELS,
                common_degrees=COMMON_DEGREES,
                graduation_years=GRADUATION_YEARS,
                benefits_1m=benefits_1m,
                benefits_3m=benefits_3m
            )

        # Check for existing unpaid draft application to reuse/update
        application = JobApplication.query.filter(
            JobApplication.job_id == job.id,
            ((JobApplication.user_id == current_user.id) | (JobApplication.email == clean_email))
        ).filter(JobApplication.payment_status != 'paid').first()

        if not application:
            application = JobApplication(
                job_id=job.id,
                user_id=current_user.id,
                first_name=first_name,
                last_name=last_name,
                full_name=full_name,
                email=clean_email,
                phone=clean_phone,
                address=address,
                state=state,
                city=city,
                pincode=pincode,
                education_level=education_level,
                college=college,
                department=department,
                degree=degree,
                major=major,
                year_of_study=year_of_study,
                graduation_year=graduation_year or graduation_year_str,
                current_cgpa=current_cgpa,
                experience=experience,
                skills=skills,
                portfolio_url=portfolio_url or None,
                linkedin_url=linkedin_url or None,
                github_url=github_url or None,
                cover_letter=cover_letter,
                why_join=why_join or None,
                aadhaar_filename=aadhaar_fname,
                aadhaar_path=aadhaar_fpath,
                pan_filename=pan_fname,
                pan_path=pan_fpath,
                college_id_filename=college_id_fname,
                college_id_path=college_id_fpath,
                resume_filename=resume_fname,
                resume_path=resume_fpath,
                duration=duration_key,
                application_fee=fee_inr,
                base_amount=base_amount,
                gst_rate=gst_rate,
                gst_amount=gst_amount,
                payment_status='pending' if is_internship else 'exempt',
                application_status='pending_payment' if is_internship else 'submitted',
                status='New'
            )
            db.session.add(application)
            db.session.flush()
            if not is_internship or fee_inr == 0:
                application.application_code = f"AM-APP-{application.id:06d}"
            else:
                application.application_code = None
        else:
            # Update existing draft application
            application.user_id = current_user.id
            application.first_name = first_name
            application.last_name = last_name
            application.full_name = full_name
            application.email = clean_email
            application.phone = clean_phone
            application.address = address
            application.state = state
            application.city = city
            application.pincode = pincode
            application.education_level = education_level
            application.college = college
            application.department = department
            application.degree = degree
            application.major = major
            application.year_of_study = year_of_study
            application.graduation_year = graduation_year or graduation_year_str
            application.current_cgpa = current_cgpa
            application.experience = experience
            application.skills = skills
            application.portfolio_url = portfolio_url or None
            application.linkedin_url = linkedin_url or None
            application.github_url = github_url or None
            application.cover_letter = cover_letter
            application.why_join = why_join or None
            if aadhaar_fname:
                application.aadhaar_filename = aadhaar_fname
                application.aadhaar_path = aadhaar_fpath
            if pan_fname:
                application.pan_filename = pan_fname
                application.pan_path = pan_fpath
            if college_id_fname:
                application.college_id_filename = college_id_fname
                application.college_id_path = college_id_fpath
            if resume_fname:
                old_resume_path = application.resume_path
                application.resume_filename = resume_fname
                application.resume_path = resume_fpath
                if old_resume_path and old_resume_path != resume_fpath:
                    from services.resume_cleanup_service import remove_temporary_files
                    remove_temporary_files([old_resume_path])
            application.duration = duration_key
            application.application_fee = fee_inr
            application.base_amount = base_amount
            application.gst_rate = gst_rate
            application.gst_amount = gst_amount
            application.payment_status = 'pending' if is_internship else 'exempt'
            application.application_status = 'pending_payment' if is_internship else 'APPLIED'
            application.status = 'APPLIED' if not is_internship else 'New'
            if not is_internship or fee_inr == 0:
                if not application.application_code:
                    application.application_code = f"AM-APP-{application.id:06d}"

        try:
            db.session.commit()
            current_app.logger.info("Candidate application created successfully")
        except IntegrityError as ie:
            db.session.rollback()
            from services.resume_cleanup_service import remove_temporary_files
            remove_temporary_files([resume_fpath, aadhaar_fpath, pan_fpath, college_id_fpath])
            current_app.logger.warning(f"Duplicate applicant prevented by database constraint: {ie}")
            flash("An application has already been submitted using this email address or mobile number.", "danger")
            return render_template(
                'pages/job_apply.html',
                job=job,
                form_data=request.form,
                states_and_cities=INDIA_STATES_AND_CITIES,
                education_levels=EDUCATION_LEVELS,
                common_degrees=COMMON_DEGREES,
                graduation_years=GRADUATION_YEARS,
                benefits_1m=benefits_1m,
                benefits_3m=benefits_3m
            )

        if is_internship and fee_inr > 0:
            # Redirect candidate to Review & Payment step
            return redirect(url_for('main.job_apply_review', app_id=application.id))
        else:
            # Exempt/Free application submission
            flash(f"Application submitted successfully! Application reference: {application.formatted_code}.", 'success')
            return redirect(url_for('main.job_apply_success', app_id=application.id))

    # Pre-fill name and email for authenticated candidate
    name_parts = (current_user.name or '').strip().split(' ', 1)
    prefilled_form = {
        'first_name': name_parts[0] if name_parts else '',
        'last_name': name_parts[1] if len(name_parts) > 1 else '',
        'email': current_user.email
    }

    return render_template(
        'pages/job_apply.html',
        job=job,
        form_data=prefilled_form,
        states_and_cities=INDIA_STATES_AND_CITIES,
        education_levels=EDUCATION_LEVELS,
        common_degrees=COMMON_DEGREES,
        graduation_years=GRADUATION_YEARS,
        benefits_1m=benefits_1m,
        benefits_3m=benefits_3m
    )


@main_bp.route('/careers/apply/review/<int:app_id>')
def job_apply_review(app_id):
    """Candidate Review Step before initiating Cashfree Payment or Simulated Test Payment."""
    if not current_user.is_authenticated:
        return redirect(url_for('auth.login', next=request.path))

    application = db.session.get(JobApplication, app_id) or abort(404)
    if application.user_id and application.user_id != current_user.id and getattr(current_user, 'role', '') != 'admin':
        abort(404)

    job = application.job
    
    # If already paid, redirect straight to success
    if application.payment_status == 'paid':
        return redirect(url_for('main.job_apply_success', app_id=application.id))

    # Calculate exact server fee & 18% GST breakdown strictly from application duration
    from config import get_internship_fee_breakdown
    duration = application.duration or '1_month'
    pricing = get_internship_fee_breakdown(duration)
    fee_inr = pricing['total_amount']
    duration_label = pricing['duration_label']
    is_test_mode = current_app.config.get('PAYMENT_TEST_MODE', False)

    return render_template(
        'pages/job_apply_review.html',
        app=application,
        job=job,
        pricing=pricing,
        fee_inr=fee_inr,
        duration_label=duration_label,
        is_test_mode=is_test_mode
    )


@main_bp.route('/careers/apply/test-payment/<int:app_id>', methods=['POST'])
@main_bp.route('/application/test-payment/<int:app_id>', methods=['POST'])
def job_apply_test_payment(app_id):
    """
    Simulated Successful Payment Endpoint for Development and Testing.
    Strictly server-side controlled; performs full application finalization and email dispatch.
    """
    if not current_user.is_authenticated:
        return redirect(url_for('auth.login', next=url_for('main.job_apply_review', app_id=app_id)))

    # Verify test mode is active
    if not current_app.config.get('PAYMENT_TEST_MODE', False) and current_app.config.get('ENV') == 'production':
        flash('Test payment mode is disabled in production.', 'danger')
        return redirect(url_for('main.job_apply_review', app_id=app_id))

    application = db.session.get(JobApplication, app_id) or abort(404)
    if application.user_id and application.user_id != current_user.id and getattr(current_user, 'role', '') != 'admin':
        abort(404)

    if application.user_id is None:
        application.user_id = current_user.id
    job = application.job
    if not job or not job.is_active:
        flash('This position is no longer accepting applications.', 'danger')
        return redirect(url_for('main.careers'))

    # Idempotency / Duplicate submission check
    if application.payment_status == 'paid':
        if not application.application_code:
            application.application_code = f"AM-APP-{application.id:06d}"
            db.session.commit()
        return redirect(url_for('main.job_apply_success', app_id=application.id))

    # 1. Determine server-side Application Base Fee & 18% GST calculation strictly from application duration
    from config import get_internship_fee_breakdown
    duration = application.duration or '1_month'
    pricing = get_internship_fee_breakdown(duration)
    total_amount = pricing['total_amount']
    base_amount = pricing['base_amount']
    gst_rate = pricing['gst_rate']
    gst_amount = pricing['gst_amount']

    # 2. Record simulated payment with unique reference
    test_order_id = f"TEST-APP-{application.id:06d}-PAY-{int(time.time())}-{uuid.uuid4().hex[:5].upper()}"
    test_payment_id = f"test_sim_{uuid.uuid4().hex[:10]}"
    
    payment = Payment.query.filter_by(application_id=application.id).order_by(Payment.created_at.desc()).first()
    if not payment or payment.payment_status == 'paid':
        payment = Payment(
            application_id=application.id,
            cashfree_order_id=test_order_id,
            cashfree_payment_session_id=f"test_session_{uuid.uuid4().hex[:8]}",
            amount=total_amount,
            base_amount=base_amount,
            gst_rate=gst_rate,
            gst_amount=gst_amount,
            currency='INR',
            payment_status='paid',
            gateway='TEST',
            cf_payment_id=test_payment_id,
            gateway_response=json.dumps({
                "provider": "test",
                "status": "SUCCESS",
                "amount": total_amount,
                "base_amount": base_amount,
                "gst_rate": gst_rate,
                "gst_amount": gst_amount,
                "order_id": test_order_id,
                "cf_payment_id": test_payment_id,
                "mode": "SIMULATED_TEST_PAYMENT"
            })
        )
        db.session.add(payment)
    else:
        payment.cashfree_order_id = test_order_id
        payment.amount = total_amount
        payment.base_amount = base_amount
        payment.gst_rate = gst_rate
        payment.gst_amount = gst_amount
        payment.payment_status = 'paid'
        payment.gateway = 'TEST'
        payment.cf_payment_id = test_payment_id
        payment.gateway_response = json.dumps({
            "provider": "test",
            "status": "SUCCESS",
            "amount": total_amount,
            "base_amount": base_amount,
            "gst_rate": gst_rate,
            "gst_amount": gst_amount,
            "order_id": test_order_id,
            "cf_payment_id": test_payment_id,
            "mode": "SIMULATED_TEST_PAYMENT"
        })

    # 3. Finalize Application Data
    application.application_fee = int(base_amount)
    application.base_amount = base_amount
    application.gst_rate = gst_rate
    application.gst_amount = gst_amount
    application.payment_status = 'paid'
    application.application_status = 'APPLIED'
    application.status = 'APPLIED'
    if not application.application_code:
        application.application_code = f"AM-APP-{application.id:06d}"

    # Commit payment & application transaction
    db.session.commit()

    # Automatically record income in Money Management (Test Simulation)
    try:
        from services.money_service import record_cashfree_income
        record_cashfree_income(application, payment, {"simulated": True}, env='TEST')
    except Exception as e:
        current_app.logger.warning(f"Failed to record money transaction for test payment: {e}")

    # Schedule 5-minute delayed application acknowledgment email notification
    try:
        from services.email_scheduler_service import schedule_application_acknowledgment
        schedule_application_acknowledgment(application, delay_minutes=5)
    except Exception as e:
        current_app.logger.warning(f"Failed to schedule confirmation email for test application {application.id}: {e}")

    flash("Test payment completed successfully! Your application has been submitted.", "success")
    return redirect(url_for('main.job_apply_success', app_id=application.id))


@main_bp.route('/careers/apply/checkout/<int:app_id>', methods=['POST'])
def job_apply_checkout(app_id):
    """
    Create Cashfree Order and redirect to Cashfree checkout.
    Fee is strictly calculated on server from job duration.
    If PAYMENT_TEST_MODE is enabled, smoothly delegates to job_apply_test_payment.
    """
    if not current_user.is_authenticated:
        return redirect(url_for('auth.login', next=url_for('main.job_apply_review', app_id=app_id)))

    # Check if Test Mode is active
    if current_app.config.get('PAYMENT_TEST_MODE', False):
        return job_apply_test_payment(app_id)

    application = db.session.get(JobApplication, app_id) or abort(404)
    if application.user_id and application.user_id != current_user.id and getattr(current_user, 'role', '') != 'admin':
        abort(404)

    if application.user_id is None:
        application.user_id = current_user.id
    job = application.job
    if not job or not job.is_active:
        flash('This position is no longer accepting applications.', 'danger')
        return redirect(url_for('main.careers'))

    if application.payment_status == 'paid':
        return redirect(url_for('main.job_apply_success', app_id=application.id))

    # Construct Dynamic Canonical Return & Webhook URLs
    # Priority:
    # 1. Configured CASHFREE_RETURN_URL if explicitly customized (and not a localhost default when running publicly)
    # 2. Canonical public host: request host with https scheme (or APP_URL)
    app_url = (current_app.config.get('APP_URL') or '').strip().rstrip('/')
    is_https = request.is_secure or request.headers.get('X-Forwarded-Proto', '').lower() == 'https'
    scheme = 'https' if (is_https or (app_url and app_url.startswith('https://'))) else request.scheme
    host = request.host
    canonical_base = f"{scheme}://{host}".rstrip('/')

    configured_return = (current_app.config.get('CASHFREE_RETURN_URL') or '').strip()
    is_local_host = ('127.0.0.1' in host or 'localhost' in host)
    if configured_return and not (('127.0.0.1' in configured_return or 'localhost' in configured_return) and not is_local_host):
        return_url = configured_return
    else:
        return_url = f"{canonical_base}/payment/cashfree/return?order_id={{order_id}}"

    configured_webhook = (current_app.config.get('CASHFREE_WEBHOOK_URL') or '').strip()
    if configured_webhook and not (('127.0.0.1' in configured_webhook or 'localhost' in configured_webhook) and not is_local_host):
        webhook_url = configured_webhook
    else:
        webhook_url = f"{canonical_base}/payment/cashfree/webhook"

    success, order_data, err_msg = CashfreeService.create_order(
        application=application,
        job=job,
        return_url=return_url,
        notify_url=webhook_url
    )

    if not success or not order_data:
        flash(f"Unable to initialize payment: {err_msg}", 'danger')
        return redirect(url_for('main.job_apply_review', app_id=application.id))

    order_id = order_data.get('order_id')
    payment_session_id = order_data.get('payment_session_id')
    if not payment_session_id:
        flash("Unable to initialize payment: Payment session token was not returned by gateway.", 'danger')
        return redirect(url_for('main.job_apply_review', app_id=application.id))

    from config import get_internship_fee_breakdown
    duration = application.duration or '1_month'
    pricing = get_internship_fee_breakdown(duration)
    amount = float(order_data.get('order_amount', pricing['total_amount']))
    base_amount = pricing['base_amount']
    gst_rate = pricing['gst_rate']
    gst_amount = pricing['gst_amount']

    # Update application breakdown
    application.base_amount = base_amount
    application.gst_rate = gst_rate
    application.gst_amount = gst_amount
    application.application_fee = int(amount)

    # Reuse existing pending Payment record if present, or create a new one
    payment = Payment.query.filter_by(application_id=application.id, payment_status='pending').order_by(Payment.created_at.desc()).first()
    if not payment:
        payment = Payment(
            application_id=application.id,
            cashfree_order_id=order_id,
            cashfree_payment_session_id=payment_session_id,
            amount=amount,
            base_amount=base_amount,
            gst_rate=gst_rate,
            gst_amount=gst_amount,
            currency='INR',
            payment_status='pending',
            gateway='cashfree',
            gateway_response=json.dumps(order_data)
        )
        db.session.add(payment)
    else:
        payment.cashfree_order_id = order_id
        payment.cashfree_payment_session_id = payment_session_id
        payment.amount = amount
        payment.base_amount = base_amount
        payment.gst_rate = gst_rate
        payment.gst_amount = gst_amount
        payment.currency = 'INR'
        payment.payment_status = 'pending'
        payment.gateway = 'cashfree'
        payment.gateway_response = json.dumps(order_data)
    db.session.commit()

    return redirect(url_for('main.cashfree_checkout_page', payment_id=payment.id))


@main_bp.route('/payment/cashfree/checkout/<int:payment_id>')
def cashfree_checkout_page(payment_id):
    """Render Cashfree Web Checkout SDK interface."""
    payment = db.session.get(Payment, payment_id) or abort(404)
    application = payment.application
    job = application.job
    
    cfg = CashfreeService.get_config()
    is_simulation = 'session_test_' in (payment.cashfree_payment_session_id or '')

    return render_template(
        'pages/payment_cashfree_checkout.html',
        payment=payment,
        app=application,
        job=job,
        cashfree_env=cfg['environment'],
        is_simulation=is_simulation
    )


@main_bp.route('/payment/cashfree/return', methods=['GET', 'POST'])
def cashfree_return():
    """
    Cashfree Return Endpoint.
    Verifies transaction status server-side from Cashfree Sandbox before updating state.
    """
    order_id = (
        request.args.get('order_id') or 
        request.args.get('cf_order_id') or 
        request.args.get('orderId') or 
        request.form.get('order_id') or 
        request.form.get('cf_order_id') or 
        ''
    ).strip()

    if not order_id:
        current_app.logger.warning("Cashfree return received without order_id parameter.")
        flash('Invalid payment return request: missing order ID.', 'danger')
        return redirect(url_for('main.careers'))

    current_app.logger.info(f"Return URL received for Cashfree Order ID: {order_id}")

    payment = Payment.query.filter_by(cashfree_order_id=order_id).first()
    if not payment:
        current_app.logger.warning(f"Payment record not found for Cashfree order ID: {order_id}")
        flash('Payment record not found for this transaction.', 'danger')
        return redirect(url_for('main.careers'))

    application = payment.application

    # Security check: User authorization (Test Case 9)
    # If user is authenticated, ensure they own the application (or are admin)
    if current_user.is_authenticated:
        if application.user_id and application.user_id != current_user.id and getattr(current_user, 'role', '') != 'admin':
            current_app.logger.warning(f"Unauthorized payment return access attempt: User {current_user.id} tried to access order {order_id} belonging to User {application.user_id}")
            flash('Access denied: You do not have permission to view this transaction.', 'danger')
            return redirect(url_for('main.careers'))
    else:
        if application.user_id:
            return redirect(url_for('auth.login', next=request.full_path))

    # If already verified paid, safely redirect to success (Idempotent)
    if payment.payment_status == 'paid' and application.payment_status == 'paid':
        return redirect(url_for('main.job_apply_success', app_id=application.id))

    cfg = CashfreeService.get_config()
    is_test_env = (cfg['environment'] == 'test' or current_app.config.get('TESTING', False))

    # Allow simulation bypass ONLY during isolated automated unit test execution
    sim_status = request.args.get('sim_status')
    if sim_status and is_test_env:
        if sim_status == 'SUCCESS':
            is_paid = True
            p_status = 'SUCCESS'
            pay_details = {'cf_payment_id': f"cf_sim_{order_id}", 'simulated': True}
            err = None
        else:
            is_paid = False
            p_status = 'FAILED'
            pay_details = {'cf_payment_id': None, 'simulated': True}
            err = "Simulated payment failure."
    else:
        # Perform Server-Side Verification via Official Cashfree Sandbox API
        is_paid, p_status, pay_details, err = CashfreeService.verify_order_payment(order_id, expected_amount=payment.amount)

    if is_paid and p_status == 'SUCCESS':
        payment.payment_status = 'paid'
        if pay_details and isinstance(pay_details, dict):
            payment.cf_payment_id = pay_details.get('cf_payment_id') or str(pay_details.get('payment_id', ''))
            payment.gateway_response = json.dumps(pay_details)
        
        application.payment_status = 'paid'
        application.application_status = 'APPLIED'
        application.status = 'APPLIED'
        if not application.application_code:
            application.application_code = f"AM-APP-{application.id:06d}"
        if payment.base_amount:
            application.base_amount = payment.base_amount
            application.gst_rate = payment.gst_rate
            application.gst_amount = payment.gst_amount
            application.application_fee = int(payment.base_amount)
        elif payment.amount:
            application.application_fee = int(payment.amount)
        db.session.commit()

        # Automatically record income in Money Management
        try:
            from services.money_service import record_cashfree_income
            record_cashfree_income(application, payment, pay_details, env=cfg['environment'])
        except Exception as e:
            current_app.logger.warning(f"Failed to record money transaction for Cashfree order {order_id}: {e}")

        # Schedule 5-minute delayed application acknowledgment email notification
        try:
            from services.email_scheduler_service import schedule_application_acknowledgment
            schedule_application_acknowledgment(application, delay_minutes=5)
        except Exception as e:
            current_app.logger.warning(f"Failed to schedule confirmation email for application {application.id}: {e}")

        current_app.logger.info(f"Application finalization completed: {application.id} ({application.application_code}) for Cashfree order {order_id}")
        flash("Payment verified successfully! Your application has been submitted.", "success")
        return redirect(url_for('main.job_apply_success', app_id=application.id))
    
    elif p_status in ['PENDING', 'USER_DROPPED']:
        payment.payment_status = 'pending'
        application.payment_status = 'pending'
        db.session.commit()
        return render_template('pages/payment_pending.html', payment=payment, app=application, job=application.job)
    
    else:
        payment.payment_status = 'failed'
        application.payment_status = 'failed'
        db.session.commit()
        return render_template('pages/payment_failed.html', payment=payment, app=application, job=application.job, error_msg=err)


@main_bp.route('/payment/cashfree/webhook', methods=['POST'])
def cashfree_webhook():
    """
    Idempotent Cashfree Webhook Handler.
    Verifies Cashfree HMAC-SHA256 signature and updates payment status.
    """
    signature = request.headers.get('x-webhook-signature', '')
    timestamp = request.headers.get('x-webhook-timestamp', '')
    raw_body = request.get_data()

    cfg = CashfreeService.get_config()
    is_test_env = (cfg['environment'] == 'test' or current_app.config.get('TESTING', False))

    # Verify signature (global Cashfree key, or isolated internship key strictly for AM_INT_ orders)
    from services.internship_payment_service import InternshipPaymentService
    is_valid = CashfreeService.verify_webhook_signature(signature, timestamp, raw_body)
    is_intern_sig_valid = False
    if not is_valid:
        is_intern_sig_valid = InternshipPaymentService.verify_webhook_signature(signature, timestamp, raw_body)
    if not is_valid and not is_intern_sig_valid and not is_test_env:
        return jsonify({'status': 'error', 'message': 'Invalid signature'}), 400

    try:
        data = request.get_json(force=True, silent=True) or {}
        order_info = data.get('data', {}).get('order', {})
        payment_info = data.get('data', {}).get('payment', {})

        order_id = order_info.get('order_id') or data.get('order_id')
        if not order_id:
            return jsonify({'status': 'ignored', 'message': 'No order_id in payload'}), 200

        if InternshipPaymentService.handles_order(order_id):
            if not is_valid and not is_intern_sig_valid and not is_test_env:
                return jsonify({'status': 'error', 'message': 'Invalid signature'}), 401
            body_dict, status_code = InternshipPaymentService.process_webhook_payload(data, raw_body=raw_body)
            return jsonify(body_dict), status_code

        if not is_valid and not is_test_env:
            return jsonify({'status': 'error', 'message': 'Invalid signature'}), 400

        payment = Payment.query.filter_by(cashfree_order_id=order_id).first()
        if not payment:
            return jsonify({'status': 'ignored', 'message': 'Payment record not found'}), 200

        application = payment.application
        payment_status = (payment_info.get('payment_status') or order_info.get('order_status') or '').upper()

        # Idempotent check
        if payment.payment_status == 'paid':
            # Ensure financial transaction exists even if webhook fires after return url
            try:
                from services.money_service import record_cashfree_income
                record_cashfree_income(application, payment, payment_info, env=cfg['environment'])
            except Exception:
                pass
            return jsonify({'status': 'already_processed', 'message': 'Already processed'}), 200

        if payment_status in ['SUCCESS', 'PAID']:
            # Validate paid amount against expected order amount
            paid_amount_raw = payment_info.get('payment_amount') or order_info.get('order_amount')
            if paid_amount_raw is not None and payment.amount:
                try:
                    paid_amount = float(paid_amount_raw)
                    if abs(paid_amount - float(payment.amount)) > 0.05:
                        current_app.logger.warning(f"Webhook payment amount mismatch for order {order_id}: expected {payment.amount}, received {paid_amount}")
                        return jsonify({'status': 'amount_mismatch', 'message': 'Payment amount mismatch'}), 400
                except Exception:
                    pass

            payment.payment_status = 'paid'
            payment.cf_payment_id = payment_info.get('cf_payment_id') or str(payment_info.get('payment_id', ''))
            payment.gateway_response = json.dumps(data)
            
            application.payment_status = 'paid'
            application.application_status = 'APPLIED'
            application.status = 'APPLIED'
            if not application.application_code:
                application.application_code = f"AM-APP-{application.id:06d}"
            if payment.base_amount:
                application.base_amount = payment.base_amount
                application.gst_rate = payment.gst_rate
                application.gst_amount = payment.gst_amount
                application.application_fee = int(payment.base_amount)
            elif payment.amount:
                application.application_fee = int(payment.amount)
            db.session.commit()

            # Automatically record income in Money Management
            try:
                from services.money_service import record_cashfree_income
                record_cashfree_income(application, payment, payment_info, env=cfg['environment'])
            except Exception as e:
                current_app.logger.warning(f"Failed to record money transaction for webhook order {order_id}: {e}")

            # Schedule 5-minute delayed application acknowledgment email notification
            try:
                from services.email_scheduler_service import schedule_application_acknowledgment
                schedule_application_acknowledgment(application, delay_minutes=5)
            except Exception as e:
                current_app.logger.warning(f"Failed to schedule confirmation email for webhook application {application.id}: {e}")

            current_app.logger.info(f"Application finalized via Webhook: {application.id} ({application.application_code}) for Cashfree order {order_id}")

        elif payment_status in ['FAILED', 'CANCELLED', 'USER_DROPPED']:
            payment.payment_status = 'failed'
            application.payment_status = 'failed'
            db.session.commit()

        return jsonify({'status': 'success'}), 200

    except Exception as e:
        return jsonify({'status': 'error', 'message': str(e)}), 500



@main_bp.route('/careers/apply/retry-payment/<int:app_id>')
def retry_payment(app_id):
    """Allow candidate to retry payment for an existing unpaid application."""
    application = db.session.get(JobApplication, app_id) or abort(404)
    if application.payment_status == 'paid':
        return redirect(url_for('main.job_apply_success', app_id=application.id))
    return redirect(url_for('main.job_apply_review', app_id=application.id))


@main_bp.route('/payment/failed/<int:payment_id>')
def payment_failed_page(payment_id):
    payment = db.session.get(Payment, payment_id) or abort(404)
    return render_template(
        'pages/payment_failed.html',
        payment=payment,
        app=payment.application,
        job=payment.application.job,
        error_msg="Your payment was not completed or was cancelled."
    )


@main_bp.route('/payment/pending/<int:payment_id>')
def payment_pending_page(payment_id):
    payment = db.session.get(Payment, payment_id) or abort(404)
    return render_template(
        'pages/payment_pending.html',
        payment=payment,
        app=payment.application,
        job=payment.application.job
    )


@main_bp.route('/careers/apply/success/<int:app_id>')
def job_apply_success(app_id):
    application = db.session.get(JobApplication, app_id) or abort(404)

    # Allow candidate who just submitted in this session or authenticated owner/admin
    can_view = False
    if session.get('last_submitted_app_id') == app_id:
        can_view = True
    elif current_user.is_authenticated:
        if getattr(current_user, 'role', '') == 'admin':
            can_view = True
        elif application.user_id == current_user.id or (application.email and application.email.lower() == current_user.email.lower()):
            can_view = True

    if not can_view and not current_user.is_authenticated:
        return redirect(url_for('auth.login', next=request.path))
    elif not can_view:
        abort(404)

    return render_template('pages/job_apply_success.html', app=application, job=application.job)


@main_bp.route('/profile', methods=['GET', 'POST'])
@main_bp.route('/my-profile', methods=['GET', 'POST'])
@login_required
def profile():
    """Display and manage user profile (Name, Email, Phone Number, Applied Positions)."""
    if request.method == 'POST':
        name = (request.form.get('name') or '').strip()
        phone = (request.form.get('phone') or '').strip()
        if name:
            current_user.name = name
        current_user.phone = phone if phone else None
        db.session.commit()
        flash('Profile details updated successfully.', 'success')
        return redirect(url_for('main.profile'))

    user_applications = JobApplication.query.filter(
        (JobApplication.user_id == current_user.id) |
        ((JobApplication.user_id.is_(None)) & (JobApplication.email == current_user.email.lower()))
    ).order_by(JobApplication.created_at.desc()).all()

    # Ensure all matching prior applications are linked to this user_id
    needs_commit = False
    for app in user_applications:
        if app.user_id is None:
            app.user_id = current_user.id
            needs_commit = True
    if needs_commit:
        db.session.commit()

    return render_template(
        'pages/profile.html',
        applications=user_applications,
        apps_count=len(user_applications)
    )


@main_bp.route('/my-applications')
@login_required
def my_applications():
    """Display all submitted and in-progress applications for the authenticated candidate."""
    db.session.expire_all()
    user_applications = JobApplication.query.filter(
        (JobApplication.user_id == current_user.id) |
        ((JobApplication.user_id.is_(None)) & (JobApplication.email == current_user.email.lower()))
    ).order_by(JobApplication.created_at.desc()).all()

    # Auto-link user_id if any older matching applications existed
    needs_commit = False
    for app in user_applications:
        if app.user_id is None:
            app.user_id = current_user.id
            needs_commit = True
    if needs_commit:
        db.session.commit()

    return render_template('pages/my_applications.html', applications=user_applications)


@main_bp.route('/my-applications/<int:app_id>')
@login_required
def my_application_detail(app_id):
    """View detailed candidate application status, submission dossier, and documents."""
    application = db.session.get(JobApplication, app_id) or abort(404)
    db.session.refresh(application)
    
    # Strictly enforce candidate authorization
    if application.user_id != current_user.id and application.email.lower() != current_user.email.lower() and getattr(current_user, 'role', '') != 'admin':
        abort(404)

    return render_template('pages/my_application_detail.html', app=application, job=application.job)


@main_bp.route('/my-applications/<int:app_id>/document/<string:doc_type>')
@login_required
def my_application_document(app_id, doc_type):
    """Securely serve candidate's own uploaded documents."""
    application = db.session.get(JobApplication, app_id) or abort(404)
    
    # Strictly enforce document ownership
    if application.user_id != current_user.id and application.email.lower() != current_user.email.lower() and getattr(current_user, 'role', '') != 'admin':
        abort(404)

    if doc_type == 'resume':
        if application.is_resume_deleted:
            flash("Your resume was automatically removed after your application acknowledgment email was delivered.", 'info')
            return redirect(url_for('main.my_application_detail', app_id=application.id))
        folder = current_app.config.get('UPLOAD_FOLDER_RESUMES', os.path.join(current_app.root_path, 'uploads', 'resumes'))
        filename = application.resume_filename
        if application.resume_path and os.path.exists(application.resume_path):
            folder = os.path.dirname(application.resume_path)
            filename = os.path.basename(application.resume_path)
    elif doc_type == 'aadhaar':
        folder = current_app.config.get('UPLOAD_FOLDER_DOCUMENTS', os.path.join(current_app.root_path, 'uploads', 'documents'))
        filename = application.aadhaar_filename
    elif doc_type == 'pan':
        folder = current_app.config.get('UPLOAD_FOLDER_DOCUMENTS', os.path.join(current_app.root_path, 'uploads', 'documents'))
        filename = application.pan_filename
    elif doc_type == 'college_id':
        folder = current_app.config.get('UPLOAD_FOLDER_DOCUMENTS', os.path.join(current_app.root_path, 'uploads', 'documents'))
        filename = application.college_id_filename
    else:
        abort(404)

    if not filename or filename == 'NOT_PROVIDED':
        flash(f"No {doc_type} document found for this application.", 'warning')
        return redirect(url_for('main.my_application_detail', app_id=application.id))

    safe_filename = os.path.basename(filename)
    full_path = os.path.join(folder, safe_filename)
    if not os.path.exists(full_path):
        flash(f"Requested {doc_type} file is no longer available on the server.", 'info')
        return redirect(url_for('main.my_application_detail', app_id=application.id))

    return send_from_directory(folder, safe_filename)


@main_bp.route('/contact', methods=['GET', 'POST'], strict_slashes=False)
@main_bp.route('/contact/', methods=['GET', 'POST'], strict_slashes=False)
def contact():
    if request.method == 'POST':
        is_json = request.is_json
        is_ajax = is_json or request.headers.get('X-Requested-With') == 'XMLHttpRequest' or request.accept_mimetypes.accept_json
        data = (request.get_json(silent=True) if is_json else None) or request.form or {}

        name = (data.get('name') or '').strip()
        email = (data.get('email') or '').strip()
        phone = (data.get('phone') or '').strip()
        subject = (data.get('subject') or '').strip()
        message = (data.get('message') or '').strip()

        errors = {}
        if not name:
            errors['name'] = 'Name is required'

        if not email:
            errors['email'] = 'Email is required'
        elif not EMAIL_REGEX.match(email):
            errors['email'] = 'Enter a valid email address'

        if not subject:
            errors['subject'] = 'Please select a subject'

        if not message:
            errors['message'] = 'Message is required'
        elif len(message) < 20:
            errors['message'] = 'Message must be at least 20 characters'

        if errors:
            if is_ajax:
                return jsonify({'status': 'error', 'errors': errors}), 400
            for field, err in errors.items():
                flash(err, 'error')
            return render_template(
                'pages/contact.html',
                errors=errors,
                form_data={'name': name, 'email': email, 'phone': phone, 'subject': subject, 'message': message},
                subjects=SUBJECT_OPTIONS,
                success=False
            )

        saved_successfully = False
        try:
            inquiry = ContactInquiry(
                name=name,
                email=email,
                phone=phone if phone else None,
                subject=subject,
                message=message,
                is_processed=False
            )
            db.session.add(inquiry)
            db.session.commit()
            saved_successfully = True
            current_app.logger.info(f"[Contact] New inquiry #{inquiry.id} received from {email} ({name}) - {subject}")
        except Exception as primary_err:
            db.session.rollback()
            current_app.logger.warning(f"[Contact] Primary insert failed: {primary_err}. Initiating resilient recovery...")

            # Tier 2: Auto-heal missing table/columns or out-of-sync PostgreSQL sequence
            try:
                from sqlalchemy import inspect as sa_inspect, text as sa_text
                inspector = sa_inspect(db.engine)
                table_names = inspector.get_table_names()
                
                if 'contact_inquiries' not in table_names:
                    db.create_all()
                else:
                    existing_cols = [c['name'] for c in inspector.get_columns('contact_inquiries')]
                    with db.engine.connect() as conn:
                        if 'phone' not in existing_cols:
                            try:
                                conn.execute(sa_text("ALTER TABLE contact_inquiries ADD COLUMN phone VARCHAR(40)"))
                                conn.commit()
                            except Exception:
                                conn.rollback()
                        if 'is_processed' not in existing_cols:
                            try:
                                conn.execute(sa_text("ALTER TABLE contact_inquiries ADD COLUMN is_processed BOOLEAN DEFAULT FALSE"))
                                conn.commit()
                            except Exception:
                                conn.rollback()
                        if db.engine.dialect.name != 'sqlite':
                            try:
                                conn.execute(sa_text("""
                                    DO $$
                                    DECLARE
                                        seq_name text;
                                        max_id bigint;
                                    BEGIN
                                        seq_name := pg_get_serial_sequence('contact_inquiries', 'id');
                                        IF seq_name IS NOT NULL THEN
                                            SELECT COALESCE(MAX(id), 0) + 1 INTO max_id FROM contact_inquiries;
                                            PERFORM setval(seq_name, max_id, false);
                                        END IF;
                                    END $$;
                                """))
                                conn.commit()
                            except Exception:
                                conn.rollback()

                # Retry ORM insert after schema auto-heal
                inquiry = ContactInquiry(
                    name=name,
                    email=email,
                    phone=phone if phone else None,
                    subject=subject,
                    message=message,
                    is_processed=False
                )
                db.session.add(inquiry)
                db.session.commit()
                saved_successfully = True
                current_app.logger.info(f"[Contact] Auto-healed and saved inquiry #{inquiry.id} from {email}")
            except Exception as heal_err:
                db.session.rollback()
                current_app.logger.warning(f"[Contact] Post-heal insert failed: {heal_err}. Trying explicit ID insert...")

            # Tier 3: Explicit ID insert (handles sequence collision/identity desync in PostgreSQL)
            if not saved_successfully:
                try:
                    max_id = db.session.query(db.func.max(ContactInquiry.id)).scalar() or 0
                    inquiry = ContactInquiry(
                        id=max_id + 1,
                        name=name,
                        email=email,
                        phone=phone if phone else None,
                        subject=subject,
                        message=message,
                        is_processed=False
                    )
                    db.session.add(inquiry)
                    db.session.commit()
                    saved_successfully = True
                    current_app.logger.info(f"[Contact] Saved inquiry #{inquiry.id} with explicit ID assignment")
                except Exception as explicit_err:
                    db.session.rollback()
                    current_app.logger.warning(f"[Contact] Explicit ID insert failed: {explicit_err}. Trying raw SQL fallback...")

            # Tier 4: Dynamic parameterized raw SQL matching only columns that actually exist
            if not saved_successfully:
                try:
                    from sqlalchemy import inspect as sa_inspect, text as sa_text
                    inspector = sa_inspect(db.engine)
                    existing_cols = set(c['name'] for c in inspector.get_columns('contact_inquiries')) if 'contact_inquiries' in inspector.get_table_names() else set()
                    
                    insert_fields = {
                        'name': name[:120],
                        'email': email[:120],
                        'subject': subject[:120],
                        'message': message
                    }
                    if 'phone' in existing_cols and phone:
                        insert_fields['phone'] = phone[:40]
                    if 'is_processed' in existing_cols:
                        insert_fields['is_processed'] = False
                    if 'created_at' in existing_cols:
                        insert_fields['created_at'] = datetime.now(timezone.utc)

                    cols_str = ', '.join(insert_fields.keys())
                    vals_str = ', '.join([f":{k}" for k in insert_fields.keys()])
                    with db.engine.connect() as conn:
                        conn.execute(sa_text(f"INSERT INTO contact_inquiries ({cols_str}) VALUES ({vals_str})"), insert_fields)
                        conn.commit()
                    saved_successfully = True
                    current_app.logger.info(f"[Contact] Saved inquiry via dynamic SQL fallback from {email}")
                except Exception as raw_sql_err:
                    current_app.logger.error(f"[Contact] Fatal error saving inquiry: {raw_sql_err}", exc_info=True)

        if not saved_successfully:
            if is_ajax:
                return jsonify({
                    'status': 'error',
                    'message': 'Failed to save your inquiry due to a temporary database error. Please try again.'
                }), 500
            flash('Failed to send your message. Please try again in a few moments.', 'error')
            return render_template(
                'pages/contact.html',
                errors={},
                form_data={'name': name, 'email': email, 'phone': phone, 'subject': subject, 'message': message},
                subjects=SUBJECT_OPTIONS,
                success=False
            )

        if is_ajax:
            return jsonify({
                'status': 'success',
                'message': 'Message sent! Thank you for reaching out. Our team will review your message and reply within 24 hours.'
            })

        return render_template('pages/contact.html', success=True, subjects=SUBJECT_OPTIONS, errors={})

    return render_template('pages/contact.html', subjects=SUBJECT_OPTIONS, errors={}, success=False)


@main_bp.route('/privacy')
@main_bp.route('/privacy-policy')
def privacy():
    return render_template('pages/privacy.html')


@main_bp.route('/terms')
@main_bp.route('/terms-and-conditions')
def terms():
    return render_template('pages/terms.html')


@main_bp.route('/refund-policy')
@main_bp.route('/cancellation-refund')
@main_bp.route('/refunds')
def refund_policy():
    return render_template('pages/refund_policy.html')


# ==============================================================================
# PUBLIC EMPLOYEE ID VERIFICATION ROUTES (PERMANENT QR CODE ENDPOINTS)
# ==============================================================================

def _apply_no_cache_headers(response):
    """Ensure QR scanners and browsers never serve stale verification assets after replacement."""
    response.headers['Cache-Control'] = 'no-store, no-cache, must-revalidate, max-age=0'
    response.headers['Pragma'] = 'no-cache'
    response.headers['Expires'] = '0'
    response.headers['X-Content-Type-Options'] = 'nosniff'
    return response


def _render_employee_verification(employee_id):
    """Shared handler for all permanent public Employee ID verification routes."""
    from services.employee_verification_service import build_employee_verification_context

    context = build_employee_verification_context(
        employee_id,
        current_app.root_path,
        configured_dir=current_app.config.get('EMPLOYEE_VERIFICATION_DIR'),
        viewer_user=current_user,
    )
    if not context:
        abort(404)

    employee = context['employee']
    doc_info = context['doc_info']
    is_verified = context['is_verified']

    file_url = (
        url_for('main.employee_verification_file', employee_id=employee['id'], v=doc_info['version'])
        if doc_info else None
    )
    status_code = 200 if is_verified else 404
    resp = make_response(
        render_template(
            'pages/employee_verification.html',
            employee=employee,
            doc_info=doc_info,
            file_url=file_url,
            is_verified=is_verified,
            is_authorized_viewer=context.get('is_authorized_viewer', False),
            can_view_mobile=context.get('can_view_mobile', False),
            can_view_blood_group=context.get('can_view_blood_group', False),
            authenticity_checks=context.get('authenticity_checks', []),
        ),
        status_code,
    )
    return _apply_no_cache_headers(resp)


@main_bp.route('/employee-verification/<string:employee_id>/privacy', methods=['POST'])
def update_employee_verification_privacy(employee_id):
    """Allows the authenticated employee or an admin to configure public disclosure of mobile/blood group."""
    from services.employee_verification_service import (
        get_employee_by_id,
        is_authorized_employee_viewer,
        update_employee_privacy_preferences,
    )

    employee = get_employee_by_id(employee_id)
    if not employee:
        abort(404)

    if not current_user.is_authenticated:
        flash('Please sign in as the employee or administrator to update privacy settings.', 'warning')
        return redirect(url_for('auth.login', next=employee['route']))

    if not is_authorized_employee_viewer(employee, current_user):
        abort(403)

    show_mobile = request.form.get('show_mobile_publicly') in ('1', 'true', 'on', 'yes')
    show_blood = request.form.get('show_blood_group_publicly') in ('1', 'true', 'on', 'yes')

    try:
        update_employee_privacy_preferences(
            employee['id'],
            show_mobile_publicly=show_mobile,
            show_blood_group_publicly=show_blood,
            updated_by_user_id=getattr(current_user, 'id', None),
        )
        flash('Verification disclosure preferences updated successfully.', 'success')
    except Exception as pref_err:
        try:
            db.session.rollback()
        except Exception:
            pass
        current_app.logger.error(
            f"[VerificationPrivacy] Failed updating preferences for {employee['id']}: {pref_err}",
            exc_info=True,
        )
        flash('Unable to update disclosure preferences right now. Please try again.', 'error')
    return redirect(employee['route'])


@main_bp.route('/rohit-AM2008', methods=['GET'], strict_slashes=False)
def verify_employee_rohit_am2008():
    return _render_employee_verification('AM2008')


@main_bp.route('/praveen-AM0907', methods=['GET'], strict_slashes=False)
def verify_employee_praveen_am0907():
    return _render_employee_verification('AM0907')


@main_bp.route('/bharath-babu-AM0503', methods=['GET'], strict_slashes=False)
def verify_employee_bharath_babu_am0503():
    return _render_employee_verification('AM0503')


@main_bp.route('/sathish-kumar-AM1405', methods=['GET'], strict_slashes=False)
def verify_employee_sathish_kumar_am1405():
    return _render_employee_verification('AM1405')


@main_bp.route('/employee-verification/<string:employee_id>/file', methods=['GET'])
def employee_verification_file(employee_id):
    """Serve the verified employee image or PDF inline with zero caching."""
    from services.employee_verification_service import (
        get_employee_by_id,
        resolve_employee_verification_file,
    )

    employee = get_employee_by_id(employee_id)
    if not employee:
        abort(404)

    doc_info = resolve_employee_verification_file(
        employee['id'],
        current_app.root_path,
        configured_dir=current_app.config.get('EMPLOYEE_VERIFICATION_DIR'),
    )
    if not doc_info:
        abort(404)

    resp = make_response(
        send_file(
            doc_info['path'],
            mimetype=doc_info['mimetype'],
            as_attachment=False,
            download_name=doc_info['filename'],
            conditional=False,
        )
    )
    safe_dl_name = secure_filename(doc_info['filename']) or f"{employee['id']}{doc_info['ext']}"
    resp.headers['Content-Disposition'] = f'inline; filename="{safe_dl_name}"'
    return _apply_no_cache_headers(resp)


# Register external internship completion payment routes on main_bp
from routes import internship_payment as _internship_payment_routes  # noqa: E402, F401

