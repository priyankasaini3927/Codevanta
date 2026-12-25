"""Schemas for deterministic structural understanding of Python source.

These models are the Day 6 producer/consumer contract. They describe structure
only: no repository source text is carried forward except bounded, sanitized
docstrings and redacted normalized expressions. No credentials, provider URLs,
tokens, or filesystem paths beyond the Day 5-relative repository path are
included.

Validation is strict for the same reason as the Day 5 schemas: callers must not
rely on implicit coercion of identifiers, hashes, counts, or locations. The
repository-level contract also revalidates file metadata, symbol provenance,
and accounting so that persisted or reconstructed output cannot silently drift.
"""

from __future__ import annotations

from collections import Counter
from pathlib import PurePosixPath
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from app.schemas.repository_code import (
    validate_commit_sha,
    validate_repository_id,
)

ParseIssueCode = Literal[
    "invalid_syntax",
    "source_too_large",
    "source_line_limit_exceeded",
    "ast_node_limit_exceeded",
    "nesting_limit_exceeded",
    "symbol_limit_exceeded",
    "expression_too_long",
    "expression_normalization_failed",
    "unsupported_language",
    "unsupported_file_extension",
    "day5_retrieval_skipped",
    "parse_failed",
]

ParseStatus = Literal["parsed", "skipped", "error"]

MAX_IDENTIFIER_LENGTH = 200
MAX_QUALIFIED_NAME_LENGTH = 2_000
MAX_SIGNATURE_LENGTH = 4_000
MAX_DOCSTRING_LENGTH = 2_000
MAX_MODULE_NAME_LENGTH = 1_000
MAX_EXPRESSION_LENGTH = 2_000
MAX_SYMBOL_QUALIFIED_NAME_LENGTH = 2_000
MAX_IMPORT_COMPONENT_LENGTH = 2_000
MAX_DECORATOR_EXPRESSION_LENGTH = 2_000
MAX_NORMALIZED_STATEMENT_LENGTH = 2_000
MAX_FILE_PATH_LENGTH = 4_096
MAX_ISSUE_MESSAGE_LENGTH = 512
MAX_SKIPPED_REASON_LENGTH = 2_048

ERROR_ISSUE_CODES = frozenset(
    {
        "invalid_syntax",
        "expression_normalization_failed",
        "parse_failed",
    }
)
VARIABLE_DEFINITION_KINDS = frozenset(
    {
        "assignment",
        "annotated_assignment",
        "type_alias",
    }
)


class _StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class PythonDecorator(_StrictModel):
    """A normalized decorator expression attached to a definition."""

    expression: str = Field(min_length=1, max_length=MAX_DECORATOR_EXPRESSION_LENGTH)
    line: int = Field(ge=1)


class PythonParameter(_StrictModel):
    """One normalized function parameter."""

    name: str = Field(min_length=1, max_length=MAX_IDENTIFIER_LENGTH)
    kind: Literal[
        "positional_only",
        "positional_or_keyword",
        "var_args",
        "keyword_only",
        "var_kwargs",
    ]
    annotation: str | None = Field(default=None, max_length=MAX_EXPRESSION_LENGTH)
    default: str | None = Field(default=None, max_length=MAX_EXPRESSION_LENGTH)


class PythonImport(_StrictModel):
    """One import binding, split from multi-alias import statements."""

    kind: Literal["import", "import_from"]
    module: str | None = Field(default=None, max_length=MAX_IMPORT_COMPONENT_LENGTH)
    name: str | None = Field(default=None, max_length=MAX_IMPORT_COMPONENT_LENGTH)
    alias: str | None = Field(default=None, max_length=MAX_IDENTIFIER_LENGTH)
    level: int = Field(ge=0)
    line: int = Field(ge=1)
    normalized_statement: str = Field(
        min_length=1, max_length=MAX_NORMALIZED_STATEMENT_LENGTH
    )


