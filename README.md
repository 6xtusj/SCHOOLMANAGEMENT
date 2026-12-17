# Nigerian School Management System

This repository contains a React/Vite school-management interface served by a Flask API. Data is stored in SQLite for local development and tests, or PostgreSQL for hosted deployments. Production uploads can be stored privately in the same PostgreSQL database.

## Main workflows

- **Admin:** school settings, academic sessions and terms, students, staff, portal accounts, class arms, subjects, teacher assignments, attendance, results, finance, admissions, timetable, notices, permissions and audit activity.
- **Academic calendar:** Admin → Settings lets administrators create dated academic sessions and First, Second and Third Terms, manage break/holiday and examination dates, select the current term and advance its stage. The current period feeds results, fees, dashboards and report cards. Teachers can enter results only while the current term is open or in the examination stage. Finishing a term clears it as the current term while retaining its session and historical records.
- **Bursary:** fee schedules, payment records, fee-status reports, receipt review, payroll, school bank accounts, Paystack setup and gateway reconciliation. Paystack checkout is available to families only after Bursary configures the school key.
- **Students and families:** Parent access is limited to children explicitly linked to their account/email; a class assignment does not make every student a teacher's child. Students can generate their ID card from Profile & Settings.
- **Other portals:** Principal oversight and approvals, teacher attendance/results/timetable, student/parent finance and report cards, library management, and restricted School Nurse health records.

The backend enforces role permissions and validates sensitive writes. Only Bursary can propose fees or record student payments; the Principal approves fee and salary proposals. Admin finance is read-only oversight. Repeated pending fee submissions with the same payload reuse the existing request. Submitted bank-transfer receipts do not become ledger payments until Bursary approves them.

**Tutoring marketplace:** Admin can enable tutoring, configure lesson fee limits and commission, and approve or suspend teacher tutors. Teachers apply and manage tutoring services; parents and students submit lesson requests; teachers accept, decline or revise quotations; accepted requests proceed to payment records and scheduled online/private lessons. Lessons must be scheduled for a future date and time in Nigeria school time (Africa/Lagos, UTC+1); duplicate lesson numbers and overlapping tutor schedules are rejected atomically. Bursary verifies manual payments, records refunds already processed outside the app with their transaction references, and records reconciled tutor payouts; Admin handles tutor approvals and lesson disputes. Bursary and Admin can filter and export tutoring finance reports, including collections, refunds, commissions, outstanding earnings and payout history. Principal has read-only operational oversight, while students, parents and tutors see only their own tutoring records.

### Mobile app and installation

The portal layout adapts to phone screens, including a collapsible navigation drawer, touch-sized controls and horizontally scrollable data tables. After deployment over HTTPS, users can install the portal from the **Install app** action in the portal menu; on iPhone/iPad, open the site in Safari and choose **Share → Add to Home Screen**. The app uses the manifest icons and theme colors for the installed app and its launch screen. The service worker caches only the static app shell and assets; signing in and loading school data still require a network connection.

Users can add a passkey in **Profile & settings** and then sign in with the device's Face ID, fingerprint or device passcode instead of entering their email and password. Passkeys are tied to the website and device credential; the school never receives or stores biometric data or a device PIN. Password sign-in remains available as a recovery method. Principal, Bursar and School Nurse accounts still verify a one-time email code after passkey sign-in. Passkeys require HTTPS (localhost is supported for development).

**Notification settings** lets each user enable browser push on a device and choose which portal categories can send push alerts. Push is off by default; existing in-app alerts and email preferences are unchanged. Browser permission must be granted by the user. For iPhone/iPad, install the site to the Home Screen before enabling push. Push message previews use generic text so private student or finance details are not exposed on a lock screen.

To configure browser push delivery, generate a VAPID key pair locally and set `VAPID_PUBLIC_KEY`, `VAPID_PRIVATE_KEY`, and `VAPID_SUBJECT` in the server environment (never expose the private key in frontend code or a `VITE_*` setting). For example:

