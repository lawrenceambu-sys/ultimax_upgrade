import base64
import csv
import io
import binascii
import hashlib
import hmac
import json
import os
import re
import secrets
import sqlite3
import shutil
import smtplib
import ssl
import subprocess
from contextlib import closing
from datetime import datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation
from email.message import EmailMessage
from functools import wraps
from pathlib import Path

from flask import (
    Flask,
    Response,
    abort,
    current_app,
    flash,
    g,
    jsonify,
    redirect,
    render_template,
    render_template_string,
    request,
    session,
    url_for,
)
from pg8000.dbapi import IntegrityError as PostgresIntegrityError

from database import connect_postgres


ROOT = Path(__file__).resolve().parent
EMAIL_PATTERN = re.compile(r"^[^@\s]{1,64}@[^@\s.]+(?:\.[^@\s.]+)+$")


def normalize_email(value):
    return value.strip().casefold()


def valid_email(value):
    return len(value) <= 254 and EMAIL_PATTERN.fullmatch(value) is not None


def token_digest(token):
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def json_text_sql(column, *path):
    if current_app.config["DATABASE_BACKEND"] == "postgres":
        return "{}::jsonb #>> '{}'".format(column, "{" + ",".join(path) + "}")
    return "json_extract({}, '$.{}')".format(column, ".".join(path))


def mail_configured():
    if current_app.config.get("MAIL_SENDER"):
        return True
    if current_app.config["EMAIL_TRANSPORT"] == "sendmail":
        return bool(
            shutil.which("sendmail") and current_app.config["SMTP_FROM_EMAIL"]
        )
    return bool(
        current_app.config["SMTP_HOST"]
        and current_app.config["SMTP_FROM_EMAIL"]
        and current_app.config["PUBLIC_BASE_URL"]
        and (not current_app.config["SMTP_USERNAME"] or current_app.config["SMTP_PASSWORD"])
    )


def send_email(recipient, subject, body):
    test_sender = current_app.config.get("MAIL_SENDER")
    if test_sender:
        test_sender(recipient, subject, body)
        return
    if current_app.config["EMAIL_TRANSPORT"] == "sendmail":
        sendmail = shutil.which("sendmail")
        if not sendmail:
            raise RuntimeError("The configured sendmail transport is unavailable.")

        message = EmailMessage()
        message["Subject"] = subject
        message["From"] = "{} <{}>".format(
            current_app.config["SMTP_FROM_NAME"],
            current_app.config["SMTP_FROM_EMAIL"],
        )
        message["To"] = recipient
        message.set_content(body)
        try:
            result = subprocess.run(
                [sendmail, "-f", current_app.config["SMTP_FROM_EMAIL"], "-t"],
                input=message.as_bytes(),
                stdout=subprocess.DEVNULL,
                stderr=subprocess.PIPE,
                timeout=15,
                check=False,
            )
        except subprocess.TimeoutExpired as error:
            raise RuntimeError("The sendmail transport timed out.") from error
        if result.returncode:
            raise RuntimeError(
                "The sendmail transport exited with status {}.".format(
                    result.returncode
                )
            )
        return
    if not mail_configured():
        raise RuntimeError(
            "Configure SMTP_HOST, SMTP_FROM_EMAIL, and PUBLIC_BASE_URL for email delivery."
        )

    message = EmailMessage()
    message["Subject"] = subject
    message["From"] = "{} <{}>".format(
        current_app.config["SMTP_FROM_NAME"], current_app.config["SMTP_FROM_EMAIL"]
    )
    message["To"] = recipient
    message.set_content(body)

    smtp_class = smtplib.SMTP_SSL if current_app.config["SMTP_USE_SSL"] else smtplib.SMTP
    with smtp_class(
        current_app.config["SMTP_HOST"],
        current_app.config["SMTP_PORT"],
        timeout=15,
    ) as server:
        if current_app.config["SMTP_USE_TLS"] and not current_app.config["SMTP_USE_SSL"]:
            server.starttls(context=ssl.create_default_context())
        if current_app.config["SMTP_USERNAME"]:
            server.login(
                current_app.config["SMTP_USERNAME"],
                current_app.config["SMTP_PASSWORD"],
            )
        server.send_message(message)


def send_notification_email(recipient, subject, body, event):
    if not mail_configured():
        current_app.logger.warning(
            "Skipped %s email notification because the configured email transport "
            "is unavailable.",
            event,
        )
        return
    try:
        send_email(recipient, subject, body)
    except (OSError, RuntimeError, ValueError, smtplib.SMTPException):
        current_app.logger.exception("Unable to send %s email notification.", event)


def send_admin_notification(subject, body, event):
    with closing(connect_db()) as db:
        admins = db.execute(
            """
            SELECT email FROM users
            WHERE role = 'admin' AND status = 'active'
            ORDER BY id
            """
        ).fetchall()
        admin_emails = [admin["email"] for admin in admins]
    if not admin_emails:
        current_app.logger.error(
            "Skipped %s email notification because no active admin accounts exist.",
            event,
        )
        return
    for email in admin_emails:
        send_notification_email(email, subject, body, event)


def valid_docket_date(value):
    if not isinstance(value, str) or not value:
        return False
    try:
        datetime.strptime(value, "%d/%m/%Y")
    except ValueError:
        return False
    return True


def normalize_docket_time(value):
    if not isinstance(value, str):
        return None
    value = value.strip()
    if re.fullmatch(r"(?:[01]\d|2[0-3]):[0-5]\d", value):
        return value
    match = re.fullmatch(r"(\d{1,2}):?([0-5]\d)\s*(am|pm)", value, re.IGNORECASE)
    if not match:
        return None
    hour = int(match.group(1))
    minute = int(match.group(2))
    if not 1 <= hour <= 12:
        return None
    hour = hour % 12 + (12 if match.group(3).casefold() == "pm" else 0)
    return "{:02d}:{:02d}".format(hour, minute)


def build_dashboard_leaderboards(rows):
    statistics = {
        "drivers": {},
        "ushers": {},
        "vehicles": {},
        "requesters": {},
    }

    def clean_label(value):
        if not isinstance(value, str):
            return ""
        return " ".join(value.split())

    def add_name(group, value):
        label = clean_label(value)
        if not label:
            return
        key = label.casefold()
        item = group.setdefault(key, {"label": label, "detail": "", "count": 0})
        item["count"] += 1

    for row in rows:
        add_name(statistics["drivers"], row["driver"])
        add_name(statistics["ushers"], row["usher"])
        add_name(statistics["requesters"], row["requester"])

        vehicle_name = clean_label(row["vehicle_name"])
        vehicle_make = clean_label(row["vehicle_make"])
        fleet_id = clean_label(row["fleet_id"])
        registration = clean_label(row["registration"])
        if vehicle_name:
            vehicle_key = (
                "named",
                vehicle_name.casefold(),
                vehicle_make.casefold(),
            )
            vehicle_label = vehicle_name
        else:
            if not fleet_id and not registration:
                continue
            vehicle_key = (
                "legacy",
                fleet_id.casefold(),
                registration.casefold(),
            )
            vehicle_label = (
                "Fleet ID {}".format(fleet_id)
                if fleet_id
                else "Reg {}".format(registration)
            )

        details = [
            "Make: {}".format(vehicle_make)
            if vehicle_make
            else "Make not recorded"
        ]
        if not vehicle_name and fleet_id and registration:
            details.append("Reg {}".format(registration))
        item = statistics["vehicles"].setdefault(
            vehicle_key,
            {
                "label": vehicle_label,
                "detail": " · ".join(details),
                "count": 0,
            },
        )
        item["count"] += 1

    def top_five(group):
        return sorted(
            group.values(),
            key=lambda item: (-item["count"], item["label"].casefold()),
        )[:5]

    return [
        {
            "title": "Drivers",
            "description": "Most saved dockets by driver",
            "entries": top_five(statistics["drivers"]),
        },
        {
            "title": "Ushers",
            "description": "Most saved dockets by usher",
            "entries": top_five(statistics["ushers"]),
        },
        {
            "title": "Vehicles",
            "description": "By vehicle name and make",
            "entries": top_five(statistics["vehicles"]),
        },
        {
            "title": "Requesters",
            "description": "Most saved dockets by requester",
            "entries": top_five(statistics["requesters"]),
        },
    ]


def empty_docket_payload():
    return {
        "tripDate": "",
        "clientDetails": {
            "clientName": "",
            "department": "",
            "costCode": "",
            "requestorName": "",
            "bookingId": "",
        },
        "engagementTypes": [],
        "billingTypes": [],
        "fleet": {
            "vehicleName": "",
            "vehicleMake": "",
            "fleetId": "",
            "registration": "",
            "driver": "",
            "usher": "",
        },
        "trips": [],
        "totals": {"trips": "0", "pax": "0"},
        "signatures": {
            "driver": {"image": "", "date": ""},
            "client": {"image": "", "date": ""},
        },
        "attachments": [],
        "office": {
            "coordinator": "",
            "financeReceipt": "",
            "dataEntry": "",
        },
    }


