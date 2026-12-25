from __future__ import annotations

import pytest

from app.core.exceptions import (
    GitHubAppConfigurationError,
    GitHubAppProviderError,
    GitHubResourceNotFoundError,
)
from app.core.repository_metadata import (
    InvalidRepositoryMetadataError,
    validate_git_branch_name,
)
from app.worker.errors import RetryableJobError, TerminalJobError
from app.worker.repo_snapshot_ref_resolver import (
    REPO_SNAPSHOT_PROVIDER_UNAVAILABLE_CODE,
    REPO_SNAPSHOT_REF_UNAVAILABLE_CODE,
    REPO_SNAPSHOT_RESOLUTION_MESSAGE,
    resolve_repository_default_branch_head,
)

INSTALLATION_API_ID = 777
FULL_NAME = "octo/demo"
SHA = "A" * 40
CANONICAL_SHA = "a" * 40


class FakeApiClient:
    def __init__(self, *, response=None, error=None):
        self.response = response
        self.error = error
        self.calls: list[tuple[int, str, bool]] = []

    def get_json(self, installation_id, path, *, params=None, allow_missing=False):
        self.calls.append((installation_id, path, allow_missing))
        if self.error is not None:
            raise self.error
        return self.response


def _assert_terminal_ref_unavailable(
    exc_info: pytest.ExceptionInfo[BaseException],
) -> None:
    err = exc_info.value
    assert isinstance(err, TerminalJobError)
    assert err.code == REPO_SNAPSHOT_REF_UNAVAILABLE_CODE
    assert err.message == REPO_SNAPSHOT_RESOLUTION_MESSAGE


def _assert_retryable_provider_unavailable(
    exc_info: pytest.ExceptionInfo[BaseException],
) -> None:
    err = exc_info.value
    assert isinstance(err, RetryableJobError)
    assert err.code == REPO_SNAPSHOT_PROVIDER_UNAVAILABLE_CODE
    assert err.message == REPO_SNAPSHOT_RESOLUTION_MESSAGE


def _ref_payload(
    *, ref: str = "refs/heads/main", sha: str = SHA, obj_type: str = "commit"
):
    return {"ref": ref, "object": {"sha": sha, "type": obj_type}}


# --- Branch validator ---


@pytest.mark.parametrize(
    "name",
    [
        "main",
        "master",
        "release/v1",
        "feature_x",
        "A-b.C",
        "fix/issue-123",
        "a/b/c-d_e.f",
        "v1.2.3",
        "ünicode",
        "ሴ/branch",
        "a" * 255,
        "a/b/" + "c" * 251,  # 255 bytes total, nested
    ],
)
def test_validate_git_branch_name_accepts_valid_names(name: str) -> None:
    assert validate_git_branch_name(name) == name


def test_validate_git_branch_name_accepts_unicode_within_byte_limit() -> None:
    name = "fíx/naïve"  # multibyte but under 255 bytes
    assert validate_git_branch_name(name) == name


def test_validate_git_branch_name_accepts_exact_255_utf8_byte_boundary() -> None:
    # 'é' is 2 bytes in UTF-8.
    name = "a" * 253 + "é"  # 253 + 2 = 255 bytes
    assert len(name.encode("utf-8")) == 255
    assert validate_git_branch_name(name) == name


def test_validate_git_branch_name_rejects_over_255_utf8_bytes() -> None:
    name = "a" * 254 + "é"  # 254 + 2 = 256 bytes
    assert len(name.encode("utf-8")) == 256
    with pytest.raises(InvalidRepositoryMetadataError):
        validate_git_branch_name(name)


@pytest.mark.parametrize(
    "name",
    [
        None,
        123,
        b"main",
        "",
        " ",
        "main branch",
        "main\tbranch",
        "main\nbranch",
        "main\rbranch",
        "main\u00a0branch",
        "main/ feature",
        " leading",
        "trailing ",
    ],
)
def test_validate_git_branch_name_rejects_none_non_string_empty_whitespace_controls(
    name: object,
) -> None:
    with pytest.raises(InvalidRepositoryMetadataError):
        validate_git_branch_name(name)