class PythonModuleDefinition(_StrictModel):
    """A binding introduced in a module or class scope."""

    name: str = Field(min_length=1, max_length=MAX_IDENTIFIER_LENGTH)
    kind: Literal[
        "function",
        "async_function",
        "class",
        "assignment",
        "annotated_assignment",
        "type_alias",
    ]
    qualified_name: str = Field(min_length=1, max_length=MAX_QUALIFIED_NAME_LENGTH)
    line: int = Field(ge=1)


class PythonFunction(_StrictModel):
    """A function, method, or nested function with a normalized signature."""

    name: str = Field(min_length=1, max_length=MAX_IDENTIFIER_LENGTH)
    qualified_name: str = Field(min_length=1, max_length=MAX_QUALIFIED_NAME_LENGTH)
    owner_qualified_name: str | None = Field(
        default=None, max_length=MAX_QUALIFIED_NAME_LENGTH
    )
    is_async: bool
    is_method: bool
    method_kind: (
        Literal[
            "instance",
            "staticmethod",
            "classmethod",
            "property",
            "unknown",
        ]
        | None
    ) = None
    decorators: list[PythonDecorator] = Field(default_factory=list)
    parameters: list[PythonParameter] = Field(default_factory=list)
    type_parameters: list[str] = Field(
        default_factory=list,
        description="Bounded normalized type parameter expressions.",
    )
    return_annotation: str | None = Field(
        default=None, max_length=MAX_EXPRESSION_LENGTH
    )
    signature: str = Field(min_length=1, max_length=MAX_SIGNATURE_LENGTH)
    docstring: str | None = Field(default=None, max_length=MAX_DOCSTRING_LENGTH)
    line: int = Field(ge=1)
    end_line: int | None = Field(default=None, ge=1)

    @field_validator("type_parameters")
    @classmethod
    def _validate_type_parameters(cls, values: list[str]) -> list[str]:
        for value in values:
            if not value or len(value) > MAX_EXPRESSION_LENGTH:
                raise ValueError("type parameter is empty or too long")
        return values


class PythonClass(_StrictModel):
    """A class definition with direct methods and nested class definitions."""

    name: str = Field(min_length=1, max_length=MAX_IDENTIFIER_LENGTH)
    qualified_name: str = Field(min_length=1, max_length=MAX_QUALIFIED_NAME_LENGTH)
    owner_qualified_name: str | None = Field(
        default=None, max_length=MAX_QUALIFIED_NAME_LENGTH
    )
    decorators: list[PythonDecorator] = Field(default_factory=list)
    base_classes: list[str] = Field(default_factory=list)
    metaclass: str | None = Field(default=None, max_length=MAX_EXPRESSION_LENGTH)
    type_parameters: list[str] = Field(default_factory=list)
    docstring: str | None = Field(default=None, max_length=MAX_DOCSTRING_LENGTH)
    methods: list[PythonFunction] = Field(default_factory=list)
    class_definitions: list[PythonModuleDefinition] = Field(default_factory=list)
    line: int = Field(ge=1)
    end_line: int | None = Field(default=None, ge=1)

    @field_validator("base_classes", "type_parameters")
    @classmethod
    def _validate_expression_lists(cls, values: list[str]) -> list[str]:
        for value in values:
            if not value or len(value) > MAX_EXPRESSION_LENGTH:
                raise ValueError("normalized expression is empty or too long")
        return values


class ParsedPythonModule(_StrictModel):
    """Structural metadata extracted from one Python source file."""

    module_name: str = Field(min_length=1, max_length=MAX_MODULE_NAME_LENGTH)
    line_count: int = Field(ge=0)
    ast_node_count: int = Field(ge=0)
    module_docstring: str | None = Field(default=None, max_length=MAX_DOCSTRING_LENGTH)
    imports: list[PythonImport] = Field(default_factory=list)
    module_definitions: list[PythonModuleDefinition] = Field(default_factory=list)
    functions: list[PythonFunction] = Field(default_factory=list)
    classes: list[PythonClass] = Field(default_factory=list)


class ParseIssue(_StrictModel):
    """A safe, generic explanation for a skipped or errored file."""

    code: ParseIssueCode
    message: str = Field(min_length=1, max_length=MAX_ISSUE_MESSAGE_LENGTH)
    line: int | None = Field(default=None, ge=0)
    offset: int | None = Field(default=None, ge=0)


