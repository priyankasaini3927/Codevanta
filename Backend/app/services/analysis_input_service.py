"""Bind Day 5 source snapshots to regenerated Day 6 understanding.

This service is pure: no network, filesystem, subprocess, AI, or database I/O.
It fails closed unless the complete file universe and source integrity reconcile.
"""

from __future__ import annotations

import ast
import hashlib
import unicodedata
from collections import defaultdict
from typing import Any, Literal

from app.core.analysis_config import AnalysisLimits
from app.core.exceptions import AppException
from app.core.python_source_parser import count_source_lines
from app.schemas.analysis import (
    BoundedAnalysisInput,
    BoundedSourceFile,
    FileReconciliationReport,
    canonical_json,
    validate_finding_path,
)
from app.schemas.code_understanding import (
    VARIABLE_DEFINITION_KINDS,
    RepositoryCodeUnderstanding,
    RepositorySourceUnderstanding,
)
from app.schemas.repository_code import (
    RepositoryCodeSnapshot,
    RepositorySourceFile,
    validate_commit_sha,
    validate_repository_id,
)


class AnalysisInputError(AppException):
    """Safe exception for invalid or drifting analysis input."""

    status_code = 400
    code = "analysis_input_invalid"
    message = "Analysis input failed validation."


def _fail(code: str, message: str) -> None:
    raise AnalysisInputError(message=message, code=code)


