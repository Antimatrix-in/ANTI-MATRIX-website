import logging
import os
import sys
from datetime import datetime, timezone
from flask import Flask, render_template, jsonify, send_from_directory, abort, request, redirect, url_for, flash, current_app
from flask_login import LoginManager
from flask_wtf.csrf import CSRFProtect, CSRFError
from config import config, INTERNSHIP_FEES, INTERNSHIP_PRICING
from models import db, User, JobPosting, JobApplication, Payment, ContactInquiry
from routes import main_bp, auth_bp, contact_bp, admin_bp

logging.basicConfig(
    level=logging.INFO,
    format='[%(asctime)s] %(levelname)s: %(message)s',
    stream=sys.stdout
)
logger = logging.getLogger('anti_matrix')

csrf = CSRFProtect()
login_manager = LoginManager()


def create_app(config_name=None):
    if config_name is None:
        config_name = os.environ.get('FLASK_CONFIG', 'default')

    app = Flask(__name__)
    app.config.from_object(config[config_name])

    # Ensure upload directories exist
    upload_resumes = app.config.get('UPLOAD_FOLDER_RESUMES', os.path.join(app.root_path, 'uploads', 'resumes'))
    upload_documents = app.config.get('UPLOAD_FOLDER_DOCUMENTS', os.path.join(app.root_path, 'uploads', 'documents'))
    os.makedirs(upload_resumes, exist_ok=True)
    os.makedirs(upload_documents, exist_ok=True)


    # Initialize extensions
    db.init_app(app)
    csrf.init_app(app)
    login_manager.init_app(app)

    # Initialize OAuth (Google & GitHub)
    from services.oauth_service import init_oauth
    init_oauth(app)

    # Reverse proxy header support (ensures correct HTTPS redirects behind proxies)
    from werkzeug.middleware.proxy_fix import ProxyFix
    app.wsgi_app = ProxyFix(app.wsgi_app, x_for=1, x_proto=1, x_host=1, x_prefix=1)

    # Exempt Cashfree webhook and contact API endpoints from CSRF
    from routes.main import cashfree_webhook
    from routes.internship_payment import internship_cashfree_webhook
    csrf.exempt(cashfree_webhook)
    csrf.exempt(internship_cashfree_webhook)
    csrf.exempt(contact_bp)

    login_manager.login_view = 'auth.login'
    login_manager.login_message = 'Please log in to access this page.'
    login_manager.login_message_category = 'info'


    @login_manager.user_loader
    def load_user(user_id):
        try:
            user_id_int = int(user_id)
        except (ValueError, TypeError) as val_err:
            try:
                log_fn = current_app.logger.debug if current_app else logger.debug
                log_fn(f"[AuthLoader] Invalid non-integer user_id format: {user_id!r}")
            except Exception:
                pass
            return None

        try:
            return db.session.get(User, user_id_int)
        except Exception as e:
            try:
                log_fn = current_app.logger.error if current_app else logger.error
                log_fn(f"[AuthLoader] Database error during session user lookup for user_id={user_id_int}: {e}")
            except Exception:
                logger.error(f"[AuthLoader] Database error during session user lookup for user_id={user_id_int}: {e}")
            try:
                db.session.rollback()
            except Exception:
                pass
            return None

    # Register blueprints
    app.register_blueprint(main_bp)
    app.register_blueprint(auth_bp)
    app.register_blueprint(contact_bp)
    app.register_blueprint(admin_bp)

    # Global context processors for Jinja templates
    @app.context_processor
    def inject_globals():
        return {
            'current_year': datetime.now().year,
            'app_name': 'Anti-Matrix'
        }

    @app.route('/api/health', methods=['GET'])
    def health_check():
        return jsonify({
            'status': 'OK',
            'message': 'Your API is running',
            'timestamp': datetime.now(timezone.utc).isoformat()
        })

    @app.route('/assets/<path:filename>', methods=['GET'])
    def serve_assets(filename):
        assets_dir = os.path.join(app.root_path, 'assets')
        target_path = os.path.join(assets_dir, filename)
        if os.path.exists(target_path):
            return send_from_directory(assets_dir, filename)
        static_assets_dir = os.path.join(app.root_path, 'static', 'assets')
        if os.path.exists(os.path.join(static_assets_dir, filename)):
            return send_from_directory(static_assets_dir, filename)
        if filename == 'logo.png':
            fallback_dir = os.path.join(app.root_path, 'static', 'images')
            if os.path.exists(os.path.join(fallback_dir, 'logo.png')):
                return send_from_directory(fallback_dir, 'logo.png')
        abort(404)


    # Error Handlers
    @app.errorhandler(403)
    def forbidden(e):
        return render_template('errors/403.html'), 403

    @app.errorhandler(404)
    def page_not_found(e):
        return render_template('errors/404.html'), 404

    @app.errorhandler(500)
    def internal_server_error(e):
        logger.error(f"Internal server error (500): {e}", exc_info=True)
        if request.is_json or request.headers.get('X-Requested-With') == 'XMLHttpRequest' or request.path.startswith('/api/'):
            return jsonify({'status': 'error', 'message': 'An unexpected server error occurred. Please try again.'}), 500
        return render_template('errors/500.html'), 500

    @app.errorhandler(CSRFError)
    def handle_csrf_error(e):
        logger.warning(f"CSRF validation failed on {request.method} {request.path}: {e.description}")
        if request.is_json or request.headers.get('X-Requested-With') == 'XMLHttpRequest' or request.path.startswith('/api/'):
            return jsonify({
                'status': 'error',
                'message': 'Security token expired or invalid. Please refresh the page and try again.'
            }), 400
        flash('Your session expired. Please refresh the page and try submitting again.', 'warning')
        return redirect(request.referrer or url_for('main.contact'))

    # Auto-initialize database tables and seed default data
    with app.app_context():
        db.create_all()
        
        # Ensure default internship benefits exist (seeds only if empty)
        try:
            from services.internship_benefit_service import ensure_default_internship_benefits
            ensure_default_internship_benefits()
        except Exception as e:
            logger.warning(f"Internship benefits initialization note: {e}")

        # Log database backend safely without exposing credentials or hosts
        backend_name = db.engine.dialect.name.upper()
        logger.info(f"DATABASE CONFIGURATION DETECTED: {backend_name}")

        # Ensure database schema is updated for user_id on job_applications
        try:
            from sqlalchemy import inspect, text
            inspector = inspect(db.engine)
            dialect_is_sqlite = (db.engine.dialect.name == 'sqlite')

            # Ensure email_verified exists on users table
            if 'users' in inspector.get_table_names():
                u_cols = [c['name'] for c in inspector.get_columns('users')]
                if 'email_verified' not in u_cols:
                    with db.engine.connect() as conn:
                        default_val = "FALSE" if not dialect_is_sqlite else "0"
                        bool_type = "BOOLEAN" if not dialect_is_sqlite else "INTEGER"
                        conn.execute(text(f"ALTER TABLE users ADD COLUMN email_verified {bool_type} DEFAULT {default_val}"))
                        conn.commit()

            if 'job_applications' in inspector.get_table_names():
                cols = [c['name'] for c in inspector.get_columns('job_applications')]
                if 'user_id' not in cols:
                    with db.engine.connect() as conn:
                        conn.execute(text('ALTER TABLE job_applications ADD COLUMN user_id INTEGER REFERENCES users(id)'))
                        try:
                            conn.execute(text('CREATE INDEX IF NOT EXISTS ix_job_applications_user_id ON job_applications (user_id)'))
                        except Exception:
                            pass
                        conn.commit()

                if 'application_success_email_status' not in cols:
                    with db.engine.connect() as conn:
                        conn.execute(text("ALTER TABLE job_applications ADD COLUMN application_success_email_status VARCHAR(30) DEFAULT 'PENDING' NOT NULL"))
                        conn.commit()

                if 'application_success_email_sent_at' not in cols:
                    with db.engine.connect() as conn:
                        type_str = "DATETIME" if dialect_is_sqlite else "TIMESTAMP"
                        conn.execute(text(f"ALTER TABLE job_applications ADD COLUMN application_success_email_sent_at {type_str}"))
                        conn.commit()

                if 'joining_date' not in cols:
                    with db.engine.connect() as conn:
                        conn.execute(text("ALTER TABLE job_applications ADD COLUMN joining_date VARCHAR(100)"))
                        conn.commit()

                if 'joining_email_status' not in cols:
                    with db.engine.connect() as conn:
                        conn.execute(text("ALTER TABLE job_applications ADD COLUMN joining_email_status VARCHAR(30) DEFAULT 'NOT_SENT' NOT NULL"))
                        conn.commit()

                if 'joining_email_sent_at' not in cols:
                    with db.engine.connect() as conn:
                        conn.execute(text(f"ALTER TABLE job_applications ADD COLUMN joining_email_sent_at {type_str}"))
                        conn.commit()

                if 'offer_completed_at' not in cols:
                    with db.engine.connect() as conn:
                        conn.execute(text(f"ALTER TABLE job_applications ADD COLUMN offer_completed_at {type_str}"))
                        conn.commit()

                if 'hired_at' not in cols:
                    with db.engine.connect() as conn:
                        conn.execute(text(f"ALTER TABLE job_applications ADD COLUMN hired_at {type_str}"))
                        conn.commit()

                float_type = "REAL" if dialect_is_sqlite else "DOUBLE PRECISION"
                if 'base_amount' not in cols:
                    with db.engine.connect() as conn:
                        conn.execute(text(f"ALTER TABLE job_applications ADD COLUMN base_amount {float_type}"))
                        conn.commit()
                if 'gst_rate' not in cols:
                    with db.engine.connect() as conn:
                        conn.execute(text(f"ALTER TABLE job_applications ADD COLUMN gst_rate {float_type} DEFAULT 18.0"))
                        conn.commit()
                if 'gst_amount' not in cols:
                    with db.engine.connect() as conn:
                        conn.execute(text(f"ALTER TABLE job_applications ADD COLUMN gst_amount {float_type}"))
                        conn.commit()
                
                # Auto-link existing applications where user email matches
                with db.engine.connect() as conn:
                    conn.execute(text('''
                        UPDATE job_applications
                        SET user_id = (
                            SELECT id FROM users WHERE LOWER(users.email) = LOWER(job_applications.email) LIMIT 1
                        )
                        WHERE user_id IS NULL AND EXISTS (
                            SELECT 1 FROM users WHERE LOWER(users.email) = LOWER(job_applications.email)
                        )
                    '''))
                    conn.commit()

                # Safe database-level uniqueness index check for candidate email and phone
                try:
                    with db.engine.connect() as conn:
                        dup_email_res = conn.execute(text('''
                            SELECT LOWER(TRIM(email)) FROM job_applications
                            GROUP BY LOWER(TRIM(email)) HAVING count(*) > 1
                        ''')).fetchall()
                        dup_phone_res = conn.execute(text('''
                            SELECT TRIM(phone) FROM job_applications
                            GROUP BY TRIM(phone) HAVING count(*) > 1
                        ''')).fetchall()

                        if dup_email_res:
                            logger.warning(f"Existing duplicate emails detected in database: {[r[0] for r in dup_email_res]}. Preserving all records and skipping unique email index.")
                        else:
                            if dialect_is_sqlite:
                                conn.execute(text('CREATE UNIQUE INDEX IF NOT EXISTS uq_job_applications_email ON job_applications (email)'))
                            else:
                                conn.execute(text('CREATE UNIQUE INDEX IF NOT EXISTS uq_job_applications_email ON job_applications (LOWER(TRIM(email)))'))

                        if dup_phone_res:
                            logger.warning(f"Existing duplicate phones detected in database: {[r[0] for r in dup_phone_res]}. Preserving all records and skipping unique phone index.")
                        else:
                            conn.execute(text('CREATE UNIQUE INDEX IF NOT EXISTS uq_job_applications_phone ON job_applications (phone)'))
                        conn.commit()
                except Exception as uq_err:
                    logger.warning(f"Notice on candidate uniqueness index: {uq_err}")

            if 'employee_documents' in inspector.get_table_names():
                emp_doc_col_objs = inspector.get_columns('employee_documents')
                emp_doc_cols = [c['name'] for c in emp_doc_col_objs]
                emp_id_col = next((c for c in emp_doc_col_objs if c['name'] == 'employee_id'), None)

                # If employee_id is NOT NULL in SQLite table definition, migrate it non-destructively (SQLite only)
                if dialect_is_sqlite and emp_id_col and not emp_id_col.get('nullable', True):
                    with db.engine.connect() as conn:
                        conn.execute(text('''
                            CREATE TABLE IF NOT EXISTS employee_documents_new (
                                id INTEGER PRIMARY KEY AUTOINCREMENT,
                                application_id INTEGER REFERENCES job_applications(id) ON DELETE CASCADE,
                                employee_id INTEGER REFERENCES employees(id) ON DELETE CASCADE,
                                template_id INTEGER REFERENCES document_templates(id) ON DELETE SET NULL,
                                document_type VARCHAR(50) NOT NULL DEFAULT 'offer_letter',
                                file_name VARCHAR(255) NOT NULL,
                                file_path VARCHAR(500) NOT NULL,
                                status VARCHAR(30) NOT NULL DEFAULT 'GENERATED',
                                email_status VARCHAR(30) NOT NULL DEFAULT 'not_sent',
                                email_error TEXT,
                                generated_at DATETIME NOT NULL,
                                verified_at DATETIME,
                                sent_at DATETIME,
                                created_at DATETIME NOT NULL,
                                updated_at DATETIME NOT NULL
                            )
                        '''))
                        existing_cols = set(emp_doc_cols)
                        target_cols = [c for c in ['id', 'employee_id', 'document_type', 'file_name', 'file_path', 'status', 'email_status', 'email_error', 'generated_at', 'verified_at', 'sent_at', 'created_at', 'updated_at', 'template_id', 'application_id'] if c in existing_cols]
                        cols_str = ', '.join(target_cols)
                        conn.execute(text(f'INSERT INTO employee_documents_new ({cols_str}) SELECT {cols_str} FROM employee_documents'))
                        conn.execute(text('DROP TABLE employee_documents'))
                        conn.execute(text('ALTER TABLE employee_documents_new RENAME TO employee_documents'))
                        try:
                            conn.execute(text('CREATE INDEX IF NOT EXISTS ix_employee_documents_application_id ON employee_documents (application_id)'))
                            conn.execute(text('CREATE INDEX IF NOT EXISTS ix_employee_documents_employee_id ON employee_documents (employee_id)'))
                        except Exception:
                            pass
                        conn.commit()
                else:
                    if 'template_id' not in emp_doc_cols:
                        with db.engine.connect() as conn:
                            conn.execute(text('ALTER TABLE employee_documents ADD COLUMN template_id INTEGER REFERENCES document_templates(id)'))
                            conn.commit()
                    if 'application_id' not in emp_doc_cols:
                        with db.engine.connect() as conn:
                            conn.execute(text('ALTER TABLE employee_documents ADD COLUMN application_id INTEGER REFERENCES job_applications(id)'))
                            try:
                                conn.execute(text('CREATE INDEX IF NOT EXISTS ix_employee_documents_application_id ON employee_documents (application_id)'))
                            except Exception:
                                pass
                            conn.commit()

                # Backfill application_id for existing employee_documents from employees table
                with db.engine.connect() as conn:
                    conn.execute(text('''
                        UPDATE employee_documents
                        SET application_id = (
                            SELECT application_id FROM employees WHERE employees.id = employee_documents.employee_id LIMIT 1
                        )
                        WHERE application_id IS NULL AND employee_id IS NOT NULL
                    '''))
                    conn.commit()

            if 'employees' in inspector.get_table_names():
                emp_cols = [c['name'] for c in inspector.get_columns('employees')]
                bool_false = "0" if dialect_is_sqlite else "FALSE"
                with db.engine.connect() as conn:
                    if 'temp_password_encrypted' not in emp_cols:
                        conn.execute(text("ALTER TABLE employees ADD COLUMN temp_password_encrypted VARCHAR(500)"))
                    if 'temporary_password_active' not in emp_cols:
                        conn.execute(text("ALTER TABLE employees ADD COLUMN temporary_password_active BOOLEAN DEFAULT TRUE NOT NULL"))
                        conn.execute(text("UPDATE employees SET temporary_password_active = FALSE WHERE temp_password_encrypted IS NULL"))
                    if 'mobile_number' not in emp_cols:
                        conn.execute(text("ALTER TABLE employees ADD COLUMN mobile_number VARCHAR(30)"))
                    if 'blood_group' not in emp_cols:
                        conn.execute(text("ALTER TABLE employees ADD COLUMN blood_group VARCHAR(10)"))
                    if 'show_mobile_publicly' not in emp_cols:
                        conn.execute(text(f"ALTER TABLE employees ADD COLUMN show_mobile_publicly BOOLEAN DEFAULT {bool_false} NOT NULL"))
                    if 'show_blood_group_publicly' not in emp_cols:
                        conn.execute(text(f"ALTER TABLE employees ADD COLUMN show_blood_group_publicly BOOLEAN DEFAULT {bool_false} NOT NULL"))
                    conn.commit()

                # Safely update mobile_number & blood_group on any existing Employee DB rows (never creating duplicates)
                try:
                    from services.employee_verification_service import sync_existing_employee_personal_fields
                    sync_existing_employee_personal_fields()
                except Exception as sync_emp_err:
                    logger.warning(f"Note on employee verification DB sync: {sync_emp_err}")

            # Ensure users table has OAuth & profile columns
            if 'users' in inspector.get_table_names():
                user_cols = [c['name'] for c in inspector.get_columns('users')]
                with db.engine.connect() as conn:
                    if 'profile_picture' not in user_cols:
                        conn.execute(text("ALTER TABLE users ADD COLUMN profile_picture VARCHAR(500)"))
                    if 'provider' not in user_cols:
                        conn.execute(text("ALTER TABLE users ADD COLUMN provider VARCHAR(50) DEFAULT 'email' NOT NULL"))
                    if 'provider_id' not in user_cols:
                        conn.execute(text("ALTER TABLE users ADD COLUMN provider_id VARCHAR(255)"))
                        try:
                            conn.execute(text("CREATE INDEX IF NOT EXISTS ix_users_provider_id ON users (provider_id)"))
                        except Exception:
                            pass
                    if 'phone' not in user_cols:
                        conn.execute(text("ALTER TABLE users ADD COLUMN phone VARCHAR(50)"))
                    if 'last_login' not in user_cols:
                        type_str = "DATETIME" if dialect_is_sqlite else "TIMESTAMP"
                        conn.execute(text(f"ALTER TABLE users ADD COLUMN last_login {type_str}"))
                    if not dialect_is_sqlite:
                        try:
                            conn.execute(text("""
                                DO $$
                                DECLARE
                                    seq_name text;
                                    max_id bigint;
                                BEGIN
                                    seq_name := pg_get_serial_sequence('users', 'id');
                                    IF seq_name IS NOT NULL THEN
                                        SELECT COALESCE(MAX(id), 0) + 1 INTO max_id FROM users;
                                        PERFORM setval(seq_name, max_id, false);
                                    END IF;
                                END $$;
                            """))
                        except Exception as e:
                            logger.warning(f"Note on sequence sync for users: {e}")
                    conn.commit()

            # Ensure payments table has base_amount, gst_rate, gst_amount
            if 'payments' in inspector.get_table_names():
                pay_cols = [c['name'] for c in inspector.get_columns('payments')]
                float_type = "REAL" if dialect_is_sqlite else "DOUBLE PRECISION"
                with db.engine.connect() as conn:
                    if 'base_amount' not in pay_cols:
                        conn.execute(text(f"ALTER TABLE payments ADD COLUMN base_amount {float_type}"))
                    if 'gst_rate' not in pay_cols:
                        conn.execute(text(f"ALTER TABLE payments ADD COLUMN gst_rate {float_type} DEFAULT 18.0"))
                    if 'gst_amount' not in pay_cols:
                        conn.execute(text(f"ALTER TABLE payments ADD COLUMN gst_amount {float_type}"))
                    conn.commit()

            # Ensure job_postings table has job_id, job_code, duration, updated_at columns
            if 'job_postings' in inspector.get_table_names():
                jp_cols = [c['name'] for c in inspector.get_columns('job_postings')]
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

            # Ensure contact_inquiries table has all required columns and sequence sync
            if 'contact_inquiries' in inspector.get_table_names():
                ci_cols = [c['name'] for c in inspector.get_columns('contact_inquiries')]
                with db.engine.connect() as conn:
                    if 'is_processed' not in ci_cols:
                        try:
                            conn.execute(text("ALTER TABLE contact_inquiries ADD COLUMN is_processed BOOLEAN DEFAULT FALSE"))
                            conn.commit()
                        except Exception as e:
                            conn.rollback()
                            logger.warning(f"Note on adding is_processed to contact_inquiries: {e}")

                    if 'phone' not in ci_cols:
                        try:
                            conn.execute(text("ALTER TABLE contact_inquiries ADD COLUMN phone VARCHAR(40)"))
                            conn.commit()
                        except Exception as e:
                            conn.rollback()
                            logger.warning(f"Note on adding phone to contact_inquiries: {e}")

                    if not dialect_is_sqlite:
                        try:
                            conn.execute(text("""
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
                        except Exception as e:
                            conn.rollback()
                            logger.warning(f"Note on sequence sync for contact_inquiries: {e}")

            # Ensure email_templates table has description, category, and is_active columns
            if 'email_templates' in inspector.get_table_names():
                tmpl_cols = [c['name'] for c in inspector.get_columns('email_templates')]
                with db.engine.connect() as conn:
                    if 'description' not in tmpl_cols:
                        conn.execute(text("ALTER TABLE email_templates ADD COLUMN description TEXT"))
                    if 'category' not in tmpl_cols:
                        conn.execute(text("ALTER TABLE email_templates ADD COLUMN category VARCHAR(50) DEFAULT 'Recruitment'"))
                    if 'is_active' not in tmpl_cols:
                        conn.execute(text("ALTER TABLE email_templates ADD COLUMN is_active BOOLEAN DEFAULT TRUE NOT NULL"))
                    conn.commit()

            # Ensure email_template_mappings table exists
            if 'email_template_mappings' not in inspector.get_table_names():
                from models import EmailTemplateMapping
                EmailTemplateMapping.__table__.create(db.engine, checkfirst=True)

            # Ensure default templates and event mappings are safely initialized
            try:
                from services.email_template_service import ensure_default_templates_and_mappings
                ensure_default_templates_and_mappings()
            except Exception as tmpl_init_err:
                logger.warning(f"Email templates/mappings initialization note: {tmpl_init_err}")

            # Ensure partners table exists
            if 'partners' not in inspector.get_table_names():
                from models.partner import Partner
                Partner.__table__.create(db.engine, checkfirst=True)

            # Ensure money_transactions has partner_id column
            if 'money_transactions' in inspector.get_table_names():
                mt_cols = [c['name'] for c in inspector.get_columns('money_transactions')]
                if 'partner_id' not in mt_cols:
                    with db.engine.connect() as conn:
                        conn.execute(text("ALTER TABLE money_transactions ADD COLUMN partner_id INTEGER REFERENCES partners(id)"))
                        conn.commit()

            # Ensure core partners are safely initialized
            try:
                from services.money_service import ensure_default_partners_initialized
                ensure_default_partners_initialized()
            except Exception as partner_init_err:
                logger.warning(f"Partner initialization note: {partner_init_err}")
        except Exception as e:
            app.logger.warning(f"Database auto-migration note: {str(e)}")

        # Maintain primary configured admin user (preserve existing record, ID, and data)
        admin_email = os.environ.get('ADMIN_EMAIL', 'admin@antimatrix.ai').strip()
        admin_password = os.environ.get('ADMIN_PASSWORD', 'Admin@AntiMatrix2026!')
        admin_user = User.query.filter(User.email.ilike(admin_email)).first()
        if not admin_user:
            default_admin = User(
                name='Anti-Matrix Admin',
                email=admin_email.lower(),
                role='admin',
                is_active=True
            )
            default_admin.set_password(admin_password)
            db.session.add(default_admin)
            db.session.commit()
        else:
            # Preserve existing user ID, created_at, and relationships.
            # Restore admin role and valid password hash if corrupted/overwritten.
            needs_update = False
            if admin_user.role != 'admin':
                admin_user.role = 'admin'
                needs_update = True
            if not admin_user.is_active:
                admin_user.is_active = True
                needs_update = True
            if not admin_user.check_password(admin_password):
                admin_user.set_password(admin_password)
                needs_update = True
            if needs_update:
                db.session.commit()

        logger.info("APPLICATION IMPORT SUCCESS | SERVER READY")

        # Start the 5-minute delayed acknowledgment email background worker
        try:
            from services.email_scheduler_service import start_email_scheduler_worker
            start_email_scheduler_worker(app)
        except Exception as e:
            logger.warning(f"Could not start email scheduler worker: {e}")

    return app


port_env = os.environ.get('PORT', '10000')
concurrency_env = os.environ.get('WEB_CONCURRENCY', '1')
logger.info(f"STARTING ANTI-MATRIX CONTAINER | PORT={port_env} | WEB_CONCURRENCY={concurrency_env} | GUNICORN STARTING")

app = create_app()

if __name__ == '__main__':
    port = int(os.environ.get('PORT', 5001))
    app.run(host='0.0.0.0', port=port, debug=True)