```python
import base64
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat
from py_vapid import Vapid

vapid = Vapid()
vapid.generate_keys()
public_key = vapid.public_key.public_bytes(
    Encoding.X962,
    PublicFormat.UncompressedPoint,
)
print("VAPID_PUBLIC_KEY=" + base64.urlsafe_b64encode(public_key).decode().rstrip("="))
private_key = vapid.private_key.private_numbers().private_value.to_bytes(32, "big")
print("VAPID_PRIVATE_KEY=" + base64.urlsafe_b64encode(private_key).decode().rstrip("="))
```

Keep the generated private key in the deployment's secret environment, and set `VAPID_SUBJECT` to a monitored `mailto:` address. Without all three settings, users can still use in-app and email notifications, but push delivery remains unavailable.

All portal roles can change their login email from **Profile & settings → Login email address**. The account holder must re-enter the current password and verify a code sent to the new address. This is separate from changing contact details on a student or staff record.

### Student health and emergency records

Invite a staff account with the **school_nurse** role for the dedicated health-record portal. It requires email-code MFA. Admin and Principal access is a fallback only while no active School Nurse account exists; suspend or deactivate the nurse account during a period without nurse coverage to enable that fallback. Health details are stored in a separate encrypted table and are not included in general student records or CSV exports. Reads and updates are audit logged. Store only information needed for student care, obtain and document the appropriate consent or other lawful basis, and establish retention, access-review and incident-response procedures before entering real health data. Keep the production `SECRET_KEY` stable; changing it without a planned key migration makes encrypted health details unreadable.

### CSV import and external examinations

Admin can import or export student and staff records from the relevant register pages. Imports are limited to 500 rows and 1 MB per file, validate columns and duplicates, and require a successful preview before commit. Student admission numbers can be generated during import; use the class-arm ID from the school setup for class placement. CSV exports contain personal information and must be transferred and stored securely.

Admin and Principal can register candidates and manually record WAEC, NECO and BECE subjects/results from the external-examination page. These are school-maintained records; the app does not submit candidates or verify results with the examination bodies.

### Boarding schools

Admin → Settings offers **Day school only**, **Boarding school only**, or **Day and boarding students**. Day-only mode hides boarding tools. In mixed schools, Admin assigns each learner as a day student or boarder in their student record; boarding-only mode treats all active learners as boarders. Admin → Boarding management configures houses, gender eligibility, capacity, rooms, bed labels and wardens. Student room/bed assignments are checked for house/room validity, capacity and duplicate bed allocation.

Invite staff with the **boarding_staff** role for a dedicated Warden/Matron portal, or use Staff roles & additional privileges to grant and revoke boarding duties on an existing staff account. Boarding staff can record daily roll-call, routine leave decisions and welfare incidents. Overnight leave requires Principal approval; a requester cannot approve their own request. Students and linked parents see boarding details, roll-call history and leave requests only for a boarder. Boarding-only fee items are configured by Bursary and require Principal approval like other fee changes.

Welfare/incident records are restricted to authorised boarding staff, Principal and Admin. Confirm local safeguarding, retention and emergency-response policies before recording real student welfare information.

## Local setup

Requirements: Python 3.10+ and Node.js 20.19+ (or a current Node LTS release).

### Windows

1. Copy `.env.example` to `.env` if local environment settings are needed. Keep `.env` private and out of Git.
2. Run `setup.bat` to install Python and npm dependencies and build the frontend.
3. Run `start.bat`.
4. Open `http://127.0.0.1:5000`.

The local-only bootstrap account is `admin@school.local` / `Admin123!`. Change it before using any network-accessible environment. This is not a production credential.

### Developer workflow

Run Flask and Vite in separate terminals:

```powershell
.venv\Scripts\python.exe app.py
npm run dev
```

Open `http://localhost:5173`; Vite proxies `/api` requests to Flask. Useful checks:

```powershell
npm run test:backend
npm run lint
npm run build
```

The backend regression suite uses a temporary test database. It does not intentionally modify `school.db` or `school_demo.db`.

