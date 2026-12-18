import os

import pytest


@pytest.fixture(scope="session", autouse=True)
def schema():
    """When a database is given, make sure the tables and audit triggers exist before any test."""
    if os.environ.get("DATABASE_URL"):
        pytest.importorskip("psycopg")
        import app

        app.create_schema()
