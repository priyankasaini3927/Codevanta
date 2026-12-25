"""Contract, reconciliation, redaction, and fingerprint tests for Day 7."""

from __future__ import annotations

import textwrap
from pathlib import PurePosixPath

import pytest
from pydantic import ValidationError

from app.core.analysis_config import AnalysisLimits, StaticToolConfig
from app.core.config import MAX_ANALYSIS_TOOL_CONCURRENCY, Settings
from app.schemas.analysis import AnalysisIssue, RawFinding, validate_finding_path
from app.schemas.repository_code import (
    RepositoryCodeSnapshot,
    RepositorySourceFile,
    SkippedRepositoryFile,
)
from app.services import finding_pipeline as finding_pipeline_module
from app.services.analysis_input_service import (
    AnalysisInputError,
    bind_analysis_input,
)
from app.services.code_understanding_service import CodeUnderstandingService
from app.services.finding_pipeline import (
    compute_fingerprint,
    process_findings,
    redact_text,
    resolve_symbol_location,
)

REPOSITORY_ID = "11111111-1111-1111-1111-111111111111"
COMMIT_SHA = "a" * 40
OTHER_COMMIT_SHA = "b" * 40
GITHUB_REPO_ID = 424242


def make_source_file(
    path: str,
    source: str,
    *,
    commit_sha: str = COMMIT_SHA,
    file_size: int | None = None,
) -> RepositorySourceFile:
    normalized = textwrap.dedent(source)
    return RepositorySourceFile(
        repository_id=REPOSITORY_ID,
        github_repo_id=GITHUB_REPO_ID,
        repository_name="codevanta-test",
        commit_sha=commit_sha,
        file_path=path,
        file_name=PurePosixPath(path).name,
        file_extension=PurePosixPath(path).suffix,
        detected_language="Python",
        file_size=(len(normalized.encode("utf-8")) if file_size is None else file_size),
        source_content=normalized,
        directory_hierarchy=list(PurePosixPath(path).parts[:-1]),
    )


def make_snapshot(
    files: list[RepositorySourceFile],
    skipped_paths: tuple[str, ...] = (),
    *,
    commit_sha: str = COMMIT_SHA,
) -> RepositoryCodeSnapshot:
    skipped = [
        SkippedRepositoryFile(file_path=path, reason="blob_missing")
        for path in skipped_paths
    ]
    return RepositoryCodeSnapshot(
        repository_id=REPOSITORY_ID,
        github_repo_id=GITHUB_REPO_ID,
        repository_name="codevanta-test",
        repository_full_name="acme/codevanta-test",
        commit_sha=commit_sha,
        files=files,
        skipped_files=skipped,
        total_tree_entries=len(files) + len(skipped) + 2,
        selected_file_count=len(files) + len(skipped),
        retrieved_file_count=len(files),
    )


def understanding_for(snapshot: RepositoryCodeSnapshot):
    return CodeUnderstandingService().understand_repository_code(snapshot)


def bound_input(
    source: str,
    *,
    commit_sha: str = COMMIT_SHA,
    path: str = "pkg/a.py",
):
    snapshot = make_snapshot(
        [make_source_file(path, source, commit_sha=commit_sha)],
        commit_sha=commit_sha,
    )
    return bind_analysis_input(
        snapshot,
        understanding_for(snapshot),
        AnalysisLimits(),
    )


def raw_finding(
    *,
    path: str = "pkg/a.py",
    line: int = 2,
    rule: str = "S307",
    source: str = "ruff",
    severity: str = "medium",
    category: str = "security",
    evidence: str = "",
) -> RawFinding:
    return RawFinding(
        source=source,  # type: ignore[arg-type]
        rule_id=rule,
        title=rule,
        description="A deterministic test finding.",
        file_path=path,
        line_number=line,
        severity=severity,  # type: ignore[arg-type]
        category=category,  # type: ignore[arg-type]
        confidence="medium",
        evidence_excerpt_redacted=evidence,
    )


def process(input_data, findings: list[RawFinding]):
    issues: list[AnalysisIssue] = []
    return process_findings(input_data, findings, AnalysisLimits(), issues), issues


def mutate_symbol(
    understanding,
    qualified_name: str,
    *,
    line: int | None = None,
    end_line: int | None = None,
) -> None:
    module = understanding.files[0].module
    assert module is not None
    candidates = list(module.functions) + list(module.classes)
    for class_item in module.classes:
        candidates.extend(class_item.class_definitions)
    for symbol in candidates:
        if getattr(symbol, "qualified_name", None) != qualified_name:
            continue
        if line is not None and hasattr(symbol, "line"):
            symbol.line = line
        if end_line is not None and hasattr(symbol, "end_line"):
            symbol.end_line = end_line
        return
    raise AssertionError(f"symbol not found: {qualified_name}")


