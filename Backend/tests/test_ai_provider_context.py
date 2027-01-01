"""Focused tests for bounded, privacy-aware AI provider context."""

from __future__ import annotations

import textwrap
from pathlib import PurePosixPath
from typing import Any

import pytest
from pydantic import ValidationError

from app.core.analysis_config import (
    AIProviderConfig,
    AnalysisConfig,
    AnalysisLimits,
    StaticToolConfig,
)
from app.schemas.analysis import (
    PROMPT_CONTEXT_DESCRIPTION_CHARS,
    PROMPT_CONTEXT_EXCERPT_CHARS,
    PROMPT_CONTEXT_MAX_CHARS,
    PROMPT_CONTEXT_MAX_FILES,
    PROMPT_CONTEXT_MAX_FINDINGS,
    BoundedAnalysisInput,
    ContextSourceExcerpt,
    ContextStaticFinding,
    PromptContext,
    ProviderFindingsEnvelope,
    ProviderResult,
    RawFinding,
    canonical_json,
)
from app.schemas.repository_code import RepositoryCodeSnapshot, RepositorySourceFile
from app.services import code_analysis_service as orchestration_module
from app.services.ai_provider import AIProvider, NoopProvider, build_minimal_context
from app.services.analysis_input_service import bind_analysis_input
from app.services.code_analysis_service import CodeAnalysisService
from app.services.code_understanding_service import CodeUnderstandingService
from app.services.static_analysis_service import StaticAnalysisResult

REPOSITORY_ID = "11111111-1111-1111-1111-111111111111"
COMMIT_SHA = "a" * 40
GITHUB_REPO_ID = 424242


def make_snapshot(files: list[tuple[str, str]]) -> RepositoryCodeSnapshot:
    source_files = []
    for path, source in files:
        normalized = textwrap.dedent(source)
        source_files.append(
            RepositorySourceFile(
                repository_id=REPOSITORY_ID,
                github_repo_id=GITHUB_REPO_ID,
                repository_name="codevanta-test",
                commit_sha=COMMIT_SHA,
                file_path=path,
                file_name=PurePosixPath(path).name,
                file_extension=PurePosixPath(path).suffix,
                detected_language="Python",
                file_size=len(normalized.encode("utf-8")),
                source_content=normalized,
                directory_hierarchy=list(PurePosixPath(path).parts[:-1]),
            )
        )
    return RepositoryCodeSnapshot(
        repository_id=REPOSITORY_ID,
        github_repo_id=GITHUB_REPO_ID,
        repository_name="codevanta-test",
        repository_full_name="acme/codevanta-test",
        commit_sha=COMMIT_SHA,
        files=source_files,
        skipped_files=[],
        total_tree_entries=len(source_files) + 2,
        selected_file_count=len(source_files),
        retrieved_file_count=len(source_files),
    )


def make_bound_input(
    files: list[tuple[str, str]],
    limits: AnalysisLimits | None = None,
) -> BoundedAnalysisInput:
    effective_limits = limits or AnalysisLimits()
    snapshot = make_snapshot(files)
    understanding = CodeUnderstandingService().understand_repository_code(snapshot)
    return bind_analysis_input(snapshot, understanding, effective_limits)


def with_paths(
    input_data: BoundedAnalysisInput, replacements: dict[str, str]
) -> BoundedAnalysisInput:
    """Build a validated input whose file paths are replaced for safety tests."""

    payload = input_data.model_dump(mode="python")
    for file in payload["files"]:
        file["file_path"] = replacements.get(file["file_path"], file["file_path"])
    return BoundedAnalysisInput.model_validate(payload)


def make_finding(
    *,
    path: str = "pkg/a.py",
    line: int = 1,
    rule: str = "S105",
    source: str = "ruff",
    severity: str = "high",
    description: str = "A concise static finding.",
) -> RawFinding:
    return RawFinding(
        source=source,  # type: ignore[arg-type]
        rule_id=rule,
        title=rule,
        description=description,
        file_path=path,
        line_number=line,
        severity=severity,  # type: ignore[arg-type]
        category="security",
        confidence="medium",
    )