@pytest.mark.parametrize(
    "name",
    [
        "/main",
        "main/",
        "/main/",
        "feature//x",
        "a//b//c",
    ],
)
def test_validate_git_branch_name_rejects_bad_slashes(name: str) -> None:
    with pytest.raises(InvalidRepositoryMetadataError):
        validate_git_branch_name(name)


@pytest.mark.parametrize(
    "name",
    [
        ".",
        "..",
        ".hidden",
        "foo/.hidden/bar",
        "foo/./bar",
        "foo/../bar",
        "foo/bar/.",
        "foo/bar/..",
        "trailing.",
        "foo/trailing./bar",
        "foo.lock",
        "foo/bar.lock",
        "foo.lock/bar",
        "foo/bar.lock/baz",
        "feature.lock",
        "feature.LOCK",
        "feature.Lock",
        "release/v1.LocK",
    ],
)
def test_validate_git_branch_name_rejects_dot_and_lock_components(name: str) -> None:
    with pytest.raises(InvalidRepositoryMetadataError):
        validate_git_branch_name(name)


@pytest.mark.parametrize(
    "name",
    [
        "bad~name",
        "bad^name",
        "bad:name",
        "bad?name",
        "bad*name",
        "bad[name",
        "bad\\name",
        "bad@{name",
        "@",
        "name@{1}",
    ],
)
def test_validate_git_branch_name_rejects_forbidden_chars_and_at_forms(
    name: str,
) -> None:
    with pytest.raises(InvalidRepositoryMetadataError):
        validate_git_branch_name(name)


@pytest.mark.parametrize("name", ["refs/heads/main", "refs/heads/feature/x"])
def test_validate_git_branch_name_rejects_refs_heads_prefix(name: str) -> None:
    with pytest.raises(InvalidRepositoryMetadataError):
        validate_git_branch_name(name)


def test_validate_git_branch_name_rejects_control_characters() -> None:
    with pytest.raises(InvalidRepositoryMetadataError):
        validate_git_branch_name("main\x00")
    with pytest.raises(InvalidRepositoryMetadataError):
        validate_git_branch_name("main\x7f")


def test_validate_git_branch_name_returns_value_unchanged() -> None:
    name = "Feature/Ünicode.Branch"
    assert validate_git_branch_name(name) is name


def test_validate_git_branch_name_rejects_lone_surrogates() -> None:
    for name in ("\ud800", "\udfff"):
        with pytest.raises(InvalidRepositoryMetadataError) as exc_info:
            validate_git_branch_name(name)
        assert str(exc_info.value) == "Invalid repository branch name."


# --- Resolver success path ---


def test_resolve_returns_canonical_lowercase_sha() -> None:
    client = FakeApiClient(response=_ref_payload(sha=SHA))

    result = resolve_repository_default_branch_head(
        api_client=client,
        installation_api_id=INSTALLATION_API_ID,
        repository_full_name=FULL_NAME,
        default_branch="main",
    )

    assert result == CANONICAL_SHA
    assert client.calls == [
        (INSTALLATION_API_ID, "/repos/octo/demo/git/ref/heads/main", True)
    ]


def test_resolve_preserves_slash_and_encodes_branch_segments() -> None:
    client = FakeApiClient(response=_ref_payload(ref="refs/heads/release/v1.2.3"))

    result = resolve_repository_default_branch_head(
        api_client=client,
        installation_api_id=INSTALLATION_API_ID,
        repository_full_name="octo/demo",
        default_branch="release/v1.2.3",
    )

    assert result == CANONICAL_SHA
    assert client.calls[0][1] == "/repos/octo/demo/git/ref/heads/release/v1.2.3"


def test_resolve_encodes_owner_repo_and_unicode_branch() -> None:
    client = FakeApiClient(response=_ref_payload(ref="refs/heads/fix/naïve"))

    resolve_repository_default_branch_head(
        api_client=client,
        installation_api_id=INSTALLATION_API_ID,
        repository_full_name="octo-owner/demo.repo",
        default_branch="fix/naïve",
    )

    path = client.calls[0][1]
    assert path == "/repos/octo-owner/demo.repo/git/ref/heads/fix/na%C3%AFve"