def mutate_variable(
    understanding,
    qualified_name: str,
    *,
    line: int | None = None,
    replacement_name: str | None = None,
) -> None:
    module = understanding.files[0].module
    assert module is not None
    for definition in module.module_definitions:
        if definition.qualified_name != qualified_name:
            continue
        if line is not None:
            definition.line = line
        if replacement_name is not None:
            definition.qualified_name = replacement_name
        return
    raise AssertionError(f"variable not found: {qualified_name}")


def test_regenerated_understanding_reconciles_exact_file_universe() -> None:
    snapshot = make_snapshot(
        [
            make_source_file("pkg/b.py", "def b():\n    return 1\n"),
            make_source_file("pkg/a.py", "def a():\n    return 2\n"),
        ],
        skipped_paths=("pkg/skipped.py",),
    )
    understanding = understanding_for(snapshot)
    bound = bind_analysis_input(snapshot, understanding, AnalysisLimits())

    assert bound.reconciliation.day5_file_paths == ["pkg/a.py", "pkg/b.py"]
    assert bound.reconciliation.day6_file_paths == ["pkg/a.py", "pkg/b.py"]
    assert bound.reconciliation.day5_skipped_paths == ["pkg/skipped.py"]
    assert bound.reconciliation.day6_day5_skipped_paths == ["pkg/skipped.py"]
    assert bound.reconciliation.parsed_paths == ["pkg/a.py", "pkg/b.py"]
    assert bound.skipped_paths == ["pkg/skipped.py"]
    assert bound.error_paths == []
    assert len(bound.input_digest) == 64
    assert len(bound.understanding_digest) == 64


def test_day6_file_missing_from_day5_is_rejected() -> None:
    snapshot = make_snapshot(
        [
            make_source_file("pkg/a.py", "def a():\n    return 1\n"),
            make_source_file("pkg/b.py", "def b():\n    return 2\n"),
        ]
    )
    understanding = understanding_for(snapshot).model_copy(deep=True)
    understanding.files.pop()

    with pytest.raises(AnalysisInputError) as exc:
        bind_analysis_input(snapshot, understanding, AnalysisLimits())
    assert exc.value.code == "analysis_input_mismatch"


def test_day5_skipped_file_must_appear_as_day5_retrieval_skip() -> None:
    snapshot = make_snapshot(
        [make_source_file("pkg/a.py", "def a():\n    return 1\n")],
        skipped_paths=("pkg/skipped.py",),
    )
    understanding = understanding_for(snapshot).model_copy(deep=True)
    understanding.skipped_files = []

    with pytest.raises(AnalysisInputError):
        bind_analysis_input(snapshot, understanding, AnalysisLimits())


def test_source_size_and_line_count_drift_is_rejected() -> None:
    source = "def a():\n    return 1\n"
    snapshot = make_snapshot([make_source_file("pkg/a.py", source, file_size=999)])
    understanding = understanding_for(snapshot)

    with pytest.raises(AnalysisInputError) as exc:
        bind_analysis_input(snapshot, understanding, AnalysisLimits())
    assert exc.value.code == "source_integrity_failed"

    fixed_snapshot = make_snapshot([make_source_file("pkg/a.py", source)])
    understanding = understanding_for(fixed_snapshot).model_copy(deep=True)
    understanding.files[0].line_count += 1
    with pytest.raises(AnalysisInputError) as exc:
        bind_analysis_input(fixed_snapshot, understanding, AnalysisLimits())
    assert exc.value.code == "source_integrity_failed"


@pytest.mark.parametrize(
    "path",
    [
        "../a.py",
        "/absolute/a.py",
        "pkg//a.py",
        "pkg/./a.py",
        "pkg\\a.py",
        "e\u0301.py",
    ],
)
def test_invalid_finding_paths_are_rejected(path: str) -> None:
    with pytest.raises(ValueError):
        validate_finding_path(path)


def test_overlong_finding_path_is_rejected() -> None:
    with pytest.raises(ValueError):
        validate_finding_path("a/" + "b" * 2100 + ".py")


def test_redaction_removes_secret_shapes() -> None:
    redacted = redact_text(
        "token=supersecret123 and ghp_abcdefghijklmnopqrstuvwxyz0123456789",
        2000,
    )
    assert "supersecret123" not in redacted
    assert "ghp_abcdefghijklmnopqrstuvwxyz0123456789" not in redacted
    assert "<redacted>" in redacted