def test_context_contains_identity_bounded_excerpts_and_static_findings() -> None:
    input_data = make_bound_input(
        [
            ("pkg/a.py", "def alpha():\n    return 1\n"),
            ("pkg/b.py", "def beta():\n    return 2\n"),
        ]
    )
    findings = [
        make_finding(path="pkg/a.py", rule="S105", source="ruff", severity="high"),
        make_finding(
            path="pkg/b.py",
            rule="B602",
            source="bandit",
            severity="medium",
            description="x" * (PROMPT_CONTEXT_DESCRIPTION_CHARS + 50),
        ),
        make_finding(path="pkg/a.py", rule="AI001", source="ai"),
    ]

    context = build_minimal_context(input_data, findings)

    assert context.repository_id == REPOSITORY_ID
    assert context.commit_sha == COMMIT_SHA
    assert context.raw_finding_count == 3
    assert context.source_text_is_untrusted_data is True
    assert context.file_paths == ["pkg/a.py", "pkg/b.py"]
    assert [item.file_path for item in context.source_excerpts] == context.file_paths
    assert all(
        len(item.content) <= PROMPT_CONTEXT_EXCERPT_CHARS
        for item in context.source_excerpts
    )
    assert [item.source for item in context.static_findings] == ["ruff", "bandit"]
    assert [(item.rule_id, item.severity) for item in context.static_findings] == [
        ("S105", "high"),
        ("B602", "medium"),
    ]
    assert len(context.static_findings[1].description) == (
        PROMPT_CONTEXT_DESCRIPTION_CHARS
    )
    assert context.static_findings[1].description_truncated is True
    assert context.truncation is not None
    assert context.truncation.files_eligible == 2
    assert context.truncation.files_included == 2
    assert context.truncation.files_omitted == 0
    assert context.truncation.findings_eligible == 2
    assert context.truncation.findings_included == 2
    assert context.truncation.findings_omitted == 0
    assert context.truncation.context_chars <= PROMPT_CONTEXT_MAX_CHARS
    assert context.truncation.truncated is True  # concise description was truncated


def test_context_selection_is_deterministic() -> None:
    input_data = make_bound_input(
        [
            ("pkg/z.py", "# z\nZ = 1\n"),
            ("pkg/a.py", "# a\nA = 1\n"),
            ("pkg/m.py", "# m\nM = 1\n"),
        ]
    )
    findings = [
        make_finding(path="pkg/m.py", rule="B001", line=2),
        make_finding(path="pkg/a.py", rule="S105", line=2),
        make_finding(path="pkg/m.py", rule="B002", line=1),
    ]

    first = build_minimal_context(input_data, findings)
    reversed_input = input_data.model_copy(
        update={"files": list(reversed(input_data.files))}
    )
    second = build_minimal_context(reversed_input, list(reversed(findings)))

    assert first.model_dump(mode="json") == second.model_dump(mode="json")
    assert first.file_paths == ["pkg/a.py", "pkg/m.py", "pkg/z.py"]


def test_per_file_excerpt_limit_and_truncation_metadata() -> None:
    long_source = "".join(f"VALUE_{index} = {index}\n" for index in range(500))
    input_data = make_bound_input([("pkg/long.py", long_source)])
    limits = AnalysisLimits(evidence_excerpt_chars=128)

    context = build_minimal_context(input_data, [], limits)

    excerpt = context.source_excerpts[0]
    assert len(excerpt.content) <= 128
    assert excerpt.truncated is True
    assert excerpt.line_start == 1
    assert excerpt.line_end < excerpt.total_lines
    assert context.truncation is not None
    assert context.truncation.excerpt_char_limit == 128
    assert context.truncation.excerpts_truncated == 1
    assert context.truncation.omitted_source_chars > 0
    assert context.truncation.truncated is True