# --- Resolver validation / no HTTP call on bad input ---


@pytest.mark.parametrize(
    "bad_branch",
    [None, "", "refs/heads/main", "bad..name", "bad name"],
    ids=["none", "empty", "prefixed", "dotdot", "space"],
)
def test_invalid_branch_is_terminal_without_http_call(bad_branch: object) -> None:
    client = FakeApiClient(response=_ref_payload())

    with pytest.raises(TerminalJobError) as exc_info:
        resolve_repository_default_branch_head(
            api_client=client,
            installation_api_id=INSTALLATION_API_ID,
            repository_full_name=FULL_NAME,
            default_branch=bad_branch,
        )

    _assert_terminal_ref_unavailable(exc_info)
    assert client.calls == []


def test_lone_surrogate_branch_is_terminal_without_http_call() -> None:
    for bad_branch in ("\ud800", "\udfff"):
        client = FakeApiClient(response=_ref_payload())

        with pytest.raises(TerminalJobError) as exc_info:
            resolve_repository_default_branch_head(
                api_client=client,
                installation_api_id=INSTALLATION_API_ID,
                repository_full_name=FULL_NAME,
                default_branch=bad_branch,
            )

        _assert_terminal_ref_unavailable(exc_info)
        assert client.calls == []


@pytest.mark.parametrize(
    "bad_name", [None, "", "octo", "octo/demo/extra", "octo/../demo", "bad owner/demo"]
)
def test_invalid_repository_full_name_is_terminal_without_http_call(
    bad_name: object,
) -> None:
    client = FakeApiClient(response=_ref_payload())

    with pytest.raises(TerminalJobError) as exc_info:
        resolve_repository_default_branch_head(
            api_client=client,
            installation_api_id=INSTALLATION_API_ID,
            repository_full_name=bad_name,  # type: ignore[arg-type]
            default_branch="main",
        )

    _assert_terminal_ref_unavailable(exc_info)
    assert client.calls == []


def test_invalid_installation_id_is_terminal_without_http_call() -> None:
    client = FakeApiClient(response=_ref_payload())

    with pytest.raises(TerminalJobError) as exc_info:
        resolve_repository_default_branch_head(
            api_client=client,
            installation_api_id=0,
            repository_full_name=FULL_NAME,
            default_branch="main",
        )

    _assert_terminal_ref_unavailable(exc_info)
    assert client.calls == []


def test_invalid_api_client_is_terminal_without_call() -> None:
    with pytest.raises(TerminalJobError) as exc_info:
        resolve_repository_default_branch_head(
            api_client=object(),  # type: ignore[arg-type]
            installation_api_id=INSTALLATION_API_ID,
            repository_full_name=FULL_NAME,
            default_branch="main",
        )
    _assert_terminal_ref_unavailable(exc_info)


# --- Response validation ---


def test_exact_ref_mismatch_is_rejected_as_retryable() -> None:
    client = FakeApiClient(response=_ref_payload(ref="refs/heads/other"))

    with pytest.raises(RetryableJobError) as exc_info:
        resolve_repository_default_branch_head(
            api_client=client,
            installation_api_id=INSTALLATION_API_ID,
            repository_full_name=FULL_NAME,
            default_branch="main",
        )

    _assert_retryable_provider_unavailable(exc_info)


def test_wrong_object_type_is_rejected() -> None:
    client = FakeApiClient(response=_ref_payload(obj_type="tag"))

    with pytest.raises(RetryableJobError) as exc_info:
        resolve_repository_default_branch_head(
            api_client=client,
            installation_api_id=INSTALLATION_API_ID,
            repository_full_name=FULL_NAME,
            default_branch="main",
        )

    _assert_retryable_provider_unavailable(exc_info)