@pytest.mark.parametrize(
    ("text", "secret"),
    [
        ('password = "correct horse battery staple"', "correct horse battery staple"),
        ("api_key = 'multi word secret value'", "multi word secret value"),
        ("password = correct horse battery staple", "correct horse battery staple"),
        ("Authorization: Bearer abc.def-ghi_12345678", "abc.def-ghi_12345678"),
        ("Authorization=Bearer abc.def-ghi_12345678", "abc.def-ghi_12345678"),
        ("Bearer abc.def-ghi_12345678", "abc.def-ghi_12345678"),
    ],
)
def test_redaction_removes_complete_secret_values(text: str, secret: str) -> None:
    redacted = redact_text(text, 2000)

    assert secret not in redacted
    assert "<redacted>" in redacted


def test_redaction_preserves_unrelated_surrounding_text() -> None:
    redacted = redact_text(
        'note: password="correct horse battery staple", host=example.com',
        2000,
    )

    assert "correct horse battery staple" not in redacted
    assert "note:" in redacted
    assert "host=example.com" in redacted


@pytest.mark.parametrize(
    ("text", "secret", "preserved"),
    [
        (
            r'password = "correct \" horse battery staple"',
            r"correct \" horse battery staple",
            None,
        ),
        (
            "password=(abc123).",
            "abc123",
            ".",
        ),
        ("mytoken=abcdefgh", "abcdefgh", "mytoken="),
        ("apitoken=abcdefgh", "abcdefgh", "apitoken="),
        ("x1secret=abcdefgh", "abcdefgh", "x1secret="),
        ("my_api_key=abcdefgh", "abcdefgh", "my_api_key="),
        (
            "token=abcdefgh and then a long normal sentence about routing and caching",
            "abcdefgh",
            "routing and caching",
        ),
        (
            r"api_key = 'it\'s a secret value'",
            r"it\'s a secret value",
            "api_key =",
        ),
        (
            "password=\"fine secret\"; api_key='another secret', host=example.com",
            "another secret",
            "host=example.com",
        ),
    ],
)
def test_redaction_handles_mandatory_counterexamples(
    text: str,
    secret: str,
    preserved: str | None,
) -> None:
    redacted = redact_text(text, 2000)

    assert secret not in redacted
    assert "<redacted>" in redacted
    if preserved is not None:
        assert preserved in redacted


def test_redaction_redacts_all_assignments_and_preserves_ordinary_prose() -> None:
    redacted = redact_text(
        "note: password='one two'; api_key=\"three four\", host=example.com; "
        "keep this ordinary sentence.",
        2000,
    )

    assert "one two" not in redacted
    assert "three four" not in redacted
    assert "note:" in redacted
    assert "host=example.com" in redacted
    assert "keep this ordinary sentence." in redacted


@pytest.mark.parametrize(
    ("text", "secret"),
    [
        ('API_KEY = """supersecret123"""', "supersecret123"),
        ("API_KEY = '''supersecret123'''", "supersecret123"),
        ('TOKEN = """supersecret123\nsecond line"""', "supersecret123"),
        ("TOKEN = '''supersecret123\nsecond line'''", "second line"),
    ],
)
def test_redaction_removes_triple_quoted_secret_values(text: str, secret: str) -> None:
    redacted = redact_text(text, 2000)

    assert secret not in redacted
    assert "<redacted>" in redacted


@pytest.mark.parametrize(
    ("text", "secret"),
    [
        ('password="supersecret123', "supersecret123"),
        ("password=(supersecret123", "supersecret123"),
        ('password=(a"b)c)d).', 'a"b)c)d'),
        ("password='unterminated secret", "unterminated secret"),
    ],
)
def test_redaction_fails_closed_on_unterminated_or_malformed_values(
    text: str, secret: str
) -> None:
    redacted = redact_text(text, 2000)

    assert secret not in redacted
    assert "<redacted>" in redacted


@pytest.mark.parametrize(
    ("text", "secret"),
    [
        ('{"password": "supersecret123"}', "supersecret123"),
        ('"password"="supersecret123"', "supersecret123"),
        ("p\u00e4ssword=supersecret123", "supersecret123"),
        ('api-key = "multi word secret"', "multi word secret"),
        ("token : abc.def-ghi_12345678", "abc.def-ghi_12345678"),
        ("api_key: Bearer abc.def-ghi_12345678", "abc.def-ghi_12345678"),
    ],
)
def test_redaction_handles_quoted_keys_unicode_and_punctuation(
    text: str, secret: str
) -> None:
    redacted = redact_text(text, 2000)

    assert secret not in redacted
    assert "<redacted>" in redacted