def test_total_context_char_limit_and_schema_bound_are_enforced() -> None:
    files = [
        (f"pkg/file_{index:02d}.py", f"VALUE_{index} = {index}\n" * 12)
        for index in range(12)
    ]
    input_data = make_bound_input(files)
    limits = AnalysisLimits(max_source_chars=1_200)

    context = build_minimal_context(input_data, [], limits)
    serialized = canonical_json(context.model_dump(mode="json"))

    assert context.truncation is not None
    assert context.truncation.context_char_limit == 1_200
    assert context.truncation.context_chars == len(serialized) <= 1_200
    assert context.truncation.files_omitted > 0
    assert context.truncation.omitted_reasons["excerpt_context_char_limit"] > 0
    assert len(context.file_paths) == context.truncation.files_included
    assert context.truncation.truncated is True

    with pytest.raises(ValidationError):
        PromptContext(
            repository_id=REPOSITORY_ID,
            commit_sha=COMMIT_SHA,
            source_excerpts=[
                ContextSourceExcerpt(
                    file_path="pkg/a.py",
                    line_start=1,
                    line_end=2,
                    total_lines=2,
                    content="x" * 40,
                )
            ],
            truncation=context.truncation.model_copy(
                update={"context_char_limit": 10, "context_chars": 10}
            ),
        )


def test_file_and_finding_count_limits_are_enforced() -> None:
    files = [(f"pkg/f{index}.py", f"V{index} = {index}\n") for index in range(5)]
    findings = [
        make_finding(path=f"pkg/f{index}.py", rule=f"R{index}") for index in range(5)
    ]
    input_data = make_bound_input(files)
    limits = AnalysisLimits(max_files=2, max_persisted_findings=2)

    context = build_minimal_context(input_data, findings, limits)

    assert context.truncation is not None
    assert context.truncation.max_files == 2
    assert context.truncation.max_findings == 2
    assert len(context.source_excerpts) == 2
    assert len(context.static_findings) == 2
    assert context.truncation.files_omitted == 3
    assert context.truncation.findings_omitted == 3
    assert context.truncation.omitted_reasons["excerpt_file_limit"] == 3
    assert context.truncation.omitted_reasons["finding_limit"] == 3


def test_secret_sensitive_paths_omitted_and_secrets_redacted() -> None:
    sample_value = "ghp_abcdefghijklmnopqrstuvwxyz0123456789"
    input_data = with_paths(
        make_bound_input(
            [
                ("pkg/safe.py", f'API_KEY = "{sample_value}"\nVALUE = 1\n'),
                ("pkg/also_safe.py", "DATABASE_URL = 'postgres://u:p@db/app'\n"),
                ("extra.py", "A = 1\n"),
                ("extra2.py", "B = 2\n"),
            ]
        ),
        {
            "pkg/also_safe.py": ".env.production",
            "extra.py": "pkg/secrets/api_keys.py",
            "extra2.py": "config/token.pem",
        },
    )
    findings = [
        make_finding(path=".env.production", rule="S105"),
        make_finding(
            path="pkg/safe.py",
            rule="S106",
            description=f'API_KEY = "{sample_value}"',
        ),
    ]

    context = build_minimal_context(input_data, findings)
    serialized = canonical_json(context.model_dump(mode="json"))

    assert [item.file_path for item in context.source_excerpts] == ["pkg/safe.py"]
    assert sample_value not in serialized
    assert "<redacted>" in context.source_excerpts[0].content
    assert context.source_excerpts[0].redaction_applied is True
    assert [item.rule_id for item in context.static_findings] == ["S106"]
    assert sample_value not in context.static_findings[0].description
    assert context.static_findings[0].redaction_applied is True
    assert context.truncation is not None
    assert context.truncation.omitted_reasons["excerpt_secret_sensitive_path"] == 3
    assert context.truncation.omitted_reasons["finding_secret_sensitive_path"] == 1
    assert context.truncation.files_omitted == 3
    assert context.truncation.findings_omitted == 1


