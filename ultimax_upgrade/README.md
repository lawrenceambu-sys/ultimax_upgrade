# ULTIMAX Delivery Operations | Upgrade package

A Flask internal transport docket system with a responsive navy-and-white dashboard, role-aware menu, assigned work queue, searchable/paginated docket register, billing status cards, leaderboards, printable records and CSV exports. Local and Docker deployments use SQLite; Wasmer Edge uses managed PostgreSQL. Existing 3-stage workflow, authentication, account approval, email, and ownership rules are retained from the recovered source baseline.

## 1. Quick start — Windows PowerShell

Install Python 3.12, extract the ZIP, open PowerShell in the extracted `ultimax_upgrade` folder, then run:

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
$env:SECRET_KEY = (.\.venv\Scripts\python.exe -c "import secrets; print(secrets.token_hex(32))")
$env:ADMIN_EMAIL = Read-Host "Administrator work email"
$secret = Read-Host "Administrator password (12+ characters)" -AsSecureString
$env:ADMIN_PASSWORD = [System.Net.NetworkCredential]::new('', $secret).Password
$env:PUBLIC_BASE_URL = 'http://localhost:8080'
$env:COOKIE_SECURE = 'false'
$env:HOST = '127.0.0.1'
.\.venv\Scripts\python.exe serve.py
```

Open http://localhost:8080 and sign in with the email and password you entered. A new database is created under `instance/dockets.sqlite3`. The first administrator is seeded only when no administrator exists. Keep the secret stable between restarts using your local secret management process. Never commit credentials. For local or Docker hosting, configure SMTP for invitations, verification, password reset and workflow notifications. Wasmer Edge uses its native `sendmail` service instead.

## 2. Deployment

### Render

The repository includes `render.yaml` for a Render Docker Blueprint. From
Render, choose **New > Blueprint**, connect the private GitHub repository,
and apply the blueprint. Keep one web instance and do not remove the
`docket-data` disk mounted at `/data`.

Before the first deployment, provide:

- `ADMIN_EMAIL`
- `ADMIN_PASSWORD`
- `PUBLIC_BASE_URL` set to the HTTPS address Render assigns or your custom domain
- SMTP variables for verification, invitations and password reset

GitHub Pages cannot host this application because it requires a Python server
and persistent database storage. Do not enable GitHub Pages for this repository.

### Wasmer Edge

The repository includes `app.yaml` and `wasmer.toml` for the current Wasmer
Edge deployment at `ultimax-upgrade.wasmer.app`. Wasmer uses its Python/Flask
Anybuild path (Uvicorn with WSGI), not the conventional Dockerfile. Deploy
from the repository root with the Wasmer CLI:

```powershell
wasmer deploy
```

The Wasmer configuration provisions managed PostgreSQL and enables Wasmer's
native email transport. Wasmer supplies `DB_HOST`, `DB_PORT`, `DB_NAME`,
`DB_USERNAME` and `DB_PASSWORD` to the app. Email requires a Wasmer plan that
supports outbound email; no Gmail SMTP password is used.

Before deploying, add these as **runtime secrets** in the Wasmer dashboard:

- `SECRET_KEY`: generate a new value with
  `python -c "import secrets; print(secrets.token_hex(32))"`
- `ADMIN_EMAIL`: administrator email address
- `ADMIN_PASSWORD`: unique password of at least 12 characters

Do not put these secrets in `app.yaml`, `wasmer.toml`, a Dockerfile, or build
variables. The checked-in `app.yaml` contains only non-secret app settings.
Revoke the Gmail App Password previously used for SMTP, remove the old
`SMTP_HOST`, `SMTP_USERNAME` and `SMTP_PASSWORD` runtime settings, and replace
the previously exposed `SECRET_KEY`. `ADMIN_EMAIL` and `ADMIN_PASSWORD` seed
the administrator only when the database has no admin; change an existing
admin password through the app's password-reset flow after email is working.
The deployment uses PostgreSQL because Wasmer Edge volumes are shared
read/write and are not suitable for SQLite. Do not configure a SQLite volume
for this app on Wasmer Edge.

If moving existing records from SQLite, first obtain a protected copy of
`dockets.sqlite3`. Deploy once so Wasmer creates the PostgreSQL schema, pause
production writes, and run the migration script locally with the Wasmer
database credentials set in your shell:

```powershell
python migrate_sqlite_to_postgres.py C:\path\to\dockets.sqlite3
```

The script refuses to overwrite a populated target database. It permits only
the initial administrator created at first startup, which it replaces with the
source database's users. Verify record counts and access before resuming
production use. Back up the source and never paste database credentials into
chat, source files, or build logs.

Use a Linux or Windows Docker host or a container service that supports persistent storage. Do not deploy on static hosting or directly to Cloudflare Workers: this package requires a Python web server and a persistent database. A Workers/D1 migration is a separate task. On the server:

1. Copy `.env.example` to `.env`. Replace the sample key and password. Generate a key with `python -c "import secrets; print(secrets.token_hex(32))"`. Configure the administrator work email and SMTP credentials; never put `.env` in Git.
2. For a local trial, retain `PUBLIC_BASE_URL=http://localhost:8080` and `COOKIE_SECURE=false`. Run `docker compose up --build -d`. The default service listens on host loopback port 8080 and uses a named persistent volume.
3. For production, place an HTTPS reverse proxy (e.g. Caddy or Nginx) in front of `127.0.0.1:8080`; point your DNS name at that server. Use a valid TLS certificate. Set `PUBLIC_BASE_URL` to the actual HTTPS URL and `COOKIE_SECURE=true`; restart via `docker compose up -d --build`. Restrict access to authorized users; enforce network-level login/auth endpoint rate limits before exposing publicly. Do not publish the raw HTTP service.
4. Verify `docker compose ps` and `docker compose logs --tail=100 docket`. Health endpoint: `/healthz`. Test real email delivery and the complete user/role workflow before production acceptance.