class RepositorySourceUnderstanding(_StrictModel):
    """The Day 6 result for one Day 5 source file."""

    repository_id: str = Field(min_length=36, max_length=36)
    github_repo_id: int = Field(gt=0)
    repository_name: str = Field(min_length=1)
    commit_sha: str = Field(min_length=40, max_length=64)
    file_path: str = Field(min_length=1, max_length=MAX_FILE_PATH_LENGTH)
    file_name: str = Field(min_length=1, max_length=MAX_FILE_PATH_LENGTH)
    file_extension: str = Field(min_length=1, max_length=128)
    detected_language: str = Field(min_length=1, max_length=128)
    directory_hierarchy: list[str] = Field(default_factory=list)
    line_count: int = Field(ge=0)
    parse_status: ParseStatus
    issue: ParseIssue | None = None
    module: ParsedPythonModule | None = None
    function_count: int = Field(ge=0)
    class_count: int = Field(ge=0)
    import_count: int = Field(ge=0)

    @field_validator("repository_id")
    @classmethod
    def _validate_repository_id(cls, value: str) -> str:
        return validate_repository_id(value)

    @field_validator("commit_sha")
    @classmethod
    def _validate_commit_sha(cls, value: str) -> str:
        return validate_commit_sha(value)

    @field_validator("directory_hierarchy")
    @classmethod
    def _validate_directory_hierarchy(cls, values: list[str]) -> list[str]:
        for value in values:
            if not value or len(value) > MAX_FILE_PATH_LENGTH:
                raise ValueError("directory hierarchy entry is empty or too long")
        return values

    @model_validator(mode="after")
    def _validate_result_state(self) -> RepositorySourceUnderstanding:
        if self.parse_status == "parsed":
            if self.module is None or self.issue is not None:
                raise ValueError("parsed files require a module and no issue")
            if self.line_count != self.module.line_count:
                raise ValueError("line_count does not match parsed module")
            if self.function_count != len(self.module.functions):
                raise ValueError("function_count does not match parsed module")
            if self.class_count != len(self.module.classes):
                raise ValueError("class_count does not match parsed module")
            if self.import_count != len(self.module.imports):
                raise ValueError("import_count does not match parsed module")
            return self

        if self.module is not None or self.issue is None:
            raise ValueError("non-parsed files require an issue and no module")
        if (
            self.parse_status == "skipped"
            and self.issue.code == "day5_retrieval_skipped"
        ):
            raise ValueError("retrieved files cannot use Day 5 retrieval provenance")
        if self.parse_status == "skipped" and self.issue.code in ERROR_ISSUE_CODES:
            raise ValueError("skipped files cannot use parser error issue codes")
        if self.parse_status == "error" and self.issue.code not in ERROR_ISSUE_CODES:
            raise ValueError("error files require a parser error issue code")
        if self.function_count or self.class_count or self.import_count:
            raise ValueError("non-parsed files must have zero extracted counts")
        return self


class SkippedUnderstandingFile(_StrictModel):
    """A file not parsed, preserving Day 5 and Day 6 skip provenance."""

    file_path: str = Field(min_length=1, max_length=MAX_FILE_PATH_LENGTH)
    source: Literal["day5_retrieval", "day6_understanding"]
    reason: str = Field(min_length=1, max_length=MAX_SKIPPED_REASON_LENGTH)
    issue: ParseIssue | None = None


class SymbolReference(_StrictModel):
    """A deterministic repository-wide symbol index entry."""

    qualified_name: str = Field(
        min_length=1, max_length=MAX_SYMBOL_QUALIFIED_NAME_LENGTH
    )
    kind: Literal["function", "method", "class", "variable"]
    file_path: str = Field(min_length=1, max_length=MAX_FILE_PATH_LENGTH)
    line: int = Field(ge=1)