def _digest(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def _canonical_text(value: str) -> str:
    return unicodedata.normalize("NFC", value)


def validate_snapshot_accounting(snapshot: RepositoryCodeSnapshot) -> None:
    """Revalidate Day 5 accounting before comparing it with Day 6."""

    repository_id = validate_repository_id(snapshot.repository_id)
    commit_sha = validate_commit_sha(snapshot.commit_sha)

    if snapshot.retrieved_file_count != len(snapshot.files):
        _fail("analysis_input_mismatch", "retrieved_file_count does not match files")
    if snapshot.selected_file_count != len(snapshot.files) + len(
        snapshot.skipped_files
    ):
        _fail(
            "analysis_input_mismatch",
            "selected_file_count does not match accounted files",
        )
    if snapshot.total_tree_entries < snapshot.selected_file_count:
        _fail(
            "analysis_input_mismatch",
            "total_tree_entries is less than selected_file_count",
        )

    seen: set[str] = set()
    for source_file in snapshot.files:
        path = _validate_path(source_file.file_path)
        if path in seen:
            _fail("analysis_input_mismatch", "duplicate retrieved file path")
        seen.add(path)
        if source_file.repository_id != repository_id:
            _fail(
                "analysis_input_mismatch",
                "source file repository_id does not match snapshot",
            )
        if source_file.commit_sha != commit_sha:
            _fail(
                "analysis_input_mismatch",
                "source file commit_sha does not match snapshot",
            )
        if source_file.github_repo_id != snapshot.github_repo_id:
            _fail(
                "analysis_input_mismatch",
                "source file github_repo_id does not match snapshot",
            )
        if source_file.repository_name != snapshot.repository_name:
            _fail(
                "analysis_input_mismatch",
                "source file repository_name does not match snapshot",
            )
        if source_file.file_name != path.rsplit("/", 1)[-1]:
            _fail("source_integrity_failed", "file_name does not match file_path")
        expected_extension = (
            "." + path.rsplit(".", 1)[-1] if "." in path.rsplit("/", 1)[-1] else ""
        )
        if source_file.file_extension != expected_extension:
            _fail("source_integrity_failed", "file_extension does not match file_path")
        if source_file.directory_hierarchy != path.split("/")[:-1]:
            _fail(
                "source_integrity_failed",
                "directory_hierarchy does not match file_path",
            )

    for skipped in snapshot.skipped_files:
        path = _validate_path(skipped.file_path)
        if path in seen:
            _fail(
                "analysis_input_mismatch", "a file cannot be both retrieved and skipped"
            )
        seen.add(path)


def _validate_path(value: str) -> str:
    try:
        return validate_finding_path(_canonical_text(value))
    except ValueError as exc:
        raise AnalysisInputError(
            message="A repository path failed validation.",
            code="analysis_input_invalid",
        ) from exc


def _paths(values: list[Any]) -> list[str]:
    return sorted(item.file_path for item in values)


def reconcile_file_universe(
    snapshot: RepositoryCodeSnapshot,
    understanding: RepositoryCodeUnderstanding,
) -> FileReconciliationReport:
    """Prove exact Day 5/Day 6 file accounting with documented exceptions."""

    if snapshot.repository_id != understanding.repository_id:
        _fail("analysis_input_mismatch", "repository_id does not match")
    if snapshot.github_repo_id != understanding.github_repo_id:
        _fail("analysis_input_mismatch", "github_repo_id does not match")
    if snapshot.repository_name != understanding.repository_name:
        _fail("analysis_input_mismatch", "repository_name does not match")
    if snapshot.repository_full_name != understanding.repository_full_name:
        _fail("analysis_input_mismatch", "repository_full_name does not match")
    if snapshot.commit_sha != understanding.commit_sha:
        _fail("analysis_input_mismatch", "commit_sha does not match")

    validate_snapshot_accounting(snapshot)

    s_files = [file.file_path for file in snapshot.files]
    s_skips = [item.file_path for item in snapshot.skipped_files]
    u_files = [file.file_path for file in understanding.files]
    u_day5_skips = [
        item.file_path
        for item in understanding.skipped_files
        if item.source == "day5_retrieval"
    ]
    u_day6_skips = [
        item.file_path
        for item in understanding.skipped_files
        if item.source == "day6_understanding"
    ]

    if len(s_files) != len(set(s_files)) or len(s_skips) != len(set(s_skips)):
        _fail("analysis_input_mismatch", "Day 5 paths must be unique")
    if len(u_files) != len(set(u_files)) or len(u_files) != len(understanding.files):
        _fail("analysis_input_mismatch", "Day 6 file paths must be unique")
    if len(u_day5_skips) != len(set(u_day5_skips)):
        _fail("analysis_input_mismatch", "Day 5 skip paths must be unique in Day 6")
    if len(u_day6_skips) != len(set(u_day6_skips)):
        _fail("analysis_input_mismatch", "Day 6 skip paths must be unique")

    parsed_paths = [
        file.file_path for file in understanding.files if file.parse_status == "parsed"
    ]
    skipped_in_files = [
        file.file_path for file in understanding.files if file.parse_status == "skipped"
    ]
    error_paths = [
        file.file_path for file in understanding.files if file.parse_status == "error"
    ]

    if set(s_files) & set(s_skips):
        _fail("analysis_input_mismatch", "Day 5 file and skip sets overlap")
    if set(u_files) != set(s_files):
        _fail("analysis_input_mismatch", "Day 5 and Day 6 file sets are not equal")
    if set(u_day5_skips) != set(s_skips):
        _fail("analysis_input_mismatch", "Day 5 skip sets are not equal")
    if set(u_day6_skips) != set(skipped_in_files):
        _fail("analysis_input_mismatch", "Day 6 skip sets are not equal")
    if set(error_paths) & set(u_day6_skips):
        _fail("analysis_input_mismatch", "errored files cannot also be Day 6 skips")
    if set(parsed_paths) | set(skipped_in_files) | set(error_paths) != set(u_files):
        _fail("analysis_input_mismatch", "Day 6 parse statuses do not partition files")
    if len(parsed_paths) + len(skipped_in_files) + len(error_paths) != len(u_files):
        _fail("analysis_input_mismatch", "Day 6 parse counts do not reconcile")

    for skip in understanding.skipped_files:
        if skip.source == "day5_retrieval":
            if skip.issue is None or skip.issue.code != "day5_retrieval_skipped":
                _fail("analysis_input_mismatch", "Day 5 skip provenance is invalid")
        else:
            if skip.issue is None or skip.issue.code == "day5_retrieval_skipped":
                _fail("analysis_input_mismatch", "Day 6 skip provenance is invalid")
            match = next(
                (f for f in understanding.files if f.file_path == skip.file_path), None
            )
            if (
                match is None
                or match.parse_status != "skipped"
                or match.issue != skip.issue
            ):
                _fail(
                    "analysis_input_mismatch", "Day 6 skip has no matching file result"
                )

    return FileReconciliationReport(
        day5_file_paths=sorted(s_files),
        day5_skipped_paths=sorted(s_skips),
        day6_file_paths=sorted(u_files),
        day6_day5_skipped_paths=sorted(u_day5_skips),
        day6_day6_skipped_paths=sorted(u_day6_skips),
        parsed_paths=sorted(parsed_paths),
        skipped_paths=sorted(set(s_skips) | set(skipped_in_files)),
        error_paths=sorted(error_paths),
    )


def understanding_digest(understanding: RepositoryCodeUnderstanding) -> str:
    """Return a canonical digest of the strict Day 6 structure."""

    return _digest(canonical_json(understanding.model_dump(mode="json")))


def compute_input_digest(
    snapshot: RepositoryCodeSnapshot,
    understanding: RepositoryCodeUnderstanding,
    struct_digest: str,
) -> str:
    """Return a canonical digest of all commit-pinned analysis inputs."""

    files = sorted(
        [
            [
                file.file_path,
                _digest(file.source_content),
                count_source_lines(file.source_content),
            ]
            for file in snapshot.files
        ],
        key=lambda item: item[0],
    )
    skipped = sorted(
        [[item.file_path, item.reason] for item in snapshot.skipped_files],
        key=lambda item: item[0],
    )
    payload = [
        "codevanta.analysis.input.v1",
        snapshot.repository_id,
        snapshot.commit_sha,
        files,
        skipped,
        struct_digest,
    ]
    return _digest(canonical_json(payload))


_AstContextKind = Literal["module", "class", "function"]
_AstBoundaryKey = tuple[str, str, int]


def _ast_qualified_name(
    context_qualified_name: str | None,
    context_kind: _AstContextKind,
    name: str,
) -> str:
    """Reproduce Day 6 qualified names without interpreting repository source."""

    if context_qualified_name is None:
        return name
    if context_kind == "function":
        return f"{context_qualified_name}.<locals>.{name}"
    return f"{context_qualified_name}.{name}"


def _parse_source_ast(source: str, file_path: str) -> ast.AST:
    """Parse a source snapshot without ever executing repository source."""

    try:
        return ast.parse(source, filename=file_path)
    except (SyntaxError, ValueError, MemoryError, RecursionError):
        _fail(
            "source_integrity_failed",
            "source could not be parsed for symbol validation",
        )


def _collect_ast_symbol_boundaries(
    source: str,
    file_path: str,
) -> dict[_AstBoundaryKey, list[int | None]]:
    """Derive authoritative function/class boundaries from a parsed AST.

    ``ast.parse`` only builds a syntax tree; repository source is never
    executed. Boundaries are keyed the same way Day 6 symbols are consumed:
    qualified name, normalized kind, and start line.
    """

    tree = _parse_source_ast(source, file_path)
    boundaries: dict[_AstBoundaryKey, list[int | None]] = defaultdict(list)

    def visit(
        node: ast.AST,
        context_qualified_name: str | None,
        context_kind: _AstContextKind,
    ) -> None:
        for child in ast.iter_child_nodes(node):
            if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef)):
                qualified_name = _ast_qualified_name(
                    context_qualified_name,
                    context_kind,
                    child.name,
                )
                kind = "method" if context_kind == "class" else "function"
                boundaries[(qualified_name, kind, child.lineno)].append(
                    getattr(child, "end_lineno", None)
                )
                visit(child, qualified_name, "function")
            elif isinstance(child, ast.ClassDef):
                qualified_name = _ast_qualified_name(
                    context_qualified_name,
                    context_kind,
                    child.name,
                )
                boundaries[(qualified_name, "class", child.lineno)].append(
                    getattr(child, "end_lineno", None)
                )
                visit(child, qualified_name, "class")
            else:
                visit(child, context_qualified_name, context_kind)

    try:
        visit(tree, None, "module")
    except (MemoryError, RecursionError):
        _fail("source_integrity_failed", "source exceeded symbol validation limits")
    return dict(boundaries)