def test_content_with_url_credentials_fails_closed() -> None:
    input_data = make_bound_input(
        [
            (
                "pkg/config.py",
                "DATABASE_URL = 'postgres://admin:supersecret@db.internal/app'\n",
            ),
            ("pkg/ok.py", "SAFE = 1\n"),
        ]
    )

    context = build_minimal_context(input_data, [])
    serialized = canonical_json(context.model_dump(mode="json"))

    assert [item.file_path for item in context.source_excerpts] == ["pkg/ok.py"]
    assert "supersecret" not in serialized
    assert context.truncation is not None
    assert context.truncation.omitted_reasons["excerpt_secret_sensitive_content"] == 1


def test_context_excludes_unnecessary_metadata_and_full_source() -> None:
    source = "".join(f"ROW_{index} = {index}\n" for index in range(300))
    input_data = make_bound_input([("pkg/large.py", source)])

    context = build_minimal_context(input_data, [])
    serialized = canonical_json(context.model_dump(mode="json"))

    for excluded in (
        "repository_full_name",
        "github_repo_id",
        "user_id",
        "input_digest",
        "understanding_digest",
        "source_digest",
    ):
        assert excluded not in serialized
    assert context.source_text_is_untrusted_data is True
    assert len(context.source_excerpts[0].content) < len(source)
    assert source[-80:] not in serialized
    assert context.truncation is not None
    assert context.truncation.omitted_source_chars == (
        len(source) - len(context.source_excerpts[0].content)
    )


def test_empty_input_and_no_eligible_parsed_files() -> None:
    empty_input = make_bound_input([])
    empty_context = build_minimal_context(empty_input, [])

    assert empty_context.file_paths == []
    assert empty_context.source_excerpts == []
    assert empty_context.static_findings == []
    assert empty_context.truncation is not None
    assert empty_context.truncation.files_eligible == 0
    assert empty_context.truncation.files_included == 0
    assert empty_context.truncation.truncated is False

    error_input = make_bound_input([("pkg/bad.py", "def broken(:\n")])
    error_context = build_minimal_context(error_input, [make_finding()])

    assert error_context.source_excerpts == []
    assert error_context.truncation is not None
    assert error_context.truncation.files_eligible == 0
    assert error_context.truncation.excerpts_truncated == 0
    assert [item.rule_id for item in error_context.static_findings] == ["S105"]


