import sys
import textwrap
from pathlib import PurePosixPath

import pytest
from pydantic import ValidationError

from app.schemas.code_understanding import (
    ERROR_ISSUE_CODES,
    MAX_EXPRESSION_LENGTH,
    MAX_SYMBOL_QUALIFIED_NAME_LENGTH,
    RepositoryCodeUnderstanding,
)
from app.schemas.repository_code import (
    RepositoryCodeSnapshot,
    RepositorySourceFile,
    SkippedRepositoryFile,
)
from app.services.code_understanding_service import (
    CodeUnderstandingConfig,
    CodeUnderstandingService,
)

REPOSITORY_ID = "11111111-1111-1111-1111-111111111111"
OTHER_REPOSITORY_ID = "22222222-2222-2222-2222-222222222222"
COMMIT_SHA = "a" * 40
OTHER_COMMIT_SHA = "b" * 40
GITHUB_REPO_ID = 424242


def make_source_file(
    path: str,
    source: str,
    *,
    language: str = "Python",
    extension: str | None = None,
    repository_id: str = REPOSITORY_ID,
    commit_sha: str = COMMIT_SHA,
) -> RepositorySourceFile:
    normalized_source = textwrap.dedent(source)
    return RepositorySourceFile(
        repository_id=repository_id,
        github_repo_id=GITHUB_REPO_ID,
        repository_name="codevanta-test",
        commit_sha=commit_sha,
        file_path=path,
        file_name=PurePosixPath(path).name,
        file_extension=extension or PurePosixPath(path).suffix,
        detected_language=language,
        file_size=len(normalized_source.encode("utf-8")),
        source_content=normalized_source,
        directory_hierarchy=list(PurePosixPath(path).parts[:-1]),
    )


def make_snapshot(
    files: list[RepositorySourceFile],
    skipped_paths: tuple[str, ...] = (),
    *,
    repository_id: str = REPOSITORY_ID,
    commit_sha: str = COMMIT_SHA,
    selected_file_count: int | None = None,
    retrieved_file_count: int | None = None,
) -> RepositoryCodeSnapshot:
    skipped = [
        SkippedRepositoryFile(file_path=path, reason="blob_missing")
        for path in skipped_paths
    ]
    return RepositoryCodeSnapshot(
        repository_id=repository_id,
        github_repo_id=GITHUB_REPO_ID,
        repository_name="codevanta-test",
        repository_full_name="acme/codevanta-test",
        commit_sha=commit_sha,
        files=files,
        skipped_files=skipped,
        total_tree_entries=len(files) + len(skipped) + 3,
        selected_file_count=(
            len(files) + len(skipped)
            if selected_file_count is None
            else selected_file_count
        ),
        retrieved_file_count=(
            len(files) if retrieved_file_count is None else retrieved_file_count
        ),
    )


def test_happy_path_produces_commit_pinned_structured_output() -> None:
    snapshot = make_snapshot(
        [
            make_source_file(
                "pkg/b.py",
                """
                import os

                class Widget:
                    def render(self):
                        pass
                """,
            ),
            make_source_file(
                "pkg/a.py",
                """
                from typing import Any

                def build(value: Any) -> Any:
                    return value
                """,
            ),
        ]
    )

    result = CodeUnderstandingService().understand_repository_code(snapshot)

    assert result.repository_id == REPOSITORY_ID
    assert result.commit_sha == COMMIT_SHA
    assert [item.file_path for item in result.files] == ["pkg/a.py", "pkg/b.py"]
    assert result.files[0].module is not None
    assert result.files[0].module.module_name == "pkg.a"
    assert result.parsed_file_count == 2
    assert result.skipped_file_count == 0
    assert result.error_file_count == 0
    assert result.total_input_files == 2
    assert result.total_function_count == 2
    assert result.total_class_count == 1
    assert result.total_import_count == 2
    assert [(symbol.file_path, symbol.kind) for symbol in result.symbols] == [
        ("pkg/a.py", "function"),
        ("pkg/b.py", "class"),
        ("pkg/b.py", "method"),
    ]


