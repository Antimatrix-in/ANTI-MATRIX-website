import re
import unittest
from datetime import datetime, timezone, timedelta

from app import create_app
from models import db, User, JobPosting, JobApplication, Payment, EmailLog


class CandidateApplicationsTableCleanupTestCase(unittest.TestCase):
    """
    Test suite for Candidate Applications Table cleanup:
    Verifies removal of Fee, Payment, and Recruitment Stage columns,
    removal of Payment and Stage filters, preservation of 7 core columns,
    search & filters functionality, acknowledgment email countdown & status,
    and preservation of backend database records.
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
            name='Vikramaditya Rao',
            email='vikram@example.com',
            role='member',
            is_active=True
        )
        self.candidate.set_password('CandidatePass2026!')
        db.session.add(self.candidate)

        # Create 2 Job Postings
        self.job_ai = JobPosting(
            title='Autonomous Systems Engineer',
            job_code='JB1001',
            department='Autonomous Systems',
            location='Bengaluru / Hybrid',
            employment_type='Internship',
            duration='1_month',
            short_description='Autonomous agent development.',
            description='Design and optimize deep reasoning agents.',
            is_active=True
        )
        self.job_web = JobPosting(
            title='Full Stack Core Engineer',
            job_code='JB1002',
            department='Web Platform',
            location='Remote',
            employment_type='Internship',
            duration='3_months',
            short_description='Core web architecture.',
            description='Build high performance web systems.',
            is_active=True
        )
        db.session.add_all([self.job_ai, self.job_web])
        db.session.commit()

        # Create 3 Applications with varied fees, payments, and stages
        now = datetime.now(timezone.utc)

        # App 1: 1 Month, Fee 199, Paid, Applied, Scheduled email
        self.app1 = JobApplication(
            job_id=self.job_ai.id,
            user_id=self.candidate.id,
            full_name='Vikramaditya Rao',
            email='vikram@example.com',
            phone='9876543210',
            duration='1_month',
            college='IIT Delhi',
            application_fee=199,
            payment_status='paid',
            status='Applied',
            application_status='Applied',
            application_success_email_status='PENDING',
            created_at=now - timedelta(seconds=15),
            resume_filename='vikram_resume.pdf',
            resume_path='/uploads/resumes/vikram_resume.pdf'
        )
        db.session.add(self.app1)
        db.session.commit()
        self.app1.application_code = JobApplication.generate_unique_application_code(self.app1.id)

        # App 2: 3 Months, Fee 399, Pending, Under Review, Sent email
        self.app2 = JobApplication(
            job_id=self.job_web.id,
            user_id=self.candidate.id,
            full_name='Ananya Iyer',
            email='ananya@example.com',
            phone='9876543211',
            duration='3_months',
            college='BITS Pilani',
            application_fee=399,
            payment_status='pending',
            status='Under Review',
            application_status='Under Review',
            application_success_email_status='SENT',
            application_success_email_sent_at=now - timedelta(hours=2),
            created_at=now - timedelta(hours=2),
            resume_filename='ananya_resume.pdf',
            resume_path='/uploads/resumes/ananya_resume.pdf'
        )
        db.session.add(self.app2)
        db.session.commit()
        self.app2.application_code = JobApplication.generate_unique_application_code(self.app2.id)

        # App 3: 1 Month, Fee 199, Failed, Rejected, Failed email with retry
        self.app3 = JobApplication(
            job_id=self.job_ai.id,
            user_id=self.candidate.id,
            full_name='Rohan Mehta',
            email='rohan@example.com',
            phone='9876543212',
            duration='1_month',
            college='NIT Trichy',
            application_fee=199,
            payment_status='failed',
            status='Rejected',
            application_status='Rejected',
            application_success_email_status='FAILED',
            created_at=now - timedelta(hours=1),
            resume_filename='rohan_resume.pdf',
            resume_path='/uploads/resumes/rohan_resume.pdf'
        )
        db.session.add(self.app3)
        db.session.commit()
        self.app3.application_code = JobApplication.generate_unique_application_code(self.app3.id)
        db.session.commit()

        # Add payment record for App 1
        p1 = Payment(
            application_id=self.app1.id,
            cashfree_order_id='ORDER_AM_TEST_101',
            amount=234.82,
            base_amount=199.00,
            payment_status='paid',
            cf_payment_id='PAY_TEST_201'
        )
        db.session.add(p1)
        db.session.commit()

    def tearDown(self):
        db.session.remove()
        self.app_context.pop()

    def login_admin(self):
        return self.client.post(
            '/login',
            data={'email': 'admin@antimatrix.co.in', 'password': 'AdminSecure2026!'},
            follow_redirects=True
        )

    # -------------------------------------------------------------------------
    # 1. Column Removal & Layout Verifications
    # -------------------------------------------------------------------------

    def test_01_fee_column_and_values_completely_absent(self):
        """Verify that 'Fee' header, ₹199, ₹399, and fee values do not appear in the table."""
        self.login_admin()
        res = self.client.get('/admin/applications')
        self.assertEqual(res.status_code, 200)
        html = res.data.decode('utf-8')

        # Extract table
        table_match = re.search(r'<table class="admin-table">(.*?)</table>', html, re.DOTALL)
        self.assertIsNotNone(table_match)
        table_html = table_match.group(1)

        # Check thead
        thead_match = re.search(r'<thead>(.*?)</thead>', table_html, re.DOTALL)
        self.assertIsNotNone(thead_match)
        thead_html = thead_match.group(1)

        self.assertNotIn('<th>Fee</th>', thead_html)
        self.assertNotIn('<th>FEE</th>', thead_html)

        # Check tbody for fee amounts
        tbody_match = re.search(r'<tbody>(.*?)</tbody>', table_html, re.DOTALL)
        self.assertIsNotNone(tbody_match)
        tbody_html = tbody_match.group(1)

        self.assertNotIn('₹199', tbody_html)
        self.assertNotIn('₹399', tbody_html)
        self.assertNotIn('199.00', tbody_html)
        self.assertNotIn('399.00', tbody_html)

    def test_02_payment_column_and_badges_completely_absent(self):
        """Verify that 'Payment' header and payment status badges do not appear in the table."""
        self.login_admin()
        res = self.client.get('/admin/applications')
        self.assertEqual(res.status_code, 200)
        html = res.data.decode('utf-8')

        table_match = re.search(r'<table class="admin-table">(.*?)</table>', html, re.DOTALL)
        self.assertIsNotNone(table_match)
        table_html = table_match.group(1)

        thead_match = re.search(r'<thead>(.*?)</thead>', table_html, re.DOTALL)
        self.assertIsNotNone(thead_match)
        thead_html = thead_match.group(1)

        self.assertNotIn('<th>Payment</th>', thead_html)
        self.assertNotIn('<th>PAYMENT</th>', thead_html)

    def test_03_recruitment_stage_column_and_dropdowns_completely_absent(self):
        """Verify that 'Recruitment Stage' header and stage dropdown selectors are absent from the table."""
        self.login_admin()
        res = self.client.get('/admin/applications')
        self.assertEqual(res.status_code, 200)
        html = res.data.decode('utf-8')

        table_match = re.search(r'<table class="admin-table">(.*?)</table>', html, re.DOTALL)
        self.assertIsNotNone(table_match)
        table_html = table_match.group(1)

        thead_match = re.search(r'<thead>(.*?)</thead>', table_html, re.DOTALL)
        self.assertIsNotNone(thead_match)
        thead_html = thead_match.group(1)

        self.assertNotIn('<th>Recruitment Stage</th>', thead_html)
        self.assertNotIn('<th>Stage</th>', thead_html)

        # Ensure no stage update form or select inside the table
        self.assertNotIn('name="stage"', table_html)
        self.assertNotIn('update_application_stage', table_html)

    def test_04_exact_seven_columns_present_in_header_and_rows(self):
        """Verify that exactly the 7 requested columns appear in order."""
        self.login_admin()
        res = self.client.get('/admin/applications')
        self.assertEqual(res.status_code, 200)
        html = res.data.decode('utf-8')

        table_match = re.search(r'<table class="admin-table">(.*?)</table>', html, re.DOTALL)
        self.assertIsNotNone(table_match)
        table_html = table_match.group(1)

        # Extract th elements
        th_matches = re.findall(r'<th[^>]*>(.*?)</th>', table_html, re.DOTALL)
        clean_headers = [re.sub(r'<[^>]+>', '', th).strip() for th in th_matches]
        expected_headers = [
            'Application ID',
            'Candidate Name',
            'Position',
            'Duration',
            'Acknowledgment Email',
            'Applied Date',
            'Actions'
        ]
        self.assertEqual(clean_headers, expected_headers)

        # Verify each row in tbody has exactly 7 <td> cells
        tbody_match = re.search(r'<tbody>(.*?)</tbody>', table_html, re.DOTALL)
        self.assertIsNotNone(tbody_match)
        tbody_html = tbody_match.group(1)

        row_matches = re.findall(r'<tr>(.*?)</tr>', tbody_html, re.DOTALL)
        self.assertEqual(len(row_matches), 3)

        for row_html in row_matches:
            td_matches = re.findall(r'<td[^>]*>', row_html)
            self.assertEqual(len(td_matches), 7)

    # -------------------------------------------------------------------------
    # 2. Filter Bar Verifications
    # -------------------------------------------------------------------------

    def test_05_all_payments_filter_and_stages_filter_absent(self):
        """Verify that 'All Payments' and 'All Stages' dropdowns are removed from the filter bar."""
        self.login_admin()
        res = self.client.get('/admin/applications')
        self.assertEqual(res.status_code, 200)
        html = res.data.decode('utf-8')

        # 'All Payments' select must not exist
        self.assertNotIn('name="payment_status"', html)
        self.assertNotIn('All Payments', html)

        # 'All Stages' select must not exist
        self.assertNotIn('name="status"', html)
        self.assertNotIn('All Stages', html)

        # Retained controls must exist
        self.assertIn('name="q"', html)
        self.assertIn('name="job_id"', html)
        self.assertIn('All Job Positions', html)
        self.assertIn('name="duration"', html)
        self.assertIn('All Durations', html)

    def test_06_candidate_search_works(self):
        """Verify candidate search by name, email, and Application ID."""
        self.login_admin()

        # Search by candidate name
        res_name = self.client.get('/admin/applications?q=Vikramaditya')
        self.assertEqual(res_name.status_code, 200)
        self.assertIn(b'Vikramaditya Rao', res_name.data)
        self.assertNotIn(b'Ananya Iyer', res_name.data)
        self.assertNotIn(b'Rohan Mehta', res_name.data)

        # Search by application code
        app_code = self.app2.application_code
        res_code = self.client.get(f'/admin/applications?q={app_code}')
        self.assertEqual(res_code.status_code, 200)
        self.assertIn(b'Ananya Iyer', res_code.data)
        self.assertNotIn(b'Vikramaditya Rao', res_code.data)

    def test_07_job_position_filter_works(self):
        """Verify filtering applications by Job Position."""
        self.login_admin()
        res = self.client.get(f'/admin/applications?job_id={self.job_web.id}')
        self.assertEqual(res.status_code, 200)
        self.assertIn(b'Ananya Iyer', res.data)
        self.assertNotIn(b'Vikramaditya Rao', res.data)
        self.assertNotIn(b'Rohan Mehta', res.data)

    def test_08_duration_filter_works(self):
        """Verify filtering applications by Duration."""
        self.login_admin()
        res = self.client.get('/admin/applications?duration=3_months')
        self.assertEqual(res.status_code, 200)
        self.assertIn(b'Ananya Iyer', res.data)
        self.assertNotIn(b'Vikramaditya Rao', res.data)
        self.assertNotIn(b'Rohan Mehta', res.data)

    # -------------------------------------------------------------------------
    # 3. Candidate Actions & Acknowledgment Email Status Verifications
    # -------------------------------------------------------------------------

    def test_09_view_candidate_action_links_to_detail_view(self):
        """Verify that View action links to /admin/applications/<app_id>."""
        self.login_admin()
        res = self.client.get('/admin/applications')
        self.assertEqual(res.status_code, 200)
        html = res.data.decode('utf-8')

        self.assertIn(f'/admin/applications/{self.app1.id}', html)

        # Test clicking View opens detail view
        detail_res = self.client.get(f'/admin/applications/{self.app1.id}')
        self.assertEqual(detail_res.status_code, 200)
        self.assertIn(b'Vikramaditya Rao', detail_res.data)
        self.assertIn(self.app1.application_code.encode('utf-8'), detail_res.data)

    def test_10_acknowledgment_email_countdown_and_status_display(self):
        """Verify Acknowledgment Email status column displays Scheduled with countdown, Sent, and Failed with Retry."""
        self.login_admin()
        res = self.client.get('/admin/applications')
        self.assertEqual(res.status_code, 200)
        html = res.data.decode('utf-8')

        # App 1: Scheduled with live countdown badge
        self.assertIn('ack-countdown-badge', html)
        self.assertIn('Scheduled —', html)

        # App 2: Sent badge
        self.assertIn('Application Acknowledgment Sent', html)

        # App 3: Failed badge with Retry button
        self.assertIn('Failed', html)
        self.assertIn('Retry', html)
        self.assertIn(f'/admin/applications/{self.app3.id}/retry-notification', html)

    # -------------------------------------------------------------------------
    # 4. Database Safety & Module Integrity Verifications
    # -------------------------------------------------------------------------

    def test_11_database_records_and_fields_fully_preserved(self):
        """Verify that database records, recruitment stages, payment statuses, and fees are NOT modified or deleted."""
        # Query fresh from DB
        a1 = db.session.get(JobApplication, self.app1.id)
        a2 = db.session.get(JobApplication, self.app2.id)
        a3 = db.session.get(JobApplication, self.app3.id)

        # Recruitment stages preserved in DB
        self.assertEqual(a1.status, 'Applied')
        self.assertEqual(a2.status, 'Under Review')
        self.assertEqual(a3.status, 'Rejected')

        # Payment statuses preserved in DB
        self.assertEqual(a1.payment_status, 'paid')
        self.assertEqual(a2.payment_status, 'pending')
        self.assertEqual(a3.payment_status, 'failed')

        # Application fees preserved in DB
        self.assertEqual(a1.application_fee, 199)
        self.assertEqual(a2.application_fee, 399)
        self.assertEqual(a3.application_fee, 199)

        # Payments table records preserved
        payments = Payment.query.all()
        self.assertEqual(len(payments), 1)
        self.assertEqual(payments[0].amount, 234.82)
        self.assertEqual(payments[0].payment_status, 'paid')

    def test_12_other_admin_modules_remain_accessible(self):
        """Verify that other admin modules (Overview, Jobs, Templates, Money Management) remain unaffected."""
        self.login_admin()

        # Dashboard / Overview
        dash_res = self.client.get('/admin/dashboard')
        self.assertEqual(dash_res.status_code, 200)

        # Job Postings
        jobs_res = self.client.get('/admin/jobs')
        self.assertEqual(jobs_res.status_code, 200)

        # Templates
        templates_res = self.client.get('/admin/templates')
        self.assertEqual(templates_res.status_code, 200)

        # Money Management
        money_res = self.client.get('/admin/money-management')
        self.assertEqual(money_res.status_code, 200)


if __name__ == '__main__':
    unittest.main()