class RepositoryCodeUnderstanding(_StrictModel):
    """Deterministic structural representation of one commit-pinned snapshot.

    Canonical ordering is part of the contract: ``files`` and ``skipped_files``
    are sorted by ``file_path``; ``symbols`` are sorted by
    ``(file_path, line, qualified_name, kind)``. Reordered payloads are
    rejected even when their contents otherwise reconcile.
    """

    repository_id: str = Field(min_length=36, max_length=36)
    github_repo_id: int = Field(gt=0)
    repository_name: str = Field(min_length=1)
    repository_full_name: str = Field(min_length=1)
    commit_sha: str = Field(min_length=40, max_length=64)
    files: list[RepositorySourceUnderstanding] = Field(default_factory=list)
    skipped_files: list[SkippedUnderstandingFile] = Field(default_factory=list)
    symbols: list[SymbolReference] = Field(default_factory=list)
    total_input_files: int = Field(ge=0)
    parsed_file_count: int = Field(ge=0)
    skipped_file_count: int = Field(ge=0)
    error_file_count: int = Field(ge=0)
    total_function_count: int = Field(ge=0)
    total_class_count: int = Field(ge=0)
    total_import_count: int = Field(ge=0)

    @field_validator("repository_id")
    @classmethod
    def _validate_repository_id(cls, value: str) -> str:
        return validate_repository_id(value)

    @field_validator("commit_sha")
    @classmethod
    def _validate_commit_sha(cls, value: str) -> str:
        return validate_commit_sha(value)

    @model_validator(mode="after")
    def _validate_accounting(self) -> RepositoryCodeUnderstanding:
        file_paths = [item.file_path for item in self.files]
        if len(file_paths) != len(set(file_paths)):
            raise ValueError("file paths must be unique")
        if file_paths != sorted(file_paths):
            raise ValueError("files must be sorted by file_path")
        files_by_path = {item.file_path: item for item in self.files}

        skipped_paths = [item.file_path for item in self.skipped_files]
        if skipped_paths != sorted(skipped_paths):
            raise ValueError("skipped_files must be sorted by file_path")
        symbol_keys = [
            (item.file_path, item.line, item.qualified_name, item.kind)
            for item in self.symbols
        ]
        if symbol_keys != sorted(symbol_keys):
            raise ValueError("symbols must be in deterministic order")

        for item in self.files:
            if item.repository_id != self.repository_id:
                raise ValueError(
                    "file repository_id does not match repository metadata"
                )
            if item.github_repo_id != self.github_repo_id:
                raise ValueError(
                    "file github_repo_id does not match repository metadata"
                )
            if item.repository_name != self.repository_name:
                raise ValueError(
                    "file repository_name does not match repository metadata"
                )
            if item.commit_sha != self.commit_sha:
                raise ValueError("file commit_sha does not match repository metadata")
            path = PurePosixPath(item.file_path)
            if item.file_name != path.name:
                raise ValueError("file_name does not match file_path")
            if item.file_extension != path.suffix:
                raise ValueError("file_extension does not match file_path")
            if item.directory_hierarchy != list(path.parts[:-1]):
                raise ValueError("directory_hierarchy does not match file_path")

        seen_skipped_paths: set[str] = set()
        for skipped in self.skipped_files:
            if skipped.file_path in seen_skipped_paths:
                raise ValueError("skipped file paths must be unique")
            seen_skipped_paths.add(skipped.file_path)
            if skipped.source == "day5_retrieval":
                if skipped.file_path in files_by_path:
                    raise ValueError("a Day 5 skipped file cannot also be retrieved")
                if (
                    skipped.issue is None
                    or skipped.issue.code != "day5_retrieval_skipped"
                ):
                    raise ValueError(
                        "Day 5 skips require Day 5 retrieval issue provenance"
                    )
                continue

            if skipped.issue is None or skipped.issue.code == "day5_retrieval_skipped":
                raise ValueError("Day 6 skips require Day 6 issue provenance")
            if skipped.issue.code in ERROR_ISSUE_CODES:
                raise ValueError("Day 6 skips cannot use parser error issue codes")
            if skipped.reason != skipped.issue.message:
                raise ValueError("Day 6 skip reason must match its issue")
            matching_file = files_by_path.get(skipped.file_path)
            if matching_file is None or matching_file.parse_status != "skipped":
                raise ValueError("Day 6 skip has no matching skipped file result")
            if matching_file.issue != skipped.issue:
                raise ValueError("Day 6 skip issue does not match file result")

        actual_symbols = Counter(
            (item.file_path, item.qualified_name, item.kind, item.line)
            for item in self.symbols
        )
        if any(item.file_path not in files_by_path for item in self.symbols):
            raise ValueError("symbol references an unknown file path")

        expected_symbols: Counter[tuple[str, str, str, int]] = Counter()
        for item in self.files:
            if item.parse_status != "parsed" or item.module is None:
                continue
            for function in item.module.functions:
                kind = "method" if function.is_method else "function"
                expected_symbols[
                    (item.file_path, function.qualified_name, kind, function.line)
                ] += 1
            for class_item in item.module.classes:
                expected_symbols[
                    (
                        item.file_path,
                        class_item.qualified_name,
                        "class",
                        class_item.line,
                    )
                ] += 1
            for definition in item.module.module_definitions:
                if definition.kind in VARIABLE_DEFINITION_KINDS:
                    expected_symbols[
                        (
                            item.file_path,
                            definition.qualified_name,
                            "variable",
                            definition.line,
                        )
                    ] += 1
        if actual_symbols != expected_symbols:
            raise ValueError("symbol index does not reconcile with parsed modules")

        parsed = sum(1 for item in self.files if item.parse_status == "parsed")
        skipped_in_files = sum(
            1 for item in self.files if item.parse_status == "skipped"
        )
        errors = sum(1 for item in self.files if item.parse_status == "error")
        day5_skips = sum(
            1 for item in self.skipped_files if item.source == "day5_retrieval"
        )
        day6_skips = sum(
            1 for item in self.skipped_files if item.source == "day6_understanding"
        )

        if self.parsed_file_count != parsed:
            raise ValueError("parsed_file_count does not match files")
        if self.error_file_count != errors:
            raise ValueError("error_file_count does not match files")
        if self.skipped_file_count != skipped_in_files + day5_skips:
            raise ValueError("skipped_file_count does not match skipped files")
        if day6_skips != skipped_in_files:
            raise ValueError("Day 6 skipped-file records are inconsistent")
        if self.total_input_files != len(self.files) + day5_skips:
            raise ValueError("total_input_files does not match accounted inputs")
        if (
            self.parsed_file_count + self.skipped_file_count + self.error_file_count
            != self.total_input_files
        ):
            raise ValueError("file counts do not reconcile")
        if self.total_function_count != sum(item.function_count for item in self.files):
            raise ValueError("total_function_count does not match files")
        if self.total_class_count != sum(item.class_count for item in self.files):
            raise ValueError("total_class_count does not match files")
        if self.total_import_count != sum(item.import_count for item in self.files):
            raise ValueError("total_import_count does not match files")
        return self