def validate_docket_payload(payload):
    if not isinstance(payload, dict):
        return "The submitted docket must be a JSON object."

    client = payload.get("clientDetails")
    if not isinstance(client, dict):
        return "Enter valid client details."
    client_limits = {
        "clientName": 120,
        "department": 120,
        "costCode": 80,
        "requestorName": 120,
        "bookingId": 80,
    }
    for field, limit in client_limits.items():
        value = client.get(field, "")
        if not isinstance(value, str) or len(value) > limit:
            return "One or more client details are invalid."
    if not client.get("clientName", "").strip():
        return "Enter a client name."
    if not valid_docket_date(payload.get("tripDate")):
        return "Enter a valid docket date in dd/mm/yyyy format."

    allowed_billing_types = {
        "per_trip", "per_hour", "per_day", "per_pax", "other"
    }
    billing_types = payload.get("billingTypes")
    if (
        not isinstance(billing_types, list)
        or not billing_types
        or any(
            not isinstance(value, str) or value not in allowed_billing_types
            for value in billing_types
        )
    ):
        return "Select at least one valid billing type."

    allowed_engagement_types = {
        "contract_fixed", "contract_adhoc", "non_contract_adhoc", "other_adhoc"
    }
    engagement_types = payload.get("engagementTypes", [])
    if (
        not isinstance(engagement_types, list)
        or any(
            not isinstance(value, str) or value not in allowed_engagement_types
            for value in engagement_types
        )
    ):
        return "Select valid engagement types."

    trips = payload.get("trips")
    if not isinstance(trips, list) or not 1 <= len(trips) <= 15:
        return "Enter at least one trip and no more than 15 trips."
    total_pax = 0
    trip_limits = {
        "date": 10,
        "pickupTime": 12,
        "pickupLocation": 200,
        "dropoffTime": 12,
        "dropoffLocation": 200,
        "pax": 5,
        "notes": 500,
    }
    for trip in trips:
        if not isinstance(trip, dict):
            return "One or more trip entries are invalid."
        for field, limit in trip_limits.items():
            value = trip.get(field, "")
            if not isinstance(value, str) or len(value) > limit:
                return "One or more trip fields are invalid."
        if not valid_docket_date(trip.get("date")):
            return "Enter a valid date for every trip."
        for field in ("pickupTime", "dropoffTime"):
            normalized_time = normalize_docket_time(trip[field])
            if normalized_time is None:
                return "Enter valid pickup and drop-off times for every trip."
            trip[field] = normalized_time
        if not trip.get("pickupLocation", "").strip() or not trip.get(
            "dropoffLocation", ""
        ).strip():
            return "Enter pickup and drop-off locations for every trip."
        pax_text = trip.get("pax", "")
        if not pax_text.isdigit() or not 1 <= int(pax_text) <= 9999:
            return "Enter a positive whole-number passenger count for every trip."
        total_pax += int(pax_text)

    allowed_attachments = {
        "contract_agreement", "job_request_form", "email_request",
        "scheduled_bookings", "whatsapp_request", "other",
    }
    attachments = payload.get("attachments", [])
    if (
        not isinstance(attachments, list)
        or any(
            not isinstance(value, str) or value not in allowed_attachments
            for value in attachments
        )
    ):
        return "Select valid attachment types."

    for object_name, limits in (
        (
            "fleet",
            {
                "fleetId": 50,
                "registration": 30,
                "driver": 120,
                "usher": 120,
                "vehicleName": 120,
                "vehicleMake": 80,
            },
        ),
        ("office", {"coordinator": 120, "financeReceipt": 120, "dataEntry": 120}),
    ):
        values = payload.get(object_name)
        if not isinstance(values, dict):
            return "One or more docket sections are invalid."
        for field, limit in limits.items():
            value = values.get(field, "")
            if not isinstance(value, str) or len(value) > limit:
                return "One or more docket fields are invalid."

    signatures = payload.get("signatures")
    if not isinstance(signatures, dict):
        return "Signature details are invalid."
    for party in ("driver", "client"):
        signature = signatures.get(party)
        if not isinstance(signature, dict):
            return "Signature details are invalid."
        image = signature.get("image", "")
        date = signature.get("date", "")
        if not isinstance(image, str) or len(image) > 800000:
            return "A signature image is too large."
        if image:
            prefix = "data:image/png;base64,"
            if not image.startswith(prefix):
                return "Signature images must be PNG data."
            try:
                image_bytes = base64.b64decode(image[len(prefix):], validate=True)
            except (binascii.Error, ValueError):
                return "A signature image is invalid."
            if not image_bytes.startswith(b"\x89PNG\r\n\x1a\n"):
                return "Signature images must be valid PNG data."
        if not isinstance(date, str) or (date and not valid_docket_date(date)):
            return "Enter a valid signature date."

    payload["totals"] = {
        "trips": str(len(trips)),
        "pax": str(total_pax),
    }
    return None


def send_user_action_email(user_id, purpose):
    with closing(connect_db()) as db:
        user = db.execute(
            "SELECT email, name, role, must_set_password FROM users WHERE id = ?",
            (user_id,),
        ).fetchone()
        if not user:
            raise RuntimeError("Cannot send email for a missing user account.")
        with db:
            db.execute(
                "DELETE FROM action_tokens WHERE user_id = ? AND purpose = ?",
                (user_id, purpose),
            )
            token = secrets.token_urlsafe(32)
            ttl = 24 * 60 * 60 if purpose == "verify_email" else 60 * 60
            db.execute(
                """
                INSERT INTO action_tokens (user_id, purpose, token_hash, expires_at)
                VALUES (?, ?, ?, ?)
                """,
                (
                    user_id,
                    purpose,
                    token_digest(token),
                    int(datetime.now(timezone.utc).timestamp()) + ttl,
                ),
            )

    endpoint = "verify_email" if purpose == "verify_email" else "reset_password"
    link = current_app.config["PUBLIC_BASE_URL"] + url_for(endpoint, token=token)
    if purpose == "verify_email":
        subject = "Verify your ULTIMAX account"
        body = (
            "Hello {},\n\nVerify your email address using this link:\n{}\n\n"
            "The link expires in 24 hours. An administrator will review your account "
            "after your email is verified.\n"
        ).format(user["name"], link)
    elif purpose == "reset_password":
        if user["must_set_password"]:
            subject = "Set up your ULTIMAX account"
            body = (
                "Hello {},\n\nAn administrator invited you to ULTIMAX as {}. "
                "Choose a password using this one-time link:\n{}\n\n"
                "The link expires in one hour. Your account will be activated after "
                "you set your password. If you did not expect this invitation, "
                "contact your organization administrator.\n"
            ).format(user["name"], user["role"].title(), link)
        else:
            subject = "Reset your ULTIMAX password"
            body = (
                "Hello {},\n\nReset your password using this link:\n{}\n\n"
                "The link expires in one hour. If you did not request this, you can ignore "
                "this email.\n"
            ).format(user["name"], link)
    else:
        raise ValueError("Unsupported account email action.")
    send_email(user["email"], subject, body)


def get_action_token(token, purpose):
    if not token or len(token) > 200:
        return None
    with closing(connect_db()) as db:
        row = db.execute(
            """
            SELECT action_tokens.id, action_tokens.user_id,
                   users.must_set_password
            FROM action_tokens
            JOIN users ON users.id = action_tokens.user_id
            WHERE action_tokens.token_hash = ?
              AND action_tokens.purpose = ?
              AND action_tokens.expires_at > ?
              AND users.status != 'disabled'
            """,
            (token_digest(token), purpose, int(datetime.now(timezone.utc).timestamp())),
        ).fetchone()
    return dict(row) if row else None


