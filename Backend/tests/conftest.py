import os
import sys
from pathlib import Path
from unittest.mock import MagicMock

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

# Ensure Backend/ is importable regardless of where pytest is invoked from.
BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

# Provide safe test defaults before importing app modules so tests do not
# depend on Backend/.env or a live MySQL instance.
os.environ["DATABASE_URL"] = (
    "mysql+pymysql://test_user:test_pass@localhost:3306/test_codevanta"
)
os.environ["APP_ENV"] = "development"
os.environ["DEBUG"] = "false"
os.environ["SQL_ECHO"] = "false"

from app.core.config import Settings  # noqa: E402
from app.main import create_app  # noqa: E402


@pytest.fixture
def test_settings() -> Settings:
    return Settings(
        APP_NAME="Codevanta",
        APP_ENV="development",
        APP_VERSION="1.0.0",
        DEBUG=False,
        SQL_ECHO=False,
        API_V1_PREFIX="/api/v1",
        CORS_ORIGINS=["http://localhost:5173"],
        DATABASE_URL="mysql+pymysql://test_user:test_pass@localhost:3306/test_codevanta",
    )


@pytest.fixture
def app(test_settings: Settings):
    application = create_app(test_settings)
    yield application
    application.dependency_overrides.clear()


@pytest.fixture
def client(app) -> TestClient:
    return TestClient(app, raise_server_exceptions=False)


@pytest.fixture
def mock_db() -> MagicMock:
    return MagicMock(spec=Session)