_AstVariableKey = tuple[str, int]


def _collect_ast_variable_symbols(source: str, file_path: str) -> set[_AstVariableKey]:
    """Derive exact-line variable anchors from module/class AST assignments.

    Day 6 records assignments at module and class scope only; assignments
    inside function bodies are deliberately not part of that contract. Names
    and qualified names are reproduced without interpreting repository source.
    """

    tree = _parse_source_ast(source, file_path)
    symbols: set[_AstVariableKey] = set()
    type_alias_node = getattr(ast, "TypeAlias", None)

    def record_target(
        target: ast.AST,
        context_qualified_name: str | None,
        context_kind: _AstContextKind,
    ) -> None:
        stack: list[ast.AST] = [target]
        while stack:
            node = stack.pop()
            if isinstance(node, ast.Name):
                symbols.add(
                    (
                        _ast_qualified_name(
                            context_qualified_name, context_kind, node.id
                        ),
                        getattr(node, "lineno", 1),
                    )
                )
            elif isinstance(node, (ast.Tuple, ast.List)):
                stack.extend(reversed(list(node.elts)))

    def visit(
        node: ast.AST,
        context_qualified_name: str | None,
        context_kind: _AstContextKind,
    ) -> None:
        for child in ast.iter_child_nodes(node):
            if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef)):
                # Day 6 does not index assignments inside function scopes.
                continue
            if isinstance(child, ast.ClassDef):
                qualified_name = _ast_qualified_name(
                    context_qualified_name, context_kind, child.name
                )
                visit(child, qualified_name, "class")
                continue
            if isinstance(child, ast.Assign):
                for target in child.targets:
                    record_target(target, context_qualified_name, context_kind)
                continue
            if isinstance(child, ast.AnnAssign):
                record_target(child.target, context_qualified_name, context_kind)
                continue
            if type_alias_node is not None and isinstance(child, type_alias_node):
                name = getattr(child, "name", None)
                if isinstance(name, ast.Name):
                    symbols.add(
                        (
                            _ast_qualified_name(
                                context_qualified_name, context_kind, name.id
                            ),
                            getattr(child, "lineno", getattr(name, "lineno", 1)),
                        )
                    )
                continue
            visit(child, context_qualified_name, context_kind)

    try:
        visit(tree, None, "module")
    except (MemoryError, RecursionError):
        _fail("source_integrity_failed", "source exceeded variable validation limits")
    return symbols


