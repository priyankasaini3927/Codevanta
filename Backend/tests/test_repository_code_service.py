import base64
from dataclasses import replace
from datetime import UTC, datetime
from types import MappingProxyType

import pytest
from cryptography.fernet import Fernet
from pydantic import ValidationError
from sqlalchemy import create_engine
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

from app.core.config import Settings
from app.core.exceptions import (
    GitHubAppProviderError,
    GitHubResourceNotFoundError,
    NotFoundError,
)
from app.models.github_installation import GitHubInstallation
from app.models.repository import Repository
from app.models.user import User
from app.models.user_installation_access import UserInstallationAccess
from app.schemas.repository_code import RepositorySourceFile, SkippedRepositoryFile
from app.services.installation_service import InstallationService
from app.services.repository_code_service import (
    RepositoryCodeService,
    RepositoryFileFilterConfig,
)

COMMIT_SHA = "a" * 40
TREE_SHA = "b" * 40
BLOB_A = "c" * 40
BLOB_B = "d" * 40
BLOB_C = "e" * 40
BLOB_D = "f" * 40
BLOB_E = "1" * 40
BLOB_F = "2" * 40
BLOB_G = "3" * 40
REPOSITORY_ID = "11111111-1111-4111-8111-111111111111"
INACTIVE_REPOSITORY_ID = "22222222-2222-4222-8222-222222222222"


@pytest.fixture
def code_db() -> Session:
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    for table in (
        User.__table__,
        GitHubInstallation.__table__,
        UserInstallationAccess.__table__,
        Repository.__table__,
    ):
        table.create(engine)
    session = sessionmaker(bind=engine, expire_on_commit=False)()
    try:
        yield session
    finally:
        session.close()
        engine.dispose()


@pytest.fixture
def code_settings() -> Settings:
    return Settings(
        APP_ENV="development",
        GITHUB_APP_ID="12345",
        GITHUB_API_BASE_URL="https://api.github.com",
        TOKEN_ENCRYPTION_KEY=Fernet.generate_key().decode("utf-8"),
        DATABASE_URL="mysql+pymysql://test_user:***@localhost:3306/test_codevanta",
    )


@pytest.fixture
def code_context(code_db, code_settings):
    owner = User(id="user-a", github_user_id=1, username="alice")
    outsider = User(id="user-b", github_user_id=2, username="bob")
    installation = GitHubInstallation(
        id="installation-a",
        installation_id=777,
        account_login="octo",
        account_type="Organization",
    )
    repository = Repository(
        id=REPOSITORY_ID,
        installation_id=installation.id,
        github_repo_id=5001,
        name="demo",
        full_name="octo/demo",
        repo_url="https://github.com/octo/demo",
        default_branch="main",
        language="Python",
        is_active=True,
    )
    inactive = Repository(
        id=INACTIVE_REPOSITORY_ID,
        installation_id=installation.id,
        github_repo_id=5002,
        name="gone",
        full_name="octo/gone",
        repo_url="https://github.com/octo/gone",
        default_branch="main",
        language="Python",
        is_active=False,
    )
    code_db.add_all(
        [
            owner,
            outsider,
            installation,
            repository,
            inactive,
            UserInstallationAccess(
                id="access-a",
                user_id=owner.id,
                installation_id=installation.id,
                access_role="owner",
            ),
        ]
    )
    code_db.commit()
    return code_db, code_settings, owner, outsider, installation, repository


class FakeApiClient:
    def __init__(self, *, commit=None, tree=None, blobs=None):
        self.commit = (
            commit
            if commit is not None
            else {
                "sha": COMMIT_SHA,
                "commit": {"tree": {"sha": TREE_SHA}},
            }
        )
        self.tree = tree if tree is not None else {"tree": [], "truncated": False}
        self.blobs = blobs or {}
        self.calls: list[tuple[int, str, dict | None, bool]] = []

    def get_json(self, installation_id, path, *, params=None, allow_missing=False):
        self.calls.append((installation_id, path, params, allow_missing))
        if path.endswith(f"/commits/{COMMIT_SHA}"):
            if isinstance(self.commit, Exception):
                raise self.commit
            return self.commit
        if path.endswith(f"/git/trees/{TREE_SHA}"):
            if isinstance(self.tree, Exception):
                raise self.tree
            return self.tree
        if "/git/blobs/" in path:
            blob_sha = path.rsplit("/", 1)[-1]
            value = self.blobs.get(blob_sha)
            if isinstance(value, Exception):
                raise value
            if value is None:
                raise GitHubResourceNotFoundError()
            if isinstance(value, dict):
                payload = dict(value)
                payload.setdefault("sha", blob_sha)
                return payload
            return value
        raise AssertionError(f"unexpected path: {path}")