For an isolated demo dataset, run `start_demo.bat`. It uses `school_demo.db`, separate from `school.db`. Demo accounts share the local-only password `DemoSchool2026!`; remove demo accounts and data before any public deployment.

## Database and uploads

- With `DATABASE_URL` unset, local development uses SQLite (`school.db`, or `SCHOOL_DB_PATH` if set). Local uploads are stored under `uploads/`.
- Set `DATABASE_URL` to a PostgreSQL connection string for Neon or another supported PostgreSQL host. PostgreSQL takes precedence over `SCHOOL_DB_PATH`.
- Schema changes are applied additively at startup. Pointing the app at a new PostgreSQL database creates its schema; it does **not** copy existing SQLite records.
- In production set `APP_ENV=production`, a stable private `SECRET_KEY`, and `UPLOAD_STORAGE=database`. The service refuses unsafe production defaults and stores uploaded file bytes in PostgreSQL.
- Never expose `DATABASE_URL`, `SECRET_KEY`, Paystack keys, email credentials, or `.env` through Git, screenshots, frontend code, or `VITE_*` variables.

If existing local uploads need to be copied to Neon, configure `UPLOAD_DIR` and run `python migrate_local_uploads_to_neon.py` against the intended database. The migration copies files; it does not delete the originals. Back up the database and uploads before migrations.

## Render with Neon/PostgreSQL

The repository includes a Render Blueprint in `render.yaml`. Use separate Neon databases for development and production; keep the production URL only in Render's server-side environment.

1. Create a Neon PostgreSQL database and set Render's `DATABASE_URL` to its TLS connection string. Use the pooled connection string when appropriate.
2. Deploy the Blueprint. It configures production mode, database-backed uploads and a generated `SECRET_KEY`. If creating a Render Web Service manually, set these values yourself.
3. For first-time administrator creation, provide `INITIAL_ADMIN_EMAIL` and a unique `INITIAL_ADMIN_PASSWORD` of at least 16 characters, with uppercase and lowercase letters, a number and a symbol. Remove the bootstrap password after the administrator has signed in.
4. Set `PUBLIC_BASE_URL` to the final HTTPS origin. Configure a school email provider in Admin → Settings and send a test email before inviting users. On Render Free, use Brevo or Resend API rather than SMTP.
5. In Bursary → Set up Paystack, configure a Paystack test key first. Configure the webhook at `https://YOUR-DOMAIN/api/payments/paystack/webhook` and verify the HTTPS deployment and sandbox flow before considering live transactions.
6. Open `/healthz` and confirm the database engine is PostgreSQL. If it reports SQLite or the database is unavailable, stop entering records and correct the deployment configuration.
7. Test each role and school workflow with demo data, review logs, and verify backups before entering real student or financial data.

Existing SQLite records are not automatically migrated to Neon. Do not switch production to a new database until its data has been deliberately migrated and verified. Keep the source database unchanged until then.

If saved email settings cannot be decrypted because the original `SECRET_KEY` is unavailable, first try restoring that exact key. As a last resort, an Admin can use **Reset saved email settings** in Admin → Settings, then enter and test the provider credentials again. This clears only the encrypted database email configuration; email delivery history and other school data are retained. Server environment email settings are not changed by this reset.

## Oracle VM and optional Netlify frontend

`deployment/oracle/docker-compose.yml` runs the app behind Caddy with persistent Docker volumes for SQLite, uploads and HTTPS certificates. It is intended for a single VM and limited evaluation, not high availability.

1. Create an Ubuntu VM, restrict SSH, allow inbound ports 80/443, and point a domain's DNS `A` record to the VM.
2. Install Docker Engine and the Compose plugin from Docker's official Ubuntu instructions.
3. Copy `deployment/oracle/app.env.example` to `.env`. Set `DOMAIN`, a unique administrator email/password and a strong stable `SECRET_KEY`; protect the file with `chmod 600 .env`.
4. From the project directory start the stack:

   ```sh
   docker compose --project-directory . -f deployment/oracle/docker-compose.yml up -d --build
   ```