def test_noop_provider_keeps_zero_context_behavior(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def forbidden_context(*args: Any, **kwargs: Any) -> None:
        raise AssertionError("noop provider must not build prompt context")

    monkeypatch.setattr(
        orchestration_module, "build_minimal_context", forbidden_context
    )
    result = NoopProvider().complete_json(
        None, ProviderFindingsEnvelope, AIProviderConfig()
    )
    assert result.provider_name == "noop"
    assert result.candidates == []
    assert result.prompt_count == 0
    assert NoopProvider().requires_context is False

    class EmptyStatic:
        def run(self, input_data: Any) -> StaticAnalysisResult:
            return StaticAnalysisResult(True, True, [], [])

    service = CodeAnalysisService(
        config=AnalysisConfig(
            limits=AnalysisLimits(),
            static=StaticToolConfig(),
            ai=AIProviderConfig(),
        ),
        static_service=EmptyStatic(),  # type: ignore[arg-type]
        provider=NoopProvider(),
    )
    analyzed = service.analyze(make_snapshot([("pkg/a.py", "X = 1\n")]))
    assert analyzed.findings == []


def test_provider_interface_compatibility_and_backward_compatible_context() -> None:
    legacy = PromptContext(
        repository_id=REPOSITORY_ID,
        commit_sha=COMMIT_SHA,
        file_paths=["pkg/a.py"],
        raw_finding_count=0,
    )
    assert legacy.truncation is not None
    assert legacy.truncation.context_char_limit == PROMPT_CONTEXT_MAX_CHARS
    assert legacy.truncation.excerpt_char_limit == PROMPT_CONTEXT_EXCERPT_CHARS
    assert legacy.truncation.max_files == PROMPT_CONTEXT_MAX_FILES
    assert legacy.truncation.max_findings == PROMPT_CONTEXT_MAX_FINDINGS
    assert legacy.truncation.context_chars == len(
        canonical_json(legacy.model_dump(mode="json"))
    )
    assert legacy.truncation.context_chars <= PROMPT_CONTEXT_MAX_CHARS

    class CompatibleProvider(AIProvider):
        name = "compatible"
        model = "compatible-v1"

        def complete_json(
            self,
            context: PromptContext | None,
            response_model: type[ProviderFindingsEnvelope],
            limits: AIProviderConfig,
        ) -> ProviderResult:
            assert isinstance(context, PromptContext)
            assert response_model is ProviderFindingsEnvelope
            assert isinstance(limits, AIProviderConfig)
            return ProviderResult(provider_name=self.name)

    provider = CompatibleProvider()
    captured = build_minimal_context(make_bound_input([("pkg/a.py", "A = 1\n")]), [])
    result = provider.complete_json(
        captured, ProviderFindingsEnvelope, AIProviderConfig()
    )
    assert result.provider_name == "compatible"
    assert captured.truncation is not None


def test_schema_rejects_oversized_excerpt_and_finding_description() -> None:
    with pytest.raises(ValidationError):
        ContextSourceExcerpt(
            file_path="pkg/a.py",
            line_start=1,
            line_end=1,
            total_lines=1,
            content="x" * (PROMPT_CONTEXT_EXCERPT_CHARS + 1),
        )

    with pytest.raises(ValidationError):
        ContextStaticFinding(
            source="ruff",
            file_path="pkg/a.py",
            rule_id="S105",
            severity="high",
            description="x" * (PROMPT_CONTEXT_DESCRIPTION_CHARS + 1),
        )

    with pytest.raises(ValidationError):
        ContextSourceExcerpt(
            file_path="a" * 2_049,
            line_start=1,
            line_end=1,
            total_lines=1,
        )


def _serialized(context: PromptContext) -> str:
    return canonical_json(context.model_dump(mode="json"))


def _with_truncation(context: PromptContext, **updates: Any) -> dict[str, Any]:
    payload = context.model_dump(mode="json")
    payload["truncation"].update(updates)
    return payload


def test_serialized_budget_includes_all_fields_and_omission_metadata() -> None:
    files = [
        (
            f"pkg/module_{index:02d}/file_{index:02d}.py",
            f"VALUE_{index} = {index}\n" * 8,
        )
        for index in range(40)
    ]
    files.extend((f"pkg/extra_{index:02d}.py", "A = 1\n") for index in range(15))
    replacements = {
        f"pkg/extra_{index:02d}.py": f"pkg/sensitive_{index:02d}/secrets.env"
        for index in range(15)
    }
    input_data = with_paths(make_bound_input(files), replacements)
    findings = [
        make_finding(
            path=f"pkg/module_{index:02d}/file_{index:02d}.py",
            rule=f"R{index}",
            line=2,
        )
        for index in range(40)
    ]
    findings.extend(
        make_finding(path=f"pkg/sensitive_{index:02d}/secrets.env", rule="S105")
        for index in range(15)
    )

    context = build_minimal_context(input_data, findings)
    serialized = _serialized(context)

    assert context.truncation is not None
    assert context.truncation.context_chars == len(serialized)
    assert len(serialized) <= PROMPT_CONTEXT_MAX_CHARS
    assert len(serialized) <= context.truncation.context_char_limit
    for expected_field in (
        "repository_id",
        "commit_sha",
        "file_paths",
        "raw_finding_count",
        "source_excerpts",
        "static_findings",
        "truncation",
        "source_text_is_untrusted_data",
    ):
        assert f'"{expected_field}":' in serialized
    assert context.truncation.omitted_reasons["excerpt_secret_sensitive_path"] == 15
    assert context.truncation.omitted_reasons["finding_secret_sensitive_path"] == 15
    assert sum(context.truncation.omitted_reasons.values()) == (
        context.truncation.files_omitted + context.truncation.findings_omitted
    )
    assert context.truncation.context_chars > sum(
        len(item.content) for item in context.source_excerpts
    ) + sum(len(item.description) for item in context.static_findings)


def test_serialized_payload_exceeding_budget_from_duplicated_paths() -> None:
    files = [(f"pkg/{'d' * 180}_{index:02d}.py", "X = 1\n") for index in range(30)]
    input_data = make_bound_input(files)
    limits = AnalysisLimits(max_source_chars=2_500)

    context = build_minimal_context(input_data, [], limits)
    serialized = _serialized(context)

    assert context.truncation is not None
    assert context.truncation.context_char_limit == 2_500
    assert context.truncation.context_chars == len(serialized) <= 2_500
    assert context.truncation.omitted_reasons["excerpt_context_char_limit"] > 0
    assert len(context.source_excerpts) < len(files)
    # Every included path appears twice: in file_paths and in its excerpt.
    assert sum(len(path) for path in context.file_paths) * 2 + sum(
        len(item.content) for item in context.source_excerpts
    ) < len(serialized)


def test_long_valid_file_paths_are_bounded() -> None:
    long_paths = [
        (f"pkg/{chr(ord('a') + index)}{'p' * 1_990}_{index}.py", "V = 1\n")
        for index in range(20)
    ]
    input_data = make_bound_input(long_paths)

    context = build_minimal_context(input_data, [])
    serialized = _serialized(context)

    assert all(len(path) <= 2_048 for path in context.file_paths)
    assert context.truncation is not None
    assert (
        context.truncation.context_chars == len(serialized) <= PROMPT_CONTEXT_MAX_CHARS
    )
    assert context.file_paths == [item.file_path for item in context.source_excerpts]


def test_inconsistent_truncation_counters_rejected() -> None:
    input_data = make_bound_input([("pkg/a.py", "A = 1\n"), ("pkg/b.py", "B = 2\n")])
    context = build_minimal_context(input_data, [make_finding(path="pkg/a.py")])
    assert context.truncation is not None
    assert context.truncation.files_omitted == 0
    assert context.truncation.findings_omitted == 0
    assert context.truncation.excerpts_truncated == 0
    assert context.truncation.omitted_reasons == {}
    assert context.truncation.truncated is False

    for updates in (
        {"files_included": 3},
        {"files_eligible": 1},
        {"files_omitted": 1},
        {"findings_included": 2},
        {"findings_eligible": 0},
        {"findings_omitted": 1},
        {"excerpts_truncated": 1},
        {"omitted_reasons": {"excerpt_file_limit": 1}},
        {"omitted_reasons": {"excerpt_file_limit": 0}},
        {"omitted_source_chars": 1},
        {"truncated": True},
        {"context_chars": context.truncation.context_chars - 1},
        {"context_char_limit": PROMPT_CONTEXT_MAX_CHARS + 1},
        {"excerpt_char_limit": PROMPT_CONTEXT_EXCERPT_CHARS + 1},
        {"max_files": PROMPT_CONTEXT_MAX_FILES + 1},
        {"max_findings": PROMPT_CONTEXT_MAX_FINDINGS + 1},
    ):
        with pytest.raises(ValidationError):
            PromptContext.model_validate(_with_truncation(context, **updates))


def test_inconsistent_file_path_and_excerpt_relationships_rejected() -> None:
    input_data = make_bound_input([("pkg/a.py", "A = 1\n"), ("pkg/b.py", "B = 2\n")])
    context = build_minimal_context(input_data, [])
    payload = context.model_dump(mode="json")

    bad_payloads = [
        {**payload, "file_paths": list(reversed(payload["file_paths"]))},
        {**payload, "file_paths": [*payload["file_paths"], "pkg/c.py"]},
        {**payload, "file_paths": payload["file_paths"][:1]},
        {
            **payload,
            "file_paths": [payload["file_paths"][0], payload["file_paths"][0]],
        },
    ]
    shifted = context.model_dump(mode="json")
    shifted["source_excerpts"][0]["file_path"] = "pkg/other.py"
    bad_payloads.append(shifted)

    for bad_payload in bad_payloads:
        with pytest.raises(ValidationError):
            PromptContext.model_validate(bad_payload)


def test_exact_budget_boundary() -> None:
    files = [
        (f"pkg/f{index:02d}.py", f"V{index} = {index}\n" * 4) for index in range(8)
    ]
    input_data = make_bound_input(files)
    limits = AnalysisLimits(max_source_chars=999)

    context = build_minimal_context(input_data, [], limits)
    serialized = _serialized(context)
    exact = len(serialized)
    assert exact <= 999

    at_limit = {
        **context.model_dump(mode="json"),
        "truncation": {
            **context.model_dump(mode="json")["truncation"],
            "context_char_limit": exact,
            "context_chars": exact,
        },
    }
    assert len(canonical_json(at_limit)) == exact
    assert PromptContext.model_validate(at_limit).truncation is not None

    below_limit = {
        **at_limit,
        "truncation": {**at_limit["truncation"], "context_char_limit": exact - 1},
    }
    with pytest.raises(ValidationError):
        PromptContext.model_validate(below_limit)

    tighter = build_minimal_context(
        input_data, [], AnalysisLimits(max_source_chars=exact - 1)
    )
    assert tighter.truncation is not None
    assert tighter.truncation.context_chars == len(_serialized(tighter)) <= exact - 1
    assert tighter.truncation.files_omitted >= (context.truncation.files_omitted or 0)


def test_deterministic_output_after_budget_driven_omissions() -> None:
    files = [
        (f"pkg/{'x' * 90}_{index:02d}.py", f"VALUE_{index} = {index}\n" * 6)
        for index in range(25)
    ]
    findings = [
        make_finding(path=f"pkg/{'x' * 90}_{index:02d}.py", rule=f"R{index}", line=2)
        for index in range(25)
    ]
    input_data = make_bound_input(files)
    limits = AnalysisLimits(max_source_chars=3_000)

    first = build_minimal_context(input_data, findings, limits)
    reversed_input = input_data.model_copy(
        update={"files": list(reversed(input_data.files))}
    )
    second = build_minimal_context(reversed_input, list(reversed(findings)), limits)

    assert first.model_dump(mode="json") == second.model_dump(mode="json")
    assert first.truncation is not None
    assert first.truncation.omitted_reasons["excerpt_context_char_limit"] > 0
    assert first.truncation.context_chars == len(_serialized(first)) <= 3_000


def test_raw_finding_count_must_be_at_least_findings_eligible() -> None:
    input_data = make_bound_input([("pkg/a.py", "A = 1\n")])
    findings = [
        make_finding(path="pkg/a.py", rule="S105"),
        make_finding(path="pkg/a.py", rule="B602", source="bandit"),
        make_finding(path="pkg/a.py", rule="AI001", source="ai"),
    ]
    context = build_minimal_context(input_data, findings)
    assert context.truncation is not None
    assert context.raw_finding_count == 3
    assert context.truncation.findings_eligible == 2
    assert PromptContext.model_validate(context.model_dump(mode="json")) == context

    at_boundary = context.model_dump(mode="json")
    at_boundary["raw_finding_count"] = context.truncation.findings_eligible
    assert PromptContext.model_validate(at_boundary).raw_finding_count == 2

    invalid = context.model_dump(mode="json")
    invalid["raw_finding_count"] = context.truncation.findings_eligible - 1
    with pytest.raises(ValidationError, match="raw_finding_count"):
        PromptContext.model_validate(invalid)
