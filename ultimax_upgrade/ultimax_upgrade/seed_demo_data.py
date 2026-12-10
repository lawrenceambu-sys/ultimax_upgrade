import json
import os
import secrets
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path


ROOT = Path(__file__).resolve().parent
DEMO_DATABASE = ROOT / "instance" / "demo_dockets.sqlite3"


def main():
    configured_database = os.environ.get("DATABASE_PATH")
    if configured_database and Path(configured_database).resolve() == DEMO_DATABASE.resolve():
        raise SystemExit("Refusing to seed the configured application database.")
    if DEMO_DATABASE.exists():
        raise SystemExit(
            "The separate demo database already exists; refusing to overwrite it."
        )

    DEMO_DATABASE.parent.mkdir(parents=True, exist_ok=True)
    admin_password = secrets.token_urlsafe(24)
    staff_password = secrets.token_urlsafe(24)
    os.environ.update(
        {
            "DATABASE_PATH": str(DEMO_DATABASE),
            "SECRET_KEY": secrets.token_urlsafe(48),
            "ADMIN_EMAIL": "demo-admin@example.invalid",
            "ADMIN_PASSWORD": admin_password,
            "ADMIN_NAME": "DEMO Administrator",
            "PUBLIC_BASE_URL": "http://localhost:8080",
            "COOKIE_SECURE": "false",
            "SMTP_HOST": "",
            "SMTP_USERNAME": "",
            "SMTP_PASSWORD": "",
            "SMTP_FROM_EMAIL": "",
        }
    )

    from app import app, connect_db
    from werkzeug.security import generate_password_hash

    if Path(app.config["DATABASE_PATH"]).resolve() != DEMO_DATABASE.resolve():
        raise SystemExit("Refusing to seed a database other than the separate demo database.")

    now = datetime.now(timezone.utc)
    created_at = now.isoformat(timespec="seconds")
    with app.app_context():
        with closing(connect_db()) as db:
            with db:
                staff_cursor = db.execute(
                    """
                    INSERT INTO users
                        (email, name, password_hash, role, status,
                         email_verified, created_at)
                    VALUES (?, ?, ?, 'staff', 'active', 1, ?)
                    """,
                    (
                        "demo-staff@example.invalid",
                        "DEMO Transport Staff",
                        generate_password_hash(staff_password),
                        created_at,
                    ),
                )
                staff_id = staff_cursor.lastrowid
                admin_id = db.execute(
                    "SELECT id FROM users WHERE email = ?",
                    ("demo-admin@example.invalid",),
                ).fetchone()["id"]

                examples = (
                    (
                        "DEMO - Harbour Conference Centre",
                        "DEMO-BOOKING-001",
                        "Airport Terminal",
                        "Harbour Conference Centre",
                        12,
                        "Pending",
                        None,
                        "",
                    ),
                    (
                        "DEMO - Northside Community Event",
                        "DEMO-BOOKING-002",
                        "Central Station",
                        "Northside Community Hall",
                        8,
                        "Ready",
                        "240.00",
                        "",
                    ),
                    (
                        "DEMO - West Ridge Training",
                        "DEMO-BOOKING-003",
                        "ULTIMAX Depot",
                        "West Ridge Training Centre",
                        16,
                        "Invoiced",
                        "360.00",
                        "DEMO-INVOICE-003",
                    ),
                )
                for index, example in enumerate(examples, start=1):
                    client, booking_id, pickup, dropoff, pax, status, amount, invoice = example
                    date_text = now.strftime("%d/%m/%Y")
                    payload = {
                        "tripDate": date_text,
                        "clientDetails": {
                            "clientName": client,
                            "department": "DEMO - Operations",
                            "costCode": "DEMO-COST-{}".format(index),
                            "requestorName": "DEMO - Sample Requestor",
                            "bookingId": booking_id,
                        },
                        "engagementTypes": ["contract_fixed"],
                        "billingTypes": ["per_trip"],
                        "fleet": {
                            "vehicleName": "DEMO - Unit {:02d}".format(index),
                            "vehicleMake": ("Toyota", "Isuzu", "Hyundai")[index - 1],
                            "fleetId": "DEMO-FLEET-{:02d}".format(index),
                            "registration": "DEMO-{:03d}".format(index),
                            "driver": "DEMO - Sample Driver",
                            "usher": "DEMO - Sample Usher",
                        },
                        "trips": [
                            {
                                "date": date_text,
                                "pickupTime": "09:00",
                                "pickupLocation": pickup,
                                "dropoffTime": "10:00",
                                "dropoffLocation": dropoff,
                                "pax": str(pax),
                                "notes": "DEMO DATA - fictional example only",
                            }
                        ],
                        "totals": {"trips": "1", "pax": str(pax)},
                        "signatures": {
                            "driver": {"image": "", "date": ""},
                            "client": {"image": "", "date": ""},
                        },
                        "attachments": ["job_request_form"],
                        "office": {
                            "coordinator": "DEMO - Sample Coordinator",
                            "financeReceipt": "",
                            "dataEntry": "DEMO - Sample Data Entry",
                        },
                    }
                    cursor = db.execute(
                        """
                        INSERT INTO dockets
                            (docket_number, created_at, docket_json, billing_status,
                             invoice_ref, billable_amount, created_by,
                             billing_updated_by, billing_updated_at)
                        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            "DEMO-{}-{:03d}".format(now.strftime("%y%m"), index),
                            created_at,
                            json.dumps(payload, ensure_ascii=False),
                            status,
                            invoice,
                            amount,
                            staff_id,
                            admin_id if status != "Pending" else None,
                            created_at if status != "Pending" else None,
                        ),
                    )
                    if cursor.rowcount != 1:
                        raise RuntimeError("Unable to create an isolated demo docket.")

    print("Created a separate demo database: {}".format(DEMO_DATABASE))
    print("All demo docket/client values are fictional and marked DEMO.")
    print("Use these commands in the same local PowerShell window to run it:")
    print('$env:DATABASE_PATH = "{}"'.format(DEMO_DATABASE))
    print('$env:SECRET_KEY = "{}"'.format(app.config["SECRET_KEY"]))
    print('$env:ADMIN_EMAIL = "demo-admin@example.invalid"')
    print('$env:ADMIN_PASSWORD = "{}"'.format(admin_password))
    print('$env:COOKIE_SECURE = "false"')
    print("python serve.py")
    print("DEMO staff login: demo-staff@example.invalid")
    print("DEMO staff password: {}".format(staff_password))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
