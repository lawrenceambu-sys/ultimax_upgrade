import argparse
import os
import sqlite3
from contextlib import closing
from pathlib import Path

from database import connect_postgres


TABLES = ("users", "dockets", "action_tokens")


def postgres_config():
    keys = ("DB_HOST", "DB_PORT", "DB_NAME", "DB_USERNAME", "DB_PASSWORD")
    config = {key: os.environ.get(key, "") for key in keys}
    missing = [key for key, value in config.items() if not value]
    if missing:
        raise RuntimeError(
            "Missing PostgreSQL environment variables: {}".format(
                ", ".join(missing)
            )
        )
    return config


def migrate(source_path):
    source_path = Path(source_path).resolve()
    if not source_path.is_file():
        raise RuntimeError("SQLite source file does not exist: {}".format(source_path))

    with closing(
        sqlite3.connect(source_path.as_uri() + "?mode=ro", uri=True)
    ) as source:
        source.row_factory = sqlite3.Row
        source_tables = {
            row["name"]
            for row in source.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table'"
            )
        }
        missing = {"users", "dockets"} - source_tables
        if missing:
            raise RuntimeError(
                "SQLite source is missing required tables: {}".format(
                    ", ".join(sorted(missing))
                )
            )

        with closing(connect_postgres(postgres_config())) as target:
            with target:
                docket_count = target.execute(
                    "SELECT COUNT(*) FROM dockets"
                ).fetchone()[0]
                token_count = target.execute(
                    "SELECT COUNT(*) FROM action_tokens"
                ).fetchone()[0]
                users = target.execute(
                    "SELECT id, role FROM users ORDER BY id"
                ).fetchall()
                if (
                    docket_count
                    or token_count
                    or len(users) > 1
                    or (users and users[0]["role"] != "admin")
                ):
                    raise RuntimeError(
                        "Target PostgreSQL database is not empty. "
                        "Migration stopped without changing it."
                    )

                target.execute("DELETE FROM action_tokens")
                target.execute("DELETE FROM dockets")
                target.execute("DELETE FROM users")

                copied = {}
                for table in TABLES:
                    if table not in source_tables:
                        copied[table] = 0
                        continue

                    source_columns = [
                        row["name"]
                        for row in source.execute(
                            "PRAGMA table_info({})".format(table)
                        )
                    ]
                    target_columns = {
                        row["column_name"]
                        for row in target.execute(
                            """
                            SELECT column_name FROM information_schema.columns
                            WHERE table_schema = 'public' AND table_name = ?
                            """,
                            (table,),
                        ).fetchall()
                    }
                    unsupported = set(source_columns) - target_columns
                    if unsupported:
                        raise RuntimeError(
                            "Target table {} is missing columns: {}".format(
                                table, ", ".join(sorted(unsupported))
                            )
                        )

                    placeholders = ", ".join("?" for _ in source_columns)
                    columns = ", ".join(source_columns)
                    statement = "INSERT INTO {} ({}) VALUES ({})".format(
                        table, columns, placeholders
                    )
                    rows = source.execute(
                        "SELECT {} FROM {} ORDER BY id".format(columns, table)
                    )
                    count = 0
                    for row in rows:
                        target.execute(
                            statement,
                            tuple(row[column] for column in source_columns),
                        )
                        count += 1
                    copied[table] = count

                for table in TABLES:
                    target.execute(
                        "SELECT setval(pg_get_serial_sequence(?, 'id'), "
                        "COALESCE((SELECT MAX(id) FROM {}), 1), "
                        "EXISTS(SELECT 1 FROM {}))".format(table, table),
                        (table,),
                    )

    return copied


def main():
    parser = argparse.ArgumentParser(
        description="Copy the ULTIMAX SQLite data into an empty Wasmer PostgreSQL database."
    )
    parser.add_argument("sqlite_file", help="Path to a backed-up dockets.sqlite3 file")
    args = parser.parse_args()
    try:
        copied = migrate(args.sqlite_file)
    except (OSError, RuntimeError, sqlite3.Error) as error:
        parser.error(str(error))
    for table in TABLES:
        print("{}: {} rows copied".format(table, copied[table]))


if __name__ == "__main__":
    main()