@pytest.mark.parametrize(
    "text",
    [
        "The token: is invalid for this request",
        "token_count is a benign metric and tokenizer handles text",
        '{"message": "password is required"}',
        '{"token": null}',
        "normal text with a colon: still normal prose.",
    ],
)
def test_redaction_preserves_ordinary_prose_and_unrelated_json(text: str) -> None:
    assert redact_text(text, 2000) == text


@pytest.mark.parametrize(
    "value_chars",
    [
        100,
        finding_pipeline_module._MAX_VALUE_SCAN_CHARS - 2,
        finding_pipeline_module._MAX_VALUE_SCAN_CHARS + 100,
    ],
)
def test_redaction_fails_closed_at_parenthesized_scan_boundary(
    value_chars: int,
) -> None:
    secret = "A" * value_chars
    text = f"password=({secret})\nhost=example.com"

    redacted = redact_text(text, 4000)

    assert secret not in redacted
    assert "A" * 100 not in redacted
    assert "<redacted>" in redacted
    if value_chars + 2 <= finding_pipeline_module._MAX_VALUE_SCAN_CHARS:
        assert "host=example.com" in redacted
    else:
        assert "host=example.com" not in redacted


@pytest.mark.parametrize(
    ("text", "fragments", "preserved"),
    [
        (
            "password=(supersecret\n123456), host=example.com",
            ("supersecret", "123456"),
            "host=example.com",
        ),
        (
            "password=(outer(\ninner)tail), host=example.com",
            ("outer", "inner", "tail"),
            "host=example.com",
        ),
        (
            "password=(first\nsecond\nthird), host=example.com",
            ("first", "second", "third"),
            "host=example.com",
        ),
        (
            'password=("first \\"quoted\\"\nsecond"), host=example.com',
            ("first", "quoted", "second"),
            "host=example.com",
        ),
        (
            'password=("""first\nsecond"""), host=example.com',
            ("first", "second"),
            "host=example.com",
        ),
        (
            "token=(\n    abcdefghijkl\n)\nhost=example.com",
            ("abcdefghijkl",),
            "host=example.com",
        ),
        (
            "password=(supersecret\n123456",
            ("supersecret", "123456"),
            None,
        ),
        (
            'password=("supersecret\n123456), host=example.com',
            ("supersecret", "123456"),
            None,
        ),
        (
            (
                'api_key="first secret"; password=(supersecret\n123456), '
                "token='third secret', host=example.com"
            ),
            ("first secret", "supersecret", "123456", "third secret"),
            "host=example.com",
        ),
    ],
)
def test_multiline_parenthesized_assignments_fail_closed(
    text: str,
    fragments: tuple[str, ...],
    preserved: str | None,
) -> None:
    redacted = redact_text(text, 4000)

    assert "<redacted>" in redacted
    for fragment in fragments:
        assert fragment not in redacted
    if preserved is not None:
        assert preserved in redacted


@pytest.mark.parametrize("limit", [1, 8, 12, 24, 32, 64, 2000])
def test_short_truncation_never_exposes_multiline_secret_fragments(limit: int) -> None:
    text = "password=(supersecret\n123456), host=example.com"
    redacted = redact_text(text, limit)

    assert len(redacted) <= limit
    for fragment in (
        "supersecret",
        "supers",
        "secret",
        "cret",
        "123456",
        "23456",
        "456",
        "6",
    ):
        assert fragment not in redacted


_BOUNDARY_LIMIT = finding_pipeline_module._MAX_VALUE_SCAN_CHARS
_BOUNDARY = 9 + _BOUNDARY_LIMIT
_BOUNDARY_HEAD = "SECRET_HEAD_112233"
_BOUNDARY_SPAN = "SECRET_SPANS_445566"
_BOUNDARY_TAIL = "TAIL_AFTER_BOUND_778899"
_BOUNDARY_HOST = "\nhost=example.com"


def _assembled_boundary_text(
    *,
    close_index: int,
    prefix: str = "password=(",
    close: str = ")",
    segments: tuple[tuple[int, str], ...] = (),
    newlines: tuple[int, ...] = (),
) -> str:
    buffer = ["F"] * (close_index + len(close) + len(_BOUNDARY_HOST))
    buffer[0 : len(prefix)] = list(prefix)
    for index, value in segments:
        buffer[index : index + len(value)] = list(value)
    for index in newlines:
        buffer[index] = "\n"
    return "".join(buffer[:close_index]) + close + _BOUNDARY_HOST