def create_app(test_config=None):
    app = Flask(__name__)
    app.config.from_mapping(
        SECRET_KEY=os.environ.get("SECRET_KEY"),
        ADMIN_EMAIL=os.environ.get("ADMIN_EMAIL", os.environ.get("APP_USERNAME", "")),
        ADMIN_PASSWORD=os.environ.get(
            "ADMIN_PASSWORD", os.environ.get("APP_PASSWORD", "")
        ),
        ADMIN_NAME=os.environ.get("ADMIN_NAME", "ULTIMAX Administrator"),
        PUBLIC_BASE_URL=os.environ.get("PUBLIC_BASE_URL", "").rstrip("/"),
        SMTP_HOST=os.environ.get("SMTP_HOST", ""),
        SMTP_PORT=int(os.environ.get("SMTP_PORT", "587")),
        SMTP_USERNAME=os.environ.get("SMTP_USERNAME", ""),
        SMTP_PASSWORD=os.environ.get("SMTP_PASSWORD", ""),
        SMTP_FROM_EMAIL=os.environ.get("SMTP_FROM_EMAIL", ""),
        SMTP_FROM_NAME=os.environ.get("SMTP_FROM_NAME", "ULTIMAX Dockets"),
        SMTP_USE_TLS=os.environ.get("SMTP_USE_TLS", "true").lower()
        in {"1", "true", "yes"},
        SMTP_USE_SSL=os.environ.get("SMTP_USE_SSL", "").lower()
        in {"1", "true", "yes"},
        EMAIL_TRANSPORT=os.environ.get("EMAIL_TRANSPORT", "smtp").lower(),
        DATABASE_BACKEND=os.environ.get(
            "DATABASE_BACKEND", "postgres" if os.environ.get("DB_HOST") else "sqlite"
        ).lower(),
        DB_HOST=os.environ.get("DB_HOST", ""),
        DB_PORT=os.environ.get("DB_PORT", "5432"),
        DB_NAME=os.environ.get("DB_NAME", ""),
        DB_USERNAME=os.environ.get("DB_USERNAME", ""),
        DB_PASSWORD=os.environ.get("DB_PASSWORD", ""),
        MAIL_SENDER=None,
        DATABASE_PATH=os.environ.get(
            "DATABASE_PATH", str(ROOT / "instance" / "dockets.sqlite3")
        ),
        COOKIE_SECURE=os.environ.get("COOKIE_SECURE", "").lower()
        in {"1", "true", "yes"},
        MAX_CONTENT_LENGTH=1_000_000,
    )
    if test_config:
        app.config.update(test_config)
    required_settings = ("SECRET_KEY", "ADMIN_EMAIL", "ADMIN_PASSWORD")
    if not all(app.config.get(key) for key in required_settings):
        raise RuntimeError(
            "Set SECRET_KEY, ADMIN_EMAIL, and ADMIN_PASSWORD before starting the app."
        )
    if not app.config.get("TESTING") and (str(app.config["SECRET_KEY"]).startswith("REPLACE_") or str(app.config["ADMIN_PASSWORD"]).startswith("REPLACE_")):
        raise RuntimeError("Replace the sample SECRET_KEY and ADMIN_PASSWORD before starting.")
    if app.config["COOKIE_SECURE"] and not app.config["PUBLIC_BASE_URL"].startswith("https://"):
        raise RuntimeError("Set PUBLIC_BASE_URL to the production HTTPS address when COOKIE_SECURE is enabled.")
    if not valid_email(app.config["ADMIN_EMAIL"]):
        raise RuntimeError("ADMIN_EMAIL must be a valid email address.")
    if len(app.config["ADMIN_PASSWORD"]) < 12:
        raise RuntimeError("ADMIN_PASSWORD must be at least 12 characters.")
    if app.config["EMAIL_TRANSPORT"] not in {"smtp", "sendmail"}:
        raise RuntimeError("EMAIL_TRANSPORT must be either 'smtp' or 'sendmail'.")
    if app.config["DATABASE_BACKEND"] not in {"sqlite", "postgres"}:
        raise RuntimeError("DATABASE_BACKEND must be either 'sqlite' or 'postgres'.")
    if app.config["DATABASE_BACKEND"] == "postgres" and not all(
        app.config.get(key)
        for key in ("DB_HOST", "DB_PORT", "DB_NAME", "DB_USERNAME", "DB_PASSWORD")
    ):
        raise RuntimeError(
            "PostgreSQL requires DB_HOST, DB_PORT, DB_NAME, DB_USERNAME, and DB_PASSWORD."
        )

    from werkzeug.security import generate_password_hash

    app.config["DUMMY_PASSWORD_HASH"] = generate_password_hash(
        secrets.token_urlsafe(24)
    )
    app.config.update(
        SESSION_COOKIE_HTTPONLY=True,
        SESSION_COOKIE_SAMESITE="Lax",
        SESSION_COOKIE_SECURE=app.config["COOKIE_SECURE"],
    )
    app.permanent_session_lifetime = timedelta(hours=8)
    initialize_database(app)

    def csrf_token():
        token = session.get("_csrf_token")
        if token is None:
            token = secrets.token_urlsafe(32)
            session["_csrf_token"] = token
        return token

    app.jinja_env.globals["csrf_token"] = csrf_token

    @app.before_request
    def check_csrf():
        if request.method == "POST":
            expected = session.get("_csrf_token", "")
            supplied = request.headers.get("X-CSRF-Token") or request.form.get(
                "_csrf_token", ""
            )
            if not expected or not hmac.compare_digest(
                expected.encode("utf-8"), supplied.encode("utf-8")
            ):
                abort(400, description="Invalid or missing CSRF token.")

    @app.after_request
    def add_security_headers(response):
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["X-Frame-Options"] = "DENY"
        response.headers["Referrer-Policy"] = "no-referrer"
        response.headers["Permissions-Policy"] = "camera=(), microphone=(), geolocation=()"
        response.headers["Content-Security-Policy"] = (
            "default-src 'self'; script-src 'self' 'unsafe-inline'; "
            "style-src 'self' 'unsafe-inline'; img-src 'self' data:; "
            "connect-src 'self'; object-src 'none'; base-uri 'self'; "
            "frame-ancestors 'none'; form-action 'self'"
        )
        if app.config["COOKIE_SECURE"]:
            response.headers["Strict-Transport-Security"] = "max-age=31536000"
        response.headers["Cache-Control"] = "no-store"
        return response

    def authenticated_user():
        if not session.get("user_id") or session.get("session_version") is None:
            return None
        with closing(connect_db()) as db:
            user = db.execute(
                """
                SELECT id, email, name, role, status, session_version
                FROM users WHERE id = ? AND status = 'active'
                """,
                (session["user_id"],),
            ).fetchone()
        if not user or user["session_version"] != session["session_version"]:
            return None
        return dict(user)

    def login_required(view):
        @wraps(view)
        def wrapped(*args, **kwargs):
            user = authenticated_user()
            if not user:
                session.clear()
                return redirect(url_for("login"))
            g.user = user
            return view(*args, **kwargs)

        return wrapped

    def roles_required(*roles):
        def decorator(view):
            @wraps(view)
            @login_required
            def wrapped(*args, **kwargs):
                if g.user["role"] not in roles:
                    abort(403)
                return view(*args, **kwargs)

            return wrapped

        return decorator

    @app.route("/login", methods=["GET", "POST"])
    def login():
        error = None
        if request.method == "POST":
            email = normalize_email(request.form.get("email", ""))
            password = request.form.get("password", "")
            with closing(connect_db()) as db:
                user = db.execute(
                    "SELECT id, password_hash, status, session_version FROM users WHERE email = ?",
                    (email,),
                ).fetchone()
            from werkzeug.security import check_password_hash

            password_hash = (
                user["password_hash"] if user else app.config["DUMMY_PASSWORD_HASH"]
            )
            valid_password = check_password_hash(
                password_hash, password if len(password) <= 128 else ""
            )
            if user and valid_password and user["status"] == "active":
                session.clear()
                session["user_id"] = user["id"]
                session["session_version"] = user["session_version"]
                session.permanent = True
                csrf_token()
                return redirect(url_for("welcome"))
            error = "Email or password is incorrect, or the account is not active."
        return render_template("login.html", error=error), (401 if error else 200)

    @app.route("/register", methods=["GET", "POST"])
    def register():
        error = None
        if request.method == "POST":
            email = normalize_email(request.form.get("email", ""))
            name = request.form.get("name", "").strip()
            password = request.form.get("password", "")
            confirmation = request.form.get("password_confirmation", "")
            if not valid_email(email):
                error = "Enter a valid email address."
            elif not name or len(name) > 120:
                error = "Enter your name (up to 120 characters)."
            elif len(password) < 12 or len(password) > 128:
                error = "Choose a password between 12 and 128 characters."
            elif password != confirmation:
                error = "The passwords do not match."
            elif not mail_configured():
                error = "Registration email is unavailable. Please contact the administrator."
            else:
                from werkzeug.security import generate_password_hash

                try:
                    with closing(connect_db()) as db:
                        with db:
                            cursor = db.execute(
                                """
                                INSERT INTO users
                                    (email, name, password_hash, role, status,
                                     email_verified, created_at)
                                VALUES (?, ?, ?, 'staff', 'pending_verification', 0, ?)
                                RETURNING id
                                """,
                                (
                                    email,
                                    name,
                                    generate_password_hash(password),
                                    datetime.now(timezone.utc).isoformat(timespec="seconds"),
                                ),
                            )
                            user_id = cursor.fetchone()["id"]
                except (sqlite3.IntegrityError, PostgresIntegrityError):
                    flash(
                        "If this address can be registered, check its inbox for next steps.",
                        "success",
                    )
                    return redirect(url_for("login"))
                try:
                    send_user_action_email(user_id, "verify_email")
                except Exception:
                    current_app.logger.exception("Unable to send signup verification email")
                    flash(
                        "Your registration is saved, but the verification email could not be sent. "
                        "Contact the administrator.",
                        "error",
                    )
                else:
                    flash(
                        "Check your email to verify your address. An administrator must "
                        "approve your account before you can sign in.",
                        "success",
                    )
                return redirect(url_for("login"))
        return render_template("register.html", error=error)

    @app.route("/verify-email/resend", methods=["GET", "POST"])
    def resend_verification():
        if request.method == "POST":
            email = normalize_email(request.form.get("email", ""))
            if not mail_configured():
                flash("Email delivery is unavailable. Please contact the administrator.", "error")
            elif valid_email(email):
                with closing(connect_db()) as db:
                    user = db.execute(
                        """
                        SELECT id FROM users
                        WHERE email = ? AND status = 'pending_verification'
                        """,
                        (email,),
                    ).fetchone()
                if user:
                    try:
                        send_user_action_email(user["id"], "verify_email")
                    except Exception:
                        current_app.logger.exception(
                            "Unable to resend signup verification email"
                        )
                        flash("The email could not be sent. Please contact the administrator.", "error")
                    else:
                        flash("If verification is pending, a new link has been sent.", "success")
                else:
                    flash("If verification is pending, a new link has been sent.", "success")
                return redirect(url_for("login"))
        return render_template("resend_verification.html")

    @app.route("/verify-email/<token>", methods=["GET", "POST"])
    def verify_email(token):
        action = get_action_token(token, "verify_email")
        if not action:
            return render_template(
                "message.html",
                title="Verification link unavailable",
                message="This link is invalid, expired, or has already been used. You can request a new verification email.",
                link=url_for("resend_verification"),
                link_text="Resend verification email",
            ), 400
        if request.method == "POST":
            verified_user = None
            with closing(connect_db()) as db:
                with db:
                    cursor = db.execute(
                        """
                        UPDATE users
                        SET email_verified = 1, status = 'pending_approval'
                        WHERE id = ? AND status = 'pending_verification'
                        """,
                        (action["user_id"],),
                    )
                    db.execute("DELETE FROM action_tokens WHERE id = ?", (action["id"],))
                    if cursor.rowcount:
                        user_row = db.execute(
                            "SELECT email, name FROM users WHERE id = ?",
                            (action["user_id"],),
                        ).fetchone()
                        verified_user = dict(user_row) if user_row else None
            if verified_user:
                approval_url = current_app.config["PUBLIC_BASE_URL"] + url_for(
                    "manage_users"
                )
                send_admin_notification(
                    "ULTIMAX account awaiting approval",
                    (
                        "{} ({}) verified their email and is awaiting staff approval.\n\n"
                        "Review account requests: {}\n"
                    ).format(
                        verified_user["name"], verified_user["email"], approval_url
                    ),
                    "new-account",
                )
            return render_template(
                "message.html",
                title="Email verified",
                message="Your email is verified. An administrator must approve your account before you can sign in.",
                link=url_for("login"),
                link_text="Return to sign in",
            )
        return render_template("confirm_action.html", token=token, title="Verify your email", button="Verify email")

    @app.route("/forgot-password", methods=["GET", "POST"])
    def forgot_password():
        if request.method == "POST":
            email = normalize_email(request.form.get("email", ""))
            if not mail_configured():
                flash("Password reset email is unavailable. Please contact the administrator.", "error")
            else:
                try:
                    if valid_email(email):
                        with closing(connect_db()) as db:
                            user = db.execute(
                                "SELECT id FROM users WHERE email = ? AND status = 'active'",
                                (email,),
                            ).fetchone()
                        if user:
                            send_user_action_email(user["id"], "reset_password")
                except Exception:
                    current_app.logger.exception("Unable to process password reset email")
                    flash(
                        "We could not confirm email delivery. If the account exists, contact the administrator.",
                        "error",
                    )
                else:
                    flash(
                        "If an active account uses that email, a password reset link has been sent.",
                        "success",
                    )
            return redirect(url_for("login"))
        return render_template("forgot_password.html")

    @app.route("/reset-password/<token>", methods=["GET", "POST"])
    def reset_password(token):
        action = get_action_token(token, "reset_password")
        if not action:
            return render_template(
                "message.html",
                title="Reset link unavailable",
                message="This link is invalid, expired, or has already been used. Request a new reset link.",
                link=url_for("forgot_password"),
                link_text="Request password reset",
            ), 400
        error = None
        if request.method == "POST":
            password = request.form.get("password", "")
            confirmation = request.form.get("password_confirmation", "")
            if len(password) < 12 or len(password) > 128:
                error = "Choose a password between 12 and 128 characters."
            elif password != confirmation:
                error = "The passwords do not match."
            else:
                from werkzeug.security import generate_password_hash

                with closing(connect_db()) as db:
                    with db:
                        db.execute(
                            """
                            UPDATE users
                            SET password_hash = ?,
                                session_version = session_version + 1,
                                status = CASE
                                    WHEN must_set_password = 1 THEN 'active'
                                    ELSE status
                                END,
                                email_verified = CASE
                                    WHEN must_set_password = 1 THEN 1
                                    ELSE email_verified
                                END,
                                must_set_password = 0
                            WHERE id = ?
                            """,
                            (generate_password_hash(password), action["user_id"]),
                        )
                        db.execute(
                            "DELETE FROM action_tokens WHERE user_id = ? AND purpose = 'reset_password'",
                            (action["user_id"],),
                        )
                if action["must_set_password"]:
                    flash(
                        "Your account is ready. Please sign in with your new password.",
                        "success",
                    )
                else:
                    flash(
                        "Password updated. Please sign in with your new password.",
                        "success",
                    )
                return redirect(url_for("login"))
        return render_template("reset_password.html", token=token, error=error)

    @app.post("/logout")
    @login_required
    def logout():
        session.clear()
        return redirect(url_for("login"))

    @app.get("/")
    @roles_required("admin", "staff")
    def welcome():
        docket_filter = ""
        parameters = ()
        if g.user["role"] != "admin":
            docket_filter = """
                WHERE created_by = ?
                   OR stage1_assigned_to = ?
                   OR stage2_assigned_to = ?
                   OR stage3_assigned_to = ?
            """
            parameters = (g.user["id"],) * 4

        with closing(connect_db()) as db:
            status_filter = "WHERE workflow_stage = 4"
            if g.user["role"] != "admin":
                status_filter += """
                    AND (
                        created_by = ?
                        OR stage1_assigned_to = ?
                        OR stage2_assigned_to = ?
                        OR stage3_assigned_to = ?
                    )
                """
            rows = db.execute(
                "SELECT billing_status, COUNT(*) AS count FROM dockets "
                + status_filter
                + " GROUP BY billing_status",
                parameters,
            ).fetchall()
            counts = {
                row["billing_status"]: row["count"] for row in rows
            }
            scoped = "" if g.user["role"] == "admin" else "WHERE (created_by = ? OR stage1_assigned_to = ? OR stage2_assigned_to = ? OR stage3_assigned_to = ?)"
            client_name_sql = json_text_sql(
                "docket_json", "clientDetails", "clientName"
            )
            tasks = db.execute(
                """
                SELECT id, docket_number, workflow_stage, created_at,
                    {} AS client
                FROM dockets WHERE (workflow_stage = 1 AND stage1_assigned_to = ?)
                OR (workflow_stage = 2 AND stage2_assigned_to = ?)
                OR (workflow_stage = 3 AND stage3_assigned_to = ?)
                ORDER BY id DESC LIMIT 5
                """.format(client_name_sql),
                (g.user["id"],) * 3,
            ).fetchall()
            overview = db.execute(
                "SELECT COUNT(*) AS total, "
                "COALESCE(SUM(CASE WHEN workflow_stage < 4 THEN 1 ELSE 0 END), 0) "
                "AS active FROM dockets "
                + scoped,
                parameters,
            ).fetchone()
            task_count = db.execute("""SELECT COUNT(*) FROM dockets WHERE (workflow_stage=1 AND stage1_assigned_to=?) OR (workflow_stage=2 AND stage2_assigned_to=?) OR (workflow_stage=3 AND stage3_assigned_to=?)""", (g.user["id"],)*3).fetchone()[0]
            recent = db.execute(
                "SELECT id,docket_number,workflow_stage,billing_status,created_at,"
                + client_name_sql
                + " AS client FROM dockets "
                + scoped
                + " ORDER BY id DESC LIMIT 6",
                parameters,
            ).fetchall()
            stat_rows = db.execute(
                """
                SELECT
                    {} AS driver,
                    {} AS usher,
                    {} AS vehicle_name,
                    {} AS vehicle_make,
                    {} AS fleet_id,
                    {} AS registration,
                    {} AS requester
                FROM dockets
                """.format(
                    json_text_sql("docket_json", "fleet", "driver"),
                    json_text_sql("docket_json", "fleet", "usher"),
                    json_text_sql("docket_json", "fleet", "vehicleName"),
                    json_text_sql("docket_json", "fleet", "vehicleMake"),
                    json_text_sql("docket_json", "fleet", "fleetId"),
                    json_text_sql("docket_json", "fleet", "registration"),
                    json_text_sql(
                        "docket_json", "clientDetails", "requestorName"
                    ),
                )
                + docket_filter,
                parameters,
            ).fetchall()
        return render_template(
            "welcome.html",
            docket_counts=counts, overview=overview, tasks=tasks, task_count=task_count, recent=recent,
            leaderboards=build_dashboard_leaderboards(stat_rows),
        )

    @app.get("/help")
    @roles_required("admin", "staff")
    def help_page():
        return render_template("help.html")

    @app.get("/welcome")
    @roles_required("admin", "staff")
    def welcome_alias():
        return redirect(url_for("welcome"))

    @app.get("/dockets/new")
    @roles_required("admin")
    def new_docket():
        return redirect(url_for("new_workflow"))

    @app.get("/workflows/new")
    @roles_required("admin")
    def new_workflow():
        with closing(connect_db()) as db:
            users = db.execute(
                """
                SELECT id, name, email, role FROM users
                WHERE status = 'active' ORDER BY LOWER(name), LOWER(email)
                """
            ).fetchall()
        return render_template("new_workflow.html", users=users)

    @app.post("/workflows")
    @roles_required("admin")
    def create_workflow():
        try:
            assigned_ids = [
                int(request.form.get("stage{}_assignee".format(stage), ""))
                for stage in (1, 2, 3)
            ]
        except ValueError:
            flash("Assign an active user to each workflow stage.", "error")
            return redirect(url_for("new_workflow"))
        if any(user_id <= 0 for user_id in assigned_ids) or len(
            set(assigned_ids)
        ) != 3:
            flash("Choose three different users for the workflow stages.", "error")
            return redirect(url_for("new_workflow"))

        with closing(connect_db()) as db:
            active_users = db.execute(
                """
                SELECT id, name, email FROM users
                WHERE status = 'active' AND id IN (?, ?, ?)
                """,
                assigned_ids,
            ).fetchall()
            users_by_id = {user["id"]: dict(user) for user in active_users}
            if len(users_by_id) != 3:
                flash("All workflow assignees must have active accounts.", "error")
                return redirect(url_for("new_workflow"))

            now = datetime.now(timezone.utc)
            with db:
                cursor = db.execute(
                    """
                    INSERT INTO dockets
                        (docket_number, created_at, docket_json, billing_status,
                         created_by, workflow_stage, stage1_assigned_to,
                         stage2_assigned_to, stage3_assigned_to)
                    VALUES ('', ?, ?, 'Pending', ?, 1, ?, ?, ?)
                    RETURNING id
                    """,
                    (
                        now.isoformat(timespec="seconds"),
                        json.dumps(empty_docket_payload(), ensure_ascii=False),
                        g.user["id"],
                        assigned_ids[0],
                        assigned_ids[1],
                        assigned_ids[2],
                    ),
                )
                docket_id = cursor.fetchone()["id"]
                docket_number = "UTX-TS-{}-{:04d}".format(
                    now.strftime("%y%m"), docket_id
                )
                db.execute(
                    "UPDATE dockets SET docket_number = ? WHERE id = ?",
                    (docket_number, docket_id),
                )

        first_user = users_by_id[assigned_ids[0]]
        workflow_url = current_app.config["PUBLIC_BASE_URL"] + url_for(
            "workflow_editor", docket_id=docket_id
        )
        send_notification_email(
            first_user["email"],
            "Docket ready for Stage 1",
            (
                "Hello {},\n\nDocket {} is ready for you to complete Stage 1.\n"
                "Sign in to continue: {}\n"
            ).format(first_user["name"], docket_number, workflow_url),
            "workflow-stage",
        )
        flash(
            "Workflow {} created and assigned to three users.".format(docket_number),
            "success",
        )
        return redirect(url_for("billing_register"))

    @app.get("/dockets/<int:docket_id>/workflow")
    @roles_required("admin", "staff")
    def workflow_editor(docket_id):
        with closing(connect_db()) as db:
            docket = db.execute(
                "SELECT * FROM dockets WHERE id = ?", (docket_id,)
            ).fetchone()
        if not docket or docket["workflow_stage"] not in {1, 2, 3}:
            abort(404)
        stage = docket["workflow_stage"]
        if docket["stage{}_assigned_to".format(stage)] != g.user["id"]:
            abort(404)
        docket_html = (ROOT / "ULTIMAX Delivery Docket.html").read_text(
            encoding="utf-8"
        )
        return render_template_string(
            docket_html,
            workflow_stage=stage,
            workflow_stage_name=(
                "Client and trip details"
                if stage == 1
                else "Fleet and office details"
                if stage == 2
                else "Final review and sign-off"
            ),
            workflow_docket_number=docket["docket_number"],
            workflow_data=json.loads(docket["docket_json"]),
            workflow_save_url=url_for(
                "save_workflow_stage", docket_id=docket_id
            ),
        )

    @app.post("/api/dockets/<int:docket_id>/workflow")
    @roles_required("admin", "staff")
    def save_workflow_stage(docket_id):
        submitted = request.get_json(silent=True)
        if not isinstance(submitted, dict):
            return jsonify(error="The submitted workflow stage must be a JSON object."), 400

        stage_recipient = None
        completed_stage = None
        with closing(connect_db()) as db:
            with db:
                db.execute("BEGIN IMMEDIATE")
                docket = db.execute(
                    "SELECT * FROM dockets WHERE id = ?", (docket_id,)
                ).fetchone()
                if not docket or docket["workflow_stage"] not in {1, 2, 3}:
                    abort(404)
                stage = docket["workflow_stage"]
                if docket["stage{}_assigned_to".format(stage)] != g.user["id"]:
                    abort(404)

                payload = json.loads(docket["docket_json"])
                if stage == 1:
                    submitted_client = submitted.get("clientDetails", {})
                    if not isinstance(submitted_client, dict):
                        return jsonify(error="Client details are invalid."), 400
                    for field in (
                        "tripDate",
                        "engagementTypes",
                        "billingTypes",
                        "trips",
                    ):
                        if field in submitted:
                            payload[field] = submitted[field]
                    for field in (
                        "clientName",
                        "department",
                        "costCode",
                        "requestorName",
                        "bookingId",
                    ):
                        payload["clientDetails"][field] = submitted_client.get(
                            field, ""
                        )
                elif stage == 2:
                    for section, fields in (
                        (
                            "fleet",
                            (
                                "vehicleName",
                                "vehicleMake",
                                "fleetId",
                                "registration",
                                "driver",
                                "usher",
                            ),
                        ),
                        (
                            "office",
                            ("coordinator", "financeReceipt", "dataEntry"),
                        ),
                    ):
                        submitted_section = submitted.get(section, {})
                        if not isinstance(submitted_section, dict):
                            return jsonify(error="Workflow section is invalid."), 400
                        for field in fields:
                            payload[section][field] = submitted_section.get(
                                field, ""
                            )
                    if "attachments" in submitted:
                        payload["attachments"] = submitted["attachments"]
                else:
                    submitted_signatures = submitted.get("signatures", {})
                    if not isinstance(submitted_signatures, dict):
                        return jsonify(error="Signature details are invalid."), 400
                    for party in ("driver", "client"):
                        signature = submitted_signatures.get(party, {})
                        if not isinstance(signature, dict):
                            return jsonify(error="Signature details are invalid."), 400
                        payload["signatures"][party] = {
                            "image": signature.get("image", ""),
                            "date": signature.get("date", ""),
                        }

                error = validate_docket_payload(payload)
                if error:
                    return jsonify(error=error), 400

                completed_stage = stage
                completed_at = datetime.now(timezone.utc).isoformat(
                    timespec="seconds"
                )
                next_stage = stage + 1
                updates = {
                    "docket_json": json.dumps(payload, ensure_ascii=False),
                    "workflow_stage": next_stage if stage < 3 else 4,
                }
                if stage == 3:
                    db.execute(
                        """
                        UPDATE dockets
                        SET docket_json = ?, workflow_stage = 4,
                            billing_status = 'Pending',
                            stage3_completed_by = ?, stage3_completed_at = ?
                        WHERE id = ?
                        """,
                        (updates["docket_json"], g.user["id"], completed_at, docket_id),
                    )
                else:
                    db.execute(
                        """
                        UPDATE dockets
                        SET docket_json = ?, workflow_stage = ?,
                            stage{}_completed_by = ?, stage{}_completed_at = ?
                        WHERE id = ?
                        """.format(stage, stage),
                        (
                            updates["docket_json"],
                            updates["workflow_stage"],
                            g.user["id"],
                            completed_at,
                            docket_id,
                        ),
                    )
                    next_user_id = docket[
                        "stage{}_assigned_to".format(next_stage)
                    ]
                    stage_recipient = db.execute(
                        "SELECT email, name FROM users WHERE id = ? AND status = 'active'",
                        (next_user_id,),
                    ).fetchone()
        if stage_recipient:
            workflow_url = current_app.config["PUBLIC_BASE_URL"] + url_for(
                "workflow_editor", docket_id=docket_id
            )
            send_notification_email(
                stage_recipient["email"],
                "Docket ready for Stage {}".format(completed_stage + 1),
                (
                    "Hello {},\n\nDocket {} is ready for you to complete Stage {}.\n"
                    "Sign in to continue: {}\n"
                ).format(
                    stage_recipient["name"],
                    docket["docket_number"],
                    completed_stage + 1,
                    workflow_url,
                ),
                "workflow-stage",
            )
        elif completed_stage == 3:
            with closing(connect_db()) as db:
                recipients = db.execute(
                    """
                    SELECT email FROM users
                    WHERE status = 'active' AND (
                        id = ? OR role = 'admin'
                    )
                    ORDER BY id
                    """,
                    (docket["created_by"],),
                ).fetchall()
            sent_to = set()
            for recipient in recipients:
                address = recipient["email"]
                if address.casefold() in sent_to:
                    continue
                sent_to.add(address.casefold())
                send_notification_email(
                    address,
                    "Docket submitted to Billing",
                    "Docket {} is complete and available in the Billing register.\n".format(
                        docket["docket_number"]
                    ),
                    "workflow-complete",
                )
        return jsonify(
            docketNumber=docket["docket_number"],
            redirectUrl=url_for("docket_detail", docket_id=docket_id),
        )

    @app.post("/api/dockets")
    @roles_required("admin")
    def create_docket():
        payload = request.get_json(silent=True)
        error = validate_docket_payload(payload)
        if error:
            return jsonify(error=error), 400

        now = datetime.now(timezone.utc)
        created_at = now.isoformat(timespec="seconds")
        with closing(connect_db()) as db:
            with db:
                cursor = db.execute(
                    """
                    INSERT INTO dockets
                        (docket_number, created_at, docket_json, billing_status, created_by)
                    VALUES ('', ?, ?, 'Pending', ?)
                    RETURNING id
                    """,
                    (
                        created_at,
                        json.dumps(payload, ensure_ascii=False),
                        g.user["id"],
                    ),
                )
                docket_id = cursor.fetchone()["id"]
                docket_number = "UTX-TS-{}-{:04d}".format(
                    now.strftime("%y%m"), docket_id
                )
                db.execute(
                    "UPDATE dockets SET docket_number = ? WHERE id = ?",
                    (docket_number, docket_id),
                )
        docket_url = current_app.config["PUBLIC_BASE_URL"] + url_for(
            "docket_detail", docket_id=docket_id
        )
        send_notification_email(
            g.user["email"],
            "Delivery docket saved",
            (
                "Hello {},\n\nDocket {} was saved successfully.\n"
                "View the docket details after signing in: {}\n"
            ).format(
                g.user["name"],
                docket_number,
                docket_url,
            ),
            "docket-saved",
        )
        return jsonify(docketNumber=docket_number), 201

    @app.get("/billing")
    @roles_required("admin", "staff")
    def billing_register():
        with closing(connect_db()) as db:
            staff_filter = ""
            params = ()
            if g.user["role"] != "admin":
                staff_filter = """
                    WHERE d.created_by = ?
                       OR d.stage1_assigned_to = ?
                       OR d.stage2_assigned_to = ?
                       OR d.stage3_assigned_to = ?
                """
                params = (g.user["id"],) * 4
            clauses = []
            if staff_filter:
                clauses.append("(" + staff_filter.strip()[6:].strip() + ")")
            q = request.args.get("q", "").strip()[:120]
            status = request.args.get("status", "")
            if status not in {"Pending", "Ready", "Invoiced", "Paid", "active", "mine"}:
                status = ""
            if q:
                if current_app.config["DATABASE_BACKEND"] == "postgres":
                    clauses.append(
                        "(STRPOS(LOWER(d.docket_number), LOWER(?)) > 0 "
                        "OR STRPOS(LOWER(COALESCE("
                        + json_text_sql(
                            "d.docket_json", "clientDetails", "clientName"
                        )
                        + ", '')), LOWER(?)) > 0 "
                        "OR STRPOS(LOWER(COALESCE("
                        + json_text_sql(
                            "d.docket_json", "clientDetails", "bookingId"
                        )
                        + ", '')), LOWER(?)) > 0 "
                        "OR STRPOS(LOWER(COALESCE(d.invoice_ref, '')), LOWER(?)) > 0)"
                    )
                else:
                    clauses.append(
                        "(instr(lower(d.docket_number), lower(?)) > 0 "
                        "OR instr(lower(COALESCE(json_extract(d.docket_json, "
                        "'$.clientDetails.clientName'), '')), lower(?)) > 0 "
                        "OR instr(lower(COALESCE(json_extract(d.docket_json, "
                        "'$.clientDetails.bookingId'), '')), lower(?)) > 0 "
                        "OR instr(lower(COALESCE(d.invoice_ref, '')), lower(?)) > 0)"
                    )
                params += (q,) * 4
            if status == "mine":
                clauses.append("((d.workflow_stage=1 AND d.stage1_assigned_to=?) OR (d.workflow_stage=2 AND d.stage2_assigned_to=?) OR (d.workflow_stage=3 AND d.stage3_assigned_to=?))")
                params += (g.user["id"],)*3
            elif status == "active":
                clauses.append("d.workflow_stage < 4")
            elif status:
                clauses.append("d.workflow_stage=4 AND d.billing_status=?")
                params += (status,)
            staff_filter = "WHERE " + " AND ".join(clauses) if clauses else ""
            page = max(1, min(request.args.get("page", 1, type=int), 100000))
            count = db.execute("SELECT COUNT(*) FROM dockets AS d " + staff_filter, params).fetchone()[0]
            per_page = 50
            page = min(page, max(1, (count + per_page - 1)//per_page))
            exporting = request.args.get("format") == "csv"
            rows = db.execute(
                """
                SELECT d.id, d.docket_number, d.created_at, d.docket_json,
                       d.billing_status, d.invoice_ref, d.billable_amount,
                       d.billing_updated_at, d.created_by, d.workflow_stage,
                       creator.name AS created_by_name,
                       editor.name AS billing_updated_by_name,
                       stage1.name AS stage1_assignee_name,
                       stage2.name AS stage2_assignee_name,
                       stage3.name AS stage3_assignee_name,
                       CASE d.workflow_stage
                           WHEN 1 THEN stage1.name
                           WHEN 2 THEN stage2.name
                           WHEN 3 THEN stage3.name
                           ELSE ''
                       END AS current_assignee_name,
                       CASE d.workflow_stage
                           WHEN 1 THEN d.stage1_assigned_to
                           WHEN 2 THEN d.stage2_assigned_to
                           WHEN 3 THEN d.stage3_assigned_to
                           ELSE NULL
                       END AS current_assignee_id
                FROM dockets AS d
                LEFT JOIN users AS creator ON creator.id = d.created_by
                LEFT JOIN users AS editor ON editor.id = d.billing_updated_by
                LEFT JOIN users AS stage1 ON stage1.id = d.stage1_assigned_to
                LEFT JOIN users AS stage2 ON stage2.id = d.stage2_assigned_to
                LEFT JOIN users AS stage3 ON stage3.id = d.stage3_assigned_to
                {}
                ORDER BY d.id DESC
                LIMIT ? OFFSET ?
                """.format(staff_filter),
                params + ((10000 if exporting else per_page), (0 if exporting else (page-1)*per_page)),
            ).fetchall()
        dockets = []
        for row in rows:
            docket = dict(row)
            payload = json.loads(docket.pop("docket_json"))
            docket["client"] = payload.get("clientDetails", {}).get("clientName", "")
            docket["booking_id"] = payload.get("clientDetails", {}).get("bookingId", "")
            docket["billing_types"] = ", ".join(payload.get("billingTypes", []))
            docket["trip_date"] = payload.get("tripDate", "")
            dockets.append(docket)
        if exporting:
            output = io.StringIO(newline="")
            writer = csv.writer(output)
            writer.writerow(["Docket", "Trip date", "Client", "Booking ID", "Billing type", "Workflow stage", "Billing status", "Amount (PGK)", "Invoice reference"])
            def safe_cell(value):
                value = str(value if value is not None else "")
                return "'" + value if value.lstrip().startswith(("=", "+", "-", "@")) or value.startswith(("\t", "\r", "\n")) else value
            for docket in dockets:
                writer.writerow([safe_cell(docket.get(key)) for key in ("docket_number","trip_date","client","booking_id","billing_types","workflow_stage","billing_status","billable_amount","invoice_ref")])
            return Response("\ufeff" + output.getvalue(), mimetype="text/csv", headers={"Content-Disposition":"attachment; filename=ultimax-dockets.csv"})
        return render_template("billing.html", dockets=dockets, q=q, status=status, page=page, count=count, pages=max(1,(count+per_page-1)//per_page))

    @app.post("/billing/<int:docket_id>")
    @roles_required("admin", "staff")
    def update_billing(docket_id):
        status = request.form.get("billing_status", "")
        invoice_ref = request.form.get("invoice_ref", "").strip()
        amount_text = request.form.get("billable_amount", "").strip()
        allowed_statuses = {"Pending", "Ready", "Invoiced", "Paid"}
        if status not in allowed_statuses:
            abort(400, description="Select a valid billing status.")
        if len(invoice_ref) > 100:
            abort(400, description="Invoice reference must be 100 characters or fewer.")
        if status in {"Invoiced", "Paid"} and not invoice_ref:
            flash("Add an invoice reference before marking a docket Invoiced or Paid.", "error")
            return redirect(url_for("billing_register"))

        amount = None
        if amount_text:
            try:
                parsed_amount = Decimal(amount_text)
                if (
                    not parsed_amount.is_finite()
                    or parsed_amount < 0
                    or parsed_amount > Decimal("999999999.99")
                ):
                    raise InvalidOperation
                amount = format(parsed_amount.quantize(Decimal("0.01")), "f")
            except (InvalidOperation, ValueError):
                abort(400, description="Enter a valid non-negative billing amount.")

        billing_change = None
        with closing(connect_db()) as db:
            with db:
                docket = db.execute(
                    """
                    SELECT d.id, d.docket_number, d.billing_status, d.created_by,
                           d.docket_json, d.workflow_stage,
                           creator.email AS creator_email
                    FROM dockets AS d
                    LEFT JOIN users AS creator ON creator.id = d.created_by
                    WHERE d.id = ?
                    """,
                    (docket_id,),
                ).fetchone()
                if not docket or (
                    docket["workflow_stage"] != 4
                    or (
                        g.user["role"] != "admin"
                        and docket["created_by"] != g.user["id"]
                    )
                ):
                    abort(404)
                status_changed = docket["billing_status"] != status
                updated_at = datetime.now(timezone.utc).isoformat(timespec="seconds")
                db.execute(
                    """
                    UPDATE dockets
                    SET billing_status = ?, invoice_ref = ?, billable_amount = ?,
                        billing_updated_by = ?, billing_updated_at = ?
                    WHERE id = ?
                    """,
                    (status, invoice_ref, amount, g.user["id"], updated_at, docket_id),
                )
                if status_changed:
                    billing_change = {
                        "docket_number": docket["docket_number"],
                        "creator_email": docket["creator_email"],
                    }
        if billing_change:
            docket_url = current_app.config["PUBLIC_BASE_URL"] + url_for(
                "docket_detail", docket_id=docket_id
            )
            body = (
                "Docket {} has a new billing status: {}.\n\n"
                "View the docket details after signing in: {}\n"
            ).format(
                billing_change["docket_number"],
                status,
                docket_url,
            )
            recipients = []
            if billing_change["creator_email"]:
                recipients.append(billing_change["creator_email"])
            with closing(connect_db()) as db:
                admins = db.execute(
                    """
                    SELECT email FROM users
                    WHERE role = 'admin' AND status = 'active'
                    ORDER BY id
                    """
                ).fetchall()
                admin_emails = [admin["email"] for admin in admins]
            recipients.extend(admin_emails)
            unique_recipients = {}
            for email in recipients:
                unique_recipients.setdefault(email.casefold(), email)
            for recipient in unique_recipients.values():
                send_notification_email(
                    recipient, "Billing status updated", body, "billing-status"
                )
        flash("Billing details updated.", "success")
        return redirect(url_for("billing_register"))

    @app.get("/dockets/<int:docket_id>")
    @roles_required("admin", "staff")
    def docket_detail(docket_id):
        with closing(connect_db()) as db:
            row = db.execute(
                """
                SELECT d.*, creator.name AS created_by_name,
                       editor.name AS billing_updated_by_name,
                       stage1.name AS stage1_assignee_name,
                       stage2.name AS stage2_assignee_name,
                       stage3.name AS stage3_assignee_name,
                       stage1_completed.name AS stage1_completed_by_name,
                       stage2_completed.name AS stage2_completed_by_name,
                       stage3_completed.name AS stage3_completed_by_name
                FROM dockets AS d
                LEFT JOIN users AS creator ON creator.id = d.created_by
                LEFT JOIN users AS editor ON editor.id = d.billing_updated_by
                LEFT JOIN users AS stage1 ON stage1.id = d.stage1_assigned_to
                LEFT JOIN users AS stage2 ON stage2.id = d.stage2_assigned_to
                LEFT JOIN users AS stage3 ON stage3.id = d.stage3_assigned_to
                LEFT JOIN users AS stage1_completed
                    ON stage1_completed.id = d.stage1_completed_by
                LEFT JOIN users AS stage2_completed
                    ON stage2_completed.id = d.stage2_completed_by
                LEFT JOIN users AS stage3_completed
                    ON stage3_completed.id = d.stage3_completed_by
                WHERE d.id = ?
                """,
                (docket_id,),
            ).fetchone()
        if not row or (
            g.user["role"] != "admin"
            and g.user["id"]
            not in {
                row["created_by"],
                row["stage1_assigned_to"],
                row["stage2_assigned_to"],
                row["stage3_assigned_to"],
            }
        ):
            abort(404)
        docket = dict(row)
        docket["data"] = json.loads(docket.pop("docket_json"))
        return render_template("docket_detail.html", docket=docket)

    @app.get("/admin/users")
    @roles_required("admin")
    def manage_users():
        with closing(connect_db()) as db:
            users = db.execute(
                """
                SELECT id, email, name, role, status, email_verified,
                       must_set_password, created_at
                FROM users ORDER BY created_at DESC
                """
            ).fetchall()
        return render_template("admin_users.html", users=users, current_user_id=g.user["id"])

    @app.post("/admin/users")
    @roles_required("admin")
    def create_user():
        name = request.form.get("name", "").strip()
        email = normalize_email(request.form.get("email", ""))
        role = request.form.get("role", "")
        if not name or len(name) > 120:
            flash("Enter a name of up to 120 characters.", "error")
        elif not valid_email(email):
            flash("Enter a valid email address.", "error")
        elif role not in {"admin", "staff"}:
            flash("Select a valid account role.", "error")
        elif not mail_configured():
            flash("Email delivery must be configured before inviting a user.", "error")
        else:
            from werkzeug.security import generate_password_hash

            try:
                with closing(connect_db()) as db:
                    with db:
                        cursor = db.execute(
                            """
                            INSERT INTO users
                                (email, name, password_hash, role, status,
                                 email_verified, must_set_password, created_at)
                            VALUES (?, ?, ?, ?, 'pending_approval', 0, 1, ?)
                            RETURNING id
                            """,
                            (
                                email,
                                name,
                                generate_password_hash(secrets.token_urlsafe(32)),
                                role,
                                datetime.now(timezone.utc).isoformat(
                                    timespec="seconds"
                                ),
                            ),
                        )
                        user_id = cursor.fetchone()["id"]
            except (sqlite3.IntegrityError, PostgresIntegrityError):
                flash("An account already uses that email address.", "error")
                return redirect(url_for("manage_users"))

            try:
                send_user_action_email(user_id, "reset_password")
            except (OSError, RuntimeError, ValueError, smtplib.SMTPException):
                current_app.logger.exception(
                    "Unable to send account invitation email"
                )
                flash(
                    "The account was created, but the invitation email could not "
                    "be sent. Check email settings and resend the invitation.",
                    "error",
                )
            else:
                flash(
                    "User invited. They can access the system after setting a password "
                    "from the email link.",
                    "success",
                )
        return redirect(url_for("manage_users"))

    @app.post("/admin/users/<int:user_id>")
    @roles_required("admin")
    def update_user(user_id):
        action = request.form.get("action", "")
        account_notification = None
        resend_invitation = False
        with closing(connect_db()) as db:
            with db:
                target = db.execute(
                    """
                    SELECT id, email, name, role, status, email_verified,
                           must_set_password
                    FROM users WHERE id = ?
                    """,
                    (user_id,),
                ).fetchone()
                if not target:
                    abort(404)
                target = dict(target)
                if user_id == g.user["id"] and action in {"disable", "role"}:
                    flash("You cannot disable yourself or change your own role.", "error")
                    return redirect(url_for("manage_users"))
                if action == "approve":
                    if target["status"] != "pending_approval":
                        abort(400, description="Only email-verified pending users can be approved.")
                    db.execute(
                        "UPDATE users SET status = 'active', role = 'staff' WHERE id = ?",
                        (user_id,),
                    )
                    account_notification = (
                        "Your ULTIMAX account is approved",
                        "Your account has been approved as Staff. You can now sign in at {}.\n",
                        "account-approval",
                        "staff",
                    )
                elif action == "disable":
                    if target["role"] == "admin" and target["status"] == "active":
                        other_admin = db.execute(
                            """
                            SELECT 1 FROM users
                            WHERE role = 'admin' AND status = 'active' AND id != ?
                            LIMIT 1
                            """,
                            (user_id,),
                        ).fetchone()
                        if not other_admin:
                            flash("At least one active administrator must remain.", "error")
                            return redirect(url_for("manage_users"))
                    db.execute(
                        """
                        UPDATE users
                        SET status = 'disabled', session_version = session_version + 1
                        WHERE id = ?
                        """,
                        (user_id,),
                    )
                    db.execute("DELETE FROM action_tokens WHERE user_id = ?", (user_id,))
                    account_notification = (
                        "Your ULTIMAX account is disabled",
                        "An administrator has disabled your account. Contact your organization administrator if you believe this is a mistake.\n",
                        "account-disabled",
                        None,
                    )
                elif action == "enable":
                    if target["status"] != "disabled" or not target["email_verified"]:
                        abort(400, description="Only email-verified disabled accounts can be re-enabled.")
                    db.execute(
                        """
                        UPDATE users
                        SET status = 'active', session_version = session_version + 1
                        WHERE id = ?
                        """,
                        (user_id,),
                    )
                    account_notification = (
                        "Your ULTIMAX account is re-enabled",
                        "An administrator has re-enabled your {} account. You can sign in at {}.\n",
                        "account-enabled",
                        target["role"],
                    )
                elif action == "role":
                    role = request.form.get("role", "")
                    if role not in {"admin", "staff"} or target["status"] != "active":
                        abort(400, description="Select a valid role for an active account.")
                    if target["role"] == "admin" and role != "admin":
                        other_admin = db.execute(
                            """
                            SELECT 1 FROM users
                            WHERE role = 'admin' AND status = 'active' AND id != ?
                            LIMIT 1
                            """,
                            (user_id,),
                        ).fetchone()
                        if not other_admin:
                            flash("At least one active administrator must remain.", "error")
                            return redirect(url_for("manage_users"))
                    if role != target["role"]:
                        db.execute(
                            "UPDATE users SET role = ? WHERE id = ?", (role, user_id)
                        )
                        account_notification = (
                            "Your ULTIMAX account role changed",
                            "An administrator changed your role from {} to {}. Sign in here: {}.\n",
                            "account-role",
                            (target["role"], role),
                        )
                elif action == "invite":
                    if (
                        target["status"] != "pending_approval"
                        or not target["must_set_password"]
                    ):
                        abort(400, description="Only pending invitations can be resent.")
                    resend_invitation = True
                else:
                    abort(400, description="Unknown user-management action.")
        if resend_invitation:
            if not mail_configured():
                flash("Email delivery is unavailable. Check the email settings.", "error")
            else:
                try:
                    send_user_action_email(user_id, "reset_password")
                except (OSError, RuntimeError, ValueError, smtplib.SMTPException):
                    current_app.logger.exception(
                        "Unable to resend account invitation email"
                    )
                    flash("The invitation email could not be sent.", "error")
                else:
                    flash("Invitation email sent.", "success")
            return redirect(url_for("manage_users"))
        if account_notification:
            subject, message, event, details = account_notification
            login_url = current_app.config["PUBLIC_BASE_URL"] + url_for("login")
            if event == "account-approval":
                body = message.format(login_url)
            elif event == "account-enabled":
                body = message.format(details.title(), login_url)
            elif event == "account-role":
                body = message.format(details[0].title(), details[1].title(), login_url)
            else:
                body = message
            send_notification_email(
                target["email"], subject, "Hello {},\n\n{}".format(target["name"], body), event
            )
        flash("User account updated.", "success")
        return redirect(url_for("manage_users"))

    @app.get("/healthz")
    def health():
        return "ok", 200, {"Content-Type": "text/plain; charset=utf-8"}

    return app


def connect_db():
    if current_app.config["DATABASE_BACKEND"] == "postgres":
        return connect_postgres(current_app.config)
    db = sqlite3.connect(current_app.config["DATABASE_PATH"], timeout=15)
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA foreign_keys = ON")
    return db


def initialize_database(app):
    if app.config["DATABASE_BACKEND"] == "postgres":
        initialize_postgres_database(app)
        return
    path = Path(app.config["DATABASE_PATH"])
    path.parent.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(str(path))) as db:
        db.execute(
            """
            CREATE TABLE IF NOT EXISTS users (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                email TEXT NOT NULL COLLATE NOCASE UNIQUE,
                name TEXT NOT NULL,
                password_hash TEXT NOT NULL,
                session_version INTEGER NOT NULL DEFAULT 0,
                role TEXT NOT NULL CHECK (role IN ('admin', 'staff')),
                status TEXT NOT NULL CHECK (
                    status IN ('pending_verification', 'pending_approval', 'active', 'disabled')
                ),
                email_verified INTEGER NOT NULL DEFAULT 0,
                must_set_password INTEGER NOT NULL DEFAULT 0,
                created_at TEXT NOT NULL
            )
            """
        )
        user_columns = {
            row[1] for row in db.execute("PRAGMA table_info(users)").fetchall()
        }
        if "must_set_password" not in user_columns:
            db.execute(
                "ALTER TABLE users ADD COLUMN must_set_password "
                "INTEGER NOT NULL DEFAULT 0"
            )
        db.execute(
            """
            CREATE TABLE IF NOT EXISTS dockets (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                docket_number TEXT NOT NULL UNIQUE,
                created_at TEXT NOT NULL,
                docket_json TEXT NOT NULL,
                billing_status TEXT NOT NULL DEFAULT 'Pending',
                invoice_ref TEXT NOT NULL DEFAULT '',
                billable_amount TEXT,
                created_by INTEGER REFERENCES users(id),
                billing_updated_by INTEGER REFERENCES users(id),
                billing_updated_at TEXT,
                workflow_stage INTEGER NOT NULL DEFAULT 4,
                stage1_assigned_to INTEGER REFERENCES users(id),
                stage2_assigned_to INTEGER REFERENCES users(id),
                stage3_assigned_to INTEGER REFERENCES users(id),
                stage1_completed_by INTEGER REFERENCES users(id),
                stage1_completed_at TEXT,
                stage2_completed_by INTEGER REFERENCES users(id),
                stage2_completed_at TEXT,
                stage3_completed_by INTEGER REFERENCES users(id),
                stage3_completed_at TEXT
            )
            """
        )
        docket_columns = {
            row[1] for row in db.execute("PRAGMA table_info(dockets)").fetchall()
        }
        for column, definition in (
            ("created_by", "INTEGER REFERENCES users(id)"),
            ("billing_updated_by", "INTEGER REFERENCES users(id)"),
            ("billing_updated_at", "TEXT"),
            ("workflow_stage", "INTEGER NOT NULL DEFAULT 4"),
            ("stage1_assigned_to", "INTEGER REFERENCES users(id)"),
            ("stage2_assigned_to", "INTEGER REFERENCES users(id)"),
            ("stage3_assigned_to", "INTEGER REFERENCES users(id)"),
            ("stage1_completed_by", "INTEGER REFERENCES users(id)"),
            ("stage1_completed_at", "TEXT"),
            ("stage2_completed_by", "INTEGER REFERENCES users(id)"),
            ("stage2_completed_at", "TEXT"),
            ("stage3_completed_by", "INTEGER REFERENCES users(id)"),
            ("stage3_completed_at", "TEXT"),
        ):
            if column not in docket_columns:
                db.execute(
                    "ALTER TABLE dockets ADD COLUMN {} {}".format(column, definition)
                )
        db.execute(
            """
            CREATE INDEX IF NOT EXISTS dockets_owner_created
            ON dockets(created_by, created_at)
            """
        )
        db.execute(
            """
            CREATE TABLE IF NOT EXISTS action_tokens (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                purpose TEXT NOT NULL CHECK (purpose IN ('verify_email', 'reset_password')),
                token_hash TEXT NOT NULL UNIQUE,
                expires_at INTEGER NOT NULL
            )
            """
        )
        db.execute("CREATE INDEX IF NOT EXISTS action_tokens_expiry ON action_tokens(expires_at)")
        db.execute("CREATE INDEX IF NOT EXISTS dockets_stage_idx ON dockets(workflow_stage)")
        db.execute("DELETE FROM action_tokens WHERE expires_at <= ?", (int(datetime.now(timezone.utc).timestamp()),))
        existing_admin = db.execute(
            "SELECT 1 FROM users WHERE role = 'admin' LIMIT 1"
        ).fetchone()
        if not existing_admin:
            from werkzeug.security import generate_password_hash

            db.execute(
                """
                INSERT INTO users
                    (email, name, password_hash, role, status, email_verified, created_at)
                VALUES (?, ?, ?, 'admin', 'active', 1, ?)
                """,
                (
                    normalize_email(app.config["ADMIN_EMAIL"]),
                    app.config["ADMIN_NAME"],
                    generate_password_hash(app.config["ADMIN_PASSWORD"]),
                    datetime.now(timezone.utc).isoformat(timespec="seconds"),
                ),
            )
        db.commit()


def initialize_postgres_database(app):
    with closing(connect_postgres(app.config)) as db:
        with db:
            db.execute("SELECT pg_advisory_xact_lock(8675309)")
            db.execute(
                """
                CREATE TABLE IF NOT EXISTS users (
                    id BIGSERIAL PRIMARY KEY,
                    email TEXT NOT NULL,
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
                    must_set_password INTEGER NOT NULL DEFAULT 0,
                    created_at TEXT NOT NULL
                )
                """
            )
            db.execute(
                "CREATE UNIQUE INDEX IF NOT EXISTS users_email_lower_idx "
                "ON users (LOWER(email))"
            )
            db.execute(
                """
                CREATE TABLE IF NOT EXISTS dockets (
                    id BIGSERIAL PRIMARY KEY,
                    docket_number TEXT NOT NULL UNIQUE,
                    created_at TEXT NOT NULL,
                    docket_json TEXT NOT NULL,
                    billing_status TEXT NOT NULL DEFAULT 'Pending',
                    invoice_ref TEXT NOT NULL DEFAULT '',
                    billable_amount TEXT,
                    created_by BIGINT REFERENCES users(id),
                    billing_updated_by BIGINT REFERENCES users(id),
                    billing_updated_at TEXT,
                    workflow_stage INTEGER NOT NULL DEFAULT 4,
                    stage1_assigned_to BIGINT REFERENCES users(id),
                    stage2_assigned_to BIGINT REFERENCES users(id),
                    stage3_assigned_to BIGINT REFERENCES users(id),
                    stage1_completed_by BIGINT REFERENCES users(id),
                    stage1_completed_at TEXT,
                    stage2_completed_by BIGINT REFERENCES users(id),
                    stage2_completed_at TEXT,
                    stage3_completed_by BIGINT REFERENCES users(id),
                    stage3_completed_at TEXT
                )
                """
            )
            db.execute(
                """
                CREATE TABLE IF NOT EXISTS action_tokens (
                    id BIGSERIAL PRIMARY KEY,
                    user_id BIGINT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                    purpose TEXT NOT NULL CHECK (
                        purpose IN ('verify_email', 'reset_password')
                    ),
                    token_hash TEXT NOT NULL UNIQUE,
                    expires_at BIGINT NOT NULL
                )
                """
            )
            db.execute(
                """
                CREATE INDEX IF NOT EXISTS dockets_owner_created
                ON dockets(created_by, created_at)
                """
            )
            db.execute(
                "CREATE INDEX IF NOT EXISTS action_tokens_expiry "
                "ON action_tokens(expires_at)"
            )
            db.execute(
                "CREATE INDEX IF NOT EXISTS dockets_stage_idx "
                "ON dockets(workflow_stage)"
            )
            db.execute(
                "DELETE FROM action_tokens WHERE expires_at <= ?",
                (int(datetime.now(timezone.utc).timestamp()),),
            )
            existing_admin = db.execute(
                "SELECT 1 FROM users WHERE role = 'admin' LIMIT 1"
            ).fetchone()
            if not existing_admin:
                from werkzeug.security import generate_password_hash

                db.execute(
                    """
                    INSERT INTO users
                        (email, name, password_hash, role, status,
                         email_verified, created_at)
                    VALUES (?, ?, ?, 'admin', 'active', 1, ?)
                    """,
                    (
                        normalize_email(app.config["ADMIN_EMAIL"]),
                        app.config["ADMIN_NAME"],
                        generate_password_hash(app.config["ADMIN_PASSWORD"]),
                        datetime.now(timezone.utc).isoformat(timespec="seconds"),
                    ),
                )


app = create_app()