@pytest.mark.parametrize(
    "payload",
    [
        None,
        [],
        "not-a-dict",
        {},
        {"ref": "refs/heads/main"},
        {"ref": "refs/heads/main", "object": "nope"},
        {"ref": "refs/heads/main", "object": {}},
        {"ref": "refs/heads/main", "object": {"type": "commit"}},
        {"ref": "refs/heads/main", "object": {"sha": SHA}},
        {"ref": "refs/heads/main", "object": {"type": "commit", "sha": "not-a-sha"}},
        {"ref": "refs/heads/main", "object": {"type": "commit", "sha": 123}},
        {"ref": 123, "object": {"type": "commit", "sha": SHA}},
    ],
)
def test_malformed_or_missing_response_fields_rejected(payload: object) -> None:
    client = FakeApiClient(response=payload)

    with pytest.raises(RetryableJobError) as exc_info:
        resolve_repository_default_branch_head(
            api_client=client,
            installation_api_id=INSTALLATION_API_ID,
            repository_full_name=FULL_NAME,
            default_branch="main",
        )

    _assert_retryable_provider_unavailable(exc_info)


def test_invalid_sha_is_rejected() -> None:
    client = FakeApiClient(response=_ref_payload(sha="zzzz"))

    with pytest.raises(RetryableJobError) as exc_info:
        resolve_repository_default_branch_head(
            api_client=client,
            installation_api_id=INSTALLATION_API_ID,
            repository_full_name=FULL_NAME,
            default_branch="main",
        )

    _assert_retryable_provider_unavailable(exc_info)


# --- Error mapping ---


def test_404_missing_ref_maps_to_terminal_ref_unavailable() -> None:
    client = FakeApiClient(error=GitHubResourceNotFoundError())

    with pytest.raises(TerminalJobError) as exc_info:
        resolve_repository_default_branch_head(
            api_client=client,
            installation_api_id=INSTALLATION_API_ID,
            repository_full_name=FULL_NAME,
            default_branch="main",
        )

    _assert_terminal_ref_unavailable(exc_info)


def test_provider_transient_error_maps_to_retryable_provider_unavailable() -> None:
    client = FakeApiClient(error=GitHubAppProviderError("boom"))

    with pytest.raises(RetryableJobError) as exc_info:
        resolve_repository_default_branch_head(
            api_client=client,
            installation_api_id=INSTALLATION_API_ID,
            repository_full_name=FULL_NAME,
            default_branch="main",
        )

    _assert_retryable_provider_unavailable(exc_info)


def test_configuration_error_is_not_classified_as_retryable_provider_unavailable() -> (
    None
):
    client = FakeApiClient(error=GitHubAppConfigurationError("bad config"))

    with pytest.raises(GitHubAppConfigurationError):
        resolve_repository_default_branch_head(
            api_client=client,
            installation_api_id=INSTALLATION_API_ID,
            repository_full_name=FULL_NAME,
            default_branch="main",
        )


def test_errors_do_not_leak_sensitive_values() -> None:
    sensitive_branch = "main"
    sensitive_repo = "octo/private-repo"
    client = FakeApiClient(
        response={"ref": "refs/heads/other", "object": {"type": "commit", "sha": SHA}}
    )

    with pytest.raises(RetryableJobError) as exc_info:
        resolve_repository_default_branch_head(
            api_client=client,
            installation_api_id=INSTALLATION_API_ID,
            repository_full_name=sensitive_repo,
            default_branch=sensitive_branch,
        )

    err = exc_info.value
    assert sensitive_repo not in err.message
    assert sensitive_repo not in str(err.code)
    assert "private-repo" not in err.message
    assert "refs/heads" not in err.message
    assert SHA.lower() not in err.message
    assert err.message == REPO_SNAPSHOT_RESOLUTION_MESSAGE


def test_allow_missing_true_is_used() -> None:
    client = FakeApiClient(response=_ref_payload())

    resolve_repository_default_branch_head(
        api_client=client,
        installation_api_id=INSTALLATION_API_ID,
        repository_full_name=FULL_NAME,
        default_branch="main",
    )

    assert client.calls[0][2] is True
