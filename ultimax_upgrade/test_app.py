import json
import os
import re
import ssl
import sqlite3
import tempfile
import unittest
from contextlib import closing
from unittest.mock import patch
from urllib.parse import urlparse

from database import DatabaseRow, connect_postgres


_test_storage = tempfile.TemporaryDirectory()
os.environ["SECRET_KEY"] = "test-only-secret"
os.environ["ADMIN_EMAIL"] = "admin@example.test"
os.environ["ADMIN_PASSWORD"] = "test-admin-password"
os.environ["DATABASE_PATH"] = os.path.join(
    _test_storage.name, "imported-app.sqlite3"
)

from app import create_app


class DocketAppTests(unittest.TestCase):
    def setUp(self):
        self.storage = tempfile.TemporaryDirectory()
        self.sent_emails = []
        self.app = create_app(
            {
                "TESTING": True,
                "SECRET_KEY": "test-secret",
                "ADMIN_EMAIL": "admin@example.test",
                "ADMIN_PASSWORD": "test-admin-password",
                "DATABASE_PATH": os.path.join(self.storage.name, "dockets.sqlite3"),
                "PUBLIC_BASE_URL": "https://dockets.example.test",
                "MAIL_SENDER": lambda recipient, subject, body: self.sent_emails.append(
                    (recipient, subject, body)
                ),
            }
        )
        self.client = self.app.test_client()

    def tearDown(self):
        self.storage.cleanup()

    def test_wasmer_sendmail_transport_uses_configured_sender(self):
        from app import mail_configured, send_email

        self.app.config.update(
            EMAIL_TRANSPORT="sendmail",
            MAIL_SENDER=None,
            SMTP_FROM_EMAIL="lawrenceambu@gmail.com",
            SMTP_FROM_NAME="ULTIMAX Dockets",
        )
        with self.app.app_context():
            with patch("app.shutil.which", return_value="/usr/bin/sendmail"):
                with patch("app.subprocess.run") as run:
                    run.return_value.returncode = 0
                    self.assertTrue(mail_configured())
                    send_email(
                        "recipient@example.test",
                        "Invitation",
                        "Set up your account.",
                    )

        args, kwargs = run.call_args
        self.assertEqual(
            args[0],
            [
                "/usr/bin/sendmail",
                "-f",
                "lawrenceambu@gmail.com",
                "-t",
            ],
        )
        message = kwargs["input"].decode("utf-8")
        self.assertIn("To: recipient@example.test", message)
        self.assertIn("Subject: Invitation", message)
        self.assertIn("Set up your account.", message)

    def test_postgres_row_supports_named_and_positional_access(self):
        row = DatabaseRow(("id", "email"), (7, "staff@example.test"))
        self.assertEqual(row["id"], 7)
        self.assertEqual(row[0], 7)
        self.assertEqual(row[1], "staff@example.test")
        self.assertEqual(dict(row)["email"], "staff@example.test")

    def test_postgres_backend_requires_managed_database_credentials(self):
        with self.assertRaisesRegex(RuntimeError, "PostgreSQL requires"):
            create_app(
                {
                    "TESTING": True,
                    "SECRET_KEY": "test-secret",
                    "ADMIN_EMAIL": "admin@example.test",
                    "ADMIN_PASSWORD": "test-admin-password",
                    "DATABASE_BACKEND": "postgres",
                    "DB_HOST": "",
                    "DB_PORT": "5432",
                    "DB_NAME": "",
                    "DB_USERNAME": "",
                    "DB_PASSWORD": "",
                }
            )

    def test_postgres_json_path_uses_text_extraction(self):
        from app import json_text_sql

        with self.app.app_context():
            self.app.config["DATABASE_BACKEND"] = "postgres"
            expression = json_text_sql(
                "d.docket_json", "clientDetails", "clientName"
            )
        self.assertEqual(
            expression,
            "d.docket_json::jsonb #>> '{clientDetails,clientName}'",
        )

    def test_postgres_connection_uses_qmark_parameters_and_tls(self):
        from pg8000 import dbapi

        config = {
            "DB_HOST": "db.example.test",
            "DB_PORT": "6543",
            "DB_NAME": "dockets",
            "DB_USERNAME": "app",
            "DB_PASSWORD": "test-password",
        }
        with patch("database.pg8000.dbapi.connect") as connect:
            database = connect_postgres(config)

        self.assertEqual(connect.call_args.kwargs["host"], "db.example.test")
        self.assertEqual(connect.call_args.kwargs["port"], 6543)
        self.assertEqual(
            connect.call_args.kwargs["ssl_context"].verify_mode, ssl.CERT_NONE
        )
        self.assertEqual(dbapi.paramstyle, "qmark")
        database.close()

    def csrf_token(self, page="/login", client=None):
        client = client or self.client
        response = client.get(page)
        match = re.search(rb'name="_csrf_token" value="([^"]+)"', response.data)
        self.assertIsNotNone(match)
        return match.group(1).decode("ascii")

    def sign_in(
        self, email="admin@example.test", password="test-admin-password", client=None
    ):
        client = client or self.client
        token = self.csrf_token(client=client)
        response = client.post(
            "/login",
            data={"_csrf_token": token, "email": email, "password": password},
        )
        self.assertEqual(response.status_code, 302)
        return self.csrf_token("/", client=client)

    def add_active_account(self, email, password, role="staff"):
        from app import connect_db
        from werkzeug.security import generate_password_hash

        with self.app.app_context():
            with closing(connect_db()) as db:
                with db:
                    cursor = db.execute(
                        """
                        INSERT INTO users
                            (email, name, password_hash, role, status,
                             email_verified, created_at)
                        VALUES (?, ?, ?, ?, 'active', 1, '2026-11-27T00:00:00+00:00')
                        """,
                        (
                            email,
                            "Test {}".format(role.title()),
                            generate_password_hash(password),
                            role,
                        ),
                    )
                    user_id = cursor.lastrowid
        return user_id

    def sample_docket(self):
        return {
            "tripDate": "26/11/2026",
            "clientDetails": {
                "clientName": "Example Client",
                "requestorName": "Test Requester",
                "bookingId": "B-123",
            },
            "billingTypes": ["per_trip"],
            "trips": [
                {
                    "date": "26/11/2026",
                    "pickupTime": "09:00",
                    "pickupLocation": "Origin",
                    "dropoffTime": "10:00",
                    "dropoffLocation": "Destination",
                    "pax": "3",
                    "notes": "Test trip",
                }
            ],
            "engagementTypes": ["contract_fixed"],
            "fleet": {
                "vehicleName": "Test Vehicle",
                "vehicleMake": "Toyota",
                "fleetId": "F1",
                "registration": "ABC123",
                "driver": "Driver One",
                "usher": "Usher One",
            },
            "totals": {"trips": "1", "pax": "3"},
            "signatures": {
                "driver": {"image": "", "date": ""},
                "client": {"image": "", "date": ""},
            },
            "attachments": [],
            "office": {"coordinator": "", "financeReceipt": "", "dataEntry": ""},
        }

    def test_existing_database_migrates_invitation_and_workflow_columns(self):
        database_path = os.path.join(self.storage.name, "legacy.sqlite3")
        with closing(sqlite3.connect(database_path)) as db:
            with db:
                db.execute(
                    """
                    CREATE TABLE users (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        email TEXT NOT NULL COLLATE NOCASE UNIQUE,
                        name TEXT NOT NULL,
                        password_hash TEXT NOT NULL,
                        session_version INTEGER NOT NULL DEFAULT 0,
                        role TEXT NOT NULL CHECK (role IN ('admin', 'staff')),
                        status TEXT NOT NULL CHECK (
                            status IN (
                                'pending_verification', 'pending_approval',
                                'active', 'disabled'
                            )
                        ),
                        email_verified INTEGER NOT NULL DEFAULT 0,
                        created_at TEXT NOT NULL
                    )
                    """
                )
                db.execute(
                    """
                    INSERT INTO users
                        (email, name, password_hash, role, status,
                         email_verified, created_at)
                    VALUES ('legacy-admin@example.test', 'Legacy Admin',
                            'unused-hash', 'admin', 'active', 1, '2026-11-27')
                    """
                )
                db.execute(
                    """
                    CREATE TABLE dockets (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        docket_number TEXT NOT NULL UNIQUE,
                        created_at TEXT NOT NULL,
                        docket_json TEXT NOT NULL,
                        billing_status TEXT NOT NULL DEFAULT 'Pending',
                        invoice_ref TEXT NOT NULL DEFAULT '',
                        billable_amount TEXT,
                        created_by INTEGER,
                        billing_updated_by INTEGER,
                        billing_updated_at TEXT
                    )
                    """
                )
                db.execute(
                    """
                    INSERT INTO dockets
                        (docket_number, created_at, docket_json, created_by)
                    VALUES ('OLD-DOCKET-1', '2026-11-27', '{}', 1)
                    """
                )
        create_app(
            {
                "TESTING": True,
                "SECRET_KEY": "migration-test-secret",
                "ADMIN_EMAIL": "admin@example.test",
                "ADMIN_PASSWORD": "test-admin-password",
                "DATABASE_PATH": database_path,
            }
        )
        with closing(sqlite3.connect(database_path)) as db:
            user_columns = {
                row[1] for row in db.execute("PRAGMA table_info(users)").fetchall()
            }
            docket_columns = {
                row[1] for row in db.execute("PRAGMA table_info(dockets)").fetchall()
            }
            user = db.execute(
                "SELECT must_set_password FROM users WHERE email = ?",
                ("legacy-admin@example.test",),
            ).fetchone()
            docket = db.execute(
                "SELECT workflow_stage FROM dockets WHERE docket_number = ?",
                ("OLD-DOCKET-1",),
            ).fetchone()
        self.assertIn("must_set_password", user_columns)
        self.assertEqual(user[0], 0)
        self.assertIn("workflow_stage", docket_columns)
        self.assertEqual(docket[0], 4)

    def test_staff_login_is_required_and_admin_welcome_is_available(self):
        response = self.client.get("/")
        self.assertEqual(response.status_code, 302)
        self.assertEqual(response.headers["Location"], "/login")

        self.sign_in()
        response = self.client.get("/")
        self.assertEqual(response.status_code, 200)
        self.assertIn(b"Manage users", response.data)
        self.assertIn(b"Billing register", response.data)

    def test_docket_is_saved_and_billing_register_links_full_docket(self):
        token = self.sign_in()
        response = self.client.post(
            "/api/dockets",
            json=self.sample_docket(),
            headers={"X-CSRF-Token": token},
        )
        self.assertEqual(response.status_code, 201)
        self.assertEqual(self.sent_emails[0][0], "admin@example.test")
        self.assertEqual(self.sent_emails[0][1], "Delivery docket saved")
        self.assertNotIn("Example Client", self.sent_emails[0][2])
        docket_number = response.get_json()["docketNumber"]
        self.assertRegex(docket_number, r"^UTX-TS-\d{4}-\d{4}$")

        response = self.client.post(
            "/billing/1",
            data={
                "_csrf_token": token,
                "billable_amount": "125.50",
                "invoice_ref": "INV-001",
                "billing_status": "Invoiced",
            },
        )
        self.assertEqual(response.status_code, 302)
        self.assertEqual(self.sent_emails[1][1], "Billing status updated")
        self.assertNotIn("Example Client", self.sent_emails[1][2])
        page = self.client.get("/billing")
        self.assertIn(b"INV-001", page.data)
        self.assertIn(b"125.50", page.data)
        self.assertIn(b"Example Client", page.data)
        detail = self.client.get("/dockets/1")
        self.assertIn(b"Destination", detail.data)
        self.assertIn(b"Test trip", detail.data)
        self.assertIn(b"Test Vehicle", detail.data)
        self.assertIn(b"Toyota", detail.data)

    def test_dashboard_leaderboards_count_each_docket_once(self):
        token = self.sign_in()
        payload = self.sample_docket()
        payload["trips"].append(
            {
                "date": "26/11/2026",
                "pickupTime": "10:00",
                "pickupLocation": "Second Origin",
                "dropoffTime": "11:00",
                "dropoffLocation": "Second Destination",
                "pax": "2",
                "notes": "Second trip on the same docket",
            }
        )
        response = self.client.post(
            "/api/dockets",
            json=payload,
            headers={"X-CSRF-Token": token},
        )
        self.assertEqual(response.status_code, 201)

        dashboard = self.client.get("/")
        self.assertEqual(dashboard.status_code, 200)
        for label in (
            "Driver One",
            "Usher One",
            "Test Vehicle",
            "Toyota",
            "Test Requester",
        ):
            self.assertIn(label.encode("ascii"), dashboard.data)
        self.assertIn(b"<b>1</b><small>docket</small>", dashboard.data)
        self.assertNotIn(b"<b>2</b><small>dockets</small>", dashboard.data)

    def test_dashboard_vehicle_leaderboard_uses_legacy_fleet_identity(self):
        from app import build_dashboard_leaderboards

        boards = build_dashboard_leaderboards(
            [
                {
                    "driver": "",
                    "usher": "",
                    "requester": "",
                    "vehicle_name": None,
                    "vehicle_make": None,
                    "fleet_id": "OLD-FLEET-1",
                    "registration": "OLD-123",
                }
            ]
        )
        vehicles = next(
            board["entries"] for board in boards if board["title"] == "Vehicles"
        )
        self.assertEqual(vehicles[0]["label"], "Fleet ID OLD-FLEET-1")
        self.assertEqual(vehicles[0]["detail"], "Make not recorded · Reg OLD-123")
        self.assertEqual(vehicles[0]["count"], 1)

    def test_compact_am_pm_trip_times_are_normalized_before_saving(self):
        token = self.sign_in()
        payload = self.sample_docket()
        payload["trips"][0]["pickupTime"] = "2560am"
        invalid_response = self.client.post(
            "/api/dockets",
            json=payload,
            headers={"X-CSRF-Token": token},
        )
        self.assertEqual(invalid_response.status_code, 400)

        payload["trips"][0]["pickupTime"] = "0830am"
        payload["trips"][0]["dropoffTime"] = "0855am"
        response = self.client.post(
            "/api/dockets",
            json=payload,
            headers={"X-CSRF-Token": token},
        )
        self.assertEqual(response.status_code, 201)

        from app import connect_db

        with self.app.app_context():
            with closing(connect_db()) as db:
                docket = db.execute(
                    "SELECT docket_json FROM dockets WHERE id = 1"
                ).fetchone()
        saved_payload = json.loads(docket["docket_json"])
        self.assertEqual(saved_payload["trips"][0]["pickupTime"], "08:30")
        self.assertEqual(saved_payload["trips"][0]["dropoffTime"], "08:55")

    def test_registration_requires_email_verification_and_admin_approval(self):
        token = self.csrf_token("/register")
        response = self.client.post(
            "/register",
            data={
                "_csrf_token": token,
                "name": "Staff User",
                "email": "staff@example.test",
                "password": "staff-user-password",
                "password_confirmation": "staff-user-password",
            },
        )
        self.assertEqual(response.status_code, 302)
        self.assertEqual(len(self.sent_emails), 1)
        self.assertEqual(self.sent_emails[0][0], "staff@example.test")
        verify_path = urlparse(
            re.search(r"https://dockets\.example\.test(\S+)", self.sent_emails[0][2]).group(1)
        ).path

        self.assertEqual(self.client.get(verify_path).status_code, 200)
        token = self.csrf_token(verify_path)
        response = self.client.post(
            verify_path,
            data={"_csrf_token": token, "token": verify_path.rsplit("/", 1)[-1]},
        )
        self.assertEqual(response.status_code, 200)
        self.assertIn(b"An administrator must approve", response.data)
        self.assertEqual(self.sent_emails[1][0], "admin@example.test")
        self.assertIn("staff@example.test", self.sent_emails[1][2])

        token = self.sign_in()
        with self.app.app_context():
            from app import connect_db
            from contextlib import closing

            with closing(connect_db()) as db:
                staff = db.execute(
                    "SELECT id, role, status FROM users WHERE email = ?",
                    ("staff@example.test",),
                ).fetchone()
        self.assertEqual(staff["status"], "pending_approval")
        self.assertEqual(staff["role"], "staff")

        response = self.client.post(
            "/admin/users/{}".format(staff["id"]),
            data={"_csrf_token": token, "action": "approve"},
        )
        self.assertEqual(response.status_code, 302)
        self.assertEqual(self.sent_emails[2][0], "staff@example.test")
        self.assertIn("approved as Staff", self.sent_emails[2][2])

        staff_client = self.app.test_client()
        token = re.search(
            rb'name="_csrf_token" value="([^"]+)"', staff_client.get("/login").data
        ).group(1).decode("ascii")
        response = staff_client.post(
            "/login",
            data={
                "_csrf_token": token,
                "email": "staff@example.test",
                "password": "staff-user-password",
            },
        )
        self.assertEqual(response.status_code, 302)
        self.assertEqual(staff_client.get("/admin/users").status_code, 403)
        self.assertEqual(staff_client.get("/billing").status_code, 200)

    def test_admin_can_invite_users_with_selected_privileges(self):
        from app import connect_db

        admin_token = self.sign_in()
        manage_page = self.client.get("/admin/users")
        self.assertEqual(manage_page.status_code, 200)
        self.assertIn(b"Invite user", manage_page.data)
        self.assertIn(b"Privilege", manage_page.data)
        invitations = (
            ("invited-staff@example.test", "Invited Staff", "staff"),
            ("invited-admin@example.test", "Invited Admin", "admin"),
        )
        for index, (email, name, role) in enumerate(invitations, start=1):
            response = self.client.post(
                "/admin/users",
                data={
                    "_csrf_token": admin_token,
                    "name": name,
                    "email": email,
                    "role": role,
                },
            )
            self.assertEqual(response.status_code, 302)
            with self.app.app_context():
                with closing(connect_db()) as db:
                    user = db.execute(
                        """
                        SELECT id, role, status, email_verified, must_set_password
                        FROM users WHERE email = ?
                        """,
                        (email,),
                    ).fetchone()
            self.assertEqual(user["role"], role)
            self.assertEqual(user["status"], "pending_approval")
            self.assertEqual(user["email_verified"], 0)
            self.assertEqual(user["must_set_password"], 1)

            if index == 1:
                response = self.client.post(
                    "/admin/users/{}".format(user["id"]),
                    data={"_csrf_token": admin_token, "action": "invite"},
                )
                self.assertEqual(response.status_code, 302)
            invitation_email = self.sent_emails[-1]
            self.assertEqual(invitation_email[0], email)
            self.assertEqual(invitation_email[1], "Set up your ULTIMAX account")
            self.assertIn("as {}".format(role.title()), invitation_email[2])

            reset_path = urlparse(
                re.search(
                    r"https://dockets\.example\.test(\S+)",
                    invitation_email[2],
                ).group(1)
            ).path
            reset_token = reset_path.rsplit("/", 1)[-1]
            invitee_client = self.app.test_client()
            csrf = self.csrf_token(reset_path, client=invitee_client)
            password = "invited-user-password-{}".format(index)
            response = invitee_client.post(
                reset_path,
                data={
                    "_csrf_token": csrf,
                    "token": reset_token,
                    "password": password,
                    "password_confirmation": password,
                },
            )
            self.assertEqual(response.status_code, 302)
            with self.app.app_context():
                with closing(connect_db()) as db:
                    activated_user = db.execute(
                        """
                        SELECT status, email_verified, must_set_password
                        FROM users WHERE email = ?
                        """,
                        (email,),
                    ).fetchone()
            self.assertEqual(activated_user["status"], "active")
            self.assertEqual(activated_user["email_verified"], 1)
            self.assertEqual(activated_user["must_set_password"], 0)
            self.sign_in(email=email, password=password, client=invitee_client)
            self.assertEqual(invitee_client.get("/").status_code, 200)
            self.assertEqual(
                invitee_client.get("/admin/users").status_code,
                200 if role == "admin" else 403,
            )

    def test_password_reset_is_one_time_and_logs_out_existing_sessions(self):
        token = self.sign_in()
        token = self.csrf_token("/forgot-password")
        response = self.client.post(
            "/forgot-password",
            data={"_csrf_token": token, "email": "admin@example.test"},
        )
        self.assertEqual(response.status_code, 302)
        self.assertEqual(len(self.sent_emails), 1)
        reset_path = urlparse(
            re.search(r"https://dockets\.example\.test(\S+)", self.sent_emails[0][2]).group(1)
        ).path
        reset_token = reset_path.rsplit("/", 1)[-1]
        token = self.csrf_token(reset_path)
        response = self.client.post(
            reset_path,
            data={
                "_csrf_token": token,
                "token": reset_token,
                "password": "new-admin-password",
                "password_confirmation": "new-admin-password",
            },
        )
        self.assertEqual(response.status_code, 302)
        self.assertEqual(self.client.get("/billing").status_code, 302)

        token = self.csrf_token()
        response = self.client.post(
            "/login",
            data={
                "_csrf_token": token,
                "email": "admin@example.test",
                "password": "new-admin-password",
            },
        )
        self.assertEqual(response.status_code, 302)

        response = self.client.post(
            reset_path,
            data={
                "_csrf_token": self.csrf_token(),
                "token": reset_token,
                "password": "another-new-password",
                "password_confirmation": "another-new-password",
            },
        )
        self.assertEqual(response.status_code, 400)

    def test_csrf_and_invalid_payload_are_rejected(self):
        token = self.sign_in()
        response = self.client.post(
            "/api/dockets",
            json=self.sample_docket(),
            headers={"X-CSRF-Token": "invalid"},
        )
        self.assertEqual(response.status_code, 400)

        response = self.client.post(
            "/api/dockets",
            json={"clientDetails": {}, "trips": "not-a-list"},
            headers={"X-CSRF-Token": token},
        )
        self.assertEqual(response.status_code, 400)

        payload = self.sample_docket()
        payload["clientDetails"]["clientName"] = " "
        response = self.client.post(
            "/api/dockets",
            json=payload,
            headers={"X-CSRF-Token": token},
        )
        self.assertEqual(response.status_code, 400)

        payload = self.sample_docket()
        payload["signatures"]["driver"]["image"] = "data:image/png;base64,invalid"
        response = self.client.post(
            "/api/dockets",
            json=payload,
            headers={"X-CSRF-Token": token},
        )
        self.assertEqual(response.status_code, 400)

        payload = self.sample_docket()
        payload["billingTypes"] = [{"unexpected": "object"}]
        response = self.client.post(
            "/api/dockets",
            json=payload,
            headers={"X-CSRF-Token": token},
        )
        self.assertEqual(response.status_code, 400)

    def test_sequential_workflow_preserves_stages_and_shares_full_docket(self):
        admin_token = self.sign_in()
        stage_users = (
            ("stage1@example.test", "stage-one-password"),
            ("stage2@example.test", "stage-two-password"),
            ("stage3@example.test", "stage-three-password"),
        )
        stage_ids = [
            self.add_active_account(email, password)
            for email, password in stage_users
        ]
        unassigned_id = self.add_active_account(
            "unassigned@example.test", "unassigned-password"
        )
        self.assertEqual(len(set(stage_ids + [unassigned_id])), 4)

        self.assertEqual(self.client.get("/workflows/new").status_code, 200)
        duplicate_assignment = self.client.post(
            "/workflows",
            data={
                "_csrf_token": admin_token,
                "stage1_assignee": str(stage_ids[0]),
                "stage2_assignee": str(stage_ids[0]),
                "stage3_assignee": str(stage_ids[2]),
            },
        )
        self.assertEqual(duplicate_assignment.status_code, 302)
        with self.app.app_context():
            from app import connect_db

            with closing(connect_db()) as db:
                self.assertEqual(
                    db.execute("SELECT COUNT(*) FROM dockets").fetchone()[0], 0
                )
        response = self.client.post(
            "/workflows",
            data={
                "_csrf_token": admin_token,
                "stage1_assignee": str(stage_ids[0]),
                "stage2_assignee": str(stage_ids[1]),
                "stage3_assignee": str(stage_ids[2]),
            },
        )
        self.assertEqual(response.status_code, 302)
        self.assertEqual(self.sent_emails[-1][0], stage_users[0][0])
        with self.app.app_context():
            with closing(connect_db()) as db:
                docket = db.execute(
                    """
                    SELECT id, docket_number, workflow_stage
                    FROM dockets ORDER BY id DESC LIMIT 1
                    """
                ).fetchone()
        docket_id = docket["id"]
        docket_number = docket["docket_number"]
        self.assertEqual(docket["workflow_stage"], 1)

        stage_clients = []
        stage_tokens = []
        for email, password in stage_users:
            client = self.app.test_client()
            token = self.sign_in(email=email, password=password, client=client)
            stage_clients.append(client)
            stage_tokens.append(token)

        stage1_client, stage2_client, stage3_client = stage_clients
        stage1_token, stage2_token, stage3_token = stage_tokens
        self.assertIn(
            docket_number.encode("ascii"), stage2_client.get("/billing").data
        )
        self.assertEqual(
            stage2_client.get(
                "/dockets/{}/workflow".format(docket_id)
            ).status_code,
            404,
        )

        unassigned_client = self.app.test_client()
        unassigned_token = self.sign_in(
            email="unassigned@example.test",
            password="unassigned-password",
            client=unassigned_client,
        )
        self.assertNotIn(
            docket_number.encode("ascii"), unassigned_client.get("/billing").data
        )
        self.assertEqual(
            unassigned_client.get("/dockets/{}".format(docket_id)).status_code, 404
        )
        self.assertEqual(
            unassigned_client.post(
                "/api/dockets",
                json=self.sample_docket(),
                headers={"X-CSRF-Token": unassigned_token},
            ).status_code,
            403,
        )

        workflow_url = "/api/dockets/{}/workflow".format(docket_id)
        stage1_payload = self.sample_docket()
        stage1_payload["clientDetails"]["clientName"] = "Original Client Record"
        stage1_payload["fleet"]["driver"] = "Must Not Be Written In Stage 1"
        response = stage1_client.post(
            workflow_url,
            json=stage1_payload,
            headers={"X-CSRF-Token": stage1_token},
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(self.sent_emails[-1][0], stage_users[1][0])
        self.assertEqual(
            stage1_client.get(
                "/dockets/{}/workflow".format(docket_id)
            ).status_code,
            404,
        )
        self.assertEqual(
            stage2_client.get(
                "/dockets/{}/workflow".format(docket_id)
            ).status_code,
            200,
        )

        stage2_payload = self.sample_docket()
        stage2_payload["clientDetails"]["clientName"] = "Attempted Change"
        stage2_payload["fleet"].update(
            {
                "vehicleName": "Stage Two Vehicle",
                "vehicleMake": "Isuzu",
                "driver": "Stage Two Driver",
            }
        )
        stage2_payload["office"]["coordinator"] = "Stage Two Coordinator"
        response = stage2_client.post(
            workflow_url,
            json=stage2_payload,
            headers={"X-CSRF-Token": stage2_token},
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(self.sent_emails[-1][0], stage_users[2][0])
        self.assertEqual(
            stage3_client.get(
                "/dockets/{}/workflow".format(docket_id)
            ).status_code,
            200,
        )

        stage3_payload = self.sample_docket()
        stage3_payload["clientDetails"]["clientName"] = "Attempted Final Change"
        stage3_payload["fleet"]["driver"] = "Attempted Final Driver Change"
        response = stage3_client.post(
            workflow_url,
            json=stage3_payload,
            headers={"X-CSRF-Token": stage3_token},
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(self.sent_emails[-1][0], "admin@example.test")
        self.assertEqual(self.sent_emails[-1][1], "Docket submitted to Billing")

        with self.app.app_context():
            with closing(connect_db()) as db:
                saved = db.execute(
                    """
                    SELECT docket_json, workflow_stage, billing_status,
                           stage1_completed_by, stage2_completed_by,
                           stage3_completed_by
                    FROM dockets WHERE id = ?
                    """,
                    (docket_id,),
                ).fetchone()
        saved_payload = json.loads(saved["docket_json"])
        self.assertEqual(saved["workflow_stage"], 4)
        self.assertEqual(saved["billing_status"], "Pending")
        self.assertEqual(
            saved_payload["clientDetails"]["clientName"], "Original Client Record"
        )
        self.assertEqual(saved_payload["fleet"]["driver"], "Stage Two Driver")
        self.assertEqual(saved_payload["fleet"]["vehicleName"], "Stage Two Vehicle")
        self.assertEqual(
            saved_payload["office"]["coordinator"], "Stage Two Coordinator"
        )
        self.assertEqual(
            (
                saved["stage1_completed_by"],
                saved["stage2_completed_by"],
                saved["stage3_completed_by"],
            ),
            tuple(stage_ids),
        )

        final_detail = stage3_client.get("/dockets/{}".format(docket_id))
        self.assertEqual(final_detail.status_code, 200)
        for text in (
            "Original Client Record",
            "Stage Two Driver",
            "Stage Two Vehicle",
        ):
            self.assertIn(text.encode("ascii"), final_detail.data)
        self.assertIn(docket_number.encode("ascii"), stage1_client.get("/billing").data)
        self.assertIn(docket_number.encode("ascii"), stage3_client.get("/billing").data)
        self.assertEqual(
            stage3_client.post(
                "/billing/{}".format(docket_id),
                data={
                    "_csrf_token": stage3_token,
                    "billable_amount": "10.00",
                    "invoice_ref": "",
                    "billing_status": "Ready",
                },
            ).status_code,
            404,
        )

    def test_admin_notifies_user_when_role_changes(self):
        staff_id = self.add_active_account(
            "role-change@example.test", "staff-account-password"
        )
        token = self.sign_in()
        response = self.client.post(
            "/admin/users/{}".format(staff_id),
            data={
                "_csrf_token": token,
                "action": "role",
                "role": "admin",
            },
        )
        self.assertEqual(response.status_code, 302)
        self.assertEqual(self.sent_emails[0][0], "role-change@example.test")
        self.assertIn("changed your role from Staff to Admin", self.sent_emails[0][2])

        for action, expected_subject, expected_body in (
            ("disable", "Your ULTIMAX account is disabled", "disabled your account"),
            ("enable", "Your ULTIMAX account is re-enabled", "re-enabled your Admin account"),
        ):
            response = self.client.post(
                "/admin/users/{}".format(staff_id),
                data={"_csrf_token": token, "action": action},
            )
            self.assertEqual(response.status_code, 302)
            email = self.sent_emails[-1]
            self.assertEqual(email[0], "role-change@example.test")
            self.assertEqual(email[1], expected_subject)
            self.assertIn(expected_body, email[2])

    def test_docket_save_succeeds_when_notification_email_fails(self):
        def failing_sender(*args):
            raise RuntimeError(
                "SMTP unavailable for {} message fields".format(len(args))
            )

        self.app.config["MAIL_SENDER"] = failing_sender
        token = self.sign_in()
        response = self.client.post(
            "/api/dockets",
            json=self.sample_docket(),
            headers={"X-CSRF-Token": token},
        )
        self.assertEqual(response.status_code, 201)
        docket_number = response.get_json()["docketNumber"]
        self.assertIn(docket_number.encode("ascii"), self.client.get("/billing").data)

    def test_existing_database_migration_preserves_legacy_dockets(self):
        with tempfile.TemporaryDirectory() as storage:
            database_path = os.path.join(storage, "legacy.sqlite3")
            with closing(sqlite3.connect(database_path)) as db:
                db.execute(
                    """
                    CREATE TABLE dockets (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        docket_number TEXT NOT NULL UNIQUE,
                        created_at TEXT NOT NULL,
                        docket_json TEXT NOT NULL,
                        billing_status TEXT NOT NULL DEFAULT 'Pending',
                        invoice_ref TEXT NOT NULL DEFAULT '',
                        billable_amount TEXT
                    )
                    """
                )
                db.execute(
                    """
                    INSERT INTO dockets
                        (docket_number, created_at, docket_json, billing_status)
                    VALUES ('UTX-TS-2611-0001', '2026-11-27T00:00:00+00:00', '{}', 'Pending')
                    """
                )
                db.commit()

            migrated_app = create_app(
                {
                    "TESTING": True,
                    "SECRET_KEY": "migration-test-secret",
                    "ADMIN_EMAIL": "admin@example.test",
                    "ADMIN_PASSWORD": "test-admin-password",
                    "DATABASE_PATH": database_path,
                    "MAIL_SENDER": lambda *args: args,
                }
            )
            with migrated_app.app_context():
                from app import connect_db

                with closing(connect_db()) as db:
                    docket = db.execute(
                        """
                        SELECT docket_number, created_by, billing_updated_by,
                               billing_updated_at
                        FROM dockets WHERE id = 1
                        """
                    ).fetchone()
            self.assertEqual(docket["docket_number"], "UTX-TS-2611-0001")
            self.assertIsNone(docket["created_by"])
            self.assertIsNone(docket["billing_updated_by"])
            self.assertIsNone(docket["billing_updated_at"])


if __name__ == "__main__":
    unittest.main()
