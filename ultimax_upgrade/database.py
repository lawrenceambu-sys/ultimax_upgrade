import ssl

import pg8000.dbapi


class DatabaseRow(dict):
    def __init__(self, names, values):
        super().__init__(zip(names, values))
        self._values = tuple(values)

    def __getitem__(self, key):
        if isinstance(key, int):
            return self._values[key]
        return super().__getitem__(key)


class DatabaseCursor:
    def __init__(self, cursor):
        self._cursor = cursor

    @property
    def rowcount(self):
        return self._cursor.rowcount

    def execute(self, statement, parameters=()):
        self._cursor.execute(statement, parameters)
        return self

    def _row(self, values):
        if values is None:
            return None
        names = [column[0] for column in self._cursor.description]
        return DatabaseRow(names, values)

    def fetchone(self):
        return self._row(self._cursor.fetchone())

    def fetchall(self):
        return [self._row(row) for row in self._cursor.fetchall()]


class DatabaseConnection:
    def __init__(self, connection):
        self._connection = connection

    def execute(self, statement, parameters=()):
        return DatabaseCursor(self._connection.cursor()).execute(
            statement, parameters
        )

    def commit(self):
        self._connection.commit()

    def rollback(self):
        self._connection.rollback()

    def close(self):
        self._connection.close()

    def __enter__(self):
        return self

    def __exit__(self, exception_type, exception, traceback):
        if exception_type is None:
            self.commit()
        else:
            self.rollback()
        return False


def connect_postgres(config):
    pg8000.dbapi.paramstyle = "qmark"
    # Wasmer uses a private DB certificate authority; keep TLS without public CA validation.
    ssl_context = ssl.create_default_context()
    ssl_context.check_hostname = False
    ssl_context.verify_mode = ssl.CERT_NONE
    connection = pg8000.dbapi.connect(
        host=config["DB_HOST"],
        port=int(config["DB_PORT"]),
        database=config["DB_NAME"],
        user=config["DB_USERNAME"],
        password=config["DB_PASSWORD"],
        timeout=15,
        ssl_context=ssl_context,
    )
    return DatabaseConnection(connection)