def test_non_python_language_files_are_skipped_without_failing() -> None:
    snapshot = make_snapshot(
        [
            make_source_file("src/ok.py", "value = 1"),
            make_source_file(
                "docs/readme.py",
                "not python at all",
                language="Markdown",
            ),
        ]
    )

    result = CodeUnderstandingService().understand_repository_code(snapshot)

    assert result.parsed_file_count == 1
    assert result.skipped_file_count == 1
    assert result.error_file_count == 0
    skipped = next(item for item in result.files if item.file_path == "docs/readme.py")
    assert skipped.parse_status == "skipped"
    assert skipped.issue is not None
    assert skipped.issue.code == "unsupported_language"


def test_unsupported_extension_with_python_language_is_skipped() -> None:
    snapshot = make_snapshot(
        [make_source_file("pkg/data.md", "value = 1", extension=".md")]
    )

    result = CodeUnderstandingService().understand_repository_code(snapshot)

    assert result.files[0].issue is not None
    assert result.files[0].issue.code == "unsupported_file_extension"


def test_mismatched_commit_sha_is_rejected() -> None:
    bad_file = make_source_file("pkg/bad.py", "x = 1", commit_sha=OTHER_COMMIT_SHA)
    snapshot = make_snapshot([bad_file])

    with pytest.raises(ValueError, match="commit_sha"):
        CodeUnderstandingService().understand_repository_code(snapshot)


def test_mismatched_repository_id_is_rejected() -> None:
    bad_file = make_source_file(
        "pkg/bad.py", "x = 1", repository_id=OTHER_REPOSITORY_ID
    )
    snapshot = make_snapshot([bad_file])

    with pytest.raises(ValueError, match="repository_id"):
        CodeUnderstandingService().understand_repository_code(snapshot)


def test_syntax_error_is_isolated_from_valid_files() -> None:
    snapshot = make_snapshot(
        [
            make_source_file("pkg/bad.py", "def broken(:\n    pass"),
            make_source_file("pkg/good.py", "value = 1"),
        ]
    )

    result = CodeUnderstandingService().understand_repository_code(snapshot)

    assert result.parsed_file_count == 1
    assert result.error_file_count == 1
    bad = next(item for item in result.files if item.file_path == "pkg/bad.py")
    assert bad.parse_status == "error"
    assert bad.issue is not None
    assert bad.issue.code == "invalid_syntax"
    assert bad.issue.line is not None


def test_all_unsupported_files_return_empty_parsed_results() -> None:
    snapshot = make_snapshot(
        [
            make_source_file("a.md", "x = 1", language="Markdown", extension=".md"),
            make_source_file("b.md", "y = 2", language="Markdown", extension=".md"),
        ]
    )

    result = CodeUnderstandingService().understand_repository_code(snapshot)

    assert result.parsed_file_count == 0
    assert result.skipped_file_count == 2
    assert result.error_file_count == 0
    assert result.symbols == []


def test_service_applies_file_source_size_limit() -> None:
    config = CodeUnderstandingConfig(max_source_chars=8)
    snapshot = make_snapshot([make_source_file("pkg/large.py", "value = 123456")])

    result = CodeUnderstandingService(config).understand_repository_code(snapshot)

    assert result.files[0].parse_status == "skipped"
    assert result.files[0].issue is not None
    assert result.files[0].issue.code == "source_too_large"


def test_service_applies_ast_node_limit() -> None:
    config = CodeUnderstandingConfig(max_ast_nodes=3)
    snapshot = make_snapshot([make_source_file("pkg/big_ast.py", "x = 1 + 2 + 3")])

    result = CodeUnderstandingService(config).understand_repository_code(snapshot)

    assert result.files[0].issue is not None
    assert result.files[0].issue.code == "ast_node_limit_exceeded"


def test_service_applies_per_file_symbol_limit() -> None:
    config = CodeUnderstandingConfig(max_symbols_per_file=1)
    snapshot = make_snapshot([make_source_file("pkg/many.py", "a = 1\nb = 2")])

    result = CodeUnderstandingService(config).understand_repository_code(snapshot)

    assert result.files[0].parse_status == "skipped"
    assert result.files[0].issue is not None
    assert result.files[0].issue.code == "symbol_limit_exceeded"
    assert result.total_function_count == 0
    assert result.total_class_count == 0


