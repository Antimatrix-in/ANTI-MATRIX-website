import re
import unittest
from datetime import datetime, timezone, timedelta

from app import create_app
from models import db, User, JobPosting, JobApplication, Payment, EmailLog


class CandidateRecruitmentStatusVisibilityRemovalTestCase(unittest.TestCase):
    """
    Test suite verifying removal of candidate-facing recruitment status visibility:
    1. Removal of 'Recruitment Pipeline Status' section, progress indicators,
       and stage messages from /my-applications/<app_id>.
    2. Removal of stage badges and 'Current Stage' labels from /my-applications.
    3. Retention of Application ID, Job Title, Job Code, Department, Application Date,
       Duration, Personal Information, and Uploaded Documents.
    4. Resume/CV download functionality remains operational.
    5. Admin recruitment management and internal database stages remain fully preserved.
    """

    def setUp(self):
        self.app = create_app('testing')
        self.app.config['TESTING'] = True
        self.app.config['WTF_CSRF_ENABLED'] = False
        self.client = self.app.test_client()

        self.app_context = self.app.app_context()
        self.app_context.push()

        db.create_all()
        EmailLog.query.delete()
        Payment.query.delete()
        JobApplication.query.delete()
        JobPosting.query.delete()
        User.query.delete()
        db.session.commit()

        # Create Admin User
        self.admin = User(
            name='Anti-Matrix Admin',
            email='admin@antimatrix.co.in',
            role='admin',
            is_active=True
        )
        self.admin.set_password('AdminSecure2026!')
        db.session.add(self.admin)

        # Create Candidate User
        self.candidate = User(
            name='Priya Sundaram',
            email='priya@example.com',
            role='member',
            is_active=True
        )
        self.candidate.set_password('CandidatePass2026!')
        db.session.add(self.candidate)

        # Create Candidate User 2 (Bob)
        self.candidate_bob = User(
            name='Bob Verma',
            email='bob@example.com',
            role='member',
            is_active=True
        )
        self.candidate_bob.set_password('BobPass2026!')
        db.session.add(self.candidate_bob)

        # Create Job Opening
        self.job = JobPosting(
            title='Autonomous Systems Engineer',
            job_code='JB2001',
            department='Autonomous Systems',
            location='Bengaluru / Hybrid',
            employment_type='Internship',
            duration='1_month',
            short_description='Autonomous agent development.',
            description='Design and optimize deep reasoning agents.',
            is_active=True
        )
        db.session.add(self.job)
        db.session.commit()

        # Create Application for Priya (Initially Applied)
        now = datetime.now(timezone.utc)
        self.app1 = JobApplication(
            job_id=self.job.id,
            user_id=self.candidate.id,
            full_name='Priya Sundaram',
            email='priya@example.com',
            phone='9876543210',
            duration='1_month',
            college='IIT Madras',
            application_fee=199,
            payment_status='paid',
            status='Applied',
            application_status='Applied',
            application_success_email_status='PENDING',
            created_at=now,
            resume_filename='priya_resume.pdf',
            resume_path='/uploads/resumes/priya_resume.pdf'
        )
        db.session.add(self.app1)
        db.session.commit()
        self.app1.application_code = JobApplication.generate_unique_application_code(self.app1.id)
        db.session.commit()

    def tearDown(self):
        db.session.remove()
        self.app_context.pop()

    def login_candidate(self, email='priya@example.com', password='CandidatePass2026!'):
        return self.client.post('/login', data={'email': email, 'password': password}, follow_redirects=True)

    def login_admin(self):
        return self.client.post('/login', data={'email': 'admin@antimatrix.co.in', 'password': 'AdminSecure2026!'}, follow_redirects=True)

    def logout(self):
        return self.client.get('/logout', follow_redirects=True)

    # -------------------------------------------------------------------------
    # 1. Candidate Application Details Page (/my-applications/<id>)
    # -------------------------------------------------------------------------

    def test_01_recruitment_pipeline_status_section_completely_removed(self):
        """Verify that the Recruitment Pipeline Status section is completely removed from /my-applications/<id>."""
        self.login_candidate()
        res = self.client.get(f'/my-applications/{self.app1.id}')
        self.assertEqual(res.status_code, 200)
        html = res.data.decode('utf-8')

        # Heading must be absent
        self.assertNotIn('Recruitment Pipeline Status', html)

        # Pipeline stage labels and evaluation messages must be absent
        self.assertNotIn('Pending Evaluation', html)
        self.assertNotIn('Awaiting Decision', html)
        self.assertNotIn('In Evaluation', html)
        self.assertNotIn('Evaluation Completed', html)
        self.assertNotIn('Application Concluded', html)
        self.assertNotIn('Offer Process', html)

        # Stage badge must be absent from header
        self.assertNotIn('badge-status', html)

    def test_02_candidate_details_page_retains_all_required_information(self):
        """Verify that Application ID, Job details, Personal Info, Documents, and navigation remain accessible."""
        self.login_candidate()
        res = self.client.get(f'/my-applications/{self.app1.id}')
        self.assertEqual(res.status_code, 200)
        html = res.data.decode('utf-8')

        # Application ID
        self.assertIn(self.app1.application_code, html)

        # Job Details
        self.assertIn('Autonomous Systems Engineer', html)
        self.assertIn('JB2001', html)
        self.assertIn('Autonomous Systems', html)
        self.assertIn('1 Month', html)
        self.assertIn('Applied on', html)

        # Personal Information
        self.assertIn('Personal Information', html)
        self.assertIn('Priya Sundaram', html)
        self.assertIn('priya@example.com', html)
        self.assertIn('9876543210', html)
        self.assertIn('IIT Madras', html)

        # Uploaded Documents & Resume download
        self.assertIn('Uploaded Documents', html)
        self.assertIn('Resume / CV', html)
        self.assertIn(f'/my-applications/{self.app1.id}/document/resume', html)

        # Back to My Applications navigation
        self.assertIn('Back to My Applications', html)
        self.assertIn('/my-applications', html)

    # -------------------------------------------------------------------------
    # 2. Main My Applications Page (/my-applications)
    # -------------------------------------------------------------------------

    def test_03_my_applications_listing_removes_recruitment_stage_indicators(self):
        """Verify that stage badges and 'Current Stage' are removed from /my-applications cards."""
        self.login_candidate()
        res = self.client.get('/my-applications')
        self.assertEqual(res.status_code, 200)
        html = res.data.decode('utf-8')

        # Recruitment stage text must not appear
        self.assertNotIn('Current Stage', html)
        self.assertNotIn('Under Review', html)
        self.assertNotIn('Shortlisted', html)

        # Core application card data must remain
        self.assertIn(self.app1.application_code, html)
        self.assertIn('Autonomous Systems Engineer', html)
        self.assertIn('1 Month', html)
        self.assertIn('View Dossier', html)
        self.assertIn(f'/my-applications/{self.app1.id}', html)

    # -------------------------------------------------------------------------
    # 3. Stage Transitions Do NOT Leak to Candidate
    # -------------------------------------------------------------------------

    def test_04_admin_stage_changes_to_under_review_not_visible_to_candidate(self):
        """Admin changes stage to 'Under Review' -> Candidate portal remains private."""
        self.login_admin()
        res_admin = self.client.post(f'/admin/applications/{self.app1.id}/stage', data={'stage': 'Under Review'}, follow_redirects=True)
        self.assertEqual(res_admin.status_code, 200)

        # Database is updated internally
        app_db = db.session.get(JobApplication, self.app1.id)
        db.session.refresh(app_db)
        self.assertEqual(app_db.stage, 'Under Review')

        # Candidate checks /my-applications/<id> -> Stage is NOT visible
        self.logout()
        self.login_candidate()
        res_detail = self.client.get(f'/my-applications/{self.app1.id}')
        self.assertEqual(res_detail.status_code, 200)
        html_detail = res_detail.data.decode('utf-8')
        self.assertNotIn('Under Review', html_detail)
        self.assertNotIn('In Evaluation', html_detail)
        self.assertNotIn('Recruitment Pipeline Status', html_detail)

        # Candidate checks /my-applications -> Stage is NOT visible
        res_list = self.client.get('/my-applications')
        self.assertEqual(res_list.status_code, 200)
        html_list = res_list.data.decode('utf-8')
        self.assertNotIn('Under Review', html_list)
        self.assertNotIn('Current Stage', html_list)

    def test_05_admin_stage_changes_to_shortlisted_not_visible_to_candidate(self):
        """Admin changes stage to 'Shortlisted' -> Candidate portal remains private."""
        self.login_admin()
        self.client.post(f'/admin/applications/{self.app1.id}/stage', data={'stage': 'Shortlisted'}, follow_redirects=True)

        app_db = db.session.get(JobApplication, self.app1.id)
        db.session.refresh(app_db)
        self.assertEqual(app_db.stage, 'Shortlisted')

        self.logout()
        self.login_candidate()
        res_detail = self.client.get(f'/my-applications/{self.app1.id}')
        html_detail = res_detail.data.decode('utf-8')
        self.assertNotIn('Shortlisted', html_detail)
        self.assertNotIn('Offer Process', html_detail)

        res_list = self.client.get('/my-applications')
        html_list = res_list.data.decode('utf-8')
        self.assertNotIn('Shortlisted', html_list)
        self.assertNotIn('Current Stage', html_list)

    def test_06_admin_stage_changes_to_rejected_not_visible_to_candidate(self):
        """Admin changes stage to 'Rejected' -> Candidate portal remains private."""
        self.login_admin()
        self.client.post(f'/admin/applications/{self.app1.id}/stage', data={'stage': 'Rejected'}, follow_redirects=True)

        app_db = db.session.get(JobApplication, self.app1.id)
        db.session.refresh(app_db)
        self.assertEqual(app_db.stage, 'Rejected')

        self.logout()
        self.login_candidate()
        res_detail = self.client.get(f'/my-applications/{self.app1.id}')
        html_detail = res_detail.data.decode('utf-8')
        self.assertNotIn('Rejected', html_detail)
        self.assertNotIn('Not Selected', html_detail)

        res_list = self.client.get('/my-applications')
        html_list = res_list.data.decode('utf-8')
        self.assertNotIn('Rejected', html_list)
        self.assertNotIn('Not Selected', html_list)

    # -------------------------------------------------------------------------
    # 4. Security & Administration Integrity
    # -------------------------------------------------------------------------

    def test_07_candidate_cannot_view_another_candidates_application(self):
        """Security: Bob cannot view Priya's application details."""
        self.login_candidate(email='bob@example.com', password='BobPass2026!')
        res = self.client.get(f'/my-applications/{self.app1.id}')
        self.assertEqual(res.status_code, 404)

    def test_08_admin_can_view_candidate_detail_and_internal_stage(self):
        """Admin portal at /admin/applications/<id> retains full access to internal recruitment stage and candidate dossier."""
        self.login_admin()
        res = self.client.get(f'/admin/applications/{self.app1.id}')
        self.assertEqual(res.status_code, 200)
        html = res.data.decode('utf-8')

        # Admin detail view retains candidate details
        self.assertIn('Priya Sundaram', html)
        self.assertIn(self.app1.application_code, html)
        self.assertIn('Recruitment Stage', html)

    def test_09_database_records_and_stages_fully_preserved(self):
        """Verify database records and stage values are NOT deleted or cleared."""
        app_db = db.session.get(JobApplication, self.app1.id)
        self.assertIsNotNone(app_db)
        self.assertEqual(app_db.status, 'Applied')
        self.assertEqual(app_db.user_id, self.candidate.id)
        self.assertEqual(app_db.payment_status, 'paid')
        self.assertEqual(app_db.application_fee, 199)


if __name__ == '__main__':
    unittest.main()