@pytest.mark.parametrize(
    ("text", "fragments", "preserved"),
    [
        (
            _assembled_boundary_text(
                close_index=_BOUNDARY - 1,
                segments=((10, _BOUNDARY_HEAD),),
            ),
            (_BOUNDARY_HEAD,),
            "host=example.com",
        ),
        (
            _assembled_boundary_text(
                close_index=_BOUNDARY,
                segments=((10, _BOUNDARY_HEAD),),
            ),
            (_BOUNDARY_HEAD,),
            None,
        ),
        (
            _assembled_boundary_text(
                close_index=_BOUNDARY + 1,
                segments=((10, _BOUNDARY_HEAD),),
            ),
            (_BOUNDARY_HEAD,),
            None,
        ),
        (
            _assembled_boundary_text(
                close_index=_BOUNDARY + 1 + len(_BOUNDARY_TAIL),
                segments=((10, _BOUNDARY_HEAD), (_BOUNDARY + 1, _BOUNDARY_TAIL)),
                newlines=(_BOUNDARY,),
            ),
            (
                _BOUNDARY_HEAD,
                _BOUNDARY_TAIL,
                "TAIL_AFTER",
                "AFTER_BOUND",
                "778899",
            ),
            None,
        ),
        (
            _assembled_boundary_text(
                close_index=_BOUNDARY - 6 + len(_BOUNDARY_SPAN),
                segments=(
                    (10, _BOUNDARY_HEAD),
                    (_BOUNDARY - 6, _BOUNDARY_SPAN),
                ),
            ),
            (_BOUNDARY_HEAD, _BOUNDARY_SPAN, "SPANS_445566", "445566"),
            None,
        ),
        (
            _assembled_boundary_text(
                close_index=_BOUNDARY + 1 + len(_BOUNDARY_TAIL),
                segments=((10, _BOUNDARY_HEAD), (_BOUNDARY + 1, _BOUNDARY_TAIL)),
                newlines=(_BOUNDARY - 1, _BOUNDARY),
            ),
            (_BOUNDARY_HEAD, _BOUNDARY_TAIL, "TAIL_AFTER", "778899"),
            None,
        ),
        (
            _assembled_boundary_text(
                prefix="password=(((",
                close=")))",
                close_index=_BOUNDARY + 1 + len(_BOUNDARY_TAIL),
                segments=((12, _BOUNDARY_HEAD), (_BOUNDARY + 1, _BOUNDARY_TAIL)),
                newlines=(_BOUNDARY,),
            ),
            (_BOUNDARY_HEAD, _BOUNDARY_TAIL, "TAIL_AFTER", "778899"),
            None,
        ),
        (
            _assembled_boundary_text(
                close_index=_BOUNDARY + 1 + len(_BOUNDARY_TAIL),
                segments=(
                    (10, _BOUNDARY_HEAD),
                    (_BOUNDARY - 1, "\r"),
                    (_BOUNDARY + 1, _BOUNDARY_TAIL),
                ),
                newlines=(_BOUNDARY,),
            ),
            (_BOUNDARY_HEAD, _BOUNDARY_TAIL, "TAIL_AFTER", "778899"),
            None,
        ),
        (
            "token=(\n    abcdefghijkl\n)\nhost=example.com",
            ("abcdefghijkl",),
            "host=example.com",
        ),
        (
            (
                'api_key="first secret"; password=(supersecret\n123456), '
                "token='third secret', host=example.com"
            ),
            ("first secret", "supersecret", "123456", "third secret"),
            "host=example.com",
        ),
    ],
)
def test_parenthesized_boundary_crossing_values_are_fully_redacted(
    text: str,
    fragments: tuple[str, ...],
    preserved: str | None,
) -> None:
    redacted = redact_text(text, 4000)

    assert "<redacted>" in redacted
    for fragment in fragments:
        assert fragment not in redacted
    if preserved is not None:
        assert preserved in redacted


@pytest.mark.parametrize("limit", [1, 8, 12, 24, 64, 2000, 4000])
def test_parenthesized_boundary_truncation_never_exposes_secret(limit: int) -> None:
    texts = (
        _assembled_boundary_text(
            close_index=_BOUNDARY + 1 + len(_BOUNDARY_TAIL),
            segments=((10, _BOUNDARY_HEAD), (_BOUNDARY + 1, _BOUNDARY_TAIL)),
            newlines=(_BOUNDARY,),
        ),
        _assembled_boundary_text(
            prefix="password=(((",
            close=")))",
            close_index=_BOUNDARY + 1 + len(_BOUNDARY_TAIL),
            segments=((12, _BOUNDARY_HEAD), (_BOUNDARY + 1, _BOUNDARY_TAIL)),
            newlines=(_BOUNDARY,),
        ),
    )
    for text in texts:
        redacted = redact_text(text, limit)

        assert len(redacted) <= limit
        assert _BOUNDARY_TAIL not in redacted
        for size in range(4, min(len(_BOUNDARY_TAIL), 12) + 1):
            assert _BOUNDARY_TAIL[:size] not in redacted
            assert _BOUNDARY_TAIL[-size:] not in redacted