def test_repository_symbol_limit_skips_the_offending_file() -> None:
    config = CodeUnderstandingConfig(max_symbols_per_repository=1)
    snapshot = make_snapshot(
        [
            make_source_file(
                "pkg/symbols.py",
                """
                def first():
                    pass

                def second():
                    pass
                """,
            )
        ]
    )

    result = CodeUnderstandingService(config).understand_repository_code(snapshot)

    assert result.files[0].parse_status == "skipped"
    assert result.files[0].issue is not None
    assert result.files[0].issue.code == "symbol_limit_exceeded"
    assert result.symbols == []
    assert (
        result.parsed_file_count + result.skipped_file_count + result.error_file_count
        == 1
    )


def test_output_schema_rejects_inconsistent_counts() -> None:
    snapshot = make_snapshot([make_source_file("pkg/a.py", "x = 1")])
    result = CodeUnderstandingService().understand_repository_code(snapshot)
    payload = result.model_dump()
    payload["parsed_file_count"] = 99

    with pytest.raises(ValidationError):
        RepositoryCodeUnderstanding.model_validate(payload)


def test_no_source_secret_or_logs_leak(caplog: pytest.LogCaptureFixture) -> None:
    secret = "supersecretvalue9182"
    decorator_secret = "ghp_DEC_1234567890123456"
    annotation_secret = "ghp_ANN_1234567890123456"
    default_secret = "ghp_DEF_1234567890123456"
    snapshot = make_snapshot(
        [
            make_source_file(
                "pkg/secret.py",
                f"""
                # token ghp_{secret}
                API_KEY = "{secret}"

                @deco("{decorator_secret}")
                def f(token: "{annotation_secret}" = "{default_secret}"):
                    pass
                """,
            )
        ]
    )

    result = CodeUnderstandingService().understand_repository_code(snapshot)

    dumped = str(result.model_dump())
    for value in (secret, decorator_secret, annotation_secret, default_secret):
        assert value not in dumped
        assert value not in caplog.text
    assert result.files[0].module is not None
    assert any(
        item.name == "API_KEY" for item in result.files[0].module.module_definitions
    )
    function = next(
        item for item in result.files[0].module.functions if item.name == "f"
    )
    assert function.decorators[0].expression == "deco('<redacted>')"
    assert function.parameters[0].annotation == "'<redacted>'"
    assert function.parameters[0].default == "'<redacted>'"


def test_day5_skipped_files_are_counted_once() -> None:
    snapshot = make_snapshot(
        [make_source_file("pkg/a.py", "x = 1")],
        skipped_paths=("pkg/missing.py",),
    )

    result = CodeUnderstandingService().understand_repository_code(snapshot)

    assert result.total_input_files == 2
    assert result.parsed_file_count == 1
    assert result.skipped_file_count == 1
    assert result.error_file_count == 0
    assert len(result.skipped_files) == 1
    assert result.skipped_files[0].source == "day5_retrieval"
    assert result.skipped_files[0].file_path == "pkg/missing.py"


@pytest.mark.parametrize(
    "overrides",
    [
        {"retrieved_file_count": 99},
        {"selected_file_count": 99},
    ],
)
def test_inconsistent_snapshot_counts_are_rejected(overrides: dict[str, int]) -> None:
    snapshot = make_snapshot([make_source_file("pkg/a.py", "x = 1")], **overrides)

    with pytest.raises(ValueError):
        CodeUnderstandingService().understand_repository_code(snapshot)


def test_duplicate_retrieved_and_skipped_path_is_rejected() -> None:
    snapshot = make_snapshot(
        [make_source_file("pkg/a.py", "x = 1")],
        skipped_paths=("pkg/a.py",),
    )

    with pytest.raises(ValueError, match="both retrieved and skipped"):
        CodeUnderstandingService().understand_repository_code(snapshot)