def blob(
    content: bytes,
    *,
    sha: str | None = None,
    size: int | None = None,
    encoding: str = "base64",
):
    payload = {
        "size": len(content) if size is None else size,
        "encoding": encoding,
        "content": base64.b64encode(content).decode("ascii"),
    }
    if sha is not None:
        payload["sha"] = sha
    return payload


def tree_entry(
    path: str,
    sha: str,
    size: int,
    *,
    entry_type: str = "blob",
    mode: str = "100644",
):
    return {"path": path, "type": entry_type, "sha": sha, "size": size, "mode": mode}


def make_service(code_context, client, *, file_filter=None):
    db, settings, _, _, _, _ = code_context
    return RepositoryCodeService(
        db,
        settings,
        api_client=client,
        installation_service=InstallationService(db, settings),
        file_filter=file_filter,
    )


def retrieve(
    code_context,
    client,
    *,
    repository_id=REPOSITORY_ID,
    sha=COMMIT_SHA,
    file_filter=None,
):
    _, _, user, _, _, _ = code_context
    return make_service(
        code_context, client, file_filter=file_filter
    ).retrieve_repository_code(user, 777, repository_id, sha)


def blob_calls(client):
    return [call for call in client.calls if "/git/blobs/" in call[1]]


def test_successful_retrieval_returns_structured_commit_pinned_files(
    code_context,
) -> None:
    source = b"def add(a, b):\n    return a + b\n"
    stub = b"def add(a: int, b: int) -> int: ...\n"
    client = FakeApiClient(
        tree={
            "tree": [
                tree_entry("pkg/app.py", BLOB_A, len(source)),
                tree_entry("typing/app.pyi", BLOB_B, len(stub)),
                tree_entry("docs/readme.txt", BLOB_C, 5),
                tree_entry("venv/lib/dep.py", BLOB_D, 3),
                tree_entry("generated/schema_pb2.py", BLOB_E, 3),
                tree_entry("root_pb2.py", BLOB_E, 3),
                tree_entry("build", BLOB_F, 0, entry_type="tree", mode="040000"),
            ],
            "truncated": False,
        },
        blobs={BLOB_A: blob(source), BLOB_B: blob(stub)},
    )

    result = retrieve(code_context, client)

    assert result.repository_id == REPOSITORY_ID
    assert result.github_repo_id == 5001
    assert result.repository_name == "demo"
    assert result.commit_sha == COMMIT_SHA
    assert result.total_tree_entries == 7
    assert result.selected_file_count == 2
    assert result.retrieved_file_count == 2
    assert [item.file_path for item in result.files] == ["pkg/app.py", "typing/app.pyi"]
    app_file = result.files[0]
    assert app_file.file_name == "app.py"
    assert app_file.file_extension == ".py"
    assert app_file.detected_language == "Python"
    assert app_file.file_size == len(source)
    assert app_file.source_content == source.decode("utf-8")
    assert app_file.directory_hierarchy == ["pkg"]
    assert result.files[1].file_extension == ".pyi"
    assert {item.reason for item in result.skipped_files} == {
        "unsupported_file",
        "excluded_directory",
        "generated_file",
        "not_a_source_file",
    }
    assert client.calls[0][1] == f"/repos/octo/demo/commits/{COMMIT_SHA}"
    assert client.calls[1] == (
        777,
        f"/repos/octo/demo/git/trees/{TREE_SHA}",
        {"recursive": "1"},
        False,
    )
    assert all(call[3] is True for call in blob_calls(client))


def test_empty_file_is_retrieved_as_empty_string(code_context) -> None:
    client = FakeApiClient(
        tree={"tree": [tree_entry("empty.py", BLOB_A, 0)], "truncated": False},
        blobs={BLOB_A: blob(b"")},
    )

    result = retrieve(code_context, client)

    assert result.retrieved_file_count == 1
    assert result.files[0].source_content == ""
    assert result.files[0].file_size == 0


