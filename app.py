from __future__ import annotations
import base64, html
import csv, json, math, mimetypes, os, re, secrets, uuid, smtplib, urllib.request, urllib.error, hmac
from datetime import datetime, timedelta, timezone
from functools import wraps
from pathlib import Path
import io
import zipfile
from werkzeug.security import generate_password_hash, check_password_hash
from werkzeug.utils import secure_filename
from email.message import EmailMessage
from email.utils import formataddr, parseaddr
from hashlib import sha256
from base64 import urlsafe_b64encode
from cryptography.fernet import Fernet, InvalidToken
from urllib.parse import quote, urlencode, urlsplit
from flask import Flask, jsonify, request, session, send_file, send_from_directory, abort, has_request_context, g
from PIL import Image, UnidentifiedImageError
from pywebpush import WebPushException, webpush
from storage import FileStorage, StorageError
from webauthn import (
    generate_authentication_options,
    generate_registration_options,
    verify_authentication_response,
    verify_registration_response,
)
from webauthn.helpers import options_to_json
from webauthn.helpers.exceptions import WebAuthnException
from webauthn.helpers.structs import (
    AuthenticatorSelectionCriteria,
    PublicKeyCredentialDescriptor,
    ResidentKeyRequirement,
    UserVerificationRequirement,
)

ROOT = Path(__file__).resolve().parent
try:
    from dotenv import load_dotenv
    load_dotenv(ROOT / '.env')
except ImportError:
    pass
from database import connect as connect_database, database_errors, integrity_errors, uses_postgres

DB_PATH = Path(os.environ.get('SCHOOL_DB_PATH', ROOT / 'school.db'))
UPLOAD_DIR = Path(os.environ.get('UPLOAD_DIR', ROOT / 'uploads'))
SCHEMA_DIR = ROOT / 'base44' / 'entities'
UPLOAD_DIR.mkdir(parents=True, exist_ok=True)
file_storage = FileStorage(
    UPLOAD_DIR,
    database_connect=lambda: connect_database(DB_PATH),
    database_enabled=uses_postgres(),
)
if (os.environ.get('APP_ENV', 'development').lower() == 'production' and file_storage.mode != 'database'
        and os.environ.get('ALLOW_LOCAL_UPLOADS_IN_PRODUCTION', '').strip().lower() != 'true'):
    raise RuntimeError('Production startup refused: set UPLOAD_STORAGE=database to store private uploads in PostgreSQL/Neon.')
if (os.environ.get('APP_ENV', 'development').lower() == 'production' and file_storage.mode == 'database' and not uses_postgres()):
    raise RuntimeError('Production database file storage requires DATABASE_URL to point to PostgreSQL/Neon.')
app = Flask(__name__, static_folder=None)
app.config.update(SECRET_KEY=os.environ.get('SECRET_KEY', 'change-this-school-secret-before-deployment'), SESSION_COOKIE_HTTPONLY=True, SESSION_COOKIE_SAMESITE='Lax', SESSION_COOKIE_SECURE=(os.environ.get('COOKIE_SECURE', 'false').lower() == 'true' or os.environ.get('APP_ENV', 'development').lower() == 'production'), PERMANENT_SESSION_LIFETIME=timedelta(hours=8), MAX_CONTENT_LENGTH=10 * 1024 * 1024)
_configured_secret = os.environ.get('SECRET_KEY', '').strip()
if os.environ.get('APP_ENV', 'development').lower() == 'production' and (len(_configured_secret) < 32 or _configured_secret.lower().startswith(('replace-with', 'change-this', 'your-'))):
    raise RuntimeError('Production startup refused: set a unique, random SECRET_KEY of at least 32 characters in the environment.')


@app.before_request
def enforce_csrf():
    if not request.path.startswith('/api/') or request.method in ('GET', 'HEAD', 'OPTIONS'):
        return None
    if request.endpoint == 'paystack_webhook':
        return None
    expected=session.get('_csrf_token')
    supplied=request.headers.get('X-CSRF-Token', '')
    if expected and supplied and hmac.compare_digest(str(expected), supplied):
        return None
    origin=request.headers.get('Origin')
    if not origin:
        referer=request.headers.get('Referer')
        origin=f'{urlsplit(referer).scheme}://{urlsplit(referer).netloc}' if referer else ''
    allowed_origins={item.strip().rstrip('/') for item in os.environ.get('CORS_ALLOWED_ORIGINS','').split(',') if item.strip()}
    parsed=urlsplit(origin) if origin else None
    same_host=bool(parsed and parsed.scheme in ('http','https') and parsed.hostname and parsed.hostname.lower()==request.host.split(':')[0].lower())
    development_host_match=(
        os.environ.get('APP_ENV','development').lower()!='production'
        and parsed and parsed.hostname and parsed.hostname.lower() in ('localhost','127.0.0.1')
        and request.host.split(':')[0].lower() in ('localhost','127.0.0.1')
    )
    if origin.rstrip('/') not in allowed_origins and not same_host and not development_host_match:
        return jsonify(error='Your session security token is missing or the request origin is not trusted.'), 403
    return None


@app.after_request
def add_security_headers(response):
    response.headers.setdefault('X-Content-Type-Options', 'nosniff')
    response.headers.setdefault('X-Frame-Options', 'DENY')
    response.headers.setdefault('Referrer-Policy', 'strict-origin-when-cross-origin')
    response.headers.setdefault('Permissions-Policy', 'camera=(), microphone=(), geolocation=()')
    if os.environ.get('APP_ENV', 'development').lower() == 'production':
        response.headers.setdefault('Strict-Transport-Security', 'max-age=31536000; includeSubDomains')
    origin=request.headers.get('Origin')
    allowed_origins={item.strip().rstrip('/') for item in os.environ.get('CORS_ALLOWED_ORIGINS','').split(',') if item.strip()}
    if origin and origin.rstrip('/') in allowed_origins:
        response.headers['Access-Control-Allow-Origin']=origin
        response.headers['Access-Control-Allow-Credentials']='true'
        response.headers['Access-Control-Allow-Headers']='Content-Type, X-CSRF-Token'
        response.headers['Access-Control-Allow-Methods']='GET, HEAD, POST, PUT, PATCH, DELETE, OPTIONS'
        response.headers['Access-Control-Expose-Headers']='X-CSRF-Token'
        response.headers.add('Vary','Origin')
    if request.path.startswith('/api/'):
        token=session.get('_csrf_token')
        if not token:
            token=secrets.token_urlsafe(32)
            session['_csrf_token']=token
        response.headers['X-CSRF-Token']=token
        response.set_cookie(
            'school_csrf_token',
            token,
            httponly=False,
            secure=app.config['SESSION_COOKIE_SECURE'],
            samesite='Lax',
            max_age=int(app.permanent_session_lifetime.total_seconds()),
            path='/',
        )
    return response


def db():
    return connect_database(DB_PATH)


def now(): return datetime.now(timezone.utc).isoformat()


SCHOOL_TIMEZONE = timezone(timedelta(hours=1))


def password_policy_error(password):
    if len(password) < 12:
        return 'Password must be at least 12 characters long.'
    if not any(char.islower() for char in password) or not any(char.isupper() for char in password):
        return 'Password must contain both uppercase and lowercase letters.'
    if not any(char.isdigit() for char in password) or not any(not char.isalnum() for char in password):
        return 'Password must contain a number and a symbol.'
    return None


PRIVILEGED_MFA_ROLES = {'principal', 'bursar', 'school_nurse'}


def consume_request_rate_limit(action, email=None, identity_limit=10, ip_limit=60, window_minutes=60):
    now_dt = datetime.now(timezone.utc)
    now_value = now_dt.isoformat()
    cutoff = (now_dt - timedelta(minutes=window_minutes)).isoformat()
    buckets = []
    if email:
        identity = sha256(str(email).strip().lower().encode()).hexdigest()
        buckets.append((f'{action}:identity:{identity}', identity_limit))
    if request.remote_addr:
        remote = sha256(str(request.remote_addr).encode()).hexdigest()
        buckets.append((f'{action}:ip:{remote}', ip_limit))
    if not buckets:
        return False
    with db() as conn:
        conn.execute(
            'DELETE FROM api_rate_limit_events WHERE created_at<?',
            ((now_dt - timedelta(days=2)).isoformat(),),
        )
        for bucket, limit in buckets:
            count = conn.execute(
                'SELECT COUNT(*) AS count FROM api_rate_limit_events WHERE bucket=? AND created_at>=?',
                (bucket, cutoff),
            ).fetchone()['count']
            if count >= limit:
                return True
        for bucket, _ in buckets:
            conn.execute(
                'INSERT INTO api_rate_limit_events(id,bucket,created_at) VALUES(?,?,?)',
                (str(uuid.uuid4()), bucket, now_value),
            )
    return False


def _masked_email(email):
    local, separator, domain = str(email or '').partition('@')
    if not separator:
        return 'your email address'
    return f'{local[:1]}{"*" * min(max(len(local) - 1, 2), 6)}@{domain}'


def upload_content_matches(upload, extension):
    stream=upload.stream
    content=stream.read()
    stream.seek(0)
    if not content:
        return False
    if extension in ('.jpg','.jpeg','.png','.gif','.webp'):
        try:
            with Image.open(io.BytesIO(content)) as image:
                expected_format={'.jpg':'JPEG','.jpeg':'JPEG','.png':'PNG','.gif':'GIF','.webp':'WEBP'}[extension]
                if image.format != expected_format or image.width*image.height>25_000_000:
                    return False
                image.verify()
                return True
        except (OSError,UnidentifiedImageError,Image.DecompressionBombError):
            return False
    if extension == '.pdf':
        return b'%PDF-' in content[:1024]
    if extension in ('.doc','.xls','.ppt'):
        return content.startswith(b'\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1')
    if extension in ('.docx','.xlsx','.pptx','.odt'):
        try:
            with zipfile.ZipFile(io.BytesIO(content)) as archive:
                names=set(archive.namelist())
                if '[Content_Types].xml' not in names and extension != '.odt':
                    return False
                required={
                    '.docx':'word/document.xml',
                    '.xlsx':'xl/workbook.xml',
                    '.pptx':'ppt/presentation.xml',
                }
                if extension in required:
                    return required[extension] in names
                info=archive.getinfo('mimetype')
                return info.file_size<=128 and archive.read('mimetype')==b'application/vnd.oasis.opendocument.text'
        except (KeyError, OSError, zipfile.BadZipFile, zipfile.LargeZipFile):
            return False
    if extension in ('.txt','.csv'):
        try:
            content.decode('utf-8-sig')
            return b'\x00' not in content
        except UnicodeDecodeError:
            return False
    return False


def persist_uploaded_file(upload, filename, content_type):
    try:
        file_storage.save_file(upload,filename,content_type)
    except StorageError:
        app.logger.exception('Uploaded file could not be stored.')
        return jsonify(error='File storage is temporarily unavailable.'),503
    return None


EMAIL_SECRET_FIELDS = (
    'smtp_password',
    'brevo_api_key',
    'resend_api_key',
    'gmail_client_secret',
    'gmail_refresh_token',
)
EMAIL_SETTING_FIELDS = (
    'provider', 'sender_email', 'smtp_host', 'smtp_port', 'smtp_tls', 'smtp_ssl',
    'smtp_user', *EMAIL_SECRET_FIELDS, 'gmail_client_id',
)
LEGACY_EMAIL_FIELDS = {
    'smtp_host', 'smtp_port', 'smtp_tls', 'smtp_ssl', 'smtp_user', 'smtp_password',
    'smtp_from', 'email_provider', 'sender_email', 'brevo_api_key', 'resend_api_key',
    'gmail_client_id', 'gmail_client_secret', 'gmail_refresh_token',
}


def _email_config_cipher():
    key = urlsafe_b64encode(sha256((app.config['SECRET_KEY'] + '|email-provider-config-v1').encode()).digest())
    return Fernet(key)


def _paystack_config_cipher():
    key = urlsafe_b64encode(sha256((app.config['SECRET_KEY'] + '|paystack-config-v1').encode()).digest())
    return Fernet(key)


def _read_paystack_config():
    with db() as c:
        row = c.execute('SELECT secret_encrypted,key_mode,updated_at FROM paystack_config WHERE id=1').fetchone()
    if not row:
        return None
    try:
        secret = _paystack_config_cipher().decrypt(row['secret_encrypted'].encode()).decode()
    except (InvalidToken, UnicodeDecodeError) as exc:
        raise RuntimeError('Saved Paystack settings cannot be decrypted. Keep the same SECRET_KEY used when they were saved.') from exc
    return {'secret_key': secret, 'key_mode': row['key_mode'], 'updated_at': row['updated_at']}


class EmailProviderConfigDecryptionError(RuntimeError):
    pass


def _read_email_provider_config():
    with db() as c:
        row = c.execute('SELECT config_encrypted FROM email_provider_config WHERE id=1').fetchone()
    if row:
        try:
            return json.loads(_email_config_cipher().decrypt(row['config_encrypted'].encode()))
        except (InvalidToken, json.JSONDecodeError) as exc:
            raise EmailProviderConfigDecryptionError(
                'Saved email provider settings cannot be decrypted. Restore the original SECRET_KEY in Render, '
                'or reset the saved settings and enter the provider credentials again.'
            ) from exc
    return {}


def _email_config_defaults():
    return {
        'provider': os.environ.get('EMAIL_PROVIDER', 'smtp').strip().lower(),
        'sender_email': os.environ.get('EMAIL_FROM', os.environ.get('SMTP_FROM', os.environ.get('SMTP_USER', ''))).strip(),
        'smtp_host': os.environ.get('SMTP_HOST', '').strip(),
        'smtp_port': str(os.environ.get('SMTP_PORT', '587')),
        'smtp_tls': str(os.environ.get('SMTP_TLS', 'true')).lower() == 'true',
        'smtp_ssl': str(os.environ.get('SMTP_SSL', 'false')).lower() == 'true',
        'smtp_user': os.environ.get('SMTP_USER', '').strip(),
        'smtp_password': os.environ.get('SMTP_PASSWORD', ''),
        'brevo_api_key': os.environ.get('BREVO_API_KEY', ''),
        'resend_api_key': os.environ.get('RESEND_API_KEY', ''),
        'gmail_client_id': os.environ.get('GMAIL_CLIENT_ID', '').strip(),
        'gmail_client_secret': os.environ.get('GMAIL_CLIENT_SECRET', ''),
        'gmail_refresh_token': os.environ.get('GMAIL_REFRESH_TOKEN', ''),
    }


def _effective_email_config():
    config = _email_config_defaults()
    saved = _read_email_provider_config()
    for key, value in saved.items():
        if value is None or value == '':
            continue
        config[key] = value
    return config


def _migrate_legacy_email_settings(c):
    existing = c.execute('SELECT 1 FROM email_provider_config WHERE id=1').fetchone()
    settings_rows = c.execute(
        "SELECT id,data FROM records WHERE entity='SchoolSettings' ORDER BY updated_date DESC"
    ).fetchall()
    if not existing and settings_rows:
        try:
            legacy = json.loads(settings_rows[0]['data'])
        except (TypeError, json.JSONDecodeError):
            legacy = {}
        if not isinstance(legacy, dict):
            legacy = {}
        if any(legacy.get(key) for key in LEGACY_EMAIL_FIELDS):
            config = _email_config_defaults()
            config.update({key: legacy[key] for key in EMAIL_SETTING_FIELDS if key in legacy and legacy[key] not in ('', None)})
            config['sender_email'] = legacy.get('smtp_from') or config.get('sender_email', '')
            encrypted = _email_config_cipher().encrypt(json.dumps(config).encode()).decode()
            c.execute(
                'INSERT INTO email_provider_config(id,config_encrypted,updated_at,updated_by) VALUES(1,?,?,?)',
                (encrypted, now(), 'system:migration'),
            )
    for row in settings_rows:
        try:
            data = json.loads(row['data'])
        except (TypeError, json.JSONDecodeError):
            continue
        if not isinstance(data, dict):
            continue
        if LEGACY_EMAIL_FIELDS.intersection(data):
            for key in LEGACY_EMAIL_FIELDS:
                data.pop(key, None)
            c.execute('UPDATE records SET data=?,updated_date=? WHERE id=?', (json.dumps(data), now(), row['id']))


def smtp_config():
    with db() as c:
        row = c.execute("SELECT data FROM records WHERE entity='SchoolSettings' ORDER BY updated_date DESC LIMIT 1").fetchone()
    cfg = json.loads(row['data']) if row else {}
    email = _effective_email_config()
    return {
        'SCHOOL_NAME': str(cfg.get('school_name') or '').strip(),
        'SCHOOL_LOGO': str(cfg.get('school_logo') or '').strip(),
        'SCHOOL_ADDRESS': str(cfg.get('address') or '').strip(),
        'SCHOOL_PHONE': str(cfg.get('phone') or '').strip(),
        'SCHOOL_EMAIL': str(cfg.get('email') or '').strip(),
        'PUBLIC_BASE_URL': str(
            os.environ.get('PUBLIC_BASE_URL')
            or cfg.get('public_base_url')
            or os.environ.get('RENDER_EXTERNAL_URL')
            or ''
        ).strip(),
        'EMAIL_PROVIDER': str(email.get('provider') or 'smtp').strip().lower(),
        'SMTP_HOST': str(email.get('smtp_host') or '').strip(),
        'SMTP_PORT': str(email.get('smtp_port') or '587'),
        'SMTP_TLS': str(email.get('smtp_tls', True)).lower(),
        'SMTP_SSL': str(email.get('smtp_ssl', False)).lower(),
        'SMTP_USER': str(email.get('smtp_user') or '').strip(),
        'SMTP_PASSWORD': str(email.get('smtp_password') or ''),
        'SMTP_FROM': str(email.get('sender_email') or '').strip(),
        'BREVO_API_KEY': str(email.get('brevo_api_key') or ''),
        'RESEND_API_KEY': str(email.get('resend_api_key') or ''),
        'GMAIL_CLIENT_ID': str(email.get('gmail_client_id') or '').strip(),
        'GMAIL_CLIENT_SECRET': str(email.get('gmail_client_secret') or ''),
        'GMAIL_REFRESH_TOKEN': str(email.get('gmail_refresh_token') or ''),
    }


def email_provider_is_configured():
    try:
        cfg = smtp_config()
    except Exception:
        app.logger.exception('Could not read saved email provider configuration')
        return False
    provider = cfg['EMAIL_PROVIDER']
    if not cfg['SMTP_FROM']:
        return False
    return {
        'smtp': bool(cfg['SMTP_HOST']),
        'brevo': bool(cfg['BREVO_API_KEY']),
        'resend': bool(cfg['RESEND_API_KEY']),
        'gmail': bool(cfg['GMAIL_CLIENT_ID'] and cfg['GMAIL_CLIENT_SECRET'] and cfg['GMAIL_REFRESH_TOKEN']),
    }.get(provider, False)


class PublicBaseUrlError(ValueError):
    pass


def public_base_url():
    configured = smtp_config().get('PUBLIC_BASE_URL', '').rstrip('/')
    if configured:
        validation_error = validate_public_base_url(configured)
        if validation_error:
            raise PublicBaseUrlError(validation_error)
        return configured
    if os.environ.get('APP_ENV', 'development').lower() == 'production':
        return ''
    return request.host_url.rstrip('/') if has_request_context() else ''


@app.errorhandler(PublicBaseUrlError)
def public_base_url_error(error):
    return jsonify(error=str(error)), 503


def validate_public_base_url(value):
    if not value:
        return None
    try:
        parsed = urlsplit(value)
        port = parsed.port
        valid = (
            parsed.scheme in ('http', 'https')
            and bool(parsed.netloc and parsed.hostname)
            and (port is None or 1 <= port <= 65535)
            and parsed.username is None
            and parsed.password is None
            and parsed.path in ('', '/')
            and not parsed.query
            and not parsed.fragment
        )
    except ValueError:
        valid = False
    if not valid:
        return 'Public application URL must be an absolute HTTP or HTTPS origin, such as https://school.example.com.'
    if os.environ.get('APP_ENV', 'development').lower() == 'production' and parsed.scheme != 'https':
        return 'Public application URL must use HTTPS in production.'
    return None


def validate_external_results_url(value):
    if not value:
        return None
    try:
        parsed = urlsplit(value)
        port = parsed.port
        valid = (
            parsed.scheme in ('http', 'https')
            and bool(parsed.netloc and parsed.hostname)
            and (port is None or 1 <= port <= 65535)
            and parsed.username is None
            and parsed.password is None
            and not parsed.fragment
        )
    except ValueError:
        valid = False
    if not valid:
        return 'External results URL must be an absolute HTTP or HTTPS URL.'
    return None


def _email_html_body(body):
    def linkify(text):
        pieces = []
        cursor = 0
        for match in re.finditer(r'https?://[^\s<>]+', text):
            pieces.append(html.escape(text[cursor:match.start()]))
            url = match.group(0)
            clean_url = url.rstrip('.,;:!?)')
            trailing = url[len(clean_url):]
            safe_url = html.escape(clean_url, quote=True)
            pieces.append(f'<a href="{safe_url}" style="color:#176b55;text-decoration:underline">{html.escape(clean_url)}</a>{html.escape(trailing)}')
            cursor = match.end()
        pieces.append(html.escape(text[cursor:]))
        return ''.join(pieces)

    paragraphs = ['<br>'.join(linkify(line) for line in part.splitlines())
                  for part in re.split(r'\n\s*\n', str(body or '')) if part.strip()]
    return ''.join(f'<p style="margin:0 0 16px;line-height:1.6;color:#263238">{part}</p>' for part in paragraphs)


def branded_email_message(to_email, subject, body, branding=None, sender=None, action_label=None):
    cfg = branding or smtp_config()
    school_name = cfg.get('SCHOOL_NAME') or 'Your School'
    logo_uri = cfg.get('SCHOOL_LOGO') or ''
    logo_data = None
    logo_filename = None
    logo_media_type = None
    if logo_uri.startswith('/uploads/'):
        filename = Path(logo_uri.removeprefix('/uploads/')).name
        try:
            candidate_data=file_storage.read(filename)
            media_type,_=mimetypes.guess_type(filename)
            if media_type and media_type.startswith('image/'):
                logo_data=candidate_data
                logo_filename=filename
                logo_media_type=media_type

        except FileNotFoundError:
            pass
        except StorageError:
            app.logger.exception('School logo could not be read from upload storage.')

    image = '<img src="cid:school-logo" alt="" width="64" height="64" style="display:block;width:64px;height:64px;object-fit:contain;border:0;margin:0 auto 12px">' if logo_data else ''
    contacts = [cfg.get('SCHOOL_ADDRESS'), cfg.get('SCHOOL_PHONE'), cfg.get('SCHOOL_EMAIL')]
    contact_line = ' · '.join(html.escape(str(value)) for value in contacts if value)
    footer_contact = f'<p style="margin:8px 0 0;color:#6b7280;font-size:12px">{contact_line}</p>' if contact_line else ''
    safe_name = html.escape(school_name)
    safe_subject = html.escape(str(subject or 'School update'))
    action_html = ''
    if action_label:
        match = re.search(r'https?://[^\s]+', str(body or ''))
        if match:
            action_url = html.escape(match.group(0).rstrip('.,;:!?)'), quote=True)
            action_html = (f'<p style="margin:22px 0;text-align:center"><a href="{action_url}" '
                           f'style="display:inline-block;padding:13px 22px;border-radius:6px;background:#176b55;'
                           f'color:#fff;font-size:14px;font-weight:700;text-decoration:none">{html.escape(action_label)}</a></p>')
    html_body = f'''<!doctype html>
<html><body style="margin:0;background:#f3f6f5;font-family:Arial,Helvetica,sans-serif;color:#263238">
<table role="presentation" width="100%" cellspacing="0" cellpadding="0" style="background:#f3f6f5;padding:32px 12px">
<tr><td align="center"><table role="presentation" width="600" cellspacing="0" cellpadding="0" style="max-width:600px;width:100%;background:#fff;border:1px solid #e3e9e6;border-radius:12px;overflow:hidden">
<tr><td align="center" style="padding:28px 24px 20px;background:#f8fbf9">{image}
<div style="font-size:20px;font-weight:700;letter-spacing:.3px;color:#163d32">{safe_name}</div>
<div style="margin-top:5px;font-size:10px;font-weight:700;letter-spacing:1.5px;color:#63756f">OFFICIAL SCHOOL COMMUNICATION</div></td></tr>
<tr><td style="padding:28px 32px"><h1 style="margin:0 0 22px;font-size:20px;line-height:1.35;color:#163d32">{safe_subject}</h1>
{_email_html_body(body)}{action_html}</td></tr>
<tr><td style="border-top:1px solid #e7ece9;padding:18px 24px;text-align:center;background:#fbfcfb">
<div style="font-size:11px;font-weight:700;letter-spacing:.8px;color:#53665f">{safe_name} · Official School Communication</div>{footer_contact}
</td></tr></table></td></tr></table></body></html>'''

    message = EmailMessage()
    message['Subject'] = subject
    _, sender_address = parseaddr(sender or cfg.get('SMTP_FROM') or '')
    message['From'] = formataddr((school_name, sender_address)) if sender_address else (sender or cfg.get('SMTP_FROM') or '')
    message['To'] = to_email
    message.set_content(str(body or ''))
    message.add_alternative(html_body, subtype='html')
    if logo_data:
        html_part = message.get_payload()[-1]
        maintype, subtype = logo_media_type.split('/', 1)
        html_part.add_related(logo_data, maintype=maintype, subtype=subtype,
                              cid='<school-logo>', disposition='inline', filename=logo_filename)
    return message


def send_mail(to_email, subject, body, action_label=None):
    try:
        cfg = smtp_config()
    except Exception as exc:
        app.logger.exception('Email provider configuration could not be read')
        error = f'{type(exc).__name__}: {exc}'[:1000]
        try: log_email_delivery(to_email, subject, 'failed', error)
        except Exception: pass
        return False, error
    provider = cfg['EMAIL_PROVIDER']
    sender = cfg['SMTP_FROM']
    provider_ready = {
        'smtp': bool(cfg['SMTP_HOST']),
        'brevo': bool(cfg['BREVO_API_KEY']),
        'resend': bool(cfg['RESEND_API_KEY']),
        'gmail': bool(cfg['GMAIL_CLIENT_ID'] and cfg['GMAIL_CLIENT_SECRET'] and cfg['GMAIL_REFRESH_TOKEN']),
    }
    if provider not in provider_ready:
        error = 'Choose SMTP, Brevo, Resend, or Gmail API in School Settings.'
        log_email_delivery(to_email, subject, 'failed', error)
        return False, error
    if not sender or not provider_ready[provider]:
        error = f'{provider.title()} email is not fully configured. Check the provider credentials and sender email in School Settings.'
        log_email_delivery(to_email, subject, 'failed', error)
        return False, error
    try:
        msg = branded_email_message(to_email, subject, body, cfg, sender, action_label)
        if provider == 'smtp':
            port = int(cfg['SMTP_PORT'])
            if cfg['SMTP_SSL'] == 'true':
                with smtplib.SMTP_SSL(cfg['SMTP_HOST'], port, timeout=20) as server:
                    if cfg['SMTP_USER']: server.login(cfg['SMTP_USER'], cfg['SMTP_PASSWORD'])
                    refused = server.send_message(msg)
            else:
                with smtplib.SMTP(cfg['SMTP_HOST'], port, timeout=20) as server:
                    server.ehlo()
                    if cfg['SMTP_TLS'] == 'true': server.starttls(); server.ehlo()
                    if cfg['SMTP_USER']: server.login(cfg['SMTP_USER'], cfg['SMTP_PASSWORD'])
                    refused = server.send_message(msg)
            if refused: raise smtplib.SMTPRecipientsRefused(refused)
        elif provider in ('brevo', 'resend'):
            _send_api_email(provider, cfg, msg)
        else:
            _send_gmail_api_email(cfg, msg)
        log_email_delivery(to_email, subject, 'sent')
        return True, None
    except Exception as exc:
        app.logger.exception('Email delivery failed')
        error = f'{type(exc).__name__}: {exc}'[:1000]
        log_email_delivery(to_email, subject, 'failed', error)
        return False, error


def _email_message_payload(message):
    plain = message.get_body(preferencelist=('plain',)).get_content()
    html_part = message.get_body(preferencelist=('html',))
    html_content = html_part.get_content() if html_part else ''
    attachments = []
    for part in message.walk():
        content_id = part.get('Content-ID')
        if not content_id:
            continue
        content = part.get_payload(decode=True)
        if not content:
            continue
        attachments.append({
            'filename': part.get_filename() or 'school-logo',
            'content': base64.b64encode(content).decode('ascii'),
            'content_id': content_id.strip('<>'),
        })
    return plain, html_content, attachments


def _provider_http_request(url, data, headers):
    req = urllib.request.Request(url, data=data, headers=headers, method='POST')
    try:
        with urllib.request.urlopen(req, timeout=25) as response:
            return response.read()
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode('utf-8', errors='replace')[:500]
        raise RuntimeError(f'Email provider returned HTTP {exc.code}: {detail or exc.reason}') from exc
    except urllib.error.URLError as exc:
        raise RuntimeError(f'Could not connect to the email provider: {exc.reason}') from exc


def _send_api_email(provider, cfg, message):
    plain, html_content, attachments = _email_message_payload(message)
    if provider == 'brevo':
        payload = {
            'sender': {'name': str(message['From']).split('<', 1)[0].strip().strip('"'), 'email': cfg['SMTP_FROM']},
            'to': [{'email': str(message['To'])}],
            'subject': str(message['Subject']),
            'textContent': plain,
            'htmlContent': html_content,
        }
        if attachments:
            payload['attachment'] = [
                {'name': item['filename'], 'content': item['content'], 'contentId': item['content_id']}
                for item in attachments
            ]
        url = 'https://api.brevo.com/v3/smtp/email'
        headers = {'api-key': cfg['BREVO_API_KEY']}
    else:
        payload = {
            'from': str(message['From']),
            'to': [str(message['To'])],
            'subject': str(message['Subject']),
            'text': plain,
            'html': html_content,
        }
        if attachments:
            payload['attachments'] = [
                {'filename': item['filename'], 'content': item['content'], 'content_id': item['content_id']}
                for item in attachments
            ]
        url = 'https://api.resend.com/emails'
        headers = {'Authorization': f"Bearer {cfg['RESEND_API_KEY']}"}
    _provider_http_request(
        url,
        json.dumps(payload).encode(),
        {'Content-Type': 'application/json', **headers},
    )


def _send_gmail_api_email(cfg, message):
    token_data = urlencode({
        'client_id': cfg['GMAIL_CLIENT_ID'],
        'client_secret': cfg['GMAIL_CLIENT_SECRET'],
        'refresh_token': cfg['GMAIL_REFRESH_TOKEN'],
        'grant_type': 'refresh_token',
    }).encode()
    token_response = _provider_http_request(
        'https://oauth2.googleapis.com/token',
        token_data,
        {'Content-Type': 'application/x-www-form-urlencoded'},
    )
    try:
        access_token = json.loads(token_response)['access_token']
    except (KeyError, json.JSONDecodeError) as exc:
        raise RuntimeError('Google OAuth did not return an access token. Check Gmail API OAuth credentials.') from exc
    raw_message = base64.urlsafe_b64encode(message.as_bytes()).decode('ascii').rstrip('=')
    _provider_http_request(
        'https://gmail.googleapis.com/gmail/v1/users/me/messages/send',
        json.dumps({'raw': raw_message}).encode(),
        {'Content-Type': 'application/json', 'Authorization': f'Bearer {access_token}'},
    )


def log_email_delivery(to_email, subject, status, error=None):
    try:
        with db() as c:
            c.execute(
                'INSERT INTO email_delivery_logs(id,recipient,subject,status,error,actor_user_id,created_at) VALUES(?,?,?,?,?,?,?)',
                (str(uuid.uuid4()), str(to_email or '')[:320], str(subject or '')[:250], status,
                 str(error)[:1000] if error else None, session.get('user_id') if has_request_context() else None, now()),
            )
    except database_errors():
        app.logger.exception('Email delivery status could not be recorded')


NOTIFICATION_CATEGORIES = ('finance', 'academics', 'attendance', 'notices', 'requests', 'library', 'admissions', 'approvals', 'operations', 'tutoring')
DEFAULT_NOTIFICATION_PREFERENCES = {category: True for category in NOTIFICATION_CATEGORIES}
DEFAULT_PUSH_PREFERENCES = {category: False for category in NOTIFICATION_CATEGORIES}


def web_push_configuration():
    public_key = os.environ.get('VAPID_PUBLIC_KEY', '').strip()
    private_key = os.environ.get('VAPID_PRIVATE_KEY', '').strip()
    subject = os.environ.get('VAPID_SUBJECT', '').strip()
    return {
        'configured': bool(public_key and private_key and subject),
        'public_key': public_key if public_key and private_key and subject else '',
        'private_key': private_key,
        'subject': subject,
    }


def valid_push_endpoint(value):
    if not isinstance(value, str) or len(value) > 2048:
        return False
    try:
        parsed = urlsplit(value)
        hostname = (parsed.hostname or '').lower().rstrip('.')
        allowed_hosts = (
            hostname == 'fcm.googleapis.com',
            hostname == 'web.push.apple.com' or hostname.endswith('.push.apple.com'),
            hostname.endswith('.push.services.mozilla.com'),
            hostname.endswith('.notify.windows.com'),
        )
        return (
            parsed.scheme == 'https'
            and parsed.username is None
            and parsed.password is None
            and parsed.port in (None, 443)
            and not parsed.fragment
            and any(allowed_hosts)
        )
    except ValueError:
        return False


def send_push_notification(user_id, category, subject, action_url):
    config = web_push_configuration()
    if not config['configured']:
        return
    with db() as c:
        subscriptions = c.execute(
            'SELECT id,endpoint,subscription_json FROM push_subscriptions WHERE user_id=?',
            (user_id,),
        ).fetchall()
    if not subscriptions:
        return
    destination = action_url if isinstance(action_url, str) and action_url.startswith('/') and not action_url.startswith('//') else '/account/notifications'
    payload = json.dumps({
        'title': 'School portal update',
        'body': 'You have a new update. Open the school portal to view it.',
        'url': destination,
        'category': category,
        'tag': f'school-{category}-{uuid.uuid4()}',
    })
    for subscription in subscriptions:
        try:
            webpush(
                subscription_info=json.loads(subscription['subscription_json']),
                data=payload,
                vapid_private_key=config['private_key'],
                vapid_claims={'sub': config['subject']},
                timeout=5,
            )
        except WebPushException as error:
            status = error.response.status_code if error.response is not None else None
            if status in (404, 410):
                with db() as c:
                    c.execute('DELETE FROM push_subscriptions WHERE id=? AND user_id=?', (subscription['id'], user_id))
            else:
                app.logger.warning('Web push delivery failed for user %s (status %s)', user_id, status or 'unavailable')


def notification_destination(user_id, category, subject, body):
    with db() as c:
        row = c.execute('SELECT role FROM auth_users WHERE id=?', (user_id,)).fetchone()
    role = str(row['role'] if row else '')
    text = f'{subject or ""} {body or ""}'.lower()
    if 'fee receipt' in text or 'payment receipt' in text or 'payment approval' in text:
        return '/bursary/receipts' if role == 'bursar' else ('/principal/receipt-approvals' if role == 'principal' else '/admin/finance')
    if 'staff bank' in text or 'bank detail' in text:
        return '/bursary/staff-bank-details' if role == 'bursar' else '/bursary/staff-bank-details'
    if 'school payment account' in text or 'school bank account' in text:
        return '/bursary/school-accounts' if role == 'bursar' else '/principal/approvals'
    if 'student' in text and ('request' in text or 'parent request' in text):
        return '/principal/requests' if role == 'principal' else '/admin/requests'
    if 'admission' in text:
        return '/admin/admissions'
    if 'result' in text or 'academic' in text:
        return '/admin/results' if role in ('admin', 'principal') else '/teacher/results'
    if category == 'tutoring':
        return {'admin': '/admin/tutoring', 'principal': '/principal/tutoring', 'bursar': '/bursary/tutoring', 'teacher': '/teacher/tutoring', 'parent': '/parent/tutoring', 'student': '/student/tutoring'}.get(role, '/account/notifications')
    if category == 'finance':
        return '/principal/finance' if role == 'principal' else ('/bursary' if role == 'bursar' else '/student/finance')
    if category == 'requests':
        return '/principal/requests' if role == 'principal' else '/admin/requests'
    if category == 'admissions':
        return '/admin/admissions'
    if category == 'attendance':
        return {'student': '/student/attendance', 'parent': '/parent/attendance', 'teacher': '/teacher/attendance'}.get(role, '/admin/attendance')
    if category == 'notices':
        return {'student': '/student/notices', 'parent': '/parent/notices', 'teacher': '/teacher/notices'}.get(role, '/admin/resources')
    if category == 'library':
        return '/library' if role == 'librarian' else ('/parent/library' if role == 'parent' else '/student/library')
    if category == 'approvals':
        return '/bursary/approvals' if role == 'bursar' else ('/principal/approvals' if role == 'principal' else '/admin/approvals')
    if category == 'operations':
        return '/account/profile'
    return '/account/notifications'


def notify_user(user_id, category, subject, body, action_label=None, action_url=None):
    if category not in NOTIFICATION_CATEGORIES:
        raise ValueError(f'Unsupported notification category: {category}')
    if action_url is None:
        action_url = notification_destination(user_id, category, subject, body)
    with db() as c:
        user = c.execute("SELECT id,email FROM auth_users WHERE id=? AND account_status='active'", (user_id,)).fetchone()
        if not user:
            return False
        row = c.execute('SELECT email_enabled,preferences_json,push_categories_json FROM notification_preferences WHERE user_id=?', (user_id,)).fetchone()
        # In-app alerts are always stored. Turning off email must never hide an
        # approval task inside the application.
        c.execute('INSERT INTO in_app_notifications(id,user_id,category,subject,body,action_label,created_at,action_url) VALUES(?,?,?,?,?,?,?,?)',
                  (str(uuid.uuid4()), user_id, category, str(subject or 'School notification')[:250], str(body or '')[:4000], action_label, now(), action_url))
    push_preferences = dict(DEFAULT_PUSH_PREFERENCES)
    if row:
        try:
            saved_push_preferences = json.loads(row['push_categories_json'] or '{}')
            if isinstance(saved_push_preferences, dict):
                push_preferences.update({
                    key: value for key, value in saved_push_preferences.items()
                    if key in NOTIFICATION_CATEGORIES and isinstance(value, bool)
                })
        except (TypeError, ValueError):
            app.logger.warning('Invalid saved push preferences for user %s', user_id)
    if push_preferences.get(category, False):
        send_push_notification(user_id, category, subject, action_url)
    preferences = dict(DEFAULT_NOTIFICATION_PREFERENCES)
    if row:
        try:
            preferences.update(json.loads(row['preferences_json'] or '{}'))
        except (TypeError, ValueError):
            app.logger.warning('Invalid notification preferences for user %s; using defaults', user_id)
        if not row['email_enabled'] or not preferences.get(category, True):
            return True
    try:
        sent, error = send_mail(user['email'], subject, body, action_label) if action_label else send_mail(user['email'], subject, body)
    except Exception as exc:
        sent, error = False, f'{type(exc).__name__}: {exc}'[:1000]
        app.logger.exception('Notification email dispatch failed for user %s', user_id)
    if not sent:
        app.logger.warning('Notification email was not sent to user %s: %s', user_id, error)
    return bool(sent)


def notify_email(email, category, subject, body, action_label=None, action_url=None):
    if not email:
        return False
    with db() as c:
        user = c.execute('SELECT id FROM auth_users WHERE lower(email)=? AND account_status=?', (str(email).strip().lower(), 'active')).fetchone()
    return notify_user(user['id'], category, subject, body, action_label, action_url) if user else False


def send_notification_email(email, category, subject, body, action_label=None, action_url=None):
    with db() as c:
        user = c.execute('SELECT id FROM auth_users WHERE lower(email)=? AND account_status=?',
                         (str(email or '').strip().lower(), 'active')).fetchone()
    if user:
        return notify_user(user['id'], category, subject, body, action_label), None
    if action_label:
        return send_mail(email, subject, body, action_label)
    return send_mail(email, subject, body)


def notify_student_contacts(student_id, category, subject, body):
    with db() as c:
        row = c.execute("SELECT data FROM records WHERE id=? AND entity='Student'", (student_id,)).fetchone()
    if not row:
        return
    student = json.loads(row['data'])
    emails = {str(student.get(field) or '').strip().lower() for field in ('user_email', 'student_email', 'guardian_email')}
    for email in emails - {''}:
        notify_email(email, category, subject, body)


def notify_roles(roles, category, subject, body, exclude_user_id=None, action_label=None, action_url=None):
    placeholders = ','.join('?' for _ in roles)
    with db() as c:
        users = c.execute(
            f"SELECT id FROM auth_users WHERE role IN ({placeholders}) AND account_status='active' AND id<>COALESCE(?, '')",
            (*roles, exclude_user_id or ''),
        ).fetchall()
    for user in users:
        notify_user(user['id'], category, subject, body, action_label, action_url)


def notify_notice_recipients(notice):
    audience = notice.get('audience', 'all')
    roles = {
        'all': ('admin', 'principal', 'bursar', 'teacher', 'staff', 'librarian', 'boarding_staff', 'school_nurse', 'student', 'parent'),
        'staff': ('admin', 'principal', 'bursar', 'teacher', 'staff', 'librarian', 'boarding_staff', 'school_nurse'),
        'students': ('student',),
        'parents': ('parent',),
    }.get(audience, ())
    if roles:
        notify_roles(roles, 'notices', 'New school notice',
                     f'{notice.get("title") or "A new school notice is available."}\n\n'
                     f'{notice.get("body") or ""}\n\nAudience: {audience}.')


def payment_notification_body(payment, outcome='approved', decision_note=''):
    details = [
        f'Amount: {payment.get("amount") or "—"}',
        f'Fee: {payment.get("fee_name") or "School fees"}',
        f'Academic period: {payment.get("term") or "—"} · {payment.get("session") or "—"}',
    ]
    if payment.get('reference'):
        details.append(f'Payment reference: {payment["reference"]}')
    if payment.get('receipt_no') and outcome == 'approved':
        details.append(f'Receipt number: {payment["receipt_no"]}')
    base = public_base_url()
    portal_path = '/parent/finance' if payment.get('_has_guardian') else '/student/finance'
    details.append(f'Open the school portal: {base}{portal_path}' if base else
                   'Open the school portal and sign in to view your fee records.')
    if outcome == 'rejected':
        details.append(f'Reason: {decision_note.strip()}' if decision_note and decision_note.strip()
                       else 'Contact the Bursary for clarification.')
        return f'The submitted payment receipt for {payment.get("student_name") or "your student"} was not approved.\n\n' + '\n'.join(details)
    return f'A payment was approved and recorded for {payment.get("student_name") or "your student"}.\n\n' + '\n'.join(details)


def notify_payment_contacts(payment, outcome='approved', decision_note=''):
    """Notify the student and every linked guardian; email guardians, or the student if none exist."""
    student_id = str(payment.get('student_id') or '')
    student_data = {}
    if student_id:
        with db() as c:
            row = c.execute("SELECT data FROM records WHERE id=? AND entity='Student'", (student_id,)).fetchone()
        if row:
            try:
                student_data = json.loads(row['data'])
            except (TypeError, ValueError):
                student_data = {}

    student_email = str(
        payment.get('student_email') or student_data.get('user_email') or student_data.get('student_email') or ''
    ).strip().lower()
    guardian_emails = _student_contact_emails(student_data)
    guardian_emails.discard(student_email)
    guardian_emails.discard('')
    has_guardian = bool(guardian_emails)

    payment_for_message = dict(payment)
    payment_for_message['_has_guardian'] = has_guardian
    subject = (f'Payment approved: {payment.get("fee_name") or "school fees"}'
               if outcome == 'approved' else
               f'Payment receipt not approved: {payment.get("fee_name") or "school fees"}')
    body = payment_notification_body(payment_for_message, outcome, decision_note)
    base = public_base_url()
    student_url = f'{base}/student/finance' if base else '/student/finance'
    guardian_url = f'{base}/parent/finance' if base else '/parent/finance'

    # Keep the in-app notification for the student and every linked parent/guardian.
    recipients = {}
    contacts = [(student_email, student_url)] + [(email, guardian_url) for email in sorted(guardian_emails)]
    for email, target_url in contacts:
        if not email:
            continue
        with db() as c:
            user = c.execute(
                "SELECT id FROM auth_users WHERE lower(email)=? AND account_status='active'",
                (email,),
            ).fetchone()
        if user:
            recipients[user['id']] = target_url
    action_label = 'View payment receipt' if outcome == 'approved' else 'View payment status'
    for user_id, target_url in recipients.items():
        with db() as c:
            c.execute(
                'INSERT INTO in_app_notifications(id,user_id,category,subject,body,action_label,created_at,action_url) VALUES(?,?,?,?,?,?,?,?)',
                (str(uuid.uuid4()), user_id, 'finance', subject, body[:4000], action_label, now(), target_url)
            )

    # Email every recorded guardian. Fall back to the student's email only when
    # the student has no guardian contact recorded.
    email_recipients = sorted(guardian_emails) if has_guardian else ([student_email] if student_email else [])
    target_url = guardian_url if has_guardian else student_url
    for email in email_recipients:
        send_mail(email, subject, body + f'\n\nOpen your fee records: {target_url}', action_label)


def make_invitation(record_id, email, role):
    base = public_base_url()
    if not base:
        return {
            'email_sent': False,
            'invite_url': '',
            'email_error': 'Set the Public application URL in School Settings or PUBLIC_BASE_URL before sending invitation links.',
        }
    token = secrets.token_urlsafe(32)
    expires = (datetime.now(timezone.utc) + timedelta(days=7)).isoformat()
    with db() as c:
        c.execute('DELETE FROM invite_tokens WHERE record_id=?', (record_id,))
        c.execute('INSERT INTO invite_tokens(token,record_id,email,expires_at,created_at) VALUES(?,?,?,?,?)', (sha256(token.encode()).hexdigest(),record_id,email,expires,now()))
    link = f'{base}/register?invite={token}&email={quote(email)}'
    school_name = smtp_config().get('SCHOOL_NAME') or 'Your School'
    account_type = {'parent': 'Parent/Guardian', 'student': 'Student', 'bursar': 'Bursary', 'principal': 'Principal',
                    'teacher': 'Teacher', 'librarian': 'Librarian', 'school_nurse': 'School Nurse'}.get(role, role.title())
    body = (
        f'Dear {account_type},\n\nWelcome to {school_name}.\n\n'
        'An account has been created for you on the school portal. You can use the portal to access the school services and information available to your account.\n\n'
        f'Your account details\nEmail: {email}\nAccount type: {account_type}\n\n'
        f'Activate your account and create your password using this secure link (valid for 7 days):\n{link}\n\n'
        'If you need assistance, please contact the school office using the contact details below. '
        'If you were not expecting this invitation, please ignore this message.\n\nKind regards,\nThe School Administration'
    )
    sent, error = send_mail(email, f'{school_name} portal account invitation', body, 'Access your school portal')
    return {'email_sent': sent, 'invite_url': link, 'email_error': error}




def migrate_schema(c):
    """Additive migrations only: preserve existing school records and accounts."""
    auth_user_columns={row['name'] for row in c.execute('PRAGMA table_info(auth_users)').fetchall()}
    if 'email_verified' not in auth_user_columns:
        c.execute('ALTER TABLE auth_users ADD COLUMN email_verified INTEGER NOT NULL DEFAULT 1')
    if 'session_version' not in auth_user_columns:
        c.execute('ALTER TABLE auth_users ADD COLUMN session_version INTEGER NOT NULL DEFAULT 0')
    c.execute("CREATE TABLE IF NOT EXISTS schema_migrations (version INTEGER PRIMARY KEY, applied_at TEXT NOT NULL)")
    c.execute("CREATE TABLE IF NOT EXISTS academic_sessions (id TEXT PRIMARY KEY, name TEXT UNIQUE NOT NULL, starts_on TEXT, ends_on TEXT, created_by TEXT NOT NULL, created_at TEXT NOT NULL)")
    c.execute("CREATE TABLE IF NOT EXISTS academic_terms (id TEXT PRIMARY KEY, session_id TEXT NOT NULL REFERENCES academic_sessions(id), name TEXT NOT NULL, starts_on TEXT, ends_on TEXT, resumption_on TEXT, exam_starts_on TEXT, exam_ends_on TEXT, closing_on TEXT, breaks_json TEXT NOT NULL DEFAULT '[]', holidays_json TEXT NOT NULL DEFAULT '[]', is_active INTEGER NOT NULL DEFAULT 0, status TEXT NOT NULL DEFAULT 'planned' CHECK(status IN ('planned','open','exams','closing','finished')), created_by TEXT NOT NULL, created_at TEXT NOT NULL, UNIQUE(session_id,name))")
    term_columns={row['name'] for row in c.execute('PRAGMA table_info(academic_terms)').fetchall()}
    if 'status' not in term_columns:
        c.execute("ALTER TABLE academic_terms ADD COLUMN status TEXT NOT NULL DEFAULT 'planned'")
    c.execute("UPDATE academic_terms SET status='open' WHERE is_active=1 AND status='planned'")
    c.execute("CREATE UNIQUE INDEX IF NOT EXISTS idx_one_active_term ON academic_terms(is_active) WHERE is_active=1")
    c.execute("CREATE TABLE IF NOT EXISTS approval_requests (id TEXT PRIMARY KEY, kind TEXT NOT NULL, payload_json TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'pending', requested_by TEXT NOT NULL, requested_at TEXT NOT NULL, reviewed_by TEXT, reviewed_at TEXT, decision_note TEXT)")
    c.execute("CREATE TABLE IF NOT EXISTS fee_payment_submissions (id TEXT PRIMARY KEY, student_id TEXT NOT NULL, student_name TEXT NOT NULL, amount REAL NOT NULL CHECK(amount>0), paid_on TEXT NOT NULL, reference TEXT, receipt_uri TEXT NOT NULL, session TEXT NOT NULL, term TEXT NOT NULL, submitted_by TEXT NOT NULL, submitted_at TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'pending' CHECK(status IN ('pending','approved','rejected')), reviewed_by TEXT, reviewed_at TEXT, decision_note TEXT, payment_record_id TEXT)")
    receipt_columns={row['name'] for row in c.execute('PRAGMA table_info(fee_payment_submissions)').fetchall()}
    for column, definition in [('fee_id',"TEXT NOT NULL DEFAULT ''"),('fee_name',"TEXT NOT NULL DEFAULT ''"),('fee_category',"TEXT NOT NULL DEFAULT 'school_fee'"),('class_arm_name',"TEXT NOT NULL DEFAULT ''"),('admission_no',"TEXT NOT NULL DEFAULT ''")]:
        if column not in receipt_columns: c.execute(f'ALTER TABLE fee_payment_submissions ADD COLUMN {column} {definition}')
    c.execute("CREATE TABLE IF NOT EXISTS optional_subject_selections (id TEXT PRIMARY KEY, student_id TEXT NOT NULL, class_key TEXT NOT NULL, session_id TEXT NOT NULL, term_id TEXT NOT NULL, subject_ids_json TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'confirmed', requested_at TEXT NOT NULL, UNIQUE(student_id,session_id))")
    c.execute("CREATE TABLE IF NOT EXISTS subject_change_requests (id TEXT PRIMARY KEY, selection_id TEXT NOT NULL, requested_subject_ids_json TEXT NOT NULL, reason TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'pending', requested_by TEXT NOT NULL, requested_at TEXT NOT NULL, reviewed_by TEXT, reviewed_at TEXT, decision_note TEXT)")
    c.execute("CREATE TABLE IF NOT EXISTS school_audit_log (id TEXT PRIMARY KEY, actor_id TEXT, actor_role TEXT, action TEXT NOT NULL, target_type TEXT, target_id TEXT, details_json TEXT NOT NULL DEFAULT '{}', created_at TEXT NOT NULL)")
    c.execute("CREATE TABLE IF NOT EXISTS admin_handover_requests (id TEXT PRIMARY KEY, initiated_by TEXT NOT NULL, replacement_user_id TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'pending', created_at TEXT NOT NULL, accepted_at TEXT, completed_at TEXT, details_json TEXT NOT NULL DEFAULT '{}')")
    # v2: authoritative per-class subject rules; selection limits are never trusted from clients.
    c.execute("CREATE TABLE IF NOT EXISTS subject_rules (id TEXT PRIMARY KEY, class_key TEXT NOT NULL, subject_id TEXT NOT NULL, requirement TEXT NOT NULL CHECK(requirement IN ('compulsory','optional','unavailable')), created_by TEXT NOT NULL, updated_at TEXT NOT NULL, UNIQUE(class_key,subject_id))")
    c.execute("CREATE TABLE IF NOT EXISTS optional_subject_limits (class_key TEXT PRIMARY KEY, mode TEXT NOT NULL CHECK(mode IN ('fixed','range')), min_count INTEGER NOT NULL, max_count INTEGER NOT NULL, updated_by TEXT NOT NULL, updated_at TEXT NOT NULL, CHECK(min_count >= 0 AND max_count >= min_count))")
    c.execute("CREATE INDEX IF NOT EXISTS idx_subject_change_selection ON subject_change_requests(selection_id,status)")
    c.execute("CREATE TABLE IF NOT EXISTS promotion_history (id TEXT PRIMARY KEY, student_id TEXT NOT NULL, student_name TEXT NOT NULL, admission_number TEXT, from_class TEXT, to_class TEXT NOT NULL, session_id TEXT NOT NULL, promotion_date TEXT NOT NULL, changed_by TEXT NOT NULL, created_at TEXT NOT NULL)")
    c.execute("CREATE TABLE IF NOT EXISTS student_transfer_history (id TEXT PRIMARY KEY, student_id TEXT NOT NULL, student_name TEXT NOT NULL, admission_number TEXT, from_class TEXT, to_class TEXT NOT NULL, transfer_date TEXT NOT NULL, reason TEXT NOT NULL DEFAULT '', changed_by TEXT NOT NULL, created_at TEXT NOT NULL)")
    c.execute("CREATE TABLE IF NOT EXISTS staff_attendance (id TEXT PRIMARY KEY, staff_id TEXT NOT NULL, staff_name TEXT NOT NULL, attendance_date TEXT NOT NULL, status TEXT NOT NULL CHECK(status IN ('Present','Absent','Late','Excused')), arrival_time TEXT, session_id TEXT, term_id TEXT, recorded_by TEXT NOT NULL, created_at TEXT NOT NULL, UNIQUE(staff_id,attendance_date))")
    c.execute("CREATE TABLE IF NOT EXISTS syllabus_topics (id TEXT PRIMARY KEY, subject_id TEXT NOT NULL, class_key TEXT NOT NULL, session_id TEXT NOT NULL, term_id TEXT NOT NULL, title TEXT NOT NULL, notes TEXT DEFAULT '', status TEXT NOT NULL DEFAULT 'not_started' CHECK(status IN ('not_started','in_progress','completed')), created_by TEXT NOT NULL, reviewed_by TEXT, reviewed_at TEXT, created_at TEXT NOT NULL)")
    syllabus_columns={row['name'] for row in c.execute('PRAGMA table_info(syllabus_topics)').fetchall()}
    if 'week_number' not in syllabus_columns:
        c.execute('ALTER TABLE syllabus_topics ADD COLUMN week_number INTEGER NOT NULL DEFAULT 1')
    c.execute("CREATE TABLE IF NOT EXISTS timetable_entries (id TEXT PRIMARY KEY, session_id TEXT NOT NULL, term_id TEXT NOT NULL, class_key TEXT NOT NULL, subject_id TEXT NOT NULL, teacher_id TEXT NOT NULL, room TEXT, weekday INTEGER NOT NULL CHECK(weekday BETWEEN 1 AND 7), period TEXT NOT NULL, created_by TEXT NOT NULL, created_at TEXT NOT NULL)")
    c.execute("CREATE TABLE IF NOT EXISTS result_reviews (id TEXT PRIMARY KEY, result_record_id TEXT NOT NULL, class_key TEXT NOT NULL, subject_id TEXT NOT NULL, teacher_id TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'submitted' CHECK(status IN ('submitted','correction_requested','approved','rejected')), correction_note TEXT, reviewed_by TEXT, reviewed_at TEXT, created_at TEXT NOT NULL)")
    c.execute("CREATE TABLE IF NOT EXISTS library_books (id TEXT PRIMARY KEY, title TEXT NOT NULL, author TEXT, category TEXT, isbn TEXT, copies INTEGER NOT NULL DEFAULT 1 CHECK(copies>=0), created_by TEXT NOT NULL, created_at TEXT NOT NULL)")
    c.execute("CREATE TABLE IF NOT EXISTS library_loans (id TEXT PRIMARY KEY, book_id TEXT NOT NULL REFERENCES library_books(id), borrower_id TEXT NOT NULL, borrower_name TEXT NOT NULL, borrowed_at TEXT NOT NULL, due_at TEXT NOT NULL, returned_at TEXT, status TEXT NOT NULL DEFAULT 'borrowed' CHECK(status IN ('borrowed','returned','lost','damaged')), processed_by TEXT NOT NULL, created_at TEXT NOT NULL)")
    c.execute("CREATE TABLE IF NOT EXISTS recovery_links (token_hash TEXT PRIMARY KEY, target_user_id TEXT NOT NULL, target_email TEXT NOT NULL, generated_by TEXT NOT NULL, created_at TEXT NOT NULL, expires_at TEXT NOT NULL, used_at TEXT, revoked_at TEXT)")
    c.execute("CREATE TABLE IF NOT EXISTS email_change_requests (id TEXT PRIMARY KEY, user_id TEXT NOT NULL, new_email TEXT NOT NULL, code_hash TEXT NOT NULL, expires_at TEXT NOT NULL, created_at TEXT NOT NULL, verified_at TEXT)")
    c.execute("CREATE TABLE IF NOT EXISTS notification_preferences (user_id TEXT PRIMARY KEY REFERENCES auth_users(id) ON DELETE CASCADE, email_enabled INTEGER NOT NULL DEFAULT 1, preferences_json TEXT NOT NULL DEFAULT '{}', push_categories_json TEXT NOT NULL DEFAULT '{}', updated_at TEXT NOT NULL)")
    notification_preference_columns={row['name'] for row in c.execute('PRAGMA table_info(notification_preferences)').fetchall()}
    if 'push_categories_json' not in notification_preference_columns:
        c.execute("ALTER TABLE notification_preferences ADD COLUMN push_categories_json TEXT NOT NULL DEFAULT '{}'")
    c.execute("CREATE TABLE IF NOT EXISTS in_app_notifications (id TEXT PRIMARY KEY, user_id TEXT NOT NULL REFERENCES auth_users(id) ON DELETE CASCADE, category TEXT NOT NULL, subject TEXT NOT NULL, body TEXT NOT NULL, action_label TEXT, created_at TEXT NOT NULL, read_at TEXT)")
    notification_columns={row['name'] for row in c.execute('PRAGMA table_info(in_app_notifications)').fetchall()}
    if 'action_url' not in notification_columns: c.execute('ALTER TABLE in_app_notifications ADD COLUMN action_url TEXT')
    c.execute('CREATE INDEX IF NOT EXISTS idx_in_app_notifications_user_created ON in_app_notifications(user_id,created_at DESC)')
    c.execute("CREATE TABLE IF NOT EXISTS auth_passkeys (credential_id TEXT PRIMARY KEY, user_id TEXT NOT NULL REFERENCES auth_users(id) ON DELETE CASCADE, credential_public_key TEXT NOT NULL, sign_count BIGINT NOT NULL DEFAULT 0, transports_json TEXT NOT NULL DEFAULT '[]', created_at TEXT NOT NULL, last_used_at TEXT)")
    c.execute('CREATE INDEX IF NOT EXISTS idx_auth_passkeys_user ON auth_passkeys(user_id,created_at)')
    c.execute("CREATE TABLE IF NOT EXISTS auth_passkey_challenges (id_hash TEXT PRIMARY KEY, challenge TEXT NOT NULL, user_id TEXT, purpose TEXT NOT NULL CHECK(purpose IN ('registration','authentication')), expires_at TEXT NOT NULL, created_at TEXT NOT NULL)")
    c.execute("CREATE TABLE IF NOT EXISTS push_subscriptions (id TEXT PRIMARY KEY, user_id TEXT NOT NULL REFERENCES auth_users(id) ON DELETE CASCADE, endpoint TEXT NOT NULL UNIQUE, subscription_json TEXT NOT NULL, created_at TEXT NOT NULL, updated_at TEXT NOT NULL)")
    c.execute('CREATE INDEX IF NOT EXISTS idx_push_subscriptions_user ON push_subscriptions(user_id)')
    c.execute("CREATE TABLE IF NOT EXISTS user_portal_roles (id TEXT PRIMARY KEY, user_id TEXT NOT NULL REFERENCES auth_users(id) ON DELETE CASCADE, portal_role TEXT NOT NULL CHECK(portal_role IN ('teacher','parent')), granted_by TEXT NOT NULL, granted_at TEXT NOT NULL, revoked_at TEXT)")
    c.execute("CREATE UNIQUE INDEX IF NOT EXISTS idx_user_portal_roles_active ON user_portal_roles(user_id,portal_role) WHERE revoked_at IS NULL")
    c.execute("CREATE TABLE IF NOT EXISTS staff_bank_change_requests (id TEXT PRIMARY KEY, staff_id TEXT NOT NULL, user_id TEXT NOT NULL, encrypted_payload TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'pending' CHECK(status IN ('pending','approved','rejected')), submitted_at TEXT NOT NULL, reviewed_by TEXT, reviewed_at TEXT, decision_note TEXT)")
    c.execute('CREATE INDEX IF NOT EXISTS idx_staff_bank_change_status ON staff_bank_change_requests(status,submitted_at DESC)')
    c.execute("CREATE UNIQUE INDEX IF NOT EXISTS idx_staff_bank_change_one_pending ON staff_bank_change_requests(staff_id) WHERE status='pending'")
    c.execute("CREATE TABLE IF NOT EXISTS email_delivery_logs (id TEXT PRIMARY KEY, recipient TEXT NOT NULL, subject TEXT NOT NULL, status TEXT NOT NULL CHECK(status IN ('sent','failed')), error TEXT, actor_user_id TEXT, created_at TEXT NOT NULL)")
    c.execute('CREATE INDEX IF NOT EXISTS idx_email_delivery_logs_created ON email_delivery_logs(created_at DESC)')
    c.execute("CREATE TABLE IF NOT EXISTS public_site_settings (id INTEGER PRIMARY KEY CHECK(id=1), content_json TEXT NOT NULL DEFAULT '{}', updated_at TEXT NOT NULL, updated_by TEXT)")
    c.execute("CREATE TABLE IF NOT EXISTS admission_applications (id TEXT PRIMARY KEY, reference TEXT NOT NULL UNIQUE, print_token_hash TEXT NOT NULL UNIQUE, application_json TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'submitted' CHECK(status IN ('submitted','exam_scheduled','not_passed','admitted')), exam_date TEXT, exam_time TEXT, exam_venue TEXT, admin_note TEXT, student_id TEXT, created_at TEXT NOT NULL, updated_at TEXT NOT NULL, reviewed_by TEXT)")
    c.execute("CREATE INDEX IF NOT EXISTS idx_admission_status ON admission_applications(status,created_at)")
    # v4: durable report-card archive and controlled payroll lifecycle.
    c.execute("CREATE TABLE IF NOT EXISTS report_card_archive (id TEXT PRIMARY KEY, student_id TEXT NOT NULL, student_name TEXT NOT NULL, admission_no TEXT, class_arm_id TEXT, class_arm_name TEXT, session_name TEXT NOT NULL, term_name TEXT NOT NULL, session_id TEXT NOT NULL, term_id TEXT NOT NULL, results_json TEXT NOT NULL, published_by TEXT NOT NULL, published_at TEXT NOT NULL, UNIQUE(student_id,session_id,term_id))")
    c.execute("CREATE INDEX IF NOT EXISTS idx_report_archive_search ON report_card_archive(student_id,admission_no,class_arm_name,session_name,term_name)")
    c.execute("CREATE TABLE IF NOT EXISTS salary_profiles (id TEXT PRIMARY KEY, staff_id TEXT NOT NULL, staff_name TEXT NOT NULL, salary_amount REAL NOT NULL CHECK(salary_amount>=0), effective_from TEXT NOT NULL, approval_id TEXT NOT NULL UNIQUE, approved_by TEXT NOT NULL, created_at TEXT NOT NULL)")
    c.execute("CREATE TABLE IF NOT EXISTS salary_payment_records (id TEXT PRIMARY KEY, approval_id TEXT NOT NULL, staff_id TEXT NOT NULL, staff_name TEXT NOT NULL, amount REAL NOT NULL CHECK(amount>0), paid_on TEXT NOT NULL, method TEXT, period TEXT, processed_by TEXT NOT NULL, created_at TEXT NOT NULL)")
    c.execute("CREATE INDEX IF NOT EXISTS idx_salary_payments_staff ON salary_payment_records(staff_id,paid_on)")
    c.execute("CREATE TABLE IF NOT EXISTS curriculum_documents (id TEXT PRIMARY KEY, title TEXT NOT NULL, subject_id TEXT NOT NULL, class_key TEXT NOT NULL, session_id TEXT NOT NULL, term_id TEXT NOT NULL, file_uri TEXT NOT NULL, file_name TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'pending', uploaded_by TEXT NOT NULL, reviewed_by TEXT, reviewed_at TEXT, created_at TEXT NOT NULL)")
    # v6: versioned school payment accounts and encrypted staff payout details.
    c.execute("CREATE TABLE IF NOT EXISTS school_payment_accounts (id TEXT PRIMARY KEY, bank_name TEXT NOT NULL, account_name TEXT NOT NULL, account_number TEXT NOT NULL, purpose TEXT NOT NULL DEFAULT 'school_fees', instructions TEXT DEFAULT '', status TEXT NOT NULL DEFAULT 'pending' CHECK(status IN ('pending','active','rejected','inactive')), submitted_by TEXT NOT NULL, reviewed_by TEXT, submitted_at TEXT NOT NULL, reviewed_at TEXT, decision_note TEXT)")
    c.execute("CREATE TABLE IF NOT EXISTS paystack_transactions (id TEXT PRIMARY KEY, reference TEXT NOT NULL UNIQUE, student_id TEXT NOT NULL, fee_id TEXT NOT NULL, fee_name TEXT NOT NULL, amount_kobo INTEGER NOT NULL CHECK(amount_kobo>0), session TEXT NOT NULL, term TEXT NOT NULL, initiated_by TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'pending' CHECK(status IN ('pending','success','failed')), payment_record_id TEXT, gateway_response TEXT, created_at TEXT NOT NULL, verified_at TEXT)")
    c.execute('CREATE INDEX IF NOT EXISTS idx_paystack_student_status ON paystack_transactions(student_id,status,created_at)')
    c.execute("CREATE INDEX IF NOT EXISTS idx_school_payment_accounts_status ON school_payment_accounts(status,purpose,submitted_at)")
    c.execute("CREATE TABLE IF NOT EXISTS staff_bank_details (staff_id TEXT PRIMARY KEY, encrypted_payload TEXT NOT NULL, updated_at TEXT NOT NULL, updated_by TEXT NOT NULL)")
    c.execute("CREATE TABLE IF NOT EXISTS student_health_records (student_id TEXT PRIMARY KEY REFERENCES records(id) ON DELETE CASCADE, encrypted_payload TEXT NOT NULL, updated_at TEXT NOT NULL, updated_by TEXT NOT NULL)")
    c.execute("CREATE TABLE IF NOT EXISTS school_import_previews (id TEXT PRIMARY KEY, user_id TEXT NOT NULL, entity TEXT NOT NULL, encrypted_payload TEXT NOT NULL, expires_at TEXT NOT NULL, created_at TEXT NOT NULL)")
    c.execute("CREATE TABLE IF NOT EXISTS external_exam_candidates (id TEXT PRIMARY KEY, student_id TEXT NOT NULL REFERENCES records(id) ON DELETE CASCADE, exam_type TEXT NOT NULL CHECK(exam_type IN ('WAEC','NECO','BECE')), exam_year INTEGER NOT NULL, candidate_number TEXT, exam_center TEXT NOT NULL DEFAULT '', created_by TEXT NOT NULL, created_at TEXT NOT NULL, updated_at TEXT NOT NULL, UNIQUE(student_id,exam_type,exam_year), UNIQUE(exam_type,exam_year,candidate_number))")
    c.execute("CREATE TABLE IF NOT EXISTS external_exam_subjects (id TEXT PRIMARY KEY, candidate_id TEXT NOT NULL REFERENCES external_exam_candidates(id) ON DELETE CASCADE, subject TEXT NOT NULL, grade TEXT NOT NULL DEFAULT '', score REAL, result_date TEXT, updated_at TEXT NOT NULL, updated_by TEXT NOT NULL, UNIQUE(candidate_id,subject))")
    c.execute("CREATE INDEX IF NOT EXISTS idx_external_exam_candidates_filter ON external_exam_candidates(exam_type,exam_year,student_id)")
    c.execute("CREATE TABLE IF NOT EXISTS admission_number_counters (admission_year TEXT PRIMARY KEY, last_number INTEGER NOT NULL DEFAULT 0, updated_at TEXT NOT NULL)")
    c.execute("CREATE TABLE IF NOT EXISTS staff_privileges (id TEXT PRIMARY KEY, user_id TEXT NOT NULL, privilege_key TEXT NOT NULL, granted_by TEXT NOT NULL, created_at TEXT NOT NULL, starts_at TEXT NOT NULL, expires_at TEXT, revoked_at TEXT, note TEXT NOT NULL DEFAULT '')")
    c.execute("CREATE TABLE IF NOT EXISTS staff_admin_access (user_id TEXT PRIMARY KEY, restrict_admin INTEGER NOT NULL DEFAULT 0, updated_by TEXT NOT NULL, updated_at TEXT NOT NULL)")
    c.execute("CREATE TABLE IF NOT EXISTS boarding_attendance (id TEXT PRIMARY KEY, student_id TEXT NOT NULL, attendance_date TEXT NOT NULL, status TEXT NOT NULL CHECK(status IN ('present','absent','late','away')), note TEXT NOT NULL DEFAULT '', recorded_by TEXT NOT NULL, recorded_at TEXT NOT NULL, UNIQUE(student_id,attendance_date))")
    c.execute("CREATE TABLE IF NOT EXISTS boarding_leave_requests (id TEXT PRIMARY KEY, student_id TEXT NOT NULL, requested_by TEXT NOT NULL, reason TEXT NOT NULL, destination TEXT NOT NULL DEFAULT '', departure_at TEXT NOT NULL, return_at TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'pending' CHECK(status IN ('pending','approved','rejected')), decision_note TEXT NOT NULL DEFAULT '', reviewed_by TEXT, reviewed_at TEXT, created_at TEXT NOT NULL)")
    c.execute("CREATE TABLE IF NOT EXISTS boarding_incidents (id TEXT PRIMARY KEY, student_id TEXT NOT NULL, category TEXT NOT NULL, description TEXT NOT NULL, occurred_at TEXT NOT NULL, action_taken TEXT NOT NULL DEFAULT '', reported_by TEXT NOT NULL, created_at TEXT NOT NULL)")
    c.execute("CREATE INDEX IF NOT EXISTS idx_staff_privileges_user_active ON staff_privileges(user_id,revoked_at,starts_at,expires_at)")
    c.execute("CREATE INDEX IF NOT EXISTS idx_admission_number_year ON admission_number_counters(admission_year)")
    c.execute("INSERT OR IGNORE INTO schema_migrations(version,applied_at) VALUES(9,?)", (now(),))
    c.execute("INSERT OR IGNORE INTO schema_migrations(version,applied_at) VALUES(10,?)", (now(),))
    c.execute("INSERT OR IGNORE INTO schema_migrations(version,applied_at) VALUES(11,?)", (now(),))
    c.execute("INSERT OR IGNORE INTO schema_migrations(version,applied_at) VALUES(12,?)", (now(),))
    c.execute("INSERT OR IGNORE INTO schema_migrations(version,applied_at) VALUES(13,?)", (now(),))
    c.execute("CREATE TABLE IF NOT EXISTS login_attempts (id INTEGER PRIMARY KEY AUTOINCREMENT, email TEXT NOT NULL, ip_address TEXT NOT NULL, attempted_at TEXT NOT NULL, success INTEGER NOT NULL DEFAULT 0)")
    c.execute("CREATE INDEX IF NOT EXISTS idx_login_attempts_lookup ON login_attempts(email,ip_address,attempted_at)")
    c.execute("INSERT OR IGNORE INTO schema_migrations(version,applied_at) VALUES(6,?)", (now(),))
    c.execute("INSERT OR IGNORE INTO schema_migrations(version,applied_at) VALUES(4,?)", (now(),))
    c.execute("INSERT OR IGNORE INTO schema_migrations(version,applied_at) VALUES(5,?)", (now(),))
    c.execute("INSERT OR IGNORE INTO schema_migrations(version,applied_at) VALUES(1,?)", (now(),))
    c.execute("INSERT OR IGNORE INTO schema_migrations(version,applied_at) VALUES(2,?)", (now(),))
    c.execute("INSERT OR IGNORE INTO schema_migrations(version,applied_at) VALUES(3,?)", (now(),))
    c.execute("INSERT OR IGNORE INTO schema_migrations(version,applied_at) VALUES(7,?)", (now(),))


def _bank_cipher():
    # Derive a dedicated Fernet key from SECRET_KEY; changing SECRET_KEY requires a
    # planned key rotation because it also protects these encrypted payout details.
    key = urlsafe_b64encode(sha256((app.config['SECRET_KEY'] + '|staff-bank-details-v1').encode()).digest())
    return Fernet(key)


def _student_health_cipher():
    key = urlsafe_b64encode(sha256((app.config['SECRET_KEY'] + '|student-health-records-v1').encode()).digest())
    return Fernet(key)


def _school_import_cipher():
    key = urlsafe_b64encode(sha256((app.config['SECRET_KEY'] + '|school-import-preview-v1').encode()).digest())
    return Fernet(key)


def _staff_record_for_user(conn, user):
    email = str(user.get('email') or '').lower()
    staff = conn.execute("SELECT id,data FROM records WHERE entity='StaffProfile' AND lower(json_extract(data,'$.email'))=? ORDER BY updated_date DESC LIMIT 1", (email,)).fetchone()
    if staff:
        return staff
    if str(user.get('primary_role') or user.get('role') or '') not in _staff_roles():
        return None
    account = conn.execute('SELECT id,full_name,role,email FROM auth_users WHERE id=?', (user.get('id'),)).fetchone()
    if not account:
        return None
    # Some older staff logins have a PortalProfile but no StaffProfile. Promote the
    # existing profile data into the staff directory once so payroll and bank details
    # use the same permanent staff record for Principal, Admin, Bursary and Librarian.
    portal = conn.execute("SELECT data FROM records WHERE entity='PortalProfile' AND lower(json_extract(data,'$.email'))=? ORDER BY updated_date DESC LIMIT 1", (email,)).fetchone()
    try:
        profile = json.loads(portal['data']) if portal else {}
    except (TypeError, ValueError):
        profile = {}
    profile.update(email=account['email'],full_name=profile.get('full_name') or account['full_name'],role=account['role'],active=True)
    staff_id=str(uuid.uuid4()); stamp=now()
    conn.execute('INSERT INTO records(id,entity,data,created_date,updated_date) VALUES(?,?,?,?,?)',(staff_id,'StaffProfile',json.dumps(profile),stamp,stamp))
    return {'id':staff_id,'data':json.dumps(profile)}

def _staff_roles():
    return ('teacher','staff','principal','bursar','librarian','boarding_staff','school_nurse','admin')


STAFF_PRIVILEGE_CATALOG = {
    'register_students': ('Register students', 'Create student admission records.'),
    'edit_students': ('Edit student records', 'View and update student records.'),
    'delete_students': ('Delete student records', 'Remove student records where the system permits deletion.'),
    'assign_teachers': ('Assign teachers and subjects', 'Manage teacher, subject and form-teacher assignments.'),
    'manage_classes': ('Manage classes and subjects', 'Manage class arms, tracks and subject configuration.'),
    'manage_timetable': ('Manage class timetable', 'Create and update the regular school timetable.'),
    'manage_exam_timetable': ('Manage examination timetable', 'Create and update examination timetable entries.'),
    'manage_staff_attendance': ('Manage staff attendance', 'View and record daily staff attendance.'),
    'manage_student_attendance': ('Manage student attendance', 'View and manage student attendance records.'),
    'approve_requests': ('Review approval requests', 'Review supported fee, salary and academic approval requests.'),
    'manage_portal_requests': ('Respond to student and parent requests', 'Review, update and respond to student/parent portal requests.'),
    'approve_finance': ('Approve financial changes and payments', 'Approve fee and staff-payment proposals, subject to separation-of-duties checks.'),
    'approve_results': ('Approve results and publication', 'Review result approvals and report-card publication requests.'),
    'approve_documents': ('Approve school documents', 'Review documents submitted for school approval.'),
    'manage_admissions': ('Manage admission applications', 'Review and decide submitted admission applications.'),
    'manage_academic_sessions': ('Manage academic sessions and terms', 'Create academic sessions and manage term stages.'),
    'manage_notices': ('Manage school notices and calendar', 'Create and update school notices and calendar events.'),
    'manage_documents': ('Manage school documents', 'Manage authorised school document and resource workflows.'),
    'manage_library': ('Manage library', 'Manage book catalogue and library loans.'),
    'manage_staff_records': ('Manage staff records', 'View and update staff directory records.'),
    'manage_boarding': ('Manage boarding operations', 'Manage boarder allocations, roll-call, routine leave approvals, and boarding incidents.'),
    'approve_boarding_overnight': ('Approve overnight boarding leave', 'Approve overnight or exceptional boarding leave requests.'),
    'view_boarding_incidents': ('View boarding welfare incidents', 'View confidential boarding welfare and incident records.'),
}


def has_staff_privilege(user, privilege_key, conn=None):
    if not user or (user.get('primary_role') or user.get('role')) not in _staff_roles() or privilege_key not in STAFF_PRIVILEGE_CATALOG:
        return False
    if not has_request_context():
        owns_connection = conn is None
        c = conn or db()
        try:
            return bool(c.execute("SELECT 1 FROM staff_privileges WHERE user_id=? AND privilege_key=? AND revoked_at IS NULL AND starts_at<=? AND (expires_at IS NULL OR expires_at>?) LIMIT 1", (user['id'],privilege_key,now(),now())).fetchone())
        finally:
            if owns_connection: c.close()
    cache = getattr(g, '_active_staff_privileges', None)
    if cache is None or cache.get('user_id') != user.get('id'):
        with db() as c:
            rows=c.execute("SELECT privilege_key FROM staff_privileges WHERE user_id=? AND revoked_at IS NULL AND starts_at<=? AND (expires_at IS NULL OR expires_at>?)",(user['id'],now(),now())).fetchall()
        cache={'user_id':user.get('id'),'keys':{row['privilege_key'] for row in rows}}
        g._active_staff_privileges=cache
    return privilege_key in cache['keys']


ENDPOINT_PRIVILEGE_MAP = {
    'boarding_overview': 'manage_boarding',
    'boarding_attendance_list': 'manage_boarding',
    'boarding_attendance_save': 'manage_boarding',
    'boarding_leave_list': 'manage_boarding',
    'boarding_leave_decision': 'manage_boarding',
    'boarding_incident_list': 'view_boarding_incidents',
    'boarding_incident_create': 'manage_boarding',
    'workflow_staff_attendance_list': 'manage_staff_attendance',
    'workflow_staff_attendance_save': 'manage_staff_attendance',
    'workflow_staff_attendance_check_in': 'manage_staff_attendance',
    'admission_application_list': 'manage_admissions',
    'admission_application_decision': 'manage_admissions',
    'resource_decision': 'approve_documents',
    'approval_list': 'approve_requests',
    'approval_decision': 'approve_requests',
    'portal_request_respond': 'manage_portal_requests',
    'optional_subject_change_list': 'approve_requests',
    'optional_subject_change_decision': 'approve_requests',
    'workflow_syllabus_create': 'assign_teachers',
    'workflow_syllabus_update': 'assign_teachers',
    'workflow_result_reviews': 'approve_results',
    'workflow_result_review_decision': 'approve_results',
    'workflow_library_book_create': 'manage_library',
    'workflow_library_loan': 'manage_library',
    'workflow_library_return': 'manage_library',
    'workflow_library_loans': 'manage_library',
    'academic_session_create': 'manage_academic_sessions',
    'academic_term_create': 'manage_academic_sessions',
    'academic_term_activate': 'manage_academic_sessions',
    'academic_term_status_update': 'manage_academic_sessions',
    'subject_rules_save': 'manage_classes',
    'class_arm_reassign_delete': 'manage_classes',
    'workflow_timetable_create': 'manage_timetable',
    'curriculum_document_upload': 'manage_documents',
    'curriculum_document_decision': 'approve_documents',
    'report_cards_publish': 'approve_results',
}


def _school_registration_code(conn):
    settings_row=conn.execute("SELECT data FROM records WHERE entity='SchoolSettings' ORDER BY updated_date DESC LIMIT 1").fetchone()
    settings=json.loads(settings_row['data']) if settings_row else {}
    return re.sub(r'[^A-Z0-9]','',str(settings.get('school_code') or settings.get('school_initials') or 'SCH').upper())[:8] or 'SCH'


def _sync_admission_counter(conn, admission_no):
    match=re.fullmatch(r'([A-Z0-9]+)/([0-9]{4})/([0-9]+)',str(admission_no or '').strip().upper())
    if not match or match.group(1) != _school_registration_code(conn): return
    admission_year=match.group(2); number=int(match.group(3)); stamp=now()
    conn.execute(
        'INSERT INTO admission_number_counters(admission_year,last_number,updated_at) VALUES(?,?,?) '
        'ON CONFLICT(admission_year) DO UPDATE SET '
        'last_number=CASE WHEN admission_number_counters.last_number>excluded.last_number THEN admission_number_counters.last_number ELSE excluded.last_number END,updated_at=excluded.updated_at',
        (admission_year,number,stamp),
    )


def _next_admission_number(conn, admission_date=None):
    """Allocate a permanent yearly school registration number inside the caller's DB transaction."""
    date_text=str(admission_date or '')
    year_match=re.match(r'^(\d{4})',date_text)
    admission_year=year_match.group(1) if year_match else datetime.now().strftime('%Y')
    school_code=_school_registration_code(conn)
    prefix=f'{school_code}/{admission_year}/'
    counter=conn.execute('SELECT last_number FROM admission_number_counters WHERE admission_year=?',(admission_year,)).fetchone()
    highest_existing=int(counter['last_number']) if counter else 0
    if not counter:
        # One-time reconciliation with legacy registrations before the counter is created.
        for row in conn.execute("SELECT data FROM records WHERE entity='Student'").fetchall():
            try: admission_no=str(json.loads(row['data']).get('admission_no') or '')
            except (TypeError,ValueError): continue
            if admission_no.startswith(prefix):
                suffix=admission_no[len(prefix):]
                if suffix.isdigit(): highest_existing=max(highest_existing,int(suffix))
    stamp=now()
    conn.execute(
        'INSERT INTO admission_number_counters(admission_year,last_number,updated_at) VALUES(?,?,?) '
        'ON CONFLICT(admission_year) DO UPDATE SET '
        'last_number=CASE WHEN admission_number_counters.last_number>excluded.last_number THEN admission_number_counters.last_number ELSE excluded.last_number END,updated_at=excluded.updated_at',
        (admission_year,highest_existing,stamp),
    )
    allocated=conn.execute(
        'UPDATE admission_number_counters SET last_number=last_number+1,updated_at=? '
        'WHERE admission_year=? RETURNING last_number',(stamp,admission_year)
    ).fetchone()
    return f"{prefix}{int(allocated['last_number']):03d}"


def _ensure_unique_admission_number(conn, admission_no, exclude_id=None):
    query = "SELECT id FROM records WHERE entity='Student' AND lower(json_extract(data,'$.admission_no'))=lower(?)"
    params = [str(admission_no or '')]
    if exclude_id:
        query += ' AND id<>?'
        params.append(str(exclude_id))
    return conn.execute(query + ' LIMIT 1', params).fetchone() is None

def _write_audit(conn, actor, action, target_type=None, target_id=None, details=None):
    conn.execute(
        'INSERT INTO school_audit_log(id,actor_id,actor_role,action,target_type,target_id,details_json,created_at) VALUES(?,?,?,?,?,?,?,?)',
        (str(uuid.uuid4()),actor.get('id'),actor.get('role'),action,target_type,target_id,json.dumps(details or {}),now()),
    )


def audit(actor, action, target_type=None, target_id=None, details=None):
    with db() as c:
        _write_audit(c,actor,action,target_type,target_id,details)


def _available_portal_roles(conn, user):
    primary = str(user.get('role') or 'student').lower()
    roles = [primary]
    rows = conn.execute("SELECT portal_role FROM user_portal_roles WHERE user_id=? AND revoked_at IS NULL ORDER BY portal_role", (user['id'],)).fetchall()
    roles.extend(str(row['portal_role']).lower() for row in rows)
    email = str(user.get('email') or '').strip().lower()
    if primary in _staff_roles() or any(role in _staff_roles() for role in roles):
        assigned = conn.execute("SELECT 1 FROM records WHERE entity='Assignment' AND lower(COALESCE(json_extract(data,'$.teacher_email'),''))=? LIMIT 1", (email,)).fetchone()
        if assigned:
            roles.append('teacher')
    linked_child = False
    for row in conn.execute("SELECT data FROM records WHERE entity='Student'").fetchall():
        try:
            student_data = json.loads(row['data'])
        except json.JSONDecodeError:
            continue
        if email in _student_guardian_emails(student_data):
            linked_child = True
            break
    if linked_child:
        roles.append('parent')
    # Keep only supported portal roles and retain their stable display order.
    allowed = {'admin','principal','teacher','bursar','librarian','boarding_staff','school_nurse','student','parent'}
    return list(dict.fromkeys(role for role in roles if role in allowed))


def current_user():
    uid = session.get('user_id')
    if not uid: return None
    with db() as c:
        row = c.execute(
            'SELECT id,email,full_name,role,account_status,created_date,session_version '
            'FROM auth_users WHERE id=?',
            (uid,),
        ).fetchone()
    if not row or session.get('session_version') != row['session_version']:
        session.clear()
        return None
    user = dict(row)
    user.pop('session_version', None)
    user['primary_role'] = user.get('role')
    with db() as c:
        available_roles = _available_portal_roles(c, user)
    selected = str(session.get('active_portal_role') or user['primary_role']).lower()
    if selected not in available_roles:
        selected = user['primary_role']
        session.pop('active_portal_role', None)
    user['available_portal_roles'] = available_roles
    user['role'] = selected
    return user


def is_primary_admin_id(user_id, conn=None):
    # Stable owner identity; never infer ownership from a mutable email address.
    if not user_id: return False
    owns_connection = conn is None
    c = conn or db()
    try:
        row = c.execute('SELECT primary_admin_user_id FROM school_security_settings WHERE id=1').fetchone()
        return bool(row and row['primary_admin_user_id'] and str(row['primary_admin_user_id']) == str(user_id))
    except database_errors():
        return False
    finally:
        if owns_connection: c.close()


def is_primary_admin_email(email, conn):
    row = conn.execute('SELECT id FROM auth_users WHERE lower(email)=?', (str(email or '').lower(),)).fetchone()
    return bool(row and is_primary_admin_id(row['id'], conn))


def login_required(fn):
    @wraps(fn)
    def wrapped(*args, **kwargs):
        user = current_user()
        if not user: return jsonify(error='Please log in to continue.'), 401
        if user.get('account_status') in ('suspended','deactivated'): return jsonify(error='This account is suspended or deactivated.'), 403
        return fn(*args, **kwargs)
    return wrapped



def is_restricted_admin(user, conn=None):
    if not user or user.get('role') != 'admin' or (user.get('primary_role') or user.get('role')) != 'admin' or is_primary_admin_id(user.get('id'), conn):
        return False
    owns_connection = conn is None
    c = conn or db()
    try:
        row=c.execute('SELECT restrict_admin FROM staff_admin_access WHERE user_id=?',(user['id'],)).fetchone()
        return bool(row and row['restrict_admin'])
    finally:
        if owns_connection: c.close()


def role_required(*roles):
    def deco(fn):
        @wraps(fn)
        @login_required
        def wrapped(*args, **kwargs):
            user=current_user()
            restricted_admin = is_restricted_admin(user)
            if user.get('role') in roles and not restricted_admin:
                return fn(*args, **kwargs)
            if user.get('role') in roles and restricted_admin:
                privilege_key=ENDPOINT_PRIVILEGE_MAP.get(request.endpoint)
                if privilege_key and has_staff_privilege(user,privilege_key):
                    return fn(*args, **kwargs)
            if request.endpoint in ('approval_list','approval_decision'):
                if any(has_staff_privilege(user,key) for key in ('approve_requests','approve_finance','approve_results')):
                    return fn(*args, **kwargs)
            privilege_key=ENDPOINT_PRIVILEGE_MAP.get(request.endpoint)
            if privilege_key and has_staff_privilege(user,privilege_key):
                return fn(*args, **kwargs)
            return jsonify(error='You do not have permission to perform this action.'),403
        return wrapped
    return deco


def _valid_iso_date(value):
    if value in (None, ''): return True
    try:
        datetime.strptime(str(value), '%Y-%m-%d')
        return True
    except (TypeError, ValueError):
        return False


def _academic_date_error(data, *, session_start=None, session_end=None):
    date_fields=('starts_on','ends_on','resumption_on','exam_starts_on','exam_ends_on','closing_on')
    for field in date_fields:
        if data.get(field) and not _valid_iso_date(data.get(field)):
            return f'{field.replace("_", " ").capitalize()} must be a valid date (YYYY-MM-DD).'
    start=data.get('starts_on'); end=data.get('ends_on')
    if start and end and start > end: return 'The opening date cannot be after the closing date.'
    if session_start and start and start < session_start: return 'The term cannot start before its academic session.'
    if session_end and end and end > session_end: return 'The term cannot end after its academic session.'
    exam_start=data.get('exam_starts_on'); exam_end=data.get('exam_ends_on')
    if bool(exam_start) != bool(exam_end): return 'Enter both examination start and end dates.'
    if exam_start and exam_end and exam_start > exam_end: return 'Examination start date cannot be after examination end date.'
    if exam_start and start and exam_start < start: return 'Examinations cannot start before the term opens.'
    if exam_end and end and exam_end > end: return 'Examinations cannot end after the term closes.'
    closing=data.get('closing_on')
    if closing and start and closing < start: return 'The term-closing date cannot be before the term opens.'
    if closing and end and closing > end: return 'The term-closing date cannot be after the term ends.'
    if data.get('resumption_on') and end and data['resumption_on'] < end: return 'The resumption date must be on or after the term end date.'
    if closing and exam_end and closing < exam_end: return 'The term-closing date cannot be before the examination end date.'
    return None


ACADEMIC_TERM_NAMES = {
    'first term': 'First Term',
    'term 1': 'First Term',
    '1st term': 'First Term',
    'second term': 'Second Term',
    'term 2': 'Second Term',
    '2nd term': 'Second Term',
    'third term': 'Third Term',
    'term 3': 'Third Term',
    '3rd term': 'Third Term',
}


def _academic_date_list_error(field, values, *, term_start=None, term_end=None):
    if values is None:
        return None
    if not isinstance(values, list):
        return f'{field.capitalize()} must be a list of dates.'
    if any(not isinstance(value, str) or not _valid_iso_date(value) for value in values):
        return f'Every {field} entry must be a valid date (YYYY-MM-DD).'
    if term_start and any(value < term_start for value in values):
        return f'Every {field} date must be on or after the term start date.'
    if term_end and any(value > term_end for value in values):
        return f'Every {field} date must be on or before the term end date.'
    return None


def _clear_active_school_term(conn, session):
    row=conn.execute(
        "SELECT id,data FROM records WHERE entity='SchoolSettings' ORDER BY updated_date DESC LIMIT 1"
    ).fetchone()
    if not row:
        return
    settings=json.loads(row['data'])
    settings.update({
        'session': session['name'],
        'session_start_date': session['starts_on'] or '',
        'session_end_date': session['ends_on'] or '',
        'term': '',
        'term_start_date': '',
        'term_end_date': '',
        'term_resumption_date': '',
        'exam_start_date': '',
        'exam_end_date': '',
        'term_closing_date': '',
        'midterm_breaks': '',
        'holidays': '',
    })
    conn.execute(
        'UPDATE records SET data=?,updated_date=? WHERE id=?',
        (json.dumps(settings), now(), row['id']),
    )


def teacher_result_period_error(conn, data):
    session_name=str(data.get('session') or '').strip()
    term_name=str(data.get('term') or '').strip()
    if not session_name or not term_name:
        return 'The school has not set a current academic session and term.'
    term=conn.execute(
        'SELECT t.is_active,t.status FROM academic_terms t '
        'JOIN academic_sessions s ON s.id=t.session_id WHERE s.name=? AND t.name=?',
        (session_name,term_name),
    ).fetchone()
    if not term:
        return 'Choose a session and term from the school academic calendar.'
    if not term['is_active'] or term['status'] not in ('open','exams'):
        return 'Teachers may enter or update results only for the current open or examination term.'
    return None


def _sync_active_school_period(conn, session, term):
    """Keep legacy SchoolSettings consumers aligned with the active academic term."""
    data = {
        'session': session['name'],
        'term': term['name'],
        'session_start_date': session['starts_on'] or '',
        'session_end_date': session['ends_on'] or '',
        'term_start_date': term['starts_on'] or '',
        'term_end_date': term['ends_on'] or '',
        'term_resumption_date': term['resumption_on'] or '',
        'exam_start_date': term['exam_starts_on'] or '',
        'exam_end_date': term['exam_ends_on'] or '',
        'term_closing_date': term['closing_on'] or '',
        'midterm_breaks': ', '.join(json.loads(term['breaks_json'] or '[]')),
        'holidays': ', '.join(json.loads(term['holidays_json'] or '[]')),
    }
    row = conn.execute(
        "SELECT id,data FROM records WHERE entity='SchoolSettings' ORDER BY updated_date DESC LIMIT 1"
    ).fetchone()
    stamp = now()
    if row:
        settings = json.loads(row['data'])
        settings.update(data)
        conn.execute(
            'UPDATE records SET data=?,updated_date=? WHERE id=?',
            (json.dumps(settings), stamp, row['id']),
        )
    else:
        settings=dict(data)
        settings.update({
            'ca_weight': 40, 'assignment_weight': 10, 'test_weight': 10,
            'exam_weight': 40, 'pass_mark': 40, 'salary_payment_day': 25,
        })
        record_id = str(uuid.uuid4())
        conn.execute(
            'INSERT INTO records(id,entity,data,created_date,updated_date) VALUES(?,?,?,?,?)',
            (record_id, 'SchoolSettings', json.dumps(settings), stamp, stamp),
        )


@app.get('/api/academic/sessions')
@login_required
def academic_sessions_list():
    with db() as c:
        sessions=[dict(r) for r in c.execute('SELECT * FROM academic_sessions ORDER BY starts_on DESC').fetchall()]
        for row in sessions:
            row['terms']=[dict(t) for t in c.execute('SELECT * FROM academic_terms WHERE session_id=? ORDER BY starts_on', (row['id'],)).fetchall()]
            row['is_current']=any(bool(term['is_active']) for term in row['terms'])
    return jsonify(sessions)


@app.route('/api/notifications/preferences', methods=['GET', 'PUT'])
@login_required
def notification_preferences():
    user = current_user()
    if request.method == 'GET':
        with db() as c:
            row = c.execute(
                'SELECT email_enabled,preferences_json,push_categories_json FROM notification_preferences WHERE user_id=?',
                (user['id'],),
            ).fetchone()
        preferences = dict(DEFAULT_NOTIFICATION_PREFERENCES)
        push_preferences = dict(DEFAULT_PUSH_PREFERENCES)
        if row:
            try:
                saved_preferences = json.loads(row['preferences_json'] or '{}')
                if isinstance(saved_preferences, dict): preferences.update(saved_preferences)
            except (TypeError, ValueError):
                app.logger.warning('Invalid saved notification preferences for user %s; using defaults', user['id'])
            try:
                saved_push_preferences = json.loads(row['push_categories_json'] or '{}')
                if isinstance(saved_push_preferences, dict):
                    push_preferences.update({
                        key: value for key, value in saved_push_preferences.items()
                        if key in NOTIFICATION_CATEGORIES and isinstance(value, bool)
                    })
            except (TypeError, ValueError):
                app.logger.warning('Invalid saved push preferences for user %s; using defaults', user['id'])
        try:
            email_configured = email_provider_is_configured()
        except Exception:
            # Notification preferences must remain usable even if encrypted mail
            # settings need a SECRET_KEY recovery/rotation.
            app.logger.exception('Email configuration could not be read while loading notification preferences')
            email_configured = False
        push_config = web_push_configuration()
        with db() as c:
            subscription_count = c.execute(
                'SELECT COUNT(*) AS count FROM push_subscriptions WHERE user_id=?',
                (user['id'],),
            ).fetchone()['count']
        return jsonify(
            email_enabled=bool(row['email_enabled']) if row else True,
            categories=preferences,
            email_configured=email_configured,
            push_categories=push_preferences,
            push_configured=push_config['configured'],
            push_public_key=push_config['public_key'],
            push_subscribed=bool(subscription_count),
        )

    body = request.get_json(silent=True) or {}
    categories = body.get('categories')
    if not isinstance(body.get('email_enabled'), bool) or not isinstance(categories, dict):
        return jsonify(error='Email preference and notification categories are required.'), 400
    if set(categories) != set(NOTIFICATION_CATEGORIES) or any(not isinstance(value, bool) for value in categories.values()):
        return jsonify(error='Provide a true or false preference for every notification category.'), 400
    push_categories = body.get('push_categories')
    if push_categories is not None and (
        not isinstance(push_categories, dict)
        or set(push_categories) != set(NOTIFICATION_CATEGORIES)
        or any(not isinstance(value, bool) for value in push_categories.values())
    ):
        return jsonify(error='Provide a true or false push preference for every notification category.'), 400
    with db() as c:
        existing = c.execute(
            'SELECT push_categories_json FROM notification_preferences WHERE user_id=?',
            (user['id'],),
        ).fetchone()
        saved_push_categories = existing['push_categories_json'] if existing else '{}'
        if push_categories is not None:
            saved_push_categories = json.dumps(push_categories)
        c.execute(
            'INSERT INTO notification_preferences(user_id,email_enabled,preferences_json,push_categories_json,updated_at) VALUES(?,?,?,?,?) '
            'ON CONFLICT(user_id) DO UPDATE SET email_enabled=excluded.email_enabled,preferences_json=excluded.preferences_json,push_categories_json=excluded.push_categories_json,updated_at=excluded.updated_at',
            (user['id'], int(body['email_enabled']), json.dumps(categories), saved_push_categories, now()),
        )
    return jsonify(ok=True)


@app.post('/api/push/subscriptions')
@login_required
def push_subscription_create():
    if not web_push_configuration()['configured']:
        return jsonify(error='Browser push is not configured on this server.'), 503
    body = request.get_json(silent=True) or {}
    subscription = body.get('subscription')
    if not isinstance(subscription, dict):
        return jsonify(error='A browser push subscription is required.'), 400
    endpoint = subscription.get('endpoint')
    keys = subscription.get('keys')
    if (
        not valid_push_endpoint(endpoint)
        or not isinstance(keys, dict)
        or not isinstance(keys.get('p256dh'), str)
        or not isinstance(keys.get('auth'), str)
        or not re.fullmatch(r'[A-Za-z0-9_-]{40,200}', keys['p256dh'])
        or not re.fullmatch(r'[A-Za-z0-9_-]{16,64}', keys['auth'])
    ):
        return jsonify(error='The browser returned an invalid push subscription.'), 400
    try:
        p256dh = _b64url_decode(keys['p256dh'])
        auth_key = _b64url_decode(keys['auth'])
    except ValueError:
        return jsonify(error='The browser returned invalid push encryption keys.'), 400
    if len(p256dh) != 65 or len(auth_key) != 16:
        return jsonify(error='The browser returned invalid push encryption keys.'), 400
    user = current_user()
    safe_subscription = {
        'endpoint': endpoint,
        'keys': {'p256dh': keys['p256dh'], 'auth': keys['auth']},
    }
    if isinstance(subscription.get('expirationTime'), (int, float)):
        safe_subscription['expirationTime'] = subscription['expirationTime']
    stamp = now()
    with db() as c:
        c.execute(
            'INSERT INTO push_subscriptions(id,user_id,endpoint,subscription_json,created_at,updated_at) VALUES(?,?,?,?,?,?) '
            'ON CONFLICT(endpoint) DO UPDATE SET user_id=excluded.user_id,subscription_json=excluded.subscription_json,updated_at=excluded.updated_at',
            (str(uuid.uuid4()), user['id'], endpoint, json.dumps(safe_subscription), stamp, stamp),
        )
    return jsonify(ok=True)


@app.post('/api/push/subscriptions/status')
@login_required
def push_subscription_status():
    body = request.get_json(silent=True) or {}
    endpoint = body.get('endpoint')
    if not valid_push_endpoint(endpoint):
        return jsonify(error='A valid browser push endpoint is required.'), 400
    user = current_user()
    with db() as c:
        row = c.execute(
            'SELECT 1 FROM push_subscriptions WHERE user_id=? AND endpoint=?',
            (user['id'], endpoint),
        ).fetchone()
    return jsonify(subscribed=bool(row))


@app.delete('/api/push/subscriptions')
@login_required
def push_subscription_delete():
    body = request.get_json(silent=True) or {}
    endpoint = body.get('endpoint')
    if not valid_push_endpoint(endpoint):
        return jsonify(error='A valid browser push endpoint is required.'), 400
    user = current_user()
    with db() as c:
        deleted = c.execute(
            'DELETE FROM push_subscriptions WHERE user_id=? AND endpoint=?',
            (user['id'], endpoint),
        )
    return jsonify(ok=True, removed=bool(deleted.rowcount))


@app.get('/api/notifications')
@login_required
def notification_inbox():
    user = current_user()
    try:
        with db() as c:
            rows = c.execute('SELECT id,category,subject,body,action_label,action_url,created_at,read_at FROM in_app_notifications WHERE user_id=? ORDER BY created_at DESC LIMIT 30', (user['id'],)).fetchall()
            unread = c.execute('SELECT COUNT(*) AS n FROM in_app_notifications WHERE user_id=? AND read_at IS NULL', (user['id'],)).fetchone()['n']
        return jsonify(items=[dict(row) for row in rows], unread_count=int(unread or 0))
    except database_errors():
        app.logger.exception('Could not load in-app notifications')
        return jsonify(error='In-app notifications are temporarily unavailable.'), 503


@app.post('/api/notifications/<notification_id>/read')
@login_required
def notification_mark_read(notification_id):
    user = current_user()
    with db() as c:
        updated = c.execute('UPDATE in_app_notifications SET read_at=? WHERE id=? AND user_id=? AND read_at IS NULL', (now(), notification_id, user['id']))
    return jsonify(ok=True, updated=bool(updated.rowcount))


@app.post('/api/notifications/read-all')
@login_required
def notification_mark_all_read():
    user = current_user()
    with db() as c:
        c.execute('UPDATE in_app_notifications SET read_at=? WHERE user_id=? AND read_at IS NULL', (now(), user['id']))
    return jsonify(ok=True)


@app.post('/api/academic/sessions')
@role_required('admin')
def academic_session_create():
    body=request.get_json(silent=True) or {}; name=str(body.get('name','')).strip()
    if not name: return jsonify(error='Session name is required.'),400
    if len(name) > 40: return jsonify(error='Session name must be 40 characters or fewer.'),400
    for field in ('starts_on','ends_on'):
        if not body.get(field): return jsonify(error='Enter both the academic session start and end dates.'),400
        if not _valid_iso_date(body.get(field)): return jsonify(error=f'{field.replace("_", " ").capitalize()} must be a valid date (YYYY-MM-DD).'),400
    if body['starts_on'] > body['ends_on']:
        return jsonify(error='The session start date cannot be after its end date.'),400
    sid=str(uuid.uuid4())
    try:
        with db() as c:
            if c.execute('SELECT 1 FROM academic_sessions WHERE lower(name)=lower(?)',(name,)).fetchone():
                return jsonify(error='That academic session already exists.'),409
            overlap=c.execute(
                'SELECT name FROM academic_sessions WHERE starts_on IS NOT NULL AND ends_on IS NOT NULL AND starts_on<=? AND ends_on>=?',
                (body['ends_on'],body['starts_on']),
            ).fetchone()
            if overlap:
                return jsonify(error=f'This session overlaps with {overlap["name"]}. Adjust the dates so academic sessions do not overlap.'),409
            c.execute('INSERT INTO academic_sessions(id,name,starts_on,ends_on,created_by,created_at) VALUES(?,?,?,?,?,?)',(sid,name,body['starts_on'],body['ends_on'],current_user()['id'],now()))
    except integrity_errors(): return jsonify(error='That academic session already exists.'),409
    audit(current_user(),'academic_session_created','academic_session',sid,{'name':name,'starts_on':body.get('starts_on'),'ends_on':body.get('ends_on')})
    return jsonify(id=sid,name=name,starts_on=body.get('starts_on'),ends_on=body.get('ends_on')),201


@app.patch('/api/academic/sessions/<sid>')
@role_required('admin')
def academic_session_update(sid):
    body=request.get_json(silent=True) or {}
    if set(body)-{'starts_on','ends_on'}:
        return jsonify(error='Only academic session dates can be changed; the session name is permanent.'),400
    for field in ('starts_on','ends_on'):
        if not body.get(field): return jsonify(error='Enter both the academic session start and end dates.'),400
        if not _valid_iso_date(body[field]): return jsonify(error=f'{field.replace("_", " ").capitalize()} must be a valid date (YYYY-MM-DD).'),400
    if body['starts_on']>body['ends_on']: return jsonify(error='The session start date cannot be after its end date.'),400
    with db() as c:
        session=c.execute('SELECT * FROM academic_sessions WHERE id=?',(sid,)).fetchone()
        if not session: return jsonify(error='Academic session not found.'),404
        overlap=c.execute(
            'SELECT name FROM academic_sessions WHERE id<>? AND starts_on IS NOT NULL AND ends_on IS NOT NULL AND starts_on<=? AND ends_on>=?',
            (sid,body['ends_on'],body['starts_on']),
        ).fetchone()
        if overlap: return jsonify(error=f'This session overlaps with {overlap["name"]}. Adjust the dates so academic sessions do not overlap.'),409
        out_of_bounds=c.execute(
            'SELECT name FROM academic_terms WHERE session_id=? AND ((starts_on IS NOT NULL AND starts_on<?) OR (ends_on IS NOT NULL AND ends_on>?)) LIMIT 1',
            (sid,body['starts_on'],body['ends_on']),
        ).fetchone()
        if out_of_bounds: return jsonify(error=f'The dates for {out_of_bounds["name"]} would fall outside this session.'),409
        c.execute('UPDATE academic_sessions SET starts_on=?,ends_on=? WHERE id=?',(body['starts_on'],body['ends_on'],sid))
        active_term=c.execute('SELECT * FROM academic_terms WHERE session_id=? AND is_active=1',(sid,)).fetchone()
        if active_term:
            _sync_active_school_period(c,{'name':session['name'],'starts_on':body['starts_on'],'ends_on':body['ends_on']},active_term)
    audit(current_user(),'academic_session_dates_updated','academic_session',sid,{'starts_on':body['starts_on'],'ends_on':body['ends_on']})
    return jsonify(ok=True,id=sid,starts_on=body['starts_on'],ends_on=body['ends_on'])


@app.post('/api/academic/sessions/<sid>/terms')
@role_required('admin')
def academic_term_create(sid):
    body=request.get_json(silent=True) or {}; name=str(body.get('name','')).strip()
    if not name: return jsonify(error='Term name is required.'),400
    name=ACADEMIC_TERM_NAMES.get(re.sub(r'\s+',' ',name).casefold())
    if not name: return jsonify(error='Choose First Term, Second Term, or Third Term.'),400
    for field in ('starts_on','ends_on'):
        if not body.get(field): return jsonify(error='Enter both the term start and end dates.'),400
    if error:=_academic_date_list_error('breaks',body.get('breaks',[]),term_start=body.get('starts_on'),term_end=body.get('ends_on')): return jsonify(error=error),400
    if error:=_academic_date_list_error('holidays',body.get('holidays',[]),term_start=body.get('starts_on'),term_end=body.get('ends_on')): return jsonify(error=error),400
    tid=str(uuid.uuid4())
    try:
        with db() as c:
            session_row=c.execute('SELECT * FROM academic_sessions WHERE id=?',(sid,)).fetchone()
            if not session_row: return jsonify(error='Academic session not found.'),404
            date_error=_academic_date_error(body,session_start=session_row['starts_on'],session_end=session_row['ends_on'])
            if date_error: return jsonify(error=date_error),400
            overlap=c.execute("SELECT name FROM academic_terms WHERE session_id=? AND starts_on IS NOT NULL AND ends_on IS NOT NULL AND starts_on<=? AND ends_on>=?",(sid,body['ends_on'],body['starts_on'])).fetchone()
            if overlap: return jsonify(error=f'This term overlaps with {overlap["name"]}. Adjust the dates so terms do not overlap.'),409
            existing=c.execute('SELECT 1 FROM academic_terms WHERE session_id=? AND lower(name)=lower(?)',(sid,name)).fetchone()
            if existing: return jsonify(error=f'{name} already exists in this academic session.'),409
            c.execute('INSERT INTO academic_terms(id,session_id,name,starts_on,ends_on,resumption_on,exam_starts_on,exam_ends_on,closing_on,breaks_json,holidays_json,created_by,created_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)',(tid,sid,name,body.get('starts_on'),body.get('ends_on'),body.get('resumption_on'),body.get('exam_starts_on'),body.get('exam_ends_on'),body.get('closing_on'),json.dumps(body.get('breaks',[])),json.dumps(body.get('holidays',[])),current_user()['id'],now()))
    except integrity_errors(): return jsonify(error='That term already exists in this session.'),409
    audit(current_user(),'academic_term_created','academic_term',tid,{'session_id':sid,'name':name,'starts_on':body.get('starts_on'),'ends_on':body.get('ends_on')})
    return jsonify(id=tid,session_id=sid,name=name,status='planned'),201


@app.patch('/api/academic/terms/<tid>')
@role_required('admin')
def academic_term_update(tid):
    body=request.get_json(silent=True) or {}
    allowed={'starts_on','ends_on','resumption_on','exam_starts_on','exam_ends_on','closing_on','breaks','holidays'}
    if set(body)-allowed: return jsonify(error='Only term dates, breaks, and holidays can be changed.'),400
    if not body: return jsonify(error='Provide at least one term-calendar change.'),400
    with db() as c:
        row=c.execute('SELECT t.*,s.name AS session_name,s.starts_on AS session_starts_on,s.ends_on AS session_ends_on FROM academic_terms t JOIN academic_sessions s ON s.id=t.session_id WHERE t.id=?',(tid,)).fetchone()
        if not row: return jsonify(error='Term not found.'),404
        if row['status']=='finished': return jsonify(error='A finished term calendar cannot be changed.'),409
        values={
            'starts_on':row['starts_on'],'ends_on':row['ends_on'],'resumption_on':row['resumption_on'],
            'exam_starts_on':row['exam_starts_on'],'exam_ends_on':row['exam_ends_on'],'closing_on':row['closing_on'],
            'breaks':json.loads(row['breaks_json'] or '[]'),'holidays':json.loads(row['holidays_json'] or '[]'),
        }
        values.update(body)
        if not values['starts_on'] or not values['ends_on']:
            return jsonify(error='Enter both the term start and end dates.'),400
        if error:=_academic_date_list_error('breaks',values['breaks'],term_start=values['starts_on'],term_end=values['ends_on']): return jsonify(error=error),400
        if error:=_academic_date_list_error('holidays',values['holidays'],term_start=values['starts_on'],term_end=values['ends_on']): return jsonify(error=error),400
        date_error=_academic_date_error(values,session_start=row['session_starts_on'],session_end=row['session_ends_on'])
        if date_error: return jsonify(error=date_error),400
        overlap=c.execute(
            'SELECT name FROM academic_terms WHERE session_id=? AND id<>? AND starts_on IS NOT NULL AND ends_on IS NOT NULL AND starts_on<=? AND ends_on>=?',
            (row['session_id'],tid,values['ends_on'],values['starts_on']),
        ).fetchone()
        if overlap: return jsonify(error=f'This term overlaps with {overlap["name"]}. Adjust the dates so terms do not overlap.'),409
        c.execute(
            'UPDATE academic_terms SET starts_on=?,ends_on=?,resumption_on=?,exam_starts_on=?,exam_ends_on=?,closing_on=?,breaks_json=?,holidays_json=? WHERE id=?',
            (values['starts_on'],values['ends_on'],values['resumption_on'],values['exam_starts_on'],values['exam_ends_on'],values['closing_on'],json.dumps(values['breaks']),json.dumps(values['holidays']),tid),
        )
        if row['is_active']:
            updated_term=dict(row)
            updated_term.update({
                'starts_on':values['starts_on'],'ends_on':values['ends_on'],'resumption_on':values['resumption_on'],
                'exam_starts_on':values['exam_starts_on'],'exam_ends_on':values['exam_ends_on'],'closing_on':values['closing_on'],
                'breaks_json':json.dumps(values['breaks']),'holidays_json':json.dumps(values['holidays']),
            })
            _sync_active_school_period(c,{'name':row['session_name'],'starts_on':row['session_starts_on'],'ends_on':row['session_ends_on']},updated_term)
    audit(current_user(),'academic_term_calendar_updated','academic_term',tid,{'changed_fields':sorted(body)})
    return jsonify(ok=True,id=tid)


@app.post('/api/academic/terms/<tid>/activate')
@role_required('admin')
def academic_term_activate(tid):
    with db() as c:
        term=c.execute('SELECT t.*,s.name AS session_name,s.starts_on AS session_starts_on,s.ends_on AS session_ends_on FROM academic_terms t JOIN academic_sessions s ON s.id=t.session_id WHERE t.id=?',(tid,)).fetchone()
        if not term: return jsonify(error='Term not found.'),404
        if term['status']=='finished': return jsonify(error='A finished term cannot be reactivated. Create an authorised correction workflow instead.'),409
        c.execute('UPDATE academic_terms SET is_active=0 WHERE is_active=1')
        c.execute("UPDATE academic_terms SET is_active=1,status=CASE WHEN status='planned' THEN 'open' ELSE status END WHERE id=?",(tid,))
        active_term=dict(term)
        active_term['status']='open' if term['status']=='planned' else term['status']
        active_term['breaks_json']=term['breaks_json']
        active_term['holidays_json']=term['holidays_json']
        _sync_active_school_period(c,{'name':term['session_name'],'starts_on':term['session_starts_on'],'ends_on':term['session_ends_on']},active_term)
    audit(current_user(),'academic_term_activated','academic_term',tid,{'session_id':term['session_id']})
    return jsonify(ok=True,active_term_id=tid)


@app.post('/api/academic/terms/<tid>/status')
@role_required('admin')
def academic_term_status_update(tid):
    body=request.get_json(silent=True) or {}; target=str(body.get('status','')).lower()
    allowed={'planned':'open','open':'exams','exams':'closing','closing':'finished'}
    with db() as c:
        term=c.execute('SELECT * FROM academic_terms WHERE id=?',(tid,)).fetchone()
        if not term: return jsonify(error='Term not found.'),404
        current=term['status'] if 'status' in term.keys() else ('open' if term['is_active'] else 'planned')
        if target!=allowed.get(current): return jsonify(error=f'Invalid term stage change. Current stage is {current}; the next permitted stage is {allowed.get(current, "none")}.'),409
        if target=='open':
            c.execute('UPDATE academic_terms SET is_active=0 WHERE is_active=1')
            c.execute("UPDATE academic_terms SET status='open',is_active=1 WHERE id=?",(tid,))
            session=c.execute('SELECT * FROM academic_sessions WHERE id=?',(term['session_id'],)).fetchone()
            active_term=dict(term)
            active_term['status']='open'
            _sync_active_school_period(c,session,active_term)
        elif target=='finished':
            c.execute("UPDATE academic_terms SET status='finished',is_active=0 WHERE id=?",(tid,))
            session=c.execute('SELECT * FROM academic_sessions WHERE id=?',(term['session_id'],)).fetchone()
            _clear_active_school_term(c,session)
        else:
            c.execute('UPDATE academic_terms SET status=? WHERE id=?',(target,tid))
    audit(current_user(),'academic_term_stage_changed','academic_term',tid,{'from':current,'to':target})
    return jsonify(ok=True,status=target,is_active=(target=='open'))


@app.post('/api/approvals')
@role_required('bursar','admin','teacher')
def approval_create():
    body=request.get_json(silent=True) or {}; kind=str(body.get('kind','')).strip(); payload=body.get('payload')
    if kind not in ('fee_change','salary_change','salary_payment','curriculum_change','result_publish') or not isinstance(payload,dict): return jsonify(error='A supported approval kind and payload are required.'),400
    role=current_user()['role']
    if kind in ('salary_change','salary_payment') and role!='bursar': return jsonify(error='Only Bursary can submit salary proposals.'),403
    if kind=='fee_change' and role!='bursar': return jsonify(error='Only Bursary may submit fee proposals.'),403
    if kind=='salary_payment':
        with db() as c:
            settings_row=c.execute("SELECT data FROM records WHERE entity='SchoolSettings' ORDER BY updated_date DESC LIMIT 1").fetchone()
        settings=json.loads(settings_row['data']) if settings_row else {}
        try: request_day=int(settings.get('salary_payment_day',25))
        except (TypeError,ValueError): request_day=25
        request_day=max(1,min(28,request_day))
        if datetime.now().day!=request_day:
            return jsonify(error=f'Salary payment requests may only be submitted on day {request_day} of each month.'),403
    if kind=='curriculum_change' and role!='admin': return jsonify(error='Only Admin can submit curriculum proposals.'),403
    if kind=='result_publish' and role not in ('admin','teacher'): return jsonify(error='Only authorised academic staff can submit report publication proposals.'),403
    serialized_payload=json.dumps(payload,sort_keys=True,separators=(',',':'))
    with db() as c:
        if kind=='fee_change':
            pending=c.execute("SELECT id,payload_json FROM approval_requests WHERE kind='fee_change' AND status='pending' AND requested_by=? ORDER BY requested_at DESC",(current_user()['id'],)).fetchall()
            duplicate=next((row for row in pending if json.dumps(json.loads(row['payload_json']),sort_keys=True,separators=(',',':'))==serialized_payload),None)
            if duplicate:
                return jsonify(id=duplicate['id'],kind=kind,status='pending',duplicate=True),200
        rid=str(uuid.uuid4())
        c.execute('INSERT INTO approval_requests(id,kind,payload_json,requested_by,requested_at) VALUES(?,?,?,?,?)',(rid,kind,serialized_payload,current_user()['id'],now()))
    audit(current_user(),'approval_requested',kind,rid)
    if kind in ('fee_change','salary_change','salary_payment','curriculum_change'):
        notify_roles(('principal',), 'approvals', 'Approval required',
                     f'A {kind.replace("_", " ")} request is waiting for your review. Sign in to the school portal to review it.',
                     exclude_user_id=current_user()['id'])
        notify_roles(('admin','bursar'), 'approvals', 'Approval workflow update',
                     f'A {kind.replace("_", " ")} request has been submitted and is awaiting the Principal’s decision. You can review its status in the approvals area.',
                     exclude_user_id=current_user()['id'])
    elif kind == 'result_publish':
        notify_roles(('admin', 'principal'), 'approvals', 'Report publication approval required',
                     'A report-card publication request is waiting for review. Sign in to the school portal to review it.',
                     exclude_user_id=current_user()['id'])
    return jsonify(id=rid,kind=kind,status='pending'),201


@app.get('/api/approvals')
@role_required('admin','principal','bursar')
def approval_list():
    user=current_user()
    with db() as c: rows=c.execute('SELECT * FROM approval_requests ORDER BY requested_at DESC').fetchall()
    if user['role'] not in ('admin','principal','bursar'):
        if has_staff_privilege(user,'approve_requests'):
            pass
        elif has_staff_privilege(user,'approve_finance'):
            rows=[row for row in rows if row['kind'] in ('fee_change','salary_change','salary_payment','curriculum_change')]
        elif has_staff_privilege(user,'approve_results'):
            rows=[row for row in rows if row['kind']=='result_publish']
        else:
            rows=[]
    return jsonify([dict(r, payload=json.loads(r['payload_json'])) for r in rows])


@app.post('/api/approvals/<rid>/decision')
@role_required('admin','principal')
def approval_decision(rid):
    body=request.get_json(silent=True) or {}; decision=body.get('decision')
    if decision not in ('approved','rejected'): return jsonify(error='Decision must be approved or rejected.'),400
    with db() as c:
        row=c.execute('SELECT * FROM approval_requests WHERE id=?',(rid,)).fetchone()
        if not row: return jsonify(error='Approval request not found.'),404
        if row['status']!='pending': return jsonify(error='This request has already been reviewed.'),409
        actor=current_user()
        if row['kind'] in ('fee_change','salary_change','salary_payment') and actor['role']!='principal':
            return jsonify(error='Fee and salary changes require Principal approval. A requester cannot approve their own proposal.'),403
        if row['kind']=='curriculum_change' and actor['role']!='principal':
            if not has_staff_privilege(actor,'approve_requests') or row['requested_by']==actor['id']:
                return jsonify(error='Curriculum changes require Principal or delegated approval. A requester cannot approve their own proposal.'),403
        if row['kind']=='result_publish' and actor['role'] not in ('admin','principal'):
            if not (has_staff_privilege(actor,'approve_results') or has_staff_privilege(actor,'approve_requests')) or row['requested_by']==actor['id']:
                return jsonify(error='Report publication requires Admin, Principal or separately assigned result-approval access. A requester cannot approve their own proposal.'),403
        if decision=='approved' and row['kind']=='fee_change':
            proposal=json.loads(row['payload_json']); operation=proposal.get('operation','create')
            if operation=='create':
                fee={k:proposal.get(k) for k in ('name','level','track','amount','session','term','class_arm_id','class_arm_name','category','pay_once_per_term','installments_allowed','deadline','penalty_type','penalty_amount','boarding_only') if k in proposal}
                fee.setdefault('category','school_fee')
                fee.setdefault('installments_allowed', False)
                err=validate_entity('FeeItem',fee)
                if err: return jsonify(error='Approved fee proposal is invalid: '+err),400
                fid=str(uuid.uuid4()); stamp=now()
                c.execute('INSERT INTO records(id,entity,data,created_date,updated_date) VALUES(?,?,?,?,?)',(fid,'FeeItem',json.dumps(fee),stamp,stamp))
            elif operation=='delete':
                fee_id=str(proposal.get('fee_id',''))
                if not fee_id: return jsonify(error='Fee archival proposal is missing fee_id.'),400
                fee_row=c.execute("SELECT data FROM records WHERE id=? AND entity='FeeItem'",(fee_id,)).fetchone()
                if not fee_row: return jsonify(error='Fee record not found.'),404
                fee_data=json.loads(fee_row['data']); fee_data['archived']=True; fee_data['archived_at']=now(); fee_data['archived_by']=current_user()['id']
                c.execute("UPDATE records SET data=?,updated_date=? WHERE id=? AND entity='FeeItem'",(json.dumps(fee_data),now(),fee_id))
            elif operation=='update':
                fee_id=str(proposal.get('fee_id',''))
                allowed=proposal.get('installments_allowed')
                if not fee_id or not isinstance(allowed,bool): return jsonify(error='Fee policy update requires a fee record and an installment setting.'),400
                fee_row=c.execute("SELECT data FROM records WHERE id=? AND entity='FeeItem' AND json_extract(data,'$.archived') IS NOT 1",(fee_id,)).fetchone()
                if not fee_row: return jsonify(error='Active fee record not found.'),404
                fee_data=json.loads(fee_row['data']); fee_data['installments_allowed']=allowed
                c.execute("UPDATE records SET data=?,updated_date=? WHERE id=? AND entity='FeeItem'",(json.dumps(fee_data),now(),fee_id))
            else: return jsonify(error='Unsupported fee change operation.'),400
        if decision=='approved' and row['kind']=='salary_change':
            proposal=json.loads(row['payload_json']); staff_id=str(proposal.get('staff_id','')).strip(); amount=proposal.get('amount'); effective=str(proposal.get('effective_date','')).strip()
            if not staff_id or not effective: return jsonify(error='Salary proposal requires staff_id and effective_date.'),400
            try: amount=float(amount)
            except (TypeError,ValueError): return jsonify(error='Salary amount must be numeric.'),400
            if amount<0: return jsonify(error='Salary amount cannot be negative.'),400
            staff_name=str(proposal.get('staff_name','')).strip()
            if not staff_name:
                staff_row=c.execute("SELECT data FROM records WHERE entity='StaffProfile' AND id=?",(staff_id,)).fetchone()
                if staff_row:
                    sd=json.loads(staff_row['data']); staff_name=str(sd.get('full_name') or sd.get('name') or staff_id)
                else: staff_name=staff_id
            c.execute('INSERT INTO salary_profiles(id,staff_id,staff_name,salary_amount,effective_from,approval_id,approved_by,created_at) VALUES(?,?,?,?,?,?,?,?)',(str(uuid.uuid4()),staff_id,staff_name,amount,effective,rid,current_user()['id'],now()))
        if decision=='approved' and row['kind']=='salary_payment':
            proposal=json.loads(row['payload_json']); staff_id=str(proposal.get('staff_id','')).strip(); amount=proposal.get('amount')
            try: amount=float(amount)
            except (TypeError,ValueError): return jsonify(error='Payment amount must be numeric.'),400
            if not staff_id or amount<=0: return jsonify(error='Salary payment requires a staff_id and positive amount.'),400
        c.execute('UPDATE approval_requests SET status=?,reviewed_by=?,reviewed_at=?,decision_note=? WHERE id=?',(decision,current_user()['id'],now(),str(body.get('note','')),rid))
    audit(current_user(),'approval_'+decision,row['kind'],rid,{'note':body.get('note','')})
    notify_user(row['requested_by'], 'approvals', f'Approval request {decision}',
                f'Your {row["kind"].replace("_", " ")} request was {decision}.')
    return jsonify(ok=True,status=decision)


def canonical_class_scope(conn, class_key):
    value=str(class_key or '').strip()
    rows=conn.execute("SELECT id,data FROM records WHERE entity='ClassArm'").fetchall()
    for row in rows:
        arm=json.loads(row['data'])
        if value not in (str(row['id']),str(arm.get('display_name') or '')): continue
        level=str(arm.get('level') or '').strip()
        track=str(arm.get('track') or '').strip()
        if track.casefold()=='arts': track='Art'
        return f'{level} {track}'.strip() if track else level
    normalized=re.sub(r'\s+',' ',value).strip()
    match=re.fullmatch(r'(SS\s*[23])\s+(Science|Art|Arts|Commercial)',normalized,re.IGNORECASE)
    if match:
        level=re.sub(r'\s+',' ',match.group(1).upper())
        track='Art' if match.group(2).casefold()=='arts' else match.group(2).title()
        return f'{level} {track}'
    match=re.fullmatch(r'(JSS\s*[123]|SS\s*1)',normalized,re.IGNORECASE)
    return re.sub(r'\s+',' ',match.group(1).upper().replace('JSS','JSS ').replace('SS','SS ')).strip() if match else normalized


@app.post('/api/academic/subject-rules')
@role_required('admin')
def subject_rules_save():
    body=request.get_json(silent=True) or {}; class_key=str(body.get('class_key','')).strip(); rules=body.get('rules')
    if not class_key or not isinstance(rules,list): return jsonify(error='class_key and a rules list are required.'),400
    limits=body.get('limits') or {}; mode=str(limits.get('mode','range'))
    try: low=int(limits.get('min',0)); high=int(limits.get('max',low))
    except (TypeError,ValueError): return jsonify(error='Subject limits must be integers.'),400
    if mode not in ('fixed','range') or low<0 or high<low or (mode=='fixed' and low!=high): return jsonify(error='Invalid optional-subject limits.'),400
    normalized=[]; seen=set()
    for item in rules:
        if not isinstance(item,dict): return jsonify(error='Each rule must be an object.'),400
        sid=str(item.get('subject_id','')).strip(); req=str(item.get('requirement','')).strip()
        if not sid or req not in ('compulsory','optional','unavailable') or sid in seen: return jsonify(error='Each subject must have a unique ID and valid requirement.'),400
        seen.add(sid); normalized.append((sid,req))
    stamp=now(); uid=current_user()['id']
    with db() as c:
        class_key=canonical_class_scope(c,class_key)
        c.execute('DELETE FROM subject_rules WHERE class_key=?',(class_key,))
        c.executemany('INSERT INTO subject_rules(id,class_key,subject_id,requirement,created_by,updated_at) VALUES(?,?,?,?,?,?)',[(str(uuid.uuid4()),class_key,sid,req,uid,stamp) for sid,req in normalized])
        c.execute('INSERT INTO optional_subject_limits(class_key,mode,min_count,max_count,updated_by,updated_at) VALUES(?,?,?,?,?,?) ON CONFLICT(class_key) DO UPDATE SET mode=excluded.mode,min_count=excluded.min_count,max_count=excluded.max_count,updated_by=excluded.updated_by,updated_at=excluded.updated_at',(class_key,mode,low,high,uid,stamp))
    audit(current_user(),'subject_rules_updated','class',class_key,{'count':len(normalized),'mode':mode,'min':low,'max':high})
    return jsonify(ok=True,class_key=class_key,rule_count=len(normalized),limits={'mode':mode,'min':low,'max':high})


@app.get('/api/academic/subject-rules/<path:class_key>')
@login_required
def subject_rules_get(class_key):
    with db() as c:
        class_key=canonical_class_scope(c,class_key)
        rules=[dict(r) for r in c.execute('SELECT subject_id,requirement FROM subject_rules WHERE class_key=? ORDER BY subject_id',(class_key,)).fetchall()]
        limits=c.execute('SELECT mode,min_count,max_count FROM optional_subject_limits WHERE class_key=?',(class_key,)).fetchone()
    return jsonify(class_key=class_key,rules=rules,limits=dict(limits) if limits else None)


def validate_subject_ids(c, class_key, subjects):
    if not isinstance(subjects,list) or len(set(subjects))!=len(subjects): return 'Choose a list of distinct subjects.'
    class_key=canonical_class_scope(c,class_key)
    rules={r['subject_id']:r['requirement'] for r in c.execute('SELECT subject_id,requirement FROM subject_rules WHERE class_key=?',(class_key,)).fetchall()}
    if not rules: return 'Subject rules have not been configured for this class.'
    optional={sid for sid,req in rules.items() if req=='optional'}
    compulsory={sid for sid,req in rules.items() if req=='compulsory'}
    if any(sid not in optional for sid in subjects): return 'Selection contains a subject that is not optional and available for this class.'
    limits=c.execute('SELECT min_count,max_count FROM optional_subject_limits WHERE class_key=?',(class_key,)).fetchone()
    if not limits: return 'Optional-subject limits have not been configured for this class.'
    if not limits['min_count']<=len(subjects)<=limits['max_count']: return f"Select between {limits['min_count']} and {limits['max_count']} optional subjects."
    return None


@app.get('/api/optional-subject-selections/mine')
@role_required('student')
def optional_subject_selection_mine():
    with db() as c:
        selection=c.execute('SELECT * FROM optional_subject_selections WHERE student_id=? ORDER BY requested_at DESC LIMIT 1',(current_user()['id'],)).fetchone()
        if not selection: return jsonify(selection=None,change_requests=[])
        requests=c.execute('SELECT * FROM subject_change_requests WHERE selection_id=? ORDER BY requested_at DESC',(selection['id'],)).fetchall()
    return jsonify(selection=dict(selection,subject_ids=json.loads(selection['subject_ids_json'])),change_requests=[dict(r,requested_subject_ids=json.loads(r['requested_subject_ids_json'])) for r in requests])

@app.post('/api/optional-subject-selections')
@role_required('student','admin')
def optional_subject_select():
    body=request.get_json(silent=True) or {}; student_id=str(body.get('student_id') or current_user()['id']); subjects=body.get('subject_ids',[]); class_key=str(body.get('class_key','')).strip(); session_id=str(body.get('session_id','')).strip(); term_id=str(body.get('term_id','')).strip()
    if current_user()['role']=='student' and student_id!=current_user()['id']: return jsonify(error='Students may only submit their own selection.'),403
    if not all((class_key,session_id,term_id)): return jsonify(error='Class, session and term are required.'),400
    with db() as c:
        if current_user()['role']=='student':
            student_row=c.execute("SELECT id,data FROM records WHERE entity='Student' AND lower(json_extract(data,'$.user_email'))=?",(current_user()['email'].lower(),)).fetchone()
            if not student_row: return jsonify(error='Your student record is not linked to this account.'),403
            sd=json.loads(student_row['data']); expected={str(sd.get('class_arm_id') or ''),str(sd.get('class_arm_name') or ''),str(sd.get('display_name') or '')}
            expected.discard('')
            if class_key not in expected: return jsonify(error='Subject selection is restricted to your current class arm or track.'),403
            sd['_record_id']=student_row['id']
            settings_row=c.execute("SELECT data FROM records WHERE entity='SchoolSettings' ORDER BY updated_date DESC LIMIT 1").fetchone()
            school_settings=json.loads(settings_row['data']) if settings_row else {}
            balance=school_fee_balance(c,sd,str(school_settings.get('session') or ''),str(school_settings.get('term') or ''))
            if balance['has_schedule'] and not balance['is_paid']:
                return jsonify(error='Optional-subject selection is locked until school fees are approved as paid for this term.'),403
        err=validate_subject_ids(c,class_key,subjects)
        if err: return jsonify(error=err),400
        if not c.execute('SELECT 1 FROM academic_sessions WHERE id=?',(session_id,)).fetchone(): return jsonify(error='Academic session not found.'),404
        term_row=c.execute('SELECT is_active FROM academic_terms WHERE id=? AND session_id=?',(term_id,session_id)).fetchone()
        if not term_row: return jsonify(error='Term does not belong to the selected session.'),400
        if current_user()['role']=='student' and not term_row['is_active']: return jsonify(error='Students can confirm subject choices only for the active term/session.'),403
        sid=str(uuid.uuid4())
        try: c.execute('INSERT INTO optional_subject_selections(id,student_id,class_key,session_id,term_id,subject_ids_json,requested_at) VALUES(?,?,?,?,?,?,?)',(sid,student_id,class_key,session_id,term_id,json.dumps(subjects),now()))
        except integrity_errors(): return jsonify(error='A selection is already locked for this session.'),409
    audit(current_user(),'optional_subjects_confirmed','optional_subject_selection',sid,{'subjects':subjects})
    return jsonify(id=sid,status='confirmed',subject_ids=subjects),201


@app.post('/api/optional-subject-selections/<sid>/change-requests')
@role_required('student')
def optional_subject_change(sid):
    body=request.get_json(silent=True) or {}; subjects=body.get('subject_ids',[]); reason=str(body.get('reason','')).strip()
    if not reason: return jsonify(error='A reason is required.'),400
    with db() as c:
        selection=c.execute('SELECT * FROM optional_subject_selections WHERE id=? AND student_id=?',(sid,current_user()['id'])).fetchone()
        if not selection: return jsonify(error='Selection not found.'),404
        err=validate_subject_ids(c,selection['class_key'],subjects)
        if err: return jsonify(error=err),400
        pending=c.execute("SELECT 1 FROM subject_change_requests WHERE selection_id=? AND status='pending'",(sid,)).fetchone()
        if pending: return jsonify(error='A change request is already awaiting review.'),409
        rid=str(uuid.uuid4()); c.execute('INSERT INTO subject_change_requests(id,selection_id,requested_subject_ids_json,reason,requested_by,requested_at) VALUES(?,?,?,?,?,?)',(rid,sid,json.dumps(subjects),reason,current_user()['id'],now()))
    audit(current_user(),'optional_subject_change_requested','subject_change_request',rid)
    return jsonify(id=rid,status='pending'),201


@app.get('/api/optional-subject-change-requests')
@role_required('teacher','admin','principal')
def optional_subject_change_list():
    user=current_user()
    with db() as c:
        rows=c.execute("SELECT r.*,s.class_key,s.student_id,s.subject_ids_json AS current_subject_ids,s.session_id FROM subject_change_requests r JOIN optional_subject_selections s ON s.id=r.selection_id WHERE r.status='pending' ORDER BY r.requested_at").fetchall()
    result=[]
    for row in rows:
        item=dict(row)
        if user['role']=='teacher' and not teacher_has_class(user,item['class_key'],form_only=True): continue
        item['requested_subject_ids']=json.loads(item.pop('requested_subject_ids_json')); item['current_subject_ids']=json.loads(item.pop('current_subject_ids')); result.append(item)
    return jsonify(result)


@app.post('/api/optional-subject-change-requests/<rid>/decision')
@role_required('teacher','admin','principal')
def optional_subject_change_decision(rid):
    body=request.get_json(silent=True) or {}; decision=body.get('decision'); note=str(body.get('note',''))
    if decision not in ('approved','rejected'): return jsonify(error='Decision must be approved or rejected.'),400
    user=current_user()
    with db() as c:
        row=c.execute("SELECT r.*,s.class_key,s.student_id,s.session_id,s.subject_ids_json FROM subject_change_requests r JOIN optional_subject_selections s ON s.id=r.selection_id WHERE r.id=?",(rid,)).fetchone()
        if not row: return jsonify(error='Change request not found.'),404
        if row['status']!='pending': return jsonify(error='Request has already been reviewed.'),409
        if user['role']=='teacher' and not teacher_has_class(user,row['class_key'],form_only=True): return jsonify(error='Only the assigned Form Teacher may review this request.'),403
        if decision=='approved':
            c.execute('UPDATE optional_subject_selections SET subject_ids_json=? WHERE id=?',(row['requested_subject_ids_json'],row['selection_id']))
        c.execute('UPDATE subject_change_requests SET status=?,reviewed_by=?,reviewed_at=?,decision_note=? WHERE id=?',(decision,user['id'],now(),note,rid))
    audit(user,'optional_subject_change_'+decision,'subject_change_request',rid,{'note':note})
    return jsonify(ok=True,status=decision)


@app.get('/api/audit-log')
@role_required('admin','principal')
def audit_log_list():
    with db() as c: rows=c.execute('SELECT * FROM school_audit_log ORDER BY created_at DESC LIMIT 1000').fetchall()
    return jsonify([dict(r,details=json.loads(r['details_json'])) for r in rows])


@app.get('/api/admin/email-deliveries')
@role_required('admin')
def admin_email_deliveries():
    try:
        limit = max(1, min(int(request.args.get('limit', 5)), 50))
        offset = max(0, int(request.args.get('offset', 0)))
    except (TypeError, ValueError):
        return jsonify(error='Invalid email-history pagination values.'), 400
    with db() as c:
        rows = c.execute(
            'SELECT l.id,l.recipient,l.subject,l.status,l.error,l.created_at,u.full_name AS actor_name '
            'FROM email_delivery_logs l LEFT JOIN auth_users u ON u.id=l.actor_user_id '
            'ORDER BY l.created_at DESC,l.id DESC LIMIT ? OFFSET ?', (limit + 1, offset)
        ).fetchall()
    has_more = len(rows) > limit
    response = jsonify([dict(row) for row in rows[:limit]])
    response.headers['X-Has-More'] = 'true' if has_more else 'false'
    response.headers['X-Next-Offset'] = str(offset + min(len(rows), limit))
    return response


@app.get('/api/admin/email-settings')
@role_required('admin')
def admin_email_settings():
    try:
        config = _effective_email_config()
    except EmailProviderConfigDecryptionError as exc:
        app.logger.warning('Saved email provider configuration cannot be decrypted.')
        return jsonify(error=str(exc)), 409
    return jsonify({
        'provider': config.get('provider', 'smtp'),
        'sender_email': config.get('sender_email', ''),
        'smtp_host': config.get('smtp_host', ''),
        'smtp_port': config.get('smtp_port', '587'),
        'smtp_tls': bool(config.get('smtp_tls', True)),
        'smtp_ssl': bool(config.get('smtp_ssl', False)),
        'smtp_user': config.get('smtp_user', ''),
        'gmail_client_id': config.get('gmail_client_id', ''),
        'has_smtp_password': bool(config.get('smtp_password')),
        'has_brevo_api_key': bool(config.get('brevo_api_key')),
        'has_resend_api_key': bool(config.get('resend_api_key')),
        'has_gmail_client_secret': bool(config.get('gmail_client_secret')),
        'has_gmail_refresh_token': bool(config.get('gmail_refresh_token')),
    })


@app.delete('/api/admin/email-settings')
@role_required('admin')
def admin_reset_email_settings():
    with db() as c:
        c.execute('DELETE FROM email_provider_config WHERE id=1')
    audit(current_user(), 'school_email_settings_reset', 'email_provider_config', '1', {})
    return jsonify(ok=True, message='Saved email provider settings cleared. Email delivery history was retained.')


def sync_portal_account_records(conn):
    """Create missing directory records for existing login accounts without changing credentials."""
    primary = conn.execute(
        'SELECT primary_admin_user_id FROM school_security_settings WHERE id=1'
    ).fetchone()
    primary_id = primary['primary_admin_user_id'] if primary else None
    accounts = conn.execute(
        "SELECT a.id,a.email,a.full_name,a.role,a.account_status,a.created_date "
        "FROM auth_users a WHERE NOT EXISTS ("
        "SELECT 1 FROM records r WHERE r.entity='User' "
        "AND lower(json_extract(r.data,'$.email'))=lower(a.email))"
    ).fetchall()
    for account in accounts:
        stamp = account['created_date'] or now()
        data = {
            'email': account['email'],
            'full_name': account['full_name'] or '',
            'role': account['role'] or 'user',
            'account_status': account['account_status'] or 'active',
        }
        if account['id'] == primary_id:
            data['is_primary_admin'] = True
        conn.execute(
            'INSERT INTO records(id,entity,data,created_date,updated_date) VALUES(?,?,?,?,?)',
            (str(uuid.uuid4()), 'User', json.dumps(data), stamp, stamp),
        )
    # Ensure every employed portal account has one stable staff-directory record.
    # This makes Admin/Principal/Bursary/Librarian bank details and payroll use the
    # same staff ID even if an older account only had a PortalProfile.
    staff_accounts=conn.execute("SELECT id,email,full_name,role,created_date FROM auth_users WHERE role IN ('teacher','staff','principal','bursar','librarian','boarding_staff','school_nurse','admin')").fetchall()
    for account in staff_accounts:
        email=str(account['email'] or '').lower()
        existing=conn.execute("SELECT id FROM records WHERE entity='StaffProfile' AND lower(json_extract(data,'$.email'))=? LIMIT 1",(email,)).fetchone()
        if existing: continue
        portal=conn.execute("SELECT data FROM records WHERE entity='PortalProfile' AND lower(json_extract(data,'$.email'))=? ORDER BY updated_date DESC LIMIT 1",(email,)).fetchone()
        try: profile=json.loads(portal['data']) if portal else {}
        except (TypeError,ValueError): profile={}
        profile.update(email=account['email'],full_name=profile.get('full_name') or account['full_name'] or '',role=account['role'],active=True)
        stamp=account['created_date'] or now()
        conn.execute('INSERT INTO records(id,entity,data,created_date,updated_date) VALUES(?,?,?,?,?)',(str(uuid.uuid4()),'StaffProfile',json.dumps(profile),stamp,stamp))


@app.put('/api/admin/email-settings')
@role_required('admin')
def admin_save_email_settings():
    body = request.get_json(silent=True) or {}
    if not isinstance(body, dict):
        return jsonify(error='Email settings must be a JSON object.'), 400
    try:
        config = _effective_email_config()
    except EmailProviderConfigDecryptionError as exc:
        app.logger.warning('Email settings were not saved because the existing configuration cannot be decrypted.')
        return jsonify(error=str(exc)), 409
    provider = str(body.get('provider', config.get('provider', 'smtp'))).strip().lower()
    if provider not in ('smtp', 'brevo', 'resend', 'gmail'):
        return jsonify(error='Choose SMTP, Brevo, Resend, or Gmail API.'), 400
    sender = str(body.get('sender_email', config.get('sender_email', ''))).strip().lower()
    if sender and not re.fullmatch(r'[^@\s]+@[^@\s]+\.[^@\s]+', sender):
        return jsonify(error='Enter a valid sender email address.'), 400
    config.update({
        'provider': provider,
        'sender_email': sender,
        'smtp_host': str(body.get('smtp_host', config.get('smtp_host', ''))).strip(),
        'smtp_user': str(body.get('smtp_user', config.get('smtp_user', ''))).strip(),
        'gmail_client_id': str(body.get('gmail_client_id', config.get('gmail_client_id', ''))).strip(),
        'smtp_tls': bool(body.get('smtp_tls', config.get('smtp_tls', True))),
        'smtp_ssl': bool(body.get('smtp_ssl', config.get('smtp_ssl', False))),
    })
    try:
        port = int(body.get('smtp_port', config.get('smtp_port', '587')))
    except (TypeError, ValueError):
        return jsonify(error='SMTP port must be a number from 1 to 65535.'), 400
    if not 1 <= port <= 65535:
        return jsonify(error='SMTP port must be a number from 1 to 65535.'), 400
    config['smtp_port'] = str(port)
    if config['smtp_tls'] and config['smtp_ssl']:
        return jsonify(error='Choose either TLS or SSL for SMTP, not both.'), 400
    clear_secrets = body.get('clear_secrets', [])
    if not isinstance(clear_secrets, list) or any(key not in EMAIL_SECRET_FIELDS for key in clear_secrets):
        return jsonify(error='Invalid credential-clear request.'), 400
    for key in EMAIL_SECRET_FIELDS:
        if key in clear_secrets:
            config[key] = ''
        elif body.get(key):
            config[key] = str(body[key]).strip()
    encrypted = _email_config_cipher().encrypt(json.dumps(config).encode()).decode()
    with db() as c:
        c.execute(
            'INSERT INTO email_provider_config(id,config_encrypted,updated_at,updated_by) VALUES(1,?,?,?) '
            'ON CONFLICT(id) DO UPDATE SET config_encrypted=excluded.config_encrypted,updated_at=excluded.updated_at,updated_by=excluded.updated_by',
            (encrypted, now(), current_user()['id']),
        )
    audit(current_user(), 'school_email_settings_updated', 'email_provider_config', '1', {'provider': provider})
    return jsonify(ok=True, message='Email provider settings saved.')


@app.post('/api/admin/email-test')
@role_required('admin')
def admin_send_test_email():
    body = request.get_json(silent=True) or {}
    recipient = str(body.get('email') or '').strip().lower()
    if not re.fullmatch(r'[^@\s]+@[^@\s]+\.[^@\s]+', recipient):
        return jsonify(error='Enter a valid email address for the test message.'), 400
    try:
        base = public_base_url()
        cfg = smtp_config()
    except EmailProviderConfigDecryptionError as exc:
        app.logger.warning('Email test was not sent because the saved configuration cannot be decrypted.')
        return jsonify(error=str(exc)), 409
    except ValueError as exc:
        return jsonify(error=str(exc)), 400
    if not base:
        return jsonify(error='Set the Public application URL in School Settings or PUBLIC_BASE_URL in the server environment before testing email.'), 400
    school_name = cfg.get('SCHOOL_NAME') or 'Your School'
    sent, error = send_mail(
        recipient,
        f'{school_name} email configuration test',
        f'This is a test email from {school_name}.\n\n'
        f'Your school email settings are able to send messages. The school portal is available at:\n{base}/login\n\n'
        'No action is required.',
        'Open the school portal',
    )
    audit(current_user(), 'school_email_test_sent' if sent else 'school_email_test_failed',
          'email_delivery', recipient, {'error': error} if error else {})
    if not sent:
        return jsonify(ok=False, error=error or 'Email delivery failed. Check the latest delivery log.'), 502
    return jsonify(ok=True, message=f'Test email sent to {recipient}.')


def init_db():
    with db() as c:
        c.execute('CREATE TABLE IF NOT EXISTS auth_users (id TEXT PRIMARY KEY, email TEXT UNIQUE NOT NULL, password_hash TEXT NOT NULL, full_name TEXT DEFAULT "", role TEXT DEFAULT "user", account_status TEXT DEFAULT "active", email_verified INTEGER NOT NULL DEFAULT 1, session_version INTEGER NOT NULL DEFAULT 0, created_date TEXT NOT NULL)')
        migrate_schema(c)
        c.execute('CREATE TABLE IF NOT EXISTS records (id TEXT PRIMARY KEY, entity TEXT NOT NULL, data TEXT NOT NULL, created_date TEXT NOT NULL, updated_date TEXT NOT NULL)')
        c.execute('CREATE TABLE IF NOT EXISTS tutoring_schedule_locks (lock_key TEXT PRIMARY KEY)')
        file_content_type = 'BYTEA' if uses_postgres() else 'BLOB'
        c.execute(f'CREATE TABLE IF NOT EXISTS stored_files (filename TEXT PRIMARY KEY, content {file_content_type} NOT NULL, content_type TEXT NOT NULL, size_bytes INTEGER NOT NULL, sha256 TEXT NOT NULL, created_at TEXT NOT NULL)')
        c.execute('CREATE INDEX IF NOT EXISTS idx_stored_files_created ON stored_files(created_at)')
        c.execute('INSERT OR IGNORE INTO schema_migrations(version,applied_at) VALUES(8,?)', (now(),))
        c.execute('CREATE TABLE IF NOT EXISTS email_provider_config (id INTEGER PRIMARY KEY CHECK(id=1), config_encrypted TEXT NOT NULL, updated_at TEXT NOT NULL, updated_by TEXT)')
        c.execute("CREATE TABLE IF NOT EXISTS paystack_config (id INTEGER PRIMARY KEY CHECK(id=1), secret_encrypted TEXT NOT NULL, key_mode TEXT NOT NULL CHECK(key_mode IN ('test','live')), updated_at TEXT NOT NULL, updated_by TEXT NOT NULL)")
        _migrate_legacy_email_settings(c)
        c.execute('CREATE INDEX IF NOT EXISTS idx_auth_users_email_lower ON auth_users(lower(email))')
        c.execute("CREATE INDEX IF NOT EXISTS idx_portal_users_email ON records(entity, lower(json_extract(data,'$.email')))")
        c.execute("CREATE INDEX IF NOT EXISTS idx_portal_users_role ON records(entity, lower(json_extract(data,'$.role')))")
        c.execute("CREATE INDEX IF NOT EXISTS idx_portal_users_status ON records(entity, lower(json_extract(data,'$.account_status')))")
        c.execute("CREATE INDEX IF NOT EXISTS idx_portal_users_role_default ON records(entity, lower(COALESCE(json_extract(data,'$.role'),'user')))")
        c.execute("CREATE INDEX IF NOT EXISTS idx_portal_users_status_default ON records(entity, lower(COALESCE(json_extract(data,'$.account_status'),'pending')))")
        c.execute('CREATE INDEX IF NOT EXISTS idx_records_entity ON records(entity)')
        c.execute("CREATE INDEX IF NOT EXISTS idx_records_assignment_teacher_email ON records(lower(json_extract(data,'$.teacher_email'))) WHERE entity='Assignment'")
        # Query indexes for frequently filtered high-volume records (records exists now).
        c.execute("CREATE INDEX IF NOT EXISTS idx_records_student_class ON records(json_extract(data,'$.class_arm_id')) WHERE entity='Student'")
        c.execute("CREATE INDEX IF NOT EXISTS idx_records_payment_student ON records(json_extract(data,'$.student_id')) WHERE entity='Payment'")
        c.execute("CREATE INDEX IF NOT EXISTS idx_records_request_status ON records(json_extract(data,'$.status')) WHERE entity='PortalRequest'")
        c.execute("CREATE INDEX IF NOT EXISTS idx_records_staff_email ON records(lower(json_extract(data,'$.email'))) WHERE entity='StaffProfile'")
        c.execute("CREATE INDEX IF NOT EXISTS idx_records_attendance_student_date ON records(json_extract(data,'$.student_id'),json_extract(data,'$.date')) WHERE entity='Attendance'")
        c.execute("CREATE INDEX IF NOT EXISTS idx_records_result_student_term ON records(json_extract(data,'$.student_id'),json_extract(data,'$.session'),json_extract(data,'$.term')) WHERE entity='Result'")
        c.execute("CREATE INDEX IF NOT EXISTS idx_records_payment_fee_term ON records(json_extract(data,'$.fee_id'),json_extract(data,'$.session'),json_extract(data,'$.term')) WHERE entity='Payment'")
        c.execute("CREATE INDEX IF NOT EXISTS idx_records_timetable_class ON records(json_extract(data,'$.class_arm_id'),json_extract(data,'$.weekday')) WHERE entity='TimetableEntry'")
        c.execute("CREATE INDEX IF NOT EXISTS idx_records_updated ON records(entity,updated_date)")
        c.execute('CREATE TABLE IF NOT EXISTS reset_tokens (token TEXT PRIMARY KEY, user_id TEXT NOT NULL, expires_at TEXT NOT NULL)')
        c.execute('CREATE TABLE IF NOT EXISTS invite_tokens (token TEXT PRIMARY KEY, record_id TEXT NOT NULL, email TEXT NOT NULL, expires_at TEXT NOT NULL, created_at TEXT NOT NULL)')
        c.execute('CREATE TABLE IF NOT EXISTS verification_codes (email TEXT PRIMARY KEY, code TEXT NOT NULL, expires_at TEXT NOT NULL)')
        c.execute('CREATE TABLE IF NOT EXISTS login_mfa_challenges (challenge_hash TEXT PRIMARY KEY, user_id TEXT NOT NULL, code_hash TEXT NOT NULL, expires_at TEXT NOT NULL, attempts INTEGER NOT NULL DEFAULT 0, created_at TEXT NOT NULL)')
        c.execute('CREATE INDEX IF NOT EXISTS idx_login_mfa_user_expiry ON login_mfa_challenges(user_id,expires_at)')
        c.execute('CREATE TABLE IF NOT EXISTS api_rate_limit_events (id TEXT PRIMARY KEY, bucket TEXT NOT NULL, created_at TEXT NOT NULL)')
        c.execute('CREATE INDEX IF NOT EXISTS idx_api_rate_limit_bucket_time ON api_rate_limit_events(bucket,created_at)')
        # Synchronize the existing School Settings academic period into the session tables; do not create a second settings surface.
        settings_row=c.execute("SELECT data FROM records WHERE entity='SchoolSettings' ORDER BY updated_date DESC LIMIT 1").fetchone()
        if settings_row:
            try: sync_school_settings_period(c,json.loads(settings_row['data']),{'id':'system:school-settings'})
            except Exception: app.logger.exception('Could not synchronize School Settings academic period')
        # Backfill already-published legacy results into the permanent archive without changing or deleting them.
        published=[]
        for rec in c.execute("SELECT id,data,created_date,updated_date FROM records WHERE entity='Result'").fetchall():
            try: result=json.loads(rec['data'])
            except Exception: continue
            if result.get('status')!='published' or not result.get('student_id') or not result.get('session') or not result.get('term'): continue
            published.append((rec,result))
        groups={}
        for rec,result in published:
            key=(str(result['student_id']),str(result['session']),str(result['term']))
            groups.setdefault(key,[]).append((rec,result))
        for (student_id,session_name,term_name),items in groups.items():
            session_row=c.execute('SELECT id FROM academic_sessions WHERE name=?',(session_name,)).fetchone()
            if session_row: session_id=session_row['id']
            else:
                session_id=str(uuid.uuid4()); c.execute('INSERT INTO academic_sessions(id,name,created_by,created_at) VALUES(?,?,?,?)',(session_id,session_name,'system:legacy-import',now()))
            term_row=c.execute('SELECT id FROM academic_terms WHERE session_id=? AND name=?',(session_id,term_name)).fetchone()
            if term_row: term_id=term_row['id']
            else:
                term_id=str(uuid.uuid4()); c.execute('INSERT INTO academic_terms(id,session_id,name,created_by,created_at) VALUES(?,?,?,?,?)',(term_id,session_id,term_name,'system:legacy-import',now()))
            first=items[0][1]; archive_id=str(uuid.uuid4()); archive_date=items[0][0]['updated_date'] or items[0][0]['created_date'] or now()
            c.execute('INSERT OR IGNORE INTO report_card_archive(id,student_id,student_name,admission_no,class_arm_id,class_arm_name,session_name,term_name,session_id,term_id,results_json,published_by,published_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)',(archive_id,student_id,str(first.get('student_name') or student_id),str(first.get('admission_no') or ''),str(first.get('class_arm_id') or ''),str(first.get('class_arm_name') or first.get('level') or ''),session_name,term_name,session_id,term_id,json.dumps([item[1] for item in items]),'system:legacy-import',archive_date))
        production = os.environ.get('APP_ENV', 'development').lower() == 'production'
        bootstrap_email = str(os.environ.get('INITIAL_ADMIN_EMAIL') or '').strip().lower() if production else 'admin@school.local'
        bootstrap_password = os.environ.get('INITIAL_ADMIN_PASSWORD') if production else 'Admin123!'
        legacy_admin = c.execute(
            "SELECT id,email,password_hash,role,account_status FROM auth_users WHERE lower(email)='admin@school.local'"
        ).fetchone() if production else None
        legacy_password_active = bool(
            legacy_admin and check_password_hash(legacy_admin['password_hash'], 'Admin123!')
        )
        if production and legacy_password_active:
            # Neon may already contain real school records. Permit a narrowly
            # scoped, one-time password rotation of the existing legacy admin;
            # never reset/reseed records or silently create a second owner.
            if os.environ.get('ROTATE_LEGACY_ADMIN_PASSWORD', '').strip().lower() != 'true':
                raise RuntimeError(
                    'Production startup refused: the existing admin@school.local account still uses the default password. '
                    'For a one-time secure rotation, set ROTATE_LEGACY_ADMIN_PASSWORD=true and set '
                    'INITIAL_ADMIN_EMAIL=admin@school.local plus a new strong INITIAL_ADMIN_PASSWORD in the hosting environment.'
                )
            if legacy_admin['role'] != 'admin' or legacy_admin['account_status'] != 'active':
                raise RuntimeError(
                    'Production startup refused: the legacy administrator account is not active with the Admin role. '
                    'Review the existing Neon account before attempting password rotation.'
                )
            configured_email = str(os.environ.get('INITIAL_ADMIN_EMAIL') or '').strip().lower()
            if configured_email != 'admin@school.local':
                raise RuntimeError(
                    'Production startup refused: during legacy administrator rotation, INITIAL_ADMIN_EMAIL must be '
                    'admin@school.local. This prevents creating a second administrator or changing the existing owner identity.'
                )
            if not bootstrap_password or len(bootstrap_password) < 16 or password_policy_error(bootstrap_password):
                raise RuntimeError(
                    'Production startup refused: set INITIAL_ADMIN_PASSWORD to a new unique password of at least '
                    '16 characters containing uppercase and lowercase letters, a number, and a symbol.'
                )
            if check_password_hash(legacy_admin['password_hash'], bootstrap_password):
                raise RuntimeError(
                    'Production startup refused: INITIAL_ADMIN_PASSWORD must differ from the active default password.'
                )
            c.execute(
                'UPDATE auth_users SET password_hash=?,session_version=session_version+1 WHERE id=?',
                (generate_password_hash(bootstrap_password), legacy_admin['id']),
            )
            bootstrap_email = 'admin@school.local'
            app.logger.warning(
                'Completed one-time password rotation for the existing legacy administrator; no school records were reset.'
            )
        if production and not bootstrap_email:
            existing_admin = c.execute("SELECT id,email,password_hash FROM auth_users WHERE role='admin' ORDER BY created_date LIMIT 1").fetchone()
            if existing_admin:
                bootstrap_email = str(existing_admin['email']).lower()
            else:
                bootstrap_email = ''
        exists = c.execute('SELECT id,password_hash FROM auth_users WHERE lower(email)=?', (bootstrap_email,)).fetchone() if bootstrap_email else None
        if production and not exists:
            # Re-check the legacy guard before any bootstrap account creation.
            legacy_admin = c.execute("SELECT password_hash FROM auth_users WHERE lower(email)='admin@school.local'").fetchone()
            if legacy_admin and check_password_hash(legacy_admin['password_hash'], 'Admin123!'):
                raise RuntimeError('Production startup refused: the default local administrator password is still active.')
        if production and not exists:
            if not re.fullmatch(r'[^@\s]+@[^@\s]+\.[^@\s]+', bootstrap_email):
                raise RuntimeError('Production startup refused: set INITIAL_ADMIN_EMAIL to a valid administrator email for the first run.')
            if not bootstrap_password or len(bootstrap_password) < 16 or password_policy_error(bootstrap_password):
                raise RuntimeError('Production startup refused: set INITIAL_ADMIN_PASSWORD to a unique password of at least 16 characters containing uppercase and lowercase letters, a number, and a symbol.')
        if not exists:
            uid = str(uuid.uuid4())
            admin_name = str(os.environ.get('INITIAL_ADMIN_NAME') or 'School Administrator').strip() if production else 'School Administrator'
            c.execute('INSERT INTO auth_users(id,email,password_hash,full_name,role,account_status,created_date) VALUES(?,?,?,?,?,?,?)', (uid,bootstrap_email,generate_password_hash(bootstrap_password),admin_name,'admin','active',now()))
            c.execute('INSERT INTO records(id,entity,data,created_date,updated_date) VALUES(?,?,?,?,?)', (str(uuid.uuid4()),'User',json.dumps({'email':bootstrap_email,'full_name':admin_name,'role':'admin','account_status':'active','is_primary_admin':True}),now(),now()))
        # Stable primary-owner identity: initialise once, then preserve across email changes.
        c.execute('CREATE TABLE IF NOT EXISTS school_security_settings (id INTEGER PRIMARY KEY CHECK(id=1), primary_admin_user_id TEXT, updated_at TEXT NOT NULL)')
        c.execute('INSERT OR IGNORE INTO school_security_settings(id,primary_admin_user_id,updated_at) VALUES(1,NULL,?)',(now(),))
        owner=c.execute('SELECT primary_admin_user_id FROM school_security_settings WHERE id=1').fetchone()
        if not owner or not owner['primary_admin_user_id']:
            flagged=None
            for user_record in c.execute("SELECT data FROM records WHERE entity='User'").fetchall():
                try: payload=json.loads(user_record['data'])
                except Exception: continue
                if payload.get('is_primary_admin'):
                    flagged=c.execute('SELECT id FROM auth_users WHERE lower(email)=?',(str(payload.get('email','')).lower(),)).fetchone()
                    if flagged: break
            primary=flagged or c.execute('SELECT id FROM auth_users WHERE lower(email)=?',(bootstrap_email,)).fetchone()
            if primary:
                c.execute('UPDATE school_security_settings SET primary_admin_user_id=?,updated_at=? WHERE id=1',(primary['id'],now()))
                c.execute("UPDATE auth_users SET role='admin',account_status='active' WHERE id=?",(primary['id'],))
                owner_email=c.execute('SELECT email,full_name,role,account_status FROM auth_users WHERE id=?',(primary['id'],)).fetchone()
                existing=c.execute("SELECT id,data FROM records WHERE entity='User' AND lower(json_extract(data,'$.email'))=?",(owner_email['email'].lower(),)).fetchall()
                if existing:
                    for item in existing:
                        payload=json.loads(item['data']); payload.update(role='admin',account_status='active',is_primary_admin=True)
                        c.execute('UPDATE records SET data=?,updated_date=? WHERE id=?',(json.dumps(payload),now(),item['id']))
                else:
                    c.execute('INSERT INTO records(id,entity,data,created_date,updated_date) VALUES(?,?,?,?,?)',(str(uuid.uuid4()),'User',json.dumps({**dict(owner_email),'is_primary_admin':True}),now(),now()))
        sync_portal_account_records(c)


def admin_required(fn):
    @wraps(fn)
    @login_required
    def wrapped(*args, **kwargs):
        user=current_user()
        if user.get('role') not in ('admin','principal'):
            return jsonify(error='You do not have permission to perform this action.'),403
        if is_restricted_admin(user):
            privilege_key=ENDPOINT_PRIVILEGE_MAP.get(request.endpoint)
            if not privilege_key or not has_staff_privilege(user,privilege_key):
                return jsonify(error='This Admin account is limited to its assigned privileges.'),403
        return fn(*args, **kwargs)
    return wrapped


def schemas():
    result = {}
    if SCHEMA_DIR.exists():
        for p in SCHEMA_DIR.glob('*.jsonc'):
            try: result[p.stem] = json.loads(p.read_text(encoding='utf-8'))
            except Exception: pass
    result.setdefault('FeeItem', {'required':['name','amount']})
    return result
SCHEMAS = schemas()


def clean_entity(name):
    if name not in SCHEMAS and name != 'User': abort(404)
    return name


def _policy_matches(rule, user, row):
    """Evaluate the subset of Base44 RLS expressions used by this project."""
    if rule is None: return False
    if rule == {}: return True
    if not isinstance(rule, dict): return False
    if "$or" in rule:
        return any(_policy_matches(part, user, row) for part in rule["$or"])
    if "$and" in rule:
        return all(_policy_matches(part, user, row) for part in rule["$and"])
    for key, expected in rule.items():
        if key == "user_condition":
            for field, value in expected.items():
                if user.get(field) != value: return False
        elif key.startswith("data."):
            field = key[5:]
            if expected == "{{user.email}}": expected = user.get("email", "")
            actual = row.get(field)
            if isinstance(actual, str) and isinstance(expected, str):
                if actual.lower() != expected.lower(): return False
            elif actual != expected: return False
        else:
            return False
    return True


def _policy(entity, action):
    schema = SCHEMAS.get(entity, {})
    rls = schema.get('rls') or {}
    if entity == 'User':
        return {'user_condition': {'role': 'admin'}}
    if entity == 'FeeItem':
        return {'read': {}, 'create': {'$or':[{'user_condition':{'role':'admin'}},{'user_condition':{'role':'principal'}},{'user_condition':{'role':'bursar'}}]}, 'update': {'$or':[{'user_condition':{'role':'admin'}},{'user_condition':{'role':'principal'}},{'user_condition':{'role':'bursar'}}]}, 'delete': {'$or':[{'user_condition':{'role':'admin'}},{'user_condition':{'role':'principal'}},{'user_condition':{'role':'bursar'}}]}}.get(action)
    # Missing policies are intentionally denied rather than granting broad access.
    return rls.get(action)


def _teacher_assignments(user):
    with db() as c: rows=c.execute("SELECT data FROM records WHERE entity='Assignment'").fetchall()
    result=[]
    for row in rows:
        try: item=json.loads(row['data'])
        except Exception: continue
        if str(item.get('teacher_email','')).lower()==str(user.get('email','')).lower(): result.append(item)
    return result


def teacher_assignment_allows(user, result, write=False):
    """Scope teacher result access to assigned class arms and subjects."""
    class_id=str(result.get('class_arm_id') or '')
    subject_id=str(result.get('subject_id') or '')
    for assignment in _teacher_assignments(user):
        if str(assignment.get('class_arm_id') or '')!=class_id: continue
        if write:
            if assignment.get('type')=='subject' and str(assignment.get('subject_id') or '')==subject_id: return True
        elif assignment.get('type')=='form' or (assignment.get('type')=='subject' and str(assignment.get('subject_id') or '')==subject_id):
            return True
    return False


def teacher_has_class(user, class_id, form_only=False):
    for assignment in _teacher_assignments(user):
        if str(class_id or '') in {str(assignment.get('class_arm_id') or ''),str(assignment.get('class_arm_name') or '')} and (not form_only or assignment.get('type')=='form'):
            return True
    return False


def _student_contact_emails(data):
    """Normalize legacy and multi-guardian contact fields without trusting client-supplied links."""
    values=[]
    for key in ('user_email','student_email','guardian_email','parent_email','guardian_email_2','parent_email_2'):
        value=data.get(key)
        if isinstance(value,str) and value.strip(): values.append(value.strip().lower())
    for key in ('guardian_emails','parent_emails','guardian_contacts','guardians'):
        value=data.get(key)
        if isinstance(value,str):
            values.extend(x.strip().lower() for x in re.split(r'[,;\n]+',value) if x.strip())
        elif isinstance(value,list):
            for item in value:
                if isinstance(item,str) and item.strip(): values.append(item.strip().lower())
                elif isinstance(item,dict):
                    email=item.get('email') or item.get('guardian_email') or item.get('parent_email')
                    if isinstance(email,str) and email.strip(): values.append(email.strip().lower())
    return set(values)


def _student_identity_emails(data):
    return {
        str(data.get(field) or '').strip().lower()
        for field in ('user_email', 'student_email')
        if str(data.get(field) or '').strip()
    }


def _student_guardian_emails(data):
    values = set()
    for field in ('guardian_email', 'parent_email', 'guardian_email_2', 'parent_email_2'):
        value = data.get(field)
        if isinstance(value, str) and value.strip():
            values.add(value.strip().lower())
    for field in ('guardian_emails', 'parent_emails', 'guardian_contacts', 'guardians'):
        value = data.get(field)
        if isinstance(value, str):
            values.update(item.strip().lower() for item in re.split(r'[,;\n]+', value) if item.strip())
        elif isinstance(value, list):
            for item in value:
                email = item if isinstance(item, str) else (
                    item.get('email') or item.get('guardian_email') or item.get('parent_email')
                    if isinstance(item, dict) else ''
                )
                if isinstance(email, str) and email.strip():
                    values.add(email.strip().lower())
    return values


def linked_students(user):
    email=str(user.get('email','')).strip().lower()
    if not email: return []
    role = user.get('role')
    if role not in ('student', 'parent'):
        return []
    with db() as c:
        rows=c.execute("SELECT id,data FROM records WHERE entity='Student'").fetchall()
    linked=[]
    for row in rows:
        try: data=json.loads(row['data'])
        except json.JSONDecodeError: continue
        matching_emails = _student_identity_emails(data) if role == 'student' else _student_guardian_emails(data)
        if email in matching_emails:
            data['_record_id']=row['id']; linked.append(data)
    return linked


def fee_items_for_student(conn, student, session_name, term_name, category=None):
    rows=conn.execute("SELECT id,data FROM records WHERE entity='FeeItem'").fetchall()
    settings=_boarding_settings(conn)
    result=[]
    for row in rows:
        fee=json.loads(row['data']); fee['id']=row['id']
        if fee.get('archived') or fee.get('session') not in ('',None,session_name) or fee.get('term') not in ('',None,term_name): continue
        if fee.get('boarding_only') and not _is_boarder(student,settings): continue
        if fee.get('level') and fee.get('level') not in (student.get('level'), 'all'): continue
        if fee.get('track') and fee.get('track') not in (student.get('track'), 'all'): continue
        if fee.get('class_arm_id') and fee.get('class_arm_id') not in (student.get('class_arm_id'), student.get('class_arm_name')): continue
        fee_category=fee.get('category') or 'school_fee'
        if category and fee_category!=category: continue
        fee['category']=fee_category
        result.append(fee)
    return result


def school_fee_balance(conn, student, session_name, term_name):
    fee_items=fee_items_for_student(conn,student,session_name,term_name,'school_fee')
    billed=sum(float(fee.get('amount') or 0) for fee in fee_items)
    student_id=str(student.get('_record_id') or student.get('id') or '')
    paid_rows=conn.execute("SELECT data FROM records WHERE entity='Payment'").fetchall()
    paid=sum(float(payment.get('amount') or 0) for row in paid_rows
             if (payment:=json.loads(row['data'])).get('student_id')==student_id
             and payment.get('session')==session_name and payment.get('term')==term_name
             and payment.get('type','payment') not in ('refund','reversal')
             and (payment.get('fee_category') in (None,'','school_fee')))
    pending=conn.execute("SELECT COALESCE(SUM(amount),0) AS total FROM fee_payment_submissions WHERE student_id=? AND session=? AND term=? AND fee_category='school_fee' AND status='pending'",(student_id,session_name,term_name)).fetchone()['total']
    return {'billed':billed,'paid':paid,'pending':float(pending or 0),'items':fee_items,'is_paid':paid>=billed,'has_schedule':billed>0}


def learner_fee_access(user, student_id=None, include_result_penalties=False):
    if user.get('role') not in ('student','parent'): return True
    linked=linked_students(user)
    if student_id:
        linked=[student for student in linked if str(student.get('_record_id') or student.get('id') or '')==str(student_id)]
    if not linked: return False
    with db() as c:
        settings_row=c.execute("SELECT data FROM records WHERE entity='SchoolSettings' ORDER BY updated_date DESC LIMIT 1").fetchone()
        settings=json.loads(settings_row['data']) if settings_row else {}
        session_name=str(settings.get('session') or ''); term_name=str(settings.get('term') or '')
        if not session_name or not term_name: return True
        for student in linked:
            student_id=str(student.get('_record_id') or student.get('id') or '')
            student['_record_id']=student_id
            balance=school_fee_balance(c,student,session_name,term_name)
            if balance['has_schedule'] and not balance['is_paid']: return False
            if not include_result_penalties: continue
            for fee in fee_items_for_student(c,student,session_name,term_name,'other_fee'):
                deadline=str(fee.get('deadline') or '')
                if fee.get('penalty_type')!='withhold_results' or not deadline or datetime.now().date().isoformat()<=deadline: continue
                payment=c.execute("SELECT 1 FROM records WHERE entity='Payment' AND json_extract(data,'$.student_id')=? AND json_extract(data,'$.fee_id')=? AND json_extract(data,'$.session')=? AND json_extract(data,'$.term')=? AND json_extract(data,'$.type') NOT IN ('refund','reversal') LIMIT 1",(student_id,fee['id'],session_name,term_name)).fetchone()
                if not payment: return False
        return True


def payment_fee_error(conn, payment):
    if payment.get('type','payment') in ('refund','reversal','credit') or not payment.get('fee_id'):
        return None
    student_row=conn.execute("SELECT id,data FROM records WHERE id=? AND entity='Student'",(str(payment.get('student_id') or ''),)).fetchone()
    if not student_row: return 'Payment must reference a registered student.'
    student=json.loads(student_row['data']); student['_record_id']=student_row['id']
    session_name=str(payment.get('session') or ''); term_name=str(payment.get('term') or ''); fee_id=str(payment.get('fee_id') or '')
    if payment.get('fee_category')=='school_fee':
        if fee_id!='school_fees': return 'School fee payments must use the School fees bundle.'
        expected=school_fee_balance(conn,student,session_name,term_name)['billed']
        fee_rows=fee_items_for_student(conn,student,session_name,term_name,'school_fee')
        installments_allowed=bool(fee_rows) and all(fee.get('installments_allowed') is True for fee in fee_rows)
    else:
        fee=next((item for item in fee_items_for_student(conn,student,session_name,term_name,'other_fee') if item['id']==fee_id),None)
        if not fee: return 'The selected fee is not configured for this student and term.'
        expected=float(fee.get('amount') or 0)
        if fee.get('deadline') and datetime.now().date().isoformat()>str(fee['deadline']) and fee.get('penalty_type')=='extra_fee': expected+=float(fee.get('penalty_amount') or 0)
        installments_allowed=fee.get('installments_allowed') is True
    paid=0
    for row in conn.execute("SELECT data FROM records WHERE entity='Payment'").fetchall():
        existing=json.loads(row['data'])
        if existing.get('student_id')!=student_row['id'] or existing.get('session')!=session_name or existing.get('term')!=term_name or existing.get('type','payment') in ('refund','reversal','credit'):
            continue
        if payment.get('fee_category')=='school_fee':
            if existing.get('fee_category') in (None,'','school_fee'): paid+=float(existing.get('amount') or 0)
        elif existing.get('fee_id')==fee_id:
            paid+=float(existing.get('amount') or 0)
    if payment.get('fee_category')=='school_fee':
        pending_query="SELECT COALESCE(SUM(amount),0) AS total FROM fee_payment_submissions WHERE student_id=? AND session=? AND term=? AND fee_category='school_fee' AND status='pending' AND id<>?"
        pending_args=(student_row['id'],session_name,term_name,str(payment.get('_ignore_submission_id') or ''))
    else:
        pending_query="SELECT COALESCE(SUM(amount),0) AS total FROM fee_payment_submissions WHERE student_id=? AND fee_id=? AND session=? AND term=? AND status='pending' AND id<>?"
        pending_args=(student_row['id'],fee_id,session_name,term_name,str(payment.get('_ignore_submission_id') or ''))
    pending=float(conn.execute(pending_query,pending_args).fetchone()['total'] or 0)
    if payment.get('fee_category')=='school_fee':
        gateway_pending_query="SELECT COALESCE(SUM(amount_kobo),0) AS total FROM paystack_transactions WHERE student_id=? AND fee_id='school_fees' AND session=? AND term=? AND status='pending' AND created_at>? AND reference<>?"
        gateway_pending_args=(student_row['id'],session_name,term_name,(datetime.now(timezone.utc)-timedelta(hours=2)).isoformat(),str(payment.get('_ignore_paystack_reference') or ''))
    else:
        gateway_pending_query="SELECT COALESCE(SUM(amount_kobo),0) AS total FROM paystack_transactions WHERE student_id=? AND fee_id=? AND session=? AND term=? AND status='pending' AND created_at>? AND reference<>?"
        gateway_pending_args=(student_row['id'],fee_id,session_name,term_name,(datetime.now(timezone.utc)-timedelta(hours=2)).isoformat(),str(payment.get('_ignore_paystack_reference') or ''))
    gateway_pending=float(conn.execute(gateway_pending_query,gateway_pending_args).fetchone()['total'] or 0)/100
    try: amount=float(payment.get('amount') or 0)
    except (TypeError,ValueError): return 'Payment amount must be numeric.'
    remaining=max(expected-paid-pending-gateway_pending,0)
    if amount<=0 or amount>remaining+0.01: return f'The remaining configured balance is {remaining:.2f}.'
    if not installments_allowed and abs(amount-remaining)>0.01: return f'The configured fee must be paid in full ({remaining:.2f}); installments are not enabled for this fee.'
    return None


def can_read(user, entity, row):
    role=user.get('role')
    if entity in ('BoardingHouse','BoardingRoom'):
        return role in ('admin','principal','boarding_staff') or has_staff_privilege(user,'manage_boarding')
    if entity == 'Student' and role == 'boarding_staff':
        return row.get('boarding_status','day') == 'boarder'
    read_privileges = {
        'Student': ('register_students','edit_students','delete_students','manage_documents','manage_student_attendance'),
        'Assignment': ('assign_teachers','manage_timetable','manage_staff_records'),
        'ClassArm': ('manage_classes','assign_teachers','manage_timetable','manage_exam_timetable','manage_documents','manage_staff_records','register_students','manage_student_attendance'),
        'Subject': ('manage_classes','assign_teachers','manage_timetable','manage_exam_timetable','manage_documents','manage_staff_records'),
        'TimetableEntry': ('manage_timetable',), 'CalendarEvent': ('manage_exam_timetable','manage_notices'),
        'Attendance': ('manage_student_attendance',), 'Notice': ('manage_notices',),
        'StudentDocument': ('manage_documents',), 'ResourceItem': ('manage_documents',),
        'LibraryBook': ('manage_library',), 'LibraryLoan': ('manage_library',),
        'StaffProfile': ('manage_staff_records','assign_teachers','manage_timetable','manage_staff_attendance'), 'PortalRequest': ('approve_requests','manage_portal_requests'),
        'FeeItem': ('approve_finance',), 'Payment': ('approve_finance',),
    }
    if entity == 'CalendarEvent':
        calendar_key = 'manage_exam_timetable' if str(row.get('type') or '').casefold() in ('exam','examination') else 'manage_notices'
        if has_staff_privilege(user,calendar_key): return True
    if is_restricted_admin(user):
        return any(has_staff_privilege(user,key) for key in read_privileges.get(entity,()))
    if any(has_staff_privilege(user,key) for key in read_privileges.get(entity,())):
        return True
    if entity == 'PortalRequest':
        if role in ('admin','principal','bursar','librarian','boarding_staff'): return True
        email=str(user.get('email','')).strip().lower()
        if role == 'student':
            linked_ids={str(x.get('_record_id') or x.get('id') or '') for x in linked_students(user)}
            return (str(row.get('student_id') or '') in linked_ids
                    and (not row.get('student_email') or str(row.get('student_email')).lower()==email))
        if role == 'parent':
            linked_ids={str(x.get('_record_id') or x.get('id') or '') for x in linked_students(user)}
            return str(row.get('student_id') or '') in linked_ids and email in _student_contact_emails(row)
        return False
    if entity == 'Assignment' and role in ('student','parent'):
        class_ids={str(x.get('class_arm_id') or '') for x in linked_students(user)}
        return str(row.get('class_arm_id') or '') in class_ids
    if entity == 'StaffProfile' and role in ('student','parent'):
        if str(row.get('role') or '').lower() == 'principal': return True
        email=str(row.get('email') or '').lower()
        with db() as c:
            assignments=[json.loads(x['data']) for x in c.execute("SELECT data FROM records WHERE entity='Assignment'").fetchall()]
        form_emails={str(a.get('teacher_email') or '').lower() for a in assignments if a.get('type')=='form' and str(a.get('class_arm_id') or '') in {str(x.get('class_arm_id') or '') for x in linked_students(user)}}
        return email in form_emails
    if entity == 'StudentDocument':
        if role in ('admin','principal','bursar'): return True
        if role == 'teacher':
            return teacher_has_class(user, row.get('class_arm_id') or row.get('class_arm_name'))
        if role in ('student','parent'):
            email=str(user.get('email','')).strip().lower()
            linked_ids={str(x.get('_record_id') or x.get('id') or '') for x in linked_students(user)}
            return (str(row.get('student_id') or '') in linked_ids
                    and email in _student_contact_emails(row))
        return False
    if entity=='CalendarEvent' and role in ('student','parent') and str(row.get('type') or '').casefold() in ('exam','examination'):
        return learner_fee_access(user)
    if entity=='ResourceItem' and role in ('student','parent'):
        return row.get('status') in (None,'approved')
    if entity=='Result' and role in ('admin','principal'):
        return row.get('status') in ('approved','published')
    if entity=='Result' and role=='teacher': return teacher_assignment_allows(user,row,write=False)
    if entity=='Result' and role in ('student','parent'):
        if row.get('status')!='published': return False
        if not learner_fee_access(user,row.get('student_id'),include_result_penalties=True): return False
        email=str(user.get('email','')).lower(); linked=linked_students(user)
        ids={str(x.get('_record_id','')) for x in linked}; ids.update(str(x.get('id','')) for x in linked)
        admissions={str(x.get('admission_no','')).lower() for x in linked if x.get('admission_no')}
        return (str(row.get('student_id','')) in ids or email in _student_contact_emails(row) or str(row.get('admission_no','')).lower() in admissions)
    if entity=='Payment' and role=='teacher':
        student_ids=set()
        with db() as c:
            for rec in c.execute("SELECT id,data FROM records WHERE entity='Student'").fetchall():
                student=json.loads(rec['data'])
                if teacher_has_class(user,student.get('class_arm_id'),form_only=True): student_ids.add(rec['id'])
        return str(row.get('student_id') or '') in student_ids
    if entity=='Payment' and role in ('student','parent'):
        linked=linked_students(user)
        ids={str(student.get('_record_id') or '') for student in linked}
        ids.update(str(student.get('id') or '') for student in linked)
        admissions={str(student.get('admission_no') or '').lower() for student in linked if student.get('admission_no')}
        return str(row.get('student_id') or '') in ids or str(row.get('admission_no') or '').lower() in admissions
    if entity=='Student' and role=='teacher': return teacher_has_class(user,row.get('class_arm_id') or row.get('class_arm_name'))
    if entity=='Student' and role=='student':
        email=str(user.get('email','')).strip().lower()
        return email in _student_identity_emails(row)
    if entity=='Student' and role=='parent':
        email=str(user.get('email','')).strip().lower()
        return email in _student_guardian_emails(row)
    if entity=='Attendance' and role=='teacher': return teacher_has_class(user,row.get('class_arm_id'),form_only=True)
    if entity=='Attendance' and role in ('student','parent'):
        linked=linked_students(user); ids={str(x.get('_record_id','')) for x in linked}
        ids.update(str(x.get('id','')) for x in linked)
        email=str(user.get('email','')).lower()
        return str(row.get('student_id','')) in ids or email in _student_contact_emails(row)
    if entity=='TimetableEntry':
        if role in ('admin','principal'): return True
        if role=='teacher': return str(row.get('teacher_email','')).lower()==str(user.get('email','')).lower() or str(row.get('teacher_id',''))==str(user.get('id','')) or teacher_has_class(user,row.get('class_arm_id'))
        if role in ('student','parent'):
            class_key=str(row.get('class_arm_id') or row.get('class_arm_name') or '')
            matching=[student for student in linked_students(user) if class_key in {str(student.get(field) or '') for field in ('class_arm_id','class_arm','class_arm_name','current_class_arm','class_key')}]
            return bool(matching)
        return False
    if entity=='StaffPayment':
        if role in ('admin','principal','bursar'): return True
        return role in ('teacher','staff') and str(row.get('staff_email','')).lower()==str(user.get('email','')).lower()
    return bool(_policy_matches(_policy(entity, 'read'), user, row))


def can_write(user, entity, action, row=None):
    row=row or {}; role=user.get('role')
    if entity in ('BoardingHouse','BoardingRoom'):
        return role == 'admin' or (role == 'principal' and action in ('create','update'))
    if entity == 'Payment':
        return role == 'bursar'
    privilege = None
    if entity == 'Student':
        privilege = 'register_students' if action == 'create' else ('edit_students' if action == 'update' else 'delete_students')
    elif entity == 'Assignment': privilege = 'assign_teachers'
    elif entity in ('ClassArm','Subject'): privilege = 'manage_classes'
    elif entity == 'TimetableEntry': privilege = 'manage_timetable'
    elif entity == 'CalendarEvent': privilege = 'manage_exam_timetable' if str(row.get('type') or '').casefold() in ('exam','examination') else 'manage_notices'
    elif entity == 'Attendance': privilege = 'manage_student_attendance'
    elif entity == 'Notice': privilege = 'manage_notices'
    elif entity in ('StudentDocument','ResourceItem'): privilege = 'manage_documents'
    elif entity in ('LibraryBook','LibraryLoan'): privilege = 'manage_library'
    elif entity == 'StaffProfile': privilege = 'manage_staff_records'
    if privilege and has_staff_privilege(user,privilege): return True
    if is_restricted_admin(user): return False
    if entity == 'PortalRequest':
        if action == 'create':
            return role in ('student','parent')
        if action == 'update':
            return role in ('admin','principal','bursar','librarian')
        if action == 'delete':
            return role in ('admin','principal')
        return False
    if entity == 'StudentDocument':
        if action == 'create':
            if role in ('admin','principal','bursar'): return True
            if role == 'teacher': return teacher_has_class(user, row.get('class_arm_id') or row.get('class_arm_name'))
            if role in ('student','parent'):
                email=str(user.get('email','')).strip().lower()
                linked_ids={str(x.get('_record_id') or x.get('id') or '') for x in linked_students(user)}
                return str(row.get('student_id') or '') in linked_ids and email in _student_contact_emails(row)
        if action == 'update': return role in ('admin','principal')
        if action == 'delete': return role in ('admin','principal')
        return False
    if entity == 'StaffProfile' and action == 'update' and role not in ('admin','principal'):
        return str(row.get('email','')).lower()==str(user.get('email','')).lower()
    if entity=='Result' and role=='teacher': return action in ('create','update') and teacher_assignment_allows(user,row,write=True)
    if entity=='Attendance': return role=='teacher' and action in ('create','update') and teacher_has_class(user,row.get('class_arm_id'),form_only=True)
    if entity in ('FeeItem','StaffPayment'): return False
    rule = _policy(entity, action)
    return bool(rule is not None and _policy_matches(rule, user, row))


def validate_entity(name, data, partial=False):
    if not isinstance(data, dict): return 'Record must be a JSON object.'
    if name == 'SchoolSettings' and LEGACY_EMAIL_FIELDS.intersection(data):
        return 'Configure email credentials in the administrator-only School email settings instead.'
    if name == 'SchoolSettings' and isinstance(data, dict) and 'public_base_url' in data:
        url_error = validate_public_base_url(str(data.get('public_base_url') or '').strip())
        if url_error:
            return url_error
    if name == 'SchoolSettings' and isinstance(data, dict):
        url_error = validate_external_results_url(str(data.get('external_results_url') or '').strip())
        if url_error:
            return url_error
        if data.get('external_results_enabled') and (
            not str(data.get('external_results_url') or '').strip()
            or not str(data.get('external_results_name') or '').strip()
        ):
            return 'External results enablement requires a website URL and display name.'
        commission = data.get('tutoring_default_commission_percent')
        if commission is not None:
            try:
                commission = float(commission)
            except (TypeError, ValueError):
                return 'Tutoring commission must be a number between 0 and 100.'
            if commission < 0 or commission > 100:
                return 'Tutoring commission must be between 0 and 100 percent.'
        minimum_fee = data.get('tutoring_min_lesson_fee')
        maximum_fee = data.get('tutoring_max_lesson_fee')
        try:
            minimum_fee = float(minimum_fee or 0)
            maximum_fee = float(maximum_fee or 0)
        except (TypeError, ValueError):
            return 'Tutoring lesson fees must be numbers.'
        if minimum_fee < 0 or maximum_fee < 0:
            return 'Tutoring lesson fees cannot be negative.'
        if maximum_fee > 0 and minimum_fee > maximum_fee:
            return 'Minimum tutoring fee cannot be greater than the maximum fee.'
        try:
            transport_cap=float(data.get('tutoring_max_transport_fee') or 0)
        except (TypeError,ValueError):
            return 'Maximum tutoring transportation fee must be a number.'
        if transport_cap < 0:
            return 'Maximum tutoring transportation fee cannot be negative.'
        price_rules=data.get('tutoring_price_rules') or []
        if not isinstance(price_rules,list):
            return 'Tutoring price rules must be a list.'
        for rule in price_rules:
            if not isinstance(rule,dict) or not rule.get('subject') or not rule.get('class_name'):
                return 'Each tutoring price rule must include a subject and class.'
            pricing_type=str(rule.get('pricing_type') or 'range')
            if pricing_type not in ('fixed','minimum','range'):
                return 'Invalid tutoring price rule type.'
            try:
                fixed=float(rule.get('fixed_fee') or 0); rule_min=float(rule.get('min_fee') or 0); rule_max=float(rule.get('max_fee') or 0)
            except (TypeError,ValueError):
                return 'Tutoring price rule amounts must be numbers.'
            if min(fixed,rule_min,rule_max)<0:
                return 'Tutoring price rule amounts cannot be negative.'
            if pricing_type=='fixed' and fixed<=0:
                return 'Fixed tutoring price rules require a positive fee.'
            if pricing_type=='minimum' and rule_min<=0:
                return 'Minimum tutoring price rules require a positive minimum.'
            if pricing_type=='range' and (rule_min<=0 or rule_max<rule_min):
                return 'Tutoring price ranges require a valid minimum and maximum.'
    # Enforce the school's class/track structure on all new writes, not only in the UI.
    if name == 'ClassArm':
        level = str(data.get('level', '')).strip().upper().replace(' ', '')
        track = str(data.get('track') or '').strip()
        if level in ('JSS1', 'JSS2', 'JSS3', 'SS1') and track:
            return 'JSS1–JSS3 and SS1 use class arms only; tracks are not allowed.'
        if level in ('SS2', 'SS3') and track not in ('Science', 'Art', 'Arts', 'Commercial'):
            return 'SS2 and SS3 class arms must use the Science, Art or Commercial track.'
        if level not in ('JSS1', 'JSS2', 'JSS3', 'SS1', 'SS2', 'SS3'):
            return 'Class level must be JSS 1, JSS 2, JSS 3, SS 1, SS 2 or SS 3.'
    schema = SCHEMAS.get(name, {})

    if not partial:
        missing = [k for k in schema.get('required', []) if data.get(k) in (None, '')]
        if missing: return 'Missing required fields: ' + ', '.join(missing)
    properties = schema.get('properties', {})
    for field, value in data.items():
        spec = properties.get(field, {})
        allowed = spec.get('enum')
        if value is not None and allowed and value not in allowed:
            return f'Invalid value for {field}. Allowed values: {", ".join(allowed)}.'
        typ = spec.get('type')
        if value is not None and typ == 'string' and not isinstance(value, str): return f'{field} must be text.'
        if value is not None and typ == 'boolean' and not isinstance(value, bool): return f'{field} must be true or false.'
        if value is not None and typ == 'number' and (isinstance(value, bool) or not isinstance(value, (int, float))): return f'{field} must be a number.'
        if value is not None and typ == 'array' and not isinstance(value, list): return f'{field} must be a list.'
    return None


CSV_IMPORT_FIELDS = {
    'Student': {
        'admission_no','full_name','gender','date_of_birth','admission_date','level',
        'class_arm_id','class_arm_name','track','status','guardian_name','guardian_phone',
        'guardian_email','user_email','address','boarding_status',
    },
    'StaffProfile': {
        'full_name','email','phone','gender','date_of_birth','nationality','address',
        'role','active','employment_date',
    },
}


def _validate_school_import_rows(conn, entity, rows):
    errors=[]
    seen_keys=set()
    existing_keys=set()
    unique_field='admission_no' if entity=='Student' else 'email'
    for existing in conn.execute('SELECT data FROM records WHERE entity=?',(entity,)).fetchall():
        try:
            data=json.loads(existing['data'])
        except json.JSONDecodeError:
            continue
        key=str(data.get(unique_field) or '').strip().casefold()
        if key:
            existing_keys.add(key)
    for row in rows:
        line=row['line']
        data=row['data']
        key=str(data.get(unique_field) or '').strip().casefold()
        if key and (key in existing_keys or key in seen_keys):
            errors.append(f"Line {line}: {unique_field.replace('_',' ').title()} {key} is already in use.")
        if key:
            seen_keys.add(key)
        if entity=='StaffProfile':
            email=str(data.get('email') or '').strip()
            if email and not re.fullmatch(r'[^@\s]+@[^@\s]+\.[^@\s]+',email):
                errors.append(f'Line {line}: enter a valid staff email address.')
        for date_field in (('date_of_birth','admission_date') if entity=='Student' else ('date_of_birth','employment_date')):
            value=data.get(date_field)
            if value and not _valid_iso_date(value):
                errors.append(f'Line {line}: {date_field.replace("_"," ").title()} must use YYYY-MM-DD format.')
        if entity=='Student' and data.get('class_arm_id'):
            arm=conn.execute("SELECT data FROM records WHERE entity='ClassArm' AND id=?",(data['class_arm_id'],)).fetchone()
            if not arm:
                errors.append(f'Line {line}: class_arm_id does not match an existing class arm.')
            else:
                details=json.loads(arm['data'])
                data['class_arm_name']=str(details.get('display_name') or details.get('name') or '')
                data['level']=str(details.get('level') or data.get('level') or '')
                data['track']=str(details.get('track') or data.get('track') or '')
        validation_error=validate_entity(entity,data)
        if validation_error:
            errors.append(f'Line {line}: {validation_error}')
    return errors


def _parse_school_import_csv(conn, entity, csv_text):
    if entity not in CSV_IMPORT_FIELDS:
        return [],['Choose Student or StaffProfile for CSV import.']
    if not isinstance(csv_text,str) or not csv_text.strip():
        return [],['Choose a non-empty CSV file.']
    if len(csv_text.encode('utf-8'))>1_000_000:
        return [],['CSV files must be no larger than 1 MB.']
    try:
        reader=csv.DictReader(io.StringIO(csv_text.lstrip('\ufeff')),strict=True)
        headers=[str(header or '').strip() for header in (reader.fieldnames or [])]
    except csv.Error:
        return [],['The CSV header could not be read.']
    if not headers or any(not header for header in headers):
        return [],['The CSV must include a header row with field names.']
    if len(set(headers))!=len(headers):
        return [],['CSV column names must be unique.']
    unknown=set(headers)-CSV_IMPORT_FIELDS[entity]
    if unknown:
        return [],[f'Unsupported CSV columns: {", ".join(sorted(unknown))}.']
    required_headers={'full_name'}|({'level'} if entity=='Student' else set())
    if not required_headers.issubset(headers):
        return [],[f"Include required columns: {', '.join(sorted(required_headers))}."]
    parsed=[]
    try:
        for source in reader:
            if len(parsed)>=500:
                return [],['Import at most 500 records per CSV file.']
            parsed.append((reader.line_num,source))
    except csv.Error:
        return [],['The CSV contains malformed quoted fields.']
    rows=[]
    errors=[]
    for line,source in parsed:
        if len(rows)>=500:
            return [],['Import at most 500 records per CSV file.']
        if None in source:
            errors.append(f'Line {line}: row has more columns than the header.')
            continue
        raw={str(key).strip():str(value or '').strip() for key,value in source.items() if key is not None}
        if not any(raw.values()):
            continue
        data={key:value for key,value in raw.items() if value}
        if entity=='Student':
            data.setdefault('status','Active')
            if data.get('gender') and data['gender'].casefold() in ('m','male'):
                data['gender']='Male'
            elif data.get('gender') and data['gender'].casefold() in ('f','female'):
                data['gender']='Female'
            if data.get('boarding_status') and data['boarding_status'].casefold() in ('day','day student','day_student'):
                data['boarding_status']='day'
            elif data.get('boarding_status') and data['boarding_status'].casefold() in ('boarder','boarding'):
                data['boarding_status']='boarder'
        else:
            data.setdefault('role','teacher')
            data['role']=data['role'].casefold()
            active=str(data.get('active','true')).casefold()
            if active in ('true','yes','1','active'):
                data['active']=True
            elif active in ('false','no','0','inactive'):
                data['active']=False
            else:
                errors.append(f'Line {line}: active must be true/false, yes/no or 1/0.')
            if data.get('email'):
                data['email']=data['email'].casefold()
            if data.get('gender') and data['gender'].casefold() in ('m','male'):
                data['gender']='Male'
            elif data.get('gender') and data['gender'].casefold() in ('f','female'):
                data['gender']='Female'
        rows.append({'line':line,'data':data})
    if not rows:
        errors.append('The CSV has no data rows.')
    errors.extend(_validate_school_import_rows(conn,entity,rows))
    return rows,errors


@app.post('/api/admin/imports/preview')
@admin_required
def school_import_preview():
    user=current_user()
    if request.content_length and request.content_length>2_100_000:
        return jsonify(error='CSV import requests must be no larger than 2.1 MB.'),413
    body=request.get_json(silent=True)
    if not isinstance(body,dict):
        return jsonify(error='Provide the import data as a JSON object.'),400
    entity=str(body.get('entity') or '')
    if not can_write(user,entity,'create',{}):
        return jsonify(error='You do not have permission to import this type of record.'),403
    with db() as c:
        c.execute('DELETE FROM school_import_previews WHERE expires_at<?',(now(),))
        rows,errors=_parse_school_import_csv(c,entity,body.get('csv'))
        if errors:
            return jsonify(errors=errors,valid_count=0,rows=[]),400
        preview_id=secrets.token_urlsafe(32)
        expires=(datetime.now(timezone.utc)+timedelta(minutes=15)).isoformat()
        payload=json.dumps(rows)
        encrypted=_school_import_cipher().encrypt(payload.encode()).decode()
        c.execute(
            'INSERT INTO school_import_previews(id,user_id,entity,encrypted_payload,expires_at,created_at) VALUES(?,?,?,?,?,?)',
            (preview_id,user['id'],entity,encrypted,expires,now()),
        )
    return jsonify(preview_id=preview_id,entity=entity,valid_count=len(rows),errors=[],rows=rows[:20],expires_at=expires),201


@app.post('/api/admin/imports/commit')
@admin_required
def school_import_commit():
    user=current_user()
    body=request.get_json(silent=True)
    if not isinstance(body,dict):
        return jsonify(error='Provide the import preview as a JSON object.'),400
    preview_id=str(body.get('preview_id') or '')
    if not preview_id:
        return jsonify(error='Import preview is missing or expired. Preview the CSV again.'),400
    with db() as c:
        row=c.execute(
            'SELECT entity,encrypted_payload,expires_at FROM school_import_previews WHERE id=? AND user_id=?',
            (preview_id,user['id']),
        ).fetchone()
        if not row or row['expires_at']<now():
            c.execute('DELETE FROM school_import_previews WHERE id=?',(preview_id,))
            return jsonify(error='Import preview is missing or expired. Preview the CSV again.'),410
        entity=row['entity']
        if not can_write(user,entity,'create',{}):
            return jsonify(error='You do not have permission to import this type of record.'),403
        try:
            rows=json.loads(_school_import_cipher().decrypt(row['encrypted_payload'].encode()).decode())
        except (InvalidToken,UnicodeDecodeError,json.JSONDecodeError):
            app.logger.exception('Unable to decrypt a pending school CSV import.')
            return jsonify(error='The saved import preview cannot be read. Preview the CSV again.'),500
        errors=_validate_school_import_rows(c,entity,rows)
        if errors:
            c.execute('DELETE FROM school_import_previews WHERE id=?',(preview_id,))
            return jsonify(error='The records changed after preview. Review the CSV and preview it again.',errors=errors),409
        stamp=now()
        for item in rows:
            data=dict(item['data'])
            if entity=='Student':
                if not str(data.get('admission_no') or '').strip():
                    data['admission_no']=_next_admission_number(c,data.get('admission_date'))
                if not _ensure_unique_admission_number(c,data.get('admission_no')):
                    c.rollback()
                    return jsonify(error=f"Registration number {data.get('admission_no')} is already in use. Preview the CSV again."),409
                boarding_error=_boarding_allocation_error(c,data)
                if boarding_error:
                    c.rollback()
                    return jsonify(error=f"Line {item['line']}: {boarding_error}"),400
            validation_error=validate_entity(entity,data)
            if validation_error:
                c.rollback()
                return jsonify(error=f"Line {item['line']}: {validation_error}"),400
            c.execute(
                'INSERT INTO records(id,entity,data,created_date,updated_date) VALUES(?,?,?,?,?)',
                (str(uuid.uuid4()),entity,json.dumps(data),stamp,stamp),
            )
        c.execute('DELETE FROM school_import_previews WHERE id=?',(preview_id,))
        _write_audit(c,user,'school_csv_imported',entity,None,{'count':len(rows)})
    return jsonify(imported=len(rows),entity=entity)


@app.get('/api/admin/exports/<entity>')
@admin_required
def school_csv_export(entity):
    if entity not in CSV_IMPORT_FIELDS:
        return jsonify(error='Choose Student or StaffProfile for CSV export.'),400
    user=current_user()
    if not can_read(user,entity,{}):
        return jsonify(error='You do not have permission to export this type of record.'),403
    fields=sorted(CSV_IMPORT_FIELDS[entity])
    with db() as c:
        rows=c.execute('SELECT data FROM records WHERE entity=? ORDER BY created_date',(entity,)).fetchall()
    output=io.StringIO(newline='')
    writer=csv.DictWriter(output,fieldnames=fields,extrasaction='ignore')
    writer.writeheader()
    for row in rows:
        try:
            data=json.loads(row['data'])
        except json.JSONDecodeError:
            continue
        safe={}
        for field in fields:
            value=data.get(field,'')
            if isinstance(value,bool):
                value='true' if value else 'false'
            elif value is None:
                value=''
            else:
                value=str(value)
            if value.lstrip().startswith(('=','+','-','@','\t','\r')):
                value="'"+value
            safe[field]=value
        writer.writerow(safe)
    content='\ufeff'+output.getvalue()
    filename='students.csv' if entity=='Student' else 'staff.csv'
    return send_file(io.BytesIO(content.encode('utf-8')),mimetype='text/csv; charset=utf-8',as_attachment=True,download_name=filename)


def result_score_error(conn, data):
    settings_row=conn.execute("SELECT data FROM records WHERE entity='SchoolSettings' ORDER BY updated_date DESC LIMIT 1").fetchone()
    settings=json.loads(settings_row['data']) if settings_row else {}
    weights={'ca':'ca_weight','assignment_score':'assignment_weight','test':'test_weight','exam':'exam_weight'}
    defaults={'ca_weight':40,'assignment_weight':10,'test_weight':10,'exam_weight':40}
    for field,setting in weights.items():
        value=data.get(field,0)
        if isinstance(value,bool): continue
        try: score=float(value or 0); maximum=float(settings.get(setting,defaults[setting]))
        except (TypeError,ValueError): continue
        if score < 0: return f'{field.replace("_score", "").replace("_", " ").capitalize()} score cannot be negative.'
        if score > maximum: return f'{field.replace("_score", "").replace("_", " ").capitalize()} cannot exceed its configured weight of {maximum:g}.'
    return None


def result_admin_change_error(conn, role, record_id, patch):
    if role not in ('admin','principal'): return None
    allowed={'status','position','class_size','form_comment','principal_comment'}
    if set(patch)-allowed:
        return 'Administrators may preview approved scores and add comments, but cannot change submitted score data.'
    if patch.get('status')=='approved':
        review=conn.execute('SELECT status FROM result_reviews WHERE result_record_id=? ORDER BY created_at DESC LIMIT 1',(record_id,)).fetchone()
        if not review or review['status']!='approved':
            return 'A result must be approved by its Form Teacher before Admin or Principal review.'
    return None


def class_arm_exists(conn, data, exclude_id=None):
    normalize = lambda value: re.sub(r'\s+', '', str(value or '')).casefold()
    track = str(data.get('track') or '').strip().casefold()
    if track == 'arts': track = 'art'
    rows = conn.execute("SELECT id,data FROM records WHERE entity='ClassArm'").fetchall()
    for row in rows:
        if row['id'] == exclude_id: continue
        existing = json.loads(row['data'])
        existing_track = str(existing.get('track') or '').strip().casefold()
        if existing_track == 'arts': existing_track = 'art'
        if (normalize(existing.get('level')) == normalize(data.get('level'))
                and normalize(existing.get('arm')) == normalize(data.get('arm'))
                and existing_track == track):
            return True
    return False


def attendance_record_exists(conn, data, exclude_id=None):
    rows=conn.execute("SELECT id,data FROM records WHERE entity='Attendance'").fetchall()
    for row in rows:
        if row['id'] == exclude_id: continue
        existing=json.loads(row['data'])
        if (str(existing.get('student_id') or '') == str(data.get('student_id') or '')
                and str(existing.get('date') or '') == str(data.get('date') or '')):
            return True
    return False


def attendance_correction_error(existing, patch):
    if set(patch) != {'status'}:
        return 'Attendance corrections may only change the status.'
    if existing.get('status') != 'absent' or patch.get('status') not in ('late','excused'):
        return 'Only a student marked absent may be changed to late or excused.'
    return None

def sync_school_settings_period(conn, data, user):
    """Keep the existing School Settings academic-period controls authoritative while retaining historical periods."""
    session_name=str(data.get('session') or '').strip()
    term_name=str(data.get('term') or '').strip()
    if not session_name or not term_name: return
    stamp=now()
    session_row=conn.execute('SELECT id FROM academic_sessions WHERE name=?',(session_name,)).fetchone()
    if session_row:
        session_id=session_row['id']
        conn.execute('UPDATE academic_sessions SET starts_on=?,ends_on=? WHERE id=?',(data.get('session_start_date') or None,data.get('session_end_date') or None,session_id))
    else:
        session_id=str(uuid.uuid4())
        conn.execute('INSERT INTO academic_sessions(id,name,starts_on,ends_on,created_by,created_at) VALUES(?,?,?,?,?,?)',(session_id,session_name,data.get('session_start_date') or None,data.get('session_end_date') or None,user['id'],stamp))
    term_row=conn.execute('SELECT id,status FROM academic_terms WHERE session_id=? AND name=?',(session_id,term_name)).fetchone()
    if term_row and term_row['status']=='finished':
        return
    def date_list(value):
        if isinstance(value,list): return [str(x).strip() for x in value if str(x).strip()]
        return [part.strip() for part in re.split(r'[,;\n]+',str(value or '')) if part.strip()]
    breaks_json=json.dumps(date_list(data.get('midterm_breaks')))
    holidays_json=json.dumps(date_list(data.get('holidays')))
    term_values=(data.get('term_start_date') or None,data.get('term_end_date') or None,data.get('term_resumption_date') or None,data.get('exam_start_date') or None,data.get('exam_end_date') or None,data.get('term_closing_date') or None,breaks_json,holidays_json)
    if term_row:
        term_id=term_row['id']
        conn.execute('UPDATE academic_terms SET starts_on=?,ends_on=?,resumption_on=?,exam_starts_on=?,exam_ends_on=?,closing_on=?,breaks_json=?,holidays_json=? WHERE id=?',(*term_values,term_id))
    else:
        term_id=str(uuid.uuid4())
        conn.execute('INSERT INTO academic_terms(id,session_id,name,starts_on,ends_on,resumption_on,exam_starts_on,exam_ends_on,closing_on,breaks_json,holidays_json,created_by,created_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)',(term_id,session_id,term_name,*term_values,user['id'],stamp))
    conn.execute('UPDATE academic_terms SET is_active=0 WHERE is_active=1')
    conn.execute("UPDATE academic_terms SET is_active=1,status=CASE WHEN status='planned' THEN 'open' ELSE status END WHERE id=?",(term_id,))


def record_out(row):
    d = json.loads(row['data'])
    if row['entity'] == 'SchoolSettings' and isinstance(d, dict):
        for key in LEGACY_EMAIL_FIELDS:
            d.pop(key, None)
    d.update(id=row['id'], created_date=row['created_date'], updated_date=row['updated_date'])
    return d

@app.get('/api/app/settings')
def public_settings(): return jsonify({'id':'standalone-school','public_settings':{}})


DEFAULT_PUBLIC_SITE = {
    'headline': 'A place to learn, grow and lead',
    'tagline': 'Building confident learners and responsible citizens.',
    'about': 'Welcome to our school. We provide a supportive environment where every learner can develop knowledge, character and practical skills.',
    'admissions_open': False,
    'admission_date': '',
    'admission_time': '',
    'admission_venue': '',
    'admission_message': 'Applications are open. Apply online and print your entrance examination request.',
    'admission_instructions': 'Bring this printed request and a recent passport photograph to the school for your entrance examination.',
    'hero_image': '',
    'gallery': [],
}


def public_site_content(conn=None):
    owns_connection = conn is None
    c = conn or db()
    try:
        row = c.execute('SELECT content_json FROM public_site_settings WHERE id=1').fetchone()
        content = json.loads(row['content_json']) if row else {}
        settings_row = c.execute("SELECT data FROM records WHERE entity='SchoolSettings' ORDER BY updated_date DESC LIMIT 1").fetchone()
        settings = json.loads(settings_row['data']) if settings_row else {}
        return {
            **DEFAULT_PUBLIC_SITE,
            **{key: value for key, value in content.items() if key in DEFAULT_PUBLIC_SITE},
            'admissions_available': bool(
                content.get('admissions_open', DEFAULT_PUBLIC_SITE['admissions_open'])
                and content.get('admission_date')
                and content.get('admission_time')
                and content.get('admission_venue')
            ),
            'school_name': settings.get('school_name') or 'Our School',
            'school_initials': settings.get('school_initials') or '',
            'school_logo': settings.get('school_logo') or '',
            'motto': settings.get('motto') or '',
            'address': settings.get('address') or '',
            'phone': settings.get('phone') or '',
            'email': settings.get('email') or '',
        }
    finally:
        if owns_connection:
            c.close()


@app.get('/api/public/site')
def public_site_read():
    return jsonify(public_site_content())


@app.get('/api/public/admission-options')
def public_admission_options():
    with db() as c:
        arms = []
        for row in c.execute("SELECT id,data FROM records WHERE entity='ClassArm'").fetchall():
            arm = json.loads(row['data'])
            if arm.get('active') is False:
                continue
            arms.append({'id': row['id'], 'level': str(arm.get('level') or '').strip(), 'track': str(arm.get('track') or '').strip(), 'name': str(arm.get('display_name') or arm.get('name') or arm.get('level') or '')})
    return jsonify(arms)


@app.post('/api/admin/public-site')
@role_required('admin')
def public_site_update():
    body = request.get_json(silent=True) or {}
    content = {}
    for key, limit in (('headline', 140), ('tagline', 280), ('about', 5000), ('admission_message', 500), ('admission_instructions', 2000)):
        value = body.get(key, DEFAULT_PUBLIC_SITE[key])
        if not isinstance(value, str) or len(value) > limit:
            return jsonify(error=f'{key.replace("_", " ").capitalize()} must be text no longer than {limit} characters.'), 400
        content[key] = value.strip()
    if not isinstance(body.get('admissions_open', True), bool):
        return jsonify(error='Admissions open must be true or false.'), 400
    content['admissions_open'] = body.get('admissions_open', DEFAULT_PUBLIC_SITE['admissions_open'])
    admission_date = str(body.get('admission_date') or '').strip()
    admission_time = str(body.get('admission_time') or '').strip()
    admission_venue = str(body.get('admission_venue') or '').strip()
    if admission_date and (not _valid_iso_date(admission_date) or admission_date < datetime.now().date().isoformat()):
        return jsonify(error='Entrance examination date must be today or a future date.'), 400
    if admission_time and not re.fullmatch(r'(?:[01]\d|2[0-3]):[0-5]\d', admission_time):
        return jsonify(error='Enter a valid examination time.'), 400
    if len(admission_venue) > 200:
        return jsonify(error='Examination venue must be no longer than 200 characters.'), 400
    content['admission_date'] = admission_date
    content['admission_time'] = admission_time
    content['admission_venue'] = admission_venue
    if content['admissions_open'] and not (admission_date and admission_time and admission_venue):
        return jsonify(error='Set the entrance examination date, time and venue before opening admission applications.'), 400
    gallery = body.get('gallery', [])
    if not isinstance(gallery, list) or len(gallery) > 8 or any(not isinstance(item, str) or not item.startswith('/uploads/') for item in gallery):
        return jsonify(error='Gallery must contain no more than eight uploaded school images.'), 400
    hero = body.get('hero_image', '')
    if not isinstance(hero, str) or (hero and not hero.startswith('/uploads/')):
        return jsonify(error='Hero image must be an uploaded school image.'), 400
    content['hero_image'] = hero
    content['gallery'] = gallery
    with db() as c:
        c.execute('INSERT INTO public_site_settings(id,content_json,updated_at,updated_by) VALUES(1,?,?,?) ON CONFLICT(id) DO UPDATE SET content_json=excluded.content_json,updated_at=excluded.updated_at,updated_by=excluded.updated_by', (json.dumps(content), now(), current_user()['id']))
    audit(current_user(), 'public_school_site_updated', 'public_site_settings', '1')
    return jsonify(public_site_content())


@app.post('/api/admin/public-site/images')
@role_required('admin')
def public_site_image_upload():
    upload = request.files.get('file')
    if not upload:
        return jsonify(error='Choose an image to upload.'), 400
    filename = secure_filename(upload.filename or '')
    extension = Path(filename).suffix.lower()
    if extension not in ('.jpg', '.jpeg', '.png', '.webp'):
        return jsonify(error='School photos must be JPG, PNG or WebP images.'), 400
    if not upload_content_matches(upload,extension):
        return jsonify(error='The uploaded photo content does not match its file type.'),400
    stored = f'{uuid.uuid4().hex}{extension}'
    storage_error=persist_uploaded_file(upload,stored,mimetypes.guess_type(stored)[0])
    if storage_error: return storage_error
    return jsonify(file_uri=f'/uploads/{stored}'), 201


def _admission_class_match(value):
    return re.sub(r'\s+', '', str(value or '')).casefold()


def _admission_print_expires_on(exam_date):
    if not _valid_iso_date(exam_date):
        return None
    return (datetime.strptime(exam_date, '%Y-%m-%d').date() + timedelta(days=30)).isoformat()


@app.post('/api/admissions')
def admission_application_create():
    site = public_site_content()
    if not site.get('admissions_available'):
        return jsonify(error='Online admission applications are closed until Admin activates admissions and sets the examination date, time and venue.'), 403
    body = request.get_json(silent=True) or {}
    fields = ('student_name', 'date_of_birth', 'gender', 'requested_level', 'guardian_name', 'guardian_phone', 'guardian_email', 'address')
    if any(not str(body.get(field, '')).strip() for field in fields):
        return jsonify(error='Complete all required student and guardian details.'), 400
    if body.get('gender') not in ('Male', 'Female'):
        return jsonify(error='Choose a valid gender.'), 400
    if not _valid_iso_date(body.get('date_of_birth')) or body['date_of_birth'] > datetime.now().date().isoformat():
        return jsonify(error='Enter a valid date of birth that is not in the future.'), 400
    email = str(body['guardian_email']).strip().lower()
    if not re.fullmatch(r'[^@\s]+@[^@\s]+\.[^@\s]+', email):
        return jsonify(error='Enter a valid parent or guardian email address.'), 400
    if consume_request_rate_limit('public-admission',email,identity_limit=5,ip_limit=25,window_minutes=60):
        return jsonify(error='Too many applications were submitted. Wait before trying again.'),429
    if len(str(body['student_name']).strip()) > 160 or len(str(body['address']).strip()) > 500:
        return jsonify(error='Student name or home address is too long.'), 400
    application = {
        'student_name': str(body['student_name']).strip(),
        'date_of_birth': body['date_of_birth'],
        'gender': body['gender'],
        'requested_level': str(body['requested_level']).strip(),
        'requested_track': str(body.get('requested_track') or '').strip(),
        'guardian_name': str(body['guardian_name']).strip(),
        'guardian_phone': str(body['guardian_phone']).strip(),
        'guardian_email': email,
        'address': str(body['address']).strip(),
        'previous_school': str(body.get('previous_school') or '').strip()[:200],
        'previous_class': str(body.get('previous_class') or '').strip()[:100],
    }
    token = secrets.token_urlsafe(32)
    print_expires_on = _admission_print_expires_on(site.get('admission_date'))
    application_id = str(uuid.uuid4())
    reference = f"ADM-{datetime.now().year}-{application_id[:8].upper()}"
    stamp = now()
    with db() as c:
        available = c.execute("SELECT id,data FROM records WHERE entity='ClassArm'").fetchall()
        matching = []
        for row in available:
            arm = json.loads(row['data'])
            if arm.get('active') is False or _admission_class_match(arm.get('level')) != _admission_class_match(application['requested_level']):
                continue
            if application['requested_track'] and str(arm.get('track') or '').casefold() != application['requested_track'].casefold():
                continue
            matching.append(row)
        if not matching:
            return jsonify(error='There is no active class arm for the selected class and track. Contact the school office.'), 400
        c.execute('INSERT INTO admission_applications(id,reference,print_token_hash,application_json,status,exam_date,exam_time,exam_venue,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?,?)', (application_id, reference, sha256(token.encode()).hexdigest(), json.dumps(application), 'exam_scheduled', site['admission_date'], site['admission_time'], site['admission_venue'], stamp, stamp))
    audit({'id': 'public-applicant', 'role': 'public'}, 'admission_application_submitted', 'admission_application', application_id)
    notify_roles(('admin','principal'), 'admissions', 'New admission application', f'A new admission application ({reference}) has been submitted and needs review.')
    base = public_base_url()
    print_url = f'{base}/admissions/print?token={quote(token)}' if base else ''
    if base:
        sent, _email_error = send_notification_email(
            email,
            'admissions',
            f"{site['school_name']} entrance examination details",
            (
                f"Dear {application['guardian_name']},\n\n"
                f"The admission application for {application['student_name']} has been received.\n"
                f"Application reference: {reference}\n"
                f"Entrance examination: {site['admission_date']} at {site['admission_time']}\n"
                f"Print link expires on: {print_expires_on}\n"
                f"Venue: {site['admission_venue']}\n\n"
                f"Print the examination request and bring it to the school: {print_url}\n\n"
                "This is an application confirmation with the scheduled examination details. "
                "Please contact the school directly if you need to change the appointment."
            ),
        )
    else:
        sent = False
    return jsonify(
        reference=reference,
        print_token=token,
        print_expires_on=print_expires_on,
        email_sent=sent,
        email_error=None if sent else 'The school confirmation email could not be delivered. Print the letter and contact the guardian directly.',
    ), 201


@app.get('/api/admissions/slip')
def admission_print_slip():
    token = request.args.get('token', '')
    if not token:
        return jsonify(error='A valid application print link is required.'), 400
    with db() as c:
        row = c.execute('SELECT * FROM admission_applications WHERE print_token_hash=?', (sha256(token.encode()).hexdigest(),)).fetchone()
    if not row:
        return jsonify(error='Application print link is invalid.'), 404
    print_expires_on = _admission_print_expires_on(row['exam_date'])
    if not print_expires_on or datetime.now(timezone.utc).date() > datetime.strptime(print_expires_on, '%Y-%m-%d').date():
        return jsonify(error='This admission print link has expired. Contact the school office for a new copy.'), 410
    site = public_site_content()
    return jsonify(reference=row['reference'], application=json.loads(row['application_json']), status=row['status'], exam_date=row['exam_date'], exam_time=row['exam_time'], exam_venue=row['exam_venue'], print_expires_on=print_expires_on, admission_instructions=site.get('admission_instructions'), school_name=site.get('school_name'), school_logo=site.get('school_logo'), school_address=site.get('address'), school_phone=site.get('phone'), school_email=site.get('email'))


@app.get('/api/admissions')
@role_required('admin')
def admission_application_list():
    with db() as c:
        rows = c.execute('SELECT * FROM admission_applications ORDER BY created_at DESC').fetchall()
    return jsonify([{'id': row['id'], 'reference': row['reference'], 'application': json.loads(row['application_json']), 'status': row['status'], 'exam_date': row['exam_date'], 'exam_time': row['exam_time'], 'exam_venue': row['exam_venue'], 'admin_note': row['admin_note'], 'student_id': row['student_id'], 'created_at': row['created_at']} for row in rows])


@app.post('/api/admissions/<application_id>/decision')
@role_required('admin')
def admission_application_decision(application_id):
    body = request.get_json(silent=True) or {}
    action = str(body.get('action') or '')
    decision_result = None
    schedule_notice = None
    with db() as c:
        row = c.execute('SELECT * FROM admission_applications WHERE id=?', (application_id,)).fetchone()
        if not row:
            return jsonify(error='Admission application not found.'), 404
        if row['status'] in ('admitted', 'not_passed'):
            return jsonify(error='This application already has a final admission decision.'), 409
        if action in ('passed', 'not_passed') and row['status'] != 'exam_scheduled':
            return jsonify(error='Schedule the entrance examination before recording its result.'), 409
        application = json.loads(row['application_json'])
        if action == 'schedule_exam':
            exam_date = str(body.get('exam_date') or '')
            exam_time = str(body.get('exam_time') or '').strip()
            exam_venue = str(body.get('exam_venue') or '').strip()
            if not _valid_iso_date(exam_date) or exam_date < datetime.now().date().isoformat() or not re.fullmatch(r'(?:[01]\d|2[0-3]):[0-5]\d', exam_time) or not exam_venue or len(exam_venue) > 200:
                return jsonify(error='Enter a valid examination date, time and venue.'), 400
            c.execute("UPDATE admission_applications SET status='exam_scheduled',exam_date=?,exam_time=?,exam_venue=?,admin_note=?,reviewed_by=?,updated_at=? WHERE id=?", (exam_date, exam_time, exam_venue, str(body.get('admin_note') or '')[:1000], current_user()['id'], now(), application_id))
            schedule_notice = (str(application.get('guardian_email') or ''), str(application.get('guardian_name') or ''), str(application.get('student_name') or ''), row['reference'], exam_date, exam_time, exam_venue)
        elif action in ('passed', 'not_passed'):
            if action == 'not_passed':
                c.execute("UPDATE admission_applications SET status='not_passed',admin_note=?,reviewed_by=?,updated_at=? WHERE id=?", (str(body.get('admin_note') or '')[:1000], current_user()['id'], now(), application_id))
                student_id = None
                placed_arm = None
            else:
                arms = []
                for arm_row in c.execute("SELECT id,data FROM records WHERE entity='ClassArm'").fetchall():
                    arm = json.loads(arm_row['data'])
                    if arm.get('active') is False or _admission_class_match(arm.get('level')) != _admission_class_match(application['requested_level']):
                        continue
                    if application['requested_track'] and str(arm.get('track') or '').casefold() != application['requested_track'].casefold():
                        continue
                    count = 0
                    for student_row in c.execute("SELECT data FROM records WHERE entity='Student'").fetchall():
                        student = json.loads(student_row['data'])
                        if student.get('class_arm_id') == arm_row['id'] and str(student.get('status', 'Active')).casefold() == 'active':
                            count += 1
                    arms.append((count, str(arm.get('display_name') or arm.get('name') or ''), arm_row['id'], arm))
                if not arms:
                    return jsonify(error='No active class arm matches the requested class and track. Add one under Admin → Classes & Subjects before admitting this applicant.'), 409
                _, display_name, arm_id, arm = min(arms, key=lambda item: (item[0], item[1].casefold()))
                student_id = str(uuid.uuid4())
                admission_no = _next_admission_number(c, datetime.now().date().isoformat())
                student_data = {
                    'full_name': application['student_name'], 'gender': application['gender'],
                    'date_of_birth': application['date_of_birth'], 'admission_date': datetime.now().date().isoformat(),
                    'admission_no': admission_no, 'nationality': 'Nigerian', 'level': arm.get('level') or application['requested_level'],
                    'track': arm.get('track') or '', 'class_arm_id': arm_id, 'class_arm_name': display_name,
                    'status': 'Active', 'guardian_name': application['guardian_name'],
                    'guardian_phone': application['guardian_phone'], 'guardian_email': application['guardian_email'],
                    'user_email': '', 'address': application['address'], 'previous_school': application['previous_school'],
                    'admission_application_id': application_id,
                }
                validation_error = validate_entity('Student', student_data)
                if validation_error:
                    return jsonify(error='Could not create the student record: ' + validation_error), 400
                stamp = now()
                c.execute('INSERT INTO records(id,entity,data,created_date,updated_date) VALUES(?,?,?,?,?)', (student_id, 'Student', json.dumps(student_data), stamp, stamp))
                c.execute("UPDATE admission_applications SET status='admitted',student_id=?,admin_note=?,reviewed_by=?,updated_at=? WHERE id=?", (student_id, str(body.get('admin_note') or '')[:1000], current_user()['id'], stamp, application_id))
                placed_arm = {'id': arm_id, 'name': display_name, 'level': student_data['level'], 'track': student_data['track']}
            decision_result = {'ok': True, 'status': 'admitted' if action == 'passed' else 'not_passed', 'student_id': student_id, 'class_arm': placed_arm}
        else:
            return jsonify(error='Choose schedule_exam, passed or not_passed.'), 400
    if decision_result:
        audit(current_user(), 'admission_application_' + action, 'admission_application', application_id, {'student_id': decision_result['student_id']})
        return jsonify(**decision_result)
    if schedule_notice:
        guardian_email, guardian_name, student_name, reference, exam_date, exam_time, exam_venue = schedule_notice
        base = public_base_url()
        sent, _email_error = send_notification_email(
            guardian_email,
            'admissions',
            'Updated entrance examination schedule',
            (
                f"Dear {guardian_name},\n\n"
                f"The entrance examination schedule for {student_name} has been set or updated.\n"
                f"Application reference: {reference}\n"
                f"Date: {exam_date}\nTime: {exam_time}\nVenue: {exam_venue}\n\n"
                f"Return to the school homepage for information: {base}/"
            ),
        ) if guardian_email and base else (False, None)
        audit(current_user(), 'admission_exam_scheduled', 'admission_application', application_id, {'email_sent': sent})
        return jsonify(ok=True, status='exam_scheduled', email_sent=sent, email_error=None if sent else 'The schedule email could not be delivered. Contact the guardian directly.')
    audit(current_user(), 'admission_exam_scheduled', 'admission_application', application_id)
    return jsonify(ok=True, status='exam_scheduled')


def passkey_relying_party():
    configured_origin = (
        os.environ.get('PUBLIC_BASE_URL', '').strip()
        or os.environ.get('RENDER_EXTERNAL_URL', '').strip()
        or request.host_url.rstrip('/')
    )
    configured = urlsplit(configured_origin)
    if not configured.hostname or configured.scheme not in ('http', 'https'):
        raise ValueError('Passkeys need a valid public application origin.')
    allowed_origins = {
        item.strip().rstrip('/')
        for item in os.environ.get('CORS_ALLOWED_ORIGINS', '').split(',')
        if item.strip()
    }
    request_origin = request.headers.get('Origin', '').rstrip('/')
    expected_origin = f'{configured.scheme}://{configured.netloc}'
    if request_origin:
        requested = urlsplit(request_origin)
        local_development_origin = (
            os.environ.get('APP_ENV', 'development').lower() != 'production'
            and requested.scheme == 'http'
            and requested.hostname in ('localhost', '127.0.0.1', '::1')
            and configured.hostname in ('localhost', '127.0.0.1', '::1')
        )
        if request_origin != expected_origin and request_origin not in allowed_origins and not local_development_origin:
            raise ValueError('This browser origin is not configured for passkeys.')
        expected_origin = request_origin
    expected = urlsplit(expected_origin)
    if expected.scheme != 'https' and expected.hostname not in ('localhost', '127.0.0.1', '::1'):
        raise ValueError('Passkeys require HTTPS outside localhost.')
    return expected.hostname, expected_origin


def _b64url_encode(value):
    return base64.urlsafe_b64encode(value).decode('ascii').rstrip('=')


def _b64url_decode(value):
    if not isinstance(value, str) or not re.fullmatch(r'[A-Za-z0-9_-]+', value):
        raise ValueError('Invalid base64url value.')
    return base64.urlsafe_b64decode(value + '=' * (-len(value) % 4))


def create_passkey_challenge(purpose, user_id, challenge):
    challenge_id = secrets.token_urlsafe(32)
    with db() as c:
        c.execute('DELETE FROM auth_passkey_challenges WHERE expires_at<?', (now(),))
        c.execute(
            'INSERT INTO auth_passkey_challenges(id_hash,challenge,user_id,purpose,expires_at,created_at) VALUES(?,?,?,?,?,?)',
            (
                sha256(challenge_id.encode()).hexdigest(),
                _b64url_encode(challenge),
                user_id,
                purpose,
                (datetime.now(timezone.utc) + timedelta(minutes=5)).isoformat(),
                now(),
            ),
        )
    return challenge_id


def consume_passkey_challenge(challenge_id, purpose, user_id=None):
    if not isinstance(challenge_id, str) or len(challenge_id) > 256:
        return None
    params = [sha256(challenge_id.encode()).hexdigest(), purpose]
    query = 'DELETE FROM auth_passkey_challenges WHERE id_hash=? AND purpose=?'
    if user_id is not None:
        query += ' AND user_id=?'
        params.append(user_id)
    query += ' RETURNING challenge,user_id,expires_at'
    with db() as c:
        row = c.execute(query, tuple(params)).fetchone()
    if not row or row['expires_at'] < now():
        return None
    return row


def start_privileged_login_mfa(user_row):
    challenge_id = secrets.token_urlsafe(32)
    code = f'{secrets.randbelow(900000) + 100000}'
    expires = (datetime.now(timezone.utc) + timedelta(minutes=10)).isoformat()
    with db() as c:
        c.execute('DELETE FROM login_mfa_challenges WHERE user_id=?', (user_row['id'],))
        c.execute(
            'INSERT INTO login_mfa_challenges(challenge_hash,user_id,code_hash,expires_at,created_at) VALUES(?,?,?,?,?)',
            (sha256(challenge_id.encode()).hexdigest(), user_row['id'], generate_password_hash(code), expires, now()),
        )
    school_name = 'Your School'
    sent, error = send_mail(
        user_row['email'],
        f'{school_name} privileged sign-in code',
        f'Use this one-time code to finish signing in to {school_name}:\n\n{code}\n\n'
        'This code expires in 10 minutes. Do not share it with anyone.',
    )
    local_code = not sent and os.environ.get('APP_ENV', 'development').lower() != 'production'
    if not sent and not local_code:
        with db() as c:
            c.execute('DELETE FROM login_mfa_challenges WHERE challenge_hash=?', (sha256(challenge_id.encode()).hexdigest(),))
        app.logger.warning('Privileged sign-in code was not delivered for user %s: %s', user_row['id'], error or 'Email delivery failed.')
        return jsonify(error='The sign-in security code could not be sent. Contact the school administrator.'), 503
    audit({'id': user_row['id'], 'role': user_row['role'], 'email': user_row['email']},
          'privileged_login_code_sent', 'auth_user', user_row['id'], {'email_sent': sent})
    return jsonify(
        mfa_required=True,
        challenge_id=challenge_id,
        email_hint=_masked_email(user_row['email']),
        local_mfa_code=code if local_code else None,
    )


@app.post('/api/auth/login')
def auth_login():
    body=request.get_json(silent=True) or {}; email=str(body.get('email','')).strip().lower(); password=str(body.get('password','')); ip=request.remote_addr or 'unknown'
    if consume_request_rate_limit('auth-login', email, identity_limit=10, ip_limit=50, window_minutes=15):
        return jsonify(error='Too many sign-in requests. Wait before trying again.'),429
    with db() as c:
        cutoff=(datetime.now(timezone.utc)-timedelta(minutes=15)).isoformat()
        c.execute('DELETE FROM login_attempts WHERE attempted_at < ?',((datetime.now(timezone.utc)-timedelta(days=7)).isoformat(),))
        c.execute('DELETE FROM login_mfa_challenges WHERE expires_at<?', (now(),))
        attempts=c.execute('SELECT COUNT(*) AS n FROM login_attempts WHERE lower(email)=? AND ip_address=? AND success=0 AND attempted_at>=?',(email,ip,cutoff)).fetchone()['n']
        if attempts >= 10: return jsonify(error='Too many unsuccessful sign-in attempts. Wait 15 minutes before trying again.'),429
        row=c.execute('SELECT * FROM auth_users WHERE lower(email)=?',(email,)).fetchone()
        valid=bool(row and check_password_hash(row['password_hash'],password))
        c.execute('INSERT INTO login_attempts(email,ip_address,attempted_at,success) VALUES(?,?,?,?)',(email,ip,now(),1 if valid else 0))
    if not valid: return jsonify(error='Invalid email or password.'),401
    if not row['email_verified']: return jsonify(error='Verify your email address before signing in.'),403
    if row['account_status'] != 'active': return jsonify(error='Your account is not active. Contact the school administrator.'),403
    if str(row['role']).lower() in PRIVILEGED_MFA_ROLES:
        return start_privileged_login_mfa(row)
    session.clear(); session['user_id']=row['id']; session['session_version']=row['session_version']; session.permanent=True
    return jsonify({'user':current_user()})


@app.get('/api/auth/passkeys')
@login_required
def auth_passkeys():
    user = current_user()
    with db() as c:
        rows = c.execute(
            'SELECT credential_id,created_at,last_used_at FROM auth_passkeys WHERE user_id=? ORDER BY created_at',
            (user['id'],),
        ).fetchall()
    return jsonify(items=[dict(row) for row in rows])


@app.post('/api/auth/passkeys/registration/options')
@login_required
def auth_passkey_registration_options():
    user = current_user()
    try:
        rp_id, _origin = passkey_relying_party()
    except ValueError as error:
        return jsonify(error=str(error)), 400
    with db() as c:
        rows = c.execute('SELECT credential_id FROM auth_passkeys WHERE user_id=?', (user['id'],)).fetchall()
    excluded = [PublicKeyCredentialDescriptor(id=_b64url_decode(row['credential_id'])) for row in rows]
    options = generate_registration_options(
        rp_id=rp_id,
        rp_name='School Management Portal',
        user_id=user['id'].encode('utf-8'),
        user_name=user['email'],
        user_display_name=user.get('full_name') or user['email'],
        authenticator_selection=AuthenticatorSelectionCriteria(
            resident_key=ResidentKeyRequirement.REQUIRED,
            require_resident_key=True,
            user_verification=UserVerificationRequirement.REQUIRED,
        ),
        exclude_credentials=excluded,
    )
    challenge_id = create_passkey_challenge('registration', user['id'], options.challenge)
    return jsonify(options=json.loads(options_to_json(options)), challenge_id=challenge_id)


@app.post('/api/auth/passkeys/registration/verify')
@login_required
def auth_passkey_registration_verify():
    user = current_user()
    body = request.get_json(silent=True) or {}
    credential = body.get('credential')
    if not isinstance(credential, dict) or not isinstance(credential.get('response'), dict):
        return jsonify(error='Passkey registration data is incomplete.'), 400
    challenge = consume_passkey_challenge(body.get('challenge_id'), 'registration', user['id'])
    if not challenge:
        return jsonify(error='The passkey setup has expired. Start again.'), 400
    try:
        rp_id, origin = passkey_relying_party()
        verified = verify_registration_response(
            credential=credential,
            expected_challenge=_b64url_decode(challenge['challenge']),
            expected_rp_id=rp_id,
            expected_origin=origin,
            require_user_verification=True,
        )
    except (WebAuthnException, ValueError) as error:
        app.logger.info('Passkey registration verification failed for user %s: %s', user['id'], type(error).__name__)
        return jsonify(error='The device could not verify this passkey. Start setup again.'), 400
    credential_id = _b64url_encode(verified.credential_id)
    response_data = credential.get('response') or {}
    transports = response_data.get('transports') if isinstance(response_data.get('transports'), list) else []
    transports = [value for value in transports if value in ('ble', 'hybrid', 'internal', 'nfc', 'usb')]
    try:
        with db() as c:
            c.execute(
                'INSERT INTO auth_passkeys(credential_id,user_id,credential_public_key,sign_count,transports_json,created_at) VALUES(?,?,?,?,?,?)',
                (
                    credential_id,
                    user['id'],
                    _b64url_encode(verified.credential_public_key),
                    verified.sign_count,
                    json.dumps(transports),
                    now(),
                ),
            )
    except integrity_errors():
        return jsonify(error='This passkey is already registered to an account.'), 409
    audit(user, 'passkey_registered', 'auth_user', user['id'])
    return jsonify(ok=True, credential_id=credential_id)


@app.delete('/api/auth/passkeys/<credential_id>')
@login_required
def auth_passkey_delete(credential_id):
    user = current_user()
    with db() as c:
        deleted = c.execute(
            'DELETE FROM auth_passkeys WHERE credential_id=? AND user_id=?',
            (credential_id, user['id']),
        )
    if not deleted.rowcount:
        return jsonify(error='Passkey not found.'), 404
    audit(user, 'passkey_removed', 'auth_user', user['id'])
    return jsonify(ok=True)


@app.post('/api/auth/passkeys/authentication/options')
def auth_passkey_authentication_options():
    if consume_request_rate_limit('auth-passkey-options', identity_limit=10, ip_limit=30, window_minutes=15):
        return jsonify(error='Too many passkey sign-in attempts. Wait before trying again.'), 429
    try:
        rp_id, _origin = passkey_relying_party()
    except ValueError as error:
        return jsonify(error=str(error)), 400
    options = generate_authentication_options(
        rp_id=rp_id,
        user_verification=UserVerificationRequirement.REQUIRED,
    )
    challenge_id = create_passkey_challenge('authentication', None, options.challenge)
    return jsonify(options=json.loads(options_to_json(options)), challenge_id=challenge_id)


@app.post('/api/auth/passkeys/authentication/verify')
def auth_passkey_authentication_verify():
    if consume_request_rate_limit('auth-passkey-verify', identity_limit=10, ip_limit=30, window_minutes=15):
        return jsonify(error='Too many passkey sign-in attempts. Wait before trying again.'), 429
    body = request.get_json(silent=True) or {}
    credential = body.get('credential')
    if not isinstance(credential, dict) or not isinstance(credential.get('response'), dict):
        return jsonify(error='Passkey sign-in data is incomplete.'), 400
    challenge = consume_passkey_challenge(body.get('challenge_id'), 'authentication')
    if not challenge:
        return jsonify(error='The passkey sign-in has expired. Try again.'), 400
    try:
        credential_id = _b64url_encode(_b64url_decode(credential.get('rawId') or credential.get('id')))
    except ValueError:
        return jsonify(error='The passkey sign-in could not be verified.'), 401
    with db() as c:
        passkey = c.execute(
            'SELECT credential_id,user_id,credential_public_key,sign_count FROM auth_passkeys WHERE credential_id=?',
            (credential_id,),
        ).fetchone()
        user_row = c.execute(
            "SELECT id,email,role,account_status,email_verified,session_version FROM auth_users WHERE id=?",
            (passkey['user_id'],),
        ).fetchone() if passkey else None
    if not passkey or not user_row or user_row['account_status'] != 'active' or not user_row['email_verified']:
        return jsonify(error='The passkey sign-in could not be verified.'), 401
    user_handle = credential['response'].get('userHandle')
    if user_handle:
        try:
            if _b64url_decode(user_handle) != user_row['id'].encode('utf-8'):
                return jsonify(error='The passkey sign-in could not be verified.'), 401
        except ValueError:
            return jsonify(error='The passkey sign-in could not be verified.'), 401
    try:
        rp_id, origin = passkey_relying_party()
        verified = verify_authentication_response(
            credential=credential,
            expected_challenge=_b64url_decode(challenge['challenge']),
            expected_rp_id=rp_id,
            expected_origin=origin,
            credential_public_key=_b64url_decode(passkey['credential_public_key']),
            credential_current_sign_count=int(passkey['sign_count']),
            require_user_verification=True,
        )
    except (WebAuthnException, ValueError) as error:
        app.logger.info('Passkey sign-in verification failed: %s', type(error).__name__)
        return jsonify(error='The passkey sign-in could not be verified.'), 401
    with db() as c:
        c.execute(
            'UPDATE auth_passkeys SET sign_count=?,last_used_at=? WHERE credential_id=? AND user_id=?',
            (verified.new_sign_count, now(), credential_id, user_row['id']),
        )
    if str(user_row['role']).lower() in PRIVILEGED_MFA_ROLES:
        return start_privileged_login_mfa(user_row)
    session.clear()
    session['user_id'] = user_row['id']
    session['session_version'] = user_row['session_version']
    session.permanent = True
    user = current_user()
    audit(user, 'passkey_login_completed', 'auth_user', user_row['id'])
    return jsonify({'user': user})


@app.post('/api/auth/mfa/verify')
def auth_mfa_verify():
    body=request.get_json(silent=True) or {}
    challenge_id=str(body.get('challenge_id') or '').strip()
    code=str(body.get('code') or '').strip()
    if not challenge_id or not re.fullmatch(r'\d{6}',code):
        return jsonify(error='Enter the six-digit sign-in code.'),400
    if consume_request_rate_limit('auth-mfa-verify',challenge_id,identity_limit=5,ip_limit=30,window_minutes=15):
        return jsonify(error='Too many verification attempts. Request a new sign-in code.'),429
    challenge_hash=sha256(challenge_id.encode()).hexdigest()
    with db() as c:
        row=c.execute(
            'SELECT m.challenge_hash,m.user_id,m.code_hash,m.expires_at,m.attempts,'
            'u.role,u.account_status,u.email_verified,u.session_version,u.email '
            'FROM login_mfa_challenges m JOIN auth_users u ON u.id=m.user_id WHERE m.challenge_hash=?',
            (challenge_hash,),
        ).fetchone()
        if not row or row['expires_at']<now() or row['account_status']!='active' or not row['email_verified'] or str(row['role']).lower() not in PRIVILEGED_MFA_ROLES:
            c.execute('DELETE FROM login_mfa_challenges WHERE challenge_hash=?',(challenge_hash,))
            return jsonify(error='The sign-in code is invalid or expired. Sign in again to request a new code.'),400
        if row['attempts']>=5:
            c.execute('DELETE FROM login_mfa_challenges WHERE challenge_hash=?',(challenge_hash,))
            return jsonify(error='Too many incorrect codes. Sign in again to request a new code.'),429
        if not check_password_hash(row['code_hash'],code):
            c.execute('UPDATE login_mfa_challenges SET attempts=attempts+1 WHERE challenge_hash=?',(challenge_hash,))
            return jsonify(error='The sign-in code is invalid or expired.'),400
        deleted=c.execute('DELETE FROM login_mfa_challenges WHERE challenge_hash=? AND attempts<5 AND expires_at>=?',(challenge_hash,now()))
        if not deleted.rowcount:
            return jsonify(error='The sign-in code is invalid or expired. Sign in again to request a new code.'),400
        user_id=row['user_id']; session_version=row['session_version']
    session.clear()
    session['user_id']=user_id
    session['session_version']=session_version
    session.permanent=True
    user=current_user()
    audit(user,'privileged_login_completed','auth_user',user_id)
    return jsonify({'user':user})


@app.post('/api/auth/mfa/resend')
def auth_mfa_resend():
    body=request.get_json(silent=True) or {}
    challenge_id=str(body.get('challenge_id') or '').strip()
    if not challenge_id:
        return jsonify(error='Sign in again to request a new code.'),400
    if consume_request_rate_limit('auth-mfa-resend',challenge_id,identity_limit=3,ip_limit=20,window_minutes=60):
        return jsonify(error='Too many code requests. Wait before trying again.'),429
    challenge_hash=sha256(challenge_id.encode()).hexdigest()
    with db() as c:
        row=c.execute(
            'SELECT m.expires_at,u.email,u.full_name,u.account_status,u.role '
            'FROM login_mfa_challenges m JOIN auth_users u ON u.id=m.user_id WHERE m.challenge_hash=?',
            (challenge_hash,),
        ).fetchone()
    if not row or row['expires_at']<now() or row['account_status']!='active' or str(row['role']).lower() not in PRIVILEGED_MFA_ROLES:
        return jsonify(error='The sign-in challenge has expired. Sign in again.'),400
    code=f'{secrets.randbelow(900000)+100000}'
    expires=(datetime.now(timezone.utc)+timedelta(minutes=10)).isoformat()
    school_name='Your School'
    sent,error=send_mail(
        row['email'],
        f'{school_name} privileged sign-in code',
        f'Use this one-time code to finish signing in to {school_name}:\n\n{code}\n\n'
        'This code expires in 10 minutes. Do not share it with anyone.',
    )
    local_code=not sent and os.environ.get('APP_ENV','development').lower()!='production'
    if not sent and not local_code:
        app.logger.warning('Privileged sign-in code could not be resent for user %s: %s',challenge_hash,error or 'Email delivery failed.')
        return jsonify(error='The sign-in security code could not be sent. Try again later.'),503
    with db() as c:
        updated=c.execute(
            'UPDATE login_mfa_challenges SET code_hash=?,expires_at=?,attempts=0 WHERE challenge_hash=? AND expires_at>=?',
            (generate_password_hash(code),expires,challenge_hash,now()),
        )
        if not updated.rowcount:
            return jsonify(error='The sign-in challenge has expired. Sign in again.'),400
    return jsonify(ok=True,email_hint=_masked_email(row['email']),local_mfa_code=code if local_code else None)

@app.get('/api/auth/me')
def auth_me():
    user=current_user()
    if not user: return jsonify(error='Please log in to continue.'),401
    user['is_primary_admin']=is_primary_admin_id(user['id'])
    user['is_restricted_admin']=is_restricted_admin(user)
    if (user.get('primary_role') or user.get('role')) in _staff_roles():
        with db() as c:
            rows=c.execute("SELECT DISTINCT privilege_key FROM staff_privileges WHERE user_id=? AND revoked_at IS NULL AND starts_at<=? AND (expires_at IS NULL OR expires_at>?)",(user['id'],now(),now())).fetchall()
        user['active_privileges']=[row['privilege_key'] for row in rows]
    else:
        user['active_privileges']=[]
    return jsonify(user)

@app.post('/api/auth/portal-role')
@login_required
def auth_switch_portal_role():
    body = request.get_json(silent=True) or {}
    requested = str(body.get('role') or '').strip().lower()
    user = current_user()
    if requested not in (user.get('available_portal_roles') or []):
        return jsonify(error='This portal has not been assigned to your account. Ask the Primary Admin to grant it or check your student/teaching link.'), 403
    session['active_portal_role'] = requested
    audit(user, 'portal_role_switched', 'auth_user', user['id'], {'from_role': user.get('role'), 'to_role': requested})
    return jsonify(ok=True, role=requested)

@app.get('/api/parent/children')
@login_required
def parent_children():
    user = current_user()
    if user.get('role') != 'parent':
        return jsonify(error='Switch to the Parent portal to view linked children.'), 403
    children = linked_students(user)
    return jsonify([dict(child, id=child.get('_record_id')) for child in children])

@app.patch('/api/auth/me')
@login_required
def auth_update_me():
    body=request.get_json(silent=True) or {}; user=current_user(); full_name=str(body.get('full_name',user['full_name']))
    with db() as c:
        c.execute('UPDATE auth_users SET full_name=? WHERE id=?',(full_name,user['id']))
        rows=c.execute("SELECT id,data FROM records WHERE entity='User'").fetchall()
        for record in rows:
            payload=json.loads(record['data'])
            if payload.get('email','').lower()==user['email'].lower():
                payload['full_name']=full_name
                c.execute('UPDATE records SET data=?,updated_date=? WHERE id=?',(json.dumps(payload),now(),record['id']))
    audit(user,'account_profile_name_updated','auth_user',user['id'],{'changed_fields':['full_name']})
    return jsonify(current_user())

@app.post('/api/auth/logout')
def auth_logout(): session.clear(); return jsonify(ok=True)

@app.post('/api/auth/register')
def auth_register():
    body=request.get_json(silent=True) or {}; email=str(body.get('email','')).strip().lower(); password=str(body.get('password',''))
    if consume_request_rate_limit('auth-register',email,identity_limit=5,ip_limit=25,window_minutes=60):
        return jsonify(error='Too many account requests. Wait before trying again.'),429
    policy_error=password_policy_error(password)
    if not re.fullmatch(r'[^@\s]+@[^@\s]+\.[^@\s]+',email): return jsonify(error='Enter a valid email address.'),400
    if policy_error: return jsonify(error=policy_error),400
    invite_token=str(body.get('invite_token','')).strip()
    with db() as c:
        if c.execute('SELECT id FROM auth_users WHERE lower(email)=?',(email,)).fetchone(): return jsonify(error='An account with this email already exists.'),409
        invited=c.execute("SELECT id,data FROM records WHERE entity='User'").fetchall()
        role='student'; account_status='active'; invited_record=None
        for r in invited:
            d=json.loads(r['data'])
            if d.get('email','').lower()==email:
                invited_record=(r['id'],d); role=d.get('role','student'); account_status=d.get('account_status','active'); break
        if str(role).lower() == 'admin' and not (invited_record and is_primary_admin_email(email, c)):
            return jsonify(error='Admin accounts cannot be registered or activated through invitations. Use the Principal-controlled Admin handover process.'),403
        if invite_token:
            token_hash=sha256(invite_token.encode()).hexdigest()
            token_row=c.execute('SELECT token,record_id,email,expires_at FROM invite_tokens WHERE token IN (?,?)',(token_hash,invite_token)).fetchone()
            if not token_row or token_row['expires_at'] < now() or token_row['email'].lower()!=email or not invited_record or token_row['record_id']!=invited_record[0]:
                return jsonify(error='This invitation link is invalid or has expired. Ask the school to resend it.'),400
            c.execute('DELETE FROM invite_tokens WHERE token=?',(token_row['token'],))
        uid=str(uuid.uuid4()); stamp=now()
        c.execute('INSERT INTO auth_users(id,email,password_hash,role,account_status,email_verified,created_date) VALUES(?,?,?,?,?,?,?)',(uid,email,generate_password_hash(password),role,account_status,0,stamp))
        if invited_record:
            rid,d=invited_record; d['role']=role; d['account_status']=account_status
            c.execute('UPDATE records SET data=?,updated_date=? WHERE id=?',(json.dumps(d),stamp,rid))
        else:
            c.execute('INSERT INTO records(id,entity,data,created_date,updated_date) VALUES(?,?,?,?,?)',(str(uuid.uuid4()),'User',json.dumps({'email':email,'role':role,'account_status':account_status}),stamp,stamp))
    code = f'{secrets.randbelow(900000)+100000}'
    expires = (datetime.now(timezone.utc) + timedelta(minutes=15)).isoformat()
    school_name=smtp_config().get('SCHOOL_NAME') or 'Your School'
    sent,error = send_mail(email,f'{school_name} email verification code',
                           f'Dear {invited_record[1].get("full_name") if invited_record else "Portal user"},\n\n'
                           f'Use this verification code to confirm your email address for the {school_name} school portal:\n\n'
                           f'{code}\n\nThis code expires in 15 minutes. Do not share it with anyone.\n\n'
                           'If you did not create this account, contact the school office.\n\nKind regards,\nThe School Administration')
    local_code = not sent and os.environ.get('APP_ENV', 'development').lower() != 'production'
    if sent or local_code:
        with db() as c:
            c.execute('INSERT OR REPLACE INTO verification_codes(email,code,expires_at) VALUES(?,?,?)',
                      (email,generate_password_hash(code),expires))
    else:
        error=error or 'Email could not be delivered.'
    return jsonify(ok=True, message='Account created. Verify your email to continue.', email_sent=sent,
                   email_error=error, local_verification_code=code if local_code else None),201

@app.post('/api/auth/verify')
def auth_verify():
    body=request.get_json(silent=True) or {}; email=str(body.get('email','')).lower(); otp=str(body.get('otp',''))
    if consume_request_rate_limit('auth-verify',email,identity_limit=10,ip_limit=40,window_minutes=60):
        return jsonify(error='Too many verification attempts. Wait before trying again.'),429
    with db() as c:
        code_row=c.execute('SELECT code,expires_at FROM verification_codes WHERE lower(email)=?',(email,)).fetchone()
        if code_row:
            stored_code=str(code_row['code'])
            valid_code=(check_password_hash(stored_code,otp) if stored_code.startswith(('scrypt:','pbkdf2:'))
                        else secrets.compare_digest(stored_code,otp))
            if code_row['expires_at'] < now() or not valid_code: return jsonify(error='Verification code is invalid or expired.'),400
            deleted=c.execute('DELETE FROM verification_codes WHERE lower(email)=? AND code=?',(email,code_row['code']))
            if not deleted.rowcount: return jsonify(error='Verification code is invalid or expired.'),400
        else: return jsonify(error='Verification code is invalid or expired.'),400
        c.execute('UPDATE auth_users SET email_verified=1 WHERE lower(email)=?',(email,))
        row=c.execute('SELECT id,account_status,session_version FROM auth_users WHERE lower(email)=?',(email,)).fetchone()
    if not row: return jsonify(error='Account not found.'),404
    if row['account_status'] != 'active': return jsonify(error='Your account is awaiting administrator approval.'),403
    session.clear(); session['user_id']=row['id']; session['session_version']=row['session_version']; session.permanent=True
    return jsonify(access_token='local-session')

@app.post('/api/auth/resend')
def auth_resend():
    body=request.get_json(silent=True) or {}; email=str(body.get('email','')).strip().lower()
    if consume_request_rate_limit('auth-resend',email,identity_limit=3,ip_limit=20,window_minutes=60):
        return jsonify(error='Too many code requests. Wait before trying again.'),429
    with db() as c:
        user=c.execute('SELECT id FROM auth_users WHERE lower(email)=?',(email,)).fetchone()
    if not user:
        return jsonify(
            ok=True,
            message='If the address is eligible, a verification code has been sent.',
            local_verification_code=None,
        )
    code=f'{secrets.randbelow(900000)+100000}'
    expires=(datetime.now(timezone.utc)+timedelta(minutes=15)).isoformat()
    school_name=smtp_config().get('SCHOOL_NAME') or 'Your School'
    sent,error=send_mail(email,f'{school_name} email verification code',
                         f'Dear Portal user,\n\nYour email verification code is:\n\n{code}\n\n'
                         'It expires in 15 minutes. Do not share this code with anyone.\n\n'
                         'If you did not request this code, contact the school office.')
    local_code = not sent and os.environ.get('APP_ENV', 'development').lower() != 'production'
    if sent or local_code:
        with db() as c:
            c.execute('INSERT OR REPLACE INTO verification_codes(email,code,expires_at) VALUES(?,?,?)',
                      (email,generate_password_hash(code),expires))
    return jsonify(
        ok=True,
        message='If the address is eligible, a verification code has been sent.',
        local_verification_code=code if local_code else None,
    )

@app.post('/api/auth/password/request')
def password_request():
    body=request.get_json(silent=True) or {}; email=str(body.get('email','')).lower()
    if consume_request_rate_limit('auth-password-request',email,identity_limit=3,ip_limit=20,window_minutes=60):
        return jsonify(ok=True)
    with db() as c: row=c.execute('SELECT id,full_name FROM auth_users WHERE lower(email)=?',(email,)).fetchone()
    if row:
        base = public_base_url()
        if not base:
            app.logger.error('Password reset email not sent because the Public application URL is not configured.')
            return jsonify(ok=True)
        token=secrets.token_urlsafe(24)
        token_hash=sha256(token.encode()).hexdigest()
        with db() as c:
            c.execute('DELETE FROM reset_tokens WHERE user_id=?',(row['id'],))
            c.execute('INSERT INTO reset_tokens(token,user_id,expires_at) VALUES(?,?,?)',(token_hash,row['id'],(datetime.now(timezone.utc)+timedelta(hours=1)).isoformat()))
        link=f'{base}/reset-password?token={token}'
        school_name=smtp_config().get('SCHOOL_NAME') or 'Your School'
        sent,error=send_mail(email,f'{school_name} portal password reset',
                             f'Dear {row["full_name"] or "Portal user"},\n\n'
                             f'A password reset was requested for your {school_name} portal account.\n\n'
                             f'Reset your password using this secure link (valid for one hour):\n{link}\n\n'
                             'If you did not request this change, ignore this email. Your password will not change unless the link is used.\n\n'
                             'Kind regards,\nThe School Administration', 'Reset your password')
        if not sent:
            if os.environ.get('APP_ENV', 'development').lower() == 'production':
                app.logger.warning('Password reset email was not delivered for user %s: %s', row['id'], error)
            else:
                app.logger.warning('LOCAL PASSWORD RESET LINK: %s/reset-password?token=%s (email not sent: %s)',base,token,error)
    return jsonify(ok=True)

@app.post('/api/auth/password/reset')
def password_reset():
    body=request.get_json(silent=True) or {}; token=str(body.get('token') or ''); password=str(body.get('password',''))
    if consume_request_rate_limit('auth-password-reset',token,identity_limit=10,ip_limit=40,window_minutes=60):
        return jsonify(error='Too many password-reset attempts. Wait before trying again.'),429
    policy_error=password_policy_error(password)
    if policy_error: return jsonify(error=policy_error),400
    with db() as c:
        token_hash=sha256(str(token or '').encode()).hexdigest()
        row=c.execute('SELECT user_id,expires_at,token FROM reset_tokens WHERE token IN (?,?)',(token_hash,token)).fetchone()
        if not row or row['expires_at'] < now(): return jsonify(error='Reset link is invalid or expired.'),400
        claimed=c.execute('DELETE FROM reset_tokens WHERE token=? AND expires_at>=?',(row['token'],now()))
        if not claimed.rowcount: return jsonify(error='Reset link is invalid or expired.'),400
        c.execute('UPDATE auth_users SET password_hash=?,session_version=session_version+1 WHERE id=?',(generate_password_hash(password),row['user_id']))
        c.execute('DELETE FROM reset_tokens WHERE user_id=?',(row['user_id'],))
    return jsonify(ok=True)

@app.get('/api/admin/portal-accounts')
@role_required('admin')
def admin_portal_accounts():
    """Server-side account search for large schools; Primary Admin controls account roles and status."""
    if not is_primary_admin_id(current_user()['id']): return jsonify(error='Only the Primary Admin can manage portal account roles and statuses.'),403
    query=str(request.args.get('q') or '').strip().lower()[:160]
    role=str(request.args.get('role') or '').strip().lower()
    status=str(request.args.get('status') or '').strip().lower()
    try: page=max(1,int(request.args.get('page',1)))
    except (TypeError,ValueError): page=1
    try: per_page=int(request.args.get('per_page',25))
    except (TypeError,ValueError): per_page=25
    if per_page not in (25,50,100): per_page=25
    clauses=["r.entity='User'"]
    params=[]
    if query:
        like=f'%{query}%'
        clauses.append("(lower(COALESCE(json_extract(r.data,'$.email'),'')) LIKE ? OR lower(COALESCE(json_extract(r.data,'$.full_name'),u.full_name,'')) LIKE ? OR lower(COALESCE(json_extract(r.data,'$.role'),u.role,'')) LIKE ? OR lower(COALESCE(json_extract(r.data,'$.account_status'),u.account_status,'')) LIKE ? OR r.id LIKE ?)")
        params.extend([like,like,like,like,f'%{query}%'])
    if role and role!='all':
        clauses.append("lower(COALESCE(json_extract(r.data,'$.role'),u.role,'user'))=?"); params.append(role)
    if status and status!='all':
        clauses.append("lower(COALESCE(json_extract(r.data,'$.account_status'),u.account_status,'pending'))=?"); params.append(status)
    where=' AND '.join(clauses)
    with db() as c:
        sync_portal_account_records(c)
        total=int(c.execute(f"SELECT COUNT(*) FROM records r LEFT JOIN auth_users u ON lower(u.email)=lower(json_extract(r.data,'$.email')) WHERE {where}",params).fetchone()[0])
        pages=max(1,(total+per_page-1)//per_page)
        page=min(page,pages)
        rows=c.execute(f"SELECT r.id,r.data,r.created_date,r.updated_date,u.id AS auth_id,u.full_name AS auth_full_name,u.role AS auth_role,u.account_status AS auth_status FROM records r LEFT JOIN auth_users u ON lower(u.email)=lower(json_extract(r.data,'$.email')) WHERE {where} ORDER BY lower(COALESCE(json_extract(r.data,'$.full_name'),u.full_name,'')),lower(json_extract(r.data,'$.email')) LIMIT ? OFFSET ?",params+[per_page,(page-1)*per_page]).fetchall()
        owner=c.execute('SELECT primary_admin_user_id FROM school_security_settings WHERE id=1').fetchone()
        primary_id=owner['primary_admin_user_id'] if owner else None
    items=[]
    with db() as c:
        for row in rows:
            data=json.loads(row['data'] or '{}')
            data.update(id=row['id'],email=data.get('email') or '',full_name=data.get('full_name') or row['auth_full_name'] or '',role=data.get('role') or row['auth_role'] or 'user',account_status=data.get('account_status') or row['auth_status'] or 'pending',created_date=row['created_date'],updated_date=row['updated_date'],is_primary_admin=bool(primary_id and row['auth_id']==primary_id))
            if row['auth_id']:
                auth_row = c.execute('SELECT id,email,role FROM auth_users WHERE id=?', (row['auth_id'],)).fetchone()
                data['portal_roles'] = _available_portal_roles(c, dict(auth_row)) if auth_row else [data['role']]
                data['granted_portal_roles'] = [x['portal_role'] for x in c.execute('SELECT portal_role FROM user_portal_roles WHERE user_id=? AND revoked_at IS NULL ORDER BY portal_role', (row['auth_id'],)).fetchall()]
                data['auth_user_id'] = row['auth_id']
            else:
                data['portal_roles'] = [data['role']]
                data['auth_user_id'] = None
            items.append(data)
    return jsonify(items=items,total=total,page=page,per_page=per_page,total_pages=pages)


@app.put('/api/admin/portal-accounts/<user_id>/portal-roles')
@login_required
def admin_update_portal_roles(user_id):
    actor = current_user()
    if not is_primary_admin_id(actor['id']):
        return jsonify(error='Only the Primary Admin can assign additional portals.'), 403
    body = request.get_json(silent=True) or {}
    roles = body.get('roles')
    if not isinstance(roles, list) or any(role not in ('teacher','parent') for role in roles) or len(set(roles)) != len(roles):
        return jsonify(error='Choose Teacher and/or Parent as additional portals.'), 400
    with db() as c:
        target = c.execute('SELECT id,email,role,account_status FROM auth_users WHERE id=?', (user_id,)).fetchone()
        if not target or target['account_status'] != 'active':
            return jsonify(error='Choose an existing active portal account.'), 404
        if target['role'] not in _staff_roles():
            return jsonify(error='Additional Teacher and Parent portals can only be assigned to staff accounts. Student accounts remain separate.'), 403
        current = {row['portal_role'] for row in c.execute('SELECT portal_role FROM user_portal_roles WHERE user_id=? AND revoked_at IS NULL', (user_id,)).fetchall()}
        requested = set(roles)
        for role in requested - current:
            c.execute('INSERT INTO user_portal_roles(id,user_id,portal_role,granted_by,granted_at) VALUES(?,?,?,?,?)', (str(uuid.uuid4()),user_id,role,actor['id'],now()))
        for role in current - requested:
            c.execute('UPDATE user_portal_roles SET revoked_at=? WHERE user_id=? AND portal_role=? AND revoked_at IS NULL', (now(),user_id,role))
    audit(actor, 'additional_portal_roles_updated', 'auth_user', user_id, {'roles': sorted(roles)})
    return jsonify(ok=True, roles=[target['role'], *roles])


@app.get('/api/entities/<name>')
@login_required
def entity_list(name):
    name=clean_entity(name); user=current_user(); params=request.args
    try:
        where=json.loads(params.get('where','{}'))
        if not isinstance(where,dict): raise ValueError
    except (TypeError,ValueError):
        return jsonify(error='The where filter must be a JSON object.'),400

    # Admin/Principal directory views can use SQL-side filtering and pagination.
    # Other roles retain the established permission-filtered path because their
    # row-level visibility rules differ by entity and record.
    if user.get('role') in ('admin','principal'):
        clauses=['entity=?']; values=[name]
        for field,value in where.items():
            if not re.fullmatch(r'[A-Za-z_][A-Za-z0-9_]{0,63}',str(field)):
                return jsonify(error='Invalid filter field.'),400
            expression=f"CAST(json_extract(data,'$.{field}') AS TEXT)"
            if value is None:
                clauses.append(f'{expression} IS NULL')
            else:
                clauses.append(f'{expression}=?')
                if isinstance(value,bool):
                    values.append(('true' if value else 'false') if uses_postgres() else ('1' if value else '0'))
                elif isinstance(value,(dict,list)):
                    values.append(json.dumps(value,separators=(',',':')))
                else:
                    values.append(str(value))
        where_sql=' AND '.join(clauses)
        sort=params.get('sort',''); reverse=sort.startswith('-'); key=sort[1:] if reverse else sort
        order_sql=''
        if key:
            if not re.fullmatch(r'[A-Za-z_][A-Za-z0-9_]{0,63}',key):
                return jsonify(error='Invalid sort field.'),400
            sort_column=key if key in ('created_date','updated_date') else f"json_extract(data,'$.{key}')"
            order_sql=f" ORDER BY {sort_column} {'DESC' if reverse else 'ASC'}"
        try:
            paged=('page' in params or 'per_page' in params or 'offset' in params)
            if paged:
                page=max(1,int(params.get('page','1')))
                per_page=max(1,min(int(params.get('per_page',params.get('limit','50'))),200))
                offset=(page-1)*per_page
            else:
                page=1; per_page=max(1,min(int(params.get('limit',1000)),5000)); offset=max(0,int(params.get('offset','0')))
        except (TypeError,ValueError):
            return jsonify(error='Invalid pagination values.'),400
        with db() as c:
            total=int(c.execute(f'SELECT COUNT(*) FROM records WHERE {where_sql}',values).fetchone()[0])
            rows=c.execute(f'SELECT * FROM records WHERE {where_sql}{order_sql} LIMIT ? OFFSET ?',values+[per_page,offset]).fetchall()
        out=[]
        for row in rows:
            d=record_out(row)
            if name=='User':
                if user['role']!='admin': continue
                d.pop('password_hash',None)
            out.append(d)
        response=jsonify(out)
        response.headers['X-Total-Count']=str(total)
        response.headers['X-Page']=str(page)
        response.headers['X-Per-Page']=str(per_page)
        return response

    with db() as c: rows=c.execute('SELECT * FROM records WHERE entity=?',(name,)).fetchall()
    out=[]
    for row in rows:
        d=record_out(row)
        if name=='User':
            if user['role']!='admin': continue
            d.pop('password_hash',None)
        elif not can_read(user,name,d): continue
        if all(d.get(k)==v for k,v in where.items()): out.append(d)
    sort=params.get('sort',''); reverse=sort.startswith('-'); key=sort[1:] if reverse else sort
    if key: out.sort(key=lambda x:(x.get(key) is None, str(x.get(key,'')).lower()), reverse=reverse)
    try: limit=max(1,min(int(params.get('limit',1000)),5000))
    except (TypeError,ValueError): limit=1000
    return jsonify(out[:limit])

TIMETABLE_DAYS = {'monday', 'tuesday', 'wednesday', 'thursday', 'friday', 'saturday', 'sunday'}
TIMETABLE_SETTING_FIELDS = {
    'school_opening_time', 'school_closing_time', 'lesson_duration_minutes',
    'break_enabled', 'break_name', 'break_start_time', 'break_end_time',
}


def _timetable_settings_changed(old_settings, new_settings):
    """True only when a timetable-specific value actually changes.

    Settings forms submit the complete SchoolSettings object, so checking only
    submitted keys causes unrelated saves to send timetable-change emails.
    """
    old_settings = old_settings or {}
    new_settings = new_settings or {}
    def normalized(key, value):
        if key == 'break_enabled':
            if isinstance(value, str): return value.strip().lower() in ('1','true','yes','on')
            return bool(value)
        if key == 'lesson_duration_minutes':
            try: return int(value) if value not in (None,'') else None
            except (TypeError,ValueError): return str(value).strip()
        return str(value or '').strip()
    return any(normalized(key,old_settings.get(key)) != normalized(key,new_settings.get(key)) for key in TIMETABLE_SETTING_FIELDS)


def _safe_tutoring_notification(callback, *args, **kwargs):
    """A notification failure must never turn a saved tutoring action into an API failure."""
    try:
        return callback(*args, **kwargs)
    except Exception:
        app.logger.exception('Tutoring notification delivery failed')
        return False


def _time_minutes(value):
    if not isinstance(value, str) or not re.fullmatch(r'\d{2}:\d{2}', value):
        return None
    try:
        parsed = datetime.strptime(value, '%H:%M')
    except ValueError:
        return None
    return parsed.hour * 60 + parsed.minute


def _break_is_enabled(settings):
    return settings.get('break_enabled') is True or str(settings.get('break_enabled') or '').strip().lower() in ('1', 'true', 'yes', 'on')


def _timetable_config_error(settings):
    opening = settings.get('school_opening_time')
    closing = settings.get('school_closing_time')
    if bool(opening) != bool(closing):
        return 'Configure both school opening and closing times.'
    opening_minutes = _time_minutes(opening) if opening else None
    closing_minutes = _time_minutes(closing) if closing else None
    if opening and opening_minutes is None:
        return 'School opening time must use HH:MM format.'
    if closing and closing_minutes is None:
        return 'School closing time must use HH:MM format.'
    if opening_minutes is not None and closing_minutes is not None and opening_minutes >= closing_minutes:
        return 'School closing time must be after opening time.'
    duration_value = settings.get('lesson_duration_minutes')
    if duration_value not in (None, ''):
        try:
            duration = int(duration_value)
        except (TypeError, ValueError):
            return 'Lesson duration must be a whole number of minutes.'
        if duration < 10 or duration > 240:
            return 'Lesson duration must be between 10 and 240 minutes.'
    break_start = settings.get('break_start_time')
    break_end = settings.get('break_end_time')
    if _break_is_enabled(settings):
        if not break_start or not break_end:
            return 'Set both break start and end times before enabling the school-wide break.'
        break_start_minutes = _time_minutes(break_start)
        break_end_minutes = _time_minutes(break_end)
        if break_start_minutes is None or break_end_minutes is None or break_start_minutes >= break_end_minutes:
            return 'Break times must be valid HH:MM values, with the end after the start.'
        if opening_minutes is not None and (break_start_minutes < opening_minutes or break_end_minutes > closing_minutes):
            return 'The school-wide break must fall within school opening and closing times.'
    elif break_start or break_end:
        if (break_start and _time_minutes(break_start) is None) or (break_end and _time_minutes(break_end) is None):
            return 'Break times must use HH:MM format.'
        if break_start and break_end and _time_minutes(break_start) >= _time_minutes(break_end):
            return 'Break end time must be after break start time.'
    return None


def _timetable_lesson_config_error(settings, entry):
    day = str(entry.get('day') or '').strip().lower()
    if day not in TIMETABLE_DAYS:
        return 'Choose a valid weekday for this lesson.'
    start = _time_minutes(entry.get('start_time'))
    end = _time_minutes(entry.get('end_time'))
    if start is None or end is None or start >= end:
        return 'Lesson start and end times must be valid HH:MM values, and the end must be after the start.'
    opening = _time_minutes(settings.get('school_opening_time')) if settings.get('school_opening_time') else None
    closing = _time_minutes(settings.get('school_closing_time')) if settings.get('school_closing_time') else None
    if opening is not None and (start < opening or end > closing):
        return 'Lessons must fall within the configured school opening and closing times.'
    duration_value = settings.get('lesson_duration_minutes')
    if duration_value not in (None, '') and end - start != int(duration_value):
        return f'Lessons must be {int(duration_value)} minutes long to match the school timetable settings.'
    if _break_is_enabled(settings):
        break_start = _time_minutes(settings.get('break_start_time'))
        break_end = _time_minutes(settings.get('break_end_time'))
        if break_start is not None and break_end is not None and start < break_end and break_start < end:
            return f'Lessons cannot overlap the school-wide break ({settings.get("break_name") or "Break"}).'
    return None


def _timetable_settings(conn):
    row = conn.execute("SELECT data FROM records WHERE entity='SchoolSettings' ORDER BY updated_date DESC LIMIT 1").fetchone()
    return json.loads(row['data']) if row else {}


def _timetable_entry_error(conn, entry, exclude_id=None):
    settings = _timetable_settings(conn)
    config_error = _timetable_config_error(settings)
    if config_error:
        return config_error
    lesson_error = _timetable_lesson_config_error(settings, entry)
    if lesson_error:
        return lesson_error
    start = _time_minutes(entry.get('start_time'))
    end = _time_minutes(entry.get('end_time'))
    day = str(entry.get('day') or '').strip().lower()
    class_keys = {str(entry.get(key) or '').strip().casefold() for key in ('class_arm_id', 'class_arm_name')}
    class_keys.discard('')
    teacher_email = str(entry.get('teacher_email') or '').strip().lower()
    room = str(entry.get('room') or '').strip().casefold()
    for row in conn.execute("SELECT id,data FROM records WHERE entity='TimetableEntry'").fetchall():
        if exclude_id and row['id'] == exclude_id:
            continue
        existing = json.loads(row['data'])
        if str(existing.get('day') or '').strip().lower() != day:
            continue
        old_start = _time_minutes(existing.get('start_time'))
        old_end = _time_minutes(existing.get('end_time'))
        if old_start is None or old_end is None or not (start < old_end and old_start < end):
            continue
        existing_classes = {str(existing.get(key) or '').strip().casefold() for key in ('class_arm_id', 'class_arm_name')}
        existing_classes.discard('')
        conflicts = []
        if class_keys.intersection(existing_classes):
            conflicts.append('class')
        if teacher_email and teacher_email == str(existing.get('teacher_email') or '').strip().lower():
            conflicts.append('teacher')
        if room and room == str(existing.get('room') or '').strip().casefold():
            conflicts.append('room')
        if conflicts:
            return f'Timetable conflict: this time overlaps another lesson for the same {", ".join(conflicts)}.'
    return None


def _timetable_existing_schedule_error(conn, settings):
    config_error = _timetable_config_error(settings)
    if config_error:
        return config_error
    for row in conn.execute("SELECT id,data FROM records WHERE entity='TimetableEntry'").fetchall():
        lesson_error = _timetable_lesson_config_error(settings, json.loads(row['data']))
        if lesson_error:
            return f'Timetable settings cannot be saved because existing lesson {row["id"]} would be invalid: {lesson_error}'
    return None


def notify_timetable_entry_change(entry, action):
    class_name = entry.get('class_arm_name') or entry.get('class_arm_id') or 'your class'
    subject_name = entry.get('subject_name') or 'a lesson'
    body = f'The {subject_name} timetable entry for {class_name} was {action}. Check the latest school timetable.'
    notify_email(entry.get('teacher_email'), 'academics', 'Timetable updated', body)
    class_keys = {str(entry.get(key) or '').strip().casefold() for key in ('class_arm_id', 'class_arm_name')}
    class_keys.discard('')
    with db() as conn:
        students = conn.execute("SELECT id,data FROM records WHERE entity='Student'").fetchall()
    recipients = set()
    for row in students:
        student = json.loads(row['data'])
        student_keys = {str(student.get(key) or '').strip().casefold() for key in ('class_arm_id', 'class_arm_name', 'class_arm')}
        if class_keys.intersection(student_keys):
            recipients.update(_student_identity_emails(student))
            recipients.update(_student_guardian_emails(student))
    for email in recipients:
        notify_email(email, 'academics', 'Class timetable updated', body)


def notify_timetable_configuration_change():
    with db() as conn:
        entries = [json.loads(row['data']) for row in conn.execute("SELECT data FROM records WHERE entity='TimetableEntry'").fetchall()]
        students = [json.loads(row['data']) for row in conn.execute("SELECT data FROM records WHERE entity='Student'").fetchall()]
    recipients = set()
    for entry in entries:
        if entry.get('teacher_email'):
            recipients.add(str(entry['teacher_email']).strip().lower())
        class_keys = {str(entry.get(key) or '').strip().casefold() for key in ('class_arm_id', 'class_arm_name')}
        class_keys.discard('')
        for student in students:
            student_keys = {str(student.get(key) or '').strip().casefold() for key in ('class_arm_id', 'class_arm_name', 'class_arm')}
            if class_keys.intersection(student_keys):
                recipients.update(_student_identity_emails(student))
                recipients.update(_student_guardian_emails(student))
    for email in recipients:
        notify_email(email, 'academics', 'School timetable settings changed', 'School opening hours, lesson duration or break time changed. Check the latest school timetable.')

@app.post('/api/entities/<name>/bulk')
@login_required
def entity_bulk_create(name):
    name=clean_entity(name); user=current_user(); body=request.get_json(silent=True) or {}; rows=body.get('rows',[])
    if name in ('FeeItem','StaffPayment'): return jsonify(error='Financial changes must be submitted through the Principal-approved Bursary workflow.'),403
    if name == 'PortalRequest': return jsonify(error='Submit requests individually through the student or parent portal.'),400
    created=[]
    with db() as c:
        if name == 'Attendance' and rows:
            class_ids={str(row.get('class_arm_id') or '') for row in rows}
            dates={str(row.get('date') or '') for row in rows}
            if len(class_ids)!=1 or len(dates)!=1:
                return jsonify(error='Submit one class register for one date at a time.'),400
            student_ids=[str(row.get('student_id') or '') for row in rows]
            if not all(student_ids) or len(student_ids)!=len(set(student_ids)):
                return jsonify(error='Each student must appear exactly once in the attendance register.'),400
            class_id=next(iter(class_ids))
            active_student_ids=set()
            for student_row in c.execute("SELECT id,data FROM records WHERE entity='Student'").fetchall():
                student=json.loads(student_row['data'])
                if str(student.get('class_arm_id') or '')==class_id and str(student.get('status','Active')).casefold()=='active':
                    active_student_ids.add(student_row['id'])
            if not active_student_ids or set(student_ids)!=active_student_ids:
                return jsonify(error='Submit attendance for every active student in the selected class arm.'),400
            existing_rows=c.execute("SELECT data FROM records WHERE entity='Attendance'").fetchall()
            if any((item:=json.loads(row['data'])).get('class_arm_id') in class_ids and item.get('date') in dates for row in existing_rows):
                return jsonify(error='Attendance has already been submitted for this class and date.'),409
        for data in rows:
            data=dict(data)
            if name == 'Student':
                if not str(data.get('admission_no') or '').strip():
                    data['admission_no'] = _next_admission_number(c, data.get('admission_date'))
                elif not _ensure_unique_admission_number(c, data.get('admission_no')):
                    return jsonify(error=f"Registration number {data.get('admission_no')} is already in use."),409
                else:
                    _sync_admission_counter(c, data.get('admission_no'))
            if name == 'Result' and user['role']!='teacher':
                return jsonify(error='Only subject teachers may create result rows; every result must pass Form Teacher review.'),403
            if name == 'User' and str(data.get('role','user')).lower() == 'admin' and not is_primary_admin_id(user['id'], c):
                return jsonify(error='Only the Primary Admin can appoint an additional Admin account.'),403
            if not can_write(user,name,'create',data): return jsonify(error='You do not have permission to create these records.'),403
            if name == 'ClassArm' and class_arm_exists(c,data):
                c.rollback()
                return jsonify(error='That class arm or track already exists.'),409
            if name == 'Attendance' and attendance_record_exists(c,data):
                c.rollback()
                return jsonify(error='Attendance has already been recorded for this student on this date.'),409
            if name == 'Result':
                score_error=result_score_error(c,data)
                if score_error: return jsonify(error=score_error),400
                if user['role']=='teacher':
                    period_error=teacher_result_period_error(c,data)
                    if period_error: return jsonify(error=period_error),409
            if name == 'Payment':
                fee_error=payment_fee_error(c,data)
                if fee_error: return jsonify(error=fee_error),400
            if name == 'TimetableEntry':
                timetable_error = _timetable_entry_error(c, data)
                if timetable_error:
                    c.rollback()
                    return jsonify(error=timetable_error),409
            if name == 'SchoolSettings' and TIMETABLE_SETTING_FIELDS.intersection(data):
                settings_error = _timetable_existing_schedule_error(c, data)
                if settings_error:
                    c.rollback()
                    return jsonify(error=settings_error),400
            validation_error=validate_entity(name,data)
            if validation_error: return jsonify(error=validation_error),400
            if name=='Student':
                boarding_error=_boarding_allocation_error(c,data)
                if boarding_error: return jsonify(error=boarding_error),400
            rid=str(uuid.uuid4()); stamp=now(); c.execute('INSERT INTO records(id,entity,data,created_date,updated_date) VALUES(?,?,?,?,?)',(rid,name,json.dumps(data),stamp,stamp)); created.append(dict(data,id=rid,created_date=stamp,updated_date=stamp))
    for record in created:
        if name == 'Attendance':
            status = record.get('status') or 'updated'
            notify_student_contacts(record.get('student_id'), 'attendance', 'Student attendance updated',
                                    f'Attendance for {record.get("student_name") or "your student"} on {record.get("date") or "the selected date"} was marked {status}.')
        elif name == 'Payment':
            notify_payment_contacts(record)
        elif name == 'Notice':
            notify_notice_recipients(record)
        elif name == 'TimetableEntry':
            notify_timetable_entry_change(record, 'added')
    return jsonify(created),201

@app.patch('/api/entities/<name>/bulk')
@login_required
def entity_bulk_update(name):
    name=clean_entity(name); user=current_user(); rows=(request.get_json(silent=True) or {}).get('rows',[])
    if name in ('FeeItem','StaffPayment'): return jsonify(error='Financial changes must be submitted through the Principal-approved Bursary workflow.'),403
    updated=[]; notifications=[]; timetable_settings_changed=False
    with db() as c:
        for patch in rows:
            rid=patch.get('id'); old=c.execute('SELECT * FROM records WHERE id=? AND entity=?',(rid,name)).fetchone()
            if not old: continue
            data=json.loads(old['data'])
            if name == 'SchoolSettings':
                proposed_settings=dict(data); proposed_settings.update({k:v for k,v in patch.items() if k!='id'})
                timetable_settings_changed = timetable_settings_changed or _timetable_settings_changed(data, proposed_settings)
            if name == 'User' and set(patch).intersection({'role','account_status'}) and not is_primary_admin_id(user['id'], c):
                return jsonify(error='Only the Primary Admin can change portal account roles or account status.'),403
            if name == 'User' and str(patch.get('role', data.get('role','user'))).lower() == 'admin' and str(data.get('role','user')).lower() != 'admin' and not is_primary_admin_id(user['id'], c):
                return jsonify(error='Only the Primary Admin can appoint an additional Admin account.'),403
            if not can_write(user,name,'update',data): return jsonify(error='You do not have permission to update this record.'),403
            if name == 'Result':
                result_error=result_admin_change_error(c,user['role'],rid,{k:v for k,v in patch.items() if k!='id'})
                if result_error: return jsonify(error=result_error),403
            if name == 'Attendance':
                correction_error=attendance_correction_error(data,{k:v for k,v in patch.items() if k!='id'})
                if correction_error:
                    c.rollback()
                    return jsonify(error=correction_error),403
            if name == 'User' and is_primary_admin_email(data.get('email'), c):
                proposed_role=patch.get('role', data.get('role','admin')); proposed_status=patch.get('account_status', data.get('account_status','active'))
                if proposed_role!='admin' or proposed_status!='active': return jsonify(error='The primary school owner cannot be demoted, suspended or deactivated.'),403
                if 'email' in patch and str(patch.get('email','')).lower()!=str(data.get('email','')).lower(): return jsonify(error='The primary owner email must be changed through verified email change.'),403
            if name == 'PortalRequest':
                allowed={'status','response','handled_by'}
                if set(patch)-({'id'}|allowed):
                    return jsonify(error='Request ownership and original message cannot be changed.'),403
                if user['role'] not in ('admin','principal','bursar','librarian'):
                    return jsonify(error='Only the school office may respond to requests.'),403
                if 'status' in patch and patch.get('status') not in ('pending','in_progress','resolved','rejected'):
                    return jsonify(error='Invalid request status.'),400
                if 'response' in patch:
                    patch['handled_by']=user.get('full_name') or user.get('email')
            old_status=data.get('status')
            data.update({k:v for k,v in patch.items() if k!='id'})
            if name == 'TimetableEntry':
                timetable_error = _timetable_entry_error(c, data, exclude_id=str(rid))
                if timetable_error:
                    c.rollback()
                    return jsonify(error=timetable_error),409
            if name == 'SchoolSettings' and timetable_settings_changed:
                settings_error = _timetable_existing_schedule_error(c, data)
                if settings_error:
                    c.rollback()
                    return jsonify(error=settings_error),400
            if name == 'ClassArm' and class_arm_exists(c,data,exclude_id=rid):
                c.rollback()
                return jsonify(error='That class arm or track already exists.'),409
            if name == 'Result':
                score_error=result_score_error(c,data)
                if score_error: return jsonify(error=score_error),400
                if user['role']=='teacher':
                    period_error=teacher_result_period_error(c,data)
                    if period_error: return jsonify(error=period_error),409
            if name=='Result' and data.get('status')=='published': return jsonify(error='Report cards must be published through the authorised term-closing archive workflow.'),403
            if name=='Result' and user['role']=='teacher' and not teacher_assignment_allows(user,data,write=True): return jsonify(error='You may only edit results for your assigned subject and class.'),403
            if name=='Result' and user['role']=='teacher' and patch.get('status') not in (None,'submitted','correction'): return jsonify(error='Teachers cannot approve or publish results.'),403
            validation_error=validate_entity(name,data)
            if validation_error: return jsonify(error=validation_error),400
            if name=='Student':
                boarding_error=_boarding_allocation_error(c,data,exclude_id=str(rid))
                if boarding_error: return jsonify(error=boarding_error),400
            stamp=now(); c.execute('UPDATE records SET data=?,updated_date=? WHERE id=?',(json.dumps(data),stamp,rid))
            if name == 'SchoolSettings': sync_school_settings_period(c,data,user)
            if name == 'User': c.execute('UPDATE auth_users SET role=?,account_status=?,full_name=COALESCE(?,full_name) WHERE lower(email)=?',(data.get('role','user'),data.get('account_status','active'),data.get('full_name'),str(data.get('email','')).lower()))
            updated.append(dict(data,id=rid,created_date=old['created_date'],updated_date=stamp))
            if name in ('PortalRequest','Attendance') and data.get('status') != old_status:
                notifications.append(dict(data))
            if name == 'User' and set(patch).intersection({'role','account_status'}):
                notifications.append(dict(data))
    for data in notifications:
        if name == 'PortalRequest':
            subject = f'School request {data.get("status", "updated").replace("_", " ")}'
            body = data.get('response') or f'Your request about {data.get("subject") or "school matters"} was updated to {data.get("status", "updated")}.'
            notify_email(data.get('student_email'), 'requests', subject, body)
            notify_email(data.get('guardian_email'), 'requests', subject, body)
        elif name == 'Attendance':
            notify_student_contacts(data.get('student_id'), 'attendance', 'Student attendance updated',
                                    f'Attendance for {data.get("student_name") or "your student"} on {data.get("date") or "the selected date"} was marked {data.get("status") or "updated"}.')
        elif name == 'User':
            notify_email(data.get('email'), 'operations', 'School portal account updated',
                         f'Your school portal account details were updated. Current role: {data.get("role", "unchanged")}.')
    if name == 'TimetableEntry':
        for record in updated:
            notify_timetable_entry_change(record, 'updated')
    if name == 'SchoolSettings' and timetable_settings_changed:
        notify_timetable_configuration_change()
    return jsonify(updated)

@app.post('/api/entities/<name>')
@login_required
def entity_create(name):
    name=clean_entity(name); user=current_user(); data=request.get_json(silent=True) or {}
    if name in ('FeeItem','StaffPayment'): return jsonify(error='Financial changes must be submitted through the Principal-approved Bursary workflow.'),403
    if name == 'Attendance': return jsonify(error='Submit class attendance as one complete register for the class and date.'),400
    if name == 'PortalRequest':
        if user['role'] not in ('student','parent'): return jsonify(error='Only a student or linked parent may submit a portal request.'),403
        linked=linked_students(user)
        target=next((x for x in linked if str(x.get('_record_id') or x.get('id') or '')==str(data.get('student_id') or '')),None)
        if not target: return jsonify(error='The request must be linked to a student on your account.'),403
        data.update(student_id=str(target.get('_record_id') or target.get('id')),student_name=target.get('full_name',''),
                    student_email=target.get('user_email') or (user.get('email') if user['role']=='student' else ''),
                    guardian_email=user.get('email') if user['role']=='parent' else (target.get('guardian_email') or ''))
        data['raised_by']=user.get('email','')
        data['status']='pending'; data['response']=''; data['handled_by']=''
    if name == 'StudentDocument':
        target_id=str(data.get('student_id') or '')
        with db() as c:
            student_row=c.execute("SELECT id,data FROM records WHERE entity='Student' AND id=?",(target_id,)).fetchone()
        if not student_row: return jsonify(error='Choose a valid student record for this document.'),400
        student_data=json.loads(student_row['data'])
        data['student_email']=student_data.get('user_email') or student_data.get('student_email') or data.get('student_email') or ''
        data['guardian_email']=student_data.get('guardian_email') or data.get('guardian_email') or ''
        if user['role'] in ('student','parent'):
            linked={str(x.get('_record_id') or x.get('id') or '') for x in linked_students(user)}
            if target_id not in linked: return jsonify(error='You may upload documents only for a student linked to your account.'),403
            email=str(user.get('email') or '').lower()
            if user['role']=='student': data['student_email']=email
            if user['role']=='parent': data['guardian_email']=email
        if user['role']=='teacher' and not teacher_has_class(user,student_data.get('class_arm_id')):
            return jsonify(error='You may upload documents only for students in classes assigned to you.'),403
        data.update(student_name=student_data.get('full_name',''),class_arm_id=student_data.get('class_arm_id',''),
                    class_arm_name=student_data.get('class_arm_name',''),uploaded_by=user.get('full_name') or user.get('email'))
    if name == 'Result' and user['role']!='teacher': return jsonify(error='Only subject teachers may create result rows; every result must pass Form Teacher review.'),403
    if name == 'User' and str(data.get('role','user')).lower() == 'admin' and not is_primary_admin_id(user['id']):
        return jsonify(error='Only the Primary Admin can appoint an additional Admin account.'),403
    if name == 'ResourceItem':
        data['status']='pending' if user['role']=='teacher' else 'approved'
        if user['role']=='teacher' and not teacher_has_syllabus_assignment(user,data.get('class_arm_id'),data.get('subject_id')):
            return jsonify(error='Upload materials only for a subject and class assigned to you.'),403
    if not can_write(user,name,'create',data): return jsonify(error='You do not have permission to create this record.'),403
    rid=str(uuid.uuid4()); stamp=now(); timetable_settings_changed=False
    with db() as c:
        if name == 'SchoolSettings':
            timetable_settings_changed = _timetable_settings_changed(_timetable_settings(c), data)
        if name == 'Student':
            if not str(data.get('admission_no') or '').strip():
                data['admission_no'] = _next_admission_number(c, data.get('admission_date'))
            elif not _ensure_unique_admission_number(c, data.get('admission_no')):
                return jsonify(error=f"Registration number {data.get('admission_no')} is already in use."),409
            else:
                _sync_admission_counter(c, data.get('admission_no'))
        validation_error = validate_entity(name, data)
        if validation_error: return jsonify(error=validation_error),400
        if name=='Student':
            boarding_error=_boarding_allocation_error(c,data)
            if boarding_error: return jsonify(error=boarding_error),400
        if name == 'Attendance' and attendance_record_exists(c,data):
            return jsonify(error='Attendance has already been recorded for this student on this date.'),409
        if name == 'Result':
            score_error=result_score_error(c,data)
            if score_error: return jsonify(error=score_error),400
            if user['role']=='teacher':
                period_error=teacher_result_period_error(c,data)
                if period_error: return jsonify(error=period_error),409
        if name == 'Payment':
            fee_error=payment_fee_error(c,data)
            if fee_error: return jsonify(error=fee_error),400
        if name == 'TimetableEntry':
            timetable_error = _timetable_entry_error(c, data)
            if timetable_error: return jsonify(error=timetable_error),409
        if name == 'SchoolSettings' and timetable_settings_changed:
            settings_error = _timetable_existing_schedule_error(c, data)
            if settings_error: return jsonify(error=settings_error),400
        if name == 'ClassArm' and class_arm_exists(c, data):
            return jsonify(error='That class arm or track already exists.'),409
        c.execute('INSERT INTO records(id,entity,data,created_date,updated_date) VALUES(?,?,?,?,?)',(rid,name,json.dumps(data),stamp,stamp))
        if name == 'SchoolSettings': sync_school_settings_period(c,data,user)
    audit(user,f'{name.lower()}_created',name,rid,{'fields':sorted(data.keys())})
    if name == 'PortalRequest':
        office_roles = ('admin','principal','bursar') if any(word in str(data.get('subject') or '').lower() for word in ('fee','payment','salary','finance','bank')) else ('admin','principal')
        notify_roles(office_roles, 'requests', 'A new school request needs attention',
                     f'{data.get("student_name") or data.get("guardian_name") or "A portal user"} submitted: {data.get("subject") or "School request"}. Open the requests area to review it.',
                     exclude_user_id=user['id'])
    if name == 'Payment':
        notify_payment_contacts(data)
    elif name == 'Notice':
        notify_notice_recipients(data)
    elif name == 'TimetableEntry':
        notify_timetable_entry_change(dict(data, id=rid), 'added')
    elif name == 'SchoolSettings' and timetable_settings_changed:
        notify_timetable_configuration_change()
    return jsonify(dict(data,id=rid,created_date=stamp,updated_date=stamp)),201


@app.post('/api/resources/<rid>/decision')
@role_required('admin','principal')
def resource_decision(rid):
    body=request.get_json(silent=True) or {}; decision=str(body.get('decision') or '')
    if decision not in ('approved','rejected'): return jsonify(error='Decision must be approved or rejected.'),400
    with db() as c:
        row=c.execute("SELECT data FROM records WHERE id=? AND entity='ResourceItem'",(rid,)).fetchone()
        if not row: return jsonify(error='Resource not found.'),404
        data=json.loads(row['data'])
        if data.get('status','approved')!='pending': return jsonify(error='Only pending teacher uploads can be reviewed.'),409
        data['status']=decision
        data['reviewed_by']=current_user()['id']; data['reviewed_at']=now()
        c.execute('UPDATE records SET data=?,updated_date=? WHERE id=?',(json.dumps(data),now(),rid))
    audit(current_user(),'resource_'+decision,'ResourceItem',rid)
    return jsonify(ok=True,status=decision)


@app.post('/api/class-arms/<rid>/reassign-delete')
@role_required('admin')
def class_arm_reassign_delete(rid):
    body=request.get_json(silent=True) or {}; target_id=str(body.get('target_class_arm_id') or '')
    transfer_date = str(body.get('transfer_date') or datetime.now().date().isoformat())
    reason = str(body.get('reason') or '').strip()
    if not target_id: return jsonify(error='Choose another class arm for the students.'),400
    if not _valid_iso_date(transfer_date): return jsonify(error='Transfer date must be a valid date (YYYY-MM-DD).'),400
    if len(reason) > 500: return jsonify(error='Transfer reason cannot exceed 500 characters.'),400
    with db() as c:
        source_row=c.execute("SELECT data FROM records WHERE id=? AND entity='ClassArm'",(rid,)).fetchone()
        target_row=c.execute("SELECT data FROM records WHERE id=? AND entity='ClassArm'",(target_id,)).fetchone()
        if not source_row: return jsonify(error='Class arm not found.'),404
        if not target_row: return jsonify(error='The destination class arm was not found.'),404
        source=json.loads(source_row['data']); target=json.loads(target_row['data'])
        if rid == target_id: return jsonify(error='Choose a different destination class arm.'),400
        if str(source.get('level','')).strip().casefold() != str(target.get('level','')).strip().casefold():
            return jsonify(error='Students can only be reassigned to another class arm in the same level.'),400
        student_rows=c.execute("SELECT id,data FROM records WHERE entity='Student'").fetchall()
        reassigned=0; transferred=[]
        for student_row in student_rows:
            student=json.loads(student_row['data'])
            belongs=(str(student.get('class_arm_id') or '') == rid
                     or str(student.get('class_arm_name') or '') == str(source.get('display_name') or '')
                     or str(student.get('class_arm') or '') == str(source.get('display_name') or ''))
            if not belongs: continue
            from_class=str(student.get('class_arm_name') or student.get('class_arm') or student.get('class_arm_id') or source.get('display_name') or '')
            to_class=str(target.get('display_name') or target_id)
            transfer_id=str(uuid.uuid4()); stamp=now()
            c.execute('INSERT INTO student_transfer_history(id,student_id,student_name,admission_number,from_class,to_class,transfer_date,reason,changed_by,created_at) VALUES(?,?,?,?,?,?,?,?,?,?)',
                      (transfer_id,student_row['id'],str(student.get('full_name') or ''),str(student.get('admission_no') or ''),from_class,to_class,transfer_date,reason,current_user()['id'],stamp))
            student.update(class_arm_id=target_id, class_arm_name=target.get('display_name') or '', level=target.get('level') or student.get('level',''), track=target.get('track') or '')
            if 'class_arm' in student: student['class_arm']=target.get('display_name') or ''
            c.execute('UPDATE records SET data=?,updated_date=? WHERE id=?',(json.dumps(student),now(),student_row['id']))
            reassigned+=1
            transferred.append((student_row['id'], student, from_class, to_class))
        c.execute("DELETE FROM records WHERE id=? AND entity='ClassArm'",(rid,))
    audit(current_user(),'class_arm_reassigned_and_deleted','ClassArm',rid,{'target_class_arm_id':target_id,'students_reassigned':reassigned,'transfer_date':transfer_date,'reason':reason})
    for student_id, student, from_class, to_class in transferred:
        notify_student_contacts(student_id,'operations','Student class transfer recorded',f'{student.get("full_name") or "Your student"} was transferred from {from_class} to {to_class} on {transfer_date}.')
    return jsonify(ok=True,students_reassigned=reassigned)

@app.patch('/api/entities/<name>/<rid>')
@login_required
def entity_update(name,rid):
    name=clean_entity(name); user=current_user(); patch=request.get_json(silent=True) or {}
    if name in ('FeeItem','StaffPayment'): return jsonify(error='Financial changes must be submitted through the Principal-approved Bursary workflow.'),403
    with db() as c:
        old=c.execute('SELECT * FROM records WHERE id=? AND entity=?',(rid,name)).fetchone()
        if not old: return jsonify(error='Record not found.'),404
        data=json.loads(old['data'])
        timetable_settings_changed = name == 'SchoolSettings' and _timetable_settings_changed(data, {**data, **patch})
        if name == 'User' and set(patch).intersection({'role','account_status'}) and not is_primary_admin_id(user['id'], c):
            return jsonify(error='Only the Primary Admin can change portal account roles or account status.'),403
        if name == 'User' and str(patch.get('role', data.get('role','user'))).lower() == 'admin' and str(data.get('role','user')).lower() != 'admin' and not is_primary_admin_id(user['id'], c):
            return jsonify(error='Only the Primary Admin can appoint an additional Admin account.'),403
        if name == 'User' and is_primary_admin_email(data.get('email'), c):
            proposed_role=patch.get('role', data.get('role','admin')); proposed_status=patch.get('account_status', data.get('account_status','active'))
            if proposed_role!='admin' or proposed_status!='active': return jsonify(error='The primary school owner cannot be demoted, suspended or deactivated.'),403
            if 'email' in patch and str(patch.get('email','')).lower()!=str(data.get('email','')).lower(): return jsonify(error='The primary owner email must be changed through verified email change.'),403
        if name == 'PortalRequest':
            if set(patch)-{'status','response'}: return jsonify(error='Request ownership and original message cannot be changed.'),403
            if user['role'] not in ('admin','principal','bursar','librarian') and not has_staff_privilege(user,'approve_requests'): return jsonify(error='Only an authorised school-office account may respond to requests.'),403
            if patch.get('status',data.get('status')) not in ('pending','in_progress','resolved','rejected'): return jsonify(error='Invalid request status.'),400
            if 'response' in patch: patch['handled_by']=user.get('full_name') or user.get('email')
        if not can_write(user,name,'update',data): return jsonify(error='You do not have permission to update this record.'),403
        if name == 'Result':
            result_error=result_admin_change_error(c,user['role'],rid,patch)
            if result_error: return jsonify(error=result_error),403
        if name == 'Attendance':
            correction_error=attendance_correction_error(data,patch)
            if correction_error: return jsonify(error=correction_error),403
        data.update(patch)
        if name == 'TimetableEntry':
            timetable_error = _timetable_entry_error(c, data, exclude_id=rid)
            if timetable_error: return jsonify(error=timetable_error),409
        if name == 'SchoolSettings' and timetable_settings_changed:
            settings_error = _timetable_existing_schedule_error(c, data)
            if settings_error: return jsonify(error=settings_error),400
        if name == 'ClassArm' and class_arm_exists(c,data,exclude_id=rid):
            return jsonify(error='That class arm or track already exists.'),409
        if name == 'Result':
            score_error=result_score_error(c,data)
            if score_error: return jsonify(error=score_error),400
            if user['role']=='teacher':
                period_error=teacher_result_period_error(c,data)
                if period_error: return jsonify(error=period_error),409
        if name=='Result' and data.get('status')=='published': return jsonify(error='Report cards must be published through the authorised term-closing archive workflow.'),403
        if name=='Result' and user['role']=='teacher' and not teacher_assignment_allows(user,data,write=True): return jsonify(error='You may only edit results for your assigned subject and class.'),403
        if name=='Result' and user['role']=='teacher' and patch.get('status') not in (None,'submitted','correction'): return jsonify(error='Teachers cannot approve or publish results.'),403
        validation_error = validate_entity(name, data)
        if validation_error: return jsonify(error=validation_error),400
        if name=='Student':
            boarding_error=_boarding_allocation_error(c,data,exclude_id=rid)
            if boarding_error: return jsonify(error=boarding_error),400
        data.update({})
        c.execute('UPDATE records SET data=?,updated_date=? WHERE id=?',(json.dumps(data),now(),rid))
        if name == 'SchoolSettings': sync_school_settings_period(c,data,user)
        if name == 'User':
            c.execute('UPDATE auth_users SET role=?, account_status=?, full_name=COALESCE(?,full_name) WHERE lower(email)=?', (data.get('role','user'), data.get('account_status','active'), data.get('full_name'), str(data.get('email','')).lower()))
    audit(user,f'{name.lower()}_updated',name,rid,{'changed_fields':sorted(k for k in patch if k!='id')})
    if name == 'PortalRequest' and data.get('status') != json.loads(old['data']).get('status'):
        subject = f'School request {data.get("status", "updated").replace("_", " ")}'
        body = data.get('response') or f'Your request about {data.get("subject") or "school matters"} was updated to {data.get("status", "updated")}.'
        notify_email(data.get('student_email'), 'requests', subject, body)
        notify_email(data.get('guardian_email'), 'requests', subject, body)
    if name == 'User' and set(patch).intersection({'role','account_status'}):
        notify_email(data.get('email'), 'operations', 'School portal account updated',
                     f'Your school portal account details were updated. Current role: {data.get("role", "unchanged")}.')
    if name == 'TimetableEntry':
        notify_timetable_entry_change(dict(data, id=rid), 'updated')
    if name == 'SchoolSettings' and timetable_settings_changed:
        notify_timetable_configuration_change()
    return jsonify(dict(data,id=rid,created_date=old['created_date'],updated_date=now()))

@app.delete('/api/entities/<name>/<rid>')
@login_required
def entity_delete(name,rid):
    name=clean_entity(name); user=current_user()
    if name in ('FeeItem','StaffPayment'): return jsonify(error='Financial changes must be submitted through the Principal-approved Bursary workflow.'),403
    if name == 'ClassArm': return jsonify(error='Use the class-arm reassignment workflow before deleting a class arm.'),409
    if not can_write(user,name,'delete'): return jsonify(error='You do not have permission to delete this record.'),403
    with db() as c:
        old=c.execute('SELECT data FROM records WHERE id=? AND entity=?',(rid,name)).fetchone()
        if not old: return jsonify(error='Record not found.'),404
        old_data=json.loads(old['data'])
        if name == 'User':
            email=str(old_data.get('email','')).lower()
            if not is_primary_admin_id(user['id'], c): return jsonify(error='Only the Primary Admin can permanently delete portal accounts.'),403
            if is_primary_admin_email(email, c): return jsonify(error='The primary school owner account cannot be deleted.'),403
            if email == current_user()['email'].lower(): return jsonify(error='You cannot delete the account currently signed in.'),400
            c.execute('DELETE FROM auth_users WHERE lower(email)=?',(email,))
            c.execute('DELETE FROM invite_tokens WHERE record_id=?',(rid,))
        c.execute('DELETE FROM records WHERE id=? AND entity=?',(rid,name))
    audit(user,f'{name.lower()}_deleted',name,rid,{})
    if name == 'TimetableEntry':
        notify_timetable_entry_change(dict(old_data, id=rid), 'removed')
    return '',204

@app.post('/api/users/invite')
@admin_required
def invite_user():
    if not is_primary_admin_id(current_user()['id']): return jsonify(error='Only the Primary Admin can create or assign portal accounts.'),403
    body=request.get_json(silent=True) or {}; email=str(body.get('email','')).strip().lower(); role=str(body.get('role','user'))
    if not email or not re.match(r'^[^@\s]+@[^@\s]+\.[^@\s]+$', email): return jsonify(error='Enter a valid email address.'),400
    allowed={'principal','teacher','bursar','librarian','boarding_staff','school_nurse','student','parent','admin'}
    if role == 'admin' and not is_primary_admin_id(current_user()['id']): return jsonify(error='Only the Primary Admin can appoint an additional Admin account.'),403
    if role not in allowed: return jsonify(error='Invalid portal role.'),400
    with db() as c:
        rows=c.execute("SELECT id,data FROM records WHERE entity='User'").fetchall()
        for r in rows:
            d=json.loads(r['data'])
            if d.get('email','').lower()==email: return jsonify(error='This account already exists. Use Resend invitation in the account list.'),409
        rid=str(uuid.uuid4()); stamp=now()
        c.execute('INSERT INTO records(id,entity,data,created_date,updated_date) VALUES(?,?,?,?,?)',(rid,'User',json.dumps({'email':email,'role':role,'account_status':'pending'}),stamp,stamp))
    delivery=make_invitation(rid,email,role)
    return jsonify(ok=True,account_id=rid,**delivery),201


@app.post('/api/users/<rid>/resend-invite')
@admin_required
def resend_invitation(rid):
    if not is_primary_admin_id(current_user()['id']): return jsonify(error='Only the Primary Admin can resend portal invitations or password-reset links.'),403
    with db() as c:
        row=c.execute("SELECT data FROM records WHERE id=? AND entity='User'",(rid,)).fetchone()
        if not row: return jsonify(error='Portal account not found.'),404
        data=json.loads(row['data']); email=str(data.get('email','')).lower(); role=data.get('role','user')
        existing=c.execute('SELECT id FROM auth_users WHERE lower(email)=?',(email,)).fetchone()
        if existing:
            base=public_base_url()
            if not base:
                return jsonify(ok=False,email_sent=False,invite_url='',email_error='Set the Public application URL in School Settings or PUBLIC_BASE_URL before sending reset links.',mode='password_reset'),503
            token=secrets.token_urlsafe(32); expires=(datetime.now(timezone.utc)+timedelta(hours=1)).isoformat()
            c.execute('DELETE FROM reset_tokens WHERE user_id=?',(existing['id'],))
            c.execute('INSERT INTO reset_tokens(token,user_id,expires_at) VALUES(?,?,?)',(sha256(token.encode()).hexdigest(),existing['id'],expires))
            link=f'{base}/reset-password?token={token}'
            school_name=smtp_config().get('SCHOOL_NAME') or 'Your School'
            body=(f'Dear {data.get("full_name") or "Portal user"},\n\n'
                  f'A password reset was requested for your {school_name} portal account.\n\n'
                  f'Reset your password using this secure link (valid for one hour):\n{link}\n\n'
                  'If you did not request this change, ignore this email. Your password will not change unless the link is used.\n\n'
                  'Kind regards,\nThe School Administration')
            sent,error=send_mail(email,f'{school_name} portal password reset',body,'Reset your password')
            return jsonify(ok=True,email_sent=sent,invite_url=link,email_error=error,mode='password_reset')
    return jsonify(ok=True,**make_invitation(rid,email,role),mode='invitation')


@app.delete('/api/users/<rid>')
@admin_required
def delete_portal_account(rid):
    if not is_primary_admin_id(current_user()['id']): return jsonify(error='Only the Primary Admin can permanently delete portal accounts.'),403
    with db() as c:
        row=c.execute("SELECT data FROM records WHERE id=? AND entity='User'",(rid,)).fetchone()
        if not row: return jsonify(error='Portal account not found.'),404
        email=str(json.loads(row['data']).get('email','')).lower()
        if is_primary_admin_email(email, c): return jsonify(error='The primary school owner account cannot be deleted.'),403
        if email == current_user()['email'].lower(): return jsonify(error='You cannot delete the account currently signed in.'),400
        c.execute('DELETE FROM invite_tokens WHERE record_id=?',(rid,))
        c.execute("DELETE FROM records WHERE id=? AND entity='User'",(rid,))
        c.execute('DELETE FROM auth_users WHERE lower(email)=?',(email,))
    return jsonify(ok=True)


@app.post('/api/requests/<rid>/respond')
@role_required('admin','principal','bursar','librarian')
def portal_request_respond(rid):
    body=request.get_json(silent=True) or {}; response=str(body.get('response') or '').strip(); status=str(body.get('status') or 'in_progress')
    if status not in ('pending','in_progress','resolved','rejected'): return jsonify(error='Invalid request status.'),400
    if len(response)>5000: return jsonify(error='Response must be 5,000 characters or fewer.'),400
    if status in ('resolved','rejected') and not response and not str(body.get('note') or '').strip():
        return jsonify(error='Provide a response or explanation before closing or rejecting a request.'),400
    with db() as c:
        row=c.execute("SELECT data FROM records WHERE id=? AND entity='PortalRequest'",(rid,)).fetchone()
        if not row: return jsonify(error='Request not found.'),404
        data=json.loads(row['data']); data.update(response=response,status=status,handled_by=current_user().get('full_name') or current_user().get('email'))
        c.execute("UPDATE records SET data=?,updated_date=? WHERE id=? AND entity='PortalRequest'",(json.dumps(data),now(),rid))
    audit(current_user(),'portal_request_'+status,'PortalRequest',rid,{'status':status})
    return jsonify(ok=True,request={**data,'id':rid,'updated_date':now()})

@app.post('/api/files/upload')
@login_required
def upload_file():
    f=request.files.get('file')
    if not f: return jsonify(error='No file selected.'),400
    name=secure_filename(f.filename or 'upload')
    if not name or name in ('.','..'): return jsonify(error='Invalid filename.'),400
    allowed={'png','jpg','jpeg','gif','webp','pdf','doc','docx','xls','xlsx','ppt','pptx','txt','csv'}
    ext=name.rsplit('.',1)[-1].lower() if '.' in name else ''
    if ext not in allowed: return jsonify(error='Unsupported file type. Allowed: images, PDF, Office documents, TXT and CSV.'),400
    extension=f'.{ext}'
    if not upload_content_matches(f,extension):
        return jsonify(error='The uploaded file content does not match its file type.'),400
    stored=f'{uuid.uuid4().hex}{extension}'
    storage_error=persist_uploaded_file(f,stored,mimetypes.guess_type(stored)[0])
    if storage_error: return storage_error
    uri=f'/uploads/{stored}'
    return jsonify(file_uri=uri,file_url=uri)

@app.get('/api/files/signed')
@login_required
def signed_file():
    uri=request.args.get('uri','')
    if not uri.startswith('/uploads/'): return jsonify(error='Invalid file reference.'),400
    return jsonify(signed_url=uri)


@app.route('/api/fee-payment-submissions', methods=['GET','POST'])
@login_required
def fee_payment_submissions():
    user=current_user()
    if request.method=='GET':
        with db() as c:
            if user['role'] in ('admin','principal','bursar'):
                rows=c.execute('SELECT * FROM fee_payment_submissions ORDER BY submitted_at DESC').fetchall()
            else:
                student_ids={str(student.get('_record_id') or student.get('id') or '') for student in linked_students(user)}
                rows=c.execute('SELECT * FROM fee_payment_submissions WHERE submitted_by=? OR student_id IN ('+','.join('?' for _ in student_ids)+') ORDER BY submitted_at DESC',(user['id'],*student_ids)).fetchall() if student_ids else c.execute('SELECT * FROM fee_payment_submissions WHERE submitted_by=? ORDER BY submitted_at DESC',(user['id'],)).fetchall()
        return jsonify([dict(row) for row in rows])
    if user['role'] not in ('student','parent'):
        return jsonify(error='Only a student or linked parent may submit a fee receipt.'),403
    body=request.get_json(silent=True) or {}; student_id=str(body.get('student_id') or ''); receipt_uri=str(body.get('receipt_uri') or '')
    fee_id=str(body.get('fee_id') or ''); fee_category=str(body.get('fee_category') or '')
    try: amount=float(body.get('amount'))
    except (TypeError,ValueError): return jsonify(error='Enter a valid payment amount.'),400
    if amount<=0 or not student_id or not receipt_uri.startswith('/uploads/') or fee_category not in ('school_fee','other_fee'):
        return jsonify(error='Student, fee selection, positive amount, and uploaded bank receipt are required.'),400
    linked=linked_students(user)
    student=next((item for item in linked if str(item.get('_record_id') or item.get('id') or '')==student_id),None)
    if not student: return jsonify(error='You may only submit receipts for your own linked student record.'),403
    with db() as c:
        settings_row=c.execute("SELECT data FROM records WHERE entity='SchoolSettings' ORDER BY updated_date DESC LIMIT 1").fetchone()
        settings=json.loads(settings_row['data']) if settings_row else {}
        session_name=str(body.get('session') or settings.get('session') or '')
        term_name=str(body.get('term') or settings.get('term') or '')
        if fee_category=='school_fee':
            if fee_id!='school_fees': return jsonify(error='Choose the School fees bundle, not an individual component.'),400
            school_balance=school_fee_balance(c,student,session_name,term_name)
            expected=school_balance['billed']
            fee_name='School fees'
            fee_rows=fee_items_for_student(c,student,session_name,term_name,'school_fee')
            installments_allowed=bool(fee_rows) and all(fee.get('installments_allowed') is True for fee in fee_rows)
            penalty=0
        else:
            fee=next((item for item in fee_items_for_student(c,student,session_name,term_name,'other_fee') if item['id']==fee_id),None)
            if not fee: return jsonify(error='The selected fee is not available for this student and term.'),404
            expected=float(fee.get('amount') or 0)
            fee_name=str(fee.get('name') or 'Other fee')
            penalty=0
            deadline=str(fee.get('deadline') or '')
            if deadline and datetime.now().date().isoformat()>deadline:
                if fee.get('penalty_type')=='extra_fee': penalty=float(fee.get('penalty_amount') or 0)
            expected+=penalty
            installments_allowed=fee.get('installments_allowed') is True
        payment_check={'student_id':student_id,'fee_id':fee_id,'fee_category':fee_category,'amount':amount,'session':session_name,'term':term_name}
        fee_error=payment_fee_error(c,payment_check)
        if fee_error: return jsonify(error=fee_error),400
        sid=str(uuid.uuid4()); stamp=now()
        c.execute('INSERT INTO fee_payment_submissions(id,student_id,student_name,amount,paid_on,reference,receipt_uri,session,term,submitted_by,submitted_at,fee_id,fee_name,fee_category,class_arm_name,admission_no) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)',(sid,student_id,str(student.get('full_name') or ''),amount,str(body.get('paid_on') or stamp[:10]),str(body.get('reference') or ''),receipt_uri,session_name,term_name,user['id'],stamp,fee_id,fee_name,fee_category,str(student.get('class_arm_name') or ''),str(student.get('admission_no') or '')))
    audit(user,'fee_payment_submitted','fee_payment_submission',sid,{'student_id':student_id,'amount':amount,'fee_id':fee_id,'fee_category':fee_category})
    notify_roles(('bursar',), 'finance', 'Fee receipt awaiting Bursary review',
                 f'A fee-transfer receipt for {student.get("full_name") or "a student"} was submitted. Review it in Bursary → Fee receipt approvals.',
                 exclude_user_id=user['id'], action_label='Review payment', action_url='/bursary/receipts')
    return jsonify(id=sid,status='pending'),201


@app.post('/api/fee-payment-submissions/<rid>/decision')
@role_required('bursar')
def fee_payment_submission_decision(rid):
    body=request.get_json(silent=True) or {}; decision=str(body.get('decision') or ''); user=current_user()
    if decision not in ('approved','rejected'): return jsonify(error='Decision must be approved or rejected.'),400
    with db() as c:
        row=c.execute('SELECT * FROM fee_payment_submissions WHERE id=?',(rid,)).fetchone()
        if not row: return jsonify(error='Payment receipt submission not found.'),404
        if row['status']!='pending': return jsonify(error='This receipt has already been reviewed.'),409
        payment_id=None
        if decision=='approved':
            student_row=c.execute("SELECT data FROM records WHERE id=? AND entity='Student'",(row['student_id'],)).fetchone()
            student=json.loads(student_row['data']) if student_row else {}
            payment_id=str(uuid.uuid4()); stamp=now()
            payment={
                'student_id':row['student_id'],'student_name':row['student_name'],'student_email':student.get('user_email') or student.get('student_email') or '',
                'guardian_email':student.get('guardian_email',''),'admission_no':student.get('admission_no',''),
                'class_arm_name':row['class_arm_name'] or student.get('class_arm_name',''),'track':student.get('track',''),
                'fee_id':row['fee_id'],'fee_name':row['fee_name'],'fee_category':row['fee_category'],
                'amount':row['amount'],'method':'Transfer',
                'reference':row['reference'],'session':row['session'],'term':row['term'],'paid_on':row['paid_on'],
                'type':'payment','receipt_no':f"RCPT-{datetime.now().strftime('%Y%m%d')}-{rid[:6].upper()}",
                'note':f"Parent/student receipt approved: {row['receipt_uri']}",'recorded_by':user['full_name'] or user['email'],
                '_ignore_submission_id':rid,
            }
            fee_error=payment_fee_error(c,payment)
            if fee_error:
                return jsonify(error='The submitted receipt can no longer be approved: '+fee_error),409
            payment.pop('_ignore_submission_id',None)
            c.execute('INSERT INTO records(id,entity,data,created_date,updated_date) VALUES(?,?,?,?,?)',(payment_id,'Payment',json.dumps(payment),stamp,stamp))
        c.execute('UPDATE fee_payment_submissions SET status=?,reviewed_by=?,reviewed_at=?,decision_note=?,payment_record_id=? WHERE id=?',(decision,user['id'],now(),str(body.get('note') or ''),payment_id,rid))
    audit(current_user(),'fee_payment_'+decision,'fee_payment_submission',rid,{'payment_record_id':payment_id})
    if decision == 'rejected':
        notify_payment_contacts({
            'student_id': row['student_id'],
            'student_name': row['student_name'],
            'amount': row['amount'],
            'fee_name': row['fee_name'],
            'reference': row['reference'],
            'session': row['session'],
            'term': row['term'],
        }, outcome='rejected', decision_note=str(body.get('note') or ''))
    if decision == 'approved' and payment_id:
        with db() as c:
            payment_row=c.execute("SELECT data FROM records WHERE id=? AND entity='Payment'",(payment_id,)).fetchone()
        if payment_row:
            notify_payment_contacts(dict(json.loads(payment_row['data']), id=payment_id))
    return jsonify(ok=True,status=decision,payment_record_id=payment_id)


def _paystack_request(path, payload=None):
    config = _read_paystack_config()
    secret = config['secret_key'] if config else ''
    if not secret: raise RuntimeError('Paystack is not configured. A Bursary user must set it up in the Bursary portal.')
    data=json.dumps(payload).encode() if payload is not None else None
    req=urllib.request.Request('https://api.paystack.co'+path,data=data,headers={'Authorization':'Bearer '+secret,'Content-Type':'application/json'},method='POST' if data is not None else 'GET')
    try:
        with urllib.request.urlopen(req,timeout=25) as response: result=json.loads(response.read().decode())
    except urllib.error.HTTPError as exc:
        raise RuntimeError('Paystack request failed: '+exc.read().decode(errors='replace')[:500])
    except Exception as exc:
        raise RuntimeError('Could not reach Paystack: '+str(exc))
    if not result.get('status'): raise RuntimeError(result.get('message') or 'Paystack did not accept the request.')
    return result.get('data') or {}


@app.get('/api/payments/paystack/status')
@login_required
def paystack_status():
    try:
        config = _read_paystack_config()
    except RuntimeError as exc:
        return jsonify(error=str(exc)), 503
    return jsonify(configured=bool(config and config.get('secret_key')))


@app.get('/api/bursary/paystack/config')
@role_required('bursar')
def bursary_paystack_config():
    try:
        config = _read_paystack_config()
    except RuntimeError as exc:
        return jsonify(error=str(exc)), 503
    return jsonify(
        configured=bool(config),
        mode=config['key_mode'] if config else None,
        updated_at=config['updated_at'] if config else None,
    )


@app.put('/api/bursary/paystack/config')
@role_required('bursar')
def bursary_paystack_config_update():
    body = request.get_json(silent=True) or {}
    secret = body.get('secret_key')
    if not isinstance(secret, str):
        return jsonify(error='Enter a Paystack secret key.'), 400
    secret = secret.strip()
    match = re.fullmatch(r'sk_(test|live)_([A-Za-z0-9]{16,})', secret)
    if not match:
        return jsonify(error='Enter a valid Paystack test or live secret key.'), 400
    mode = match.group(1)
    encrypted = _paystack_config_cipher().encrypt(secret.encode()).decode()
    stamp = now()
    user = current_user()
    with db() as c:
        c.execute(
            'INSERT INTO paystack_config(id,secret_encrypted,key_mode,updated_at,updated_by) VALUES(1,?,?,?,?) '
            'ON CONFLICT(id) DO UPDATE SET secret_encrypted=excluded.secret_encrypted,key_mode=excluded.key_mode,updated_at=excluded.updated_at,updated_by=excluded.updated_by',
            (encrypted, mode, stamp, user['id']),
        )
    audit(user, 'paystack_key_updated', 'payment_gateway', 'paystack', {'mode': mode})
    return jsonify(ok=True, configured=True, mode=mode, updated_at=stamp)


@app.delete('/api/bursary/paystack/config')
@role_required('bursar')
def bursary_paystack_config_delete():
    with db() as c:
        pending = c.execute("SELECT 1 FROM paystack_transactions WHERE status='pending' LIMIT 1").fetchone()
        if pending:
            return jsonify(error='Resolve pending Paystack payments before removing the key.'), 409
        c.execute('DELETE FROM paystack_config WHERE id=1')
    audit(current_user(), 'paystack_key_removed', 'payment_gateway', 'paystack')
    return jsonify(ok=True, configured=False)


def _paystack_fee_for_student(conn, student, fee_id, session_name, term_name):
    if fee_id=='school_fees':
        items=fee_items_for_student(conn,student,session_name,term_name,'school_fee')
        return sum(float(item.get('amount') or 0) for item in items),'School fees','school_fee'
    fee=next((item for item in fee_items_for_student(conn,student,session_name,term_name,'other_fee') if item['id']==fee_id),None)
    if not fee: raise ValueError('The selected fee is not available for this student and term.')
    amount=float(fee.get('amount') or 0)
    deadline=str(fee.get('deadline') or '')
    if deadline and datetime.now().date().isoformat()>deadline and fee.get('penalty_type')=='extra_fee': amount+=float(fee.get('penalty_amount') or 0)
    return amount,str(fee.get('name') or 'Other fee'),'other_fee'


@app.post('/api/payments/paystack/initialize')
@login_required
def paystack_initialize():
    user=current_user()
    if user['role'] not in ('student','parent'): return jsonify(error='Only students and linked parents may initiate student fee payments.'),403
    body=request.get_json(silent=True) or {}; student_id=str(body.get('student_id') or ''); fee_id=str(body.get('fee_id') or '')
    student=next((item for item in linked_students(user) if str(item.get('_record_id') or item.get('id') or '')==student_id),None)
    if not student: return jsonify(error='You may only pay fees for a student linked to your account.'),403
    callback_path=str(body.get('callback_path') or '/')
    if not callback_path.startswith('/') or callback_path.startswith('//') or '\\' in callback_path: callback_path='/'
    try:
        if not _read_paystack_config():
            return jsonify(error='Paystack is not set up by the Bursary yet.'),503
        with db() as c:
            setting_row=c.execute("SELECT data FROM records WHERE entity='SchoolSettings' ORDER BY updated_date DESC LIMIT 1").fetchone()
            settings=json.loads(setting_row['data']) if setting_row else {}
            session_name=str(body.get('session') or settings.get('session') or '')
            term_name=str(body.get('term') or settings.get('term') or '')
            if fee_id.startswith('tutoring:'):
                if user.get('role') not in ('parent','student'): return jsonify(error='A parent or authorised guardian must pay for tutoring.'),403
                tutoring_parts=fee_id.split(':')
                tutoring_request_id=tutoring_parts[1] if len(tutoring_parts)>1 else ''
                tutoring_request=next((item for item in _tutoring_records('TutoringRequest') if item.get('id')==tutoring_request_id),None)
                if not tutoring_request or tutoring_request.get('status')!='accepted': return jsonify(error='The tutoring quotation must be accepted before online payment.'),400
                if str(tutoring_request.get('student_id') or '')!=student_id: return jsonify(error='This tutoring payment is not linked to the selected student.'),403
                tutoring_quote=tutoring_request.get('quotation') or {}
                tutoring_lesson_number=int(tutoring_parts[2]) if len(tutoring_parts)>2 else 0
                tutoring_per_lesson=str(tutoring_quote.get('payment_arrangement') or 'package_upfront')=='per_lesson'
                if tutoring_per_lesson and not 1 <= tutoring_lesson_number <= max(1,int(tutoring_quote.get('number_of_lessons') or 1)): return jsonify(error='Choose a valid lesson number for payment.'),400
                if not tutoring_per_lesson: tutoring_lesson_number=0
                tutoring_payment=next((item for item in _tutoring_records('TutoringPayment') if item.get('request_id')==tutoring_request_id and int(item.get('lesson_number') or 0)==tutoring_lesson_number and item.get('status') not in ('failed','declined','refunded')),None)
                if tutoring_payment and tutoring_payment.get('status') in ('paid','pending_verification'): return jsonify(error='A payment for this tutoring package or lesson is already recorded.'),409
                duration_match=re.search(r'(\d+)',str(tutoring_quote.get('lesson_duration') or '60')); duration_hours=(int(duration_match.group(1)) if duration_match else 60)/60
                unit_multiplier=duration_hours if tutoring_quote.get('price_unit')=='per_hour' else 1
                if tutoring_per_lesson:
                    fee_total=float(tutoring_quote.get('teaching_fee') or 0)*unit_multiplier
                    if tutoring_lesson_number==1: fee_total+=float(tutoring_quote.get('transportation_fee') or 0)
                    fee_id=f'tutoring:{tutoring_request_id}:{tutoring_lesson_number}'
                else:
                    fee_total=float(tutoring_quote.get('total') or 0)
                    fee_id=f'tutoring:{tutoring_request_id}'
                fee_name='Tutoring: '+str(tutoring_request.get('subject') or 'Lesson')
                category='tutoring'
            else:
                if not session_name or not term_name: return jsonify(error='The current academic session and term must be configured before accepting payments.'),400
                fee_total,fee_name,category=_paystack_fee_for_student(c,student,fee_id,session_name,term_name)
            if fee_total<=0: return jsonify(error='There is no payable amount configured for this fee.'),400
            pending=c.execute("SELECT reference,gateway_response FROM paystack_transactions WHERE student_id=? AND fee_id=? AND session=? AND term=? AND status='pending' AND created_at>? ORDER BY created_at DESC LIMIT 1",(student_id,fee_id,session_name,term_name,(datetime.now(timezone.utc)-timedelta(hours=2)).isoformat())).fetchone()
            if pending:
                saved=json.loads(pending['gateway_response'] or '{}')
                if saved.get('authorization_url'): return jsonify(ok=True,reference=pending['reference'],authorization_url=saved['authorization_url'],resumed=True)
                return jsonify(error='A payment attempt is already pending. Please refresh your payment history or contact the Bursary before starting another payment.'),409
            try: amount=float(body.get('amount',fee_total))
            except (TypeError,ValueError): return jsonify(error='Enter a valid payment amount.'),400
            if category != 'tutoring':
                payment_check={'student_id':student_id,'fee_id':fee_id,'fee_category':category,'amount':amount,'session':session_name,'term':term_name}
                fee_error=payment_fee_error(c,payment_check)
                if fee_error: return jsonify(error=fee_error),400
            manual_pending=c.execute("SELECT id FROM fee_payment_submissions WHERE student_id=? AND session=? AND term=? AND status IN ('pending','approved') AND ((?='school_fees' AND fee_category='school_fee') OR (?<>'school_fees' AND fee_id=?)) LIMIT 1",(student_id,session_name,term_name,fee_id,fee_id,fee_id)).fetchone()
            if category != 'tutoring' and manual_pending: return jsonify(error='A bank-transfer receipt for this fee is already pending or approved. Check payment history before starting another payment.'),409
            reference='SCH-'+uuid.uuid4().hex.upper(); amount_kobo=int(round(amount*100))
            base=public_base_url()
            if not base: return jsonify(error='Set the Public application URL before starting an online payment.'),503
            callback_url=base+callback_path+'?paystack_return=1'
            student_email=student.get('user_email') or student.get('student_email') or user.get('email') or ''
            metadata={'student_id':student_id,'student_name':student.get('full_name',''),'admission_no':student.get('admission_no',''),'fee_id':fee_id,'fee_name':fee_name,'fee_category':category,'tutoring_request_id':tutoring_request_id if category == 'tutoring' else '', 'session':session_name,'term':term_name,'initiated_by':user['id']}
        gateway=_paystack_request('/transaction/initialize',{'email':student_email,'amount':amount_kobo,'currency':'NGN','reference':reference,'callback_url':callback_url,'metadata':metadata})
        with db() as c:
            c.execute('INSERT INTO paystack_transactions(id,reference,student_id,fee_id,fee_name,amount_kobo,session,term,initiated_by,status,gateway_response,created_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)',(str(uuid.uuid4()),reference,student_id,fee_id,fee_name,amount_kobo,session_name,term_name,user['id'],'pending',json.dumps({'authorization_url':gateway.get('authorization_url')}),now()))
        audit(user,'paystack_payment_initialized','payment',reference,{'student_id':student_id,'amount':amount})
        return jsonify(ok=True,reference=reference,authorization_url=gateway.get('authorization_url'))
    except ValueError as exc: return jsonify(error=str(exc)),400
    except RuntimeError as exc: return jsonify(error=str(exc)),503


def _verify_paystack_reference(reference):
    with db() as c:
        transaction=c.execute('SELECT * FROM paystack_transactions WHERE reference=?',(reference,)).fetchone()
        if not transaction: return None,('Payment reference was not found.',404)
        if transaction['status']=='success': return dict(transaction),None
    try: gateway=_paystack_request('/transaction/verify/'+quote(reference,safe=''))
    except RuntimeError as exc: return None,(str(exc),503)
    if gateway.get('status')!='success':
        with db() as c: c.execute("UPDATE paystack_transactions SET status='failed',gateway_response=?,verified_at=? WHERE reference=? AND status='pending'",(json.dumps({'status':gateway.get('status'),'gateway_response':gateway.get('gateway_response')}),now(),reference))
        return None,('Paystack has not confirmed a successful payment.',400)
    with db() as c:
        lock_clause=' FOR UPDATE' if uses_postgres() else ''
        row=c.execute('SELECT * FROM paystack_transactions WHERE reference=?'+lock_clause,(reference,)).fetchone()
        if not row: return None,('Payment reference was not found.',404)
        if row['status']=='success': return dict(row),None
        if str(gateway.get('reference') or '')!=reference: return None,('The verified payment reference does not match the school transaction.',409)
        if int(gateway.get('amount') or 0)!=int(row['amount_kobo']) or str(gateway.get('currency') or '').upper()!='NGN': return None,('The verified amount or currency does not match the school invoice.',409)
        if str(row['fee_id']).startswith('tutoring:'):
            tutoring_parts=str(row['fee_id']).split(':')
            tutoring_request_id=tutoring_parts[1]
            tutoring_lesson_number=int(tutoring_parts[2]) if len(tutoring_parts)>2 else 0
            tutoring_request_row=c.execute(
                "SELECT data FROM records WHERE id=? AND entity='TutoringRequest'",
                (tutoring_request_id,),
            ).fetchone()
            if not tutoring_request_row: return None,('The tutoring booking linked to this payment no longer exists.',404)
            tutoring_request=json.loads(tutoring_request_row['data'])
            teacher_email=str(tutoring_request.get('teacher_email') or '').strip().lower()
            _lock_tutoring_records(c,(f'payout-teacher:{teacher_email}',))
            tutoring_rows=c.execute("SELECT id,data FROM records WHERE entity='TutoringPayment' AND json_extract(data,'$.request_id')=? ORDER BY created_date DESC",(tutoring_request_id,)).fetchall()
            matching_tutoring_payment=next((
                item for item in tutoring_rows
                if int(json.loads(item['data']).get('lesson_number') or 0)==tutoring_lesson_number
                and json.loads(item['data']).get('status')=='pending_verification'
            ),None)
            if matching_tutoring_payment:
                tutoring_payment_id=matching_tutoring_payment['id']; tutoring_payment=json.loads(matching_tutoring_payment['data'])
                tutoring_payment.update(status='paid',payment_method='paystack',reference=reference,gateway_verified=True,verified_at=now(),paid_at=str(gateway.get('paid_at') or now()),amount_paid=row['amount_kobo']/100,outstanding_amount=0)
                c.execute('UPDATE records SET data=?,updated_date=? WHERE id=?',(json.dumps(tutoring_payment),now(),tutoring_payment_id))
            else:
                quotation=tutoring_request.get('quotation') or {}; total=row['amount_kobo']/100
                payment_arrangement=str(quotation.get('payment_arrangement') or 'package_upfront')
                duration_match=re.search(r'(\d+)',str(quotation.get('lesson_duration') or '60')); duration_hours=(int(duration_match.group(1)) if duration_match else 60)/60
                unit_multiplier=duration_hours if quotation.get('price_unit')=='per_hour' else 1
                commission=float(tutoring_request.get('commission_percent_snapshot',_tutoring_settings().get('tutoring_default_commission_percent') or 0))
                commission_base=float(quotation.get('teaching_fee') or total)*unit_multiplier*(1 if payment_arrangement=='per_lesson' else int(quotation.get('number_of_lessons') or 1))
                commission_amount=round(commission_base*commission/100,2)
                tutoring_payment={'request_id':tutoring_request_id,'lesson_number':tutoring_lesson_number,'payment_arrangement':payment_arrangement,'student_id':row['student_id'],'student_name':tutoring_request.get('student_name'),'guardian_email':tutoring_request.get('guardian_email'),'teacher_email':tutoring_request.get('teacher_email'),'tutor_name':tutoring_request.get('tutor_name'),'subject':tutoring_request.get('subject'),'amount':total,'amount_required':total,'amount_paid':total,'outstanding_amount':0,'commission_percent':commission,'commission_amount':commission_amount,'tutor_earnings':round(total-commission_amount,2),'status':'paid','payment_method':'paystack','reference':reference,'gateway_verified':True,'verified_at':now(),'paid_at':str(gateway.get('paid_at') or now())}
                tutoring_payment_id=str(uuid.uuid4()); stamp=now()
                c.execute('INSERT INTO records(id,entity,data,created_date,updated_date) VALUES(?,?,?,?,?)',(tutoring_payment_id,'TutoringPayment',json.dumps(tutoring_payment),stamp,stamp))
            c.execute("UPDATE paystack_transactions SET status='success',payment_record_id=?,gateway_response=?,verified_at=? WHERE reference=?",(tutoring_payment_id,json.dumps({'status':gateway.get('status'),'channel':gateway.get('channel'),'paid_at':gateway.get('paid_at')}),now(),reference))
            result=dict(c.execute('SELECT * FROM paystack_transactions WHERE reference=?',(reference,)).fetchone())
            duplicate=None; payment_id=tutoring_payment_id
        else:
            duplicate=c.execute("SELECT id FROM records WHERE entity='Payment' AND json_extract(data,'$.reference')=? LIMIT 1",(reference,)).fetchone()
            payment_id=duplicate['id'] if duplicate else str(uuid.uuid4())
            if not duplicate:
                student_row=c.execute("SELECT data FROM records WHERE entity='Student' AND id=?",(row['student_id'],)).fetchone()
                student=json.loads(student_row['data']) if student_row else {}; stamp=now()
                fee_error=payment_fee_error(c,{'student_id':row['student_id'],'fee_id':row['fee_id'],'fee_category':'school_fee' if row['fee_id']=='school_fees' else 'other_fee','amount':row['amount_kobo']/100,'session':row['session'],'term':row['term'],'_ignore_paystack_reference':reference})
                if fee_error: return None,('The verified payment cannot be applied to the current fee balance: '+fee_error,409)
                payment={'student_id':row['student_id'],'student_name':student.get('full_name') or '','student_email':student.get('user_email') or student.get('student_email') or '', 'guardian_email':student.get('guardian_email') or '', 'admission_no':student.get('admission_no') or '', 'class_arm_name':student.get('class_arm_name') or student.get('level') or '', 'amount':row['amount_kobo']/100,'paid_on':str(gateway.get('paid_at') or stamp)[:10],'method':'Paystack online','reference':reference,'session':row['session'],'term':row['term'],'fee_id':row['fee_id'],'fee_name':row['fee_name'],'fee_category':'school_fee' if row['fee_id']=='school_fees' else 'other_fee','type':'payment','receipt_no':'RCPT-'+datetime.now().strftime('%Y%m%d')+'-'+reference[-8:],'note':'Verified automatically through Paystack.','recorded_by':'Paystack'}
                c.execute('INSERT INTO records(id,entity,data,created_date,updated_date) VALUES(?,?,?,?,?)',(payment_id,'Payment',json.dumps(payment),stamp,stamp))
            c.execute("UPDATE paystack_transactions SET status='success',payment_record_id=?,gateway_response=?,verified_at=? WHERE reference=?",(payment_id,json.dumps({'status':gateway.get('status'),'channel':gateway.get('channel'),'paid_at':gateway.get('paid_at')}),now(),reference))
            result=dict(c.execute('SELECT * FROM paystack_transactions WHERE reference=?',(reference,)).fetchone())
    audit({'id':result['initiated_by'],'role':'system','email':'paystack'},'paystack_payment_verified','payment',reference,{'payment_record_id':payment_id,'amount':result['amount_kobo']/100})
    if not duplicate and not str(result.get('fee_id') or '').startswith('tutoring:'):
        with db() as c:
            payment_row=c.execute("SELECT data FROM records WHERE id=? AND entity='Payment'",(payment_id,)).fetchone()
        if payment_row:
            notify_payment_contacts(dict(json.loads(payment_row['data']), id=payment_id))
    elif str(result.get('fee_id') or '').startswith('tutoring:'):
        with db() as c:
            tutoring_row=c.execute("SELECT data FROM records WHERE id=? AND entity='TutoringPayment'",(payment_id,)).fetchone()
        tutoring_payment=json.loads(tutoring_row['data']) if tutoring_row else {}
        for recipient in {tutoring_payment.get('guardian_email'), tutoring_payment.get('teacher_email')} - {None, ''}:
            _safe_tutoring_notification(notify_email, recipient, 'tutoring', 'Tutoring payment successful', 'A tutoring payment was verified successfully.')
    return result,None


@app.post('/api/payments/paystack/verify')
@login_required
def paystack_verify():
    user=current_user(); reference=str((request.get_json(silent=True) or {}).get('reference') or '').strip()
    if not reference: return jsonify(error='Payment reference is required.'),400
    with db() as c:
        pending=c.execute('SELECT student_id FROM paystack_transactions WHERE reference=?',(reference,)).fetchone()
    if not pending: return jsonify(error='Payment reference was not found.'),404
    if user['role'] not in ('admin','principal','bursar'):
        allowed={str(item.get('_record_id') or item.get('id') or '') for item in linked_students(user)}
        if str(pending['student_id']) not in allowed: return jsonify(error='You cannot access this payment.'),403
    result,error=_verify_paystack_reference(reference)
    if error: return jsonify(error=error[0]),error[1]
    return jsonify(ok=True,status=result['status'],payment_record_id=result.get('payment_record_id'),message='Payment verified and recorded successfully.')


@app.post('/api/payments/paystack/webhook')
def paystack_webhook():
    try:
        config = _read_paystack_config()
    except RuntimeError as exc:
        return jsonify(error=str(exc)), 503
    secret = config['secret_key'] if config else ''
    if not secret: return jsonify(error='Payment gateway is not configured by the Bursary.'),503
    signature=request.headers.get('x-paystack-signature',''); expected=hmac.new(secret.encode(),request.get_data(),sha256).hexdigest()
    if not signature or not hmac.compare_digest(signature,expected): return jsonify(error='Invalid webhook signature.'),401
    event=request.get_json(silent=True) or {}
    if event.get('event')=='charge.success':
        reference=str((event.get('data') or {}).get('reference') or '')
        if reference:
            result,error=_verify_paystack_reference(reference)
            if error: return jsonify(error=error[0]),error[1]
    return jsonify(ok=True)


@app.get('/api/bursary/paystack/transactions')
@role_required('bursar')
def bursary_paystack_transactions():
    status = str(request.args.get('status') or 'all').strip().lower()
    query = str(request.args.get('query') or '').strip()
    if status not in ('all', 'pending', 'success', 'failed'):
        return jsonify(error='Choose a valid Paystack transaction status.'), 400
    try:
        limit = min(max(int(request.args.get('limit') or 100), 1), 200)
    except (TypeError, ValueError):
        return jsonify(error='Enter a valid transaction limit.'), 400
    conditions = []
    params = []
    if status != 'all':
        conditions.append('status=?')
        params.append(status)
    if query:
        conditions.append('reference LIKE ?')
        params.append('%' + query + '%')
    sql = (
        'SELECT id,reference,student_id,fee_id,fee_name,amount_kobo,session,term,status,'
        'payment_record_id,created_at,verified_at FROM paystack_transactions'
    )
    if conditions:
        sql += ' WHERE ' + ' AND '.join(conditions)
    sql += ' ORDER BY created_at DESC LIMIT ?'
    params.append(limit)
    with db() as c:
        rows = c.execute(sql, tuple(params)).fetchall()
        transactions = []
        for row in rows:
            student_row = c.execute(
                "SELECT data FROM records WHERE id=? AND entity='Student'",
                (row['student_id'],),
            ).fetchone()
            student = json.loads(student_row['data']) if student_row else {}
            transactions.append({
                'id': row['id'],
                'reference': row['reference'],
                'student_id': row['student_id'],
                'student_name': student.get('full_name') or '',
                'admission_no': student.get('admission_no') or '',
                'fee_id': row['fee_id'],
                'fee_name': row['fee_name'],
                'amount': int(row['amount_kobo']) / 100,
                'session': row['session'],
                'term': row['term'],
                'status': row['status'],
                'payment_record_id': row['payment_record_id'],
                'created_at': row['created_at'],
                'verified_at': row['verified_at'],
            })
    return jsonify(transactions=transactions)


@app.post('/api/bursary/paystack/transactions/<reference>/reconcile')
@role_required('bursar')
def bursary_paystack_transaction_reconcile(reference):
    result, error = _verify_paystack_reference(reference)
    if error:
        audit(
            current_user(),
            'paystack_reconciliation_failed',
            'payment',
            reference,
            {'status_code': error[1]},
        )
        return jsonify(error=error[0]), error[1]
    audit(
        current_user(),
        'paystack_reconciliation_completed',
        'payment',
        reference,
        {'status': result['status'], 'payment_record_id': result.get('payment_record_id')},
    )
    return jsonify(
        ok=True,
        status=result['status'],
        payment_record_id=result.get('payment_record_id'),
        message='Paystack verified this payment and the ledger is up to date.',
    )


@app.get('/api/bursary/fee-status')
@role_required('bursar','admin','principal')
def bursary_fee_status():
    session_name=str(request.args.get('session') or ''); term_name=str(request.args.get('term') or '')
    class_arm_id=str(request.args.get('class_arm_id') or ''); fee_id=str(request.args.get('fee_id') or '')
    if not session_name or not term_name or not class_arm_id: return jsonify(error='Session, term and class arm are required.'),400
    with db() as c:
        class_row=c.execute("SELECT data FROM records WHERE id=? AND entity='ClassArm'",(class_arm_id,)).fetchone()
        if not class_row: return jsonify(error='Class arm not found.'),404
        arm=json.loads(class_row['data'])
        students=[]
        for row in c.execute("SELECT id,data FROM records WHERE entity='Student'").fetchall():
            student=json.loads(row['data'])
            if str(student.get('class_arm_id') or '')!=class_arm_id or str(student.get('status','Active')).casefold()!='active': continue
            student['_record_id']=row['id']
            if fee_id=='school_fees':
                balance=school_fee_balance(c,student,session_name,term_name)
                paid=balance['is_paid']; due=balance['billed']; fee_name='School fees'
            else:
                fee=next((item for item in fee_items_for_student(c,student,session_name,term_name) if item['id']==fee_id),None)
                if not fee: return jsonify(error='Fee is not configured for this student/class and term.'),404
                fee_name=str(fee.get('name') or '')
                payments=[]
                for payment_row in c.execute("SELECT data FROM records WHERE entity='Payment'").fetchall():
                    payment=json.loads(payment_row['data'])
                    if payment.get('student_id')==row['id'] and payment.get('fee_id')==fee_id and payment.get('session')==session_name and payment.get('term')==term_name and payment.get('type','payment') not in ('refund','reversal'):
                        payments.append(payment)
                due=float(fee.get('amount') or 0)
                if fee.get('deadline') and datetime.now().date().isoformat()>str(fee['deadline']) and fee.get('penalty_type')=='extra_fee':
                    due+=float(fee.get('penalty_amount') or 0)
                paid=sum(float(payment.get('amount') or 0) for payment in payments)>=due
            students.append({'student_id':row['id'],'student_name':student.get('full_name',''),'admission_no':student.get('admission_no',''),'class_arm_name':student.get('class_arm_name') or arm.get('display_name',''),'fee_name':fee_name,'amount_due':due,'status':'paid' if paid else 'unpaid'})
    return jsonify(session=session_name,term=term_name,class_arm_id=class_arm_id,fee_id=fee_id,students=students)


@app.post('/api/bursary/fee-reminders')
@role_required('bursar','admin','principal')
def bursary_fee_reminders():
    body=request.get_json(silent=True) or {}
    with db() as c:
        settings_row=c.execute("SELECT data FROM records WHERE entity='SchoolSettings' ORDER BY updated_date DESC LIMIT 1").fetchone()
        settings=json.loads(settings_row['data']) if settings_row else {}
        bank_accounts=[dict(row) for row in c.execute("SELECT bank_name,account_name,account_number,purpose,instructions FROM school_payment_accounts WHERE status='active' ORDER BY purpose,bank_name").fetchall()]
        session_name=str(body.get('session') or settings.get('session') or '')
        term_name=str(body.get('term') or settings.get('term') or '')
        if not session_name or not term_name:
            return jsonify(error='Configure the current academic session and term before sending fee reminders.'),400
        students=[]
        for row in c.execute("SELECT id,data FROM records WHERE entity='Student'").fetchall():
            student=json.loads(row['data'])
            if str(student.get('status','Active')).casefold()!='active':
                continue
            student.update(id=row['id'],_record_id=row['id'])
            balances=[]
            school_balance=school_fee_balance(c,student,session_name,term_name)
            school_due=max(school_balance['billed']-school_balance['paid']-school_balance['pending'],0)
            if school_due>0:
                balances.append(('School fees',school_due))
            for fee in fee_items_for_student(c,student,session_name,term_name,'other_fee'):
                fee_id=fee['id']
                due=float(fee.get('amount') or 0)
                deadline=str(fee.get('deadline') or '')
                if deadline and datetime.now().date().isoformat()>deadline and fee.get('penalty_type')=='extra_fee':
                    due+=float(fee.get('penalty_amount') or 0)
                payments=c.execute("SELECT data FROM records WHERE entity='Payment' AND json_extract(data,'$.student_id')=? AND json_extract(data,'$.fee_id')=? AND json_extract(data,'$.session')=? AND json_extract(data,'$.term')=?",(row['id'],fee_id,session_name,term_name)).fetchall()
                paid=0
                for payment_row in payments:
                    payment=json.loads(payment_row['data'])
                    if payment.get('type','payment') not in ('refund','reversal','credit'):
                        paid+=float(payment.get('amount') or 0)
                pending=c.execute("SELECT COALESCE(SUM(amount),0) FROM fee_payment_submissions WHERE student_id=? AND fee_id=? AND session=? AND term=? AND status='pending'",(row['id'],fee_id,session_name,term_name)).fetchone()[0]
                remaining=max(due-paid-float(pending or 0),0)
                if remaining>0:
                    balances.append((str(fee.get('name') or 'Other fee'),remaining))
            if balances:
                students.append((student,balances))

    reminders_sent=0
    recipients_sent=0
    recipients_failed=0
    recipients_skipped=0
    payment_details='\n\nApproved school transfer accounts:\n'+'\n'.join(
        f'{account["bank_name"]} — {account["account_name"]} — {account["account_number"]} ({account["purpose"].replace("_"," ")})'
        + (f'\nInstructions: {account["instructions"]}' if account.get('instructions') else '')
        for account in bank_accounts
    ) if bank_accounts else '\n\nContact the school office or Bursary for approved payment instructions.'
    base = public_base_url()
    portal_url = f'{base}/login' if base else ''
    for student,balances in students:
        total=sum(amount for _,amount in balances)
        lines='\n'.join(f'{name}: NGN {amount:,.2f}' for name,amount in balances)
        body_text=(
            f'Dear Parent/Guardian,\n\n'
            f'This is a fee reminder for {student.get("full_name") or "your child"} for {term_name}, {session_name}.\n\n'
            f'Outstanding fees:\n{lines}\n\nTotal outstanding: NGN {total:,.2f}\n\n'
            f'{payment_details}\n\nPlease sign in to the school portal to view fee records'
            + (f': {portal_url}\n' if portal_url else '.\n')
        )
        contacts={str(student.get(field) or '').strip().lower() for field in ('guardian_email','student_email','user_email')}
        delivered=0
        for email in contacts-{''}:
            sent,error=send_notification_email(email,'finance',f'Fee reminder for {student.get("full_name") or "your child"}',body_text,'View fee records')
            if sent:
                delivered+=1
            elif error is None:
                recipients_skipped+=1
            else:
                recipients_failed+=1
        if delivered:
            reminders_sent+=1
            recipients_sent+=delivered
    return jsonify(ok=True,students_with_balances=len(students),reminders_sent=reminders_sent,
                   recipients_sent=recipients_sent,recipients_failed=recipients_failed,recipients_skipped=recipients_skipped)

@app.get('/uploads/<path:filename>')
def serve_upload(filename):
    user=current_user(); uri='/uploads/'+filename; allowed=False
    with db() as c:
        site_row=c.execute('SELECT content_json FROM public_site_settings WHERE id=1').fetchone()
        if site_row:
            site=json.loads(site_row['content_json'])
            allowed=uri==site.get('hero_image') or uri in site.get('gallery',[])
        settings_row=c.execute("SELECT data FROM records WHERE entity='SchoolSettings' ORDER BY updated_date DESC LIMIT 1").fetchone()
        if settings_row:
            settings=json.loads(settings_row['data'] or '{}')
            allowed = allowed or uri == settings.get('school_logo')
    if allowed:
        return uploaded_file_response(filename)
    if not user: return jsonify(error='Please log in to continue.'),401
    with db() as c:
        for rec in c.execute("SELECT entity,data FROM records").fetchall():
            try: data=json.loads(rec['data'])
            except Exception: continue
            if uri not in (data.get('file_uri'),data.get('photo_url'),data.get('receipt_uri')): continue
            if rec['entity']=='TutoringPayment' and uri==data.get('receipt_uri'):
                if user['role'] in ('admin','bursar'):
                    allowed=True
                elif user['role']=='parent':
                    linked_ids={str(x.get('_record_id') or x.get('id') or '') for x in linked_students(user)}
                    allowed=str(data.get('student_id') or '') in linked_ids and str(data.get('guardian_email') or '').lower()==str(user.get('email') or '').lower()
            elif can_read(user,rec['entity'],data):
                allowed=True
            if allowed: break
        if not allowed:
            docs=c.execute('SELECT * FROM curriculum_documents WHERE file_uri=?',(uri,)).fetchall()
            for doc in docs:
                if user['role'] in ('admin','principal') or (doc['status']=='approved' and user['role']=='teacher' and teacher_has_syllabus_assignment(user,doc['class_key'],doc['subject_id'])):
                    allowed=True; break
        if not allowed:
            receipts=c.execute('SELECT student_id FROM fee_payment_submissions WHERE receipt_uri=?',(uri,)).fetchall()
            if receipts and user['role'] in ('admin','principal','bursar'):
                allowed=True
            elif receipts and user['role'] in ('student','parent'):
                linked_ids={str(x.get('_record_id') or x.get('id') or '') for x in linked_students(user)}
                allowed=any(str(row['student_id']) in linked_ids for row in receipts)
    if not allowed: return jsonify(error='You do not have access to this document.'),403
    return uploaded_file_response(filename)


def uploaded_file_response(filename):
    try:
        content=file_storage.read(filename)
    except FileNotFoundError:
        abort(404)
    except (StorageError,ValueError):
        app.logger.exception('Uploaded file could not be read.')
        return jsonify(error='File storage is temporarily unavailable.'),503
    return send_file(
        io.BytesIO(content),
        mimetype=mimetypes.guess_type(filename)[0] or 'application/octet-stream',
        as_attachment=False,
        download_name=Path(filename).name,
        conditional=False,
    )

@app.get('/register', endpoint='register_page')
def register_page():
    dist = ROOT / 'dist'
    if (dist / 'index.html').is_file():
        return send_from_directory(dist, 'index.html')
    return ('Frontend build is missing. Close the server, run setup.bat, then start.bat.', 503)

@app.get('/reset-password', endpoint='reset_password_page')
def reset_password_page():
    dist = ROOT / 'dist'
    if (dist / 'index.html').is_file():
        return send_from_directory(dist, 'index.html')
    return ('Frontend build is missing. Close the server, run setup.bat, then start.bat.', 503)

@app.get('/')
def index():
    dist=ROOT/'dist'
    if (dist/'index.html').exists(): return send_from_directory(dist,'index.html')
    return ('<h2>School Management System</h2><p>Frontend has not been built yet. Run <code>npm install</code> and <code>npm run build</code>.</p>',200)


@app.get('/healthz')
def health_check():
    try:
        with db() as c:
            c.execute('SELECT 1').fetchone()
    except Exception:
        app.logger.exception('Health check could not access the school database')
        return jsonify(status='unavailable', database='unavailable'), 503
    return jsonify(
        status='ok',
        database='ok',
        database_engine='postgresql' if uses_postgres() else 'sqlite',
        storage=file_storage.mode,
        # SQLite on ephemeral hosting is not durable across instance replacement.
        durable_database=bool(uses_postgres() or os.environ.get('ALLOW_SQLITE_IN_PRODUCTION', '').strip().lower() == 'true'),
    )


@app.get('/api/admin/system-storage')
@login_required
def admin_system_storage():
    user=current_user()
    if user.get('role') not in ('admin','principal'):
        return jsonify(error='You do not have permission to view system storage diagnostics.'),403
    try:
        with db() as c:
            counts=c.execute('SELECT entity,COUNT(*) AS total FROM records GROUP BY entity ORDER BY entity').fetchall()
        return jsonify(
            database_engine='postgresql' if uses_postgres() else 'sqlite',
            durable_database=bool(uses_postgres() or os.environ.get('ALLOW_SQLITE_IN_PRODUCTION','').strip().lower() == 'true'),
            upload_storage=file_storage.mode,
            record_counts={row['entity']:int(row['total']) for row in counts},
            guidance=(None if uses_postgres() else 'This instance is using SQLite. On Render Free, its local filesystem is ephemeral; configure DATABASE_URL to a persistent managed PostgreSQL database such as Neon and redeploy before entering real records.'),
        )
    except Exception:
        app.logger.exception('System storage diagnostics failed')
        return jsonify(error='Storage diagnostics are temporarily unavailable.'),503


@app.get('/api/security/csrf')
def csrf_token():
    token=session.get('_csrf_token')
    if not token:
        token=secrets.token_urlsafe(32)
        session['_csrf_token']=token
    return jsonify(csrf_token=token)


# V5.6 workflow APIs. These endpoints use additive tables and preserve historical rows.
def _user_record_by_id(uid):
    with db() as c:
        row=c.execute("SELECT id,data FROM records WHERE entity='User' AND json_extract(data,'$.email')=(SELECT email FROM auth_users WHERE id=?) LIMIT 1",(uid,)).fetchone()
    if not row: return {}
    try: return json.loads(row['data'])
    except Exception: return {}

def _assigned_classes(user):
    rec=_user_record_by_id(user['id'])
    classes=set(rec.get('assigned_class_arms') or rec.get('class_arms') or [])
    for assignment in _teacher_assignments(user):
        for field in ('class_arm_id','class_arm_name'):
            if assignment.get(field): classes.add(str(assignment[field]))
    return classes


def teacher_has_syllabus_assignment(user, class_key, subject_id):
    with db() as c:
        scope=canonical_class_scope(c,class_key)
        for assignment in _teacher_assignments(user):
            if assignment.get('type')!='subject' or str(assignment.get('subject_id') or '')!=str(subject_id): continue
            if canonical_class_scope(c,assignment.get('class_arm_id') or assignment.get('class_arm_name'))==scope:
                return True
    return False

def _active_term_for(session_id, term_id):
    with db() as c:
        return bool(c.execute('SELECT 1 FROM academic_terms WHERE id=? AND session_id=?',(term_id,session_id)).fetchone())

@app.get('/api/workflows/promotions/mine')
@role_required('student','parent')
def workflow_promotions_mine():
    linked=linked_students(current_user()); ids={str(x.get('_record_id','')) for x in linked}; ids.update(str(x.get('id','')) for x in linked)
    admissions={str(x.get('admission_no','')) for x in linked if x.get('admission_no')}
    with db() as c: rows=c.execute('SELECT * FROM promotion_history ORDER BY promotion_date DESC,created_at DESC LIMIT 1000').fetchall()
    return jsonify([dict(r) for r in rows if r['student_id'] in ids or str(r['admission_number'] or '') in admissions])

@app.get('/api/workflows/promotions')
@role_required('admin','principal','teacher')
def workflow_promotions_list():
    user=current_user(); cls=_assigned_classes(user)
    with db() as c: rows=c.execute('SELECT * FROM promotion_history ORDER BY promotion_date DESC,created_at DESC LIMIT 3000').fetchall()
    out=[dict(r) for r in rows if user['role']!='teacher' or r['to_class'] in cls or r['from_class'] in cls]
    return jsonify(out)

@app.get('/api/workflows/transfers/mine')
@role_required('student','parent')
def workflow_transfers_mine():
    linked = linked_students(current_user())
    ids = {str(student.get('_record_id') or student.get('id') or '') for student in linked}
    admissions = {str(student.get('admission_no') or '') for student in linked if student.get('admission_no')}
    with db() as c:
        rows = c.execute('SELECT * FROM student_transfer_history ORDER BY transfer_date DESC,created_at DESC LIMIT 1000').fetchall()
    return jsonify([dict(row) for row in rows if row['student_id'] in ids or str(row['admission_number'] or '') in admissions])

@app.get('/api/workflows/transfers')
@role_required('admin','principal','teacher')
def workflow_transfers_list():
    user = current_user()
    assigned = _assigned_classes(user)
    with db() as c:
        rows = c.execute('SELECT * FROM student_transfer_history ORDER BY transfer_date DESC,created_at DESC LIMIT 3000').fetchall()
    return jsonify([dict(row) for row in rows if user['role'] != 'teacher' or row['to_class'] in assigned or row['from_class'] in assigned])

@app.post('/api/workflows/promotions')
@role_required('admin')
def workflow_promotion_create():
    b=request.get_json(silent=True) or {}; required=('student_id','student_name','to_class','session_id','promotion_date')
    if any(not str(b.get(k,'')).strip() for k in required): return jsonify(error='Student, destination class, session and promotion date are required.'),400
    if not _valid_iso_date(str(b.get('promotion_date') or '')):
        return jsonify(error='Promotion date must be a valid date (YYYY-MM-DD).'),400
    with db() as c:
        session_row=c.execute('SELECT * FROM academic_sessions WHERE id=?',(b['session_id'],)).fetchone()
        if not session_row: return jsonify(error='Academic session not found.'),400
        if session_row['starts_on'] and b['promotion_date'] < session_row['starts_on']:
            return jsonify(error='Promotion date cannot be before the academic session starts.'),400
        if session_row['ends_on'] and b['promotion_date'] > session_row['ends_on']:
            return jsonify(error='Promotion date cannot be after the academic session ends.'),400
        student_row=c.execute("SELECT id,data FROM records WHERE entity='Student' AND (id=? OR json_extract(data,'$.admission_no')=?) LIMIT 1",(str(b['student_id']),str(b.get('admission_number') or b['student_id']))).fetchone()
        if not student_row: return jsonify(error='Student record not found. Use the existing student record ID or admission number.'),404
        student=json.loads(student_row['data']); student_id=student_row['id']
        target_row=c.execute("SELECT id,data FROM records WHERE entity='ClassArm' AND (id=? OR json_extract(data,'$.display_name')=?) LIMIT 1",(str(b['to_class']),str(b['to_class']))).fetchone()
        if not target_row: return jsonify(error='Destination must be an existing class arm or track configured by Admin.'),400
        target=json.loads(target_row['data']); target_class=str(target.get('display_name') or b['to_class']); target_level=str(target.get('level') or '').upper().replace(' ','')
        if target.get('active', True) is False:
            return jsonify(error='Students cannot be promoted into an inactive class arm.'),400
        from_class=str(student.get('class_arm_name') or student.get('class_arm_id') or student.get('level') or '').strip()
        from_level=str(student.get('level') or '').upper().replace(' ','')
        old_track=str(student.get('track') or '')
        if student.get('class_arm_id'):
            old_row=c.execute("SELECT data FROM records WHERE entity='ClassArm' AND id=?",(student['class_arm_id'],)).fetchone()
            if old_row:
                old_class_data=json.loads(old_row['data'])
                from_level=from_level or str(old_class_data.get('level') or '').upper().replace(' ','')
                old_track=old_track or str(old_class_data.get('track') or '')
        if not old_track:
            old_track=next((x for x in ('Science','Art','Commercial') if x.lower() in from_class.lower()),'')
        level_order=('JSS1','JSS2','JSS3','SS1','SS2','SS3')
        if from_level not in level_order or target_level not in level_order:
            return jsonify(error='The student’s current class or destination class is not a recognised JSS1–SS3 level.'),400
        if level_order.index(target_level) != level_order.index(from_level) + 1:
            return jsonify(error='Promotion must move a student to the next class level. Use class-arm reassignment for a same-level change.'),400
        new_track=str(target.get('track') or '')
        if from_level=='SS1' and target_level=='SS2' and new_track not in ('Science','Art','Arts','Commercial'):
            return jsonify(error='SS1 to SS2 promotion requires an Admin-assigned Science, Art or Commercial track.'),400
        if from_level=='SS2' and target_level=='SS3' and old_track and new_track and old_track.casefold().replace('arts','art') != new_track.casefold().replace('arts','art'):
            return jsonify(error='SS2 to SS3 promotion must retain the student’s existing Science, Art or Commercial track. Correct the student’s track before promotion if it is wrong.'),400
        student_name=str(student.get('full_name') or b.get('student_name') or student_id)
        admission=str(student.get('admission_no') or b.get('admission_number') or '')
        history_id=str(uuid.uuid4()); stamp=now()
        c.execute('INSERT INTO promotion_history VALUES(?,?,?,?,?,?,?,?,?,?)',(history_id,student_id,student_name,admission,from_class,target_class,str(b['session_id']),str(b['promotion_date']),current_user()['id'],stamp))
        student['level']=target.get('level',student.get('level','')); student['class_arm_id']=target_row['id']; student['class_arm_name']=target_class; student['track']=target.get('track') or ''
        c.execute("UPDATE records SET data=?,updated_date=? WHERE id=? AND entity='Student'",(json.dumps(student),stamp,student_id))
    audit(current_user(),'student_promoted','promotion_history',history_id,{'student_id':student_id,'from_class':from_class,'to_class':target_class,'session_id':b['session_id']})
    return jsonify(id=history_id,student_id=student_id,student_name=student_name,admission_number=admission,from_class=from_class,to_class=target_class,session_id=b['session_id'],promotion_date=b['promotion_date']),201

@app.get('/api/workflows/staff-attendance')
@role_required('admin','principal')
def workflow_staff_attendance_list():
    date=request.args.get('date')
    with db() as c:
        if date:
            rows=c.execute('SELECT * FROM staff_attendance WHERE attendance_date=? ORDER BY staff_name',(date,)).fetchall()
        else:
            rows=c.execute('SELECT * FROM staff_attendance ORDER BY attendance_date DESC,staff_name').fetchall()
    return jsonify([dict(r) for r in rows])

@app.post('/api/workflows/staff-attendance')
@role_required('admin','principal')
def workflow_staff_attendance_save():
    b=request.get_json(silent=True) or {}; status=b.get('status')
    if not all(str(b.get(k,'')).strip() for k in ('staff_id','staff_name','attendance_date')) or status not in ('Present','Absent','Late','Excused'):
        return jsonify(error='Staff, date and a valid attendance status are required.'),400
    try:
        datetime.strptime(str(b['attendance_date']),'%Y-%m-%d')
    except ValueError:
        return jsonify(error='Attendance date must be a valid date.'),400
    rid=str(uuid.uuid4())
    stamp=now()
    arrival_time=str(b.get('arrival_time') or '').strip()
    with db() as c:
        existing=c.execute('SELECT status,arrival_time,created_at FROM staff_attendance WHERE staff_id=? AND attendance_date=?',(str(b['staff_id']),str(b['attendance_date']))).fetchone()
        if status in ('Present','Late') and not arrival_time:
            arrival_time=(existing['arrival_time'] if existing and existing['arrival_time'] else datetime.now(timezone.utc).strftime('%H:%M:%S'))
        if status not in ('Present','Late'):
            arrival_time=''
        if existing:
            rid=rid
            c.execute('UPDATE staff_attendance SET staff_name=?,status=?,arrival_time=?,session_id=?,term_id=?,recorded_by=?,created_at=? WHERE staff_id=? AND attendance_date=?',(str(b['staff_name']),status,arrival_time,b.get('session_id'),b.get('term_id'),current_user()['id'],stamp,str(b['staff_id']),str(b['attendance_date'])))
        else:
            c.execute('INSERT INTO staff_attendance(id,staff_id,staff_name,attendance_date,status,arrival_time,session_id,term_id,recorded_by,created_at) VALUES(?,?,?,?,?,?,?,?,?,?)',(rid,str(b['staff_id']),str(b['staff_name']),str(b['attendance_date']),status,arrival_time,b.get('session_id'),b.get('term_id'),current_user()['id'],stamp))
    audit(current_user(),'staff_attendance_recorded','staff_attendance',rid,b)
    with db() as c:
        row=c.execute('SELECT * FROM staff_attendance WHERE staff_id=? AND attendance_date=?',(str(b['staff_id']),str(b['attendance_date']))).fetchone()
    return jsonify(dict(row) if row else {'ok':True}),201


@app.post('/api/workflows/staff-attendance/check-in')
@role_required('admin','principal')
def workflow_staff_attendance_check_in():
    b=request.get_json(silent=True) or {}
    staff_id=str(b.get('staff_id') or '').strip()
    staff_name=str(b.get('staff_name') or '').strip()
    attendance_date=str(b.get('attendance_date') or '').strip()
    if not staff_id or not attendance_date:
        return jsonify(error='Staff and attendance date are required.'),400
    try:
        datetime.strptime(attendance_date,'%Y-%m-%d')
    except ValueError:
        return jsonify(error='Attendance date must be a valid date.'),400
    if not staff_name:
        with db() as c:
            row=c.execute("SELECT data FROM records WHERE entity='StaffProfile' AND id=?",(staff_id,)).fetchone()
            if row:
                staff_data=json.loads(row['data'])
                staff_name=str(staff_data.get('full_name') or staff_data.get('name') or staff_data.get('email') or staff_id)
    if not staff_name:
        return jsonify(error='Staff member could not be resolved.'),404
    stamped=now()
    arrival_time=datetime.now(timezone.utc).strftime('%H:%M:%S')
    with db() as c:
        existing=c.execute('SELECT status,arrival_time,created_at FROM staff_attendance WHERE staff_id=? AND attendance_date=?',(staff_id,attendance_date)).fetchone()
        if existing and existing['status']=='Present' and existing['arrival_time']:
            record=dict(c.execute('SELECT * FROM staff_attendance WHERE staff_id=? AND attendance_date=?',(staff_id,attendance_date)).fetchone())
            record['already_checked_in']=True
            return jsonify(record),200
        if existing and existing['arrival_time']:
            arrival_time=existing['arrival_time']
        rid=str(uuid.uuid4())
        if existing:
            c.execute('UPDATE staff_attendance SET staff_name=?,status=?,arrival_time=?,recorded_by=?,created_at=? WHERE staff_id=? AND attendance_date=?',(staff_name,'Present',arrival_time,current_user()['id'],stamped,staff_id,attendance_date))
        else:
            c.execute('INSERT INTO staff_attendance(id,staff_id,staff_name,attendance_date,status,arrival_time,recorded_by,created_at) VALUES(?,?,?,?,?,?,?,?)',(rid,staff_id,staff_name,attendance_date,'Present',arrival_time,current_user()['id'],stamped))
    audit(current_user(),'staff_attendance_check_in','staff_attendance',rid,{'staff_id':staff_id,'attendance_date':attendance_date,'arrival_time':arrival_time})
    with db() as c:
        saved=c.execute('SELECT * FROM staff_attendance WHERE staff_id=? AND attendance_date=?',(staff_id,attendance_date)).fetchone()
    record=dict(saved)
    record['already_checked_in']=False
    return jsonify(record),201

@app.get('/api/workflows/syllabus')
@login_required
def workflow_syllabus_list():
    user=current_user(); cls=_assigned_classes(user)
    with db() as c: rows=c.execute('SELECT * FROM syllabus_topics ORDER BY class_key,subject_id,created_at').fetchall()
    out=[]
    for r in rows:
        d=dict(r)
        if user['role']=='teacher' and not teacher_has_syllabus_assignment(user,d['class_key'],d['subject_id']): continue
        out.append(d)
    return jsonify(out)

@app.post('/api/workflows/syllabus')
@role_required('admin','teacher')
def workflow_syllabus_create():
    b=request.get_json(silent=True) or {}
    if not all(str(b.get(k,'')).strip() for k in ('subject_id','class_key','session_id','term_id','title')): return jsonify(error='Subject, class, session, term and topic title are required.'),400
    try: week_number=int(b.get('week_number',1))
    except (TypeError,ValueError): return jsonify(error='Week must be a whole number from 1 to 52.'),400
    if week_number not in range(1,53): return jsonify(error='Week must be a whole number from 1 to 52.'),400
    if not _active_term_for(b['session_id'],b['term_id']): return jsonify(error='Selected term does not belong to the selected session.'),400
    user=current_user()
    if user['role']=='teacher' and not teacher_has_syllabus_assignment(user,b['class_key'],b['subject_id']):
        return jsonify(error='You may write syllabus topics only for subjects and classes assigned to you.'),403
    rid=str(uuid.uuid4())
    with db() as c: c.execute('INSERT INTO syllabus_topics(id,subject_id,class_key,session_id,term_id,title,notes,status,created_by,created_at,week_number) VALUES(?,?,?,?,?,?,?,?,?,?,?)',(rid,b['subject_id'],b['class_key'],b['session_id'],b['term_id'],b['title'],str(b.get('notes','')),'not_started',current_user()['id'],now(),week_number))
    audit(current_user(),'syllabus_topic_created','syllabus_topic',rid)
    return jsonify(id=rid,status='not_started'),201

@app.patch('/api/workflows/syllabus/<rid>')
@role_required('admin','principal','teacher')
def workflow_syllabus_update(rid):
    b=request.get_json(silent=True) or {}; user=current_user()
    with db() as c:
        row=c.execute('SELECT * FROM syllabus_topics WHERE id=?',(rid,)).fetchone()
        if not row: return jsonify(error='Syllabus topic not found.'),404
        if user['role']=='teacher' and not teacher_has_syllabus_assignment(user,row['class_key'],row['subject_id']): return jsonify(error='You are not assigned to this subject and class.'),403
        if user['role']=='teacher':
            status=b.get('status',row['status'])
            if status not in ('in_progress','completed','not_started'): return jsonify(error='Invalid syllabus progress state.'),400
            c.execute('UPDATE syllabus_topics SET status=?,notes=? WHERE id=?',(status,str(b.get('notes',row['notes'])),rid))
        elif user['role']=='principal':
            c.execute('UPDATE syllabus_topics SET reviewed_by=?,reviewed_at=? WHERE id=?',(user['id'],now(),rid))
        else:
            c.execute('UPDATE syllabus_topics SET title=?,notes=? WHERE id=?',(str(b.get('title',row['title'])),str(b.get('notes',row['notes'])),rid))
    audit(user,'syllabus_topic_updated','syllabus_topic',rid,b)
    return jsonify(ok=True)

@app.get('/api/workflows/timetable')
@login_required
def workflow_timetable_list():
    user=current_user(); cls=_assigned_classes(user)
    with db() as c: rows=c.execute('SELECT * FROM timetable_entries ORDER BY weekday,period').fetchall()
    out=[]
    for r in rows:
        d=dict(r)
        if user['role']=='teacher' and d['teacher_id']!=user['id'] and not teacher_assignment_allows(user,{'class_arm_id':d['class_key'],'subject_id':d['subject_id']},write=False): continue
        if user['role'] in ('student','parent'):
            matching=[student for student in linked_students(user) if d['class_key'] in {str(student.get(field) or '') for field in ('class_arm_id','class_arm','class_arm_name','current_class_arm','class_key')}]
            if not matching: continue
        if user['role'] not in ('admin','principal','teacher','student','parent') and not any(has_staff_privilege(user,key) for key in ('manage_timetable','manage_exam_timetable')): continue
        out.append(d)
    return jsonify(out)

@app.post('/api/workflows/timetable')
@role_required('admin')
def workflow_timetable_create():
    b=request.get_json(silent=True) or {}
    keys=('session_id','term_id','class_key','subject_id','teacher_id','weekday','period')
    if any(str(b.get(k,'')).strip()=='' for k in keys): return jsonify(error='Session, term, class, subject, teacher, weekday and period are required.'),400
    if not _active_term_for(b['session_id'],b['term_id']): return jsonify(error='Term does not belong to selected session.'),400
    try: day=int(b['weekday'])
    except Exception: return jsonify(error='Weekday must be 1–7.'),400
    if day not in range(1,8): return jsonify(error='Weekday must be 1–7.'),400
    with db() as c:
        conflict=c.execute('SELECT * FROM timetable_entries WHERE session_id=? AND term_id=? AND weekday=? AND period=? AND (class_key=? OR teacher_id=? OR (room IS NOT NULL AND room=?))',(b['session_id'],b['term_id'],day,str(b['period']),str(b['class_key']),str(b['teacher_id']),str(b.get('room') or ''))).fetchone()
        if conflict:
            reasons=[]
            if conflict['class_key']==str(b['class_key']): reasons.append('class arm')
            if conflict['teacher_id']==str(b['teacher_id']): reasons.append('teacher')
            if b.get('room') and conflict['room']==str(b['room']): reasons.append('room')
            return jsonify(error='Timetable conflict: '+', '.join(reasons)+'.'),409
        rid=str(uuid.uuid4()); c.execute('INSERT INTO timetable_entries VALUES(?,?,?,?,?,?,?,?,?,?,?)',(rid,b['session_id'],b['term_id'],b['class_key'],b['subject_id'],b['teacher_id'],b.get('room'),day,str(b['period']),current_user()['id'],now()))
    audit(current_user(),'timetable_entry_created','timetable_entry',rid,b)
    return jsonify(id=rid),201

@app.post('/api/workflows/results/<record_id>/submit')
@role_required('teacher')
def workflow_result_submit(record_id):
    user=current_user()
    with db() as c:
        result_row=c.execute("SELECT data FROM records WHERE id=? AND entity='Result'",(record_id,)).fetchone()
        if not result_row: return jsonify(error='Result record not found.'),404
        result=json.loads(result_row['data']); cls=str(result.get('class_arm_id') or ''); subject=str(result.get('subject_id') or '')
        if not teacher_assignment_allows(user,{'class_arm_id':cls,'subject_id':subject},write=True): return jsonify(error='You may submit results only for your assigned subject and class.'),403
        period_error=teacher_result_period_error(c,result)
        if period_error: return jsonify(error=period_error),409
        existing=c.execute("SELECT * FROM result_reviews WHERE result_record_id=? ORDER BY created_at DESC LIMIT 1",(record_id,)).fetchone()
        if existing and existing['status']=='submitted': return jsonify(id=existing['id'],status='submitted'),200
        if existing and existing['status']=='correction_requested':
            c.execute("UPDATE result_reviews SET status='submitted',correction_note=NULL,reviewed_by=NULL,reviewed_at=NULL,created_at=? WHERE id=?",(now(),existing['id']))
            rid=existing['id']
        else:
            rid=str(uuid.uuid4()); c.execute('INSERT INTO result_reviews(id,result_record_id,class_key,subject_id,teacher_id,status,created_at) VALUES(?,?,?,?,?,?,?)',(rid,record_id,cls,subject,user['id'],'submitted',now()))
    audit(user,'result_submitted','result_review',rid)
    return jsonify(id=rid,status='submitted'),201


def class_results_complete(conn, class_key, session_name, term_name):
    assignment_rows=conn.execute("SELECT data FROM records WHERE entity='Assignment'").fetchall()
    subjects={}
    for row in assignment_rows:
        item=json.loads(row['data'])
        if item.get('type')=='subject' and str(item.get('class_arm_id') or '')==str(class_key) and item.get('subject_id'):
            subjects[str(item['subject_id'])]=True
    student_rows=conn.execute("SELECT id,data FROM records WHERE entity='Student'").fetchall()
    expected=set()
    for row in student_rows:
        student=json.loads(row['data'])
        if str(student.get('class_arm_id') or '')==str(class_key) and str(student.get('status','Active')).casefold()=='active':
            expected.add(row['id'])
    if not subjects or not expected: return False
    result_rows=conn.execute("SELECT id,data FROM records WHERE entity='Result'").fetchall()
    by_subject={subject:{} for subject in subjects}
    for row in result_rows:
        result=json.loads(row['data'])
        subject=str(result.get('subject_id') or '')
        if (subject in by_subject and str(result.get('class_arm_id') or '')==str(class_key)
                and result.get('session')==session_name and result.get('term')==term_name):
            by_subject[subject][str(result.get('student_id') or '')]=(row['id'],result)
    for subject in subjects:
        if not expected.issubset(by_subject[subject]): return False
        for student_id in expected:
            record_id,result=by_subject[subject][student_id]
            if result.get('status') not in ('submitted','approved'): return False
            review=conn.execute('SELECT status FROM result_reviews WHERE result_record_id=? ORDER BY created_at DESC LIMIT 1',(record_id,)).fetchone()
            if not review or review['status'] not in ('submitted','approved'): return False
    return True

@app.get('/api/workflows/result-reviews')
@role_required('admin','principal','teacher')
def workflow_result_reviews():
    user=current_user()
    with db() as c: rows=c.execute('SELECT * FROM result_reviews ORDER BY created_at DESC').fetchall()
    out=[]
    for r in rows:
        d=dict(r)
        with db() as c:
            result_row=c.execute("SELECT data FROM records WHERE id=? AND entity='Result'",(d['result_record_id'],)).fetchone()
            if not result_row: continue
            result=json.loads(result_row['data'])
            d.update(session=result.get('session',''),term=result.get('term',''),student_name=result.get('student_name',''),subject_name=result.get('subject_name',''),class_arm_name=result.get('class_arm_name',''))
            d['form_eligible']=class_results_complete(c,d['class_key'],d['session'],d['term'])
        if user['role']=='teacher':
            own=d['teacher_id']==user['id']
            form_class=teacher_has_class(user,d['class_key'],form_only=True)
            if not own and not form_class: continue
            d['is_form_teacher']=form_class
        out.append(d)
    return jsonify(out)

@app.post('/api/workflows/result-reviews/<rid>/decision')
@role_required('teacher','admin','principal')
def workflow_result_review_decision(rid):
    b=request.get_json(silent=True) or {}; decision=b.get('decision'); user=current_user()
    if decision not in ('correction_requested','approved','rejected'): return jsonify(error='Invalid result review decision.'),400
    with db() as c:
        row=c.execute('SELECT * FROM result_reviews WHERE id=?',(rid,)).fetchone()
        if not row: return jsonify(error='Review not found.'),404
        if user['role']=='teacher':
            if not teacher_has_class(user,row['class_key'],form_only=True):
                return jsonify(error='Only the assigned Form Teacher may review this class result.'),403
            if decision=='approved':
                result_row=c.execute("SELECT data FROM records WHERE id=? AND entity='Result'",(row['result_record_id'],)).fetchone()
                result=json.loads(result_row['data']) if result_row else {}
                if not class_results_complete(c,row['class_key'],result.get('session',''),result.get('term','')):
                    return jsonify(error='All active students must have submitted results for every assigned subject before Form Teacher approval.'),409
            elif decision!='correction_requested': return jsonify(error='Form Teachers may approve or request corrections.'),403
        elif row['status']!='approved':
            return jsonify(error='Admin or Principal review is available only after Form Teacher approval.'),409
        c.execute('UPDATE result_reviews SET status=?,correction_note=?,reviewed_by=?,reviewed_at=? WHERE id=?',(decision,str(b.get('note','')),user['id'],now(),rid))
        result_row=c.execute("SELECT data FROM records WHERE id=? AND entity='Result'",(row['result_record_id'],)).fetchone()
        if result_row:
            result_data=json.loads(result_row['data'])
            result_data['status']='approved' if decision=='approved' else ('correction' if decision in ('correction_requested','rejected') else result_data.get('status','submitted'))
            if decision=='correction_requested': result_data['correction_note']=str(b.get('note',''))
            c.execute("UPDATE records SET data=?,updated_date=? WHERE id=? AND entity='Result'",(json.dumps(result_data),now(),row['result_record_id']))
    audit(user,'result_'+decision,'result_review',rid)
    return jsonify(ok=True,status=decision)

@app.post('/api/workflows/library/books')
@role_required('librarian','admin')
def workflow_library_book_create():
    b=request.get_json(silent=True) or {}; title=str(b.get('title','')).strip()
    if not title: return jsonify(error='Book title is required.'),400
    try: copies=max(0,int(b.get('copies',1)))
    except Exception: return jsonify(error='Copies must be a non-negative whole number.'),400
    rid=str(uuid.uuid4())
    with db() as c: c.execute('INSERT INTO library_books VALUES(?,?,?,?,?,?,?,?)',(rid,title,str(b.get('author','')),str(b.get('category','')),str(b.get('isbn','')),copies,current_user()['id'],now()))
    return jsonify(id=rid,title=title,copies=copies),201

@app.get('/api/workflows/library/books')
@login_required
def workflow_library_books():
    with db() as c: rows=c.execute('SELECT * FROM library_books ORDER BY title').fetchall()
    return jsonify([dict(r) for r in rows])

@app.post('/api/workflows/library/loans')
@role_required('librarian','admin')
def workflow_library_loan():
    b=request.get_json(silent=True) or {}
    if not all(str(b.get(k,'')).strip() for k in ('book_id','borrower_id','borrower_name','due_at')): return jsonify(error='Book, borrower and due date are required.'),400
    with db() as c:
        book=c.execute('SELECT * FROM library_books WHERE id=?',(b['book_id'],)).fetchone()
        if not book: return jsonify(error='Book not found.'),404
        borrowed=c.execute("SELECT COUNT(*) n FROM library_loans WHERE book_id=? AND status='borrowed'",(b['book_id'],)).fetchone()['n']
        if borrowed>=book['copies']: return jsonify(error='No available copy of this book.'),409
        rid=str(uuid.uuid4()); c.execute('INSERT INTO library_loans VALUES(?,?,?,?,?,?,?,?,?,?)',(rid,b['book_id'],b['borrower_id'],b['borrower_name'],now(),b['due_at'],None,'borrowed',current_user()['id'],now()))
    audit(current_user(),'library_book_borrowed','library_loan',rid)
    if not notify_user(b.get('borrower_id'), 'library', 'Library book issued',
                       f'{book["title"]} is due back on {b["due_at"]}.'):
        notify_student_contacts(b.get('borrower_id'), 'library', 'Library book issued',
                                f'{book["title"]} is due back on {b["due_at"]}.')
    return jsonify(id=rid,status='borrowed'),201

@app.post('/api/workflows/library/loans/<rid>/return')
@role_required('librarian','admin')
def workflow_library_return(rid):
    b=request.get_json(silent=True) or {}; status=b.get('status','returned')
    if status not in ('returned','lost','damaged'): return jsonify(error='Invalid return status.'),400
    with db() as c:
        row=c.execute('SELECT * FROM library_loans WHERE id=?',(rid,)).fetchone()
        if not row: return jsonify(error='Loan not found.'),404
        if row['status']!='borrowed': return jsonify(error='Loan is already closed.'),409
        c.execute('UPDATE library_loans SET status=?,returned_at=? WHERE id=?',(status,now(),rid))
    audit(current_user(),'library_loan_'+status,'library_loan',rid)
    notify_user(row['borrower_id'], 'library', f'Library book {status}',
                f'{row["borrower_name"]} — the library book loan was marked {status}.')
    notify_student_contacts(row['borrower_id'], 'library', f'Library book {status}',
                            f'The library book loan was marked {status}.')
    return jsonify(ok=True,status=status)

@app.get('/api/workflows/library/loans')
@role_required('librarian','admin','principal','student','parent')
def workflow_library_loans():
    user=current_user()
    with db() as c: rows=c.execute('SELECT l.*,b.title AS book_title FROM library_loans l JOIN library_books b ON b.id=l.book_id ORDER BY l.borrowed_at DESC').fetchall()
    out=[dict(r) for r in rows]
    if user['role'] in ('student','parent'):
        linked=linked_students(user); child_ids={str(x.get('_record_id','')) for x in linked}; child_ids.update(str(x.get(k,'')) for x in linked for k in ('id','student_id','portal_user_id','user_id') if x.get(k))
        if user['role']=='student': child_ids.add(user['id'])
        out=[r for r in out if r['borrower_id'] in child_ids]
    return jsonify(out)

@app.post('/api/account/recovery-links')
@role_required('admin','principal')
def account_recovery_link_create():
    b=request.get_json(silent=True) or {}; target=str(b.get('user_id','')).strip(); user=current_user()
    base=public_base_url()
    if not base: return jsonify(error='Set the Public application URL before creating account recovery links.'),503
    with db() as c:
        row=c.execute('SELECT id,email,role FROM auth_users WHERE id=?',(target,)).fetchone()
        if not row: return jsonify(error='Target account not found.'),404
        if user['role']=='principal' and row['role']=='admin': return jsonify(error='Principal may not recover the Admin account through ordinary recovery. Use Admin handover recovery.'),403
        if row['role'] in ('admin','principal') and user['role'] not in ('admin','principal'): return jsonify(error='Not authorised.'),403
        token=secrets.token_urlsafe(40); token_hash=generate_password_hash(token); rid=token_hash
        exp=(datetime.now(timezone.utc)+timedelta(hours=2)).isoformat()
        c.execute('INSERT INTO recovery_links(token_hash,target_user_id,target_email,generated_by,created_at,expires_at) VALUES(?,?,?,?,?,?)',(rid,target,row['email'],user['id'],now(),exp))
    audit(user,'account_recovery_link_created','auth_user',target,{'target_email':row['email'],'expires_at':exp})
    return jsonify(recovery_url=f'{base}/reset-password?recovery={quote(token)}',expires_at=exp),201

@app.post('/api/account/recovery-links/redeem')
def account_recovery_link_redeem():
    b=request.get_json(silent=True) or {}; token=str(b.get('token','')); password=str(b.get('password',''))
    policy_error=password_policy_error(password)
    if policy_error: return jsonify(error=policy_error),400
    with db() as c:
        rows=c.execute('SELECT * FROM recovery_links WHERE used_at IS NULL AND revoked_at IS NULL').fetchall(); match=next((r for r in rows if check_password_hash(r['token_hash'],token)),None)
        if not match or match['expires_at']<now(): return jsonify(error='Recovery link is invalid, expired or already used.'),400
        claimed=c.execute('UPDATE recovery_links SET used_at=? WHERE token_hash=? AND used_at IS NULL AND revoked_at IS NULL AND expires_at>=?',
                          (now(),match['token_hash'],now()))
        if not claimed.rowcount: return jsonify(error='Recovery link is invalid, expired or already used.'),400
        c.execute('UPDATE auth_users SET password_hash=?,session_version=session_version+1 WHERE id=?',
                  (generate_password_hash(password),match['target_user_id']))
    audit({'id':match['target_user_id'],'role':'user'},'account_recovery_link_used','auth_user',match['target_user_id'],{'generated_by':match['generated_by']})
    return jsonify(ok=True)

@app.post('/api/account/recovery-links/revoke')
@role_required('admin','principal')
def account_recovery_link_revoke():
    token=str((request.get_json(silent=True) or {}).get('token',''))
    with db() as c:
        rows=c.execute('SELECT token_hash FROM recovery_links WHERE used_at IS NULL AND revoked_at IS NULL').fetchall()
        match=next((r for r in rows if check_password_hash(r['token_hash'],token)),None)
        if not match: return jsonify(error='Active recovery link not found.'),404
        c.execute('UPDATE recovery_links SET revoked_at=? WHERE token_hash=?',(now(),match['token_hash']))
    audit(current_user(),'account_recovery_link_revoked','recovery_link',None)
    return jsonify(ok=True)

@app.get('/api/staff/my-privileges')
@login_required
def staff_my_privileges():
    user=current_user()
    if user.get('role') not in _staff_roles(): return jsonify([])
    with db() as c:
        rows=c.execute("SELECT id,privilege_key,created_at,starts_at,expires_at,note FROM staff_privileges WHERE user_id=? AND revoked_at IS NULL AND starts_at<=? AND (expires_at IS NULL OR expires_at>?) ORDER BY created_at DESC",(user['id'],now(),now())).fetchall()
    return jsonify([dict(row,label=STAFF_PRIVILEGE_CATALOG.get(row['privilege_key'],(row['privilege_key'],'Unknown privilege'))[0]) for row in rows])


@app.get('/api/admin/staff-privileges')
@login_required
def admin_staff_privileges_list():
    user=current_user()
    if not is_primary_admin_id(user['id']): return jsonify(error='Only the Primary Admin can manage staff privileges.'),403
    with db() as c:
        staff=c.execute("SELECT a.id,a.email,a.full_name,a.role,a.account_status,COALESCE(p.restrict_admin,0) AS restrict_admin FROM auth_users a LEFT JOIN staff_admin_access p ON p.user_id=a.id WHERE a.role IN ('teacher','staff','principal','bursar','librarian','boarding_staff','school_nurse','admin') AND a.id<>? ORDER BY a.full_name,a.email",(user['id'],)).fetchall()
        grants=c.execute('SELECT * FROM staff_privileges ORDER BY created_at DESC').fetchall()
    return jsonify(staff=[dict(row) for row in staff],grants=[dict(row,active=(row['revoked_at'] is None and row['starts_at']<=now() and (row['expires_at'] is None or row['expires_at']>now())),label=STAFF_PRIVILEGE_CATALOG.get(row['privilege_key'],(row['privilege_key'],'Unknown privilege'))[0]) for row in grants],catalog=[{'key':key,'label':value[0],'description':value[1]} for key,value in STAFF_PRIVILEGE_CATALOG.items()])


@app.post('/api/admin/staff-access')
@login_required
def admin_staff_access_update():
    actor=current_user()
    if not is_primary_admin_id(actor['id']): return jsonify(error='Only the Primary Admin can restrict an Admin account.'),403
    body=request.get_json(silent=True) or {}
    target=str(body.get('user_id') or '')
    restricted=body.get('restrict_admin')
    if not isinstance(restricted,bool): return jsonify(error='Choose whether this Admin account should be limited to assigned privileges.'),400
    with db() as c:
        target_row=c.execute('SELECT id,role FROM auth_users WHERE id=?',(target,)).fetchone()
        if not target_row or target_row['role']!='admin': return jsonify(error='Choose an ordinary Admin account.'),400
        if target==actor['id'] or is_primary_admin_id(target,c): return jsonify(error='Primary Admin protections cannot be changed here.'),403
        c.execute('INSERT INTO staff_admin_access(user_id,restrict_admin,updated_by,updated_at) VALUES(?,?,?,?) ON CONFLICT(user_id) DO UPDATE SET restrict_admin=excluded.restrict_admin,updated_by=excluded.updated_by,updated_at=excluded.updated_at',(target,1 if restricted else 0,actor['id'],now()))
    audit(actor,'admin_access_restricted' if restricted else 'admin_access_unrestricted','auth_user',target,{'restrict_admin':restricted})
    return jsonify(ok=True,restrict_admin=restricted)


@app.post('/api/admin/staff-privileges')
@login_required
def admin_staff_privileges_grant():
    actor=current_user()
    if not is_primary_admin_id(actor['id']): return jsonify(error='Only the Primary Admin can grant staff privileges.'),403
    body=request.get_json(silent=True) or {}
    target=str(body.get('user_id') or '')
    key=str(body.get('privilege_key') or '')
    note=str(body.get('note') or '').strip()[:500]
    expires=str(body.get('expires_at') or '').strip()
    if key not in STAFF_PRIVILEGE_CATALOG: return jsonify(error='Choose a supported privilege.'),400
    if len(note)>500: return jsonify(error='The note is too long.'),400
    expires_at=None
    if expires:
        try:
            parsed=datetime.strptime(expires,'%Y-%m-%d').replace(hour=23,minute=59,second=59,tzinfo=timezone.utc)
        except ValueError: return jsonify(error='Expiry date must be a valid calendar date.'),400
        if parsed <= datetime.now(timezone.utc): return jsonify(error='Expiry date must be in the future.'),400
        expires_at=parsed.isoformat()
    with db() as c:
        target_row=c.execute('SELECT id,role,account_status FROM auth_users WHERE id=?',(target,)).fetchone()
        if not target_row or target_row['role'] not in _staff_roles() or target_row['account_status']!='active':
            return jsonify(error='Choose an active staff account. Student and parent accounts cannot receive staff privileges.'),400
        if target==actor['id']: return jsonify(error='Primary Admin ownership is protected; assign additional duties to another staff account.'),403
        existing=c.execute("SELECT id FROM staff_privileges WHERE user_id=? AND privilege_key=? AND revoked_at IS NULL AND (expires_at IS NULL OR expires_at>?) LIMIT 1",(target,key,now())).fetchone()
        if existing: return jsonify(error='This staff member already has this active privilege. Edit or withdraw the existing grant first.'),409
        rid=str(uuid.uuid4()); stamp=now()
        c.execute('INSERT INTO staff_privileges(id,user_id,privilege_key,granted_by,created_at,starts_at,expires_at,note) VALUES(?,?,?,?,?,?,?,?)',(rid,target,key,actor['id'],stamp,stamp,expires_at,note))
    audit(actor,'staff_privilege_granted','staff_privilege',rid,{'user_id':target,'privilege_key':key,'expires_at':expires_at,'note':note})
    return jsonify(id=rid,status='active',expires_at=expires_at),201


@app.post('/api/admin/staff-privileges/<grant_id>/withdraw')
@login_required
def admin_staff_privileges_withdraw(grant_id):
    actor=current_user()
    if not is_primary_admin_id(actor['id']): return jsonify(error='Only the Primary Admin can withdraw staff privileges.'),403
    with db() as c:
        row=c.execute('SELECT * FROM staff_privileges WHERE id=? AND revoked_at IS NULL',(grant_id,)).fetchone()
        if not row: return jsonify(error='Active privilege grant not found.'),404
        c.execute('UPDATE staff_privileges SET revoked_at=? WHERE id=? AND revoked_at IS NULL',(now(),grant_id))
    audit(actor,'staff_privilege_withdrawn','staff_privilege',grant_id,{'user_id':row['user_id'],'privilege_key':row['privilege_key']})
    return jsonify(ok=True,status='withdrawn')


@app.get('/api/admin-handover/candidates')
@role_required('principal')
def admin_handover_candidates():
    with db() as c:
        rows=c.execute("SELECT id,email,full_name,role FROM auth_users WHERE role IN ('staff','teacher','bursar','librarian','boarding_staff','school_nurse','admin') AND account_status='active' AND id<>? ORDER BY full_name,email",(current_user()['id'],)).fetchall()
    return jsonify([dict(r) for r in rows if not is_primary_admin_id(r['id'])])

@app.get('/api/admin-handover')
@role_required('principal')
def admin_handover_list():
    with db() as c: rows=c.execute('SELECT * FROM admin_handover_requests ORDER BY created_at DESC LIMIT 100').fetchall()
    return jsonify([dict(r,details=json.loads(r['details_json'])) for r in rows])

@app.get('/api/admin-handover/mine')
@login_required
def admin_handover_mine():
    with db() as c: rows=c.execute("SELECT * FROM admin_handover_requests WHERE replacement_user_id=? AND status IN ('pending','accepted') ORDER BY created_at DESC",(current_user()['id'],)).fetchall()
    return jsonify([dict(r,details=json.loads(r['details_json'])) for r in rows])

@app.post('/api/admin-handover')
@role_required('principal')
def admin_handover_initiate():
    b=request.get_json(silent=True) or {}
    target=str(b.get('replacement_user_id',''))
    password=str(b.get('principal_password',''))
    reason=str(b.get('reason') or '').strip()
    if len(reason) < 12 or len(reason) > 1000:
        return jsonify(error='Explain the emergency and why the Primary Admin is unavailable (12–1000 characters).'),400
    with db() as c:
        principal=c.execute('SELECT password_hash,role FROM auth_users WHERE id=?',(current_user()['id'],)).fetchone()
        if not principal or principal['role'] != 'principal' or not check_password_hash(principal['password_hash'],password):
            return jsonify(error='Principal re-authentication failed.'),403
        owner=c.execute('SELECT primary_admin_user_id FROM school_security_settings WHERE id=1').fetchone()
        owner_id=owner['primary_admin_user_id'] if owner else None
        if not owner_id:
            return jsonify(error='Primary Admin ownership is not configured. Contact the system operator for a protected recovery.'),409
        replacement=c.execute('SELECT id,email,role,account_status FROM auth_users WHERE id=?',(target,)).fetchone()
        if not replacement: return jsonify(error='Replacement account not found.'),404
        if replacement['role'] not in ('staff','teacher','bursar','librarian','admin') or replacement['account_status'] != 'active':
            return jsonify(error='Replacement must be an active existing staff account.'),400
        if is_primary_admin_id(replacement['id'], c): return jsonify(error='The current Primary Admin cannot be selected as the replacement.'),403
        if replacement['id'] == current_user()['id']:
            return jsonify(error='The Principal cannot nominate their own account as the replacement.'),400
        pending=c.execute("SELECT id FROM admin_handover_requests WHERE status IN ('pending','accepted') LIMIT 1").fetchone()
        if pending: return jsonify(error='Another handover request is already in progress.'),409
        rid=str(uuid.uuid4())
        details={'initiated_by_email':current_user()['email'],'initiator_role':'principal','mode':'emergency','reason':reason,'previous_primary_admin_user_id':owner_id}
        c.execute('INSERT INTO admin_handover_requests(id,initiated_by,replacement_user_id,status,created_at,details_json) VALUES(?,?,?,\'pending\',?,?)',(rid,current_user()['id'],target,now(),json.dumps(details)))
    audit(current_user(),'emergency_admin_handover_initiated','admin_handover',rid,{'replacement_user_id':target,'reason':reason})
    return jsonify(id=rid,status='pending',mode='emergency'),201

@app.post('/api/admin-handover/<rid>/accept')
@login_required
def admin_handover_accept(rid):
    b=request.get_json(silent=True) or {}; password=str(b.get('password','')); user=current_user()
    with db() as c:
        row=c.execute('SELECT * FROM admin_handover_requests WHERE id=? AND replacement_user_id=?',(rid,user['id'])).fetchone()
        if not row or row['status']!='pending': return jsonify(error='Handover request not found or no longer pending.'),404
        auth=c.execute('SELECT password_hash FROM auth_users WHERE id=?',(user['id'],)).fetchone()
        if not auth or not check_password_hash(auth['password_hash'],password): return jsonify(error='Re-authentication failed.'),403
        c.execute('UPDATE admin_handover_requests SET status=\'accepted\',accepted_at=? WHERE id=?',(now(),rid))
    audit(user,'admin_handover_accepted','admin_handover',rid)
    return jsonify(ok=True,status='accepted')

@app.post('/api/admin-handover/<rid>/complete')
@role_required('principal')
def admin_handover_complete(rid):
    actor=current_user()
    with db() as c:
        row=c.execute('SELECT * FROM admin_handover_requests WHERE id=? AND initiated_by=? AND status=\'accepted\'',(rid,actor['id'])).fetchone()
        if not row: return jsonify(error='Accepted emergency handover not found or not initiated by this Principal.'),404
        details=json.loads(row['details_json'] or '{}')
        if details.get('mode') != 'emergency':
            return jsonify(error='This request is not an emergency succession request.'),409
        replacement=c.execute('SELECT id,email,full_name,role,account_status FROM auth_users WHERE id=?',(row['replacement_user_id'],)).fetchone()
        if not replacement or replacement['account_status'] != 'active': return jsonify(error='Replacement account no longer exists or is not active.'),404
        owner_row=c.execute('SELECT primary_admin_user_id FROM school_security_settings WHERE id=1').fetchone()
        owner_id=owner_row['primary_admin_user_id'] if owner_row else None
        if not owner_id or owner_id != details.get('previous_primary_admin_user_id'):
            return jsonify(error='Primary Admin ownership changed after this request began. Start a new succession request.'),409
        # Keep every other administrator and staff role intact. The recipient becomes
        # Admin if necessary; the immutable owner ID is the source of Primary Admin status.
        c.execute("UPDATE auth_users SET role='admin',account_status='active' WHERE id=?",(replacement['id'],))
        # Update the directory JSON in Python so the same code works on SQLite and PostgreSQL.
        replacement_rows=c.execute("SELECT id,data FROM records WHERE entity='User' AND lower(json_extract(data,'$.email'))=?",(replacement['email'].lower(),)).fetchall()
        for user_row in replacement_rows:
            user_data=json.loads(user_row['data'] or '{}')
            user_data.update(role='admin',account_status='active',is_primary_admin=True)
            c.execute('UPDATE records SET data=?,updated_date=? WHERE id=?',(json.dumps(user_data),now(),user_row['id']))
        c.execute('UPDATE school_security_settings SET primary_admin_user_id=?,updated_at=? WHERE id=1',(replacement['id'],now()))
        # Revoke the former owner's existing sessions; they may sign in again with their
        # ordinary Admin account, but the old Primary Admin session must not persist.
        c.execute('UPDATE auth_users SET session_version=session_version+1 WHERE id=?',(owner_id,))
        old_owner=c.execute('SELECT email FROM auth_users WHERE id=?',(owner_id,)).fetchone()
        if old_owner:
            old_rows=c.execute("SELECT id,data FROM records WHERE entity='User' AND lower(json_extract(data,'$.email'))=?",(old_owner['email'].lower(),)).fetchall()
            for user_row in old_rows:
                user_data=json.loads(user_row['data'] or '{}')
                user_data['is_primary_admin']=False
                c.execute('UPDATE records SET data=?,updated_date=? WHERE id=?',(json.dumps(user_data),now(),user_row['id']))
        c.execute("UPDATE admin_handover_requests SET status='completed',completed_at=? WHERE id=?",(now(),rid))
    audit(actor,'emergency_admin_handover_completed','admin_handover',rid,{'previous_primary_admin_user_id':owner_id,'replacement_user_id':replacement['id'],'reason':details.get('reason','')})
    notify_roles(('admin','principal'),'operations','Emergency Primary Admin succession completed',f"{replacement['full_name'] or replacement['email']} is now the Primary Admin. The school records and other staff roles were preserved.")
    return jsonify(ok=True,status='completed',primary_admin_user_id=replacement['id'])


@app.post('/api/account/email-change/request')
@app.post('/api/admin/email-change/request')
@login_required
def account_email_change_request():
    """Start a verified email change for any signed-in account."""
    b=request.get_json(silent=True) or {}
    new_email=str(b.get('new_email','')).strip().lower()
    password=str(b.get('password',''))
    if not re.match(r'^[^@\s]+@[^@\s]+\.[^@\s]+$',new_email):
        return jsonify(error='Enter a valid new email address.'),400
    if new_email == str(current_user().get('email','')).lower():
        return jsonify(error='The new email is the same as your current email.'),400
    with db() as c:
        auth=c.execute('SELECT password_hash FROM auth_users WHERE id=?',(current_user()['id'],)).fetchone()
        if not auth or not check_password_hash(auth['password_hash'],password):
            return jsonify(error='Re-authentication failed. Enter your current password.'),403
        if c.execute('SELECT 1 FROM auth_users WHERE lower(email)=?',(new_email,)).fetchone():
            return jsonify(error='That email is already in use.'),409
        code=f'{secrets.randbelow(1000000):06d}'
        rid=str(uuid.uuid4())
        exp=(datetime.now(timezone.utc)+timedelta(minutes=15)).isoformat()
        c.execute('DELETE FROM email_change_requests WHERE user_id=? AND verified_at IS NULL',(current_user()['id'],))
        c.execute('INSERT INTO email_change_requests(id,user_id,new_email,code_hash,expires_at,created_at) VALUES(?,?,?,?,?,?)',(rid,current_user()['id'],new_email,generate_password_hash(code),exp,now()))
    school_name=smtp_config().get('SCHOOL_NAME') or 'Your School'
    sent,error=send_mail(new_email,f'{school_name} new email verification',
                         f'Dear {current_user().get("full_name") or "Portal user"},\n\n'
                         f'Use this code to verify the new email address for your {school_name} portal account:\n\n{code}\n\n'
                         'It expires in 15 minutes. Your account email will not change until you complete verification. '
                         'If you did not request this change, contact the school office immediately.')
    if not sent:
        with db() as c: c.execute('DELETE FROM email_change_requests WHERE id=?',(rid,))
        return jsonify(error='Could not send verification code. The school email service must be configured before changing email addresses.',detail=error),503
    return jsonify(ok=True,request_id=rid,expires_at=exp)

@app.post('/api/account/email-change/verify')
@app.post('/api/admin/email-change/verify')
@login_required
def account_email_change_verify():
    """Verify and atomically update the authenticated account email and linked records."""
    b=request.get_json(silent=True) or {}
    rid=str(b.get('request_id',''))
    code=str(b.get('code','')).strip()
    actor=current_user()
    with db() as c:
        row=c.execute('SELECT * FROM email_change_requests WHERE id=? AND user_id=?',(rid,actor['id'])).fetchone()
        if not row or row['verified_at'] or row['expires_at']<now():
            return jsonify(error='Email verification request is invalid or expired. Request a new code.'),400
        if not check_password_hash(row['code_hash'],code):
            return jsonify(error='Incorrect verification code.'),400
        if c.execute('SELECT 1 FROM auth_users WHERE lower(email)=?',(row['new_email'],)).fetchone():
            return jsonify(error='That email is already in use.'),409
        old_email=str(actor['email']).lower()
        # The primary administrator remains protected by immutable user ID; changing
        # the verified email does not change ownership or role.
        c.execute('UPDATE auth_users SET email=? WHERE id=?',(row['new_email'],actor['id']))
        # Update only existing matching email fields, so unrelated records are not
        # polluted with null email keys. This also keeps linked student/guardian and
        # teacher assignment references consistent after a verified account change.
        email_fields = ('email', 'user_email', 'student_email', 'teacher_email', 'guardian_email', 'guardian_email_2', 'parent_email')
        linked_entities = ('User', 'StaffProfile', 'PortalProfile', 'Student', 'Assignment', 'TimetableEntry', 'Attendance', 'Result', 'PortalRequest')
        entity_marks = ','.join('?' for _ in linked_entities)
        for field in email_fields:
            c.execute(
                f"UPDATE records SET data=json_set(data,'$.{field}',?),updated_date=? "
                f"WHERE entity IN ({entity_marks}) AND lower(COALESCE(json_extract(data,'$.{field}'),''))=?",
                (row['new_email'], now(), *linked_entities, old_email),
            )
        c.execute('UPDATE email_change_requests SET verified_at=? WHERE id=?',(now(),rid))
    audit(actor,'account_email_changed','auth_user',actor['id'],{'old_email':old_email,'new_email':row['new_email']})
    return jsonify(ok=True,email=row['new_email'])


@app.route('/api/finance/school-accounts', methods=['GET','POST'])
@login_required
def finance_school_accounts():
    user=current_user()
    if request.method == 'GET':
        with db() as c:
            if user['role'] in ('admin','principal','bursar'):
                rows=c.execute('SELECT * FROM school_payment_accounts ORDER BY submitted_at DESC').fetchall()
            else:
                rows=c.execute("SELECT * FROM school_payment_accounts WHERE status='active' ORDER BY purpose,bank_name").fetchall()
        return jsonify([dict(r) for r in rows])
    if user['role'] != 'bursar': return jsonify(error='Only the bursary can propose school payment accounts.'),403
    body=request.get_json(silent=True) or {}
    bank=str(body.get('bank_name') or '').strip(); name=str(body.get('account_name') or '').strip(); number=re.sub(r'\s+','',str(body.get('account_number') or ''))
    purpose=str(body.get('purpose') or 'school_fees').strip()
    instructions=str(body.get('instructions') or '').strip()
    if not bank or len(bank)>100 or not name or len(name)>150 or len(instructions)>500 or not re.fullmatch(r'\d{10}',number): return jsonify(error='Enter a valid bank name, account name, 10-digit Nigerian account number and instructions no longer than 500 characters.'),400
    if purpose not in ('school_fees','other_fees','general'): return jsonify(error='Invalid payment account purpose.'),400
    rid=str(uuid.uuid4())
    with db() as c:
        duplicate=c.execute("SELECT id FROM school_payment_accounts WHERE account_number=? AND purpose=? AND status IN ('pending','active') LIMIT 1",(number,purpose)).fetchone()
        if duplicate: return jsonify(error='This bank account is already pending or active for that payment purpose.'),409
        c.execute('INSERT INTO school_payment_accounts(id,bank_name,account_name,account_number,purpose,instructions,status,submitted_by,submitted_at) VALUES(?,?,?,?,?,?,?,?,?)',(rid,bank,name,number,purpose,instructions,'pending',user['id'],now()))
    audit(user,'school_payment_account_submitted','school_payment_account',rid,{'bank_name':bank,'purpose':purpose})
    notify_roles(('principal','admin'), 'approvals', 'School bank account needs approval',
                 f'The Bursary submitted a {purpose.replace("_", " ")} bank account for approval. Review it in the school payment accounts area.',
                 exclude_user_id=user['id'])
    return jsonify(ok=True,id=rid,status='pending',message='School payment account submitted for Principal approval.'),201

@app.post('/api/finance/school-accounts/<rid>/decision')
@role_required('principal')
def finance_school_account_decision(rid):
    body=request.get_json(silent=True) or {}; decision=str(body.get('decision') or '')
    if decision not in ('approved','rejected','inactive'): return jsonify(error='Decision must be approved, rejected or inactive.'),400
    with db() as c:
        row=c.execute('SELECT * FROM school_payment_accounts WHERE id=?',(rid,)).fetchone()
        if not row: return jsonify(error='School payment account not found.'),404
        if decision == 'inactive':
            if row['status'] != 'active': return jsonify(error='Only an active account can be deactivated.'),400
            status='inactive'
        else:
            if row['status'] != 'pending': return jsonify(error='Only pending account proposals can be approved or rejected.'),409
            status='active' if decision == 'approved' else 'rejected'
        c.execute('UPDATE school_payment_accounts SET status=?,reviewed_by=?,reviewed_at=?,decision_note=? WHERE id=?',(status,current_user()['id'],now(),str(body.get('note') or '')[:1000],rid))
    audit(current_user(),'school_payment_account_'+status,'school_payment_account',rid,{'bank_name':row['bank_name'],'purpose':row['purpose']})
    notify_user(row['submitted_by'], 'finance', f'School bank account {status}',
                f'Your proposed school bank account for {row["purpose"].replace("_", " ")} was {status}.')
    notify_roles(('admin','bursar'), 'approvals', 'School bank account decision recorded',
                 f'The Principal {status} a proposed {row["purpose"].replace("_", " ")} bank account.',
                 exclude_user_id=current_user()['id'])
    return jsonify(ok=True,status=status)

@app.route('/api/payroll/my-bank-details', methods=['GET','PUT'])
@login_required
def payroll_my_bank_details():
    user=current_user()
    if (user.get('primary_role') or user['role']) not in _staff_roles(): return jsonify(error='Only staff accounts can manage salary bank details.'),403
    with db() as c:
        staff=_staff_record_for_user(c,user)
        if not staff: return jsonify(error='Your staff profile is not linked to this login. Ask the school administrator to link it before adding payment details.'),404
        row=c.execute('SELECT encrypted_payload FROM staff_bank_details WHERE staff_id=?',(staff['id'],)).fetchone()
        pending = c.execute("SELECT id,status,submitted_at,decision_note FROM staff_bank_change_requests WHERE staff_id=? AND status='pending' ORDER BY submitted_at DESC LIMIT 1", (staff['id'],)).fetchone()
        if request.method == 'GET':
            details = {'bank_name':'','account_name':'','account_number':''}
            if row:
                try: details = json.loads(_bank_cipher().decrypt(row['encrypted_payload'].encode()).decode())
                except (InvalidToken,ValueError): return jsonify(error='Stored bank details cannot be decrypted. Contact the system administrator; do not overwrite them.'),500
            details['pending_change'] = dict(pending) if pending else None
            return jsonify(details)
        body=request.get_json(silent=True) or {}
        bank=str(body.get('bank_name') or '').strip(); name=str(body.get('account_name') or '').strip(); number=re.sub(r'\s+','',str(body.get('account_number') or ''))
        if not bank or len(bank)>100 or not name or len(name)>150 or not re.fullmatch(r'\d{10}',number): return jsonify(error='Enter a valid bank name, account name and 10-digit Nigerian account number.'),400
        if pending:
            return jsonify(error='You already have a bank-detail change waiting for Bursary review. Wait for the decision before submitting another change.'),409
        payload={'bank_name':bank,'account_name':name,'account_number':number}
        encrypted=_bank_cipher().encrypt(json.dumps(payload).encode()).decode()
        request_id=str(uuid.uuid4())
        try:
            c.execute('INSERT INTO staff_bank_change_requests(id,staff_id,user_id,encrypted_payload,status,submitted_at) VALUES(?,?,?,?,?,?)',(request_id,staff['id'],user['id'],encrypted,'pending',now()))
        except integrity_errors():
            c.rollback()
            return jsonify(error='A bank-detail change is already waiting for Bursary review.'),409
    audit(user,'staff_bank_details_change_submitted','StaffProfile',staff['id'],{'bank_name':bank,'request_id':request_id})
    notify_roles(('bursar',), 'finance', 'Staff bank details need review',
                 f'{user.get("full_name") or user.get("email")} submitted updated salary bank details. Review the pending bank-detail change in Bursary → Staff bank details.',
                 exclude_user_id=user['id'])
    return jsonify(ok=True,status='pending',message='Your updated bank details were sent to the Bursary for review. Your current approved details remain active until approval.',bank_name=bank,account_name=name,account_number=f'******{number[-4:]}')

@app.get('/api/payroll/staff-bank-details')
@role_required('bursar')
def payroll_staff_bank_details():
    """Only Bursary can decrypt staff payout details; include Admin login accounts too."""
    with db() as c:
        sync_portal_account_records(c)
        staff_rows=c.execute("SELECT r.id,r.data,s.encrypted_payload,s.updated_at FROM records r LEFT JOIN staff_bank_details s ON s.staff_id=r.id WHERE r.entity='StaffProfile' ORDER BY json_extract(r.data,'$.full_name') COLLATE NOCASE").fetchall()
        auth_rows=c.execute("SELECT id,email,full_name,role,account_status FROM auth_users WHERE role IN ('teacher','staff','principal','bursar','librarian','boarding_staff','school_nurse','admin') ORDER BY full_name,email").fetchall()
        output=[]
        seen_emails=set()
        for row in staff_rows:
            try: profile=json.loads(row['data'])
            except Exception: continue
            email=str(profile.get('email') or '').lower()
            seen_emails.add(email)
            details={}
            if row['encrypted_payload']:
                try: details=json.loads(_bank_cipher().decrypt(row['encrypted_payload'].encode()).decode())
                except (InvalidToken,ValueError): details={'error':'Unable to decrypt stored details'}
            output.append({'staff_id':row['id'],'staff_name':profile.get('full_name') or 'Staff member','role':profile.get('role') or '', 'email':profile.get('email') or '', 'bank_name':details.get('bank_name',''),'account_name':details.get('account_name',''),'account_number':details.get('account_number',''),'updated_at':row['updated_at'] or ''})
        for account in auth_rows:
            email=str(account['email'] or '').lower()
            if email in seen_emails: continue
            bank_row=c.execute('SELECT encrypted_payload,updated_at FROM staff_bank_details WHERE staff_id=?',(account['id'],)).fetchone()
            details={}
            if bank_row and bank_row['encrypted_payload']:
                try: details=json.loads(_bank_cipher().decrypt(bank_row['encrypted_payload'].encode()).decode())
                except (InvalidToken,ValueError): details={'error':'Unable to decrypt stored details'}
            output.append({'staff_id':account['id'],'staff_name':account['full_name'] or 'Staff member','role':account['role'] or '', 'email':account['email'] or '', 'bank_name':details.get('bank_name',''),'account_name':details.get('account_name',''),'account_number':details.get('account_number',''),'updated_at':(bank_row['updated_at'] if bank_row else '') or ''})
    return jsonify(output)


@app.get('/api/payroll/staff-bank-change-requests')
@role_required('bursar')
def payroll_staff_bank_change_requests():
    with db() as c:
        rows = c.execute("SELECT q.*,a.email,a.full_name,a.role FROM staff_bank_change_requests q LEFT JOIN auth_users a ON a.id=q.user_id WHERE q.status='pending' ORDER BY q.submitted_at ASC").fetchall()
    output=[]
    for row in rows:
        try: details=json.loads(_bank_cipher().decrypt(row['encrypted_payload'].encode()).decode())
        except (InvalidToken,ValueError): details={'error':'Unable to decrypt submitted bank details'}
        output.append({'id':row['id'],'staff_id':row['staff_id'],'staff_name':row['full_name'] or row['email'],'email':row['email'],'role':row['role'],'submitted_at':row['submitted_at'],**details})
    return jsonify(output)


@app.post('/api/payroll/staff-bank-change-requests/<request_id>/decision')
@role_required('bursar')
def payroll_staff_bank_change_decision(request_id):
    body=request.get_json(silent=True) or {}
    decision=str(body.get('decision') or '').lower()
    if decision not in ('approved','rejected'):
        return jsonify(error='Choose approved or rejected.'),400
    actor=current_user()
    with db() as c:
        row=c.execute("SELECT * FROM staff_bank_change_requests WHERE id=? AND status='pending'",(request_id,)).fetchone()
        if not row: return jsonify(error='Pending bank-detail change was not found.'),404
        if row['user_id']==actor['id']: return jsonify(error='You cannot approve or reject your own bank-detail change.'),403
        if decision=='approved':
            c.execute('INSERT INTO staff_bank_details(staff_id,encrypted_payload,updated_at,updated_by) VALUES(?,?,?,?) ON CONFLICT(staff_id) DO UPDATE SET encrypted_payload=excluded.encrypted_payload,updated_at=excluded.updated_at,updated_by=excluded.updated_by',(row['staff_id'],row['encrypted_payload'],now(),actor['id']))
        c.execute('UPDATE staff_bank_change_requests SET status=?,reviewed_by=?,reviewed_at=?,decision_note=? WHERE id=?',(decision,actor['id'],now(),str(body.get('note') or '')[:1000],request_id))
        target=c.execute('SELECT id,email FROM auth_users WHERE id=?',(row['user_id'],)).fetchone()
    audit(actor,'staff_bank_details_change_'+decision,'StaffProfile',row['staff_id'],{'request_id':request_id,'note':str(body.get('note') or '')[:1000]})
    if target:
        notify_user(target['id'],'finance',f'Staff bank details {decision}',f'Your updated salary bank details were {decision} by the Bursary.'+(f' Note: {body.get("note")}' if body.get('note') else ''))
    return jsonify(ok=True,status=decision)

@app.get('/api/payroll/history')
@login_required
def payroll_history():
    user=current_user()
    with db() as c:
        profiles=c.execute('SELECT * FROM salary_profiles ORDER BY effective_from DESC').fetchall()
        payments=c.execute('SELECT * FROM salary_payment_records ORDER BY paid_on DESC,created_at DESC').fetchall()
        staff_row=c.execute("SELECT id,data FROM records WHERE entity='StaffProfile' AND lower(json_extract(data,'$.email'))=?",(user['email'].lower(),)).fetchone()
    if user['role'] not in ('admin','principal','bursar'):
        staff_ids={user['id']}
        if staff_row: staff_ids.add(staff_row['id'])
        profiles=[r for r in profiles if r['staff_id'] in staff_ids or r['staff_id'].lower()==user['email'].lower()]
        payments=[r for r in payments if r['staff_id'] in staff_ids or r['staff_id'].lower()==user['email'].lower()]
    return jsonify(profiles=[dict(r) for r in profiles],payments=[dict(r) for r in payments])

@app.post('/api/payroll/payments/process')
@role_required('bursar')
def payroll_payment_process():
    b=request.get_json(silent=True) or {}; approval_id=str(b.get('approval_id','')).strip(); paid_on=str(b.get('paid_on','')).strip(); method=str(b.get('method','')).strip(); period=str(b.get('period','')).strip()
    try: amount=float(b.get('amount'))
    except (TypeError,ValueError): return jsonify(error='Payment amount must be numeric.'),400
    if amount<=0 or not paid_on: return jsonify(error='A positive amount and payment date are required.'),400
    with db() as c:
        row=c.execute("SELECT * FROM approval_requests WHERE id=? AND kind='salary_payment' AND status IN ('approved','partial')",(approval_id,)).fetchone()
        if not row: return jsonify(error='An approved salary-payment proposal is required.'),404
        payload=json.loads(row['payload_json']); authorized=float(payload.get('amount') or 0); already=c.execute('SELECT COALESCE(SUM(amount),0) AS total FROM salary_payment_records WHERE approval_id=?',(approval_id,)).fetchone()['total']
        if amount+already>authorized+0.00001: return jsonify(error=f'Payment exceeds the approved balance of {max(authorized-already,0):.2f}.'),400
        staff_id=str(payload.get('staff_id','')); staff_name=str(payload.get('staff_name') or staff_id)
        if not staff_id: return jsonify(error='Approved proposal has no staff member.'),400
        pid=str(uuid.uuid4()); c.execute('INSERT INTO salary_payment_records(id,approval_id,staff_id,staff_name,amount,paid_on,method,period,processed_by,created_at) VALUES(?,?,?,?,?,?,?,?,?,?)',(pid,approval_id,staff_id,staff_name,amount,paid_on,method,period,current_user()['id'],now()))
        total=already+amount; status='completed' if total+0.00001>=authorized else 'partial'
        c.execute('UPDATE approval_requests SET status=? WHERE id=?',(status,approval_id))
    audit(current_user(),'salary_payment_processed','salary_payment',pid,{'approval_id':approval_id,'amount':amount,'status':status})
    with db() as c:
        staff_row = c.execute("SELECT data FROM records WHERE entity='StaffProfile' AND id=?", (staff_id,)).fetchone()
    if staff_row:
        staff_email = json.loads(staff_row['data']).get('email')
        notify_email(staff_email, 'finance', 'Staff salary payment processed',
                     f'A salary payment of {amount:.2f} was processed for {staff_name}.')
    else:
        notify_user(staff_id, 'finance', 'Staff salary payment processed',
                    f'A salary payment of {amount:.2f} was processed for {staff_name}.')
    return jsonify(id=pid,status=status,paid_total=total,approved_amount=authorized,remaining=max(authorized-total,0)),201

def _boarding_settings(conn):
    row=conn.execute("SELECT data FROM records WHERE entity='SchoolSettings' ORDER BY updated_date DESC LIMIT 1").fetchone()
    return json.loads(row['data']) if row else {}


def _boarding_enabled(settings):
    return settings.get('boarding_mode','day_only') in ('boarding_only','day_boarding')


def _is_boarder(student, settings):
    mode=settings.get('boarding_mode','day_only')
    return mode=='boarding_only' or (mode=='day_boarding' and student.get('boarding_status')=='boarder')


def _boarding_allocation_error(conn, student, exclude_id=None):
    settings=_boarding_settings(conn)
    mode=settings.get('boarding_mode','day_only')
    if mode=='day_only':
        if student.get('boarding_status')=='boarder' and student.get('boarding_house_id'):
            return 'Enable boarding in School Settings before assigning a boarding house.'
        return None
    status='boarder' if mode=='boarding_only' else student.get('boarding_status','day')
    if status not in ('day','boarder'):
        return 'Choose Day student or Boarder.'
    if status=='day':
        if student.get('boarding_house_id') or student.get('boarding_room_id') or student.get('boarding_bed'):
            return 'Day students cannot be assigned a boarding house, room, or bed.'
        return None
    house_id=str(student.get('boarding_house_id') or '')
    room_id=str(student.get('boarding_room_id') or '')
    if not house_id and not room_id and not student.get('boarding_bed'):
        return None
    house_row=conn.execute("SELECT data FROM records WHERE id=? AND entity='BoardingHouse'",(house_id,)).fetchone()
    if not house_row:
        return 'Choose an existing boarding house for this boarder.'
    house=json.loads(house_row['data'])
    if house.get('active') is False:
        return 'The selected boarding house is inactive.'
    if house.get('gender') not in (None,'','Mixed',student.get('gender')):
        return 'The selected house is not available for this student.'
    house_capacity=house.get('capacity')
    if house_capacity is not None:
        try: house_capacity=int(house_capacity)
        except (TypeError,ValueError): return 'House capacity must be a whole number.'
        occupied=0
        for other in conn.execute("SELECT id,data FROM records WHERE entity='Student'").fetchall():
            if other['id']==exclude_id: continue
            other_student=json.loads(other['data'])
            if _is_boarder(other_student,settings) and other_student.get('boarding_house_id')==house_id and other_student.get('status','Active')=='Active':
                occupied+=1
        if occupied>=house_capacity: return 'The selected boarding house is at capacity.'
    if room_id:
        room_row=conn.execute("SELECT data FROM records WHERE id=? AND entity='BoardingRoom'",(room_id,)).fetchone()
        if not room_row:
            return 'Choose an existing room for this boarder.'
        room=json.loads(room_row['data'])
        if room.get('house_id')!=house_id or room.get('active') is False:
            return 'Choose an active room in the selected house.'
        bed=str(student.get('boarding_bed') or '').strip()
        labels=room.get('bed_labels') or []
        if bed and labels and bed not in labels:
            return 'Choose a bed label configured for the selected room.'
        if bed:
            for other in conn.execute("SELECT id,data FROM records WHERE entity='Student'").fetchall():
                if other['id']==exclude_id:
                    continue
                other_student=json.loads(other['data'])
                if _is_boarder(other_student,settings) and other_student.get('boarding_room_id')==room_id and other_student.get('boarding_bed')==bed:
                    return 'That bed is already assigned to another boarder.'
        capacity=room.get('capacity')
        if capacity is not None:
            try: capacity=int(capacity)
            except (TypeError,ValueError): return 'Room capacity must be a whole number.'
            occupied=0
            for other in conn.execute("SELECT id,data FROM records WHERE entity='Student'").fetchall():
                if other['id']==exclude_id: continue
                other_student=json.loads(other['data'])
                if _is_boarder(other_student,settings) and other_student.get('boarding_room_id')==room_id and other_student.get('status','Active')=='Active':
                    occupied+=1
            if occupied>=capacity: return 'The selected room is at capacity.'
    return None


def _boarding_permission(user, privilege='manage_boarding'):
    if not user:
        return False
    if user.get('role')=='principal':
        return True
    if user.get('role')=='admin' and not is_restricted_admin(user):
        return True
    if user.get('role')=='boarding_staff' and privilege=='manage_boarding':
        return True
    return has_staff_privilege(user,privilege)


def _boarding_student_row(conn, student_id):
    row=conn.execute("SELECT id,data FROM records WHERE entity='Student' AND id=?",(str(student_id),)).fetchone()
    if not row:
        return None
    student=json.loads(row['data'])
    student['id']=row['id']
    return student


def _boarding_datetime(value):
    try:
        parsed=datetime.fromisoformat(str(value).replace('Z','+00:00'))
        return parsed
    except (TypeError,ValueError):
        return None


def _student_health_access(user, conn):
    role=str((user or {}).get('role') or '')
    if role=='school_nurse':
        return True
    if role not in ('admin','principal') or is_restricted_admin(user,conn):
        return False
    active_nurse=conn.execute(
        "SELECT 1 FROM auth_users WHERE role='school_nurse' AND account_status='active' LIMIT 1"
    ).fetchone()
    return active_nurse is None


@app.get('/api/health/students')
@login_required
def student_health_students():
    user=current_user()
    try:
        limit=min(max(int(request.args.get('limit',50)),1),100)
        offset=min(max(int(request.args.get('offset',0)),0),100000)
    except (TypeError,ValueError):
        return jsonify(error='Invalid result limit or offset.'),400
    query=str(request.args.get('q') or '').strip().casefold()
    if len(query)>120:
        return jsonify(error='Student search text must not exceed 120 characters.'),400
    with db() as c:
        if not _student_health_access(user,c):
            return jsonify(error='Student health access is restricted to the School Nurse; Admin or Principal access is available only when no active School Nurse is assigned.'),403
        where="r.entity='Student'"
        params=[]
        if query:
            where += " AND (lower(COALESCE(json_extract(r.data,'$.full_name'),'')) LIKE ? OR lower(COALESCE(json_extract(r.data,'$.admission_no'),'')) LIKE ?)"
            pattern=f'%{query}%'
            params.extend((pattern,pattern))
        total=c.execute(f'SELECT COUNT(*) AS count FROM records r WHERE {where}',params).fetchone()['count']
        rows=c.execute(
            f"SELECT r.id,r.data,CASE WHEN h.student_id IS NULL THEN 0 ELSE 1 END AS has_health_record "
            f"FROM records r LEFT JOIN student_health_records h ON h.student_id=r.id "
            f"WHERE {where} ORDER BY lower(COALESCE(json_extract(r.data,'$.full_name'),'')),r.id LIMIT ? OFFSET ?",
            (*params,limit,offset),
        ).fetchall()
        students=[]
        for row in rows:
            try:
                details=json.loads(row['data'])
            except json.JSONDecodeError:
                continue
            students.append({
                'id':row['id'],
                'full_name':str(details.get('full_name') or 'Unnamed student'),
                'admission_no':str(details.get('admission_no') or ''),
                'class_name':str(details.get('class_arm_name') or details.get('level') or ''),
                'has_health_record':bool(row['has_health_record']),
            })
    return jsonify(items=students,total=total,limit=limit,offset=offset)


@app.route('/api/health/records/<student_id>',methods=['GET','PUT'])
@login_required
def student_health_record(student_id):
    user=current_user()
    with db() as c:
        if not _student_health_access(user,c):
            return jsonify(error='Student health access is restricted to the School Nurse; Admin or Principal access is available only when no active School Nurse is assigned.'),403
        student=c.execute("SELECT id FROM records WHERE entity='Student' AND id=?",(str(student_id),)).fetchone()
        if not student:
            return jsonify(error='Student record not found.'),404
        row=c.execute('SELECT encrypted_payload,updated_at FROM student_health_records WHERE student_id=?',(str(student_id),)).fetchone()
        health={}
        if row:
            try:
                health=json.loads(_student_health_cipher().decrypt(row['encrypted_payload'].encode()).decode())
            except (InvalidToken,UnicodeDecodeError,json.JSONDecodeError):
                app.logger.exception('Unable to decrypt a student health record.')
                return jsonify(error='Stored health details cannot be decrypted. Contact the system administrator; do not overwrite them.'),500
            if not isinstance(health,dict):
                app.logger.error('A student health record has an invalid decrypted payload.')
                return jsonify(error='Stored health details are invalid. Contact the system administrator; do not overwrite them.'),500
        if request.method=='GET':
            updated_at=row['updated_at'] if row else None
        else:
            body=request.get_json(silent=True)
            if not isinstance(body,dict) or not body:
                return jsonify(error='Provide at least one health-record field to save.'),400
            field_limits={
                'allergies':1000,
                'medical_conditions':2000,
                'medication_notes':1500,
                'emergency_contact_name':160,
                'emergency_contact_phone':80,
                'care_instructions':1500,
            }
            if set(body)-set(field_limits)-{'blood_group','consent_on_file'}:
                return jsonify(error='The request contains unsupported health-record fields.'),400
            updated=dict(health)
            for field,maximum in field_limits.items():
                if field in body:
                    value=body[field]
                    if not isinstance(value,str) or len(value.strip())>maximum:
                        return jsonify(error=f'{field.replace("_"," ").title()} must be text no longer than {maximum} characters.'),400
                    updated[field]=value.strip()
            if 'blood_group' in body:
                blood_group=body['blood_group']
                if not isinstance(blood_group,str) or blood_group not in ('','A+','A-','B+','B-','AB+','AB-','O+','O-','Unknown'):
                    return jsonify(error='Choose a valid blood group or Unknown.'),400
                updated['blood_group']=blood_group
            if 'consent_on_file' in body:
                if not isinstance(body['consent_on_file'],bool):
                    return jsonify(error='Consent on file must be confirmed as yes or no.'),400
                updated['consent_on_file']=body['consent_on_file']
            stamp=now()
            encrypted=_student_health_cipher().encrypt(json.dumps(updated).encode()).decode()
            c.execute(
                'INSERT INTO student_health_records(student_id,encrypted_payload,updated_at,updated_by) VALUES(?,?,?,?) '
                'ON CONFLICT(student_id) DO UPDATE SET encrypted_payload=excluded.encrypted_payload,updated_at=excluded.updated_at,updated_by=excluded.updated_by',
                (str(student_id),encrypted,stamp,user['id']),
            )
            health=updated
            updated_at=stamp
        action='student_health_record_viewed' if request.method=='GET' else 'student_health_record_updated'
        _write_audit(c,user,action,'student_health_record',str(student_id))
    return jsonify(student_id=str(student_id),record=health,updated_at=updated_at)


def _external_exam_candidate_json(conn, row):
    student=json.loads(row['student_data'])
    subjects=conn.execute(
        'SELECT subject,grade,score,result_date FROM external_exam_subjects WHERE candidate_id=? ORDER BY subject',
        (row['id'],),
    ).fetchall()
    return {
        'id':row['id'],
        'student_id':row['student_id'],
        'student_name':str(student.get('full_name') or 'Unknown student'),
        'admission_no':str(student.get('admission_no') or ''),
        'class_name':str(student.get('class_arm_name') or student.get('level') or ''),
        'exam_type':row['exam_type'],
        'exam_year':row['exam_year'],
        'candidate_number':row['candidate_number'] or '',
        'exam_center':row['exam_center'],
        'subjects':[dict(subject) for subject in subjects],
        'created_at':row['created_at'],
        'updated_at':row['updated_at'],
    }


@app.get('/api/external-exams')
@admin_required
def external_exam_list():
    exam_type=str(request.args.get('type') or '').strip().upper()
    if exam_type and exam_type not in ('WAEC','NECO','BECE'):
        return jsonify(error='Choose WAEC, NECO or BECE.'),400
    year_value=str(request.args.get('year') or '').strip()
    if year_value:
        try:
            exam_year=int(year_value)
        except ValueError:
            return jsonify(error='Enter a valid examination year.'),400
    else:
        exam_year=None
    clauses=["s.entity='Student'"]
    params=[]
    if exam_type:
        clauses.append('c.exam_type=?')
        params.append(exam_type)
    if exam_year is not None:
        clauses.append('c.exam_year=?')
        params.append(exam_year)
    with db() as c:
        rows=c.execute(
            'SELECT c.*,s.data AS student_data FROM external_exam_candidates c '
            'JOIN records s ON s.id=c.student_id WHERE '+' AND '.join(clauses)+
            ' ORDER BY c.exam_year DESC,c.exam_type,s.data LIMIT 1000',
            params,
        ).fetchall()
        candidates=[_external_exam_candidate_json(c,row) for row in rows]
    return jsonify(candidates)


@app.post('/api/external-exams')
@admin_required
def external_exam_candidate_create():
    user=current_user()
    body=request.get_json(silent=True)
    if not isinstance(body,dict):
        return jsonify(error='Provide candidate details as a JSON object.'),400
    allowed={'student_id','exam_type','exam_year','candidate_number','exam_center','subjects'}
    if set(body)-allowed:
        return jsonify(error='The request contains unsupported candidate fields.'),400
    exam_type=str(body.get('exam_type') or '').strip().upper()
    if exam_type not in ('WAEC','NECO','BECE'):
        return jsonify(error='Choose WAEC, NECO or BECE.'),400
    year_value=body.get('exam_year')
    if isinstance(year_value,bool) or not re.fullmatch(r'\d{4}',str(year_value or '').strip()):
        return jsonify(error='Enter a valid examination year.'),400
    exam_year=int(year_value)
    if exam_year<1990 or exam_year>datetime.now().year+2:
        return jsonify(error='Examination year must be between 1990 and two years from now.'),400
    student_id=str(body.get('student_id') or '').strip()
    candidate_number=body.get('candidate_number') or ''
    exam_center=body.get('exam_center') or ''
    subjects=body.get('subjects')
    if not isinstance(candidate_number,str) or not isinstance(exam_center,str):
        return jsonify(error='Candidate number and examination centre must be text.'),400
    candidate_number=candidate_number.strip()
    exam_center=exam_center.strip()
    if not student_id or len(candidate_number)>80 or len(exam_center)>200:
        return jsonify(error='Choose a student and keep candidate number and centre within the allowed length.'),400
    if not isinstance(subjects,list) or not subjects or len(subjects)>30:
        return jsonify(error='Add between 1 and 30 registered subjects.'),400
    normalized_subjects=[]
    seen=set()
    for subject in subjects:
        if not isinstance(subject,str) or not subject.strip() or len(subject.strip())>80:
            return jsonify(error='Each subject must be text no longer than 80 characters.'),400
        value=subject.strip()
        if value.casefold() in seen:
            return jsonify(error=f'{value} is listed more than once.'),400
        seen.add(value.casefold())
        normalized_subjects.append(value)
    candidate_number=candidate_number or None
    with db() as c:
        student=c.execute("SELECT id FROM records WHERE entity='Student' AND id=?",(student_id,)).fetchone()
        if not student:
            return jsonify(error='Student record not found.'),404
        exists=c.execute(
            'SELECT id FROM external_exam_candidates WHERE student_id=? AND exam_type=? AND exam_year=?',
            (student_id,exam_type,exam_year),
        ).fetchone()
        if exists:
            return jsonify(error='This student already has a candidate record for that examination and year.'),409
        if candidate_number:
            duplicate=c.execute(
                'SELECT id FROM external_exam_candidates WHERE exam_type=? AND exam_year=? AND lower(candidate_number)=lower(?)',
                (exam_type,exam_year,candidate_number),
            ).fetchone()
            if duplicate:
                return jsonify(error='That candidate number is already assigned for this examination and year.'),409
        candidate_id=str(uuid.uuid4())
        stamp=now()
        try:
            c.execute(
                'INSERT INTO external_exam_candidates(id,student_id,exam_type,exam_year,candidate_number,exam_center,created_by,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?)',
                (candidate_id,student_id,exam_type,exam_year,candidate_number,exam_center,user['id'],stamp,stamp),
            )
        except integrity_errors():
            return jsonify(error='A candidate record with that student or candidate number already exists.'),409
        for subject in normalized_subjects:
            c.execute(
                'INSERT INTO external_exam_subjects(id,candidate_id,subject,updated_at,updated_by) VALUES(?,?,?,?,?)',
                (str(uuid.uuid4()),candidate_id,subject,stamp,user['id']),
            )
        row=c.execute(
            'SELECT c.*,s.data AS student_data FROM external_exam_candidates c JOIN records s ON s.id=c.student_id WHERE c.id=?',
            (candidate_id,),
        ).fetchone()
        output=_external_exam_candidate_json(c,row)
        _write_audit(c,user,'external_exam_candidate_registered','external_exam_candidate',candidate_id,{'exam_type':exam_type,'exam_year':exam_year})
    return jsonify(output),201


@app.put('/api/external-exams/<candidate_id>/results')
@admin_required
def external_exam_results_update(candidate_id):
    user=current_user()
    body=request.get_json(silent=True)
    if not isinstance(body,dict) or set(body)-{'results'}:
        return jsonify(error='Provide results as a JSON object with no unsupported fields.'),400
    results=body.get('results')
    if not isinstance(results,list) or len(results)>30:
        return jsonify(error='Provide a valid list of up to 30 examination subject results.'),400
    with db() as c:
        candidate=c.execute('SELECT id FROM external_exam_candidates WHERE id=?',(candidate_id,)).fetchone()
        if not candidate:
            return jsonify(error='External examination candidate not found.'),404
        registered=c.execute(
            'SELECT id,subject FROM external_exam_subjects WHERE candidate_id=?',
            (candidate_id,),
        ).fetchall()
        subjects={row['subject'].casefold():row for row in registered}
        seen=set()
        stamp=now()
        for result in results:
            if not isinstance(result,dict):
                return jsonify(error='Each result must be an object.'),400
            subject=str(result.get('subject') or '').strip()
            canonical=subjects.get(subject.casefold())
            if not canonical:
                return jsonify(error=f'{subject or "Unknown subject"} is not registered for this candidate.'),400
            if subject.casefold() in seen:
                return jsonify(error=f'{subject} is listed more than once.'),400
            seen.add(subject.casefold())
            grade=result.get('grade','')
            if not isinstance(grade,str) or len(grade.strip())>20:
                return jsonify(error='Grade must be text no longer than 20 characters.'),400
            score_value=result.get('score')
            if score_value in ('',None):
                score=None
            elif isinstance(score_value,bool):
                return jsonify(error='Score must be a number from 0 to 100.'),400
            else:
                try:
                    score=float(score_value)
                except (TypeError,ValueError):
                    return jsonify(error='Score must be a number from 0 to 100.'),400
                if not 0<=score<=100:
                    return jsonify(error='Score must be a number from 0 to 100.'),400
            result_date=str(result.get('result_date') or '').strip()
            if result_date and not _valid_iso_date(result_date):
                return jsonify(error='Result date must use YYYY-MM-DD format.'),400
            c.execute(
                'UPDATE external_exam_subjects SET grade=?,score=?,result_date=?,updated_at=?,updated_by=? WHERE id=?',
                (grade.strip(),score,result_date or None,stamp,user['id'],canonical['id']),
            )
        c.execute('UPDATE external_exam_candidates SET updated_at=? WHERE id=?',(stamp,candidate_id))
        row=c.execute(
            'SELECT c.*,s.data AS student_data FROM external_exam_candidates c JOIN records s ON s.id=c.student_id WHERE c.id=?',
            (candidate_id,),
        ).fetchone()
        output=_external_exam_candidate_json(c,row)
        _write_audit(c,user,'external_exam_results_updated','external_exam_candidate',candidate_id,{'count':len(results)})
    return jsonify(output)


@app.get('/api/boarding/overview')
@login_required
def boarding_overview():
    user=current_user()
    if not _boarding_permission(user):
        return jsonify(error='Boarding staff access is required.'),403
    with db() as c:
        settings=_boarding_settings(c)
        if not _boarding_enabled(settings):
            return jsonify(error='Boarding features are disabled for this school.'),409
        house_rows=c.execute("SELECT id,data FROM records WHERE entity='BoardingHouse'").fetchall()
        room_rows=c.execute("SELECT id,data FROM records WHERE entity='BoardingRoom'").fetchall()
        student_rows=c.execute("SELECT id,data FROM records WHERE entity='Student'").fetchall()
        staff_rows=c.execute("SELECT id,email,full_name,role FROM auth_users WHERE role IN ('boarding_staff','principal','admin','staff','teacher') AND account_status='active' ORDER BY full_name,email").fetchall()
        attendance=c.execute("SELECT attendance_date,COUNT(*) AS total,SUM(CASE WHEN status IN ('present','late') THEN 1 ELSE 0 END) AS present FROM boarding_attendance GROUP BY attendance_date ORDER BY attendance_date DESC LIMIT 30").fetchall()
        houses=[dict(json.loads(row['data']),id=row['id']) for row in house_rows]
        rooms=[dict(json.loads(row['data']),id=row['id']) for row in room_rows]
        students=[]
        for row in student_rows:
            student=json.loads(row['data'])
            if _is_boarder(student,settings) and student.get('status','Active')=='Active':
                student.update(id=row['id'],boarding_status='boarder')
                students.append(student)
        occupants={}
        for student in students:
            room_id=str(student.get('boarding_room_id') or '')
            if room_id:
                occupants[room_id]=occupants.get(room_id,0)+1
    return jsonify(
        boarding_mode=settings.get('boarding_mode','day_only'),
        houses=houses,
        rooms=[dict(room,occupancy=occupants.get(room['id'],0)) for room in rooms],
        students=students,
        staff=[dict(row) for row in staff_rows],
        attendance=[dict(row) for row in attendance],
    )


@app.get('/api/boarding/attendance')
@login_required
def boarding_attendance_list():
    if not _boarding_permission(current_user()):
        return jsonify(error='Boarding staff access is required.'),403
    date_text=str(request.args.get('date') or datetime.now().date().isoformat())
    if not _valid_iso_date(date_text):
        return jsonify(error='Choose a valid attendance date.'),400
    with db() as c:
        settings=_boarding_settings(c)
        if not _boarding_enabled(settings):
            return jsonify(error='Boarding features are disabled for this school.'),409
        rows=c.execute("SELECT * FROM boarding_attendance WHERE attendance_date=? ORDER BY student_id",(date_text,)).fetchall()
    return jsonify([dict(row) for row in rows])


@app.post('/api/boarding/attendance')
@login_required
def boarding_attendance_save():
    user=current_user()
    if not _boarding_permission(user):
        return jsonify(error='Boarding staff access is required.'),403
    body=request.get_json(silent=True) or {}
    date_text=str(body.get('date') or '')
    entries=body.get('entries')
    if not _valid_iso_date(date_text) or not isinstance(entries,list) or not entries:
        return jsonify(error='A valid date and at least one student attendance entry are required.'),400
    seen=set()
    with db() as c:
        settings=_boarding_settings(c)
        if not _boarding_enabled(settings):
            return jsonify(error='Boarding features are disabled for this school.'),409
        stamp=now()
        for entry in entries:
            if not isinstance(entry,dict):
                return jsonify(error='Each attendance entry must be an object.'),400
            student_id=str(entry.get('student_id') or '')
            status=str(entry.get('status') or '')
            note=str(entry.get('note') or '').strip()
            if student_id in seen:
                return jsonify(error='A student may appear only once in the attendance register.'),400
            seen.add(student_id)
            if status not in ('present','absent','late','away') or len(note)>500:
                return jsonify(error='Use a supported status and keep notes under 500 characters.'),400
            student=_boarding_student_row(c,student_id)
            if not student or not _is_boarder(student,settings):
                return jsonify(error='Boarding attendance can only be recorded for an enrolled boarder.'),400
            c.execute("INSERT INTO boarding_attendance(id,student_id,attendance_date,status,note,recorded_by,recorded_at) VALUES(?,?,?,?,?,?,?) ON CONFLICT(student_id,attendance_date) DO UPDATE SET status=excluded.status,note=excluded.note,recorded_by=excluded.recorded_by,recorded_at=excluded.recorded_at",
                      (str(uuid.uuid4()),student_id,date_text,status,note,user['id'],stamp))
    audit(user,'boarding_roll_call_saved','boarding_attendance',date_text,{'students':len(entries)})
    return jsonify(ok=True,saved=len(entries))


def boarding_leave_rows_for_student(student_id):
    with db() as c:
        rows=c.execute("SELECT * FROM boarding_leave_requests WHERE student_id=? ORDER BY created_at DESC",(student_id,)).fetchall()
    return [dict(row) for row in rows]


@app.get('/api/boarding/mine')
@login_required
def boarding_my_record():
    user=current_user()
    student_id=str(request.args.get('student_id') or '')
    linked=linked_students(user)
    student=next((item for item in linked if str(item.get('_record_id') or item.get('id') or '')==student_id),None)
    if not student:
        return jsonify(error='This student is not linked to your account.'),403
    with db() as c:
        settings=_boarding_settings(c)
        if not _boarding_enabled(settings):
            return jsonify(error='Boarding features are disabled for this school.'),409
        is_boarder=_is_boarder(student,settings)
        if not is_boarder:
            return jsonify(boarding_enabled=True,is_boarder=False,boarding_mode=settings.get('boarding_mode','day_only'))
        house_row=c.execute("SELECT data FROM records WHERE id=? AND entity='BoardingHouse'",(str(student.get('boarding_house_id') or ''),)).fetchone()
        room_row=c.execute("SELECT data FROM records WHERE id=? AND entity='BoardingRoom'",(str(student.get('boarding_room_id') or ''),)).fetchone()
        attendance=c.execute("SELECT attendance_date,status,note FROM boarding_attendance WHERE student_id=? ORDER BY attendance_date DESC LIMIT 60",(student_id,)).fetchall()
    student['id']=student_id
    leave_rows=boarding_leave_rows_for_student(student_id)
    return jsonify(
        boarding_enabled=True,is_boarder=True,boarding_mode=settings.get('boarding_mode','day_only'),
        house=json.loads(house_row['data']) if house_row else None,
        room=json.loads(room_row['data']) if room_row else None,
        bed=student.get('boarding_bed') or '',
        attendance=[dict(row) for row in attendance],
        leave_requests=leave_rows,
    )


@app.get('/api/boarding/leave')
@login_required
def boarding_leave_list():
    user=current_user()
    with db() as c:
        settings=_boarding_settings(c)
        if not _boarding_enabled(settings):
            return jsonify(error='Boarding features are disabled for this school.'),409
        if user['role'] in ('student','parent'):
            linked=linked_students(user)
            ids={str(student.get('_record_id') or student.get('id') or '') for student in linked if _is_boarder(student,settings)}
            if not ids:
                return jsonify([])
            marks=','.join('?' for _ in ids)
            rows=c.execute(f"SELECT * FROM boarding_leave_requests WHERE student_id IN ({marks}) ORDER BY created_at DESC",(tuple(ids))).fetchall()
        elif _boarding_permission(user):
            rows=c.execute("SELECT * FROM boarding_leave_requests ORDER BY created_at DESC").fetchall()
        else:
            return jsonify(error='You do not have permission to view boarding leave requests.'),403
        students={row['id']:json.loads(row['data']) for row in c.execute("SELECT id,data FROM records WHERE entity='Student'").fetchall()}
    return jsonify([dict(row,student_name=(students.get(row['student_id']) or {}).get('full_name','')) for row in rows])


@app.post('/api/boarding/leave')
@login_required
def boarding_leave_create():
    user=current_user()
    body=request.get_json(silent=True) or {}
    student_id=str(body.get('student_id') or '')
    departure=_boarding_datetime(body.get('departure_at'))
    return_time=_boarding_datetime(body.get('return_at'))
    reason=str(body.get('reason') or '').strip()
    destination=str(body.get('destination') or '').strip()
    if not student_id or not departure or not return_time or departure>=return_time or not reason or len(reason)>1000 or len(destination)>300:
        return jsonify(error='Enter a student, reason, destination (up to 300 characters), and valid departure/return times.'),400
    with db() as c:
        settings=_boarding_settings(c)
        if not _boarding_enabled(settings):
            return jsonify(error='Boarding features are disabled for this school.'),409
        student=_boarding_student_row(c,student_id)
        linked={str(item.get('_record_id') or item.get('id') or '') for item in linked_students(user)}
        if not student or not _is_boarder(student,settings) or (user['role'] in ('student','parent') and student_id not in linked):
            return jsonify(error='You can request leave only for a boarder linked to your account.'),403
        if user['role'] not in ('student','parent') and not _boarding_permission(user):
            return jsonify(error='You do not have permission to create a leave request.'),403
        request_id=str(uuid.uuid4())
        stamp=now()
        c.execute('INSERT INTO boarding_leave_requests(id,student_id,requested_by,reason,destination,departure_at,return_at,created_at) VALUES(?,?,?,?,?,?,?,?)',
                  (request_id,student_id,user['id'],reason,destination,departure.isoformat(),return_time.isoformat(),stamp))
    audit(user,'boarding_leave_requested','boarding_leave',request_id,{'student_id':student_id,'departure_at':departure.isoformat(),'return_at':return_time.isoformat()})
    notify_roles(('boarding_staff','principal','admin'),'operations','Boarding leave request submitted',
                 f'{student.get("full_name") or "A boarder"} has requested leave from campus.',
                 exclude_user_id=user['id'],action_label='Review request',action_url='/boarding')
    return jsonify(id=request_id,status='pending'),201


@app.post('/api/boarding/leave/<request_id>/decision')
@login_required
def boarding_leave_decision(request_id):
    user=current_user()
    body=request.get_json(silent=True) or {}
    decision=str(body.get('decision') or '')
    note=str(body.get('note') or '').strip()
    if decision not in ('approved','rejected') or len(note)>1000:
        return jsonify(error='Choose approve or reject and keep the decision note under 1000 characters.'),400
    with db() as c:
        settings=_boarding_settings(c)
        if not _boarding_enabled(settings):
            return jsonify(error='Boarding features are disabled for this school.'),409
        row=c.execute('SELECT * FROM boarding_leave_requests WHERE id=?',(request_id,)).fetchone()
        if not row:
            return jsonify(error='Boarding leave request not found.'),404
        if row['status']!='pending':
            return jsonify(error='This leave request has already been reviewed.'),409
        overnight=(_boarding_datetime(row['return_at']).date()>_boarding_datetime(row['departure_at']).date())
        if row['requested_by']==user['id']:
            return jsonify(error='You cannot approve your own leave request.'),403
        if overnight:
            if user['role']!='principal' and not _boarding_permission(user,'approve_boarding_overnight'):
                return jsonify(error='Overnight and exceptional leave requires Principal approval.'),403
        elif user['role']!='principal' and not _boarding_permission(user):
            return jsonify(error='Only boarding staff or the Principal can approve routine leave.'),403
        stamp=now()
        c.execute("UPDATE boarding_leave_requests SET status=?,decision_note=?,reviewed_by=?,reviewed_at=? WHERE id=? AND status='pending'",
                  (decision,note,user['id'],stamp,request_id))
    audit(user,'boarding_leave_'+decision,'boarding_leave',request_id,{'overnight':overnight,'note':note})
    notify_user(row['requested_by'],'operations',f'Boarding leave {decision}',note or f'The leave request was {decision}.')
    return jsonify(ok=True,status=decision)


@app.get('/api/boarding/incidents')
@login_required
def boarding_incident_list():
    user=current_user()
    if not _boarding_permission(user,'view_boarding_incidents') and not _boarding_permission(user,'manage_boarding'):
        return jsonify(error='Boarding welfare record access is required.'),403
    with db() as c:
        settings=_boarding_settings(c)
        if not _boarding_enabled(settings):
            return jsonify(error='Boarding features are disabled for this school.'),409
        rows=c.execute("SELECT i.*,s.data AS student_data FROM boarding_incidents i JOIN records s ON s.id=i.student_id WHERE s.entity='Student' ORDER BY i.occurred_at DESC,i.created_at DESC LIMIT 300").fetchall()
    return jsonify([dict({key:row[key] for key in row.keys() if key!='student_data'},student_name=json.loads(row['student_data']).get('full_name','')) for row in rows])


@app.post('/api/boarding/incidents')
@login_required
def boarding_incident_create():
    user=current_user()
    if not _boarding_permission(user):
        return jsonify(error='Boarding staff access is required.'),403
    body=request.get_json(silent=True) or {}
    student_id=str(body.get('student_id') or '')
    category=str(body.get('category') or '').strip()
    description=str(body.get('description') or '').strip()
    action=str(body.get('action_taken') or '').strip()
    occurred=str(body.get('occurred_at') or datetime.now().isoformat(timespec='minutes'))
    if not student_id or not category or len(category)>80 or not description or len(description)>3000 or len(action)>3000 or not _boarding_datetime(occurred):
        return jsonify(error='Enter a valid boarder, incident category, description, and incident date/time.'),400
    with db() as c:
        settings=_boarding_settings(c)
        if not _boarding_enabled(settings):
            return jsonify(error='Boarding features are disabled for this school.'),409
        student=_boarding_student_row(c,student_id)
        if not student or not _is_boarder(student,settings):
            return jsonify(error='An incident must be linked to a current boarder.'),400
        incident_id=str(uuid.uuid4())
        stamp=now()
        c.execute('INSERT INTO boarding_incidents(id,student_id,category,description,occurred_at,action_taken,reported_by,created_at) VALUES(?,?,?,?,?,?,?,?)',
                  (incident_id,student_id,category,description,occurred,action,user['id'],stamp))
    audit(user,'boarding_incident_reported','boarding_incident',incident_id,{'student_id':student_id,'category':category})
    return jsonify(id=incident_id,student_name=student.get('full_name','')),201


@app.get('/api/report-cards/archive')
@login_required
def report_archive_search():
    user=current_user(); q=request.args
    sql='SELECT * FROM report_card_archive WHERE 1=1'; args=[]
    for key,col in [('student_id','student_id'),('student_name','student_name'),('admission_no','admission_no'),('class','class_arm_name'),('session','session_name'),('term','term_name')]:
        value=str(q.get(key,'')).strip()
        if value: sql+=f' AND lower({col}) LIKE ?'; args.append('%'+value.lower()+'%')
    sql+=' ORDER BY published_at DESC LIMIT 500'
    with db() as c:
        rows=c.execute(sql,args).fetchall()
        if user['role'] not in ('admin','principal'):
            if user['role']=='teacher':
                assigned=set()
                for assignment in _teacher_assignments(user):
                    assigned.update(str(assignment.get(k,'')) for k in ('class_arm_id','class_arm_name') if assignment.get(k))
                rows=[r for r in rows if str(r['class_arm_id'] or r['class_arm_name']) in assigned]
            elif user['role'] in ('student','parent'):
                linked=linked_students(user)
                allowed={str(x.get('_record_id','')) for x in linked}
                allowed.update(str(x.get(k,'')) for x in linked for k in ('id','student_id','portal_user_id','user_id') if x.get(k))
                admissions={str(x.get('admission_no','')).lower() for x in linked if x.get('admission_no')}
                email=user['email'].lower()
                rows=[r for r in rows if (r['student_id'] in allowed or str(r['admission_no'] or '').lower() in admissions or str(r['student_id']).lower()==email) and learner_fee_access(user,r['student_id'],include_result_penalties=True)]
            else:
                rows=[]
    return jsonify([dict(r,results=json.loads(r['results_json'])) for r in rows])

@app.post('/api/report-cards/publish')
@role_required('admin','principal')
def report_cards_publish():
    b=request.get_json(silent=True) or {}; session_id=str(b.get('session_id','')); term_id=str(b.get('term_id','')); class_key=str(b.get('class_key','')).strip()
    if not session_id or not term_id: return jsonify(error='Academic session and term are required.'),400
    with db() as c:
        term=c.execute('SELECT t.*,s.name AS session_name FROM academic_terms t JOIN academic_sessions s ON s.id=t.session_id WHERE t.id=? AND t.session_id=?',(term_id,session_id)).fetchone()
        if not term: return jsonify(error='Term does not belong to the selected session.'),400
        closing=term['closing_on']
        today=datetime.now().date().isoformat()
        if not closing or today < closing or (term['ends_on'] and today > term['ends_on']): return jsonify(error='Report cards can only be published during the configured term-closing period.'),403
        rows=c.execute("SELECT id,data FROM records WHERE entity='Result'",()).fetchall()
        matched=[]
        for rec in rows:
            d=json.loads(rec['data'])
            if str(d.get('session',''))!=term['session_name'] or str(d.get('term',''))!=term['name']: continue
            if class_key and str(d.get('class_arm_id') or d.get('class_arm_name'))!=class_key: continue
            matched.append((rec,d))
        if any(d.get('status') not in ('approved','published') for _,d in matched): return jsonify(error='Every result in the selected class and term must be approved before report cards can be published.'),409
        grouped={}
        for rec,d in matched:
            sid=str(d.get('student_id',''))
            if not sid: continue
            grouped.setdefault(sid,[]).append(d)
        if not grouped: return jsonify(error='No approved results were found for the selected term/class.'),409
        stamp=now(); count=0
        for sid,results in grouped.items():
            first=results[0]; student_name=str(first.get('student_name') or sid); admission=str(first.get('admission_no') or '')
            arm_id=str(first.get('class_arm_id') or ''); arm_name=str(first.get('class_arm_name') or first.get('level') or '')
            archive_insert=c.execute('INSERT INTO report_card_archive(id,student_id,student_name,admission_no,class_arm_id,class_arm_name,session_name,term_name,session_id,term_id,results_json,published_by,published_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?) ON CONFLICT(student_id,session_id,term_id) DO NOTHING',(str(uuid.uuid4()),sid,student_name,admission,arm_id,arm_name,term['session_name'],term['name'],session_id,term_id,json.dumps(results),current_user()['id'],stamp))
            if archive_insert.rowcount:
                count+=1
            for rec,d in matched:
                if str(d.get('student_id',''))==sid:
                    d['status']='published'; c.execute("UPDATE records SET data=?,updated_date=? WHERE id=? AND entity='Result'",(json.dumps(d),stamp,rec['id']))
    audit(current_user(),'report_cards_published','report_card_archive',None,{'session':term['session_name'],'term':term['name'],'class_key':class_key,'new_archives':count})
    for student_id in grouped:
        notify_student_contacts(student_id, 'academics', 'Report cards published',
                                f'Report cards for {term["name"]} {term["session_name"]} are now available in the school portal.')
    return jsonify(ok=True,archived_students=count),201

@app.post('/api/curriculum/documents')
@role_required('admin')
def curriculum_document_upload():
    f=request.files.get('file'); b=request.form
    required=('title','subject_id','class_key','session_id','term_id')
    if not f or any(not str(b.get(k,'')).strip() for k in required): return jsonify(error='Document and curriculum details are required.'),400
    filename=secure_filename(f.filename or 'curriculum-document')
    ext=Path(filename).suffix.lower()
    if ext not in ('.pdf','.doc','.docx','.odt','.ppt','.pptx'): return jsonify(error='Supported curriculum documents: PDF, DOC, DOCX, ODT, PPT and PPTX.'),400
    if not upload_content_matches(f,ext): return jsonify(error='The uploaded document content does not match its file type.'),400
    with db() as c:
        if not c.execute('SELECT 1 FROM academic_terms WHERE id=? AND session_id=?',(b['term_id'],b['session_id'])).fetchone(): return jsonify(error='Term does not belong to the selected session.'),400
        class_key=canonical_class_scope(c,b['class_key'])
        stored=f'{uuid.uuid4().hex}{ext}'
        storage_error=persist_uploaded_file(f,stored,mimetypes.guess_type(stored)[0])
        if storage_error: return storage_error
        uri=f'/uploads/{stored}'; rid=str(uuid.uuid4())
        c.execute('INSERT INTO curriculum_documents(id,title,subject_id,class_key,session_id,term_id,file_uri,file_name,uploaded_by,created_at) VALUES(?,?,?,?,?,?,?,?,?,?)',(rid,b['title'].strip(),b['subject_id'],class_key,b['session_id'],b['term_id'],uri,filename,current_user()['id'],now()))
    audit(current_user(),'curriculum_document_uploaded','curriculum_document',rid,{'filename':filename})
    return jsonify(id=rid,file_uri=uri,file_name=filename,status='pending'),201

@app.get('/api/curriculum/documents')
@login_required
def curriculum_documents_list():
    user=current_user(); query=request.args
    with db() as c: rows=c.execute('SELECT * FROM curriculum_documents ORDER BY created_at DESC').fetchall()
    if user['role']=='teacher':
        assigned=_assigned_classes(user)
        with db() as c:
            assigned_scopes={canonical_class_scope(c,class_key) for class_key in assigned}
            rows=[r for r in rows if canonical_class_scope(c,r['class_key']) in assigned_scopes]
    elif user['role'] not in ('admin','principal') and not has_staff_privilege(user,'manage_documents'):
        rows=[]
    return jsonify([dict(r) for r in rows])

@app.post('/api/curriculum/documents/<rid>/decision')
@role_required('principal')
def curriculum_document_decision(rid):
    b=request.get_json(silent=True) or {}; decision=b.get('decision')
    if decision not in ('approved','rejected'): return jsonify(error='Decision must be approved or rejected.'),400
    with db() as c:
        row=c.execute('SELECT id FROM curriculum_documents WHERE id=? AND status="pending"',(rid,)).fetchone()
        if not row: return jsonify(error='Pending curriculum document not found.'),404
        c.execute('UPDATE curriculum_documents SET status=?,reviewed_by=?,reviewed_at=? WHERE id=?',(decision,current_user()['id'],now(),rid))
    audit(current_user(),'curriculum_document_'+decision,'curriculum_document',rid)
    return jsonify(ok=True,status=decision)


# Client-side routes must return the React entry point on direct navigation/refresh.
# Keep this catch-all after every API route so unknown API URLs are never mistaken for pages.
def _tutoring_settings():
    with db() as c:
        row = c.execute("SELECT data FROM records WHERE entity='SchoolSettings' ORDER BY updated_date DESC LIMIT 1").fetchone()
    return json.loads(row['data']) if row else {}


def _tutoring_records(entity):
    with db() as c:
        rows = c.execute("SELECT id,created_date,updated_date,data FROM records WHERE entity=? ORDER BY updated_date DESC",(entity,)).fetchall()
    return [dict(json.loads(row['data']), id=row['id'], created_date=row['created_date'], updated_date=row['updated_date']) for row in rows]


def _tutoring_insert(entity, data):
    rid=str(uuid.uuid4()); stamp=now()
    with db() as c:
        c.execute('INSERT INTO records(id,entity,data,created_date,updated_date) VALUES(?,?,?,?,?)',(rid,entity,json.dumps(data),stamp,stamp))
    return dict(data,id=rid,created_date=stamp,updated_date=stamp)


def _tutoring_update(rid, entity, data):
    stamp=now()
    with db() as c:
        row=c.execute("SELECT id,data,created_date FROM records WHERE id=? AND entity=?",(rid,entity)).fetchone()
        if not row: return None
        c.execute('UPDATE records SET data=?,updated_date=? WHERE id=?',(json.dumps(data),stamp,rid))
    return dict(data,id=row['id'],created_date=row['created_date'],updated_date=stamp)


def _lock_tutoring_records(conn, lock_keys):
    if not uses_postgres():
        conn.execute('BEGIN IMMEDIATE')
    for lock_key in sorted(set(lock_keys)):
        conn.execute('INSERT OR IGNORE INTO tutoring_schedule_locks(lock_key) VALUES(?)',(lock_key,))
        if uses_postgres():
            conn.execute('SELECT lock_key FROM tutoring_schedule_locks WHERE lock_key=? FOR UPDATE',(lock_key,)).fetchone()


def _tutoring_schedule_error(lesson, exclude_id=None, existing_lessons=None):
    lesson_date=str(lesson.get('date') or '')
    lesson_time=str(lesson.get('time') or '')
    current_time=datetime.now(SCHOOL_TIMEZONE)
    if not re.fullmatch(r'\d{4}-\d{2}-\d{2}',lesson_date) or not _valid_iso_date(lesson_date) or lesson_date < current_time.date().isoformat():
        return 'Choose a valid future tutoring lesson date.'
    if not re.fullmatch(r'(?:[01]\d|2[0-3]):[0-5]\d',lesson_time):
        return 'Choose a valid tutoring lesson time.'
    if lesson_date==current_time.date().isoformat() and lesson_time<=current_time.strftime('%H:%M'):
        return 'Choose a lesson time that has not passed in the school timezone.'
    if lesson.get('teaching_mode')=='online':
        try:
            meeting_link=str(lesson.get('meeting_link') or '')
            parsed_link=urlsplit(meeting_link)
            if parsed_link.scheme not in ('http','https') or not parsed_link.netloc:
                return 'Enter a valid online meeting link beginning with http:// or https://.'
        except (TypeError,ValueError):
            return 'Enter a valid online meeting link.'
    if lesson.get('teaching_mode')=='private' and not str(lesson.get('venue') or '').strip():
        return 'Add an agreed venue for a private lesson.'
    duration_match=re.search(r'(\d+)',str(lesson.get('duration') or '60'))
    duration_minutes=int(duration_match.group(1)) if duration_match else 60
    if duration_minutes < 1:
        return 'Lesson duration must be at least one minute.'
    start_minutes=int(lesson_time[:2])*60+int(lesson_time[3:])
    end_minutes=start_minutes+duration_minutes
    if end_minutes>24*60:
        return 'A tutoring lesson must finish before midnight.'
    if existing_lessons is None:
        existing_lessons=_tutoring_records('TutoringLesson')
    for existing in existing_lessons:
        if existing.get('id')==exclude_id or str(existing.get('teacher_email') or '').lower()!=str(lesson.get('teacher_email') or '').lower():
            continue
        if existing.get('date')!=lesson_date or existing.get('status')=='cancelled':
            continue
        existing_time=str(existing.get('time') or '')
        if not re.fullmatch(r'(?:[01]\d|2[0-3]):[0-5]\d',existing_time):
            continue
        existing_duration_match=re.search(r'(\d+)',str(existing.get('duration') or '60'))
        existing_duration=int(existing_duration_match.group(1)) if existing_duration_match else 60
        existing_start=int(existing_time[:2])*60+int(existing_time[3:])
        if start_minutes < existing_start+existing_duration and existing_start < end_minutes:
            return 'The tutor already has a tutoring lesson scheduled during this time.'
    return None


def _create_tutoring_lesson_locked(lesson, payment_lesson_number):
    lesson_number=int(lesson.get('lesson_number') or 0)
    lock_keys=(
        f"schedule:{str(lesson.get('teacher_email') or '').strip().lower()}:{lesson.get('date')}",
        f"payout-teacher:{str(lesson.get('teacher_email') or '').strip().lower()}",
        f"request:{lesson.get('request_id')}:{lesson_number}",
    )
    with db() as conn:
        _lock_tutoring_records(conn,lock_keys)
        existing_rows=conn.execute("SELECT id,data FROM records WHERE entity='TutoringLesson'").fetchall()
        existing_lessons=[dict(json.loads(row['data']),id=row['id']) for row in existing_rows]
        if any(row.get('request_id')==lesson.get('request_id') and int(row.get('lesson_number') or 0)==lesson_number for row in existing_lessons):
            return None,'This lesson number has already been scheduled.',409
        payment_rows=conn.execute("SELECT data FROM records WHERE entity='TutoringPayment'").fetchall()
        if not any(
            (payment:=json.loads(row['data'])).get('request_id')==lesson.get('request_id')
            and payment.get('status')=='paid'
            and int(payment.get('lesson_number') or 0)==payment_lesson_number
            for row in payment_rows
        ):
            return None,'A verified successful payment is required before scheduling this lesson.',409
        error=_tutoring_schedule_error(lesson,existing_lessons=existing_lessons)
        if error:
            return None,error,409 if error.startswith('The tutor already') else 400
        rid=str(uuid.uuid4()); stamp=now()
        conn.execute(
            'INSERT INTO records(id,entity,data,created_date,updated_date) VALUES(?,?,?,?,?)',
            (rid,'TutoringLesson',json.dumps(lesson),stamp,stamp),
        )
    return dict(lesson,id=rid,created_date=stamp,updated_date=stamp),None,None


def _update_tutoring_lesson_locked(rid, lesson, expected_updated_date, validate_schedule=False):
    teacher_email=str(lesson.get('teacher_email') or '').strip().lower()
    lock_keys=[f"lesson:{rid}",f"payout-teacher:{teacher_email}"]
    if validate_schedule:
        lock_keys.append(f"schedule:{teacher_email}:{lesson.get('date')}")
    with db() as conn:
        _lock_tutoring_records(conn,lock_keys)
        row=conn.execute(
            "SELECT id,data,created_date,updated_date FROM records WHERE id=? AND entity='TutoringLesson'",
            (rid,),
        ).fetchone()
        if not row:
            return None,'Tutoring lesson not found.',404
        if row['updated_date']!=expected_updated_date:
            return None,'This lesson changed while you were updating its schedule. Reload and try again.',409
        if validate_schedule:
            existing_rows=conn.execute("SELECT id,data FROM records WHERE entity='TutoringLesson'").fetchall()
            existing_lessons=[dict(json.loads(item['data']),id=item['id']) for item in existing_rows]
            error=_tutoring_schedule_error(lesson,exclude_id=rid,existing_lessons=existing_lessons)
            if error:
                return None,error,409 if error.startswith('The tutor already') else 400
        stamp=now()
        cursor=conn.execute(
            'UPDATE records SET data=?,updated_date=? WHERE id=? AND entity=? AND updated_date=?',
            (json.dumps(lesson),stamp,rid,'TutoringLesson',expected_updated_date),
        )
        if cursor.rowcount!=1:
            return None,'This lesson changed while you were updating its schedule. Reload and try again.',409
    return dict(lesson,id=rid,created_date=row['created_date'],updated_date=stamp),None,None


@app.get('/api/tutoring/workspace')
@login_required
def tutoring_workspace():
    user=current_user()
    settings=_tutoring_settings()
    applications=_tutoring_records('TutorApplication')
    requests=_tutoring_records('TutoringRequest')
    lessons=_tutoring_records('TutoringLesson')
    payments=_tutoring_records('TutoringPayment')
    payouts=_tutoring_records('TutoringPayout')
    reviews=_tutoring_records('TutoringReview')
    role=user.get('role')
    email=str(user.get('email') or '').strip().lower()
    subjects = [row.get('name') for row in _tutoring_records('Subject') if row.get('active', True) and row.get('name')]
    classes = [row.get('display_name') for row in _tutoring_records('ClassArm') if row.get('active', True) and row.get('display_name')]
    staff_profiles = _tutoring_records('StaffProfile')
    staff_by_email = {str(row.get('email') or '').strip().lower(): row for row in staff_profiles if row.get('email')}
    parent_students = linked_students(user) if role in ('parent', 'student') else []
    for application in applications:
        tutor_reviews=[review for review in reviews if str(review.get('teacher_email') or '').lower()==str(application.get('teacher_email') or '').lower()]
        application['review_count']=len(tutor_reviews)
        application['rating_average']=round(sum(float(review.get('overall_rating') or 0) for review in tutor_reviews)/len(tutor_reviews),1) if tutor_reviews else None
        profile = staff_by_email.get(str(application.get('teacher_email') or '').strip().lower(), {})
        # StaffProfile is the single source of truth for a teacher's photograph.
        application['photo_url'] = profile.get('photo_url') or application.get('photo_url') or ''

    if role=='teacher':
        applications=[row for row in applications if str(row.get('teacher_email') or '').lower()==email]
        requests=[row for row in requests if str(row.get('teacher_email') or '').lower()==email]
        lessons=[row for row in lessons if str(row.get('teacher_email') or '').lower()==email]
        payments=[row for row in payments if str(row.get('teacher_email') or '').lower()==email]
        payouts=[row for row in payouts if str(row.get('teacher_email') or '').lower()==email]
        reviews=[row for row in reviews if str(row.get('teacher_email') or '').lower()==email]
    elif role=='parent':
        linked_ids={str(x.get('_record_id') or x.get('id') or '') for x in parent_students}
        applications=[row for row in applications if row.get('status')=='approved' and row.get('active') is not False]
        requests=[row for row in requests if str(row.get('student_id') or '') in linked_ids or bool(linked_ids.intersection(set(map(str,row.get('group_student_ids') or [])))) or str(row.get('guardian_email') or '').lower()==email]
        lessons=[row for row in lessons if str(row.get('student_id') or '') in linked_ids or bool(linked_ids.intersection(set(map(str,row.get('group_student_ids') or []))))]
        payments=[row for row in payments if str(row.get('student_id') or '') in linked_ids or str(row.get('guardian_email') or '').lower()==email]
        payouts=[]
        reviews=[row for row in reviews if str(row.get('guardian_email') or '').lower()==email]
    elif role=='student':
        linked_ids={str(x.get('_record_id') or x.get('id') or '') for x in linked_students(user)}
        applications=[row for row in applications if row.get('status')=='approved' and row.get('active') is not False]
        requests=[row for row in requests if str(row.get('student_id') or '') in linked_ids or str(row.get('student_email') or '').lower()==email or bool(linked_ids.intersection(set(map(str,row.get('group_student_ids') or []))))]
        lessons=[row for row in lessons if str(row.get('student_id') or '') in linked_ids or bool(linked_ids.intersection(set(map(str,row.get('group_student_ids') or [])))) or str(row.get('student_email') or '').lower()==email]
        payments=[row for row in payments if str(row.get('student_id') or '') in linked_ids or str(row.get('student_email') or '').lower()==email]
        payouts=[]
        reviews=[row for row in reviews if str(row.get('student_id') or '') in linked_ids]
    elif role=='principal':
        payments=[]; payouts=[]
        for item in applications:
            item['contact']=''
        for item in requests:
            for key in ('guardian_email','student_email','parent_note','service_area','quotation'):
                item.pop(key,None)
        for item in lessons:
            for key in ('guardian_email','student_email','meeting_link','venue','lesson_report','attendance','parent_request_note','parent_dispute_note'):
                item.pop(key,None)
    elif role=='bursar':
        applications=[
            {'id':row['id'],'teacher_email':row.get('teacher_email'),'full_name':row.get('full_name'),'status':row.get('status')}
            for row in applications if row.get('status')=='approved' and row.get('active') is not False
        ]
        requests=[]; lessons=[]; reviews=[]
    elif role not in ('admin','principal','bursar'):
        applications=[]; requests=[]; lessons=[]; payments=[]; payouts=[]; reviews=[]

    visible_lessons=[]
    for lesson in lessons:
        row=dict(lesson)
        user_student_ids={str(item.get('_record_id') or item.get('id') or '') for item in linked_students(user)} if role in ('parent','student') else set()
        group_member=bool(user_student_ids.intersection(set(map(str,row.get('group_student_ids') or []))))
        is_party=(role=='admin' or role=='principal'
                  or str(row.get('teacher_email') or '').lower()==email
                  or str(row.get('guardian_email') or '').lower()==email
                  or str(row.get('student_email') or '').lower()==email
                  or group_member)
        if role=='student':
            row.pop('group_students',None); row.pop('group_student_ids',None)
        if row.get('teaching_mode')=='private' and not is_party:
            row.pop('venue',None); row.pop('service_area',None)
        if role in ('parent','student'):
            for key in ('commission_percent','commission_amount','tutor_earnings','reconciled_by','original_commission_amount','original_tutor_earnings'):
                row.pop(key,None)
        visible_lessons.append(row)

    return jsonify({
        'enabled': bool(settings.get('tutoring_enabled')),
        'settings': {
            'commission_percent': float(settings.get('tutoring_default_commission_percent') or 0),
            'min_lesson_fee': float(settings.get('tutoring_min_lesson_fee') or 0),
            'max_lesson_fee': float(settings.get('tutoring_max_lesson_fee') or 0),
            'transportation_enabled': settings.get('tutoring_transportation_enabled') is not False,
        } if role=='admin' else {},
        'applications': applications,
        'teacher_profile': staff_by_email.get(email, {}) if role == 'teacher' else {},
        'student_options': [
            {'id':str(row.get('_record_id') or row.get('id') or ''),'full_name':row.get('full_name') or 'Student','class_arm_name':row.get('class_arm_name') or row.get('level') or ''}
            for row in (parent_students if role == 'parent' else linked_students(user) if role == 'student' else [])
        ],
        'subject_options': sorted(set(subjects), key=str.casefold),
        'class_options': sorted(set(classes), key=str.casefold),
        'requests': requests,
        'lessons': visible_lessons,
        'payments': payments,
        'payouts': payouts,
        'reviews': reviews,
    })


@app.post('/api/tutoring/applications')
@login_required
def tutoring_application_create():
    user=current_user()
    if user.get('role')!='teacher': return jsonify(error='Only teachers may submit tutoring applications.'),403
    data=request.get_json(silent=True) or {}
    email=str(user.get('email') or '').strip().lower()
    with db() as conn:
        staff_row = conn.execute("SELECT data FROM records WHERE entity='StaffProfile' AND lower(json_extract(data,'$.email'))=? ORDER BY updated_date DESC LIMIT 1", (email,)).fetchone()
    staff_profile = json.loads(staff_row['data']) if staff_row else {}
    subjects=[str(x).strip() for x in (data.get('subjects') or []) if str(x).strip()]
    classes=[str(x).strip() for x in (data.get('classes') or []) if str(x).strip()]
    modes=[str(x).strip() for x in (data.get('teaching_modes') or []) if str(x).strip()]
    if not subjects or not classes or not modes: return jsonify(error='Subjects, classes and teaching modes are required.'),400
    availability_days=[str(day) for day in (data.get('availability_days') or []) if str(day) in ('Monday','Tuesday','Wednesday','Thursday','Friday','Saturday','Sunday')]
    available_from=str(data.get('available_from') or '').strip(); available_to=str(data.get('available_to') or '').strip()
    availability='; '.join([', '.join(availability_days), f'{available_from}–{available_to}' if available_from and available_to else '']).strip('; ')
    existing=next((row for row in _tutoring_records('TutorApplication') if str(row.get('teacher_email') or '').lower()==email),None)
    application={
        'teacher_id':str(user.get('id') or ''),
        'teacher_email':email,
        'full_name':str(staff_profile.get('full_name') or user.get('full_name') or data.get('full_name') or '').strip(),
        'contact':str(staff_profile.get('phone') or data.get('contact') or '').strip(),
        'subjects':subjects,
        'classes':classes,
        'teaching_modes':[mode for mode in modes if mode in ('online','private')],
        'qualifications':str(data.get('qualifications') or '').strip(),
        'experience':str(data.get('experience') or '').strip(),
        'description':str(data.get('description') or '').strip(),
        'availability_days':[str(day) for day in (data.get('availability_days') or []) if str(day) in ('Monday','Tuesday','Wednesday','Thursday','Friday','Saturday','Sunday')],
        'available_from':str(data.get('available_from') or '').strip(),
        'available_to':str(data.get('available_to') or '').strip(),
        'availability':availability or str(data.get('availability') or '').strip(),
        'lesson_duration':str(data.get('lesson_duration') or '').strip(),
        'service_area':str(data.get('service_area') or '').strip(),
        'photo_url':str(staff_profile.get('photo_url') or '').strip(),
        'status':'pending' if not existing else existing.get('status','pending'),
        'active':bool(existing.get('active',True)) if existing else True,
    }
    if existing:
        changed_critical=(
            subjects != existing.get('subjects')
            or classes != existing.get('classes')
            or str(data.get('qualifications') or '').strip() != str(existing.get('qualifications') or '').strip()
        )
        if existing.get('status')=='more_information':
            application['status']='pending'
        elif changed_critical and existing.get('status') in ('approved','rejected'):
            application['status']='pending'
        else:
            application['status']='more_information' if existing.get('status')=='more_information' else existing.get('status','pending')
        application['active']=existing.get('active',True)
        row=_tutoring_update(existing['id'],'TutorApplication',application)
        action='tutoring_application_updated'
    else:
        row=_tutoring_insert('TutorApplication',application)
        action='tutoring_application_submitted'
    audit(user,action,'TutorApplication',row['id'],{'status':row['status']})
    _safe_tutoring_notification(notify_roles, ('admin','principal'),'tutoring','A tutoring application needs review',
                 f'{row.get("full_name") or email} submitted or updated a tutoring application.')
    return jsonify(row),200


@app.patch('/api/tutoring/applications/<rid>')
@login_required
def tutoring_application_update(rid):
    user=current_user(); role=user.get('role'); data=request.get_json(silent=True) or {}
    existing=next((row for row in _tutoring_records('TutorApplication') if row['id']==rid),None)
    if not existing: return jsonify(error='Tutoring application not found.'),404
    email=str(user.get('email') or '').lower()
    if role=='admin':
        status=str(data.get('status') or existing.get('status') or 'pending')
        if status not in ('pending','approved','rejected','more_information','suspended'): return jsonify(error='Invalid application status.'),400
        patch=dict(existing)
        patch.update(status=status,active=bool(data.get('active',status=='approved')),admin_notes=str(data.get('admin_notes') or existing.get('admin_notes') or '').strip())
    elif role=='teacher' and str(existing.get('teacher_email') or '').lower()==email:
        if existing.get('status')=='suspended': return jsonify(error='Your tutoring privileges are suspended.'),403
        patch=dict(existing)
        for key in ('full_name','contact','subjects','classes','teaching_modes','qualifications','experience','description','availability','availability_days','available_from','available_to','lesson_duration','service_area'):
            if key in data: patch[key]=data[key]
        critical_changed=(data.get('subjects') is not None and data.get('subjects') != existing.get('subjects')) or (data.get('classes') is not None and data.get('classes') != existing.get('classes')) or (data.get('qualifications') is not None and data.get('qualifications') != existing.get('qualifications'))
        if existing.get('status')=='more_information':
            patch['status']='pending'
        elif existing.get('status') in ('approved','rejected') and critical_changed:
            patch['status']='pending'
    else:
        return jsonify(error='You do not have permission to update this tutoring application.'),403
    row=_tutoring_update(rid,'TutorApplication',patch)
    audit(user,'tutoring_application_status_updated','TutorApplication',rid,{'status':patch.get('status'),'active':patch.get('active')})
    if role=='admin': _safe_tutoring_notification(notify_email,existing.get('teacher_email'),'tutoring','Tutoring application updated',f'Your tutoring application status is now {patch.get("status")}.')
    return jsonify(row)


@app.post('/api/tutoring/requests')
@login_required
def tutoring_request_create():
    user=current_user()
    if user.get('role') not in ('parent','student'): return jsonify(error='A parent or authorised student account must request tutoring.'),403
    data=request.get_json(silent=True) or {}
    target_id=str(data.get('student_id') or '')
    linked=linked_students(user)
    student=next((row for row in linked if str(row.get('_record_id') or row.get('id') or '')==target_id),None)
    if not student: return jsonify(error='Choose a student linked to your account.'),400
    tutor=next((row for row in _tutoring_records('TutorApplication') if row['id']==str(data.get('tutor_application_id') or '') and row.get('status')=='approved' and row.get('active') is not False),None)
    if not tutor: return jsonify(error='Choose an approved and active tutor.'),400
    requested_mode=str(data.get('teaching_mode') or '').strip()
    if requested_mode not in (tutor.get('teaching_modes') or []):
        return jsonify(error='This tutor does not offer the selected teaching mode.'),400
    requested_subject=str(data.get('subject') or '').strip()
    if requested_subject and requested_subject.lower() not in {str(subject).lower() for subject in (tutor.get('subjects') or [])}:
        return jsonify(error='Choose a subject offered by this tutor.'),400
    student_class = str(student.get('class_arm_name') or student.get('class_arm') or student.get('level') or '').strip().casefold()
    offered_classes = {str(value).strip().casefold() for value in (tutor.get('classes') or [])}
    if offered_classes and student_class and student_class not in offered_classes and str(student.get('level') or '').strip().casefold() not in offered_classes:
        return jsonify(error='This tutor does not offer tutoring for the selected student class.'),400
    settings=_tutoring_settings()
    if not settings.get('tutoring_enabled'): return jsonify(error='The tutoring marketplace is not currently enabled.'),403
    requested_group_ids=[str(value) for value in (data.get('group_student_ids') or []) if str(value)]
    if str(target_id) not in requested_group_ids: requested_group_ids.insert(0,target_id)
    linked_by_id={str(row.get('_record_id') or row.get('id') or ''):row for row in linked}
    if any(value not in linked_by_id for value in requested_group_ids):
        return jsonify(error='Every group student must be linked to your parent account.'),403
    for group_id in requested_group_ids:
        group_student=linked_by_id[group_id]
        group_class=str(group_student.get('class_arm_name') or group_student.get('class_arm') or group_student.get('level') or '').strip().casefold()
        group_level=str(group_student.get('level') or '').strip().casefold()
        if offered_classes and group_class and group_class not in offered_classes and group_level not in offered_classes:
            return jsonify(error=f'This tutor does not offer tutoring for {group_student.get("full_name") or "one group student"} in the selected class.'),400
    request_row={
        'student_id':target_id,
        'group_student_ids':requested_group_ids,
        'group_students':[{'id':value,'full_name':linked_by_id[value].get('full_name') or 'Student','class_arm_name':linked_by_id[value].get('class_arm_name') or linked_by_id[value].get('level') or ''} for value in requested_group_ids],
        'student_name':student.get('full_name',''),
        'student_class':str(student.get('class_arm_name') or student.get('class_arm') or student.get('level') or ''),
        'student_email':student.get('user_email') or student.get('student_email') or (user.get('email') if user.get('role')=='student' else ''),
        'guardian_email':student.get('guardian_email') or (user.get('email') if user.get('role') in ('parent','student') else ''),
        'guardian_name':str(data.get('guardian_name') or user.get('full_name') or '').strip(),
        'teacher_email':tutor.get('teacher_email'),
        'tutor_name':tutor.get('full_name',''),
        'tutor_application_id':tutor['id'],
        'subject':str(data.get('subject') or '').strip(),
        'teaching_mode':str(data.get('teaching_mode') or '').strip(),
        'arrangement':str(data.get('arrangement') or 'individual').strip(),
        'number_of_students':1,
        'preferred_days':str(data.get('preferred_days') or '').strip(),
        'preferred_hours':str(data.get('preferred_hours') or '').strip(),
        'lesson_duration':str(data.get('lesson_duration') or tutor.get('lesson_duration') or '').strip(),
        'service_area':str(data.get('service_area') or '').strip(),
        'venue':'',
        'status':'pending',
        'quotation':None,
        'revision_count':0,
    }
    if not request_row['subject']: return jsonify(error='Choose a requested subject.'),400
    if request_row['teaching_mode'] not in ('online','private'): return jsonify(error='Choose an online or private tutoring mode.'),400
    if request_row['arrangement'] not in ('individual','group'): return jsonify(error='Choose individual or group tutoring.'),400
    try: requested_count=max(1,int(data.get('number_of_students') or 1))
    except (TypeError,ValueError): return jsonify(error='Enter a valid number of students.'),400
    request_row['number_of_students']=1 if request_row['arrangement']=='individual' else len(requested_group_ids)
    if request_row['arrangement']=='group' and request_row['number_of_students'] < 2: return jsonify(error='Select at least two linked students for group tutoring.'),400
    if request_row['arrangement']=='individual': request_row['group_student_ids']=[target_id]; request_row['group_students']=[{'id':target_id,'full_name':student.get('full_name') or 'Student','class_arm_name':student.get('class_arm_name') or student.get('level') or ''}]
    row=_tutoring_insert('TutoringRequest',request_row)
    audit(user,'tutoring_request_created','TutoringRequest',row['id'],{'tutor':tutor.get('teacher_email'),'student_id':target_id})
    _safe_tutoring_notification(notify_email,tutor.get('teacher_email'),'tutoring','New tutoring request',f'{row["student_name"]} requested {row["subject"]} tutoring.')
    return jsonify(row),201


@app.patch('/api/tutoring/requests/<rid>')
@login_required
def tutoring_request_update(rid):
    user=current_user(); role=user.get('role'); data=request.get_json(silent=True) or {}
    existing=next((row for row in _tutoring_records('TutoringRequest') if row['id']==rid),None)
    if not existing: return jsonify(error='Tutoring request not found.'),404
    email=str(user.get('email') or '').lower(); action=str(data.get('action') or '')
    if role=='teacher' and str(existing.get('teacher_email') or '').lower()==email:
        if action=='decline':
            existing['status']='declined'; existing['teacher_response']=str(data.get('message') or '').strip()
        elif action=='accept':
            existing['status']='accepted_for_quotation'
        elif action=='quotation':
            try:
                teaching_fee=float(data.get('teaching_fee') or 0); transportation_fee=float(data.get('transportation_fee') or 0)
                number_of_lessons=int(data.get('number_of_lessons') or 1)
            except (TypeError,ValueError): return jsonify(error='Enter valid quotation amounts and lesson count.'),400
            if teaching_fee<=0 or transportation_fee<0 or number_of_lessons<1: return jsonify(error='Invalid quotation values.'),400
            settings=_tutoring_settings(); minimum=float(settings.get('tutoring_min_lesson_fee') or 0); maximum=float(settings.get('tutoring_max_lesson_fee') or 0)
            if existing.get('teaching_mode')!='private' and transportation_fee>0:
                return jsonify(error='Transportation fees are only available for private/home tutoring.'),400
            if not settings.get('tutoring_transportation_enabled') and transportation_fee>0:
                return jsonify(error='Transportation fees are disabled by the school.'),400
            transport_cap=float(settings.get('tutoring_max_transport_fee') or 0)
            if transport_cap>0 and transportation_fee>transport_cap:
                return jsonify(error=f'The transportation fee exceeds the school limit of {transport_cap}.'),400
            matching_rule=next((rule for rule in (settings.get('tutoring_price_rules') or [])
                if str(rule.get('subject') or '').casefold()==str(existing.get('subject') or '').casefold()
                and str(rule.get('class_name') or '').casefold()==str(existing.get('student_class') or '').casefold()
                and str(rule.get('teaching_mode') or 'online')==str(existing.get('teaching_mode') or 'online')
                and str(rule.get('arrangement') or 'individual')==str(existing.get('arrangement') or 'individual')
                and (not rule.get('number_of_students') or int(rule.get('number_of_students') or 0)==int(existing.get('number_of_students') or 1))),None)
            price_unit=str((matching_rule or {}).get('unit') or 'per_lesson')
            if matching_rule:
                pricing_type=str(matching_rule.get('pricing_type') or 'range')
                if pricing_type=='fixed' and round(teaching_fee,2)!=round(float(matching_rule.get('fixed_fee') or 0),2):
                    return jsonify(error=f'This tutoring service has a fixed fee of {float(matching_rule.get("fixed_fee") or 0):g} per {price_unit.replace("_"," ")}.'),400
                if pricing_type=='minimum' and teaching_fee<float(matching_rule.get('min_fee') or 0):
                    return jsonify(error='The proposed fee is below the Admin-approved minimum for this subject and class.'),400
                if pricing_type=='range' and (teaching_fee<float(matching_rule.get('min_fee') or 0) or teaching_fee>float(matching_rule.get('max_fee') or 0)):
                    return jsonify(error='The proposed fee is outside the Admin-approved range for this subject and class.'),400
            else:
                if minimum and teaching_fee<minimum: return jsonify(error=f'The teaching fee is below the configured minimum of {minimum}.'),400
                if maximum and teaching_fee>maximum: return jsonify(error=f'The teaching fee exceeds the configured maximum of {maximum}.'),400
            duration_text=str(data.get('lesson_duration') or existing.get('lesson_duration') or '')
            duration_match=re.search(r'(\d+)',duration_text)
            duration_minutes=int(duration_match.group(1)) if duration_match else 60
            unit_multiplier=max(1,duration_minutes)/60 if price_unit=='per_hour' else 1
            payment_arrangement=str(data.get('payment_arrangement') or 'package_upfront')
            settlement_arrangement=str(data.get('settlement_arrangement') or 'package_completion')
            if payment_arrangement not in ('per_lesson','package_upfront') or settlement_arrangement not in ('per_lesson_completion','package_completion'):
                return jsonify(error='Choose a valid payment and teacher settlement arrangement.'),400
            existing['quotation']={
                'subject':existing.get('subject'),'number_of_students':existing.get('number_of_students'),
                'number_of_lessons':number_of_lessons,'lesson_duration':str(data.get('lesson_duration') or existing.get('lesson_duration') or ''),
                'schedule':str(data.get('schedule') or '').strip(),'arrangement':existing.get('arrangement'),
                'teaching_fee':teaching_fee,'transportation_fee':transportation_fee,'price_unit':price_unit,
                'total':round(teaching_fee*unit_multiplier*number_of_lessons+transportation_fee,2),
                'payment_arrangement':payment_arrangement,'settlement_arrangement':settlement_arrangement,
            }
            existing['revision_count']=int(existing.get('revision_count') or 0)+1
            existing['status']='quotation_sent'
        elif action=='set_venue':
            if existing.get('teaching_mode')!='private': return jsonify(error='A venue is required only for private tutoring.'),400
            existing['venue']=str(data.get('venue') or '').strip()
        else:
            return jsonify(error='Invalid tutoring request action.'),400
    elif role in ('parent','student'):
        linked_ids={str(x.get('_record_id') or x.get('id') or '') for x in linked_students(user)}
        linked_group_ids=linked_ids.intersection(set(map(str,existing.get('group_student_ids') or [])))
        owns_request=(str(existing.get('student_id') or '') in linked_ids or bool(linked_group_ids))
        is_authorized_guardian=role=='parent' and str(existing.get('guardian_email') or '').lower()==email
        is_authorized_student=role=='student' and (str(existing.get('student_email') or '').lower()==email or str(existing.get('student_id') or '') in linked_ids)
        if not owns_request or not (is_authorized_guardian or is_authorized_student):
            return jsonify(error='You do not have permission to update this tutoring request.'),403
        if action=='accept_quotation' and existing.get('status')=='quotation_sent':
            existing['status']='accepted'; existing['accepted_at']=now()
            settings=_tutoring_settings()
            existing['commission_percent_snapshot']=float(settings.get('tutoring_default_commission_percent') or 0)
        elif action=='decline':
            existing['status']='declined_by_parent'; existing['parent_response']=str(data.get('message') or '').strip()
        else:
            return jsonify(error='The quotation must be sent before it can be accepted.'),400
    elif role=='admin' and action=='withdraw':
        existing['status']='withdrawn'
    else:
        return jsonify(error='You do not have permission to update this tutoring request.'),403
    row=_tutoring_update(rid,'TutoringRequest',existing)
    audit(user,'tutoring_request_updated','TutoringRequest',rid,{'action':action,'status':existing.get('status')})
    recipient=existing.get('teacher_email') if role in ('parent','student') else (existing.get('guardian_email') or existing.get('student_email'))
    if recipient: _safe_tutoring_notification(notify_email,recipient,'tutoring',f'Tutoring request {existing.get("status","updated").replace("_"," ")}',f'The tutoring request for {existing.get("student_name") or "the student"} was updated.')
    return jsonify(row)


@app.post('/api/tutoring/payments')
@login_required
def tutoring_payment_create():
    user=current_user()
    data=request.get_json(silent=True) or {}
    role=user.get('role'); request_id=str(data.get('request_id') or '')
    request_row=next((row for row in _tutoring_records('TutoringRequest') if row['id']==request_id),None)
    if not request_row: return jsonify(error='Tutoring request not found.'),404
    email=str(user.get('email') or '').lower()
    if role not in ('parent','student','bursar','admin'): return jsonify(error='Only a student, parent or authorised finance account may create tutoring payment records.'),403
    if role in ('parent','student') and str(request_row.get('student_id') or '') not in {str(x.get('_record_id') or x.get('id') or '') for x in linked_students(user)}: return jsonify(error='This payment is not linked to your student account or one of your children.'),403
    if request_row.get('status')!='accepted': return jsonify(error='The student or parent must accept the quotation before payment.'),400
    quotation=request_row.get('quotation') or {}
    payment_arrangement=str(quotation.get('payment_arrangement') or 'package_upfront')
    try: lesson_number=int(data.get('lesson_number') or 1)
    except (TypeError,ValueError): return jsonify(error='Choose a valid lesson number.'),400
    number_of_lessons=max(1,int(quotation.get('number_of_lessons') or 1))
    if payment_arrangement=='per_lesson' and not 1 <= lesson_number <= number_of_lessons:
        return jsonify(error='Choose a lesson number within the accepted package.'),400
    if payment_arrangement!='per_lesson': lesson_number=0
    existing_payment=next((row for row in _tutoring_records('TutoringPayment') if row.get('request_id')==request_id and int(row.get('lesson_number') or 0)==lesson_number and row.get('status') not in ('failed','declined','refunded')),None)
    if existing_payment: return jsonify(existing_payment),200
    duration_match=re.search(r'(\d+)',str(quotation.get('lesson_duration') or '60'))
    duration_hours=(int(duration_match.group(1)) if duration_match else 60)/60
    unit_multiplier=duration_hours if quotation.get('price_unit')=='per_hour' else 1
    commission=float(request_row.get('commission_percent_snapshot', _tutoring_settings().get('tutoring_default_commission_percent') or 0))
    commission_base=float(quotation.get('teaching_fee') or 0)*unit_multiplier*(1 if payment_arrangement=='per_lesson' else number_of_lessons)
    total=(float(quotation.get('teaching_fee') or 0)*unit_multiplier + (float(quotation.get('transportation_fee') or 0) if lesson_number in (0,1) else 0)) if payment_arrangement=='per_lesson' else float(quotation.get('total') or 0)
    commission_amount=round(commission_base*commission/100,2)
    payment_method=str(data.get('payment_method') or 'bank_transfer').strip().lower()
    receipt_uri=str(data.get('receipt_uri') or '').strip()
    if payment_method in ('bank_transfer','manual','cash') and not receipt_uri:
        return jsonify(error='Upload the payment receipt or proof before submitting a manual tutoring payment.'),400
    if receipt_uri and not receipt_uri.startswith('/uploads/'):
        return jsonify(error='The payment proof file reference is invalid.'),400
    payment={
        'request_id':request_id,'student_id':request_row.get('student_id'),'student_name':request_row.get('student_name'),
        'guardian_email':request_row.get('guardian_email'),'teacher_email':request_row.get('teacher_email'),'tutor_name':request_row.get('tutor_name'),
        'subject':request_row.get('subject'),'lesson_number':lesson_number,'payment_arrangement':payment_arrangement,'amount':total,'amount_required':total,'amount_paid':0,
        'outstanding_amount':total,'commission_percent':commission,
        'commission_amount':commission_amount,'tutor_earnings':round(total-commission_amount,2),
        'status':'pending_verification','payment_method':payment_method,
        'reference':str(data.get('reference') or '').strip(),'receipt_uri':receipt_uri,
        'paid_on':str(data.get('paid_on') or '').strip(),'submitted_at':now(),
    }
    row=_tutoring_insert('TutoringPayment',payment)
    audit(user,'tutoring_payment_created','TutoringPayment',row['id'],{'amount':total,'status':'pending_verification'})
    _safe_tutoring_notification(notify_roles,('bursar','admin'),'tutoring','Manual tutoring payment awaiting verification',f'{row.get("student_name") or "A student"} has a tutoring payment awaiting Bursary verification.')
    return jsonify(row),201


@app.patch('/api/tutoring/payments/<rid>')
@login_required
def tutoring_payment_update(rid):
    user=current_user()
    if user.get('role') not in ('bursar','admin'): return jsonify(error='Only Bursary or an authorised Admin may reconcile tutoring payments.'),403
    data=request.get_json(silent=True) or {}
    existing=next((row for row in _tutoring_records('TutoringPayment') if row['id']==rid),None)
    if not existing: return jsonify(error='Tutoring payment not found.'),404
    expected_updated_date=existing.get('updated_date')
    status=str(data.get('status') or '')
    if status not in ('pending_verification','paid','partially_paid','failed','declined','refunded'):
        return jsonify(error='Invalid tutoring payment status.'),400
    if status in ('paid','partially_paid') and existing.get('status') in ('paid','refunded','failed','declined'):
        return jsonify(error='This tutoring payment has already been reconciled and cannot be approved again.'),409
    if status=='refunded' and existing.get('status')!='paid':
        return jsonify(error='Only a successful tutoring payment can be recorded as refunded.'),409
    refund_reference=str(data.get('refund_reference') or '').strip()
    if status=='refunded' and not refund_reference:
        return jsonify(error='Enter the reference for the refund processed outside the app.'),400
    if status in ('paid','partially_paid') and existing.get('payment_method') not in ('paystack','online') and not existing.get('receipt_uri'):
        return jsonify(error='Manual payment cannot be approved without submitted payment proof.'),400
    if status=='paid' and existing.get('payment_method') in ('paystack','online') and not existing.get('gateway_verified'):
        return jsonify(error='Online tutoring payment must be verified by the payment provider.'),400
    existing['status']=status
    existing['paid_at']=now() if status in ('paid','partially_paid') else existing.get('paid_at','')
    if status=='paid':
        existing['amount_paid']=float(existing.get('amount_required') or existing.get('amount') or 0)
    elif status=='refunded':
        existing['original_amount_paid']=float(existing.get('amount_paid') or existing.get('amount') or 0)
        existing['refund_amount']=existing['original_amount_paid']
        existing['refund_reference']=refund_reference
        existing['original_commission_amount']=existing.get('commission_amount',0)
        existing['original_tutor_earnings']=existing.get('tutor_earnings',0)
        existing['amount_paid']=0
        existing['commission_amount']=0
        existing['tutor_earnings']=0
        existing['refunded_at']=now()
    else:
        existing['amount_paid']=float(data.get('amount_paid') or existing.get('amount_paid') or 0)
    existing['outstanding_amount']=max(0,round(float(existing.get('amount_required') or existing.get('amount') or 0)-existing['amount_paid'],2))
    existing['decision_note']=str(data.get('decision_note') or '').strip()[:1000]
    existing['reconciled_by']=str(user.get('email') or '')
    row,error,status_code=_update_tutoring_payment_locked(
        rid,existing,expected_updated_date,
    )
    if error: return jsonify(error=error),status_code
    audit(user,'tutoring_payment_updated','TutoringPayment',rid,{'status':status})
    decision_text = f' Bursary note: {existing["decision_note"]}' if existing.get('decision_note') else ''
    for recipient in {existing.get('guardian_email'), existing.get('teacher_email')} - {None, ''}:
        _safe_tutoring_notification(notify_email,recipient,'tutoring','Tutoring payment status updated',f'Tutoring payment status is now {status}.{decision_text}')
    return jsonify(row)


@app.post('/api/tutoring/reviews')
@login_required
def tutoring_review_create():
    user=current_user(); data=request.get_json(silent=True) or {}
    if user.get('role') not in ('parent','student'): return jsonify(error='Only the parent or authorised student may review a tutor.'),403
    request_id=str(data.get('request_id') or '')
    request_row=next((row for row in _tutoring_records('TutoringRequest') if row.get('id')==request_id),None)
    if not request_row: return jsonify(error='Tutoring booking not found.'),404
    email=str(user.get('email') or '').lower()
    linked_ids={str(row.get('_record_id') or row.get('id') or '') for row in linked_students(user)}
    if str(request_row.get('student_id') or '') not in linked_ids:
        return jsonify(error='You can only review tutoring arranged for your own student account or child.'),403
    lessons=[row for row in _tutoring_records('TutoringLesson') if row.get('request_id')==request_id]
    if not lessons or not any(row.get('status')=='completed' and row.get('parent_confirmation')=='confirmed' for row in lessons):
        return jsonify(error='A review is available only after a completed lesson has been confirmed.'),409
    if any(row.get('request_id')==request_id for row in _tutoring_records('TutoringReview')):
        return jsonify(error='A review has already been submitted for this tutoring booking.'),409
    ratings={}
    for field in ('teaching_quality','punctuality','communication','overall_rating'):
        try: value=int(data.get(field) or 0)
        except (TypeError,ValueError): return jsonify(error='Ratings must be whole numbers from 1 to 5.'),400
        if value<1 or value>5: return jsonify(error='Ratings must be whole numbers from 1 to 5.'),400
        ratings[field]=value
    review={**ratings,'request_id':request_id,'student_id':request_row.get('student_id'),'student_name':request_row.get('student_name'),'guardian_email':email,'teacher_email':request_row.get('teacher_email'),'tutor_name':request_row.get('tutor_name'),'subject':request_row.get('subject'),'comment':str(data.get('comment') or '').strip()[:2000],'created_at':now()}
    row=_tutoring_insert('TutoringReview',review)
    audit(user,'tutoring_review_submitted','TutoringReview',row['id'],{'request_id':request_id,'overall_rating':ratings['overall_rating']})
    _safe_tutoring_notification(notify_roles,('admin','principal'),'tutoring','New tutor review received',f'A parent submitted a review for {request_row.get("tutor_name") or "a tutor"}.')
    _safe_tutoring_notification(notify_email,request_row.get('teacher_email'),'tutoring','Parent tutoring review received','A parent submitted feedback on a completed tutoring booking.')
    return jsonify(row),201


def _tutoring_records_in_connection(conn, entity):
    rows=conn.execute(
        'SELECT id,created_date,updated_date,data FROM records WHERE entity=? ORDER BY updated_date DESC',
        (entity,),
    ).fetchall()
    return [dict(json.loads(row['data']),id=row['id'],created_date=row['created_date'],updated_date=row['updated_date']) for row in rows]


def _update_tutoring_payment_locked(rid, payment, expected_updated_date):
    teacher_email=str(payment.get('teacher_email') or '').strip().lower()
    with db() as conn:
        _lock_tutoring_records(conn,(
            f"payment:{rid}",
            f"payout-teacher:{teacher_email}",
        ))
        row=conn.execute(
            "SELECT id,created_date,updated_date FROM records WHERE id=? AND entity='TutoringPayment'",
            (rid,),
        ).fetchone()
        if not row:
            return None,'Tutoring payment not found.',404
        if row['updated_date']!=expected_updated_date:
            return None,'This tutoring payment changed while you were updating it. Reload and try again.',409
        stamp=now()
        cursor=conn.execute(
            'UPDATE records SET data=?,updated_date=? WHERE id=? AND entity=? AND updated_date=?',
            (json.dumps(payment),stamp,rid,'TutoringPayment',expected_updated_date),
        )
        if cursor.rowcount!=1:
            return None,'This tutoring payment changed while you were updating it. Reload and try again.',409
    return dict(payment,id=rid,created_date=row['created_date'],updated_date=stamp),None,None


def _tutoring_eligible_earnings(teacher_email, payments, lessons, requests_by_id):
    eligible=0.0
    for payment in payments:
        if str(payment.get('teacher_email') or '').lower()!=teacher_email or payment.get('status')!='paid':
            continue
        request_row=requests_by_id.get(str(payment.get('request_id') or ''),{})
        quotation=request_row.get('quotation') or {}
        related=[lesson for lesson in lessons if lesson.get('request_id')==payment.get('request_id')]
        completed=[lesson for lesson in related if lesson.get('status')=='completed' and lesson.get('parent_confirmation')=='confirmed']
        total_lessons=max(1,int(quotation.get('number_of_lessons') or len(related) or 1))
        share=float(payment.get('tutor_earnings') or 0)
        if payment.get('payment_arrangement')=='per_lesson' and quotation.get('settlement_arrangement')=='per_lesson_completion':
            paid_lesson_number=int(payment.get('lesson_number') or 0)
            if any(lesson.get('lesson_number')==paid_lesson_number and lesson.get('status')=='completed' and lesson.get('parent_confirmation')=='confirmed' for lesson in related):
                eligible+=share
        elif payment.get('payment_arrangement')=='per_lesson' and related and len(completed)>=total_lessons:
            eligible+=share
        elif quotation.get('settlement_arrangement')=='per_lesson_completion':
            eligible+=share*min(len(completed),total_lessons)/total_lessons
        elif related and len(completed)>=total_lessons:
            eligible+=share
    return round(eligible,2)


def _tutoring_paid_component(payment, field):
    required=float(payment.get('amount_required') or payment.get('amount') or 0)
    paid=float(payment.get('amount_paid') if payment.get('amount_paid') is not None else payment.get('amount') or 0)
    if required<=0:
        return 0.0
    return float(payment.get(field) or 0)*min(1,paid/required)


def _create_tutoring_payout_locked(teacher_email, amount, paid_on, payment_method, reference, earnings_period, teacher_name, processed_by):
    lock_keys=(
        f"payout-teacher:{teacher_email}",
        f"payout-reference:{reference.lower()}",
    )
    with db() as conn:
        _lock_tutoring_records(conn,lock_keys)
        payments=_tutoring_records_in_connection(conn,'TutoringPayment')
        lessons=_tutoring_records_in_connection(conn,'TutoringLesson')
        requests_by_id={row['id']:row for row in _tutoring_records_in_connection(conn,'TutoringRequest')}
        payouts=_tutoring_records_in_connection(conn,'TutoringPayout')
        if any(str(row.get('reference') or '').lower()==reference.lower() for row in payouts):
            return None,'This payout reference has already been recorded.',409
        eligible=_tutoring_eligible_earnings(teacher_email,payments,lessons,requests_by_id)
        previous=sum(float(row.get('amount') or 0) for row in payouts if str(row.get('teacher_email') or '').lower()==teacher_email)
        outstanding=max(0,round(eligible-previous,2))
        if amount>outstanding:
            return None,f'The payout exceeds the teacher eligible outstanding earnings of {outstanding:.2f}.',409
        profile=next((row for row in _tutoring_records_in_connection(conn,'StaffProfile') if str(row.get('email') or '').lower()==teacher_email),{})
        payout={
            'teacher_email':teacher_email,'teacher_name':profile.get('full_name') or teacher_name or teacher_email,
            'amount':amount,'paid_on':paid_on,'payment_method':payment_method,
            'reference':reference,'earnings_period':earnings_period,
            'processed_by':processed_by,'processed_at':now(),
        }
        rid=str(uuid.uuid4()); stamp=now()
        conn.execute(
            'INSERT INTO records(id,entity,data,created_date,updated_date) VALUES(?,?,?,?,?)',
            (rid,'TutoringPayout',json.dumps(payout),stamp,stamp),
        )
    return dict(payout,id=rid,created_date=stamp,updated_date=stamp),None,None


@app.get('/api/tutoring/finance-report')
@login_required
def tutoring_finance_report():
    if current_user().get('role') not in ('admin','bursar'):
        return jsonify(error='Only Bursary or an authorised Admin may view tutoring financial reports.'),403
    start_date=str(request.args.get('start_date') or '').strip()
    end_date=str(request.args.get('end_date') or '').strip()
    teacher_email=str(request.args.get('teacher_email') or '').strip().lower()
    if (start_date and not _valid_iso_date(start_date)) or (end_date and not _valid_iso_date(end_date)):
        return jsonify(error='Report dates must be valid YYYY-MM-DD dates.'),400
    if start_date and end_date and start_date>end_date:
        return jsonify(error='The report start date must be on or before its end date.'),400
    with db() as conn:
        payments=_tutoring_records_in_connection(conn,'TutoringPayment')
        payouts=_tutoring_records_in_connection(conn,'TutoringPayout')
        lessons=_tutoring_records_in_connection(conn,'TutoringLesson')
        requests_by_id={row['id']:row for row in _tutoring_records_in_connection(conn,'TutoringRequest')}
        applications=_tutoring_records_in_connection(conn,'TutorApplication')
    in_period=lambda value: (not start_date or str(value or '')[:10]>=start_date) and (not end_date or str(value or '')[:10]<=end_date)
    if teacher_email:
        payments=[row for row in payments if str(row.get('teacher_email') or '').lower()==teacher_email]
        payouts=[row for row in payouts if str(row.get('teacher_email') or '').lower()==teacher_email]
    period_payments=[row for row in payments if row.get('status') in ('paid','partially_paid','refunded') and in_period(row.get('paid_at') or row.get('submitted_at'))]
    refunds=[row for row in payments if row.get('status')=='refunded' and in_period(row.get('refunded_at'))]
    period_payouts=[row for row in payouts if in_period(row.get('paid_on'))]
    gross_collected=sum(
        float(row.get('original_amount_paid') or 0) if row.get('status')=='refunded'
        else float(row.get('amount_paid') if row.get('amount_paid') is not None else row.get('amount') or 0)
        for row in period_payments
    )
    refund_total=sum(float(row.get('refund_amount') or 0) for row in refunds)
    teachers={}
    for application in applications:
        key=str(application.get('teacher_email') or '').lower()
        if key and (not teacher_email or key==teacher_email):
            teachers[key]={'teacher_email':key,'teacher_name':application.get('full_name') or key}
    for row in payments+payouts:
        key=str(row.get('teacher_email') or '').lower()
        if key and (not teacher_email or key==teacher_email):
            teachers.setdefault(key,{'teacher_email':key,'teacher_name':row.get('tutor_name') or row.get('teacher_name') or key})
    for key,summary in teachers.items():
        eligible=_tutoring_eligible_earnings(key,payments,lessons,requests_by_id)
        already_paid=sum(float(row.get('amount') or 0) for row in payouts if str(row.get('teacher_email') or '').lower()==key)
        summary['eligible_earnings']=eligible
        summary['payouts_recorded']=round(already_paid,2)
        summary['outstanding_earnings']=max(0,round(eligible-already_paid,2))
        summary['overpaid_amount']=max(0,round(already_paid-eligible,2))
    summary={
        'gross_collected':round(gross_collected,2),
        'refunds':round(refund_total,2),
        'net_collected':round(gross_collected-refund_total,2),
        'commission_earned':round(sum(_tutoring_paid_component(row,'commission_amount') for row in period_payments if row.get('status') in ('paid','partially_paid'))-sum(float(row.get('original_commission_amount') or 0) for row in refunds),2),
        'teacher_earnings_accrued':round(sum(_tutoring_paid_component(row,'tutor_earnings') for row in period_payments if row.get('status') in ('paid','partially_paid'))-sum(float(row.get('original_tutor_earnings') or 0) for row in refunds),2),
        'payouts_recorded':round(sum(float(row.get('amount') or 0) for row in period_payouts),2),
        'outstanding_earnings':round(sum(row['outstanding_earnings'] for row in teachers.values()),2),
        'overpaid_earnings':round(sum(row['overpaid_amount'] for row in teachers.values()),2),
    }
    return jsonify({
        'summary':summary,
        'teachers':list(teachers.values()),
        'payments':period_payments,
        'refunds':refunds,
        'payouts':period_payouts,
        'filters':{'start_date':start_date,'end_date':end_date,'teacher_email':teacher_email},
    })


@app.post('/api/tutoring/payouts')
@login_required
def tutoring_payout_create():
    user=current_user()
    if user.get('role') not in ('bursar','admin'):
        return jsonify(error='Only Bursary or an authorised Admin may record teacher payouts.'),403
    data=request.get_json(silent=True) or {}
    teacher_email=str(data.get('teacher_email') or '').strip().lower()
    try: amount=round(float(data.get('amount') or 0),2)
    except (TypeError,ValueError): return jsonify(error='Enter a valid payout amount.'),400
    if not teacher_email or not math.isfinite(amount) or amount<=0: return jsonify(error='Choose a teacher and enter a positive payout amount.'),400
    paid_on=str(data.get('paid_on') or now())[:10]
    if not _valid_iso_date(paid_on): return jsonify(error='Enter a valid payout date in YYYY-MM-DD format.'),400
    payment_method=str(data.get('payment_method') or 'bank_transfer').strip()
    reference=str(data.get('reference') or '').strip()
    if not reference: return jsonify(error='Enter the payout transaction reference.'),400
    row,error,status_code=_create_tutoring_payout_locked(
        teacher_email,amount,paid_on,payment_method,reference,
        str(data.get('earnings_period') or '').strip(),
        str(data.get('teacher_name') or '').strip(),
        str(user.get('email') or ''),
    )
    if error: return jsonify(error=error),status_code
    audit(user,'tutoring_teacher_payout_recorded','TutoringPayout',row['id'],{'teacher_email':teacher_email,'amount':amount})
    _safe_tutoring_notification(notify_email,teacher_email,'tutoring','Tutoring payout recorded',f'A tutoring payout of {amount:.2f} has been recorded. Reference: {reference}.')
    return jsonify(row),201


@app.post('/api/tutoring/lessons')
@login_required
def tutoring_lesson_create():
    user=current_user(); data=request.get_json(silent=True) or {}; role=user.get('role')
    if role not in ('teacher','admin'):
        return jsonify(error='Only the assigned tutor or an authorised Admin may schedule tutoring lessons.'),403
    request_id=str(data.get('request_id') or '')
    request_row=next((row for row in _tutoring_records('TutoringRequest') if row['id']==request_id),None)
    if not request_row: return jsonify(error='Tutoring request not found.'),404
    email=str(user.get('email') or '').lower()
    if role=='teacher' and str(request_row.get('teacher_email') or '').lower()!=email:
        return jsonify(error='You may schedule only tutoring requests assigned to you.'),403
    if request_row.get('status')!='accepted':
        return jsonify(error='The request quotation must be accepted before scheduling.'),400
    lesson={
        'request_id':request_id,'student_id':request_row.get('student_id'),'student_name':request_row.get('student_name'),
        'student_email':request_row.get('student_email'),'guardian_email':request_row.get('guardian_email'),
        'teacher_email':request_row.get('teacher_email'),'tutor_name':request_row.get('tutor_name'),
        'subject':request_row.get('subject'),'teaching_mode':request_row.get('teaching_mode'),
        'arrangement':request_row.get('arrangement'),'group_student_ids':request_row.get('group_student_ids') or [request_row.get('student_id')],'group_students':request_row.get('group_students') or [],'date':str(data.get('date') or '').strip(),
        'time':str(data.get('time') or '').strip(),'duration':str(data.get('duration') or request_row.get('lesson_duration') or '').strip(),
        'meeting_link':str(data.get('meeting_link') or '').strip(),
        'venue':str(data.get('venue') or request_row.get('venue') or '').strip(),
        'status':'scheduled',
    }
    quotation=request_row.get('quotation') or {}
    try: lesson_number=int(data.get('lesson_number') or 1)
    except (TypeError,ValueError): return jsonify(error='Choose a valid lesson number.'),400
    if not 1 <= lesson_number <= max(1,int(quotation.get('number_of_lessons') or 1)): return jsonify(error='Lesson number is outside the accepted package.'),400
    per_lesson=str(quotation.get('payment_arrangement') or 'package_upfront')=='per_lesson'
    payment=next((row for row in _tutoring_records('TutoringPayment') if row.get('request_id')==request_id and row.get('status')=='paid' and (int(row.get('lesson_number') or 0)==lesson_number if per_lesson else int(row.get('lesson_number') or 0)==0)),None)
    if not payment: return jsonify(error='A verified successful payment is required before scheduling this lesson.'),409
    lesson['lesson_number']=lesson_number
    lesson['payment_status']='paid'
    row,schedule_error,status_code=_create_tutoring_lesson_locked(
        lesson,lesson_number if per_lesson else 0,
    )
    if schedule_error: return jsonify(error=schedule_error),status_code
    audit(user,'tutoring_lesson_scheduled','TutoringLesson',row['id'],{'request_id':request_id,'date':lesson['date'],'time':lesson['time']})
    for recipient in {request_row.get('guardian_email'),request_row.get('student_email')} - {None, ''}:
        _safe_tutoring_notification(notify_email,recipient,'tutoring','Tutoring lesson scheduled',
                 f'A {lesson["subject"]} tutoring lesson was scheduled for {lesson["date"]} at {lesson["time"]}.')
    return jsonify(row),201


@app.patch('/api/tutoring/lessons/<rid>')
@login_required
def tutoring_lesson_update(rid):
    user=current_user(); data=request.get_json(silent=True) or {}; role=user.get('role')
    existing=next((row for row in _tutoring_records('TutoringLesson') if row['id']==rid),None)
    if not existing: return jsonify(error='Tutoring lesson not found.'),404
    expected_updated_date=existing.get('updated_date')
    schedule_update=False
    email=str(user.get('email') or '').lower()
    if role in ('parent','student'):
        linked_ids={str(x.get('_record_id') or x.get('id') or '') for x in linked_students(user)}
        owns_lesson=str(existing.get('student_id') or '') in linked_ids or bool(linked_ids.intersection(set(map(str,existing.get('group_student_ids') or []))))
        is_authorized_guardian=role=='parent' and str(existing.get('guardian_email') or '').lower()==email
        is_authorized_student=role=='student' and (str(existing.get('student_email') or '').lower()==email or owns_lesson)
        if not owns_lesson or not (is_authorized_guardian or is_authorized_student):
            return jsonify(error='This lesson does not belong to one of your children.'),403
        action=str(data.get('action') or '')
        if action in ('request_cancellation','request_reschedule'):
            if existing.get('status') not in ('scheduled','rescheduled'): return jsonify(error='Only scheduled lessons can be cancelled or rescheduled.'),409
            existing['status']='cancellation_requested' if action=='request_cancellation' else 'reschedule_requested'
            existing['parent_request_note']=str(data.get('message') or '').strip()[:1500]
            existing['parent_requested_at']=now()
        elif existing.get('status')=='completed' and action=='confirm_completion':
            existing['parent_confirmation']='confirmed'; existing['parent_confirmed_at']=now()
        elif existing.get('status')=='completed' and action=='report_problem':
            existing['parent_confirmation']='disputed'; existing['parent_dispute_note']=str(data.get('message') or '').strip()[:1500]
            existing['disputed_at']=now()
        else:
            return jsonify(error='Choose a valid lesson action. Completed lessons can be confirmed or disputed; scheduled lessons can be cancelled or rescheduled.'),400
    elif role=='teacher' and str(existing.get('teacher_email') or '').lower()==email:
        status=str(data.get('status') or existing.get('status') or 'scheduled')
        if status not in ('completed','cancelled','rescheduled'):
            return jsonify(error='Teachers may mark lessons completed, cancelled or rescheduled.'),400
        if existing.get('status')=='completed' and status!='completed':
            return jsonify(error='A completed lesson cannot be reopened by the tutor. Contact the school office if a correction is needed.'),409
        existing['status']=status
        for key in ('date','time','duration','meeting_link','venue','attendance','lesson_report'):
            if key in data: existing[key]=str(data[key]).strip()
        if status=='completed': existing['teacher_completed_at']=now()
        if status in ('scheduled','rescheduled') and (
            status=='rescheduled' or any(key in data for key in ('date','time','duration','meeting_link','venue'))
        ):
            schedule_update=True
    elif role=='admin':
        action=str(data.get('action') or '')
        if action=='resolve_cancellation':
            resolution=str(data.get('resolution') or '')
            if existing.get('status')!='cancellation_requested':
                return jsonify(error='This lesson does not have an open cancellation request.'),409
            if resolution=='approved':
                existing['status']='cancelled'
            elif resolution=='rejected':
                existing['status']='scheduled'
            else:
                return jsonify(error='Choose approved or rejected for the cancellation request.'),400
            existing['admin_resolution']=resolution
            existing['admin_resolved_at']=now()
        elif action=='resolve_reschedule':
            resolution=str(data.get('resolution') or '')
            if existing.get('status')!='reschedule_requested':
                return jsonify(error='This lesson does not have an open rescheduling request.'),409
            if resolution=='approved':
                existing['date']=str(data.get('date') or '').strip()
                existing['time']=str(data.get('time') or '').strip()
                existing['status']='rescheduled'
                schedule_update=True
            elif resolution=='rejected':
                existing['status']='scheduled'
            else:
                return jsonify(error='Choose approved or rejected for the rescheduling request.'),400
            existing['admin_resolution']=resolution
            existing['admin_resolved_at']=now()
        elif action=='resolve_dispute':
            resolution=str(data.get('resolution') or '')
            if existing.get('parent_confirmation')!='disputed':
                return jsonify(error='This completed lesson does not have an open parent dispute.'),409
            if resolution=='confirmed':
                existing['parent_confirmation']='confirmed'
                existing['parent_confirmed_at']=now()
            elif resolution=='rejected':
                existing['parent_confirmation']='dispute_resolved_against_tutor'
            else:
                return jsonify(error='Choose confirmed or rejected for the lesson dispute.'),400
            existing['admin_dispute_resolution']=resolution
            existing['admin_resolved_at']=now()
        else:
            status=str(data.get('status') or existing.get('status') or 'scheduled')
            if status not in ('scheduled','completed','cancelled','rescheduled'):
                return jsonify(error='Invalid lesson status.'),400
            existing['status']=status
            for key in ('date','time','duration','meeting_link','venue'):
                if key in data: existing[key]=str(data[key]).strip()
            if status in ('scheduled','rescheduled') and any(key in data for key in ('date','time','duration','meeting_link','venue')):
                schedule_update=True
    else:
        return jsonify(error='You do not have permission to update this tutoring lesson.'),403
    row,schedule_error,status_code=_update_tutoring_lesson_locked(
        rid,existing,expected_updated_date,validate_schedule=schedule_update,
    )
    if schedule_error: return jsonify(error=schedule_error),status_code
    audit(user,'tutoring_lesson_updated','TutoringLesson',rid,{'status':existing.get('status'),'parent_confirmation':existing.get('parent_confirmation')})
    if role=='teacher' and existing.get('status')=='completed':
        _safe_tutoring_notification(notify_email,existing.get('guardian_email'),'tutoring','Tutoring lesson completed','The tutor marked a lesson completed. Please confirm the lesson or report a problem in your portal.')
    if role=='teacher' and existing.get('status') in ('cancelled','rescheduled'):
        _safe_tutoring_notification(notify_email,existing.get('guardian_email'),'tutoring','Tutoring lesson updated',f'The tutor updated the lesson status to {existing.get("status")}.')
    if role in ('parent','student') and existing.get('status') in ('cancellation_requested','reschedule_requested'):
        _safe_tutoring_notification(notify_email,existing.get('teacher_email'),'tutoring','Tutoring lesson change requested',f'The parent requested {existing.get("status").replace("_"," ")}.')
        _safe_tutoring_notification(notify_roles,('admin','principal'),'tutoring','Tutoring lesson change requested','A parent requested a tutoring lesson cancellation or reschedule.')
    if role in ('parent','student') and existing.get('parent_confirmation')=='disputed':
        _safe_tutoring_notification(notify_roles,('admin','principal'),'tutoring','Tutoring lesson dispute reported',f'A parent reported a problem with a completed {existing.get("subject") or "tutoring"} lesson.')
    if role=='admin' and action in ('resolve_cancellation','resolve_reschedule','resolve_dispute'):
        resolution=existing.get('admin_resolution') or existing.get('admin_dispute_resolution') or 'updated'
        for recipient in {existing.get('guardian_email'),existing.get('student_email'),existing.get('teacher_email')} - {None,''}:
            _safe_tutoring_notification(notify_email,recipient,'tutoring','Tutoring lesson issue resolved',f'The school recorded a resolution ({resolution}) for a tutoring lesson.')
    return jsonify(row)


@app.route('/api/<path:api_path>', methods=['GET', 'POST', 'PUT', 'PATCH', 'DELETE', 'OPTIONS'])
def api_not_found(api_path):
    # Unknown API routes must always return JSON, including unsupported methods.
    # Otherwise Flask's default HTML 404/405 page breaks frontend JSON handling.
    return jsonify(error='API endpoint not found. Check that the deployed backend includes this API route.'), 404

@app.get('/<path:path>')
def spa(path):
    # Do not serve the SPA for uploads or API paths; those have their own handlers.
    if path == 'api' or path.startswith('api/') or path == 'uploads' or path.startswith('uploads/'):
        return jsonify(error='Not found.'), 404
    dist = ROOT / 'dist'
    index_file = dist / 'index.html'
    if not index_file.is_file():
        return ('Frontend build is missing. Run setup.bat to install dependencies and build the frontend, then restart the server.', 503)
    candidate = dist / path
    # Serve real build assets directly; otherwise hand the route to React Router.
    if candidate.is_file():
        return send_from_directory(dist, path)
    return send_from_directory(dist, 'index.html')


init_db()

if __name__ == '__main__':
    app.run(
        host='0.0.0.0',
        port=5000,
        debug=False
    )