5. Confirm `https://YOUR_DOMAIN/healthz` returns a healthy response. Back up the named Docker volumes off the VM and test restoration.

Netlify can host only the React frontend; the Flask API and storage must remain available on the backend host. The optional Netlify build uses `NETLIFY_API_ORIGIN` to proxy requests. Never add backend secrets to Netlify's build environment.

## Backups, recovery and operations

### PostgreSQL backups

For a Neon production database, configure Neon-managed backups on the production **root branch**. In the Neon Console open **Backup & restore → Edit schedule** and enable a daily schedule with retention appropriate to the school's recovery objectives (up to 35 days for scheduled snapshots under current Neon documentation). Automated schedules are plan-dependent and incur snapshot storage charges; confirm availability and pricing for the school's plan. Also confirm the project's point-in-time restore history window. This app does not change Neon project settings automatically.

At least quarterly, rehearse a restore into a separate branch or empty test database. Before any production restore, stop school data entry, inspect the intended recovery point, confirm the restore target and its branch-wide impact, then restore and verify login, student, academic, finance and uploaded-file records before a controlled cutover. A Neon point-in-time restore overwrites the selected branch rather than merging data; it affects all databases on that branch. Neon preserves the pre-restore branch state for rollback. See Neon's [Backup & restore guide](https://neon.com/docs/guides/backup-restore) and [Instant restore guide](https://neon.com/docs/postgres/backup-restore/branch-restore).

Install PostgreSQL client tools (`pg_dump` and `pg_restore`) and set `DATABASE_URL` to the intended database. Store backups off-host:

```powershell
python backup_postgres.py .\backups
```

Test a restore into a **new, empty** database first. The restore script prompts for confirmation and does not drop existing objects:

```powershell
$env:DATABASE_URL = "postgresql://USER:PASSWORD@HOST/EMPTY_TEST_DB?sslmode=require"
python restore_postgres.py .\backups\school_postgres_YYYYMMDDTHHMMSSZ.dump
```

Verify student, academic, finance and uploaded-file records before considering a controlled cutover. A live database is not a backup; schedule off-host backups and periodically perform a restore drill.

### If hosted records appear missing

1. Stop data entry and do not repeatedly change database URLs or restore over the current database.
2. Capture `/healthz` and deployment logs, redacting secrets. Confirm the engine is PostgreSQL and the database is healthy.
3. Verify the configured Neon project, branch and database name without sharing connection credentials.
4. Locate and preserve local databases and backups. Restore a candidate into a separate test database and compare record counts and representative records before planning any cutover.

Keep the same `SECRET_KEY` across restarts and backups. Encrypted staff bank details cannot be decrypted after an unplanned key change; plan a secure migration before rotating it. Backups and recovery procedures should cover database records and uploaded files together.

### One-time recovery for a legacy Render administrator

Only use this procedure if production startup refuses the existing `admin@school.local` account because it still has the local default password:

1. In Render's service environment, set `ROTATE_LEGACY_ADMIN_PASSWORD=true`, `INITIAL_ADMIN_EMAIL=admin@school.local`, and a new unique `INITIAL_ADMIN_PASSWORD` meeting the production password requirements.
2. Deploy, verify the service health, and sign in with the new password.
3. Remove the rotation flag and bootstrap password, then redeploy.

The one-time migration updates the existing password hash and invalidates prior sessions; it does not recreate school records or reset the database. Do not enable SQLite in production to bypass this safeguard.

## Important limitations

- A live Neon connection, Render deployment, backup restore, and real Paystack sandbox/live transaction must be verified in the target environment; local tests cannot confirm these external services.
- Paystack credentials are school-owned. Keep checkout disabled until Bursary configures a key and the school's test flow is verified.
- The application does not provide offline-first data entry or automatic conflict resolution.
- Frontend pages are code-split and loaded on demand to reduce initial downloads; school records are not persisted for offline use.
- Upload validation is not antivirus scanning. Apply appropriate document scanning, retention and privacy controls at the hosting/storage layer.
- A single-VM SQLite deployment is not a substitute for managed database backups or high availability.