def test_oversized_file_is_skipped_before_blob_request(code_context) -> None:
    client = FakeApiClient(
        tree={
            "tree": [
                tree_entry("ok.py", BLOB_A, 2),
                tree_entry("large.py", BLOB_B, 100),
            ],
            "truncated": False,
        },
        blobs={
            BLOB_A: blob(b"ok"),
            BLOB_B: blob(b"x" * 100),
        },
    )

    result = retrieve(
        code_context, client, file_filter=RepositoryFileFilterConfig(max_file_bytes=10)
    )

    assert [item.file_path for item in result.files] == ["ok.py"]
    assert {item.file_path: item.reason for item in result.skipped_files} == {
        "large.py": "oversized_file"
    }
    assert [call[1].rsplit("/", 1)[-1] for call in blob_calls(client)] == [BLOB_A]


def test_missing_file_is_skipped_without_failing(code_context) -> None:
    client = FakeApiClient(
        tree={
            "tree": [
                tree_entry("ok.py", BLOB_A, 2),
                tree_entry("missing.py", BLOB_B, 2),
            ],
            "truncated": False,
        },
        blobs={BLOB_A: blob(b"ok")},
    )

    result = retrieve(code_context, client)

    assert [item.file_path for item in result.files] == ["ok.py"]
    assert {item.file_path: item.reason for item in result.skipped_files} == {
        "missing.py": "file_unavailable"
    }


def test_provider_wide_blob_failure_is_not_converted_to_file_skip(code_context) -> None:
    client = FakeApiClient(
        tree={"tree": [tree_entry("a.py", BLOB_A, 1)], "truncated": False},
        blobs={BLOB_A: GitHubAppProviderError()},
    )

    with pytest.raises(GitHubAppProviderError):
        retrieve(code_context, client)


def test_blob_fetch_attempts_are_bounded_even_when_every_fetch_fails(
    code_context,
) -> None:
    client = FakeApiClient(
        tree={
            "tree": [
                tree_entry("first.py", BLOB_A, 1),
                tree_entry("second.py", BLOB_B, 1),
                tree_entry("third.py", BLOB_C, 1),
            ],
            "truncated": False,
        },
        blobs={
            BLOB_A: GitHubResourceNotFoundError(),
            BLOB_B: GitHubResourceNotFoundError(),
            BLOB_C: GitHubResourceNotFoundError(),
        },
    )

    result = retrieve(
        code_context, client, file_filter=RepositoryFileFilterConfig(max_files=1)
    )

    assert result.files == []
    assert len(blob_calls(client)) == 1
    assert [item.reason for item in result.skipped_files] == [
        "file_unavailable",
        "file_limit_exceeded",
        "file_limit_exceeded",
    ]


def test_regular_blob_modes_are_accepted(code_context) -> None:
    client = FakeApiClient(
        tree={
            "tree": [
                tree_entry("readable.py", BLOB_A, 1, mode="100644"),
                tree_entry("executable.py", BLOB_B, 1, mode="100755"),
            ],
            "truncated": False,
        },
        blobs={BLOB_A: blob(b"a"), BLOB_B: blob(b"b")},
    )

    result = retrieve(code_context, client)

    assert [item.file_path for item in result.files] == ["readable.py", "executable.py"]


def test_symlink_submodule_and_invalid_modes_are_skipped(code_context) -> None:
    missing_mode = tree_entry("missing-mode.py", BLOB_A, 1)
    del missing_mode["mode"]
    cases = [
        (tree_entry("link.py", BLOB_A, 1, mode="120000"), "symlink"),
        (
            tree_entry("module.py", BLOB_A, 1, entry_type="commit", mode="160000"),
            "submodule",
        ),
        (missing_mode, "invalid_tree_entry"),
        (tree_entry("unexpected.py", BLOB_A, 1, mode="100600"), "invalid_tree_entry"),
    ]
    for entry, expected_reason in cases:
        client = FakeApiClient(tree={"tree": [entry], "truncated": False})
        result = retrieve(code_context, client)
        assert result.skipped_files == [
            SkippedRepositoryFile(file_path=entry["path"], reason=expected_reason)
        ]
        assert blob_calls(client) == []


def test_blob_sha_mismatch_is_rejected(code_context) -> None:
    client = FakeApiClient(
        tree={"tree": [tree_entry("a.py", BLOB_A, 1)], "truncated": False},
        blobs={BLOB_A: blob(b"a", sha="9" * 40)},
    )

    result = retrieve(code_context, client)

    assert result.files == []
    assert result.skipped_files == [
        SkippedRepositoryFile(file_path="a.py", reason="blob_sha_mismatch")
    ]