def test_golden_fingerprint_vector_is_stable() -> None:
    fingerprint = compute_fingerprint(
        REPOSITORY_ID,
        "pkg/a.py",
        "F401",
        "correctness",
        '["symbol","mod.check","function"]',
    )
    assert (
        fingerprint
        == "4f28918fa0e5a0b331d264c6dbf7896147d6f830d3d6891ffba12a02a701f2d2"
    )


def test_fingerprint_is_stable_across_commits() -> None:
    source = "def check():\n    value = 1\n    return value\n"
    first = bound_input(source, commit_sha=COMMIT_SHA)
    second = bound_input(source, commit_sha=OTHER_COMMIT_SHA)

    first_findings, _ = process(first, [raw_finding(line=2, evidence="value = 1")])
    second_findings, _ = process(second, [raw_finding(line=2, evidence="value = 1")])

    assert first_findings[0].fingerprint == second_findings[0].fingerprint
    assert COMMIT_SHA not in first_findings[0].fingerprint


def test_line_movement_with_same_symbol_keeps_fingerprint() -> None:
    first = bound_input("def check():\n    value = 1\n    return value\n")
    second = bound_input("# moved\n\ndef check():\n    value = 1\n    return value\n")

    first_findings, _ = process(first, [raw_finding(line=2, evidence="value = 1")])
    second_findings, _ = process(second, [raw_finding(line=3, evidence="value = 1")])

    assert first_findings[0].location_source == "symbol"
    assert second_findings[0].location_source == "symbol"
    assert first_findings[0].fingerprint == second_findings[0].fingerprint


def test_symbol_rename_changes_fingerprint() -> None:
    first = bound_input("def check():\n    value = 1\n    return value\n")
    second = bound_input("def audit():\n    value = 1\n    return value\n")

    first_findings, _ = process(first, [raw_finding(line=2)])
    second_findings, _ = process(second, [raw_finding(line=2)])

    assert first_findings[0].fingerprint != second_findings[0].fingerprint


def test_inner_symbol_wins_over_outer_symbol() -> None:
    source = "class Box:\n    def run(self):\n        value = 1\n        return value\n"
    bound = bound_input(source)
    location = resolve_symbol_location(bound.files[0], 3)

    assert location is not None
    assert location[1] == "Box.run"


def test_symbol_end_line_beyond_source_is_rejected() -> None:
    source = "def check():\n    value = 1\n    return value\n"
    snapshot = make_snapshot([make_source_file("pkg/a.py", source)])
    understanding = understanding_for(snapshot).model_copy(deep=True)
    understanding.files[0].module.functions[0].end_line = 99

    with pytest.raises(AnalysisInputError) as exc:
        bind_analysis_input(snapshot, understanding, AnalysisLimits())

    assert exc.value.code == "source_integrity_failed"


def test_symbol_end_line_before_start_is_rejected() -> None:
    source = "def check():\n    value = 1\n"
    snapshot = make_snapshot([make_source_file("pkg/a.py", source)])
    understanding = understanding_for(snapshot).model_copy(deep=True)
    function = understanding.files[0].module.functions[0]
    function.line = 2
    function.end_line = 1

    with pytest.raises(AnalysisInputError) as exc:
        bind_analysis_input(snapshot, understanding, AnalysisLimits())

    assert exc.value.code == "source_integrity_failed"


def test_symbol_range_extending_beyond_actual_body_is_rejected() -> None:
    source = "def check():\n    value = 1\n    return value\n" + "".join(
        f"# filler {i}\n" for i in range(4, 21)
    )
    snapshot = make_snapshot([make_source_file("pkg/a.py", source)])
    understanding = understanding_for(snapshot).model_copy(deep=True)
    assert understanding.files[0].module.functions[0].end_line == 3
    mutate_symbol(understanding, "check", end_line=20)

    with pytest.raises(AnalysisInputError) as exc:
        bind_analysis_input(snapshot, understanding, AnalysisLimits())

    assert exc.value.code == "source_integrity_failed"

    clean_bound = bound_input(source)
    assert resolve_symbol_location(clean_bound.files[0], 15) is None
    findings, _ = process(clean_bound, [raw_finding(line=15)])
    fabricated = compute_fingerprint(
        REPOSITORY_ID,
        "pkg/a.py",
        "S307",
        "security",
        '["symbol","check","function"]',
    )
    assert findings[0].location_source != "symbol"
    assert findings[0].symbol_qualified_name is None
    assert findings[0].fingerprint != fabricated