def test_input_file_order_does_not_change_output() -> None:
    first = make_source_file("pkg/a.py", "def a(): pass")
    second = make_source_file("pkg/b.py", "class B: pass")
    snapshot_one = make_snapshot([second, first])
    snapshot_two = make_snapshot([first, second])

    result_one = CodeUnderstandingService().understand_repository_code(snapshot_one)
    result_two = CodeUnderstandingService().understand_repository_code(snapshot_two)

    assert result_one.model_dump() == result_two.model_dump()


def test_service_rejects_non_snapshot_input() -> None:
    with pytest.raises(TypeError):
        CodeUnderstandingService().understand_repository_code(object())  # type: ignore[arg-type]


@pytest.mark.skipif(sys.version_info < (3, 12), reason="PEP 695 requires Python 3.12+")
def test_service_handles_python_314_syntax() -> None:
    snapshot = make_snapshot(
        [
            make_source_file(
                "pkg/modern.py",
                """
                type Alias = int

                def generic[T](value: T) -> T:
                    return value
                """,
            )
        ]
    )

    result = CodeUnderstandingService().understand_repository_code(snapshot)

    assert result.parsed_file_count == 1
    module = result.files[0].module
    assert module is not None
    assert any(item.name == "generic" for item in module.functions)
    assert any(item.name == "Alias" for item in module.module_definitions)


def test_config_rejects_invalid_language_and_extensions() -> None:
    with pytest.raises(ValueError):
        CodeUnderstandingConfig(supported_extensions=frozenset({"py"}))
    with pytest.raises(ValueError):
        CodeUnderstandingConfig(supported_language="")
    with pytest.raises(ValueError):
        CodeUnderstandingConfig(max_symbols_per_repository=0)


def test_repository_symbol_limit_applies_across_files_deterministically() -> None:
    config = CodeUnderstandingConfig(max_symbols_per_repository=2)
    snapshot = make_snapshot(
        [
            make_source_file("pkg/a.py", "def a(): pass"),
            make_source_file("pkg/b.py", "def b(): pass\ndef c(): pass"),
            make_source_file("pkg/c.py", "def d(): pass"),
        ]
    )

    result = CodeUnderstandingService(config).understand_repository_code(snapshot)

    statuses = {item.file_path: item.parse_status for item in result.files}
    assert statuses == {
        "pkg/a.py": "parsed",
        "pkg/b.py": "skipped",
        "pkg/c.py": "parsed",
    }
    skipped = next(item for item in result.files if item.file_path == "pkg/b.py")
    assert skipped.issue is not None
    assert skipped.issue.code == "symbol_limit_exceeded"
    assert [item.file_path for item in result.symbols] == ["pkg/a.py", "pkg/c.py"]


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("repository_id", OTHER_REPOSITORY_ID),
        ("github_repo_id", 999999),
        ("repository_name", "renamed"),
        ("commit_sha", OTHER_COMMIT_SHA),
    ],
)
def test_output_schema_rejects_mismatched_file_metadata(
    field: str, value: object
) -> None:
    snapshot = make_snapshot([make_source_file("pkg/a.py", "x = 1")])
    payload = (
        CodeUnderstandingService().understand_repository_code(snapshot).model_dump()
    )
    payload["files"][0][field] = value

    with pytest.raises(ValidationError):
        RepositoryCodeUnderstanding.model_validate(payload)


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("file_name", "wrong.py"),
        ("file_extension", ".txt"),
        ("directory_hierarchy", ["wrong"]),
    ],
)
def test_output_schema_rejects_file_path_metadata_mismatch(
    field: str, value: object
) -> None:
    snapshot = make_snapshot([make_source_file("pkg/a.py", "x = 1")])
    payload = (
        CodeUnderstandingService().understand_repository_code(snapshot).model_dump()
    )
    payload["files"][0][field] = value

    with pytest.raises(ValidationError):
        RepositoryCodeUnderstanding.model_validate(payload)


def test_output_schema_rejects_duplicate_file_paths() -> None:
    snapshot = make_snapshot([make_source_file("pkg/a.py", "x = 1")])
    payload = (
        CodeUnderstandingService().understand_repository_code(snapshot).model_dump()
    )
    payload["files"].append(dict(payload["files"][0]))

    with pytest.raises(ValidationError, match="unique"):
        RepositoryCodeUnderstanding.model_validate(payload)