def _validate_ast_symbol_boundaries(
    source: str,
    file_path: str,
    understood_file: RepositorySourceUnderstanding,
) -> None:
    """Reject Day 6 symbol boundaries that disagree with the actual AST."""

    module = understood_file.module
    if module is None:
        return
    boundaries = _collect_ast_symbol_boundaries(source, file_path)
    variables = _collect_ast_variable_symbols(source, file_path)
    for qualified_name, kind, start_line, end_line in understanding_symbols(
        understood_file
    ):
        # Day 6 variables intentionally carry no end line and remain exact-line
        # anchors. Validate the name and exact line, but never invent a range.
        if kind == "variable":
            if (qualified_name, start_line) not in variables:
                _fail(
                    "source_integrity_failed",
                    "variable anchor does not match the parsed source",
                )
            continue
        actual_ends = boundaries.get((qualified_name, kind, start_line))
        if actual_ends is None:
            _fail("source_integrity_failed", "symbol does not match the parsed source")
        if end_line is None:
            # Preserve the established safe behavior: symbols without an
            # end_line are used only at their exact start line.
            continue
        if not any(actual == end_line for actual in actual_ends):
            _fail(
                "source_integrity_failed",
                "symbol boundary does not match the parsed source",
            )

    # Day 6 also records class-scope variable definitions. They are not part of
    # the Day 7 symbol index, but validating them here keeps the whole variable
    # definition set tied to the source snapshot without changing its behavior.
    for class_item in module.classes:
        for definition in class_item.class_definitions:
            if definition.kind not in VARIABLE_DEFINITION_KINDS:
                continue
            if (definition.qualified_name, definition.line) not in variables:
                _fail(
                    "source_integrity_failed",
                    "class variable anchor does not match the parsed source",
                )


