# ULTIMAX Delivery Docket System

This app captures delivery dockets online, saves completed dockets in SQLite, and provides a billing and work register. Dockets record their creator and workflow participants; billing changes record who made the change and when. Staff can access dockets they created or are assigned to; administrators can access all dockets and manage accounts. Billing records include an amount, invoice reference, and status; the app does not collect customer payments.

The welcome page links to the billing register and (for administrators) workflow and account management. Administrators start each multi-user docket by assigning three different active accounts: Stage 1 enters client and trip details, Stage 2 enters fleet and office details, and Stage 3 reviews, signs, and submits the docket. Each assignee can edit only their own stage; earlier data is retained and read-only after handoff. Staff can register using an email address, verify it through an emailed link, and wait for an administrator to approve their Staff account. Administrators can also invite users directly, choose Staff or Admin privileges, disable accounts, and change roles. Invited users receive a one-time email link to set their password; they cannot sign in until they complete setup. Public signups cannot choose or grant themselves privileges. The first administrator is seeded from `ADMIN_EMAIL` and `ADMIN_PASSWORD` the first time the database is initialized.

## Run locally

Requires Python 3.10 or later.

In PowerShell:

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
$env:SECRET_KEY = (python -c "import secrets; print(secrets.token_hex(32))")
$env:ADMIN_EMAIL = "admin@example.com"
$env:ADMIN_PASSWORD = "use-a-unique-password-of-at-least-12-characters"
$env:PUBLIC_BASE_URL = "http://localhost:8080"
# Configure an SMTP provider to enable account and activity emails.
$env:SMTP_HOST = "smtp.example.com"
$env:SMTP_PORT = "587"
$env:SMTP_USERNAME = "smtp-account"
$env:SMTP_PASSWORD = "smtp-password"
$env:SMTP_FROM_EMAIL = "dockets@example.com"
$env:SMTP_USE_TLS = "true"
python serve.py
```

Open `http://localhost:8080`. Dockets are stored in `instance\dockets.sqlite3` by default. Change `DATABASE_PATH` to store the database elsewhere.

Account emails require `SMTP_HOST`, `SMTP_FROM_EMAIL`, and the externally reachable `PUBLIC_BASE_URL`. When SMTP authentication is enabled, configure both `SMTP_USERNAME` and `SMTP_PASSWORD`. `SMTP_USE_TLS` defaults to true for STARTTLS; set `SMTP_USE_SSL=true` for an SMTP-over-SSL endpoint. Use a provider-issued app password or credential, not a personal mailbox password. Never commit secrets into the project files. Until email delivery is configured, signup, administrator invitations, password reset, and notifications are unavailable.

## Hosted deployment

The included `Dockerfile` can be used on a container hosting platform. Configure these environment variables in the hosting service:

- `SECRET_KEY`: a long, random secret unique to this deployment.
- `ADMIN_EMAIL` and `ADMIN_PASSWORD`: the initial administrator account; use a unique password of at least 12 characters. These values seed the first administrator only. Changing them does not reset an existing account's password.
- `PUBLIC_BASE_URL`: the public HTTPS address of the deployed app, used in email links.
- `SMTP_HOST`, `SMTP_PORT`, `SMTP_USERNAME`, `SMTP_PASSWORD`, `SMTP_FROM_EMAIL`, and `SMTP_USE_TLS` (or `SMTP_USE_SSL`): email delivery settings for verification, password reset, and account/docket notifications.
- `COOKIE_SECURE=true`: require HTTPS for the sign-in cookie.
- `DATABASE_PATH`: a path on a persistent mounted volume, such as `/data/dockets.sqlite3`.

Mount persistent storage at the directory used by `DATABASE_PATH`; otherwise saved records may be lost when the service restarts or is redeployed. This SQLite setup is intended for a single running app instance. Do not scale it horizontally without moving the data store to a shared database.

### Public account access checklist

Before opening registration to staff, confirm the deployed service has a persistent database, a unique `SECRET_KEY`, the initial administrator credentials, `COOKIE_SECURE=true`, and `PUBLIC_BASE_URL` set to the exact public HTTPS origin. Configure a working SMTP sender and test delivery to a mailbox outside the hosting provider. Keep all credentials in the host's secret/environment settings; never send them in chat or commit them to the project.

Test the complete flow with an authorized work email: sign up, receive and open the verification link, approve the pending Staff account from **Manage users**, sign in, request a password reset, and use the one-time reset link. Public registration only creates a pending Staff account; it cannot grant Administrator access. If email delivery or administrator review is unavailable, the public account flow is not ready.

The app has a health check at `/healthz`. Use HTTPS, restrict access to intended staff, and back up the mounted database before deploying schema changes. Keep SMTP and admin credentials in the hosting provider's secret manager. Password resets are one-time links that expire after one hour; signup verification links expire after 24 hours. Resetting a password invalidates existing login sessions for that account. The billing register stores invoice information only; it is not an accounting integration and does not issue invoices.

The Docker image uses Render's default web-service port, `10000`; the server also honors a platform-provided `PORT` value if you override it.

Account emails are sent to the affected user for verification, password reset, invitation, approval, role changes, and account status changes. Active administrators are notified when a user verifies an email and awaits approval. Workflow assignees are emailed when their stage is ready; the workflow creator and active administrators are notified after final submission. Billing status changes notify the docket creator and administrators. Operational notifications contain a short summary and an authenticated link, not signatures or the full docket. Email delivery failures are logged and do not undo a saved docket or account change.

On an existing database, newly added ownership fields are left empty for historical dockets because their original creator cannot be reliably determined. Historical dockets are treated as completed records, remain visible to administrators, and retain their existing content.

## Workflow

1. An administrator opens **Create docket workflow**, selects one active user for each of the three stages, and creates the workflow. The docket number is reserved immediately.
2. The assigned Stage 1 user opens the docket from **Billing and workflow register**, completes client and trip details, and saves to hand off to Stage 2.
3. Stage 2 completes fleet, crew, attachment checklist, and office details, then hands off to Stage 3. Stage 3 reviews the saved information, adds signatures, and submits the completed docket.
4. In-progress items appear in the register with their current stage. After final submission, the docket appears as **Pending** for billing. Clicking its docket number opens the complete saved docket and its stage history.
5. Use **Print / Save PDF** from the docket page for a printable copy. Do not open `ULTIMAX Delivery Docket.html` directly from File Explorer: a `file://` preview has no signed-in session or database connection.

The welcome dashboard includes all-time leaderboards for drivers, ushers, vehicles, and requesters. Each saved docket counts once per name, even if it contains multiple trip rows. Administrators see statistics across all dockets; staff see dockets they created or are assigned to. New dockets can record a vehicle name and make. Older dockets without those fields are shown using their fleet ID or registration, with the make marked as not recorded.

Server-side validation checks client, date, trip, time, location, passenger, billing, and signature data; trip times entered as `HH:MM` or common AM/PM formats are normalized to `HH:MM` before storage. Signature images must be valid PNG data, and trip/passenger totals are recalculated before storage. The app stores signatures as part of the docket record. Do not enter sensitive payment-card data.

## Separate demo database

Do not add fabricated dockets to the live billing database. To create clearly marked fictional records for a local demonstration, install the requirements and run `python seed_demo_data.py`. The script creates `instance\demo_dockets.sqlite3`, refuses to overwrite an existing demo database, and prints temporary local login credentials. The database is ignored by Git and the demo seeder is not copied into the Render image. Keep the demo environment separate from production and do not use its records for billing.

## Tests

Run the app tests with `python -m unittest -v test_app` after installing the requirements. The tests use a temporary SQLite database and a mocked email sender.