__all__ = [
    "ERROR_ISSUE_CODES",
    "MAX_DECORATOR_EXPRESSION_LENGTH",
    "MAX_DOCSTRING_LENGTH",
    "MAX_EXPRESSION_LENGTH",
    "MAX_FILE_PATH_LENGTH",
    "MAX_IDENTIFIER_LENGTH",
    "MAX_IMPORT_COMPONENT_LENGTH",
    "MAX_ISSUE_MESSAGE_LENGTH",
    "MAX_MODULE_NAME_LENGTH",
    "MAX_NORMALIZED_STATEMENT_LENGTH",
    "MAX_QUALIFIED_NAME_LENGTH",
    "MAX_SIGNATURE_LENGTH",
    "MAX_SKIPPED_REASON_LENGTH",
    "MAX_SYMBOL_QUALIFIED_NAME_LENGTH",
    "VARIABLE_DEFINITION_KINDS",
    "ParseIssue",
    "ParseIssueCode",
    "ParseStatus",
    "ParsedPythonModule",
    "PythonClass",
    "PythonDecorator",
    "PythonFunction",
    "PythonImport",
    "PythonModuleDefinition",
    "PythonParameter",
    "RepositoryCodeUnderstanding",
    "RepositorySourceUnderstanding",
    "SkippedUnderstandingFile",
    "SymbolReference",
]