def _validate_file_integrity(
    source_file: RepositorySourceFile,
    understood_file: RepositorySourceUnderstanding,
    limits: AnalysisLimits,
) -> BoundedSourceFile:
    path = _validate_path(source_file.file_path)
    if _validate_path(understood_file.file_path) != path:
        _fail("analysis_input_mismatch", "file_path does not match between stages")

    source_bytes = source_file.source_content.encode("utf-8")
    if len(source_bytes) > limits.max_source_bytes:
        _fail("source_integrity_failed", "source file exceeds the byte limit")
    if len(source_file.source_content) > limits.max_source_chars:
        _fail("source_integrity_failed", "source file exceeds the character limit")
    if len(source_bytes) != source_file.file_size:
        _fail(
            "source_integrity_failed", "source file size does not match Day 5 metadata"
        )

    line_count = count_source_lines(source_file.source_content)
    if line_count > limits.max_source_lines:
        _fail("source_integrity_failed", "source file exceeds the line limit")
    if line_count != understood_file.line_count:
        _fail(
            "source_integrity_failed", "source line count does not match Day 6 output"
        )
    if understood_file.repository_id != source_file.repository_id:
        _fail("analysis_input_mismatch", "file repository_id does not match")
    if understood_file.github_repo_id != source_file.github_repo_id:
        _fail("analysis_input_mismatch", "file github_repo_id does not match")
    if understood_file.repository_name != source_file.repository_name:
        _fail("analysis_input_mismatch", "file repository_name does not match")
    if understood_file.commit_sha != source_file.commit_sha:
        _fail("analysis_input_mismatch", "file commit_sha does not match")
    if understood_file.file_name != source_file.file_name:
        _fail("source_integrity_failed", "file_name does not match")
    if understood_file.file_extension != source_file.file_extension:
        _fail("source_integrity_failed", "file_extension does not match")
    if understood_file.detected_language != source_file.detected_language:
        _fail("source_integrity_failed", "detected_language does not match")
    if understood_file.directory_hierarchy != source_file.directory_hierarchy:
        _fail("source_integrity_failed", "directory_hierarchy does not match")

    if understood_file.parse_status == "parsed":
        if understood_file.module is None:
            _fail("analysis_input_mismatch", "parsed file has no module")
        for _name, _kind, start_line, end_line in understanding_symbols(
            understood_file
        ):
            if start_line < 1 or start_line > line_count:
                _fail(
                    "source_integrity_failed", "symbol start line is outside the source"
                )
            if end_line is not None:
                if end_line < start_line:
                    _fail(
                        "source_integrity_failed", "symbol end line precedes start line"
                    )
                if end_line > line_count:
                    _fail(
                        "source_integrity_failed",
                        "symbol end line exceeds source line count",
                    )
        _validate_ast_symbol_boundaries(
            source_file.source_content,
            path,
            understood_file,
        )

    return BoundedSourceFile(
        file_path=path,
        source_content=source_file.source_content,
        line_count=line_count,
        source_digest=_digest(source_file.source_content),
        file_size=source_file.file_size,
        understanding=understood_file,
    )


def understanding_symbols(
    understood_file: RepositorySourceUnderstanding,
) -> list[tuple[str, str, int, int | None]]:
    """Return (qualified_name, kind, start_line, end_line) tuples for validation."""

    symbols: list[tuple[str, str, int, int | None]] = []
    module = understood_file.module
    if module is None:
        return symbols
    for function in module.functions:
        symbols.append(
            (
                function.qualified_name,
                "method" if function.is_method else "function",
                function.line,
                function.end_line,
            )
        )
    for class_item in module.classes:
        symbols.append(
            (class_item.qualified_name, "class", class_item.line, class_item.end_line)
        )
        for method in class_item.methods:
            symbols.append(
                (
                    method.qualified_name,
                    "method" if method.is_method else "function",
                    method.line,
                    method.end_line,
                )
            )
        for nested in class_item.class_definitions:
            if nested.kind == "class":
                symbols.append((nested.qualified_name, "class", nested.line, None))
    for definition in module.module_definitions:
        if definition.kind in VARIABLE_DEFINITION_KINDS:
            symbols.append(
                (definition.qualified_name, "variable", definition.line, None)
            )
    return symbols


def bind_analysis_input(
    snapshot: RepositoryCodeSnapshot,
    understanding: RepositoryCodeUnderstanding,
    limits: AnalysisLimits,
) -> BoundedAnalysisInput:
    """Bind a validated Day 5 snapshot to its regenerated Day 6 understanding."""

    if len(snapshot.files) > limits.max_files:
        _fail("analysis_input_invalid", "snapshot exceeds the analyzed file limit")

    report = reconcile_file_universe(snapshot, understanding)
    understood_by_path = {file.file_path: file for file in understanding.files}
    files = [
        _validate_file_integrity(
            source_file, understood_by_path[source_file.file_path], limits
        )
        for source_file in sorted(snapshot.files, key=lambda item: item.file_path)
    ]

    struct_digest = understanding_digest(understanding)
    return BoundedAnalysisInput(
        repository_id=snapshot.repository_id,
        github_repo_id=snapshot.github_repo_id,
        repository_name=snapshot.repository_name,
        repository_full_name=snapshot.repository_full_name,
        commit_sha=snapshot.commit_sha,
        input_digest=compute_input_digest(snapshot, understanding, struct_digest),
        understanding_digest=struct_digest,
        files=files,
        skipped_paths=report.skipped_paths,
        error_paths=report.error_paths,
        reconciliation=report,
    )


__all__ = [
    "AnalysisInputError",
    "bind_analysis_input",
    "compute_input_digest",
    "reconcile_file_universe",
    "understanding_digest",
    "validate_snapshot_accounting",
]