def test_valid_nested_symbols_and_one_line_symbol_are_supported() -> None:
    source = "class Box:\n    def run(self):\n        return 1\n\ndef one(): return 2\n"
    bound = bound_input(source)

    nested = resolve_symbol_location(bound.files[0], 2)
    one_line = resolve_symbol_location(bound.files[0], 5)

    assert nested is not None
    assert nested[1] == "Box.run"
    assert one_line is not None
    assert one_line[1] == "one"


@pytest.mark.parametrize(
    ("source", "line", "expected", "symbol", "fabricated_end"),
    [
        (
            "def outer():\n    def inner():\n        return 1\n    return inner\n",
            3,
            "outer.<locals>.inner",
            "outer.<locals>.inner",
            4,
        ),
        (
            "class Outer:\n    class Inner:\n        value = 1\n",
            2,
            "Outer.Inner",
            "Outer.Inner",
            4,
        ),
        (
            "async def fetch():\n    return 1\n",
            2,
            "fetch",
            "fetch",
            3,
        ),
        (
            "def deco(fn):\n    return fn\n\n@deco\ndef decorated():\n    return 1\n",
            6,
            "decorated",
            "decorated",
            7,
        ),
        (
            "def one(): return 1\n",
            1,
            "one",
            "one",
            2,
        ),
    ],
)
def test_ast_symbol_boundaries_cover_all_definition_forms(
    source: str,
    line: int,
    expected: str,
    symbol: str,
    fabricated_end: int,
) -> None:
    bound = bound_input(source)
    location = resolve_symbol_location(bound.files[0], line)
    assert location is not None
    assert location[1] == expected

    snapshot = make_snapshot([make_source_file("pkg/a.py", source)])
    understanding = understanding_for(snapshot).model_copy(deep=True)
    mutate_symbol(understanding, symbol, end_line=fabricated_end)
    with pytest.raises(AnalysisInputError) as exc:
        bind_analysis_input(snapshot, understanding, AnalysisLimits())
    assert exc.value.code == "source_integrity_failed"


def test_module_variable_anchor_matches_ast_assignment() -> None:
    bound = bound_input("x = 1\nprint(x)\n")

    location = resolve_symbol_location(bound.files[0], 1)

    assert location is not None
    assert location[0] == '["symbol","x","variable"]'
    assert location[1] == "x"


@pytest.mark.parametrize(
    ("source", "qualified_name", "mutated_line"),
    [
        ("x = 1\nprint(x)\n", "x", 2),
        ("value: int = 1\nprint(value)\n", "value", 2),
        (
            "from typing import TypeAlias\nAlias: TypeAlias = int\nprint(Alias)\n",
            "Alias",
            3,
        ),
    ],
)
def test_fabricated_variable_anchors_are_rejected(
    source: str, qualified_name: str, mutated_line: int
) -> None:
    snapshot = make_snapshot([make_source_file("pkg/a.py", source)])
    understanding = understanding_for(snapshot).model_copy(deep=True)
    mutate_variable(understanding, qualified_name, line=mutated_line)

    with pytest.raises(AnalysisInputError) as exc:
        bind_analysis_input(snapshot, understanding, AnalysisLimits())
    assert exc.value.code == "source_integrity_failed"


def test_fabricated_variable_name_is_rejected() -> None:
    snapshot = make_snapshot([make_source_file("pkg/a.py", "x = 1\nprint(x)\n")])
    understanding = understanding_for(snapshot).model_copy(deep=True)
    mutate_variable(understanding, "x", replacement_name="y")

    with pytest.raises(AnalysisInputError) as exc:
        bind_analysis_input(snapshot, understanding, AnalysisLimits())
    assert exc.value.code == "source_integrity_failed"


