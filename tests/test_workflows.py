import json
import io
import os
import re
import tempfile
import threading
import unittest
import uuid
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from datetime import datetime, timedelta
from types import SimpleNamespace
from PIL import Image
from flask.testing import FlaskClient
from unittest.mock import patch

_test_database = tempfile.TemporaryDirectory(prefix='school-workflow-tests-')
os.environ['SCHOOL_DB_PATH'] = str(Path(_test_database.name) / 'tests.db')
os.environ['DATABASE_URL'] = ''
os.environ['UPLOAD_STORAGE'] = 'local'

import app
from werkzeug.security import generate_password_hash


class CsrfTestClient(FlaskClient):
    csrf_token = ''

    def open(self, *args, **kwargs):
        method=str(kwargs.get('method') or 'GET').upper()
        if method not in ('GET','HEAD','OPTIONS'):
            if not self.csrf_token:
                token_response=super().open('/api/security/csrf')
                self.csrf_token=token_response.get_json()['csrf_token']
            headers=kwargs.setdefault('headers',{})
            headers.setdefault('X-CSRF-Token',self.csrf_token)
        response=super().open(*args,**kwargs)
        self.csrf_token=response.headers.get('X-CSRF-Token') or self.csrf_token
        return response


class WorkflowTests(unittest.TestCase):
    password = 'LocalTest123!'

    def setUp(self):
        with app.db() as conn:
            if app.uses_postgres():
                tables = conn.execute(
                    "SELECT table_name AS name FROM information_schema.tables "
                    "WHERE table_schema=current_schema() AND table_type='BASE TABLE'"
                ).fetchall()
            else:
                tables = conn.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'").fetchall()
            for row in tables:
                if row['name'] not in ('auth_users', 'school_security_settings', 'schema_migrations'):
                    conn.execute(f'DELETE FROM "{row["name"]}"')
            conn.execute("DELETE FROM auth_users WHERE lower(email) <> 'admin@school.local'")
        app.init_db()
        with app.db() as conn:
            owner = conn.execute("SELECT id FROM auth_users WHERE lower(email)='admin@school.local'").fetchone()
            if owner:
                # Ownership can be transferred by a test; restore the fixture owner before each case.
                conn.execute('UPDATE school_security_settings SET primary_admin_user_id=?,updated_at=? WHERE id=1', (owner['id'], app.now()))
                conn.execute("UPDATE auth_users SET role='admin',account_status='active' WHERE id=?", (owner['id'],))
                for user_record in conn.execute("SELECT id,data FROM records WHERE entity='User' AND lower(json_extract(data,'$.email'))='admin@school.local'").fetchall():
                    user_data = json.loads(user_record['data'])
                    user_data.update(role='admin', account_status='active', is_primary_admin=True)
                    conn.execute('UPDATE records SET data=?,updated_date=? WHERE id=?', (json.dumps(user_data), app.now(), user_record['id']))
        app.app.test_client_class = CsrfTestClient
        self.client = app.app.test_client()
        self.add_account('principal@school.test', 'principal')

    def add_account(self, email, role):
        user_id = str(uuid.uuid4())
        with app.db() as conn:
            conn.execute(
                'INSERT INTO auth_users(id,email,password_hash,full_name,role,account_status,created_date) VALUES(?,?,?,?,?,?,?)',
                (user_id, email, generate_password_hash(self.password), role.title(), role, 'active', app.now()),
            )
        return user_id

    def login(self, email='admin@school.local', password='Admin123!'):
        with patch.object(app, 'send_mail', return_value=(True, None)) as send_mail:
            response = self.client.post('/api/auth/login', json={'email': email, 'password': password})
            challenge = response.get_json() or {}
            if challenge.get('mfa_required'):
                code = re.findall(r'(?<!\d)\d{6}(?!\d)', send_mail.call_args.args[2])[0]
                response = self.client.post('/api/auth/mfa/verify', json={
                    'challenge_id': challenge['challenge_id'],
                    'code': code,
                })
        self.assertEqual(response.status_code, 200, response.get_json())
        return response


    def test_registration_numbers_continue_after_999_and_are_year_scoped(self):
        with app.db() as conn:
            self.add_record(conn, 'SchoolSettings', {'school_initials': 'SCH'})
            self.add_record(conn, 'Student', {'full_name': 'Existing 999', 'admission_date': '2026-02-01', 'admission_no': 'SCH/2026/999'})
            self.assertEqual(app._next_admission_number(conn, '2026-02-01'), 'SCH/2026/1000')
            self.assertEqual(app._next_admission_number(conn, '2026-02-02'), 'SCH/2026/1001')
            self.assertEqual(app._next_admission_number(conn, '2027-01-01'), 'SCH/2027/001')

    def test_email_history_defaults_to_five_and_supports_more(self):
        self.login()
        with app.db() as conn:
            for index in range(7):
                conn.execute(
                    'INSERT INTO email_delivery_logs(id,recipient,subject,status,error,actor_user_id,created_at) VALUES(?,?,?,?,?,?,?)',
                    (str(uuid.uuid4()), f'person{index}@school.test', f'Message {index}', 'sent', None, 'admin-user', app.now()),
                )
            old_id=str(uuid.uuid4())
            conn.execute(
                'INSERT INTO email_delivery_logs(id,recipient,subject,status,error,actor_user_id,created_at) VALUES(?,?,?,?,?,?,?)',
                (old_id, 'older@school.test', 'Older retained message', 'sent', None, 'admin-user', '2025-01-01T00:00:00+00:00'),
            )
        app.log_email_delivery('new@school.test', 'New message', 'sent')
        first = self.client.get('/api/admin/email-deliveries')
        self.assertEqual(first.status_code, 200)
        self.assertEqual(len(first.get_json()), 5)
        self.assertEqual(first.headers.get('X-Has-More'), 'true')
        second = self.client.get('/api/admin/email-deliveries?limit=5&offset=5')
        self.assertEqual(second.status_code, 200)
        self.assertEqual(len(second.get_json()), 4)
        self.assertIn(old_id, [row['id'] for row in second.get_json()])
        self.assertEqual(second.headers.get('X-Has-More'), 'false')

    def test_email_change_flow_works_for_every_portal_role(self):
        roles = ('admin', 'principal', 'bursar', 'school_nurse', 'teacher',
                 'librarian', 'boarding_staff', 'student', 'parent')
        for index, role in enumerate(roles):
            self.client.post('/api/auth/logout')
            old_email = f'{role}.{index}@school.test'
            new_email = f'{role}.{index}.new@school.test'
            self.add_account(old_email, role)
            self.login(old_email, self.password)

            with patch.object(app, 'send_mail', return_value=(True, None)) as send_mail:
                requested = self.client.post('/api/account/email-change/request', json={
                    'new_email': new_email,
                    'password': self.password,
                })
            self.assertEqual(requested.status_code, 200, requested.get_json())
            code = re.findall(r'(?<!\d)\d{6}(?!\d)', send_mail.call_args.args[2])[0]
            verified = self.client.post('/api/account/email-change/verify', json={
                'request_id': requested.get_json()['request_id'],
                'code': code,
            })
            self.assertEqual(verified.status_code, 200, verified.get_json())
            self.assertEqual(verified.get_json()['email'], new_email)
            with app.db() as conn:
                account = conn.execute(
                    'SELECT email,role FROM auth_users WHERE lower(email)=?',
                    (new_email,),
                ).fetchone()
            self.assertIsNotNone(account)
            self.assertEqual(account['email'], new_email)
            self.assertEqual(account['role'], role)

    def test_admin_can_save_bank_details_and_only_bursary_can_view_them(self):
        self.login()
        initial = self.client.get('/api/payroll/my-bank-details')
        self.assertEqual(initial.status_code, 200, initial.get_json())
        saved = self.client.put('/api/payroll/my-bank-details', json={
            'bank_name': 'Example Bank', 'account_name': 'School Administrator', 'account_number': '1234567890',
        })
        self.assertEqual(saved.status_code, 200, saved.get_json())
        self.assertEqual(saved.get_json()['status'], 'pending')
        self.assertEqual(saved.get_json()['account_number'], '******7890')
        self.client.post('/api/auth/logout')
        self.add_account('bursar@school.test', 'bursar')
        self.login('bursar@school.test', self.password)
        pending = self.client.get('/api/payroll/staff-bank-change-requests')
        self.assertEqual(pending.status_code, 200, pending.get_json())
        self.assertEqual(len(pending.get_json()), 1)
        decision = self.client.post(f"/api/payroll/staff-bank-change-requests/{pending.get_json()[0]['id']}/decision", json={'decision':'approved'})
        self.assertEqual(decision.status_code, 200, decision.get_json())
        rows = self.client.get('/api/payroll/staff-bank-details')
        self.assertEqual(rows.status_code, 200, rows.get_json())
        admin_row = next((row for row in rows.get_json() if row['email'] == 'admin@school.local'), None)
        self.assertIsNotNone(admin_row)
        self.assertEqual(admin_row['account_number'], '1234567890')
        self.client.post('/api/auth/logout')
        self.login('principal@school.test', self.password)
        self.assertEqual(self.client.get('/api/payroll/staff-bank-details').status_code, 403)

    def test_primary_admin_can_grant_and_withdraw_temporary_staff_privilege(self):
        staff_id = self.add_account('attendance.staff@school.test', 'teacher')
        self.login()
        grant = self.client.post('/api/admin/staff-privileges', json={
            'user_id': staff_id, 'privilege_key': 'manage_staff_attendance',
            'expires_at': '2099-12-31', 'note': 'Temporary cover',
        })
        self.assertEqual(grant.status_code, 201, grant.get_json())
        self.client.post('/api/auth/logout')
        self.login('attendance.staff@school.test', self.password)
        self.assertEqual(self.client.get('/api/workflows/staff-attendance').status_code, 200)
        self.client.post('/api/auth/logout')
        self.login()
        withdrawn = self.client.post(f"/api/admin/staff-privileges/{grant.get_json()['id']}/withdraw", json={})
        self.assertEqual(withdrawn.status_code, 200, withdrawn.get_json())
        self.client.post('/api/auth/logout')
        self.login('attendance.staff@school.test', self.password)
        self.assertEqual(self.client.get('/api/workflows/staff-attendance').status_code, 403)

    def test_staff_attendance_saves_and_lists_records_for_a_date(self):
        self.login()
        saved = self.client.post('/api/workflows/staff-attendance', json={
            'staff_id': 'staff-1',
            'staff_name': 'Staff Member',
            'attendance_date': '2026-12-03',
            'status': 'Present',
        })
        self.assertEqual(saved.status_code, 201, saved.get_json())
        listed = self.client.get('/api/workflows/staff-attendance?date=2026-12-03')
        self.assertEqual(listed.status_code, 200, listed.get_json())
        self.assertEqual(len(listed.get_json()), 1)
        self.assertEqual(listed.get_json()[0]['staff_id'], 'staff-1')

    def test_staff_check_in_records_individual_timestamp_and_prevents_duplicate(self):
        self.login()
        checked_in = self.client.post('/api/workflows/staff-attendance/check-in', json={
            'staff_id': 'staff-check-in',
            'staff_name': 'Checked In Staff',
            'attendance_date': '2026-12-14',
        })
        self.assertEqual(checked_in.status_code, 201, checked_in.get_json())
        first = checked_in.get_json()
        self.assertEqual(first['status'], 'Present')
        self.assertTrue(first['arrival_time'])

        repeated = self.client.post('/api/workflows/staff-attendance/check-in', json={
            'staff_id': 'staff-check-in',
            'staff_name': 'Checked In Staff',
            'attendance_date': '2026-12-14',
        })
        self.assertEqual(repeated.status_code, 200, repeated.get_json())
        self.assertTrue(repeated.get_json()['already_checked_in'])
        self.assertEqual(repeated.get_json()['arrival_time'], first['arrival_time'])

    def test_emergency_handover_transfers_primary_owner_without_demoting_other_admins(self):
        principal_id = None
        with app.db() as conn:
            principal_id = conn.execute("SELECT id FROM auth_users WHERE lower(email)='principal@school.test'").fetchone()['id']
        replacement_id = self.add_account('successor@school.test', 'teacher')
        other_admin_id = self.add_account('another.admin@school.test', 'admin')
        self.login('principal@school.test', self.password)
        initiated = self.client.post('/api/admin-handover', json={
            'replacement_user_id': replacement_id,
            'principal_password': self.password,
            'reason': 'The Primary Admin is unavailable due to a serious medical emergency.',
        })
        self.assertEqual(initiated.status_code, 201, initiated.get_json())
        request_id = initiated.get_json()['id']
        self.client.post('/api/auth/logout')
        self.login('successor@school.test', self.password)
        accepted = self.client.post(f'/api/admin-handover/{request_id}/accept', json={'password': self.password})
        self.assertEqual(accepted.status_code, 200, accepted.get_json())
        self.client.post('/api/auth/logout')
        self.login('principal@school.test', self.password)
        completed = self.client.post(f'/api/admin-handover/{request_id}/complete', json={})
        self.assertEqual(completed.status_code, 200, completed.get_json())
        with app.db() as conn:
            owner = conn.execute('SELECT primary_admin_user_id FROM school_security_settings WHERE id=1').fetchone()['primary_admin_user_id']
            old_owner = conn.execute("SELECT role FROM auth_users WHERE lower(email)='admin@school.local'").fetchone()['role']
            other_admin = conn.execute('SELECT role FROM auth_users WHERE id=?', (other_admin_id,)).fetchone()['role']
            successor_role = conn.execute('SELECT role FROM auth_users WHERE id=?', (replacement_id,)).fetchone()['role']
        self.assertEqual(owner, replacement_id)
        self.assertEqual(old_owner, 'admin')
        self.assertEqual(other_admin, 'admin')
        self.assertEqual(successor_role, 'admin')

    def test_primary_admin_can_restrict_an_ordinary_admin(self):
        admin_id = self.add_account('limited.admin@school.test', 'admin')
        self.login()
        restricted = self.client.post('/api/admin/staff-access', json={'user_id': admin_id, 'restrict_admin': True})
        self.assertEqual(restricted.status_code, 200, restricted.get_json())
        grant = self.client.post('/api/admin/staff-privileges', json={
            'user_id': admin_id, 'privilege_key': 'manage_staff_attendance', 'expires_at': '2099-12-31',
        })
        self.assertEqual(grant.status_code, 201, grant.get_json())
        self.client.post('/api/auth/logout')
        self.login('limited.admin@school.test', self.password)
        self.assertEqual(self.client.get('/api/admin/portal-accounts').status_code, 403)
        self.assertEqual(self.client.get('/api/workflows/staff-attendance').status_code, 200)

    def test_api_mutations_require_csrf_and_security_headers_are_set(self):
        response=FlaskClient(app.app).post('/api/auth/login',json={'email':'admin@school.local','password':'Admin123!'})
        self.assertEqual(response.status_code,403)
        cross_site=FlaskClient(app.app).post(
            '/api/auth/login',
            json={'email':'admin@school.local','password':'Admin123!'},
            headers={'Origin':'https://untrusted.example'},
        )
        self.assertEqual(cross_site.status_code,403)
        same_origin=FlaskClient(app.app).post(
            '/api/auth/login',
            json={'email':'admin@school.local','password':'Admin123!'},
            headers={'Origin':'http://localhost'},
        )
        self.assertEqual(same_origin.status_code,200,same_origin.get_json())
        self.assertEqual(self.client.get('/healthz').headers.get('X-Content-Type-Options'),'nosniff')
        self.assertEqual(self.client.get('/healthz').headers.get('X-Frame-Options'),'DENY')

    def test_admin_login_does_not_require_email_mfa_code(self):
        with patch.object(app,'send_mail',return_value=(True,None)) as send_mail:
            response=self.client.post('/api/auth/login',json={
                'email':'admin@school.local','password':'Admin123!',
            })
        self.assertEqual(response.status_code,200,response.get_json())
        self.assertNotIn('mfa_required',response.get_json())
        self.assertEqual(response.get_json()['user']['role'],'admin')
        send_mail.assert_not_called()

    def test_privileged_login_requires_single_use_email_mfa_code(self):
        with patch.object(app,'send_mail',return_value=(True,None)) as send_mail:
            challenge=self.client.post('/api/auth/login',json={
                'email':'principal@school.test','password':self.password,
            })
        self.assertEqual(challenge.status_code,200,challenge.get_json())
        payload=challenge.get_json()
        self.assertTrue(payload['mfa_required'])
        self.assertIn('@',payload['email_hint'])
        with self.client.session_transaction() as browser_session:
            self.assertNotIn('user_id',browser_session)
        code=re.findall(r'(?<!\d)\d{6}(?!\d)',send_mail.call_args.args[2])[0]
        rejected=self.client.post('/api/auth/mfa/verify',json={
            'challenge_id':payload['challenge_id'],'code':'000000',
        })
        self.assertEqual(rejected.status_code,400)
        verified=self.client.post('/api/auth/mfa/verify',json={
            'challenge_id':payload['challenge_id'],'code':code,
        })
        self.assertEqual(verified.status_code,200,verified.get_json())
        self.assertEqual(verified.get_json()['user']['role'],'principal')
        replay=self.client.post('/api/auth/mfa/verify',json={
            'challenge_id':payload['challenge_id'],'code':code,
        })
        self.assertEqual(replay.status_code,400)

    def test_public_auth_requests_are_rate_limited_and_resend_is_non_enumerating(self):
        for _ in range(4):
            self.assertEqual(self.client.post('/api/auth/password/request',json={
                'email':'unknown@school.test',
            }).status_code,200)
        bucket='auth-password-request:identity:'+app.sha256('unknown@school.test'.encode()).hexdigest()
        with app.db() as conn:
            count=conn.execute('SELECT COUNT(*) AS count FROM api_rate_limit_events WHERE bucket=?',(bucket,)).fetchone()['count']
        self.assertEqual(count,3)

        with patch.object(app,'send_mail',return_value=(True,None)):
            known=self.client.post('/api/auth/resend',json={'email':'admin@school.local'})
        unknown=self.client.post('/api/auth/resend',json={'email':'missing@school.test'})
        self.assertEqual(known.status_code,200)
        self.assertEqual(unknown.status_code,200)
        self.assertEqual(known.get_json(),unknown.get_json())

    def test_student_health_records_are_encrypted_and_nurse_owned_with_admin_fallback(self):
        student_id=str(uuid.uuid4())
        with app.db() as conn:
            self.add_record(conn,'Student',{
                'full_name':'Health Test Student',
                'admission_no':'SCH/2026/010',
                'class_arm_name':'JSS 1A',
            },student_id)
        self.login()
        students=self.client.get('/api/health/students?q=health%20test')
        self.assertEqual(students.status_code,200,students.get_json())
        self.assertEqual(students.get_json()['items'][0]['id'],student_id)
        saved=self.client.put(f'/api/health/records/{student_id}',json={
            'allergies':'Groundnut allergy',
            'emergency_contact_name':'Guardian Name',
            'emergency_contact_phone':'08012345678',
            'consent_on_file':True,
        })
        self.assertEqual(saved.status_code,200,saved.get_json())
        self.assertEqual(saved.get_json()['record']['allergies'],'Groundnut allergy')
        with app.db() as conn:
            encrypted=conn.execute(
                'SELECT encrypted_payload FROM student_health_records WHERE student_id=?',
                (student_id,),
            ).fetchone()['encrypted_payload']
        self.assertNotIn('Groundnut',encrypted)
        self.assertEqual(self.client.put(f'/api/health/records/{student_id}',json={
            'unapproved_field':'should not save',
        }).status_code,400)

        self.add_account('nurse@school.test','school_nurse')
        self.add_account('teacher.health@school.test','teacher')
        self.client.post('/api/auth/logout')
        self.login('nurse@school.test',self.password)
        viewed=self.client.get(f'/api/health/records/{student_id}')
        self.assertEqual(viewed.status_code,200,viewed.get_json())
        self.assertEqual(viewed.get_json()['record']['allergies'],'Groundnut allergy')

        self.client.post('/api/auth/logout')
        self.login('teacher.health@school.test',self.password)
        self.assertEqual(self.client.get('/api/health/students').status_code,403)
        self.client.post('/api/auth/logout')
        self.login()
        self.assertEqual(self.client.get('/api/health/students').status_code,403)

    def test_student_csv_import_requires_preview_and_rejects_duplicates(self):
        self.login()
        csv_text='admission_no,full_name,level,gender\nCSV/001,Imported Student,JSS 1,Female\n'
        preview=self.client.post('/api/admin/imports/preview',json={
            'entity':'Student','csv':csv_text,
        })
        self.assertEqual(preview.status_code,201,preview.get_json())
        self.assertEqual(preview.get_json()['valid_count'],1)
        with app.db() as conn:
            encrypted=conn.execute(
                'SELECT encrypted_payload FROM school_import_previews WHERE id=?',
                (preview.get_json()['preview_id'],),
            ).fetchone()['encrypted_payload']
        self.assertNotIn('Imported Student',encrypted)
        committed=self.client.post('/api/admin/imports/commit',json={
            'preview_id':preview.get_json()['preview_id'],
        })
        self.assertEqual(committed.status_code,200,committed.get_json())
        self.assertEqual(committed.get_json()['imported'],1)
        with app.db() as conn:
            self.add_record(conn,'Student',{'full_name':'=1+1','level':'JSS 1'})
        exported=self.client.get('/api/admin/exports/Student')
        self.assertEqual(exported.status_code,200)
        self.assertIn("'=1+1",exported.get_data(as_text=True))
        staff_csv='full_name,email,role,active\nNurse Profile,nurse.profile@school.test,school_nurse,true\n'
        staff_preview=self.client.post('/api/admin/imports/preview',json={
            'entity':'StaffProfile','csv':staff_csv,
        })
        self.assertEqual(staff_preview.status_code,201,staff_preview.get_json())
        staff_import=self.client.post('/api/admin/imports/commit',json={
            'preview_id':staff_preview.get_json()['preview_id'],
        })
        self.assertEqual(staff_import.status_code,200,staff_import.get_json())
        with app.db() as conn:
            profiles=conn.execute("SELECT data FROM records WHERE entity='StaffProfile'").fetchall()
        nurse_profile=next(
            (json.loads(row['data']) for row in profiles
             if json.loads(row['data']).get('email')=='nurse.profile@school.test'),
            None,
        )
        self.assertIsNotNone(nurse_profile)
        self.assertEqual(nurse_profile['role'],'school_nurse')
        duplicate=self.client.post('/api/admin/imports/preview',json={
            'entity':'Student','csv':csv_text,
        })
        self.assertEqual(duplicate.status_code,400)
        self.assertIn('already in use',duplicate.get_json()['errors'][0])
        expired=self.client.post('/api/admin/imports/commit',json={
            'preview_id':preview.get_json()['preview_id'],
        })
        self.assertEqual(expired.status_code,410)

    def test_external_exam_candidates_and_results_are_restricted_and_deduplicated(self):
        student_id=str(uuid.uuid4())
        with app.db() as conn:
            self.add_record(conn,'Student',{
                'full_name':'Exam Candidate',
                'admission_no':'SCH/2026/011',
                'level':'SS 3',
            },student_id)
        self.login()
        created=self.client.post('/api/external-exams',json={
            'student_id':student_id,
            'exam_type':'WAEC',
            'exam_year':2026,
            'candidate_number':'WAEC-001',
            'exam_center':'Lagos Centre',
            'subjects':['Mathematics','English Language'],
        })
        self.assertEqual(created.status_code,201,created.get_json())
        candidate_id=created.get_json()['id']
        self.assertEqual(len(created.get_json()['subjects']),2)
        duplicate=self.client.post('/api/external-exams',json={
            'student_id':student_id,'exam_type':'WAEC','exam_year':2026,
            'subjects':['Mathematics'],
        })
        self.assertEqual(duplicate.status_code,409)
        invalid=self.client.put(f'/api/external-exams/{candidate_id}/results',json={
            'results':[{'subject':'Physics','grade':'A1'}],
        })
        self.assertEqual(invalid.status_code,400)
        saved=self.client.put(f'/api/external-exams/{candidate_id}/results',json={
            'results':[{'subject':'Mathematics','grade':'A1','score':92,'result_date':'2026-09-10'}],
        })
        self.assertEqual(saved.status_code,200,saved.get_json())
        mathematics=next(subject for subject in saved.get_json()['subjects'] if subject['subject']=='Mathematics')
        self.assertEqual(mathematics['grade'],'A1')
        listed=self.client.get('/api/external-exams?type=WAEC&year=2026')
        self.assertEqual(listed.status_code,200,listed.get_json())
        self.assertEqual(len(listed.get_json()),1)

        self.add_account('exam.teacher@school.test','teacher')
        self.client.post('/api/auth/logout')
        self.login('exam.teacher@school.test',self.password)
        self.assertEqual(self.client.get('/api/external-exams').status_code,403)

    def test_registration_requires_strong_password_and_verified_email(self):
        weak=self.client.post('/api/auth/register',json={'email':'weak@school.test','password':'short'})
        self.assertEqual(weak.status_code,400)

        with patch.object(app,'send_mail',return_value=(True,None)) as send_mail:
            response=self.client.post('/api/auth/register',json={
                'email':'new.student@school.test',
                'password':'StrongStudent123!',
            })
        self.assertEqual(response.status_code,201,response.get_json())
        otp=re.search(r'(?<!\d)\d{6}(?!\d)',send_mail.call_args.args[2]).group()
        with app.db() as conn:
            stored=conn.execute('SELECT code FROM verification_codes WHERE email=?',('new.student@school.test',)).fetchone()['code']
        self.assertNotEqual(stored,otp)
        self.assertTrue(app.check_password_hash(stored,otp))
        denied=self.client.post('/api/auth/login',json={
            'email':'new.student@school.test',
            'password':'StrongStudent123!',
        })
        self.assertEqual(denied.status_code,403)

        verified=self.client.post('/api/auth/verify',json={
            'email':'new.student@school.test',
            'otp':otp,
        })
        self.assertEqual(verified.status_code,200,verified.get_json())
        repeated=self.client.post('/api/auth/verify',json={
            'email':'new.student@school.test',
            'otp':otp,
        })
        self.assertEqual(repeated.status_code,400)
        login=self.client.post('/api/auth/login',json={
            'email':'new.student@school.test',
            'password':'StrongStudent123!',
        })
        self.assertEqual(login.status_code,200,login.get_json())

    def configure_smtp(self):
        response = self.client.put('/api/admin/email-settings', json={
            'provider': 'smtp',
            'sender_email': 'office@school.test',
            'smtp_host': 'smtp.school.test',
            'smtp_port': 587,
            'smtp_tls': True,
            'smtp_user': '',
        })
        self.assertEqual(response.status_code, 200, response.get_json())

    @staticmethod
    def add_record(conn, entity, data, record_id=None):
        record_id = record_id or str(uuid.uuid4())
        stamp = app.now()
        conn.execute(
            'INSERT INTO records(id,entity,data,created_date,updated_date) VALUES(?,?,?,?,?)',
            (record_id, entity, json.dumps(data), stamp, stamp),
        )
        return record_id

    def test_financial_approvals_are_principal_only(self):
        requests = [
            ('fee_change', {'operation': 'create', 'name': 'Test fee', 'amount': 100, 'category': 'other_fee'}),
            ('salary_payment', {'staff_id': 'staff-1', 'amount': 1000}),
        ]
        request_ids = []
        with app.db() as conn:
            for kind, payload in requests:
                request_id = str(uuid.uuid4())
                request_ids.append(request_id)
                conn.execute(
                    'INSERT INTO approval_requests(id,kind,payload_json,requested_by,requested_at) VALUES(?,?,?,?,?)',
                    (request_id, kind, json.dumps(payload), 'bursary-user', app.now()),
                )

        self.login()
        for request_id in request_ids:
            response = self.client.post(f'/api/approvals/{request_id}/decision', json={'decision': 'approved'})
            self.assertEqual(response.status_code, 403)

        self.client.post('/api/auth/logout')
        self.login('principal@school.test', self.password)
        for request_id in request_ids:
            response = self.client.post(f'/api/approvals/{request_id}/decision', json={'decision': 'approved'})
            self.assertEqual(response.status_code, 200, response.get_json())

    def test_only_bursary_can_submit_fee_proposals_or_record_payments_and_duplicate_proposals_are_reused(self):
        payload = {
            'operation': 'create', 'name': 'Term fees', 'amount': 100,
            'session': '2026/2027', 'term': 'First Term',
        }
        self.login()
        forbidden_proposal = self.client.post('/api/approvals', json={'kind': 'fee_change', 'payload': payload})
        self.assertEqual(forbidden_proposal.status_code, 403)
        forbidden_payment = self.client.post('/api/entities/Payment', json={
            'student_id': 'student-1', 'amount': 100, 'session': '2026/2027', 'term': 'First Term',
        })
        self.assertEqual(forbidden_payment.status_code, 403)

        self.client.post('/api/auth/logout')
        self.add_account('bursar@school.test', 'bursar')
        self.login('bursar@school.test', self.password)
        submitted = self.client.post('/api/approvals', json={'kind': 'fee_change', 'payload': payload})
        self.assertEqual(submitted.status_code, 201, submitted.get_json())
        duplicate = self.client.post('/api/approvals', json={'kind': 'fee_change', 'payload': payload})
        self.assertEqual(duplicate.status_code, 200, duplicate.get_json())
        self.assertEqual(duplicate.get_json()['id'], submitted.get_json()['id'])
        self.assertTrue(duplicate.get_json()['duplicate'])

        self.client.post('/api/auth/logout')
        self.login()
        requests = self.client.get('/api/approvals')
        self.assertEqual(requests.status_code, 200)
        self.assertEqual(len([row for row in requests.get_json() if row['kind'] == 'fee_change']), 1)

    def test_assigned_finance_approval_privilege_cannot_approve_fee_changes(self):
        admin_id = self.add_account('finance.delegate@school.test', 'admin')
        request_id = str(uuid.uuid4())
        with app.db() as conn:
            conn.execute(
                'INSERT INTO approval_requests(id,kind,payload_json,requested_by,requested_at) VALUES(?,?,?,?,?)',
                (request_id, 'fee_change', json.dumps({'operation': 'create', 'name': 'Term fee', 'amount': 100}), 'bursary-user', app.now()),
            )
        self.login()
        grant = self.client.post('/api/admin/staff-privileges', json={
            'user_id': admin_id, 'privilege_key': 'approve_finance', 'expires_at': '2099-12-31',
        })
        self.assertEqual(grant.status_code, 201, grant.get_json())
        self.client.post('/api/auth/logout')
        self.login('finance.delegate@school.test', self.password)
        decision = self.client.post(f'/api/approvals/{request_id}/decision', json={'decision': 'approved'})
        self.assertEqual(decision.status_code, 403, decision.get_json())

    def test_boarding_roll_call_incidents_and_principal_only_overnight_leave_approval(self):
        boarder_id = str(uuid.uuid4())
        self.add_account('boarder@school.test', 'student')
        warden_id = self.add_account('warden@school.test', 'boarding_staff')
        with app.db() as conn:
            self.add_record(conn, 'SchoolSettings', {'boarding_mode': 'day_boarding'})
            self.add_record(conn, 'Student', {
                'full_name': 'Boarding Student', 'user_email': 'boarder@school.test',
                'level': 'JSS 1', 'status': 'Active', 'boarding_status': 'boarder',
            }, boarder_id)

        self.login('warden@school.test', self.password)
        overview = self.client.get('/api/boarding/overview')
        self.assertEqual(overview.status_code, 200, overview.get_json())
        self.assertEqual([row['id'] for row in overview.get_json()['students']], [boarder_id])
        roll_call = self.client.post('/api/boarding/attendance', json={
            'date': '2026-12-01', 'entries': [{'student_id': boarder_id, 'status': 'present'}],
        })
        self.assertEqual(roll_call.status_code, 200, roll_call.get_json())
        incident = self.client.post('/api/boarding/incidents', json={
            'student_id': boarder_id, 'category': 'Welfare check',
            'description': 'Student requested a check-in.', 'occurred_at': '2026-12-01T10:00',
        })
        self.assertEqual(incident.status_code, 201, incident.get_json())
        self.assertEqual(len(self.client.get('/api/boarding/incidents').get_json()), 1)

        self.client.post('/api/auth/logout')
        self.login('boarder@school.test', self.password)
        routine = self.client.post('/api/boarding/leave', json={
            'student_id': boarder_id, 'reason': 'Medical appointment', 'destination': 'Clinic',
            'departure_at': '2026-12-02T09:00', 'return_at': '2026-12-02T13:00',
        })
        overnight = self.client.post('/api/boarding/leave', json={
            'student_id': boarder_id, 'reason': 'Family visit', 'destination': 'Home',
            'departure_at': '2026-12-03T09:00', 'return_at': '2026-12-04T13:00',
        })
        self.assertEqual(routine.status_code, 201, routine.get_json())
        self.assertEqual(overnight.status_code, 201, overnight.get_json())

        self.client.post('/api/auth/logout')
        self.login('warden@school.test', self.password)
        routine_decision = self.client.post(f"/api/boarding/leave/{routine.get_json()['id']}/decision", json={'decision': 'approved'})
        overnight_decision = self.client.post(f"/api/boarding/leave/{overnight.get_json()['id']}/decision", json={'decision': 'approved'})
        self.assertEqual(routine_decision.status_code, 200, routine_decision.get_json())
        self.assertEqual(overnight_decision.status_code, 403, overnight_decision.get_json())

        self.client.post('/api/auth/logout')
        self.login('principal@school.test', self.password)
        principal_decision = self.client.post(f"/api/boarding/leave/{overnight.get_json()['id']}/decision", json={'decision': 'approved'})
        self.assertEqual(principal_decision.status_code, 200, principal_decision.get_json())

    def test_boarding_apis_are_disabled_for_day_only_schools(self):
        with app.db() as conn:
            self.add_record(conn, 'SchoolSettings', {'boarding_mode': 'day_only'})
        self.login()
        response = self.client.get('/api/boarding/overview')
        self.assertEqual(response.status_code, 409, response.get_json())

    def test_fee_receipt_decisions_are_bursary_only_while_school_account_decisions_remain_principal_only(self):
        receipt_id = str(uuid.uuid4())
        account_id = str(uuid.uuid4())
        stamp = app.now()
        bursar_id = self.add_account('bursar@school.test', 'bursar')
        student_user_id = self.add_account('student@school.test', 'student')
        parent_user_id = self.add_account('parent@school.test', 'parent')
        second_parent_user_id = self.add_account('second.parent@school.test', 'parent')
        student_id = str(uuid.uuid4())
        with app.db() as conn:
            self.add_record(conn, 'Student', {
                'full_name': 'Test Student', 'user_email': 'student@school.test',
                'guardian_email': 'parent@school.test', 'guardian_emails': ['second.parent@school.test'],
                'admission_no': 'SCH/2026/001', 'class_arm_name': 'JSS1A',
            }, student_id)
            conn.execute(
                'INSERT INTO fee_payment_submissions(id,student_id,student_name,amount,paid_on,receipt_uri,session,term,submitted_by,submitted_at,fee_id,fee_name,fee_category) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)',
                (receipt_id, student_id, 'Test Student', 100, '2026-01-01', '/uploads/receipt.pdf', '2026/2027', 'First Term', parent_user_id, stamp, 'school_fees', 'School fees', 'school_fee'),
            )
            conn.execute(
                'INSERT INTO school_payment_accounts(id,bank_name,account_name,account_number,purpose,instructions,status,submitted_by,submitted_at) VALUES(?,?,?,?,?,?,?,?,?)',
                (account_id, 'Test Bank', 'Test School', '1234567890', 'school_fees', '', 'pending', 'bursary-1', stamp),
            )

        self.login()
        receipt_decision = self.client.post(f'/api/fee-payment-submissions/{receipt_id}/decision', json={'decision': 'rejected', 'note': 'Receipt is unclear.'})
        account_decision = self.client.post(f'/api/finance/school-accounts/{account_id}/decision', json={'decision': 'approved'})
        self.assertEqual(receipt_decision.status_code, 403)
        self.assertEqual(account_decision.status_code, 403)

        self.client.post('/api/auth/logout')
        self.login('principal@school.test', self.password)
        receipt_decision = self.client.post(f'/api/fee-payment-submissions/{receipt_id}/decision', json={'decision': 'rejected'})
        account_decision = self.client.post(f'/api/finance/school-accounts/{account_id}/decision', json={'decision': 'approved'})
        self.assertEqual(receipt_decision.status_code, 403)
        self.assertEqual(account_decision.status_code, 200, account_decision.get_json())

        self.client.post('/api/auth/logout')
        self.login('bursar@school.test', self.password)
        with patch.object(app, 'send_mail', return_value=(True, None)) as send_mail:
            receipt_decision = self.client.post(f'/api/fee-payment-submissions/{receipt_id}/decision', json={'decision': 'rejected', 'note': 'Receipt is unclear.'})
        self.assertEqual(receipt_decision.status_code, 200, receipt_decision.get_json())
        self.assertEqual(send_mail.call_count, 2)
        emailed = {call.args[0] for call in send_mail.call_args_list}
        self.assertEqual(emailed, {'parent@school.test', 'second.parent@school.test'})
        with app.db() as conn:
            notified = {row['user_id'] for row in conn.execute('SELECT user_id FROM in_app_notifications WHERE category=?', ('finance',)).fetchall()}
        self.assertIn(student_user_id, notified)
        self.assertIn(parent_user_id, notified)
        self.assertIn(second_parent_user_id, notified)


    def test_payment_notification_emails_student_when_no_guardian_is_recorded(self):
        student_user_id = self.add_account('only.student@school.test', 'student')
        student_id = str(uuid.uuid4())
        with app.db() as conn:
            self.add_record(conn, 'Student', {
                'full_name': 'Independent Student', 'user_email': 'only.student@school.test',
                'admission_no': 'SCH/2026/002',
            }, student_id)
        with patch.object(app, 'send_mail', return_value=(True, None)) as send_mail:
            app.notify_payment_contacts({
                'student_id': student_id, 'student_name': 'Independent Student',
                'student_email': 'only.student@school.test', 'amount': 2500,
                'fee_name': 'School fees', 'session': '2026/2027', 'term': 'First Term',
                'receipt_no': 'RCPT-TEST-001',
            })
        self.assertEqual(send_mail.call_count, 1)
        self.assertEqual(send_mail.call_args.args[0], 'only.student@school.test')
        with app.db() as conn:
            notices = conn.execute('SELECT user_id FROM in_app_notifications WHERE user_id=?', (student_user_id,)).fetchall()
        self.assertTrue(notices)

    def test_student_promotion_requires_next_level_and_preserves_ss_track(self):
        self.login()
        session_id = str(uuid.uuid4())
        jss1_id = str(uuid.uuid4())
        jss2_id = str(uuid.uuid4())
        jss3_id = str(uuid.uuid4())
        student_id = str(uuid.uuid4())
        ss2_science_id = str(uuid.uuid4())
        ss3_art_id = str(uuid.uuid4())
        ss_student_id = str(uuid.uuid4())
        with app.db() as conn:
            conn.execute(
                'INSERT INTO academic_sessions(id,name,starts_on,ends_on,created_by,created_at) VALUES(?,?,?,?,?,?)',
                (session_id, '2026/2027', '2026-09-01', '2027-07-31', 'test', app.now()),
            )
            self.add_record(conn, 'ClassArm', {'level':'JSS 1','arm':'A','track':'','display_name':'JSS1A','active':True}, jss1_id)
            self.add_record(conn, 'ClassArm', {'level':'JSS 2','arm':'A','track':'','display_name':'JSS2A','active':True}, jss2_id)
            self.add_record(conn, 'ClassArm', {'level':'JSS 3','arm':'A','track':'','display_name':'JSS3A','active':True}, jss3_id)
            self.add_record(conn, 'Student', {'full_name':'JSS Student','level':'JSS 1','class_arm_id':jss1_id,'class_arm_name':'JSS1A'}, student_id)
            self.add_record(conn, 'ClassArm', {'level':'SS 2','arm':'A','track':'Science','display_name':'SS2 Science A','active':True}, ss2_science_id)
            self.add_record(conn, 'ClassArm', {'level':'SS 3','arm':'A','track':'Art','display_name':'SS3 Art A','active':True}, ss3_art_id)
            self.add_record(conn, 'Student', {'full_name':'SS Student','level':'SS 2','track':'Science','class_arm_id':ss2_science_id,'class_arm_name':'SS2 Science A'}, ss_student_id)

        skipped = self.client.post('/api/workflows/promotions', json={
            'student_id':student_id,'student_name':'JSS Student','to_class':jss3_id,
            'session_id':session_id,'promotion_date':'2027-06-01',
        })
        self.assertEqual(skipped.status_code, 400)
        allowed = self.client.post('/api/workflows/promotions', json={
            'student_id':student_id,'student_name':'JSS Student','to_class':jss2_id,
            'session_id':session_id,'promotion_date':'2027-06-01',
        })
        self.assertEqual(allowed.status_code, 201, allowed.get_json())
        track_change = self.client.post('/api/workflows/promotions', json={
            'student_id':ss_student_id,'student_name':'SS Student','to_class':ss3_art_id,
            'session_id':session_id,'promotion_date':'2027-06-01','admin_track_change_authorised':True,
        })
        self.assertEqual(track_change.status_code, 400)

    def test_user_role_cannot_be_invited(self):
        self.login()
        response = self.client.post('/api/users/invite', json={'email': 'new.user@school.test', 'role': 'user'})
        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.get_json()['error'], 'Invalid portal role.')

    def test_portal_directory_backfills_accounts_with_login_only(self):
        auth_id = self.add_account('directory-only@school.test', 'teacher')
        self.login()
        response = self.client.get('/api/admin/portal-accounts?q=directory-only%40school.test')
        self.assertEqual(response.status_code, 200, response.get_json())
        payload = response.get_json()
        self.assertEqual(payload['total'], 1)
        account = payload['items'][0]
        self.assertEqual(account['email'], 'directory-only@school.test')
        self.assertEqual(account['role'], 'teacher')
        self.assertEqual(account['account_status'], 'active')
        self.assertNotEqual(account['id'], auth_id)
        with app.db() as conn:
            record = conn.execute(
                "SELECT data FROM records WHERE entity='User' AND lower(json_extract(data,'$.email'))=?",
                ('directory-only@school.test',),
            ).fetchone()
            self.assertIsNotNone(record)
            self.assertEqual(json.loads(record['data'])['role'], 'teacher')
        updated = self.client.patch(
            f"/api/entities/User/{account['id']}",
            json={'account_status': 'deactivated'},
        )
        self.assertEqual(updated.status_code, 200, updated.get_json())
        with app.db() as conn:
            auth = conn.execute('SELECT account_status FROM auth_users WHERE id=?', (auth_id,)).fetchone()
            self.assertEqual(auth['account_status'], 'deactivated')

    def test_bursary_data_endpoints_load_for_bursar(self):
        self.add_account('bursar@school.test', 'bursar')
        self.login('bursar@school.test', self.password)
        paths = (
            '/api/entities/FeeItem?limit=300',
            '/api/entities/Payment?limit=300',
            '/api/entities/StaffPayment?limit=300',
            '/api/entities/Student?limit=500',
            '/api/entities/StaffProfile?limit=300',
            '/api/academic/sessions',
            '/api/entities/ClassArm?limit=500',
        )
        for path in paths:
            with self.subTest(path=path):
                response = self.client.get(path)
                self.assertEqual(response.status_code, 200, response.get_json())

    def test_academic_calendar_controls_current_period_and_teacher_result_entry(self):
        teacher_email = 'results.teacher@school.test'
        self.add_account(teacher_email, 'teacher')
        with app.db() as conn:
            self.add_record(conn, 'Assignment', {
                'type': 'subject', 'teacher_email': teacher_email,
                'class_arm_id': 'class-a', 'subject_id': 'math',
            })

        self.login()
        created_session = self.client.post('/api/academic/sessions', json={
            'name': '2026/2027', 'starts_on': '2026-09-01', 'ends_on': '2027-07-31',
        })
        self.assertEqual(created_session.status_code, 201, created_session.get_json())
        session_id = created_session.get_json()['id']

        invalid_term = self.client.post(f'/api/academic/sessions/{session_id}/terms', json={
            'name': 'Term 1', 'starts_on': '2026-09-01', 'ends_on': '2026-12-18',
            'holidays': ['2026-12-25'],
        })
        self.assertEqual(invalid_term.status_code, 400, invalid_term.get_json())

        created_term = self.client.post(f'/api/academic/sessions/{session_id}/terms', json={
            'name': 'Term 1', 'starts_on': '2026-09-01', 'ends_on': '2026-12-18',
            'exam_starts_on': '2026-12-07', 'exam_ends_on': '2026-12-17',
            'closing_on': '2026-12-18', 'holidays': ['2026-10-01'],
        })
        self.assertEqual(created_term.status_code, 201, created_term.get_json())
        term_id = created_term.get_json()['id']
        self.assertEqual(created_term.get_json()['name'], 'First Term')

        overlap = self.client.post(f'/api/academic/sessions/{session_id}/terms', json={
            'name': 'Second Term', 'starts_on': '2026-12-18', 'ends_on': '2027-03-20',
        })
        self.assertEqual(overlap.status_code, 409, overlap.get_json())

        activated = self.client.post(f'/api/academic/terms/{term_id}/activate', json={})
        self.assertEqual(activated.status_code, 200, activated.get_json())
        calendar = self.client.get('/api/academic/sessions').get_json()
        current_session = next(row for row in calendar if row['id'] == session_id)
        self.assertTrue(current_session['is_current'])
        self.assertTrue(next(row for row in current_session['terms'] if row['id'] == term_id)['is_active'])
        settings_rows = self.client.get('/api/entities/SchoolSettings?sort=-updated_date').get_json()
        self.assertEqual(settings_rows[0].get('session'), '2026/2027', settings_rows)
        self.assertEqual(settings_rows[0].get('term'), 'First Term', settings_rows)

        result_payload = {
            'student_id': 'student-a', 'student_name': 'Learner A',
            'class_arm_id': 'class-a', 'subject_id': 'math',
            'session': '2026/2027', 'term': 'First Term',
            'ca': 10, 'assignment_score': 5, 'test': 5, 'exam': 30,
            'total': 50, 'grade': 'C', 'teacher_email': teacher_email,
        }
        self.client.post('/api/auth/logout')
        self.login(teacher_email, self.password)
        result = self.client.post('/api/entities/Result', json=result_payload)
        self.assertEqual(result.status_code, 201, result.get_json())
        result_id = result.get_json()['id']

        self.client.post('/api/auth/logout')
        self.login()
        for stage in ('exams', 'closing', 'finished'):
            response = self.client.post(f'/api/academic/terms/{term_id}/status', json={'status': stage})
            self.assertEqual(response.status_code, 200, response.get_json())

        with app.db() as conn:
            settings = json.loads(conn.execute(
                "SELECT data FROM records WHERE entity='SchoolSettings' ORDER BY updated_date DESC LIMIT 1"
            ).fetchone()['data'])
        self.assertEqual(settings['session'], '2026/2027')
        self.assertEqual(settings['term'], '')
        self.client.post('/api/auth/logout')
        self.login(teacher_email, self.password)
        rejected_create = self.client.post('/api/entities/Result', json=result_payload)
        self.assertEqual(rejected_create.status_code, 409, rejected_create.get_json())
        rejected_update = self.client.patch(f'/api/entities/Result/{result_id}', json={'exam': 31})
        self.assertEqual(rejected_update.status_code, 409, rejected_update.get_json())
        rejected_submit = self.client.post(f'/api/workflows/results/{result_id}/submit', json={})
        self.assertEqual(rejected_submit.status_code, 409, rejected_submit.get_json())

    def test_notification_preferences_control_email_dispatch(self):
        user_id = self.add_account('parent@school.test', 'parent')
        self.login('parent@school.test', self.password)
        response = self.client.get('/api/notifications/preferences')
        self.assertEqual(response.status_code, 200)
        defaults = response.get_json()
        self.assertTrue(defaults['email_enabled'])
        self.assertTrue(defaults['categories']['finance'])

        categories = defaults['categories']
        categories['finance'] = False
        response = self.client.put('/api/notifications/preferences', json={
            'email_enabled': True,
            'categories': categories,
        })
        self.assertEqual(response.status_code, 200, response.get_json())

        with patch.object(app, 'send_mail', return_value=(True, None)) as send_mail:
            self.assertTrue(app.notify_user(user_id, 'finance', 'Test', 'Test message'))  # in-app alert is still stored
            send_mail.assert_not_called()
            self.assertTrue(app.notify_user(user_id, 'notices', 'Test', 'Test message'))
            send_mail.assert_called_once_with('parent@school.test', 'Test', 'Test message')

    def test_push_preferences_are_opt_in_and_control_push_dispatch(self):
        user_id = self.add_account('push-parent@school.test', 'parent')
        self.login('push-parent@school.test', self.password)
        defaults = self.client.get('/api/notifications/preferences').get_json()
        self.assertTrue(all(value is False for value in defaults['push_categories'].values()))

        push_categories = defaults['push_categories']
        push_categories['finance'] = True
        response = self.client.put('/api/notifications/preferences', json={
            'email_enabled': True,
            'categories': defaults['categories'],
            'push_categories': push_categories,
        })
        self.assertEqual(response.status_code, 200, response.get_json())

        with patch.object(app, 'send_push_notification') as send_push:
            with patch.object(app, 'send_mail', return_value=(True, None)):
                app.notify_user(user_id, 'finance', 'Fee update', 'Sensitive details')
                app.notify_user(user_id, 'notices', 'School notice', 'New notice')
        send_push.assert_called_once()
        self.assertEqual(send_push.call_args.args[:3], (user_id, 'finance', 'Fee update'))

    def test_push_subscription_is_owned_by_the_signed_in_user(self):
        self.add_account('push-device@school.test', 'parent')
        self.login('push-device@school.test', self.password)
        endpoint = 'https://fcm.googleapis.com/fcm/send/device-token'
        subscription = {
            'endpoint': endpoint,
            'keys': {'p256dh': 'A' * 87, 'auth': 'B' * 22},
        }
        with patch.dict(os.environ, {
            'VAPID_PUBLIC_KEY': 'C' * 87,
            'VAPID_PRIVATE_KEY': 'test-private-key',
            'VAPID_SUBJECT': 'mailto:admin@school.test',
        }):
            malformed = self.client.post('/api/push/subscriptions', json={'subscription': {
                'endpoint': endpoint,
                'keys': {'p256dh': 'A' * 86, 'auth': 'B' * 22},
            }})
            self.assertEqual(malformed.status_code, 400)
            saved = self.client.post('/api/push/subscriptions', json={'subscription': subscription})
            self.assertEqual(saved.status_code, 200, saved.get_json())
            status = self.client.post('/api/push/subscriptions/status', json={'endpoint': endpoint})
            self.assertTrue(status.get_json()['subscribed'])
            removed = self.client.delete('/api/push/subscriptions', json={'endpoint': endpoint})
            self.assertTrue(removed.get_json()['removed'])
            self.assertFalse(self.client.post('/api/push/subscriptions/status', json={'endpoint': endpoint}).get_json()['subscribed'])

    def test_push_subscriptions_reject_untrusted_endpoint_hosts(self):
        self.login()
        with patch.dict(os.environ, {
            'VAPID_PUBLIC_KEY': 'C' * 87,
            'VAPID_PRIVATE_KEY': 'test-private-key',
            'VAPID_SUBJECT': 'mailto:admin@school.test',
        }):
            response = self.client.post('/api/push/subscriptions', json={'subscription': {
                'endpoint': 'https://127.0.0.1/admin',
                'keys': {'p256dh': 'A' * 87, 'auth': 'B' * 22},
            }})
        self.assertEqual(response.status_code, 400)

    def test_passkey_options_require_user_verification_and_challenges_are_one_time(self):
        user_id = self.add_account('passkey@school.test', 'parent')
        self.login('passkey@school.test', self.password)
        response = self.client.post('/api/auth/passkeys/registration/options', json={})
        self.assertEqual(response.status_code, 200, response.get_json())
        payload = response.get_json()
        self.assertEqual(payload['options']['authenticatorSelection']['userVerification'], 'required')
        self.assertEqual(payload['options']['authenticatorSelection']['residentKey'], 'required')
        challenge = app.consume_passkey_challenge(payload['challenge_id'], 'registration', user_id)
        self.assertIsNotNone(challenge)
        self.assertIsNone(app.consume_passkey_challenge(payload['challenge_id'], 'registration', user_id))

    def test_passkey_authentication_challenges_expire_after_first_use(self):
        response = self.client.post('/api/auth/passkeys/authentication/options', json={})
        self.assertEqual(response.status_code, 200, response.get_json())
        payload = response.get_json()
        self.assertEqual(payload['options']['userVerification'], 'required')
        self.assertIsNotNone(app.consume_passkey_challenge(payload['challenge_id'], 'authentication'))
        self.assertIsNone(app.consume_passkey_challenge(payload['challenge_id'], 'authentication'))

    def test_registered_passkey_signs_in_without_password(self):
        user_id = self.add_account('passkey-login@school.test', 'parent')
        self.login('passkey-login@school.test', self.password)
        registration = self.client.post('/api/auth/passkeys/registration/options', json={}).get_json()
        credential_id = app._b64url_encode(b'test-passkey-id')
        fake_credential = {
            'id': credential_id,
            'rawId': credential_id,
            'type': 'public-key',
            'response': {'clientDataJSON': 'AA', 'attestationObject': 'AA', 'transports': ['internal']},
            'clientExtensionResults': {},
        }
        with patch.object(app, 'verify_registration_response', return_value=SimpleNamespace(
            credential_id=b'test-passkey-id',
            credential_public_key=b'test-public-key',
            sign_count=0,
        )):
            saved = self.client.post('/api/auth/passkeys/registration/verify', json={
                'challenge_id': registration['challenge_id'],
                'credential': fake_credential,
            })
        self.assertEqual(saved.status_code, 200, saved.get_json())

        self.client.post('/api/auth/logout', json={})
        authentication = self.client.post('/api/auth/passkeys/authentication/options', json={}).get_json()
        fake_credential['response'] = {
            'clientDataJSON': 'AA',
            'authenticatorData': 'AA',
            'signature': 'AA',
            'userHandle': app._b64url_encode(user_id.encode()),
        }
        with patch.object(app, 'verify_authentication_response', return_value=SimpleNamespace(new_sign_count=1)):
            signed_in = self.client.post('/api/auth/passkeys/authentication/verify', json={
                'challenge_id': authentication['challenge_id'],
                'credential': fake_credential,
            })
        self.assertEqual(signed_in.status_code, 200, signed_in.get_json())
        self.assertEqual(signed_in.get_json()['user']['email'], 'passkey-login@school.test')

    def test_passkey_sign_in_keeps_privileged_email_verification(self):
        self.login('principal@school.test', self.password)
        registration = self.client.post('/api/auth/passkeys/registration/options', json={}).get_json()
        credential_id = app._b64url_encode(b'principal-passkey')
        fake_credential = {
            'id': credential_id,
            'rawId': credential_id,
            'type': 'public-key',
            'response': {'clientDataJSON': 'AA', 'attestationObject': 'AA'},
            'clientExtensionResults': {},
        }
        with patch.object(app, 'verify_registration_response', return_value=SimpleNamespace(
            credential_id=b'principal-passkey',
            credential_public_key=b'principal-public-key',
            sign_count=0,
        )):
            self.assertEqual(self.client.post('/api/auth/passkeys/registration/verify', json={
                'challenge_id': registration['challenge_id'],
                'credential': fake_credential,
            }).status_code, 200)

        self.client.post('/api/auth/logout', json={})
        authentication = self.client.post('/api/auth/passkeys/authentication/options', json={}).get_json()
        fake_credential['response'] = {
            'clientDataJSON': 'AA',
            'authenticatorData': 'AA',
            'signature': 'AA',
        }
        with patch.object(app, 'verify_authentication_response', return_value=SimpleNamespace(new_sign_count=1)):
            with patch.object(app, 'send_mail', return_value=(True, None)) as send_mail:
                challenge = self.client.post('/api/auth/passkeys/authentication/verify', json={
                    'challenge_id': authentication['challenge_id'],
                    'credential': fake_credential,
                })
                self.assertTrue(challenge.get_json()['mfa_required'])
                code = re.findall(r'(?<!\d)\d{6}(?!\d)', send_mail.call_args.args[2])[0]
                verified = self.client.post('/api/auth/mfa/verify', json={
                    'challenge_id': challenge.get_json()['challenge_id'],
                    'code': code,
                })
        self.assertEqual(verified.status_code, 200, verified.get_json())

    def test_approval_request_notifies_principal_with_configured_email(self):
        self.add_account('bursar@school.test', 'bursar')
        self.login('bursar@school.test', self.password)
        with patch.object(app, 'send_mail', return_value=(True, None)) as send_mail:
            response = self.client.post('/api/approvals', json={
                'kind': 'fee_change',
                'payload': {'operation': 'create', 'name': 'Test fee', 'amount': 100},
            })
        self.assertEqual(response.status_code, 201, response.get_json())
        self.assertEqual(send_mail.call_count, 2)
        recipients = {call.args[0] for call in send_mail.call_args_list}
        self.assertEqual(recipients, {'principal@school.test', 'admin@school.local'})

    def test_notification_preferences_still_load_when_saved_email_config_cannot_decrypt(self):
        self.login('principal@school.test', self.password)
        with patch.object(app, 'smtp_config', side_effect=RuntimeError('Saved email provider settings cannot be decrypted')):
            response = self.client.get('/api/notifications/preferences')
        self.assertEqual(response.status_code, 200, response.get_json())
        self.assertFalse(response.get_json()['email_configured'])
        self.assertTrue(response.get_json()['email_enabled'])

    def test_notifications_are_stored_in_app_even_when_email_is_disabled(self):
        user_id = self.add_account('notify@school.test', 'principal')
        with app.db() as conn:
            conn.execute('INSERT INTO notification_preferences(user_id,email_enabled,preferences_json,updated_at) VALUES(?,?,?,?)',
                         (user_id, 0, json.dumps(app.DEFAULT_NOTIFICATION_PREFERENCES), app.now()))
        with patch.object(app, 'send_mail') as send_mail:
            app.notify_user(user_id, 'approvals', 'Approval needed', 'Please review this item.')
        send_mail.assert_not_called()
        with app.db() as conn:
            row = conn.execute('SELECT subject,read_at FROM in_app_notifications WHERE user_id=?', (user_id,)).fetchone()
        self.assertIsNotNone(row)
        self.assertEqual(row['subject'], 'Approval needed')
        self.assertIsNone(row['read_at'])

    def test_in_app_notification_inbox_can_mark_items_read(self):
        user_id = self.add_account('inbox@school.test', 'principal')
        with patch.object(app, 'send_mail', return_value=(True, None)):
            app.notify_user(user_id, 'approvals', 'Please review', 'A school item needs your attention.')
        self.login('inbox@school.test', self.password)
        response = self.client.get('/api/notifications')
        self.assertEqual(response.status_code, 200, response.get_json())
        self.assertEqual(response.get_json()['unread_count'], 1)
        notification_id = response.get_json()['items'][0]['id']
        marked = self.client.post(f'/api/notifications/{notification_id}/read', json={})
        self.assertEqual(marked.status_code, 200, marked.get_json())
        self.assertEqual(self.client.get('/api/notifications').get_json()['unread_count'], 0)

    def test_primary_admin_can_grant_additional_parent_portal_in_account_directory(self):
        staff_id = self.add_account('portal-staff@school.test', 'teacher')
        with app.db() as conn:
            record_id = self.add_record(conn, 'User', {'email':'portal-staff@school.test','role':'teacher','account_status':'active'})
        self.login()
        grant = self.client.put(f'/api/admin/portal-accounts/{staff_id}/portal-roles', json={'roles':['parent']})
        self.assertEqual(grant.status_code, 200, grant.get_json())
        directory = self.client.get('/api/admin/portal-accounts?q=portal-staff%40school.test')
        self.assertEqual(directory.status_code, 200, directory.get_json())
        account = next(item for item in directory.get_json()['items'] if item['id'] == record_id)
        self.assertEqual(account['granted_portal_roles'], ['parent'])

    def test_staff_can_switch_between_primary_and_additional_parent_portal(self):
        staff_id = self.add_account('staff-parent@school.test', 'principal')
        with app.db() as conn:
            self.add_record(conn, 'Student', {'full_name':'Linked Child','guardian_email':'staff-parent@school.test'})
            self.add_record(conn, 'Assignment', {'teacher_email':'staff-parent@school.test','type':'subject'})
            conn.execute('INSERT INTO user_portal_roles(id,user_id,portal_role,granted_by,granted_at) VALUES(?,?,?,?,?)',
                         (str(uuid.uuid4()), staff_id, 'parent', 'primary-admin', app.now()))
        self.login('staff-parent@school.test', self.password)
        me = self.client.get('/api/auth/me').get_json()
        self.assertIn('principal', me['available_portal_roles'])
        self.assertIn('parent', me['available_portal_roles'])
        self.assertIn('teacher', me['available_portal_roles'])
        teacher_switch = self.client.post('/api/auth/portal-role', json={'role':'teacher'})
        self.assertEqual(teacher_switch.status_code, 200, teacher_switch.get_json())
        switched = self.client.post('/api/auth/portal-role', json={'role':'parent'})
        self.assertEqual(switched.status_code, 200, switched.get_json())
        self.assertEqual(self.client.get('/api/auth/me').get_json()['role'], 'parent')
        switched_back = self.client.post('/api/auth/portal-role', json={'role':'principal'})
        self.assertEqual(switched_back.status_code, 200, switched_back.get_json())
        self.assertEqual(self.client.get('/api/auth/me').get_json()['primary_role'], 'principal')

    def test_staff_parent_portal_lists_only_explicitly_linked_children(self):
        email = 'class-teacher-parent@school.test'
        teacher_id = self.add_account(email, 'teacher')
        with app.db() as conn:
            linked_id = self.add_record(conn, 'Student', {
                'full_name': 'Linked Child', 'class_arm_id': 'class-a',
                'guardian_email': email,
            })
            roster_id = self.add_record(conn, 'Student', {
                'full_name': 'Class Student', 'class_arm_id': 'class-a',
                'user_email': email, 'guardian_email': 'another-guardian@school.test',
            })
            self.add_record(conn, 'Assignment', {
                'type': 'form', 'teacher_email': email,
                'class_arm_id': 'class-a', 'class_arm_name': 'Class A',
            })
            conn.execute(
                'INSERT INTO user_portal_roles(id,user_id,portal_role,granted_by,granted_at) VALUES(?,?,?,?,?)',
                (str(uuid.uuid4()), teacher_id, 'parent', 'primary-admin', app.now()),
            )
        self.login(email, self.password)
        teacher_view = self.client.get('/api/entities/Student')
        self.assertIn(roster_id, {row['id'] for row in teacher_view.get_json()})
        denied = self.client.get('/api/parent/children')
        self.assertEqual(denied.status_code, 403)
        switched = self.client.post('/api/auth/portal-role', json={'role': 'parent'})
        self.assertEqual(switched.status_code, 200, switched.get_json())
        children = self.client.get('/api/parent/children')
        self.assertEqual(children.status_code, 200, children.get_json())
        self.assertEqual({row['id'] for row in children.get_json()}, {linked_id})
        visible_students = self.client.get('/api/entities/Student')
        self.assertEqual({row['id'] for row in visible_students.get_json()}, {linked_id})

    def test_student_account_cannot_read_records_linked_only_as_guardian(self):
        email = 'student@school.test'
        self.add_account(email, 'student')
        with app.db() as conn:
            own_id = self.add_record(conn, 'Student', {'full_name': 'Own Record', 'user_email': email})
            guardian_only_id = self.add_record(conn, 'Student', {
                'full_name': 'Guardian-linked Record', 'guardian_email': email,
                'user_email': 'other-student@school.test',
            })
        self.login(email, self.password)
        visible = self.client.get('/api/entities/Student')
        self.assertEqual(visible.status_code, 200, visible.get_json())
        self.assertEqual({row['id'] for row in visible.get_json()}, {own_id})
        self.assertNotIn(guardian_only_id, {row['id'] for row in visible.get_json()})

    def test_timetable_settings_and_server_side_conflict_validation(self):
        teacher_id = self.add_account('teacher-a@school.test', 'teacher')
        parent_id = self.add_account('guardian-a@school.test', 'parent')
        self.login()
        with app.db() as conn:
            self.add_record(conn, 'Student', {
                'full_name': 'Class A Learner', 'class_arm_id': 'class-a',
                'class_arm_name': 'Class-a', 'guardian_email': 'guardian-a@school.test',
            })
        settings = {
            'school_name': 'Test School',
            'school_opening_time': '08:00',
            'school_closing_time': '16:00',
            'lesson_duration_minutes': 40,
            'break_enabled': True,
            'break_name': 'Morning Break',
            'break_start_time': '10:00',
            'break_end_time': '10:30',
        }
        saved_settings = self.client.post('/api/entities/SchoolSettings', json=settings)
        self.assertEqual(saved_settings.status_code, 201, saved_settings.get_json())

        def create_lesson(class_id, teacher_email, room, start, end):
            return self.client.post('/api/entities/TimetableEntry', json={
                'class_arm_id': class_id,
                'class_arm_name': class_id.title(),
                'subject_id': 'math',
                'subject_name': 'Mathematics',
                'teacher_email': teacher_email,
                'day': 'Monday',
                'start_time': start,
                'end_time': end,
                'room': room,
            })

        bulk_conflict = self.client.post('/api/entities/TimetableEntry/bulk', json={'rows': [
            {'class_arm_id': 'class-b', 'class_arm_name': 'Class B', 'subject_id': 'math', 'subject_name': 'Mathematics', 'teacher_email': 'teacher-b@school.test', 'day': 'Monday', 'start_time': '08:40', 'end_time': '09:20', 'room': 'Room 2'},
            {'class_arm_id': 'class-b', 'class_arm_name': 'Class B', 'subject_id': 'science', 'subject_name': 'Science', 'teacher_email': 'teacher-c@school.test', 'day': 'Monday', 'start_time': '09:00', 'end_time': '09:40', 'room': 'Room 3'},
        ]})
        self.assertEqual(bulk_conflict.status_code, 409, bulk_conflict.get_json())
        with app.db() as conn:
            self.assertEqual(conn.execute("SELECT COUNT(*) AS n FROM records WHERE entity='TimetableEntry'").fetchone()['n'], 0)

        created = create_lesson('class-a', 'teacher-a@school.test', 'Room 1', '09:00', '09:40')
        self.assertEqual(created.status_code, 201, created.get_json())
        with app.db() as conn:
            notified_users = {
                row['user_id'] for row in conn.execute(
                    "SELECT user_id FROM in_app_notifications WHERE subject IN ('Timetable updated','Class timetable updated')"
                ).fetchall()
            }
        self.assertIn(teacher_id, notified_users)
        self.assertIn(parent_id, notified_users)
        self.assertEqual(create_lesson('class-a', 'teacher-b@school.test', 'Room 2', '09:20', '10:00').status_code, 409)
        self.assertEqual(create_lesson('class-b', 'teacher-a@school.test', 'Room 2', '09:20', '10:00').status_code, 409)
        self.assertEqual(create_lesson('class-b', 'teacher-b@school.test', 'room 1', '09:20', '10:00').status_code, 409)
        self.assertEqual(create_lesson('class-b', 'teacher-b@school.test', 'Room 3', '10:00', '10:40').status_code, 409)
        self.assertEqual(create_lesson('class-b', 'teacher-b@school.test', 'Room 3', '07:20', '08:00').status_code, 409)

        settings_id = saved_settings.get_json()['id']
        invalid_change = self.client.patch(f'/api/entities/SchoolSettings/{settings_id}', json={
            'break_start_time': '09:20', 'break_end_time': '09:50',
        })
        self.assertEqual(invalid_change.status_code, 400, invalid_change.get_json())

    def test_linked_parent_can_read_timetable_when_school_fees_are_unpaid(self):
        parent_email = 'unpaid-parent@school.test'
        self.add_account(parent_email, 'parent')
        with app.db() as conn:
            self.add_record(conn, 'Student', {
                'full_name': 'Learner with a timetable',
                'guardian_email': parent_email,
                'class_arm_id': 'class-a',
                'class_arm_name': 'Class A',
                'level': 'JSS1',
            })
            self.add_record(conn, 'SchoolSettings', {'session': '2026/2027', 'term': 'First Term'})
            self.add_record(conn, 'FeeItem', {
                'name': 'School fees',
                'amount': 100,
                'category': 'school_fee',
                'session': '2026/2027',
                'term': 'First Term',
                'level': 'JSS1',
            })
            lesson_id = self.add_record(conn, 'TimetableEntry', {
                'class_arm_id': 'class-a',
                'class_arm_name': 'Class A',
                'subject_id': 'math',
                'subject_name': 'Mathematics',
                'day': 'Monday',
                'start_time': '09:00',
                'end_time': '09:40',
            })

        self.login(parent_email, self.password)
        lessons = self.client.get('/api/entities/TimetableEntry')
        self.assertEqual(lessons.status_code, 200, lessons.get_json())
        self.assertEqual([lesson['id'] for lesson in lessons.get_json()], [lesson_id])

    def test_class_arm_reassignment_records_transfer_history_for_student(self):
        student_email = 'transferred-student@school.test'
        self.add_account(student_email, 'student')
        with app.db() as conn:
            source_id = self.add_record(conn, 'ClassArm', {'display_name': 'JSS1 Blue', 'level': 'JSS1', 'active': True})
            target_id = self.add_record(conn, 'ClassArm', {'display_name': 'JSS1 Red', 'level': 'JSS1', 'active': True})
            student_id = self.add_record(conn, 'Student', {
                'full_name': 'Transferred Learner', 'admission_no': 'SCH-100',
                'user_email': student_email, 'level': 'JSS1',
                'class_arm_id': source_id, 'class_arm_name': 'JSS1 Blue',
            })
        self.login()
        invalid_date = self.client.post(f'/api/class-arms/{source_id}/reassign-delete', json={
            'target_class_arm_id': target_id, 'transfer_date': '30/11/2026',
        })
        self.assertEqual(invalid_date.status_code, 400, invalid_date.get_json())
        response = self.client.post(f'/api/class-arms/{source_id}/reassign-delete', json={
            'target_class_arm_id': target_id, 'transfer_date': '2026-11-30',
            'reason': 'Class-size balancing',
        })
        self.assertEqual(response.status_code, 200, response.get_json())
        self.assertEqual(response.get_json()['students_reassigned'], 1)
        with app.db() as conn:
            history = conn.execute('SELECT * FROM student_transfer_history WHERE student_id=?', (student_id,)).fetchall()
            updated = json.loads(conn.execute('SELECT data FROM records WHERE id=?', (student_id,)).fetchone()['data'])
        self.assertEqual(len(history), 1)
        self.assertEqual(history[0]['from_class'], 'JSS1 Blue')
        self.assertEqual(history[0]['to_class'], 'JSS1 Red')
        self.assertEqual(history[0]['reason'], 'Class-size balancing')
        self.assertEqual(updated['class_arm_id'], target_id)
        self.client.post('/api/auth/logout')
        self.login(student_email, self.password)
        student_history = self.client.get('/api/workflows/transfers/mine')
        self.assertEqual(student_history.status_code, 200, student_history.get_json())
        self.assertEqual([row['id'] for row in student_history.get_json()], [history[0]['id']])

    def test_primary_admin_role_update_does_not_fail_when_email_config_is_broken(self):
        target_id = self.add_account('role-change@school.test', 'teacher')
        with app.db() as conn:
            record_id = self.add_record(conn, 'User', {'email':'role-change@school.test','role':'teacher','account_status':'active'})
        self.login()
        with patch.object(app, 'smtp_config', side_effect=RuntimeError('bad encrypted config')):
            response = self.client.patch(f'/api/entities/User/{record_id}', json={'role':'principal'})
        self.assertEqual(response.status_code, 200, response.get_json())
        with app.db() as conn:
            account = conn.execute('SELECT role FROM auth_users WHERE id=?', (target_id,)).fetchone()
        self.assertEqual(account['role'], 'principal')

    def test_school_logo_upload_is_publicly_readable(self):
        filename = f'test-logo-{uuid.uuid4().hex}.png'
        path = app.UPLOAD_DIR / filename
        app.UPLOAD_DIR.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b'local-logo-test')
        try:
            with app.db() as conn:
                self.add_record(conn, 'SchoolSettings', {'school_logo': f'/uploads/{filename}'})
            response = self.client.get(f'/uploads/{filename}')
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.data, b'local-logo-test')
            response.close()
        finally:
            path.unlink(missing_ok=True)

    def test_public_image_upload_validates_decoded_image_content(self):
        self.login()
        invalid=self.client.post('/api/admin/public-site/images',data={
            'file':(io.BytesIO(b'not an image'),'photo.png'),
        },content_type='multipart/form-data')
        self.assertEqual(invalid.status_code,400)

        image=io.BytesIO()
        Image.new('RGB',(1,1),(255,255,255)).save(image,format='PNG')
        image.seek(0)
        uploaded=self.client.post('/api/admin/public-site/images',data={
            'file':(image,'school.png'),
        },content_type='multipart/form-data')
        self.assertEqual(uploaded.status_code,201,uploaded.get_json())
        stored_path=app.UPLOAD_DIR/Path(uploaded.get_json()['file_uri']).name
        self.assertTrue(stored_path.is_file())
        stored_path.unlink(missing_ok=True)

    def test_branded_email_includes_school_details_and_inline_logo(self):
        logo_name = f'test-email-logo-{uuid.uuid4().hex}.png'
        logo_path = app.UPLOAD_DIR / logo_name
        logo_path.write_bytes(b'local-logo-test')
        try:
            message = app.branded_email_message(
                'family@school.test',
                'Portal invitation',
                'Welcome to Example School.\n\n<script>alert(1)</script>\n\nActivate your account: https://school.test/register?token=abc',
                {
                    'SCHOOL_NAME': 'Example School',
                    'SCHOOL_LOGO': f'/uploads/{logo_name}',
                    'SCHOOL_ADDRESS': '1 School Road',
                    'SCHOOL_PHONE': '08000000000',
                    'SCHOOL_EMAIL': 'office@school.test',
                    'SMTP_FROM': 'office@school.test',
                },
                action_label='Access your school portal',
            )
            rendered = message.as_string()
            html_content = next(part.get_content() for part in message.walk() if part.get_content_type() == 'text/html')
            self.assertIn('Example School · Official School Communication', html_content)
            self.assertIn('1 School Road · 08000000000 · office@school.test', html_content)
            self.assertIn('Content-ID: <school-logo>', rendered)
            self.assertIn('Access your school portal', html_content)
            self.assertIn('https://school.test/register?token=abc', html_content)
            self.assertNotIn('<script>', html_content)
            self.assertIn('&lt;script&gt;', html_content)
            text_content = next(part.get_content() for part in message.walk() if part.get_content_type() == 'text/plain')
            self.assertIn('Welcome to Example School.', text_content)
            self.assertEqual(message['From'], 'Example School <office@school.test>')
        finally:
            logo_path.unlink(missing_ok=True)

    def test_admin_test_email_uses_saved_branding_and_records_delivery(self):
        with app.db() as conn:
            self.add_record(conn, 'SchoolSettings', {
                'school_name': 'Example School',
                'public_base_url': 'https://school.test',
            })
        self.login()
        self.configure_smtp()
        with patch.dict(os.environ, {'PUBLIC_BASE_URL': ''}), patch.object(app.smtplib, 'SMTP') as smtp:
            server = smtp.return_value.__enter__.return_value
            server.send_message.return_value = {}
            response = self.client.post('/api/admin/email-test', json={'email': 'office@school.test'})
        self.assertEqual(response.status_code, 200, response.get_json())
        sent_message = server.send_message.call_args.args[0]
        self.assertEqual(sent_message['From'], 'Example School <office@school.test>')
        self.assertIn('https://school.test/login', sent_message.get_body(preferencelist=('plain',)).get_content())
        with app.db() as conn:
            log = conn.execute('SELECT recipient,subject,status,error FROM email_delivery_logs ORDER BY created_at DESC LIMIT 1').fetchone()
        self.assertEqual(log['recipient'], 'office@school.test')
        self.assertEqual(log['status'], 'sent')
        self.assertIsNone(log['error'])
        self.assertEqual(self.client.get('/api/admin/email-deliveries').status_code, 200)

        self.client.post('/api/auth/logout')
        self.login('principal@school.test', self.password)
        self.assertEqual(self.client.get('/api/admin/email-deliveries').status_code, 403)

    def test_admin_test_email_exposes_smtp_failure_in_delivery_history(self):
        with app.db() as conn:
            self.add_record(conn, 'SchoolSettings', {
                'school_name': 'Example School',
                'public_base_url': 'https://school.test',
            })
        self.login()
        self.configure_smtp()
        with patch.dict(os.environ, {'PUBLIC_BASE_URL': ''}), patch.object(app.smtplib, 'SMTP') as smtp:
            smtp.return_value.__enter__.return_value.send_message.side_effect = RuntimeError('relay rejected')
            response = self.client.post('/api/admin/email-test', json={'email': 'office@school.test'})
        self.assertEqual(response.status_code, 502)
        self.assertIn('relay rejected', response.get_json()['error'])
        delivery = self.client.get('/api/admin/email-deliveries').get_json()[0]
        self.assertEqual(delivery['status'], 'failed')
        self.assertIn('relay rejected', delivery['error'])

    def test_smtp_recipient_rejection_is_logged_as_failure(self):
        with app.db() as conn:
            self.add_record(conn, 'SchoolSettings', {
                'school_name': 'Example School',
                'public_base_url': 'https://school.test',
            })
        self.login()
        self.configure_smtp()
        with patch.dict(os.environ, {'PUBLIC_BASE_URL': ''}), patch.object(app.smtplib, 'SMTP') as smtp:
            smtp.return_value.__enter__.return_value.send_message.return_value = {
                'office@school.test': (550, b'recipient rejected'),
            }
            response = self.client.post('/api/admin/email-test', json={'email': 'office@school.test'})
        self.assertEqual(response.status_code, 502)
        delivery = self.client.get('/api/admin/email-deliveries').get_json()[0]
        self.assertEqual(delivery['status'], 'failed')
        self.assertIn('recipient rejected', delivery['error'])

    def test_email_provider_credentials_are_encrypted_and_admin_only(self):
        self.login()
        response = self.client.put('/api/admin/email-settings', json={
            'provider': 'brevo',
            'sender_email': 'office@school.test',
            'brevo_api_key': 'test-brevo-secret',
        })
        self.assertEqual(response.status_code, 200, response.get_json())
        settings = self.client.get('/api/admin/email-settings')
        self.assertEqual(settings.status_code, 200)
        self.assertTrue(settings.get_json()['has_brevo_api_key'])
        self.assertNotIn('test-brevo-secret', settings.get_data(as_text=True))
        with app.db() as conn:
            encrypted = conn.execute('SELECT config_encrypted FROM email_provider_config WHERE id=1').fetchone()[0]
            self.assertNotIn('test-brevo-secret', encrypted)
            settings_id = self.add_record(conn, 'SchoolSettings', {
                'school_name': 'Example School',
                'smtp_password': 'legacy-secret',
            })
        self.assertNotIn('legacy-secret', self.client.get('/api/entities/SchoolSettings').get_data(as_text=True))
        rejected_legacy_write = self.client.patch(
            f'/api/entities/SchoolSettings/{settings_id}',
            json={'smtp_password': 'new-legacy-secret'},
        )
        self.assertEqual(rejected_legacy_write.status_code, 400)
        self.client.post('/api/auth/logout')
        self.login('principal@school.test', self.password)
        self.assertEqual(self.client.get('/api/admin/email-settings').status_code, 403)

    def test_admin_can_reset_unreadable_email_settings_without_deleting_delivery_history(self):
        self.login()
        with app.db() as conn:
            conn.execute(
                'INSERT INTO email_provider_config(id,config_encrypted,updated_at,updated_by) VALUES(1,?,?,?)',
                ('unreadable-encrypted-config', app.now(), 'admin-user'),
            )
            conn.execute(
                'INSERT INTO email_delivery_logs(id,recipient,subject,status,error,actor_user_id,created_at) VALUES(?,?,?,?,?,?,?)',
                (str(uuid.uuid4()), 'family@school.test', 'Previous message', 'sent', None, 'admin-user', app.now()),
            )
        unreadable = self.client.get('/api/admin/email-settings')
        self.assertEqual(unreadable.status_code, 409)
        self.assertIn('Restore the original SECRET_KEY', unreadable.get_json()['error'])
        self.assertIn('reset the saved settings', unreadable.get_json()['error'])
        save = self.client.put('/api/admin/email-settings', json={
            'provider': 'brevo',
            'sender_email': 'office@school.test',
            'brevo_api_key': 'replacement-key',
        })
        self.assertEqual(save.status_code, 409)
        email_test = self.client.post('/api/admin/email-test', json={'email': 'office@school.test'})
        self.assertEqual(email_test.status_code, 409)
        response = self.client.delete('/api/admin/email-settings')
        self.assertEqual(response.status_code, 200, response.get_json())
        self.assertEqual(self.client.get('/api/admin/email-settings').status_code, 200)
        with app.db() as conn:
            config_count = conn.execute('SELECT COUNT(*) AS count FROM email_provider_config').fetchone()['count']
            delivery_count = conn.execute('SELECT COUNT(*) AS count FROM email_delivery_logs').fetchone()['count']
        self.assertEqual(config_count, 0)
        self.assertEqual(delivery_count, 1)

        self.client.post('/api/auth/logout')
        self.login('principal@school.test', self.password)
        forbidden = self.client.delete('/api/admin/email-settings')
        self.assertEqual(forbidden.status_code, 403, forbidden.get_json())

    def test_existing_smtp_settings_are_migrated_out_of_school_settings(self):
        with app.db() as conn:
            self.add_record(conn, 'SchoolSettings', {
                'school_name': 'Example School',
                'smtp_host': 'smtp.school.test',
                'smtp_user': 'office@school.test',
                'smtp_password': 'legacy-smtp-secret',
                'smtp_from': 'office@school.test',
            })
        app.init_db()
        with app.db() as conn:
            settings = json.loads(conn.execute("SELECT data FROM records WHERE entity='SchoolSettings'").fetchone()[0])
            encrypted = conn.execute('SELECT config_encrypted FROM email_provider_config WHERE id=1').fetchone()[0]
        self.assertNotIn('smtp_password', settings)
        self.assertNotIn('legacy-smtp-secret', encrypted)
        migrated = app._email_config_cipher().decrypt(encrypted.encode()).decode()
        self.assertIn('legacy-smtp-secret', migrated)
        self.assertEqual(app.smtp_config()['SMTP_FROM'], 'office@school.test')

    def test_brevo_and_resend_api_delivery(self):
        self.login()
        for provider, key, credential in (
            ('brevo', 'brevo_api_key', 'test-brevo-secret'),
            ('resend', 'resend_api_key', 'test-resend-secret'),
        ):
            with self.subTest(provider=provider):
                response = self.client.put('/api/admin/email-settings', json={
                    'provider': provider,
                    'sender_email': 'office@school.test',
                    key: credential,
                })
                self.assertEqual(response.status_code, 200, response.get_json())
                with patch.object(app, '_provider_http_request', return_value=b'{}') as http_request:
                    sent, error = app.send_mail('family@school.test', 'Test subject', 'Test body')
                self.assertTrue(sent, error)
                self.assertEqual(http_request.call_args.args[0], (
                    'https://api.brevo.com/v3/smtp/email' if provider == 'brevo' else 'https://api.resend.com/emails'
                ))
                self.assertIn(credential, repr(http_request.call_args.args[2]))
                self.assertIn('Test body', http_request.call_args.args[1].decode())

    def test_gmail_api_refreshes_oauth_token_and_sends_message(self):
        self.login()
        response = self.client.put('/api/admin/email-settings', json={
            'provider': 'gmail',
            'sender_email': 'office@school.test',
            'gmail_client_id': 'test-client-id',
            'gmail_client_secret': 'test-client-secret',
            'gmail_refresh_token': 'test-refresh-token',
        })
        self.assertEqual(response.status_code, 200, response.get_json())
        with patch.object(app, '_provider_http_request', side_effect=(b'{"access_token":"short-lived-token"}', b'{}')) as http_request:
            sent, error = app.send_mail('family@school.test', 'Test subject', 'Test body')
        self.assertTrue(sent, error)
        self.assertEqual(http_request.call_args_list[0].args[0], 'https://oauth2.googleapis.com/token')
        self.assertEqual(http_request.call_args_list[1].args[0], 'https://gmail.googleapis.com/gmail/v1/users/me/messages/send')
        self.assertIn('short-lived-token', http_request.call_args_list[1].args[2]['Authorization'])

    def test_public_url_validation_requires_https_in_production(self):
        with patch.dict(os.environ, {'APP_ENV': 'production'}):
            self.assertIsNone(app.validate_public_base_url('https://school.test'))
            self.assertIn('HTTPS', app.validate_public_base_url('http://school.test'))
            self.assertIsNotNone(app.validate_public_base_url('https://school.test/portal'))

    def test_external_results_url_validation(self):
        self.assertIsNone(app.validate_external_results_url(''))
        self.assertIsNone(app.validate_external_results_url('https://results.example.com/check'))
        self.assertIsNone(app.validate_external_results_url('http://results.example.com/check?session=2026'))
        self.assertIsNotNone(app.validate_external_results_url('ftp://results.example.com/check'))
        self.assertIsNotNone(app.validate_external_results_url('https://results.example.com/check#student'))

    def test_tutoring_settings_validation(self):
        self.assertIsNone(app.validate_entity('SchoolSettings', {
            'tutoring_enabled': True,
            'tutoring_default_commission_percent': 12.5,
            'tutoring_min_lesson_fee': 1000,
            'tutoring_max_lesson_fee': 5000,
            'tutoring_price_rules': [{'subject':'Mathematics','class_name':'JSS 1A','teaching_mode':'online','arrangement':'individual','pricing_type':'range','min_fee':1000,'max_fee':5000}],
        }))
        self.assertIn('commission', app.validate_entity('SchoolSettings', {
            'tutoring_default_commission_percent': 101,
        }))
        self.assertIn('Minimum tutoring fee', app.validate_entity('SchoolSettings', {
            'tutoring_min_lesson_fee': 6000,
            'tutoring_max_lesson_fee': 5000,
        }))

    def test_unrelated_school_settings_changes_do_not_send_timetable_notifications(self):
        self.login()
        with app.db() as conn:
            settings_id=self.add_record(conn,'SchoolSettings',{
                'school_name':'Example School','school_opening_time':'08:00','school_closing_time':'16:00',
                'lesson_duration_minutes':40,'break_enabled':False,
            })
        with patch.object(app,'notify_timetable_configuration_change') as notify_timetable:
            response=self.client.patch(f'/api/entities/SchoolSettings/{settings_id}',json={
                'school_name':'Example School','school_opening_time':'08:00','school_closing_time':'16:00',
                'lesson_duration_minutes':40,'break_enabled':False,
                'external_results_url':'https://results.example.org','external_results_name':'Results','external_results_enabled':True,
                'tutoring_enabled':True,'tutoring_default_commission_percent':10,
            })
            self.assertEqual(response.status_code,200,response.get_json())
            notify_timetable.assert_not_called()
            bulk=self.client.patch('/api/entities/SchoolSettings/bulk',json={'rows':[{
                'id':settings_id,'school_name':'Example School','school_opening_time':'08:00','school_closing_time':'16:00',
                'lesson_duration_minutes':40,'break_enabled':False,'tutoring_enabled':False,
            }]})
            self.assertEqual(bulk.status_code,200,bulk.get_json())
            notify_timetable.assert_not_called()

    def test_tutoring_application_uses_staff_photo_and_tutoring_notification_category(self):
        teacher_email='tutor-apply@school.test'
        self.add_account(teacher_email,'teacher')
        with app.db() as conn:
            self.add_record(conn,'StaffProfile',{'full_name':'Teacher Profile Name','email':teacher_email,'phone':'08012345678','photo_url':'/uploads/teacher-photo.jpg','role':'teacher'})
        self.client.post('/api/auth/logout')
        self.login(teacher_email,self.password)
        response=self.client.post('/api/tutoring/applications',json={
            'subjects':['Mathematics'],'classes':['JSS 1A'],'teaching_modes':['online'],
            'qualifications':'B.Ed','experience':'5 years','description':'Clear teaching approach',
            'availability':'Weekdays','lesson_duration':'60 minutes',
        })
        self.assertEqual(response.status_code,200,response.get_json())
        self.assertEqual(response.get_json()['full_name'],'Teacher Profile Name')
        self.assertEqual(response.get_json()['photo_url'],'/uploads/teacher-photo.jpg')
        self.assertIn('tutoring',app.NOTIFICATION_CATEGORIES)

    def test_tutor_resubmission_after_more_information_returns_to_review_queue(self):
        teacher_email='tutor-resubmit@school.test'
        self.add_account(teacher_email,'teacher')
        with app.db() as conn:
            application_id=self.add_record(conn,'TutorApplication',{
                'teacher_email':teacher_email,'full_name':'Tutor','subjects':['Mathematics'],
                'classes':['JSS 1A'],'teaching_modes':['online'],'qualifications':'B.Ed',
                'status':'more_information','active':True,
            })
        self.client.post('/api/auth/logout')
        self.login(teacher_email,self.password)
        response=self.client.post('/api/tutoring/applications',json={
            'subjects':['Mathematics'],'classes':['JSS 1A'],'teaching_modes':['online'],
            'qualifications':'B.Ed','experience':'5 years',
        })
        self.assertEqual(response.status_code,200,response.get_json())
        self.assertEqual(response.get_json()['id'],application_id)
        self.assertEqual(response.get_json()['status'],'pending')

    def test_student_can_request_and_accept_tutoring_for_linked_record(self):
        student_email='learner-tutoring@school.test'
        self.add_account(student_email,'student')
        with app.db() as conn:
            self.add_record(conn,'SchoolSettings',{'tutoring_enabled':True,'tutoring_default_commission_percent':10})
            student_id=self.add_record(conn,'Student',{
                'full_name':'Learner','student_email':student_email,'guardian_email':'guardian@school.test',
                'class_arm_name':'JSS 1A','level':'JSS 1',
            })
            self.add_record(conn,'TutorApplication',{
                'teacher_email':'tutor@school.test','full_name':'Tutor','subjects':['Mathematics'],
                'classes':['JSS 1A'],'teaching_modes':['online'],'status':'approved','active':True,
            })
        self.client.post('/api/auth/logout')
        self.login(student_email,self.password)
        response=self.client.post('/api/tutoring/requests',json={
            'student_id':student_id,'tutor_application_id':app._tutoring_records('TutorApplication')[0]['id'],
            'subject':'Mathematics','teaching_mode':'online','arrangement':'individual',
        })
        self.assertEqual(response.status_code,201,response.get_json())
        request_record=response.get_json()
        self.assertEqual(request_record['guardian_email'],'guardian@school.test')
        app._tutoring_update(request_record['id'],'TutoringRequest',{
            **request_record,'status':'quotation_sent',
            'quotation':{'total':1000,'teaching_fee':1000,'number_of_lessons':1},
        })
        accepted=self.client.patch(f"/api/tutoring/requests/{request_record['id']}",json={'action':'accept_quotation'})
        self.assertEqual(accepted.status_code,200,accepted.get_json())
        self.assertEqual(accepted.get_json()['status'],'accepted')

    def test_end_to_end_tutoring_journey_from_application_to_payout(self):
        teacher_email='journey-tutor@school.test'
        parent_email='journey-parent@school.test'
        student_email='journey-student@school.test'
        bursar_email='journey-bursar@school.test'
        self.add_account(teacher_email,'teacher')
        self.add_account(parent_email,'parent')
        self.add_account(student_email,'student')
        self.add_account(bursar_email,'bursar')
        with app.db() as conn:
            self.add_record(conn,'SchoolSettings',{
                'tutoring_enabled':True,'tutoring_default_commission_percent':10,
                'tutoring_min_lesson_fee':500,'tutoring_max_lesson_fee':5000,
            })
            student_id=self.add_record(conn,'Student',{
                'full_name':'Journey Learner','student_email':student_email,
                'guardian_email':parent_email,'class_arm_name':'JSS 1A','level':'JSS 1',
            })

        self.client.post('/api/auth/logout')
        self.login(teacher_email,self.password)
        application_response=self.client.post('/api/tutoring/applications',json={
            'subjects':['Mathematics'],'classes':['JSS 1A'],'teaching_modes':['online'],
            'qualifications':'B.Ed Mathematics','experience':'4 years',
            'description':'Patient, structured tutoring','lesson_duration':'60 minutes',
        })
        self.assertEqual(application_response.status_code,200,application_response.get_json())
        application=application_response.get_json()
        self.assertEqual(application['status'],'pending')

        self.client.post('/api/auth/logout')
        self.login()
        admin_workspace=self.client.get('/api/tutoring/workspace').get_json()
        self.assertTrue(any(row['id']==application['id'] for row in admin_workspace['applications']))
        approved=self.client.patch(
            f"/api/tutoring/applications/{application['id']}",
            json={'status':'approved'},
        )
        self.assertEqual(approved.status_code,200,approved.get_json())
        self.assertEqual(approved.get_json()['status'],'approved')

        self.client.post('/api/auth/logout')
        self.login(parent_email,self.password)
        parent_workspace=self.client.get('/api/tutoring/workspace').get_json()
        self.assertEqual(parent_workspace['student_options'][0]['id'],student_id)
        self.assertTrue(any(row['id']==application['id'] for row in parent_workspace['applications']))
        parent_request=self.client.post('/api/tutoring/requests',json={
            'student_id':student_id,'tutor_application_id':application['id'],
            'subject':'Mathematics','teaching_mode':'online','arrangement':'individual',
            'lesson_duration':'60 minutes','preferred_days':'Monday',
            'preferred_hours':'15:00–17:00',
        })
        self.assertEqual(parent_request.status_code,201,parent_request.get_json())
        parent_request_record=parent_request.get_json()

        self.client.post('/api/auth/logout')
        self.login(teacher_email,self.password)
        teacher_workspace=self.client.get('/api/tutoring/workspace').get_json()
        self.assertTrue(any(row['id']==parent_request_record['id'] for row in teacher_workspace['requests']))
        quotation=self.client.patch(
            f"/api/tutoring/requests/{parent_request_record['id']}",
            json={
                'action':'quotation','teaching_fee':1200,'number_of_lessons':1,
                'lesson_duration':'60 minutes','payment_arrangement':'package_upfront',
                'settlement_arrangement':'package_completion',
            },
        )
        self.assertEqual(quotation.status_code,200,quotation.get_json())
        self.assertEqual(quotation.get_json()['status'],'quotation_sent')

        self.client.post('/api/auth/logout')
        self.login(parent_email,self.password)
        parent_quote=self.client.patch(
            f"/api/tutoring/requests/{parent_request_record['id']}",
            json={'action':'accept_quotation'},
        )
        self.assertEqual(parent_quote.status_code,200,parent_quote.get_json())
        self.assertEqual(parent_quote.get_json()['status'],'accepted')
        parent_payment=self.client.post('/api/tutoring/payments',json={
            'request_id':parent_request_record['id'],'payment_method':'bank_transfer',
            'receipt_uri':'/uploads/journey-parent-receipt.pdf','reference':'JOURNEY-PARENT-TRANSFER',
        })
        self.assertEqual(parent_payment.status_code,201,parent_payment.get_json())

        self.client.post('/api/auth/logout')
        self.login(bursar_email,self.password)
        bursary_workspace=self.client.get('/api/tutoring/workspace').get_json()
        self.assertEqual(bursary_workspace['payments'][0]['status'],'pending_verification')
        paid_parent=self.client.patch(
            f"/api/tutoring/payments/{parent_payment.get_json()['id']}",
            json={'status':'paid'},
        )
        self.assertEqual(paid_parent.status_code,200,paid_parent.get_json())
        self.assertEqual(paid_parent.get_json()['status'],'paid')

        self.client.post('/api/auth/logout')
        self.login(teacher_email,self.password)
        lesson_date=(datetime.now(app.SCHOOL_TIMEZONE).date()+timedelta(days=1)).isoformat()
        scheduled=self.client.post('/api/tutoring/lessons',json={
            'request_id':parent_request_record['id'],'lesson_number':1,
            'date':lesson_date,'time':'15:00',
            'meeting_link':'https://meet.example.test/journey-parent',
        })
        self.assertEqual(scheduled.status_code,201,scheduled.get_json())
        parent_lesson=scheduled.get_json()
        self.client.post('/api/auth/logout')
        self.login(parent_email,self.password)
        reschedule_request=self.client.patch(
            f"/api/tutoring/lessons/{parent_lesson['id']}",
            json={'action':'request_reschedule','message':'Please move to 16:00.'},
        )
        self.assertEqual(reschedule_request.status_code,200,reschedule_request.get_json())
        self.assertEqual(reschedule_request.get_json()['status'],'reschedule_requested')
        self.client.post('/api/auth/logout')
        self.login()
        admin_lesson_queue=self.client.get('/api/tutoring/workspace').get_json()
        self.assertTrue(any(row['id']==parent_lesson['id'] for row in admin_lesson_queue['lessons']))
        resolved_reschedule=self.client.patch(
            f"/api/tutoring/lessons/{parent_lesson['id']}",
            json={
                'action':'resolve_reschedule','resolution':'approved',
                'date':(datetime.now(app.SCHOOL_TIMEZONE).date()+timedelta(days=2)).isoformat(),
                'time':'16:00',
            },
        )
        self.assertEqual(resolved_reschedule.status_code,200,resolved_reschedule.get_json())
        self.assertEqual(resolved_reschedule.get_json()['status'],'rescheduled')
        self.client.post('/api/auth/logout')
        self.login(teacher_email,self.password)
        completed=self.client.patch(
            f"/api/tutoring/lessons/{parent_lesson['id']}",
            json={'status':'completed','attendance':'present','lesson_report':'Covered fractions.'},
        )
        self.assertEqual(completed.status_code,200,completed.get_json())

        self.client.post('/api/auth/logout')
        self.login(parent_email,self.password)
        parent_timetable=self.client.get('/api/tutoring/workspace').get_json()
        self.assertTrue(any(row['id']==parent_lesson['id'] for row in parent_timetable['lessons']))
        confirmed=self.client.patch(
            f"/api/tutoring/lessons/{parent_lesson['id']}",
            json={'action':'report_problem','message':'Please review this lesson.'},
        )
        self.assertEqual(confirmed.status_code,200,confirmed.get_json())
        self.assertEqual(confirmed.get_json()['parent_confirmation'],'disputed')
        self.client.post('/api/auth/logout')
        self.login()
        resolved_dispute=self.client.patch(
            f"/api/tutoring/lessons/{parent_lesson['id']}",
            json={'action':'resolve_dispute','resolution':'confirmed'},
        )
        self.assertEqual(resolved_dispute.status_code,200,resolved_dispute.get_json())
        self.assertEqual(resolved_dispute.get_json()['parent_confirmation'],'confirmed')
        self.client.post('/api/auth/logout')
        self.login(parent_email,self.password)
        review=self.client.post('/api/tutoring/reviews',json={
            'request_id':parent_request_record['id'],'teaching_quality':5,
            'punctuality':5,'communication':4,'overall_rating':5,
            'comment':'Clear and helpful.',
        })
        self.assertEqual(review.status_code,201,review.get_json())

        self.client.post('/api/auth/logout')
        self.login(student_email,self.password)
        student_workspace=self.client.get('/api/tutoring/workspace').get_json()
        self.assertTrue(any(row['id']==application['id'] for row in student_workspace['applications']))
        student_request=self.client.post('/api/tutoring/requests',json={
            'student_id':student_id,'tutor_application_id':application['id'],
            'subject':'Mathematics','teaching_mode':'online','arrangement':'individual',
            'lesson_duration':'60 minutes',
        })
        self.assertEqual(student_request.status_code,201,student_request.get_json())
        student_request_record=student_request.get_json()

        self.client.post('/api/auth/logout')
        self.login(teacher_email,self.password)
        student_quotation=self.client.patch(
            f"/api/tutoring/requests/{student_request_record['id']}",
            json={
                'action':'quotation','teaching_fee':1500,'number_of_lessons':1,
                'lesson_duration':'60 minutes','payment_arrangement':'package_upfront',
                'settlement_arrangement':'package_completion',
            },
        )
        self.assertEqual(student_quotation.status_code,200,student_quotation.get_json())

        self.client.post('/api/auth/logout')
        self.login(student_email,self.password)
        accepted_student_quote=self.client.patch(
            f"/api/tutoring/requests/{student_request_record['id']}",
            json={'action':'accept_quotation'},
        )
        self.assertEqual(accepted_student_quote.status_code,200,accepted_student_quote.get_json())
        student_payment=self.client.post('/api/tutoring/payments',json={
            'request_id':student_request_record['id'],'payment_method':'bank_transfer',
            'receipt_uri':'/uploads/journey-student-receipt.pdf','reference':'JOURNEY-STUDENT-TRANSFER',
        })
        self.assertEqual(student_payment.status_code,201,student_payment.get_json())

        self.client.post('/api/auth/logout')
        self.login(bursar_email,self.password)
        paid_student=self.client.patch(
            f"/api/tutoring/payments/{student_payment.get_json()['id']}",
            json={'status':'paid'},
        )
        self.assertEqual(paid_student.status_code,200,paid_student.get_json())
        self.client.post('/api/auth/logout')
        self.login(teacher_email,self.password)
        student_lesson_response=self.client.post('/api/tutoring/lessons',json={
            'request_id':student_request_record['id'],'lesson_number':1,
            'date':lesson_date,'time':'17:00',
            'meeting_link':'https://meet.example.test/journey-student',
        })
        self.assertEqual(student_lesson_response.status_code,201,student_lesson_response.get_json())
        student_lesson=student_lesson_response.get_json()
        self.client.post('/api/auth/logout')
        self.login(student_email,self.password)
        student_cancellation=self.client.patch(
            f"/api/tutoring/lessons/{student_lesson['id']}",
            json={'action':'request_cancellation','message':'Testing cancellation workflow.'},
        )
        self.assertEqual(student_cancellation.status_code,200,student_cancellation.get_json())
        self.assertEqual(student_cancellation.get_json()['status'],'cancellation_requested')
        self.client.post('/api/auth/logout')
        self.login()
        rejected_cancellation=self.client.patch(
            f"/api/tutoring/lessons/{student_lesson['id']}",
            json={'action':'resolve_cancellation','resolution':'rejected'},
        )
        self.assertEqual(rejected_cancellation.status_code,200,rejected_cancellation.get_json())
        self.assertEqual(rejected_cancellation.get_json()['status'],'scheduled')
        self.client.post('/api/auth/logout')
        self.login(teacher_email,self.password)
        student_completed=self.client.patch(
            f"/api/tutoring/lessons/{student_lesson['id']}",
            json={'status':'completed','attendance':'present'},
        )
        self.assertEqual(student_completed.status_code,200,student_completed.get_json())
        self.client.post('/api/auth/logout')
        self.login(student_email,self.password)
        student_confirmed=self.client.patch(
            f"/api/tutoring/lessons/{student_lesson['id']}",
            json={'action':'confirm_completion'},
        )
        self.assertEqual(student_confirmed.status_code,200,student_confirmed.get_json())
        self.assertEqual(student_confirmed.get_json()['parent_confirmation'],'confirmed')
        student_review=self.client.post('/api/tutoring/reviews',json={
            'request_id':student_request_record['id'],'teaching_quality':4,
            'punctuality':5,'communication':5,'overall_rating':5,
        })
        self.assertEqual(student_review.status_code,201,student_review.get_json())
        self.client.post('/api/auth/logout')
        self.login(bursar_email,self.password)
        payout=self.client.post('/api/tutoring/payouts',json={
            'teacher_email':teacher_email,'amount':1080,'reference':'JOURNEY-TUTOR-PAYOUT',
            'paid_on':datetime.now(app.SCHOOL_TIMEZONE).date().isoformat(),
        })
        self.assertEqual(payout.status_code,201,payout.get_json())
        report=self.client.get(
            '/api/tutoring/finance-report?teacher_email='+teacher_email,
        )
        self.assertEqual(report.status_code,200,report.get_json())
        report_data=report.get_json()
        self.assertEqual(report_data['summary']['gross_collected'],2700)
        self.assertEqual(report_data['summary']['commission_earned'],270)
        self.assertEqual(report_data['summary']['teacher_earnings_accrued'],2430)
        self.assertEqual(report_data['summary']['payouts_recorded'],1080)
        self.assertEqual(report_data['summary']['outstanding_earnings'],1350)

    def test_tutoring_lesson_requires_valid_future_schedule_and_blocks_teacher_overlap(self):
        teacher_email='tutor-schedule@school.test'
        self.add_account(teacher_email,'teacher')
        lesson_date=(datetime.now().date()+timedelta(days=1)).isoformat()
        request_ids=[]
        with app.db() as conn:
            for index in range(2):
                request_id=self.add_record(conn,'TutoringRequest',{
                    'teacher_email':teacher_email,'tutor_name':'Tutor','student_id':f'student-{index}',
                    'student_name':f'Learner {index}','subject':'Mathematics','teaching_mode':'online',
                    'status':'accepted','lesson_duration':'60 minutes',
                    'quotation':{'number_of_lessons':1,'payment_arrangement':'package_upfront'},
                })
                request_ids.append(request_id)
                self.add_record(conn,'TutoringPayment',{
                    'request_id':request_id,'lesson_number':0,'status':'paid',
                })
        self.client.post('/api/auth/logout')
        self.login(teacher_email,self.password)
        invalid=self.client.post('/api/tutoring/lessons',json={
            'request_id':request_ids[0],'lesson_number':1,'date':lesson_date,
            'time':'15:00','meeting_link':'not-a-link',
        })
        self.assertEqual(invalid.status_code,400,invalid.get_json())
        first=self.client.post('/api/tutoring/lessons',json={
            'request_id':request_ids[0],'lesson_number':1,'date':lesson_date,
            'time':'15:00','meeting_link':'https://meet.example.test/room',
        })
        self.assertEqual(first.status_code,201,first.get_json())
        lesson=first.get_json()
        overlap=self.client.post('/api/tutoring/lessons',json={
            'request_id':request_ids[1],'lesson_number':1,'date':lesson_date,
            'time':'15:30','meeting_link':'https://meet.example.test/room-two',
        })
        self.assertEqual(overlap.status_code,409,overlap.get_json())
        app._tutoring_update(lesson['id'],'TutoringLesson',{**lesson,'status':'reschedule_requested'})
        self.client.post('/api/auth/logout')
        self.login()
        resolved=self.client.patch(f"/api/tutoring/lessons/{lesson['id']}",json={
            'action':'resolve_reschedule','resolution':'approved',
            'date':(datetime.now().date()+timedelta(days=2)).isoformat(),'time':'16:00',
        })
        self.assertEqual(resolved.status_code,200,resolved.get_json())
        self.assertEqual(resolved.get_json()['status'],'rescheduled')
        self.client.post('/api/auth/logout')
        self.login(teacher_email,self.password)
        completed=self.client.patch(f"/api/tutoring/lessons/{lesson['id']}",json={
            'status':'completed','attendance':'present',
        })
        self.assertEqual(completed.status_code,200,completed.get_json())

    def test_tutoring_rejects_a_time_that_has_already_passed_today(self):
        current_time=datetime.now(app.SCHOOL_TIMEZONE)
        error=app._tutoring_schedule_error({
            'date':current_time.date().isoformat(),
            'time':current_time.strftime('%H:%M'),
            'teaching_mode':'online',
            'meeting_link':'https://meet.example.test/room',
        })
        self.assertEqual(error,'Choose a lesson time that has not passed in the school timezone.')

    def test_concurrent_tutoring_schedules_cannot_overlap(self):
        teacher_email='tutor-race@school.test'
        lesson_date=(datetime.now(app.SCHOOL_TIMEZONE).date()+timedelta(days=1)).isoformat()
        with app.db() as conn:
            for index in range(2):
                request_id=self.add_record(conn,'TutoringRequest',{'teacher_email':teacher_email})
                self.add_record(conn,'TutoringPayment',{
                    'request_id':request_id,'lesson_number':0,'status':'paid',
                })
        request_ids=[row['id'] for row in app._tutoring_records('TutoringRequest')]
        start=threading.Barrier(2)

        def schedule(index):
            start.wait(timeout=5)
            return app._create_tutoring_lesson_locked({
                'request_id':request_ids[index],
                'lesson_number':1,
                'teacher_email':teacher_email,
                'date':lesson_date,
                'time':'15:00' if index==0 else '15:30',
                'duration':'60 minutes',
                'teaching_mode':'online',
                'meeting_link':f'https://meet.example.test/room-{index}',
                'status':'scheduled',
            },0)

        with ThreadPoolExecutor(max_workers=2) as executor:
            results=list(executor.map(schedule,(0,1)))
        self.assertEqual(sum(row[0] is not None for row in results),1)
        self.assertEqual(sum(row[2]==409 for row in results),1)
        self.assertTrue(any('already has a tutoring lesson' in (row[1] or '') for row in results))

    def test_concurrent_tutoring_payouts_cannot_exceed_eligible_earnings(self):
        teacher_email='tutor-payout-race@school.test'
        with app.db() as conn:
            request_id=self.add_record(conn,'TutoringRequest',{
                'teacher_email':teacher_email,'quotation':{
                    'number_of_lessons':1,'settlement_arrangement':'package_completion',
                },
            })
            self.add_record(conn,'TutoringPayment',{
                'request_id':request_id,'teacher_email':teacher_email,'status':'paid',
                'tutor_earnings':900,'payment_arrangement':'package_upfront',
            })
            self.add_record(conn,'TutoringLesson',{
                'request_id':request_id,'teacher_email':teacher_email,'status':'completed',
                'parent_confirmation':'confirmed','lesson_number':1,
            })
        start=threading.Barrier(2)

        def payout(index):
            start.wait(timeout=5)
            return app._create_tutoring_payout_locked(
                teacher_email,700,'2026-12-17','bank_transfer',
                f'PAYOUT-RACE-{index}','',teacher_email,'admin@school.local',
            )

        with ThreadPoolExecutor(max_workers=2) as executor:
            results=list(executor.map(payout,(1,2)))
        self.assertEqual(sum(row[0] is not None for row in results),1)
        self.assertEqual(sum(row[2]==409 for row in results),1)
        self.assertEqual(sum(float(row.get('amount') or 0) for row in app._tutoring_records('TutoringPayout')),700)

    def test_tutoring_dispute_blocks_payout_until_admin_confirms_completion(self):
        teacher_email='tutor-dispute@school.test'
        with app.db() as conn:
            request_id=self.add_record(conn,'TutoringRequest',{
                'teacher_email':teacher_email,'student_id':'student-1','student_name':'Learner',
                'subject':'Mathematics','status':'accepted',
                'quotation':{'number_of_lessons':1,'settlement_arrangement':'package_completion'},
            })
            self.add_record(conn,'TutoringPayment',{
                'request_id':request_id,'teacher_email':teacher_email,'status':'paid',
                'tutor_earnings':900,'lesson_number':0,'payment_arrangement':'package_upfront',
            })
            lesson_id=self.add_record(conn,'TutoringLesson',{
                'request_id':request_id,'teacher_email':teacher_email,'student_id':'student-1',
                'status':'completed','parent_confirmation':'disputed','lesson_number':1,
            })
        self.login()
        held=self.client.post('/api/tutoring/payouts',json={
            'teacher_email':teacher_email,'amount':900,'reference':'TUTOR-PAYOUT-001',
        })
        self.assertEqual(held.status_code,409,held.get_json())
        resolution=self.client.patch(f'/api/tutoring/lessons/{lesson_id}',json={
            'action':'resolve_dispute','resolution':'confirmed',
        })
        self.assertEqual(resolution.status_code,200,resolution.get_json())
        self.assertEqual(resolution.get_json()['parent_confirmation'],'confirmed')
        payout=self.client.post('/api/tutoring/payouts',json={
            'teacher_email':teacher_email,'amount':900,'reference':'TUTOR-PAYOUT-001',
        })
        self.assertEqual(payout.status_code,201,payout.get_json())

    def test_paystack_verification_does_not_revive_declined_tutoring_payment(self):
        student_email='learner-paystack-tutoring@school.test'
        self.add_account(student_email,'student')
        with app.db() as conn:
            student_id=self.add_record(conn,'Student',{
                'full_name':'Learner','student_email':student_email,'level':'JSS 1',
            })
            request_id=self.add_record(conn,'TutoringRequest',{
                'student_id':student_id,'student_name':'Learner','student_email':student_email,
                'guardian_email':'guardian@school.test','teacher_email':'tutor@school.test',
                'tutor_name':'Tutor','subject':'Mathematics','status':'accepted',
                'commission_percent_snapshot':10,
                'quotation':{
                    'teaching_fee':1000,'transportation_fee':0,'number_of_lessons':1,
                    'lesson_duration':'60 minutes','payment_arrangement':'package_upfront',
                    'total':1000,
                },
            })
            declined_id=self.add_record(conn,'TutoringPayment',{
                'request_id':request_id,'lesson_number':0,'amount':1000,
                'amount_required':1000,'status':'declined','payment_method':'bank_transfer',
                'teacher_email':'tutor@school.test','student_id':student_id,
            })
        self.client.post('/api/auth/logout')
        self.login(student_email,self.password)
        gateway_responses=[
            {'authorization_url':'https://checkout.paystack.test/authorize'},
            {
                'status':'success','reference':'','amount':100000,'currency':'NGN',
                'paid_at':app.now(),'channel':'card',
            },
        ]
        with patch.object(app,'_read_paystack_config',return_value={'secret_key':'test'}), \
                patch.object(app,'_paystack_request',side_effect=gateway_responses) as gateway:
            initialized=self.client.post('/api/payments/paystack/initialize',json={
                'student_id':student_id,'fee_id':f'tutoring:{request_id}',
            })
            self.assertEqual(initialized.status_code,200,initialized.get_json())
            reference=initialized.get_json()['reference']
            gateway_responses[1]['reference']=reference
            verified=self.client.post('/api/payments/paystack/verify',json={'reference':reference})
        self.assertEqual(verified.status_code,200,verified.get_json())
        gateway.assert_called()
        with app.db() as conn:
            declined=json.loads(conn.execute('SELECT data FROM records WHERE id=?',(declined_id,)).fetchone()['data'])
            payments=[json.loads(row['data']) for row in conn.execute(
                "SELECT data FROM records WHERE entity='TutoringPayment' AND json_extract(data,'$.request_id')=?",
                (request_id,),
            ).fetchall()]
        self.assertEqual(declined['status'],'declined')
        self.assertEqual(sum(payment.get('status')=='paid' for payment in payments),1)

    def test_principal_cannot_reconcile_tutoring_payment(self):
        with app.db() as conn:
            payment_id=self.add_record(conn,'TutoringPayment',{'teacher_email':'tutor@school.test','status':'pending_verification','amount':1000,'receipt_uri':'/uploads/proof.pdf','payment_method':'bank_transfer'})
        self.client.post('/api/auth/logout')
        self.login('principal@school.test',self.password)
        response=self.client.patch(f'/api/tutoring/payments/{payment_id}',json={'status':'paid'})
        self.assertEqual(response.status_code,403,response.get_json())

    def test_tutoring_finance_report_reconciles_earnings_and_filters(self):
        teacher_email='tutor-finance@school.test'
        paid_at=datetime.now(app.SCHOOL_TIMEZONE).date().isoformat()+'T12:00:00+01:00'
        with app.db() as conn:
            request_id=self.add_record(conn,'TutoringRequest',{
                'teacher_email':teacher_email,'quotation':{'number_of_lessons':1},
            })
            self.add_record(conn,'TutoringPayment',{
                'request_id':request_id,'teacher_email':teacher_email,'status':'paid',
                'amount':1000,'amount_paid':1000,'commission_amount':100,
                'tutor_earnings':900,'paid_at':paid_at,
            })
            self.add_record(conn,'TutoringLesson',{
                'request_id':request_id,'teacher_email':teacher_email,'status':'completed',
                'parent_confirmation':'confirmed','lesson_number':1,
            })
            self.add_record(conn,'TutoringPayout',{
                'teacher_email':teacher_email,'amount':200,'paid_on':paid_at[:10],
                'reference':'FINANCE-REPORT-001',
            })
        self.login()
        response=self.client.get(
            '/api/tutoring/finance-report?start_date='+paid_at[:10]+'&end_date='+paid_at[:10]
            +'&teacher_email='+teacher_email,
        )
        self.assertEqual(response.status_code,200,response.get_json())
        report=response.get_json()
        self.assertEqual(report['summary']['gross_collected'],1000)
        self.assertEqual(report['summary']['commission_earned'],100)
        self.assertEqual(report['summary']['teacher_earnings_accrued'],900)
        self.assertEqual(report['summary']['payouts_recorded'],200)
        self.assertEqual(report['summary']['outstanding_earnings'],700)
        self.assertEqual(len(report['payments']),1)
        self.client.post('/api/auth/logout')
        self.login('principal@school.test',self.password)
        forbidden=self.client.get('/api/tutoring/finance-report')
        self.assertEqual(forbidden.status_code,403,forbidden.get_json())

    def test_tutoring_refund_requires_external_transaction_reference(self):
        with app.db() as conn:
            payment_id=self.add_record(conn,'TutoringPayment',{
                'teacher_email':'tutor-refund@school.test','status':'paid',
                'amount':1000,'amount_paid':1000,'commission_amount':100,
                'tutor_earnings':900,'payment_method':'bank_transfer',
            })
        self.login()
        missing_reference=self.client.patch(
            f'/api/tutoring/payments/{payment_id}',
            json={'status':'refunded','decision_note':'Refunded outside the portal'},
        )
        self.assertEqual(missing_reference.status_code,400,missing_reference.get_json())
        refunded=self.client.patch(
            f'/api/tutoring/payments/{payment_id}',
            json={'status':'refunded','refund_reference':'BANK-REFUND-002'},
        )
        self.assertEqual(refunded.status_code,200,refunded.get_json())
        self.assertEqual(refunded.get_json()['refund_amount'],1000)
        self.assertEqual(refunded.get_json()['refund_reference'],'BANK-REFUND-002')

    def test_tutoring_workspace_limits_principal_and_bursary_to_their_roles(self):
        bursar_email='bursar-tutoring@school.test'
        self.add_account(bursar_email,'bursar')
        with app.db() as conn:
            self.add_record(conn,'TutorApplication',{
                'teacher_email':'tutor-roles@school.test','full_name':'Tutor','contact':'private contact',
                'status':'approved','active':True,
            })
            request_id=self.add_record(conn,'TutoringRequest',{
                'teacher_email':'tutor-roles@school.test','student_name':'Learner',
                'student_email':'student@school.test','guardian_email':'parent@school.test',
                'parent_note':'private note','quotation':{'total':1000},'status':'accepted',
            })
            self.add_record(conn,'TutoringLesson',{
                'request_id':request_id,'teacher_email':'tutor-roles@school.test',
                'student_name':'Learner','student_email':'student@school.test',
                'guardian_email':'parent@school.test','meeting_link':'https://meet.example.test/private',
                'venue':'Private address','lesson_report':'private lesson detail','status':'scheduled',
            })
            self.add_record(conn,'TutoringPayment',{
                'request_id':request_id,'teacher_email':'tutor-roles@school.test',
                'student_name':'Learner','status':'paid','amount':1000,
            })
        self.login('principal@school.test',self.password)
        principal=self.client.get('/api/tutoring/workspace').get_json()
        self.assertEqual(principal['payments'],[])
        self.assertEqual(principal['settings'],{})
        self.assertNotIn('parent_note',principal['requests'][0])
        self.assertNotIn('meeting_link',principal['lessons'][0])
        self.client.post('/api/auth/logout')
        self.login(bursar_email,self.password)
        bursar=self.client.get('/api/tutoring/workspace').get_json()
        self.assertEqual(bursar['requests'],[])
        self.assertEqual(bursar['lessons'],[])
        self.assertEqual(bursar['payments'][0]['amount'],1000)
        self.assertNotIn('contact',bursar['applications'][0])

    def test_school_settings_saves_and_validates_public_application_url(self):
        with app.db() as conn:
            settings_id = self.add_record(conn, 'SchoolSettings', {'school_name': 'Example School'})
        self.login()
        response = self.client.patch(
            f'/api/entities/SchoolSettings/{settings_id}',
            json={'public_base_url': 'https://school.test'},
        )
        self.assertEqual(response.status_code, 200, response.get_json())
        self.assertEqual(response.get_json()['public_base_url'], 'https://school.test')
        with patch.dict(os.environ, {'APP_ENV': 'production'}):
            response = self.client.patch(
                f'/api/entities/SchoolSettings/{settings_id}',
                json={'public_base_url': 'http://school.test'},
            )
        self.assertEqual(response.status_code, 400)
        self.assertIn('HTTPS', response.get_json()['error'])

    def test_render_external_url_is_used_when_no_public_url_is_saved(self):
        with patch.dict(os.environ, {
            'APP_ENV': 'production',
            'RENDER_EXTERNAL_URL': 'https://school-example.onrender.com',
            'PUBLIC_BASE_URL': '',
        }):
            with app.app.test_request_context('/'), patch.object(app, 'send_mail', return_value=(True, None)):
                invitation = app.make_invitation('render-user', 'family@school.test', 'parent')
                self.assertEqual(app.public_base_url(), 'https://school-example.onrender.com')
                self.assertTrue(invitation['invite_url'].startswith('https://school-example.onrender.com/register?invite='))

    def test_saved_public_url_precedes_render_external_url(self):
        with app.db() as conn:
            self.add_record(conn, 'SchoolSettings', {'public_base_url': 'https://school.example.org'})
        with patch.dict(os.environ, {
            'APP_ENV': 'production',
            'RENDER_EXTERNAL_URL': 'https://school-example.onrender.com',
            'PUBLIC_BASE_URL': '',
        }):
            with app.app.test_request_context('/'):
                self.assertEqual(app.public_base_url(), 'https://school.example.org')

    def test_production_database_requires_and_uses_unique_admin_bootstrap(self):
        with tempfile.TemporaryDirectory(prefix='school-production-bootstrap-') as temp_dir:
            with patch.object(app, 'DB_PATH', Path(temp_dir) / 'production.db'), patch.dict(
                os.environ,
                {
                    'APP_ENV': 'production',
                    'INITIAL_ADMIN_EMAIL': 'owner@school.test',
                    'INITIAL_ADMIN_PASSWORD': 'UniqueProductionPass123!',
                    'INITIAL_ADMIN_NAME': 'School Owner',
                },
            ):
                app.init_db()
                with app.db() as conn:
                    admin = conn.execute(
                        'SELECT email,password_hash,full_name FROM auth_users WHERE lower(email)=?',
                        ('owner@school.test',),
                    ).fetchone()
                    self.assertIsNotNone(admin)
                    self.assertEqual(admin['full_name'], 'School Owner')
                    self.assertTrue(app.check_password_hash(admin['password_hash'], 'UniqueProductionPass123!'))
                    self.assertFalse(app.check_password_hash(admin['password_hash'], 'Admin123!'))

    def test_health_endpoint_checks_database(self):
        response = self.client.get('/healthz')
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.get_json(), {
            'status': 'ok',
            'database': 'ok',
            'database_engine': 'sqlite',
            'storage': 'local',
            'durable_database': False,
        })

    def test_bursary_can_send_detailed_fee_reminders(self):
        self.add_account('bursar@school.test', 'bursar')
        self.add_account('family@school.test', 'parent')
        student_id = str(uuid.uuid4())
        with app.db() as conn:
            self.add_record(conn, 'SchoolSettings', {'session': '2026/2027', 'term': 'First Term'})
            self.add_record(conn, 'Student', {
                'full_name': 'Test Student', 'level': 'JSS 1', 'status': 'Active',
                'guardian_email': 'family@school.test',
            }, student_id)
            self.add_record(conn, 'FeeItem', {
                'name': 'Tuition', 'amount': 25000, 'level': 'JSS 1',
                'session': '2026/2027', 'term': 'First Term', 'category': 'school_fee',
            })
        self.login('bursar@school.test', self.password)
        with patch.object(app, 'send_mail', return_value=(True, None)) as send_mail:
            response = self.client.post('/api/bursary/fee-reminders', json={})
        self.assertEqual(response.status_code, 200, response.get_json())
        self.assertEqual(response.get_json()['reminders_sent'], 1)
        send_mail.assert_called_once()
        self.assertIn('2026/2027', send_mail.call_args.args[2])
        self.assertIn('First Term', send_mail.call_args.args[2])
        self.assertIn('NGN 25,000.00', send_mail.call_args.args[2])

    def test_installments_require_fee_policy_and_cannot_exceed_balance(self):
        student_id = str(uuid.uuid4())
        fee_id = str(uuid.uuid4())
        with app.db() as conn:
            self.add_record(conn, 'Student', {
                'full_name': 'Test Student', 'level': 'JSS 1', 'class_arm_id': 'arm-1',
                'status': 'Active',
            }, student_id)
            self.add_record(conn, 'FeeItem', {
                'name': 'Test lab fee', 'amount': 1000, 'level': 'JSS 1',
                'session': '2026/2027', 'term': 'First Term', 'category': 'other_fee',
                'installments_allowed': False,
            }, fee_id)
            self.add_record(conn, 'Payment', {
                'student_id': student_id, 'fee_id': fee_id, 'fee_category': 'other_fee',
                'amount': 300, 'session': '2026/2027', 'term': 'First Term', 'type': 'payment',
            })
            partial_payment = {
                'student_id': student_id, 'fee_id': fee_id, 'fee_category': 'other_fee',
                'amount': 200, 'session': '2026/2027', 'term': 'First Term',
            }
            self.assertIn('must be paid in full', app.payment_fee_error(conn, partial_payment))
            fee = json.loads(conn.execute('SELECT data FROM records WHERE id=?', (fee_id,)).fetchone()['data'])
            fee['installments_allowed'] = True
            conn.execute('UPDATE records SET data=? WHERE id=?', (json.dumps(fee), fee_id))
            self.assertIsNone(app.payment_fee_error(conn, partial_payment))
            excessive_payment = {**partial_payment, 'amount': 701}
            self.assertIn('remaining configured balance', app.payment_fee_error(conn, excessive_payment))

    def test_paystack_is_available_only_after_bursary_saves_an_encrypted_key(self):
        self.add_account('bursar@school.test', 'bursar')
        self.add_account('student@school.test', 'student')
        self.add_account('parent@school.test', 'parent')
        student_id = str(uuid.uuid4())
        fake_key = 'sk_test_' + ('A' * 32)
        with app.db() as conn:
            self.add_record(conn, 'SchoolSettings', {'session': '2026/2027', 'term': 'First Term'})
            self.add_record(conn, 'Student', {
                'full_name': 'Test Student', 'level': 'JSS 1', 'status': 'Active',
                'user_email': 'student@school.test', 'guardian_email': 'parent@school.test',
            }, student_id)
            self.add_record(conn, 'FeeItem', {
                'name': 'Tuition', 'amount': 25000, 'level': 'JSS 1',
                'session': '2026/2027', 'term': 'First Term', 'category': 'school_fee',
            })

        self.login('student@school.test', self.password)
        status = self.client.get('/api/payments/paystack/status')
        self.assertEqual(status.status_code, 200)
        self.assertEqual(status.get_json(), {'configured': False})
        reconciliation_forbidden = self.client.get('/api/bursary/paystack/transactions')
        self.assertEqual(reconciliation_forbidden.status_code, 403)
        denied = self.client.post('/api/payments/paystack/initialize', json={
            'student_id': student_id, 'fee_id': 'school_fees', 'amount': 25000,
            'session': '2026/2027', 'term': 'First Term',
        })
        self.assertEqual(denied.status_code, 503)

        self.client.post('/api/auth/logout')
        self.login()
        forbidden = self.client.put('/api/bursary/paystack/config', json={'secret_key': fake_key})
        self.assertEqual(forbidden.status_code, 403)

        self.client.post('/api/auth/logout')
        self.login('bursar@school.test', self.password)
        saved = self.client.put('/api/bursary/paystack/config', json={'secret_key': fake_key})
        self.assertEqual(saved.status_code, 200, saved.get_json())
        self.assertEqual(saved.get_json()['mode'], 'test')
        config = self.client.get('/api/bursary/paystack/config')
        self.assertEqual(config.status_code, 200)
        self.assertNotIn('secret_key', config.get_json())
        self.assertTrue(config.get_json()['configured'])
        with app.db() as conn:
            stored = conn.execute('SELECT secret_encrypted FROM paystack_config WHERE id=1').fetchone()
        self.assertNotIn(fake_key, stored['secret_encrypted'])

        self.client.post('/api/auth/logout')
        self.login('student@school.test', self.password)
        self.assertEqual(self.client.get('/api/payments/paystack/status').get_json(), {'configured': True})
        self.client.post('/api/auth/logout')
        self.login('parent@school.test', self.password)
        self.assertEqual(self.client.get('/api/payments/paystack/status').get_json(), {'configured': True})
        self.client.post('/api/auth/logout')
        self.login('student@school.test', self.password)
        with patch.object(app, '_paystack_request', return_value={'authorization_url': 'https://checkout.paystack.test/authorize'}) as gateway:
            initialized = self.client.post('/api/payments/paystack/initialize', json={
                'student_id': student_id, 'fee_id': 'school_fees', 'amount': 25000,
                'session': '2026/2027', 'term': 'First Term',
            })
        self.assertEqual(initialized.status_code, 200, initialized.get_json())
        self.assertEqual(initialized.get_json()['authorization_url'], 'https://checkout.paystack.test/authorize')
        gateway.assert_called_once()

        self.client.post('/api/auth/logout')
        self.login('bursar@school.test', self.password)
        reference = initialized.get_json()['reference']
        pending = self.client.get('/api/bursary/paystack/transactions?status=pending')
        self.assertEqual(pending.status_code, 200, pending.get_json())
        self.assertEqual(pending.get_json()['transactions'][0]['reference'], reference)
        self.assertEqual(pending.get_json()['transactions'][0]['student_name'], 'Test Student')
        verified_gateway_response = {
            'status': 'success', 'reference': reference, 'amount': 2500000,
            'currency': 'NGN', 'paid_at': app.now(), 'channel': 'card',
        }
        for mismatch in (
            {'amount': 2499999},
            {'reference': 'unexpected_reference'},
            {'currency': 'USD'},
        ):
            with patch.object(app, '_paystack_request', return_value={**verified_gateway_response, **mismatch}):
                rejected = self.client.post(f'/api/bursary/paystack/transactions/{reference}/reconcile')
            self.assertEqual(rejected.status_code, 409, rejected.get_json())
            with app.db() as conn:
                status = conn.execute('SELECT status FROM paystack_transactions WHERE reference=?', (reference,)).fetchone()['status']
                payment_count = conn.execute(
                    "SELECT COUNT(*) AS count FROM records WHERE entity='Payment' AND json_extract(data,'$.reference')=?",
                    (reference,),
                ).fetchone()['count']
            self.assertEqual(status, 'pending')
            self.assertEqual(payment_count, 0)
        with patch.object(app, '_paystack_request', return_value=verified_gateway_response) as verify_gateway, \
                patch.object(app, 'notify_payment_contacts') as notify_contacts:
            reconciled = self.client.post(f'/api/bursary/paystack/transactions/{reference}/reconcile')
        self.assertEqual(reconciled.status_code, 200, reconciled.get_json())
        self.assertEqual(reconciled.get_json()['status'], 'success')
        verify_gateway.assert_called_once()
        notify_contacts.assert_called_once()

        with patch.object(app, '_paystack_request') as no_duplicate_verification:
            repeated = self.client.post(f'/api/bursary/paystack/transactions/{reference}/reconcile')
        self.assertEqual(repeated.status_code, 200, repeated.get_json())
        no_duplicate_verification.assert_not_called()
        successful = self.client.get('/api/bursary/paystack/transactions?status=success')
        self.assertEqual(len(successful.get_json()['transactions']), 1)
        with app.db() as conn:
            payment_count = conn.execute(
                "SELECT COUNT(*) AS count FROM records WHERE entity='Payment' AND json_extract(data,'$.reference')=?",
                (reference,),
            ).fetchone()['count']
        self.assertEqual(payment_count, 1)
        self.assertEqual(self.client.delete('/api/bursary/paystack/config').status_code, 200)

    def test_paystack_config_rejects_invalid_keys_and_can_be_removed(self):
        self.add_account('bursar@school.test', 'bursar')
        self.login('bursar@school.test', self.password)
        invalid = self.client.put('/api/bursary/paystack/config', json={'secret_key': 'pk_test_not-a-secret'})
        self.assertEqual(invalid.status_code, 400)
        valid = self.client.put('/api/bursary/paystack/config', json={'secret_key': 'sk_test_' + ('B' * 32)})
        self.assertEqual(valid.status_code, 200, valid.get_json())
        removed = self.client.delete('/api/bursary/paystack/config')
        self.assertEqual(removed.status_code, 200, removed.get_json())
        self.assertFalse(removed.get_json()['configured'])
        self.assertEqual(self.client.get('/api/bursary/paystack/config').get_json()['configured'], False)

    def test_admission_print_and_pass_decision_create_student_in_least_populated_arm(self):
        with app.db() as conn:
            arm_ids = []
            for name in ('JSS 1 A', 'JSS 1 B'):
                arm_ids.append(self.add_record(conn, 'ClassArm', {
                    'level': 'JSS 1', 'track': '', 'display_name': name, 'active': True,
                }))
            self.add_record(conn, 'Student', {
                'full_name': 'Already Enrolled', 'level': 'JSS 1',
                'class_arm_id': arm_ids[0], 'status': 'Active',
            })

        application = {
            'student_name': 'New Applicant', 'date_of_birth': '2013-04-15',
            'gender': 'Female', 'requested_level': 'JSS 1', 'requested_track': '',
            'guardian_name': 'Applicant Guardian', 'guardian_phone': '08000000000',
            'guardian_email': 'guardian@school.test', 'address': 'Test address',
        }
        self.login()
        configured = self.client.post('/api/admin/public-site', json={
            'admissions_open': True, 'admission_date': '2027-01-15',
            'admission_time': '09:00', 'admission_venue': 'School examination hall',
        })
        self.assertEqual(configured.status_code, 200, configured.get_json())
        with patch.object(app, 'send_mail', return_value=(False, 'Email is not configured.')):
            created = self.client.post('/api/admissions', json=application)
        self.assertEqual(created.status_code, 201, created.get_json())
        token = created.get_json()['print_token']
        self.assertEqual(self.client.get(f'/api/admissions/slip?token={token}').status_code, 200)

        application_id = None
        with app.db() as conn:
            application_id = conn.execute(
                'SELECT id FROM admission_applications WHERE reference=?',
                (created.get_json()['reference'],),
            ).fetchone()['id']
        with patch.object(app, 'send_mail', return_value=(False, 'Email is not configured.')):
            scheduled = self.client.post(f'/api/admissions/{application_id}/decision', json={
                'action': 'schedule_exam', 'exam_date': '2027-01-16', 'exam_time': '10:00', 'exam_venue': 'School Hall',
            })
        self.assertEqual(scheduled.status_code, 200, scheduled.get_json())
        self.assertFalse(scheduled.get_json()['email_sent'])
        updated_slip = self.client.get(f'/api/admissions/slip?token={token}')
        self.assertEqual(updated_slip.status_code, 200)
        self.assertEqual(updated_slip.get_json()['print_expires_on'], '2027-02-15')
        admitted = self.client.post(f'/api/admissions/{application_id}/decision', json={'action': 'passed'})
        self.assertEqual(admitted.status_code, 200, admitted.get_json())
        with app.db() as conn:
            student = json.loads(conn.execute('SELECT data FROM records WHERE id=? AND entity=?', (admitted.get_json()['student_id'], 'Student')).fetchone()['data'])
        self.assertEqual(student['class_arm_id'], arm_ids[1])
        self.assertEqual(student['full_name'], application['student_name'])

    def test_admission_print_link_expires_thirty_days_after_exam(self):
        self.login()
        with app.db() as conn:
            self.add_record(conn, 'ClassArm', {
                'level': 'JSS 1', 'track': '', 'display_name': 'JSS 1 A', 'active': True,
            })
        configured = self.client.post('/api/admin/public-site', json={
            'admissions_open': True, 'admission_date': '2027-01-15',
            'admission_time': '09:00', 'admission_venue': 'School examination hall',
        })
        self.assertEqual(configured.status_code, 200, configured.get_json())
        with patch.object(app, 'send_mail', return_value=(False, 'Email is not configured.')):
            created = self.client.post('/api/admissions', json={
                'student_name': 'New Applicant', 'date_of_birth': '2013-04-15',
                'gender': 'Female', 'requested_level': 'JSS 1', 'guardian_name': 'Guardian',
                'guardian_phone': '08000000000', 'guardian_email': 'guardian@school.test',
                'address': 'Test address',
            })
        self.assertEqual(created.status_code, 201, created.get_json())
        self.assertEqual(created.get_json()['print_expires_on'], '2027-02-14')
        with app.db() as conn:
            conn.execute(
                'UPDATE admission_applications SET exam_date=? WHERE reference=?',
                ((datetime.now().date() - timedelta(days=31)).isoformat(), created.get_json()['reference']),
            )
        expired = self.client.get(f"/api/admissions/slip?token={created.get_json()['print_token']}")
        self.assertEqual(expired.status_code, 410)

    def test_admin_can_update_public_homepage_content(self):
        self.login()
        response = self.client.post('/api/admin/public-site', json={
            'headline': 'Welcome to our test school', 'tagline': 'Test tagline', 'about': 'Test school description',
        })
        self.assertEqual(response.status_code, 200, response.get_json())
        public = self.client.get('/api/public/site')
        self.assertEqual(public.get_json()['headline'], 'Welcome to our test school')

    def test_admissions_require_active_flag_and_complete_schedule(self):
        self.login()
        incomplete = self.client.post('/api/admin/public-site', json={
            'admissions_open': True, 'admission_date': '', 'admission_time': '', 'admission_venue': '',
        })
        self.assertEqual(incomplete.status_code, 400)
        saved = self.client.post('/api/admin/public-site', json={
            'admissions_open': True, 'admission_date': '2027-01-15',
            'admission_time': '09:00', 'admission_venue': 'School examination hall',
        })
        self.assertEqual(saved.status_code, 200, saved.get_json())
        self.assertTrue(self.client.get('/api/public/site').get_json()['admissions_available'])

    def test_application_uses_admin_schedule_and_reports_email_status(self):
        application = {
            'student_name': 'New Applicant', 'date_of_birth': '2013-04-15',
            'gender': 'Female', 'requested_level': 'JSS 1', 'requested_track': '',
            'guardian_name': 'Applicant Guardian', 'guardian_phone': '08000000000',
            'guardian_email': 'guardian@school.test', 'address': 'Test address',
        }
        with app.db() as conn:
            arm_id = self.add_record(conn, 'ClassArm', {
                'level': 'JSS 1', 'track': '', 'display_name': 'JSS 1 A', 'active': True,
            })
        self.assertIsNotNone(arm_id)
        closed = self.client.post('/api/admissions', json=application)
        self.assertEqual(closed.status_code, 403)

        self.login()
        configured = self.client.post('/api/admin/public-site', json={
            'admissions_open': True, 'admission_date': '2027-01-15',
            'admission_time': '09:00', 'admission_venue': 'School examination hall',
        })
        self.assertEqual(configured.status_code, 200, configured.get_json())
        with patch.object(app, 'send_mail', return_value=(False, 'Email is not configured.')) as send_mail:
            created = self.client.post('/api/admissions', json=application)
        self.assertEqual(created.status_code, 201, created.get_json())
        self.assertFalse(created.get_json()['email_sent'])
        self.assertCountEqual(
            [call.args[0] for call in send_mail.call_args_list],
            ['admin@school.local', 'principal@school.test', 'guardian@school.test'],
        )
        with app.db() as conn:
            row = conn.execute('SELECT status,exam_date,exam_time,exam_venue FROM admission_applications WHERE reference=?', (created.get_json()['reference'],)).fetchone()
        self.assertEqual((row['status'], row['exam_date'], row['exam_time'], row['exam_venue']), ('exam_scheduled', '2027-01-15', '09:00', 'School examination hall'))


if __name__ == '__main__':
    unittest.main()