def test_output_schema_rejects_unknown_symbol_file_reference() -> None:
    snapshot = make_snapshot([make_source_file("pkg/a.py", "def target(): pass")])
    payload = (
        CodeUnderstandingService().understand_repository_code(snapshot).model_dump()
    )
    payload["symbols"][0]["file_path"] = "pkg/unknown.py"

    with pytest.raises(ValidationError, match="unknown file"):
        RepositoryCodeUnderstanding.model_validate(payload)


def test_output_schema_rejects_symbol_index_that_does_not_reconcile() -> None:
    snapshot = make_snapshot([make_source_file("pkg/a.py", "def target(): pass")])
    payload = (
        CodeUnderstandingService().understand_repository_code(snapshot).model_dump()
    )
    payload["symbols"].append(
        {
            "qualified_name": "ghost",
            "kind": "function",
            "file_path": "pkg/a.py",
            "line": 2,
        }
    )

    with pytest.raises(ValidationError, match="reconcile"):
        RepositoryCodeUnderstanding.model_validate(payload)


def test_output_schema_bounds_symbol_qualified_names() -> None:
    snapshot = make_snapshot([make_source_file("pkg/a.py", "def target(): pass")])
    payload = (
        CodeUnderstandingService().understand_repository_code(snapshot).model_dump()
    )
    payload["symbols"][0]["qualified_name"] = "q" * (
        MAX_SYMBOL_QUALIFIED_NAME_LENGTH + 1
    )

    with pytest.raises(ValidationError):
        RepositoryCodeUnderstanding.model_validate(payload)


def test_output_schema_rejects_inconsistent_skipped_file_provenance() -> None:
    snapshot = make_snapshot(
        [make_source_file("pkg/a.py", "x = 1", language="Markdown")]
    )
    payload = (
        CodeUnderstandingService().understand_repository_code(snapshot).model_dump()
    )
    payload["skipped_files"][0]["source"] = "day5_retrieval"

    with pytest.raises(ValidationError, match="Day 5"):
        RepositoryCodeUnderstanding.model_validate(payload)


def test_output_schema_rejects_inconsistent_day5_issue_code() -> None:
    snapshot = make_snapshot(
        [make_source_file("pkg/a.py", "x = 1")],
        skipped_paths=("pkg/missing.py",),
    )
    payload = (
        CodeUnderstandingService().understand_repository_code(snapshot).model_dump()
    )
    payload["skipped_files"][0]["issue"]["code"] = "unsupported_language"

    with pytest.raises(ValidationError, match="provenance"):
        RepositoryCodeUnderstanding.model_validate(payload)


def test_service_line_count_handles_crlf_and_mixed_newlines() -> None:
    snapshot = make_snapshot(
        [make_source_file("pkg/newlines.py", "x = 1\r\ny = 2\rz = 3\n")]
    )

    result = CodeUnderstandingService().understand_repository_code(snapshot)

    assert result.files[0].line_count == 4
    assert result.files[0].parse_status == "parsed"


def test_service_config_normalization_cap_cannot_exceed_schema_cap() -> None:
    with pytest.raises(ValueError, match="normalized_expression_length"):
        CodeUnderstandingConfig(
            max_normalized_expression_length=MAX_EXPRESSION_LENGTH + 1
        )


@pytest.mark.parametrize(
    ("source", "expected_lines"),
    [
        ("", 1),
        ("x = 1", 1),
        ("def f():\n    return 1", 2),
        ("x = 1\n", 2),
        ("x = 1\r\n", 2),
        ("x = 1\r\ny = 2\rz = 3\n", 4),
        ('x = """a\u2028b"""\ny = 2', 2),
    ],
)
def test_line_counts_are_canonical_and_match_parsed_module(
    source: str, expected_lines: int
) -> None:
    snapshot = make_snapshot([make_source_file("pkg/lines.py", source)])

    result = CodeUnderstandingService().understand_repository_code(snapshot)
    file_result = result.files[0]

    assert file_result.parse_status == "parsed"
    assert file_result.line_count == expected_lines
    assert file_result.module is not None
    assert file_result.module.line_count == expected_lines


