import io
import os
import shutil
import tempfile
import unittest
from datetime import datetime, timezone, timedelta
from unittest.mock import patch

from app import create_app
from models import db, User, JobPosting, JobApplication, EmailLog, EmailTemplate, EmailTemplateMapping, Payment
from services.email_scheduler_service import process_due_acknowledgment_emails
from services.email_service import send_application_successful_email
from services.email_template_service import ensure_default_templates_and_mappings
from services.resume_cleanup_service import (
    cleanup_application_resume,
    retry_failed_resume_cleanups,
)


class ResumeCleanupAfterAcknowledgmentTestCase(unittest.TestCase):
    """
    Comprehensive verification suite for automatic resume deletion strictly after
    successful Application Submitted Successfully acknowledgment email delivery.
    """

    def setUp(self):
        self.temp_upload_dir = tempfile.mkdtemp(prefix='am_resume_test_')
        self.resumes_dir = os.path.join(self.temp_upload_dir, 'resumes')
        self.docs_dir = os.path.join(self.temp_upload_dir, 'documents')
        os.makedirs(self.resumes_dir, exist_ok=True)
        os.makedirs(self.docs_dir, exist_ok=True)

        self.app = create_app('testing')
        self.app.config['TESTING'] = True
        self.app.config['WTF_CSRF_ENABLED'] = False
        self.app.config['UPLOAD_FOLDER'] = self.resumes_dir
        self.app.config['UPLOAD_FOLDER_RESUMES'] = self.resumes_dir
        self.app.config['UPLOAD_FOLDER_DOCUMENTS'] = self.docs_dir
        self.client = self.app.test_client()

        self.app_context = self.app.app_context()
        self.app_context.push()

        db.create_all()
        EmailLog.query.delete()
        EmailTemplateMapping.query.delete()
        EmailTemplate.query.delete()
        Payment.query.delete()
        JobApplication.query.delete()
        JobPosting.query.delete()
        User.query.delete()
        db.session.commit()

        ensure_default_templates_and_mappings()

        # Create Admin
        self.admin = User(
            name='Anti-Matrix Admin',
            email='admin@antimatrix.co.in',
            role='admin',
            is_active=True,
            email_verified=True
        )
        self.admin.set_password('AdminSecure2026!')
        db.session.add(self.admin)

        # Create Candidates
        self.cand1 = User(
            name='Kavya Nair',
            email='kavya@example.com',
            role='member',
            is_active=True,
            email_verified=True
        )
        self.cand1.set_password('KavyaPass123!')
        db.session.add(self.cand1)

        self.cand2 = User(
            name='Siddharth Roy',
            email='siddharth@example.com',
            role='member',
            is_active=True,
            email_verified=True
        )
        self.cand2.set_password('SidPass123!')
        db.session.add(self.cand2)

        # Create Job Opening
        self.job = JobPosting(
            title='AI Systems Intern',
            job_code='JB3001',
            department='AI Engineering',
            location='Remote',
            employment_type='Internship',
            duration='1_month',
            short_description='Work on LLM pipelines.',
            description='Build production AI services.',
            is_active=True
        )
        db.session.add(self.job)
        db.session.commit()

    def tearDown(self):
        db.session.remove()
        self.app_context.pop()
        shutil.rmtree(self.temp_upload_dir, ignore_errors=True)

    def _login(self, email, password):
        return self.client.post('/login', data={'email': email, 'password': password}, follow_redirects=True)

    def _create_resume_file(self, filename, content=b'%PDF-1.4\n%Mock Resume Content\n%%EOF'):
        path = os.path.join(self.resumes_dir, filename)
        with open(path, 'wb') as f:
            f.write(content)
        return path

    def _create_doc_file(self, filename, content=b'%PDF-1.4\n%Mock Doc Content\n%%EOF'):
        path = os.path.join(self.docs_dir, filename)
        with open(path, 'wb') as f:
            f.write(content)
        return path

    def _create_application(self, full_name='Kavya Nair', email='kavya@example.com', phone='9876543210',
                            user=None, minutes_ago=0, resume_filename='kavya_resume.pdf',
                            ack_status='Pending', aadhaar_filename=None):
        resume_path = self._create_resume_file(resume_filename)
        aadhaar_path = self._create_doc_file(aadhaar_filename) if aadhaar_filename else None

        app_obj = JobApplication(
            job_id=self.job.id,
            user_id=user.id if user else self.cand1.id,
            full_name=full_name,
            email=email,
            phone=phone,
            duration='1_month',
            college='NIT Calicut',
            resume_filename=resume_filename,
            resume_path=resume_path,
            aadhaar_filename=aadhaar_filename,
            aadhaar_path=aadhaar_path,
            application_fee=199,
            payment_status='pending',
            application_status='Applied',
            status='Applied',
            application_success_email_status=ack_status,
            created_at=datetime.now(timezone.utc) - timedelta(minutes=minutes_ago)
        )
        db.session.add(app_obj)
        db.session.commit()
        app_obj.application_code = JobApplication.generate_unique_application_code(app_obj.id)
        db.session.commit()
        return app_obj

    # -------------------------------------------------------------------------
    # Tests 1 - 4: Application submission, 5m delay, resume preserved while pending
    # -------------------------------------------------------------------------

    def test_01_submit_application_saves_resume_and_waits_five_minutes(self):
        """Candidate submits application with resume -> email waits 5 min and resume stays on disk."""
        self._login('kavya@example.com', 'KavyaPass123!')

        pdf_bytes = b'%PDF-1.4\n1 0 obj\n<< /Type /Catalog >>\nendobj\n%%EOF'
        res = self.client.post(
            f'/careers/apply/{self.job.id}',
            data={
                'full_name': 'Kavya Nair',
                'email': 'kavya@example.com',
                'phone': '9876543210',
                'duration': '1_month',
                'college': 'NIT Calicut',
                'resume': (io.BytesIO(pdf_bytes), 'kavya_cv.pdf'),
            },
            content_type='multipart/form-data',
            follow_redirects=True
        )
        self.assertEqual(res.status_code, 200)

        app_rec = JobApplication.query.filter_by(email='kavya@example.com').first()
        self.assertIsNotNone(app_rec)
        self.assertTrue(app_rec.application_code.startswith('AM-APP-'))
        self.assertEqual(app_rec.application_success_email_status.upper(), 'PENDING')
        self.assertEqual(app_rec.resume_cleanup_status, 'NOT_DELETED')
        self.assertTrue(os.path.exists(app_rec.resume_path))

        # Immediate scheduler run (0m elapsed) must NOT dispatch email or delete resume
        with patch('services.email_scheduler_service.send_brevo_email') as mock_brevo:
            sent = process_due_acknowledgment_emails(self.app, delay_minutes=5)
            self.assertEqual(sent, 0)
            mock_brevo.assert_not_called()

        self.assertTrue(os.path.exists(app_rec.resume_path))
        self.assertFalse(app_rec.is_resume_deleted)

    def test_02_resume_remains_downloadable_while_email_pending(self):
        """Resume stays downloadable on admin & candidate portals while email is Pending."""
        app_rec = self._create_application(minutes_ago=2, ack_status='Pending')

        self._login('admin@antimatrix.co.in', 'AdminSecure2026!')
        dl_res = self.client.get(f'/admin/applications/{app_rec.id}/document/resume')
        self.assertEqual(dl_res.status_code, 200)
        self.assertIn(b'%PDF-1.4', dl_res.data)
        dl_res.close()

        # Candidate can also download while pending
        self._login('kavya@example.com', 'KavyaPass123!')
        cand_dl = self.client.get(f'/my-applications/{app_rec.id}/document/resume')
        self.assertEqual(cand_dl.status_code, 200)
        cand_dl.close()

    # -------------------------------------------------------------------------
    # Tests 5 - 8: Deletion ONLY after SENT, untouched on failure & other files
    # -------------------------------------------------------------------------

    def test_03_resume_deleted_only_after_scheduler_email_sent_and_other_files_untouched(self):
        """After 5m delay expires and scheduler sends email -> target resume deleted; other candidate & docs preserved."""
        # Candidate 1: due (>=5 minutes ago) with Aadhaar document
        app1 = self._create_application(
            full_name='Kavya Nair',
            email='kavya@example.com',
            phone='9876543210',
            user=self.cand1,
            minutes_ago=6,
            resume_filename='kavya_due.pdf',
            ack_status='Pending',
            aadhaar_filename='kavya_aadhaar.pdf'
        )
        # Candidate 2: still pending (submitted 1 minute ago)
        app2 = self._create_application(
            full_name='Siddharth Roy',
            email='siddharth@example.com',
            phone='9876543211',
            user=self.cand2,
            minutes_ago=1,
            resume_filename='sid_pending.pdf',
            ack_status='Pending',
            aadhaar_filename='sid_aadhaar.pdf'
        )

        self.assertTrue(os.path.exists(app1.resume_path))
        self.assertTrue(os.path.exists(app1.aadhaar_path))
        self.assertTrue(os.path.exists(app2.resume_path))

        with patch('services.email_scheduler_service.send_brevo_email', return_value=(True, 'Queued', 'msg-123')):
            sent = process_due_acknowledgment_emails(self.app, delay_minutes=5)
            self.assertEqual(sent, 1)

        db.session.expire_all()
        app1_reloaded = db.session.get(JobApplication, app1.id)
        app2_reloaded = db.session.get(JobApplication, app2.id)

        # Target resume deleted & metadata recorded
        self.assertEqual(app1_reloaded.application_success_email_status.upper(), 'SENT')
        self.assertEqual(app1_reloaded.resume_cleanup_status, 'DELETED')
        self.assertIsNotNone(app1_reloaded.resume_deleted_at)
        self.assertEqual(app1_reloaded.resume_cleanup_attempts, 1)
        self.assertIsNone(app1_reloaded.resume_cleanup_error)
        self.assertFalse(os.path.exists(app1_reloaded.resume_path))

        # Unrelated documents & Candidate 2's resume completely untouched
        self.assertTrue(os.path.exists(app1_reloaded.aadhaar_path))
        self.assertTrue(os.path.exists(app2_reloaded.resume_path))
        self.assertTrue(os.path.exists(app2_reloaded.aadhaar_path))
        self.assertEqual(app2_reloaded.resume_cleanup_status, 'NOT_DELETED')

    def test_04_failed_email_delivery_does_not_delete_resume(self):
        """If Brevo API delivery fails (both scheduler & manual), resume MUST remain on disk."""
        app1 = self._create_application(minutes_ago=10, resume_filename='fail_case.pdf', ack_status='Pending')

        with patch('services.email_scheduler_service.send_brevo_email', return_value=(False, 'HTTP 401 IP Blocked', None)):
            sent = process_due_acknowledgment_emails(self.app, delay_minutes=5)
            self.assertEqual(sent, 0)

        app1_db = db.session.get(JobApplication, app1.id)
        self.assertEqual(app1_db.application_success_email_status.upper(), 'FAILED')
        self.assertEqual(app1_db.resume_cleanup_status, 'NOT_DELETED')
        self.assertIsNone(app1_db.resume_deleted_at)
        self.assertTrue(os.path.exists(app1_db.resume_path))

        # Direct call to cleanup helper must also refuse to delete when not SENT
        ok, msg = cleanup_application_resume(app1_db)
        self.assertFalse(ok)
        self.assertIn('blocked', msg.lower())
        self.assertTrue(os.path.exists(app1_db.resume_path))

    def test_05_manual_or_retry_email_send_deletes_resume_on_success(self):
        """Sending/retrying acknowledgment email directly via send_application_successful_email deletes resume."""
        app1 = self._create_application(minutes_ago=10, resume_filename='retry_case.pdf', ack_status='FAILED')

        with patch('services.email_service.send_brevo_email', return_value=(True, 'Sent OK', 'msg-456')):
            ok, _ = send_application_successful_email(app1)
            self.assertTrue(ok)

        app1_db = db.session.get(JobApplication, app1.id)
        self.assertEqual(app1_db.application_success_email_status.upper(), 'SENT')
        self.assertEqual(app1_db.resume_cleanup_status, 'DELETED')
        self.assertIsNotNone(app1_db.resume_deleted_at)
        self.assertFalse(os.path.exists(app1_db.resume_path))

    # -------------------------------------------------------------------------
    # Tests 9 - 11: Application preservation, idempotency, failure logging & retry
    # -------------------------------------------------------------------------

    def test_06_application_data_and_email_logs_preserved_after_deletion(self):
        """Deleting resume preserves all candidate details, Application ID, job details, payments, and email logs."""
        app1 = self._create_application(minutes_ago=6, resume_filename='preserve_data.pdf', ack_status='Pending')
        p1 = Payment(
            application_id=app1.id,
            cashfree_order_id='CF_ORD_PRESERVE_1',
            amount=234.82,
            base_amount=199.00,
            payment_status='paid'
        )
        db.session.add(p1)
        db.session.commit()

        with patch('services.email_scheduler_service.send_brevo_email', return_value=(True, 'Sent OK', 'msg-789')):
            process_due_acknowledgment_emails(self.app, delay_minutes=5)

        reloaded = db.session.get(JobApplication, app1.id)
        self.assertIsNotNone(reloaded)
        self.assertEqual(reloaded.full_name, 'Kavya Nair')
        self.assertEqual(reloaded.email, 'kavya@example.com')
        self.assertEqual(reloaded.phone, '9876543210')
        self.assertEqual(reloaded.college, 'NIT Calicut')
        self.assertEqual(reloaded.duration, '1_month')
        self.assertEqual(reloaded.job_id, self.job.id)
        self.assertEqual(reloaded.status, 'Applied')
        self.assertEqual(reloaded.application_fee, 199)
        self.assertEqual(len(reloaded.payments), 1)
        logs = EmailLog.query.filter_by(reference_id=reloaded.formatted_code, status='SENT').all()
        self.assertEqual(len(logs), 1)

    def test_07_idempotent_cleanup_does_not_fail_or_overwrite_timestamp(self):
        """Duplicate cleanup calls are idempotent and preserve the original deletion timestamp."""
        app1 = self._create_application(minutes_ago=6, resume_filename='idempotent.pdf', ack_status='Pending')

        with patch('services.email_scheduler_service.send_brevo_email', return_value=(True, 'Sent OK', 'msg-idemp')):
            process_due_acknowledgment_emails(self.app, delay_minutes=5)

        db.session.expire_all()
        reloaded = db.session.get(JobApplication, app1.id)
        first_ts = reloaded.resume_deleted_at
        first_attempts = reloaded.resume_cleanup_attempts
        self.assertEqual(reloaded.resume_cleanup_status, 'DELETED')

        # Second invocation must be a safe no-op
        ok, msg = cleanup_application_resume(reloaded)
        self.assertTrue(ok)
        self.assertIn('already completed', msg.lower())
        self.assertEqual(reloaded.resume_deleted_at, first_ts)
        self.assertEqual(reloaded.resume_cleanup_attempts, first_attempts)

    def test_08_cleanup_failure_logged_safely_and_retried_in_background(self):
        """If os.remove fails initially, error is recorded safely and retried automatically in next background run."""
        app1 = self._create_application(minutes_ago=6, resume_filename='retry_cleanup.pdf', ack_status='Pending')

        # First email succeeds, but os.remove raises PermissionError
        with patch('services.email_scheduler_service.send_brevo_email', return_value=(True, 'Sent OK', 'msg-lock')), \
             patch('services.resume_cleanup_service.os.remove', side_effect=PermissionError('File locked by AV')):
            sent = process_due_acknowledgment_emails(self.app, delay_minutes=5)
            self.assertEqual(sent, 1)

        db.session.expire_all()
        failed_app = db.session.get(JobApplication, app1.id)
        # Email status must stay SENT (non-fatal cleanup failure!)
        self.assertEqual(failed_app.application_success_email_status.upper(), 'SENT')
        self.assertEqual(failed_app.resume_cleanup_status, 'FAILED')
        self.assertIn('File locked by AV', failed_app.resume_cleanup_error)
        self.assertIsNone(failed_app.resume_deleted_at)
        self.assertEqual(failed_app.resume_cleanup_attempts, 1)
        self.assertTrue(os.path.exists(failed_app.resume_path))

        # Next background run retries failed cleanup cleanly when lock clears
        retried = retry_failed_resume_cleanups()
        self.assertEqual(retried, 1)

        db.session.expire_all()
        fixed_app = db.session.get(JobApplication, app1.id)
        self.assertEqual(fixed_app.resume_cleanup_status, 'DELETED')
        self.assertIsNone(fixed_app.resume_cleanup_error)
        self.assertIsNotNone(fixed_app.resume_deleted_at)
        self.assertEqual(fixed_app.resume_cleanup_attempts, 2)
        self.assertFalse(os.path.exists(fixed_app.resume_path))

    def test_09_security_blocks_deletion_outside_resumes_folder(self):
        """Cleanup guard strictly refuses to delete paths outside UPLOAD_FOLDER_RESUMES."""
        outside_file = os.path.join(self.temp_upload_dir, 'important_logo.webp')
        with open(outside_file, 'wb') as f:
            f.write(b'WEBP_DATA')

        app1 = JobApplication(
            job_id=self.job.id,
            user_id=self.cand1.id,
            full_name='Path Test',
            email='pathtest@example.com',
            phone='9876543219',
            duration='1_month',
            college='IIT',
            resume_filename='../important_logo.webp',
            resume_path=outside_file,
            application_success_email_status='SENT',
            status='Applied',
            application_status='Applied',
        )
        db.session.add(app1)
        db.session.commit()

        ok, _ = cleanup_application_resume(app1)
        self.assertFalse(ok)
        self.assertTrue(os.path.exists(outside_file))

    # -------------------------------------------------------------------------
    # Tests 12: Admin Dashboard & Detail View Behavior
    # -------------------------------------------------------------------------

    def test_10_admin_ui_displays_deleted_status_and_hides_download_links(self):
        """Admin list and detail views display 'Resume: Automatically Deleted' & 'Acknowledgment Email Sent' without download links."""
        app1 = self._create_application(minutes_ago=6, resume_filename='ui_deleted.pdf', ack_status='Pending')

        with patch('services.email_scheduler_service.send_brevo_email', return_value=(True, 'Sent OK', 'msg-ui')):
            process_due_acknowledgment_emails(self.app, delay_minutes=5)

        self._login('admin@antimatrix.co.in', 'AdminSecure2026!')

        # 1. Admin Candidate Applications table
        list_res = self.client.get('/admin/applications')
        self.assertEqual(list_res.status_code, 200)
        list_html = list_res.data.decode('utf-8')
        self.assertIn('Application Acknowledgment Sent', list_html)
        self.assertIn('Resume: Automatically Deleted', list_html)
        self.assertNotIn(f'/admin/applications/{app1.id}/document/resume', list_html)

        # 2. Admin Application Detail view
        detail_res = self.client.get(f'/admin/applications/{app1.id}')
        self.assertEqual(detail_res.status_code, 200)
        detail_html = detail_res.data.decode('utf-8')
        self.assertIn('Acknowledgment Email Sent', detail_html)
        self.assertIn('Resume: Automatically Deleted', detail_html)
        self.assertNotIn('Download Resume', detail_html)
        self.assertNotIn('View Resume', detail_html)
        self.assertNotIn(f'/admin/applications/{app1.id}/document/resume', detail_html)

        # 3. Direct admin download attempt redirects cleanly with flash notice
        dl_res = self.client.get(f'/admin/applications/{app1.id}/document/resume', follow_redirects=True)
        self.assertEqual(dl_res.status_code, 200)
        self.assertIn(b'automatically deleted', dl_res.data.lower())

        # 4. Candidate detail view hides dead resume download link cleanly
        self._login('kavya@example.com', 'KavyaPass123!')
        cand_detail = self.client.get(f'/my-applications/{app1.id}')
        self.assertEqual(cand_detail.status_code, 200)
        cand_html = cand_detail.data.decode('utf-8')
        self.assertIn('Automatically Deleted', cand_html)
        self.assertNotIn(f'/my-applications/{app1.id}/document/resume', cand_html)


if __name__ == '__main__':
    unittest.main()