def test_malformed_commit_and_tree_shas_become_provider_errors(code_context) -> None:
    malformed_commit = FakeApiClient(
        commit={"sha": "not-a-sha", "commit": {"tree": {"sha": TREE_SHA}}}
    )
    with pytest.raises(GitHubAppProviderError):
        retrieve(code_context, malformed_commit)

    malformed_tree = FakeApiClient(
        commit={"sha": COMMIT_SHA, "commit": {"tree": {"sha": "not-a-sha"}}}
    )
    with pytest.raises(GitHubAppProviderError):
        retrieve(code_context, malformed_tree)


def test_cumulative_source_byte_limit_is_enforced(code_context) -> None:
    client = FakeApiClient(
        tree={
            "tree": [
                tree_entry("first.py", BLOB_A, 5),
                tree_entry("second.py", BLOB_B, 6),
            ],
            "truncated": False,
        },
        blobs={BLOB_A: blob(b"first"), BLOB_B: blob(b"second")},
    )
    config = RepositoryFileFilterConfig(max_total_source_bytes=5)

    result = retrieve(code_context, client, file_filter=config)

    assert [item.file_path for item in result.files] == ["first.py"]
    assert result.skipped_files == [
        SkippedRepositoryFile(file_path="second.py", reason="total_size_limit_exceeded")
    ]
    assert [call[1].rsplit("/", 1)[-1] for call in blob_calls(client)] == [BLOB_A]


def test_missing_truncated_field_fails_closed(code_context) -> None:
    client = FakeApiClient(tree={"tree": []})

    with pytest.raises(GitHubAppProviderError):
        retrieve(code_context, client)


def test_non_utf8_binary_bad_encoding_and_control_characters_are_skipped(
    code_context,
) -> None:
    client = FakeApiClient(
        tree={
            "tree": [
                tree_entry("binary.py", BLOB_A, 2),
                tree_entry("nul.py", BLOB_B, 2),
                tree_entry("wrong.py", BLOB_C, 2),
                tree_entry("control.py", BLOB_D, 9),
            ],
            "truncated": False,
        },
        blobs={
            BLOB_A: blob(b"\xff\xfe"),
            BLOB_B: blob(b"\x00x"),
            BLOB_C: blob(b"ok", encoding="utf-8"),
            BLOB_D: blob(b"print(1)\x07"),
        },
    )

    result = retrieve(code_context, client)

    assert result.files == []
    assert {item.file_path: item.reason for item in result.skipped_files} == {
        "binary.py": "non_utf8_content",
        "nul.py": "binary_content",
        "wrong.py": "unsupported_encoding",
        "control.py": "binary_content",
    }


def test_generated_file_patterns_are_excluded(code_context) -> None:
    client = FakeApiClient(
        tree={
            "tree": [
                tree_entry("schema_pb2.pyi", BLOB_A, 1),
                tree_entry("module_generated.py", BLOB_B, 1),
                tree_entry("generated_output.py", BLOB_C, 1),
                tree_entry("normal.py", BLOB_D, 1),
            ],
            "truncated": False,
        },
        blobs={BLOB_D: blob(b"x")},
    )

    result = retrieve(code_context, client)

    assert [item.file_path for item in result.files] == ["normal.py"]
    assert {item.file_path: item.reason for item in result.skipped_files} == {
        "schema_pb2.pyi": "generated_file",
        "module_generated.py": "generated_file",
        "generated_output.py": "generated_file",
    }


def test_overlong_path_is_skipped_before_blob_request(code_context) -> None:
    path = "/".join(["segment"] * 500) + ".py"
    client = FakeApiClient(
        tree={"tree": [tree_entry(path, BLOB_A, 1)], "truncated": False},
        blobs={BLOB_A: blob(b"a")},
    )

    result = retrieve(
        code_context,
        client,
        file_filter=RepositoryFileFilterConfig(max_path_length=64),
    )

    assert result.files == []
    assert result.skipped_files[0].reason == "invalid_tree_entry"
    assert blob_calls(client) == []


def test_configured_extensions_use_configured_language(code_context) -> None:
    client = FakeApiClient(
        tree={"tree": [tree_entry("notes.md", BLOB_A, 4)], "truncated": False},
        blobs={BLOB_A: blob(b"note")},
    )
    config = replace(
        RepositoryFileFilterConfig(),
        included_extensions=frozenset({".md"}),
        language_by_extension=MappingProxyType({".md": "Markdown"}),
    )

    result = retrieve(code_context, client, file_filter=config)

    assert result.files[0].file_extension == ".md"
    assert result.files[0].detected_language == "Markdown"


def test_extension_without_language_mapping_is_rejected() -> None:
    with pytest.raises(ValueError):
        replace(
            RepositoryFileFilterConfig(),
            included_extensions=frozenset({".md"}),
        )