def test_output_schema_rejects_file_module_line_count_mismatch() -> None:
    snapshot = make_snapshot([make_source_file("pkg/a.py", "def f():\n    return 1")])
    payload = (
        CodeUnderstandingService().understand_repository_code(snapshot).model_dump()
    )
    payload["files"][0]["line_count"] += 1

    with pytest.raises(
        ValidationError, match="line_count does not match parsed module"
    ):
        RepositoryCodeUnderstanding.model_validate(payload)


def test_skipped_file_uses_a_non_error_issue_code() -> None:
    snapshot = make_snapshot(
        [make_source_file("pkg/a.md", "x = 1", language="Markdown")]
    )

    result = CodeUnderstandingService().understand_repository_code(snapshot)
    skipped = result.files[0]

    assert skipped.parse_status == "skipped"
    assert skipped.issue is not None
    assert skipped.issue.code not in ERROR_ISSUE_CODES
    assert skipped.issue.code == "unsupported_language"


def test_output_schema_rejects_error_issue_code_on_skipped_file() -> None:
    snapshot = make_snapshot(
        [make_source_file("pkg/a.md", "x = 1", language="Markdown")]
    )
    payload = (
        CodeUnderstandingService().understand_repository_code(snapshot).model_dump()
    )
    error_message = payload["files"][0]["issue"]["message"]
    payload["files"][0]["issue"]["code"] = "invalid_syntax"
    payload["skipped_files"][0]["issue"]["code"] = "invalid_syntax"
    payload["skipped_files"][0]["reason"] = error_message

    with pytest.raises(
        ValidationError, match="skipped files cannot use parser error issue codes"
    ):
        RepositoryCodeUnderstanding.model_validate(payload)


def test_producer_output_satisfies_canonical_ordering() -> None:
    files = [
        make_source_file("pkg/b.py", "def b(): pass"),
        make_source_file("pkg/a.py", "def a(): pass\ndef a2(): pass"),
        make_source_file("pkg/a.md", "x", language="Markdown"),
    ]
    snapshot = make_snapshot(files, skipped_paths=("pkg/b.md",))

    result = CodeUnderstandingService().understand_repository_code(snapshot)

    file_paths = [item.file_path for item in result.files]
    skipped_paths = [item.file_path for item in result.skipped_files]
    symbol_keys = [
        (item.file_path, item.line, item.qualified_name, item.kind)
        for item in result.symbols
    ]
    assert file_paths == sorted(file_paths)
    assert skipped_paths == sorted(skipped_paths)
    assert symbol_keys == sorted(symbol_keys)


def test_output_schema_rejects_reordered_files() -> None:
    snapshot = make_snapshot(
        [
            make_source_file("pkg/b.py", "def b(): pass"),
            make_source_file("pkg/a.py", "def a(): pass"),
        ]
    )
    payload = (
        CodeUnderstandingService().understand_repository_code(snapshot).model_dump()
    )
    payload["files"].reverse()

    with pytest.raises(ValidationError, match="files must be sorted by file_path"):
        RepositoryCodeUnderstanding.model_validate(payload)


def test_output_schema_rejects_reordered_symbols() -> None:
    snapshot = make_snapshot(
        [make_source_file("pkg/a.py", "def a(): pass\ndef b(): pass")]
    )
    payload = (
        CodeUnderstandingService().understand_repository_code(snapshot).model_dump()
    )
    assert len(payload["symbols"]) == 2
    payload["symbols"].reverse()

    with pytest.raises(ValidationError, match="symbols must be in deterministic order"):
        RepositoryCodeUnderstanding.model_validate(payload)


def test_output_schema_rejects_reordered_skipped_files() -> None:
    snapshot = make_snapshot(
        [
            make_source_file("pkg/a.md", "x", language="Markdown"),
            make_source_file("pkg/b.md", "y", language="Markdown"),
        ]
    )
    payload = (
        CodeUnderstandingService().understand_repository_code(snapshot).model_dump()
    )
    assert len(payload["skipped_files"]) == 2
    payload["skipped_files"].reverse()

    with pytest.raises(
        ValidationError, match="skipped_files must be sorted by file_path"
    ):
        RepositoryCodeUnderstanding.model_validate(payload)
