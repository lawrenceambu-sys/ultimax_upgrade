# Validation and release notes

## Source and assumptions
- Latest uploaded auth and operational HTML templates and auth.css were accessible and used.
- The exact Dec 9 backend, original editor, tests and deployment files could not be materialized (403). Closely matching Nov 27 Library versions of app.py, original editor, test_app.py, seed_demo_data.py and README were recovered and used. The upgraded backend is not an exact merge of the inaccessible latest files. New deployment files were authored for this package. No production database or credentials were included.
- Local development and Docker default to SQLite. Wasmer Edge configuration uses its managed PostgreSQL capability and native sendmail integration. No changes were made to the live Wasmer account or deployment.

## Verified locally
- `python -m unittest -v test_app test_upgrade` passed after adding PostgreSQL support, Wasmer sendmail delivery, and SQLite-to-PostgreSQL migration support.
- The tests exercise SQLite routes and mocked sendmail behavior. A live PostgreSQL connection, Wasmer deployment, Wasmer outbound email, and migration from the production database have not been verified.

## Pending before production
- Before deploying, rotate secrets previously present in the Wasmer build output; configure replacement `SECRET_KEY`, `ADMIN_EMAIL`, and `ADMIN_PASSWORD` as runtime secrets.
- Confirm the Wasmer account plan supports managed PostgreSQL and outbound email. Deploy with `app.yaml`, verify `/healthz`, and test invitations, password reset and restart behavior.
- Back up the current SQLite database and verify the source copy before running `migrate_sqlite_to_postgres.py`. Check record counts, access boundaries, the full three-user workflow and restore procedures.
- The separate Render/Docker configuration still needs acceptance testing against a single-instance persistent SQLite disk. No claims of production acceptance or formal security review are made.

Dashboard preview (separate PNG) uses fictional data, not actual business records.