def test_class_variable_definitions_keep_existing_symbol_behavior() -> None:
    source = "class Box:\n    value = 1\n\nprint(Box.value)\n"

    bound = bound_input(source)
    location = resolve_symbol_location(bound.files[0], 2)

    assert location is not None
    assert location[0] == '["symbol","Box","class"]'
    assert location[1] == "Box"

    snapshot = make_snapshot([make_source_file("pkg/a.py", source)])
    understanding = understanding_for(snapshot).model_copy(deep=True)
    definition = understanding.files[0].module.classes[0].class_definitions[0]
    assert definition.qualified_name == "Box.value"
    definition.line = 3

    with pytest.raises(AnalysisInputError) as exc:
        bind_analysis_input(snapshot, understanding, AnalysisLimits())
    assert exc.value.code == "source_integrity_failed"


def test_finding_outside_symbol_range_uses_non_symbol_location() -> None:
    source = "def check():\n    value = 1\n    return value\n\nprint('outside')\n"
    bound = bound_input(source)

    findings, _ = process(bound, [raw_finding(line=5, evidence="")])

    assert len(findings) == 1
    assert findings[0].location_source == "line_bucket"
    assert findings[0].symbol_qualified_name is None


def test_identical_redacted_anchors_get_distinct_ordinals() -> None:
    bound = bound_input('print(eval("1"))\nprint(eval("1"))\n')
    findings, _ = process(
        bound,
        [
            raw_finding(line=1, evidence='print(eval("1"))'),
            raw_finding(line=2, evidence='print(eval("1"))'),
        ],
    )

    assert [item.location_source for item in findings] == [
        "evidence_anchor",
        "evidence_anchor",
    ]
    assert findings[0].fingerprint != findings[1].fingerprint


def test_line_bucket_is_last_resort_and_uses_ordinals() -> None:
    bound = bound_input('print("x")\nprint("x")\n')
    findings, _ = process(
        bound,
        [
            raw_finding(line=1, evidence=""),
            raw_finding(line=2, evidence=""),
        ],
    )

    assert [item.location_source for item in findings] == ["line_bucket", "line_bucket"]
    assert findings[0].fingerprint != findings[1].fingerprint


def test_static_finding_wins_over_duplicate_ai_candidate() -> None:
    bound = bound_input("def check():\n    value = 1\n    return value\n")
    findings, issues = process(
        bound,
        [
            raw_finding(line=2, source="ruff", severity="medium", evidence="value = 1"),
            raw_finding(
                line=2,
                source="ai",
                severity="critical",
                evidence="value = 1",
            ),
        ],
    )

    assert len(findings) == 1
    assert findings[0].source == "ruff"
    assert findings[0].final_severity == "medium"
    assert any(item.code == "duplicate_merged" for item in issues)


def test_invalid_ai_path_is_rejected_before_persistence() -> None:
    bound = bound_input("def check():\n    value = 1\n    return value\n")
    findings, issues = process(bound, [raw_finding(path="pkg/missing.py", line=2)])

    assert findings == []
    assert any(item.code == "finding_validation_rejected" for item in issues)


def test_unsupported_severity_is_rejected_by_schema() -> None:
    with pytest.raises(ValidationError):
        raw_finding(severity="catastrophic")


@pytest.mark.parametrize(
    ("value", "accepted"),
    [
        (0, False),
        (-1, False),
        (2, True),
        (8, True),
        (9, False),
        (1_000_000, False),
    ],
)
def test_static_tool_config_concurrency_is_bounded(value: int, accepted: bool) -> None:
    if accepted:
        config = StaticToolConfig(max_concurrency=value)
        assert config.max_concurrency == value
        return
    with pytest.raises(ValueError):
        StaticToolConfig(max_concurrency=value)


def test_boolean_concurrency_is_rejected() -> None:
    with pytest.raises(ValueError):
        StaticToolConfig(max_concurrency=True)  # type: ignore[arg-type]
    with pytest.raises(ValidationError):
        Settings(
            _env_file=None,
            DATABASE_URL="sqlite://",
            ANALYSIS_TOOL_CONCURRENCY=True,  # type: ignore[arg-type]
        )


@pytest.mark.parametrize(
    ("value", "accepted"),
    [
        (0, False),
        (-1, False),
        (2, True),
        (8, True),
        (9, False),
        (1_000_000, False),
    ],
)
def test_settings_concurrency_is_bounded(value: int, accepted: bool) -> None:
    if accepted:
        settings = Settings(
            _env_file=None,
            DATABASE_URL="sqlite://",
            ANALYSIS_TOOL_CONCURRENCY=value,
        )
        assert settings.ANALYSIS_TOOL_CONCURRENCY == value
        assert value <= MAX_ANALYSIS_TOOL_CONCURRENCY
        return
    with pytest.raises(ValidationError):
        Settings(
            _env_file=None,
            DATABASE_URL="sqlite://",
            ANALYSIS_TOOL_CONCURRENCY=value,
        )