For a managed container platform other than Wasmer Edge, build from `Dockerfile`; use `PORT` supplied by the platform or 8080, provide the same environment variables, and mount a persistent writable volume at `/data` (owned by the app user). Use one instance only for SQLite. Do not deploy with ephemeral storage or multiple independent databases.

## 3. GitHub

Create a **private** repository and push the contents of this folder. `.gitignore` excludes secrets, databases, backups and bytecode. GitHub Actions workflow `.github/workflows/ci.yml` installs dependencies, runs tests, and builds the Docker image on pushes and pull requests. It does not deploy automatically.

```bash
git init
git add .
git commit -m "Upgrade ULTIMAX delivery operations portal"
git branch -M main
git remote add origin YOUR_PRIVATE_REPOSITORY_URL
git push -u origin main
```

## 4. Workflow and access

Admin: Overview → Manage users → invite/approve three distinct active users → Create docket → assign each stage. Staff: My assigned tasks → open current stage → save and hand off. Stage 1 captures client and trip information; Stage 2 captures fleet and office details; Stage 3 reviews and signs. Submitted records enter Pending billing. Admin or docket creator updates billing; other assigned users can review but not change billing. Invoice reference is required for Invoiced/Paid. Dashboard and exports follow existing docket access rules. All currency labels use PGK (assumed for PNG operations; no conversion is performed). The attachment list records checklist selections only, not actual file uploads. The application does not take payments or generate accounting invoices.

Use the search and status controls to find dockets. Export CSV respects those filters and access rules, includes up to 10,000 records, and omits signature images. Use Print / Save PDF on a saved docket to print its details. The original print-style editor adapts to small screens; its wide trip table scrolls horizontally. The welcome dashboard contains all-time leaderboards; pending billing counts exclude unfinished workflows.

## 5. Existing data and backups

Back up existing databases before replacing the application. This upgrade preserves the recovered source's SQLite schema/migration logic and adds a workflow-stage index. Do not import demo data into production. Test with a copy of your actual database first, since the exact latest backend was unavailable. For a local database:

```bash
python backup.py instance/dockets.sqlite3 backups
```

For Docker, create a backup within the mounted data volume then copy it off the host:

```bash
docker compose exec docket python backup.py /data/dockets.sqlite3 /data/backups
docker compose cp docket:/data/backups ./backups
```

For Wasmer Edge, use `migrate_sqlite_to_postgres.py` to copy a SQLite backup
to the provisioned PostgreSQL database before accepting production writes.

Protect backup copies, restrict access, encrypt at rest, and test restoration offline. Never run `docker compose down -v` on the live service (it removes the volume). Restore only during controlled downtime, with the original file backed up. Check record counts, access and signatures after restore.

## 6. Tests and acceptance

```bash
python -m unittest -v test_app test_upgrade
```

Before go-live: run the test suite, confirm the Docker build and Wasmer deployment, verify admin/staff access boundaries and CSRF, verify email registration and password reset, test a three-user handoff and signatures, search/export and print a record, confirm billing updates, restart the service to confirm persistence, and perform a backup/restore drill. Do not expose public access before all acceptance checks pass. The CSP allows legacy inline scripts/styles; further hardening and formal security review are recommended. The existing application has no MFA or formal accounting integration. See `VALIDATION.md` for exact completed and outstanding checks and `ORIGINAL-README.md` for recovered original documentation.
