import os
import io
import unittest
from app import create_app
from models import db, User, JobPosting, JobApplication, Payment


class CandidatePipelineAndPaymentUITestCase(unittest.TestCase):
    def setUp(self):
        self.app = create_app('testing')
        self.app.config['TESTING'] = True
        self.app.config['WTF_CSRF_ENABLED'] = False
        self.client = self.app.test_client()

        self.app_context = self.app.app_context()
        self.app_context.push()

        db.create_all()
        Payment.query.delete()
        JobApplication.query.delete()
        JobPosting.query.delete()
        User.query.delete()
        db.session.commit()

        # Create Admin
        self.admin = User(name='Admin User', email='admin@antimatrix.ai', role='admin', is_active=True)
        self.admin.set_password('Admin@2026!')
        db.session.add(self.admin)

        # Create Candidate Alice
        self.user_alice = User(name='Alice Sharma', email='alice@antimatrix.org', role='member', is_active=True)
        self.user_alice.set_password('AlicePass123!')
        db.session.add(self.user_alice)

        # Create Candidate Bob
        self.user_bob = User(name='Bob Verma', email='bob@antimatrix.org', role='member', is_active=True)
        self.user_bob.set_password('BobPass123!')
        db.session.add(self.user_bob)

        # Create Internship Job
        self.job = JobPosting(
            title='AI Research Intern',
            department='Machine Learning',
            location='Remote',
            employment_type='Internship',
            duration='1_month',
            short_description='Research next-gen ML models.',
            description='Deep learning research position.',
            is_active=True
        )
        db.session.add(self.job)
        db.session.commit()

        # Create Alice's Application
        self.alice_app = JobApplication(
            job_id=self.job.id,
            user_id=self.user_alice.id,
            full_name='Alice Sharma',
            email='alice@antimatrix.org',
            phone='9876543210',
            duration='1_month',
            college='IIT Madras',
            application_fee=199,
            payment_status='pending',
            application_status='APPLIED',
            status='APPLIED',
            resume_filename='alice_resume.pdf',
            resume_path='/uploads/resumes/alice_resume.pdf'
        )
        db.session.add(self.alice_app)
        db.session.commit()
        self.alice_app.application_code = JobApplication.generate_unique_application_code(app_id=self.alice_app.id)
        db.session.commit()

    def tearDown(self):
        db.session.remove()
        self.app_context.pop()

    def login(self, email, password):
        return self.client.post('/login', data={'email': email, 'password': password}, follow_redirects=True)

    def logout(self):
        return self.client.get('/logout', follow_redirects=True)

    def test_my_applications_removes_payment_pending_and_complete_payment(self):
        """Candidate 'My Applications' page must NOT show 'Payment Pending', 'Complete Payment', or recruitment stage."""
        self.login('alice@antimatrix.org', 'AlicePass123!')
        res = self.client.get('/my-applications')
        self.assertEqual(res.status_code, 200)

        # Payment Pending must not appear
        self.assertNotIn(b'Payment Pending', res.data)
        # Complete Payment button must not appear
        self.assertNotIn(b'Complete Payment', res.data)
        # Recruitment stage must not appear
        self.assertNotIn(b'Current Stage', res.data)
        # Useful metadata must remain
        self.assertIn(b'AI Research Intern', res.data)
        self.assertIn(b'1 Month', res.data)
        self.assertIn(b'View Dossier', res.data)

    def test_application_detail_removes_payment_ui(self):
        """Candidate application detail page must NOT show 'Payment Pending' or 'Complete Payment'."""
        self.login('alice@antimatrix.org', 'AlicePass123!')
        res = self.client.get(f'/my-applications/{self.alice_app.id}')
        self.assertEqual(res.status_code, 200)

        self.assertNotIn(b'Payment Pending', res.data)
        self.assertNotIn(b'Complete Payment', res.data)

    def test_candidate_pages_remove_recruitment_pipeline_status(self):
        """Candidate details page must NOT show Recruitment Pipeline Status, stages, or progress indicators."""
        self.login('alice@antimatrix.org', 'AlicePass123!')
        res = self.client.get(f'/my-applications/{self.alice_app.id}')
        self.assertEqual(res.status_code, 200)

        html = res.data.decode('utf-8')
        # Recruitment pipeline status section and messages must be absent
        self.assertNotIn('Recruitment Pipeline Status', html)
        self.assertNotIn('Pending Evaluation', html)
        self.assertNotIn('Awaiting Decision', html)
        self.assertNotIn('Current Stage', html)

        # Core details must remain
        self.assertIn('Alice Sharma', html)
        self.assertIn('alice@antimatrix.org', html)
        self.assertIn('9876543210', html)
        self.assertIn('IIT Madras', html)
        self.assertIn('AI Research Intern', html)
        self.assertIn('Resume / CV', html)
        self.assertIn('Download', html)

    def test_admin_updates_to_under_review_not_exposed_to_candidate(self):
        """Admin marks application Under Review -> internal DB updates, but candidate portal does NOT expose stage."""
        # Admin updates stage
        self.login('admin@antimatrix.ai', 'Admin@2026!')
        res_admin = self.client.post(f'/admin/applications/{self.alice_app.id}/stage', data={'stage': 'Under Review'}, follow_redirects=True)
        self.assertEqual(res_admin.status_code, 200)

        # Verify database
        app_db = db.session.get(JobApplication, self.alice_app.id)
        db.session.refresh(app_db)
        self.assertEqual(app_db.stage, 'Under Review')

        # Alice refreshes application details -> stage not exposed
        self.logout()
        self.login('alice@antimatrix.org', 'AlicePass123!')
        res_alice = self.client.get(f'/my-applications/{self.alice_app.id}')
        self.assertEqual(res_alice.status_code, 200)

        html = res_alice.data.decode('utf-8')
        self.assertNotIn('In Evaluation', html)
        self.assertNotIn('Under Review', html)
        self.assertNotIn('Current Stage', html)

    def test_admin_updates_to_shortlisted_not_exposed_to_candidate(self):
        """Admin marks application Shortlisted -> internal DB updates, but candidate portal does NOT expose stage."""
        # Admin updates stage via status endpoint
        self.login('admin@antimatrix.ai', 'Admin@2026!')
        res_admin = self.client.post(f'/admin/applications/{self.alice_app.id}/stage', data={'stage': 'Shortlisted'}, follow_redirects=True)
        self.assertEqual(res_admin.status_code, 200)

        # Verify database
        app_db = db.session.get(JobApplication, self.alice_app.id)
        db.session.refresh(app_db)
        self.assertEqual(app_db.stage, 'Shortlisted')

        # Alice refreshes page -> stage not exposed
        self.logout()
        self.login('alice@antimatrix.org', 'AlicePass123!')
        res_alice = self.client.get(f'/my-applications/{self.alice_app.id}')
        self.assertEqual(res_alice.status_code, 200)

        html = res_alice.data.decode('utf-8')
        self.assertNotIn('Shortlisted', html)
        self.assertNotIn('Offer Process', html)
        self.assertNotIn('Evaluation Completed', html)

    def test_admin_updates_to_rejected_not_exposed_to_candidate(self):
        """Admin marks application Rejected -> internal DB updates, but candidate portal does NOT expose stage."""
        self.login('admin@antimatrix.ai', 'Admin@2026!')
        self.client.post(f'/admin/applications/{self.alice_app.id}/stage', data={'stage': 'Rejected'}, follow_redirects=True)

        app_db = db.session.get(JobApplication, self.alice_app.id)
        db.session.refresh(app_db)
        self.assertEqual(app_db.stage, 'Rejected')

        self.logout()
        self.login('alice@antimatrix.org', 'AlicePass123!')
        res_alice = self.client.get(f'/my-applications/{self.alice_app.id}')
        self.assertEqual(res_alice.status_code, 200)

        html = res_alice.data.decode('utf-8')
        self.assertNotIn('Not Selected', html)
        self.assertNotIn('Application Concluded', html)
        self.assertNotIn('Rejected', html)

    def test_candidate_cannot_view_another_candidates_application(self):
        """Security: Bob cannot view Alice's application details."""
        self.login('bob@antimatrix.org', 'BobPass123!')
        res = self.client.get(f'/my-applications/{self.alice_app.id}')
        self.assertEqual(res.status_code, 404)


if __name__ == '__main__':
    unittest.main()