def test_non_canonical_repository_id_is_rejected_before_github_calls(
    code_context,
) -> None:
    client = FakeApiClient()

    with pytest.raises(ValueError):
        retrieve(code_context, client, repository_id="repo-a")

    assert client.calls == []


def test_suspended_installation_is_rejected_before_github_calls(code_context) -> None:
    db, _, _, _, installation, _ = code_context
    installation.suspended_at = datetime.now(UTC)
    db.commit()
    client = FakeApiClient()

    with pytest.raises(NotFoundError):
        retrieve(code_context, client)

    assert client.calls == []


def test_source_content_is_not_logged(code_context, caplog) -> None:
    marker = "SUPER_SECRET_SOURCE_MARKER"
    client = FakeApiClient(
        tree={"tree": [tree_entry("a.py", BLOB_A, len(marker))], "truncated": False},
        blobs={BLOB_A: blob(marker.encode("utf-8"))},
    )

    retrieve(code_context, client)

    assert marker not in caplog.text


def test_repository_schemas_reject_coercion_and_invalid_values() -> None:
    valid = {
        "repository_id": REPOSITORY_ID,
        "github_repo_id": 5001,
        "repository_name": "demo",
        "commit_sha": COMMIT_SHA,
        "file_path": "pkg/app.py",
        "file_name": "app.py",
        "file_extension": ".py",
        "detected_language": "Python",
        "file_size": 1,
        "source_content": "x",
        "directory_hierarchy": ["pkg"],
    }

    assert RepositorySourceFile(**valid).repository_id == REPOSITORY_ID
    with pytest.raises(ValidationError):
        RepositorySourceFile(**{**valid, "file_size": 1.0})
    with pytest.raises(ValidationError):
        RepositorySourceFile(**{**valid, "commit_sha": "main"})
    with pytest.raises(ValidationError):
        RepositorySourceFile(**{**valid, "repository_id": "repo-a"})
    with pytest.raises(ValidationError):
        RepositorySourceFile(**{**valid, "extra": "unexpected"})


def test_commit_sha_mismatch_is_rejected(code_context) -> None:
    client = FakeApiClient(
        commit={"sha": "9" * 40, "commit": {"tree": {"sha": TREE_SHA}}}
    )

    with pytest.raises(GitHubAppProviderError):
        retrieve(code_context, client)


def test_invalid_commit_sha_is_rejected_before_github_calls(code_context) -> None:
    client = FakeApiClient()

    with pytest.raises(ValueError):
        retrieve(code_context, client, sha="main")
    assert client.calls == []


def test_github_api_commit_and_tree_failures_propagate_safely(code_context) -> None:
    commit_client = FakeApiClient(commit=GitHubAppProviderError())
    with pytest.raises(GitHubAppProviderError):
        retrieve(code_context, commit_client)

    tree_client = FakeApiClient(tree=GitHubAppProviderError())
    with pytest.raises(GitHubAppProviderError):
        retrieve(code_context, tree_client)


def test_invalid_repository_access_is_rejected_before_github_calls(
    code_context,
) -> None:
    _, _, _, outsider, _, _ = code_context
    client = FakeApiClient()

    with pytest.raises(NotFoundError):
        make_service(code_context, client).retrieve_repository_code(
            outsider, 777, REPOSITORY_ID, COMMIT_SHA
        )
    with pytest.raises(NotFoundError):
        retrieve(code_context, client, repository_id=INACTIVE_REPOSITORY_ID)
    assert client.calls == []


def test_truncated_tree_is_rejected(code_context) -> None:
    client = FakeApiClient(
        tree={"tree": [tree_entry("a.py", BLOB_A, 1)], "truncated": True}
    )

    with pytest.raises(GitHubAppProviderError):
        retrieve(code_context, client)


def test_file_limit_skips_remaining_files(code_context) -> None:
    client = FakeApiClient(
        tree={
            "tree": [
                tree_entry("first.py", BLOB_A, 1),
                tree_entry("second.py", BLOB_B, 1),
            ],
            "truncated": False,
        },
        blobs={BLOB_A: blob(b"a"), BLOB_B: blob(b"b")},
    )

    result = retrieve(
        code_context, client, file_filter=RepositoryFileFilterConfig(max_files=1)
    )

    assert [item.file_path for item in result.files] == ["first.py"]
    assert result.skipped_files == [
        SkippedRepositoryFile(file_path="second.py", reason="file_limit_exceeded")
    ]
    assert result.selected_file_count == 2
    assert result.retrieved_file_count == 1
