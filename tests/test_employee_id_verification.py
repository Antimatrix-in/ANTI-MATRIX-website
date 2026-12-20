import os
import shutil
import tempfile
import unittest

os.environ.setdefault('FLASK_CONFIG', 'testing')

from app import create_app
from models import db


class EmployeeIdVerificationTestCase(unittest.TestCase):
    """
    Verification suite for permanent public Employee ID QR verification routes:
    - /rohit-AM2008        (ROHIT R, AM2008)
    - /praveen-AM0907      (PRAVEEN R, AM0907)
    - /bharath-babu-AM0503 (BHARATH BABU N, AM0503)
    - /sathish-kumar-AM1405 (SATHISH KUMAR D, AM1405)
    """

    def setUp(self):
        self.app = create_app('testing')
        self.app.config['TESTING'] = True
        self.app.config['WTF_CSRF_ENABLED'] = False
        self.client = self.app.test_client()
        self.temp_dirs = []

    def tearDown(self):
        for d in self.temp_dirs:
            shutil.rmtree(d, ignore_errors=True)

    def _make_temp_verification_dir(self):
        d = tempfile.mkdtemp(prefix='am_emp_verify_')
        self.temp_dirs.append(d)
        for emp_id in ['AM2008', 'AM0907', 'AM0503', 'AM1405']:
            os.makedirs(os.path.join(d, emp_id), exist_ok=True)
        return d

    # -------------------------------------------------------------------------
    # 1. Production Project Files & Permanent Public Routes
    # -------------------------------------------------------------------------

    def test_01_all_four_public_routes_accessible_without_login(self):
        """All 4 employee verification URLs render HTTP 200 publicly with sample.png inline."""
        cases = [
            ('/rohit-AM2008', 'AM2008', 'ROHIT R'),
            ('/praveen-AM0907', 'AM0907', 'PRAVEEN'),
            ('/bharath-babu-AM0503', 'AM0503', 'BHARATH BABU N'),
            ('/sathish-kumar-AM1405', 'AM1405', 'SATHISH KUMAR'),
        ]
        for route, emp_id, emp_name in cases:
            with self.subTest(route=route):
                res = self.client.get(route)
                self.assertEqual(res.status_code, 200)
                html = res.data.decode('utf-8')

                # Responsive viewport meta and inline image present
                self.assertIn('name="viewport"', html)
                self.assertIn(emp_id, html)
                self.assertIn(emp_name, html)
                self.assertIn(f'/employee-verification/{emp_id}/file?v=', html)
                self.assertIn('<img', html)
                self.assertIn('object-fit: contain', html)

                # Cache-control prevents stale QR view
                self.assertIn('no-store', res.headers.get('Cache-Control', ''))
                self.assertEqual(res.headers.get('X-Content-Type-Options'), 'nosniff')

                # Never expose project root disk paths
                self.assertNotIn(self.app.root_path, html)

                # Trailing slash also succeeds cleanly
                res_slash = self.client.get(route + '/')
                self.assertEqual(res_slash.status_code, 200)

    def test_02_initial_sample_png_files_served_inline_for_all_employees(self):
        """Each /employee-verification/<id>/file endpoint serves sample.png inline with PNG headers."""
        for emp_id in ['AM2008', 'AM0907', 'AM0503', 'AM1405']:
            with self.subTest(emp_id=emp_id):
                res = self.client.get(f'/employee-verification/{emp_id}/file')
                self.assertEqual(res.status_code, 200)
                self.assertEqual(res.mimetype, 'image/png')
                self.assertIn('inline', res.headers.get('Content-Disposition', ''))
                self.assertIn('no-store', res.headers.get('Cache-Control', ''))
                self.assertTrue(res.data.startswith(b'\x89PNG\r\n\x1a\n'))
                res.close()

    # -------------------------------------------------------------------------
    # 2. Multi-Format Support (PNG, JPG, JPEG, WebP, PDF) & Replacement
    # -------------------------------------------------------------------------

    def test_03_supports_jpg_jpeg_webp_and_cache_busting_on_replacement(self):
        """Replacing an employee file dynamically updates MIME type and cache token without changing URL."""
        vdir = self._make_temp_verification_dir()
        self.app.config['EMPLOYEE_VERIFICATION_DIR'] = vdir

        samples = [
            ('AM2008', 'card.jpg', b'\xff\xd8\xff\xe0\x00\x10JFIF\x00\x01\x01\x00', 'image/jpeg'),
            ('AM0907', 'card.jpeg', b'\xff\xd8\xff\xe1\x00\x10Exif\x00\x00', 'image/jpeg'),
            ('AM0503', 'card.webp', b'RIFF\x24\x00\x00\x00WEBPVP8 ', 'image/webp'),
        ]

        routes_map = {
            'AM2008': '/rohit-AM2008',
            'AM0907': '/praveen-AM0907',
            'AM0503': '/bharath-babu-AM0503',
        }

        for emp_id, fname, payload, expected_mime in samples:
            target = os.path.join(vdir, emp_id, fname)
            with open(target, 'wb') as f:
                f.write(payload)

            page_res = self.client.get(routes_map[emp_id])
            self.assertEqual(page_res.status_code, 200)
            html = page_res.data.decode('utf-8')
            self.assertIn('<img', html)

            file_res = self.client.get(f'/employee-verification/{emp_id}/file')
            self.assertEqual(file_res.status_code, 200)
            self.assertEqual(file_res.mimetype, expected_mime)
            self.assertIn('inline', file_res.headers.get('Content-Disposition', ''))
            self.assertEqual(file_res.data, payload)
            file_res.close()

        # Verify cache token changes immediately when AM2008 file changes to a PDF
        page_before = self.client.get('/rohit-AM2008').data.decode('utf-8')
        os.remove(os.path.join(vdir, 'AM2008', 'card.jpg'))
        pdf_path = os.path.join(vdir, 'AM2008', 'rohit_id.pdf')
        with open(pdf_path, 'wb') as f:
            f.write(b'%PDF-1.4\n1 0 obj\n<< /Type /Catalog >>\nendobj\n%%EOF')

        page_after = self.client.get('/rohit-AM2008').data.decode('utf-8')
        self.assertNotEqual(page_before, page_after)
        self.assertIn('application/pdf', page_after)
        self.assertIn('<iframe', page_after)

    def test_04_supports_pdf_inline_and_prefers_replacement_over_sample(self):
        """Uploading a PDF alongside sample.png serves the replacement PDF inline automatically."""
        vdir = self._make_temp_verification_dir()
        self.app.config['EMPLOYEE_VERIFICATION_DIR'] = vdir

        # Put sample.png first
        with open(os.path.join(vdir, 'AM1405', 'sample.png'), 'wb') as f:
            f.write(b'\x89PNG\r\n\x1a\nMOCKPNGDATA')

        # Put official verified.pdf alongside sample.png
        pdf_bytes = b'%PDF-1.4\n%Official PDF Card\n%%EOF'
        with open(os.path.join(vdir, 'AM1405', 'verified.pdf'), 'wb') as f:
            f.write(pdf_bytes)

        page_res = self.client.get('/sathish-kumar-AM1405')
        self.assertEqual(page_res.status_code, 200)
        html = page_res.data.decode('utf-8')
        self.assertIn('application/pdf', html)
        self.assertIn('/employee-verification/AM1405/file?v=', html)

        file_res = self.client.get('/employee-verification/AM1405/file')
        self.assertEqual(file_res.status_code, 200)
        self.assertEqual(file_res.mimetype, 'application/pdf')
        self.assertIn('inline; filename="verified.pdf"', file_res.headers.get('Content-Disposition', ''))
        self.assertEqual(file_res.data, pdf_bytes)
        file_res.close()

    # -------------------------------------------------------------------------
    # 3. Security, Error Handling, and Isolation
    # -------------------------------------------------------------------------

    def test_05_invalid_routes_and_traversal_return_404(self):
        """Invalid employee IDs/routes and directory traversal return 404 without path disclosure."""
        invalid_paths = [
            '/rohit-AM9999',
            '/unknown-AM2008',
            '/praveen-AM0000',
            '/employee-verification/INVALID/file',
            '/employee-verification/../../app.py/file',
            '/employee-verification/AM2008/../AM0907/file',
        ]
        for path in invalid_paths:
            with self.subTest(path=path):
                res = self.client.get(path)
                self.assertEqual(res.status_code, 404)
                self.assertNotIn(self.app.root_path.encode('utf-8'), res.data)

    def test_06_rejects_spoofed_or_unsupported_files_and_handles_missing_gracefully(self):
        """Spoofed extensions or missing files do not serve corrupted files or expose paths."""
        vdir = self._make_temp_verification_dir()
        self.app.config['EMPLOYEE_VERIFICATION_DIR'] = vdir

        # HTML script disguised as PNG + unsupported .txt
        with open(os.path.join(vdir, 'AM2008', 'evil.png'), 'wb') as f:
            f.write(b'<html><script>alert(1)</script></html>')
        with open(os.path.join(vdir, 'AM2008', 'notes.txt'), 'wb') as f:
            f.write(b'secret internal notes')

        # Viewer returns graceful 404 message without exposing server directory
        res_page = self.client.get('/rohit-AM2008')
        self.assertEqual(res_page.status_code, 404)
        html = res_page.data.decode('utf-8')
        self.assertIn('Verification Document Unavailable', html)
        self.assertNotIn(vdir, html)
        self.assertNotIn('evil.png', html)

        # File endpoint returns 404
        res_file = self.client.get('/employee-verification/AM2008/file')
        self.assertEqual(res_file.status_code, 404)

    def test_07_no_public_upload_and_existing_routes_unaffected(self):
        """Verification endpoints do not allow POST uploads and existing pages remain functional."""
        for route in ['/rohit-AM2008', '/praveen-AM0907', '/employee-verification/AM2008/file']:
            post_res = self.client.post(route, data={'file': 'test'})
            self.assertIn(post_res.status_code, (404, 405))

        # Existing public pages continue functioning normally
        self.assertEqual(self.client.get('/').status_code, 200)
        self.assertEqual(self.client.get('/careers').status_code, 200)
        self.assertEqual(self.client.get('/about').status_code, 200)

    def test_08_bharath_am0503_corporate_card_qr_and_db_validation(self):
        """AM0503 renders upgraded corporate verification card, real portrait, QR SVG, and DB status enforcement."""
        res = self.client.get('/bharath-babu-AM0503')
        self.assertEqual(res.status_code, 200)
        html = res.data.decode('utf-8')

        # Required corporate verification fields
        self.assertIn('BHARATH BABU N', html)
        self.assertIn('AM0503', html)
        self.assertIn('bharath@antimatrix.co.in', html)
        self.assertIn('Anti-Matrix', html)
        self.assertIn('https://www.antimatrix.co.in', html)
        self.assertIn('https://www.antimatrix.co.in/bharath-babu-AM0503', html)
        self.assertIn('VERIFIED ID', html)
        self.assertIn('Active / Verified', html)
        self.assertIn('qr_AM0503.svg', html)

        # No placeholder or dev instructions
        self.assertNotIn('SAMPLE VERIFICATION PLACEHOLDER', html)
        self.assertNotIn('Replace file in employee_verification/AM0503/ to update', html)
        self.assertNotIn('Generic placeholder document', html)

        # QR static file loads with HTTP 200
        qr_res = self.client.get('/static/images/qr_AM0503.svg')
        self.assertEqual(qr_res.status_code, 200)
        self.assertIn(b'<svg', qr_res.data)
        qr_res.close()

        # Portrait image is served cleanly
        img_res = self.client.get('/employee-verification/AM0503/file')
        self.assertEqual(img_res.status_code, 200)
        self.assertGreater(len(img_res.data), 100000)
        img_res.close()

        # DB inactive account must NOT display VERIFIED badge
        from models.employee import Employee
        with self.app.app_context():
            emp_rec = Employee(employee_id='AM0503', account_status='inactive')
            emp_rec.set_password('TestPass123!')
            db.session.add(emp_rec)
            db.session.commit()
            try:
                blocked_res = self.client.get('/bharath-babu-AM0503')
                self.assertEqual(blocked_res.status_code, 404)
                blocked_html = blocked_res.data.decode('utf-8')
                self.assertNotIn('VERIFIED ID', blocked_html)
                self.assertIn('Verification Document Unavailable', blocked_html)
            finally:
                db.session.delete(emp_rec)
                db.session.commit()

    def test_09_rohit_am2008_corporate_card_qr_checks_and_db_enrichment(self):
        """AM2008 renders corporate verification card, cropped portrait, QR SVG, authenticity checks, and DB fields."""
        res = self.client.get('/rohit-AM2008')
        self.assertEqual(res.status_code, 200)
        html = res.data.decode('utf-8')

        # Core fields
        self.assertIn('ROHIT R', html)
        self.assertIn('AM2008', html)
        self.assertIn('rohit@antimatrix.co.in', html)
        self.assertIn('Anti-Matrix', html)
        self.assertIn('https://www.antimatrix.co.in', html)
        self.assertIn('https://www.antimatrix.co.in/rohit-AM2008', html)
        self.assertIn('AM-VER-AM2008', html)
        self.assertIn('VERIFIED ID', html)
        self.assertIn('Employment Status', html)
        self.assertIn('ACTIVE', html)
        self.assertIn('Verification Status', html)
        self.assertIn('VERIFIED', html)
        self.assertIn('qr_AM2008.svg', html)

        # Authenticity checklist
        self.assertIn('Employee record successfully verified', html)
        self.assertIn('Employee ID matches company records', html)
        self.assertIn('Official email associated with employee record', html)
        self.assertIn('Employee photograph associated with the record', html)

        # Zero placeholders
        self.assertNotIn('SAMPLE VERIFICATION PLACEHOLDER', html)
        self.assertNotIn('Replace file in employee_verification/AM2008/ to update', html)
        self.assertNotIn('Generic placeholder document', html)

        # Assets load cleanly
        qr_res = self.client.get('/static/images/qr_AM2008.svg')
        self.assertEqual(qr_res.status_code, 200)
        self.assertIn(b'<svg', qr_res.data)
        qr_res.close()

        img_res = self.client.get('/employee-verification/AM2008/file')
        self.assertEqual(img_res.status_code, 200)
        self.assertGreater(len(img_res.data), 100000)
        img_res.close()

        # Inactive DB record blocks VERIFIED badge
        from models.employee import Employee
        with self.app.app_context():
            emp_rec = Employee(employee_id='AM2008', account_status='inactive')
            emp_rec.set_password('TestPass123!')
            db.session.add(emp_rec)
            db.session.commit()
            try:
                blocked_res = self.client.get('/rohit-AM2008')
                self.assertEqual(blocked_res.status_code, 404)
                blocked_html = blocked_res.data.decode('utf-8')
                self.assertNotIn('VERIFIED ID', blocked_html)
                self.assertIn('Verification Document Unavailable', blocked_html)
            finally:
                db.session.delete(emp_rec)
                db.session.commit()

    def test_10_praveen_am0907_corporate_card_qr_checks_and_db_enrichment(self):
        """AM0907 renders corporate verification card, real portrait, QR SVG, authenticity checks, and DB validation."""
        res = self.client.get('/praveen-AM0907')
        self.assertEqual(res.status_code, 200)
        html = res.data.decode('utf-8')

        # Core fields
        self.assertIn('PRAVEEN', html)
        self.assertIn('AM0907', html)
        self.assertIn('praveen@antimatrix.co.in', html)
        self.assertIn('Anti-Matrix', html)
        self.assertIn('https://www.antimatrix.co.in', html)
        self.assertIn('https://www.antimatrix.co.in/praveen-AM0907', html)
        self.assertIn('AM-VER-AM0907', html)
        self.assertIn('VERIFIED ID', html)
        self.assertIn('Employment Status', html)
        self.assertIn('ACTIVE', html)
        self.assertIn('Verification Status', html)
        self.assertIn('VERIFIED', html)
        self.assertIn('qr_AM0907.svg', html)

        # Authenticity checklist
        self.assertIn('Employee record successfully verified', html)
        self.assertIn('Employee ID matches company records', html)
        self.assertIn('Official email associated with employee record', html)
        self.assertIn('Employee photograph associated with the record', html)

        # Zero placeholders
        self.assertNotIn('SAMPLE VERIFICATION PLACEHOLDER', html)
        self.assertNotIn('Replace file in employee_verification/AM0907/ to update', html)
        self.assertNotIn('Generic placeholder document', html)

        # Assets load cleanly
        qr_res = self.client.get('/static/images/qr_AM0907.svg')
        self.assertEqual(qr_res.status_code, 200)
        self.assertIn(b'<svg', qr_res.data)
        qr_res.close()

        img_res = self.client.get('/employee-verification/AM0907/file')
        self.assertEqual(img_res.status_code, 200)
        self.assertGreater(len(img_res.data), 100000)
        img_res.close()

        # Inactive DB record blocks VERIFIED badge
        from models.employee import Employee
        with self.app.app_context():
            emp_rec = Employee(employee_id='AM0907', account_status='inactive')
            emp_rec.set_password('TestPass123!')
            db.session.add(emp_rec)
            db.session.commit()
            try:
                blocked_res = self.client.get('/praveen-AM0907')
                self.assertEqual(blocked_res.status_code, 404)
                blocked_html = blocked_res.data.decode('utf-8')
                self.assertNotIn('VERIFIED ID', blocked_html)
                self.assertIn('Verification Document Unavailable', blocked_html)
            finally:
                db.session.delete(emp_rec)
                db.session.commit()

    def test_11_satish_kumar_am1405_corporate_card_qr_checks_and_db_enrichment(self):
        """AM1405 renders corporate verification card, real portrait, QR SVG, authenticity checks, and DB validation."""
        res = self.client.get('/sathish-kumar-AM1405')
        self.assertEqual(res.status_code, 200)
        html = res.data.decode('utf-8')

        # Core fields
        self.assertIn('SATHISH KUMAR', html)
        self.assertIn('AM1405', html)
        self.assertIn('satishkumar@antimatrix.co.in', html)
        self.assertIn('Anti-Matrix', html)
        self.assertIn('https://www.antimatrix.co.in', html)
        self.assertIn('https://www.antimatrix.co.in/sathish-kumar-AM1405', html)
        self.assertIn('AM-VER-AM1405', html)
        self.assertIn('VERIFIED ID', html)
        self.assertIn('Employment Status', html)
        self.assertIn('ACTIVE', html)
        self.assertIn('Verification Status', html)
        self.assertIn('VERIFIED', html)
        self.assertIn('qr_AM1405.svg', html)

        # Authenticity checklist
        self.assertIn('Employee record successfully verified', html)
        self.assertIn('Employee ID matches company records', html)
        self.assertIn('Official email associated with employee record', html)
        self.assertIn('Employee photograph associated with the record', html)

        # Zero placeholders
        self.assertNotIn('SAMPLE VERIFICATION PLACEHOLDER', html)
        self.assertNotIn('Replace file in employee_verification/AM1405/ to update', html)
        self.assertNotIn('Generic placeholder document', html)

        # Assets load cleanly
        qr_res = self.client.get('/static/images/qr_AM1405.svg')
        self.assertEqual(qr_res.status_code, 200)
        self.assertIn(b'<svg', qr_res.data)
        qr_res.close()

        img_res = self.client.get('/employee-verification/AM1405/file')
        self.assertEqual(img_res.status_code, 200)
        self.assertGreater(len(img_res.data), 100000)
        img_res.close()

        # Inactive DB record blocks VERIFIED badge
        from models.employee import Employee
        with self.app.app_context():
            emp_rec = Employee(employee_id='AM1405', account_status='inactive')
            emp_rec.set_password('TestPass123!')
            db.session.add(emp_rec)
            db.session.commit()
            try:
                blocked_res = self.client.get('/sathish-kumar-AM1405')
                self.assertEqual(blocked_res.status_code, 404)
                blocked_html = blocked_res.data.decode('utf-8')
                self.assertNotIn('VERIFIED ID', blocked_html)
                self.assertIn('Verification Document Unavailable', blocked_html)
            finally:
                db.session.delete(emp_rec)
                db.session.commit()


if __name__ == '__main__':
    unittest.main()
