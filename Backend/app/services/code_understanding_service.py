"""Service that converts Day 5 source snapshots into structural metadata.

This service is intentionally pure: it consumes a validated
``RepositoryCodeSnapshot`` and returns a strict ``RepositoryCodeUnderstanding``.
It performs no GitHub calls, database access, filesystem access, network I/O,
AI analysis, or source execution.
"""

from __future__ import annotations

from dataclasses import dataclass

from app.core.python_source_parser import (
    PythonParserConfig,
    PythonSourceParseError,
    PythonSourceParser,
    count_source_lines,
)
from app.schemas.code_understanding import (
    ERROR_ISSUE_CODES,
    MAX_EXPRESSION_LENGTH,
    VARIABLE_DEFINITION_KINDS,
    ParsedPythonModule,
    ParseIssue,
    RepositoryCodeUnderstanding,
    RepositorySourceUnderstanding,
    SkippedUnderstandingFile,
    SymbolReference,
)
from app.schemas.repository_code import (
    RepositoryCodeSnapshot,
    RepositorySourceFile,
    validate_commit_sha,
    validate_repository_id,
)


@dataclass(frozen=True)
class CodeUnderstandingConfig:
    """Limits and language gates for one understanding run."""

    supported_extensions: frozenset[str] = frozenset({".py", ".pyi"})
    supported_language: str = "Python"
    max_source_chars: int = 1_000_000
    max_source_lines: int = 50_000
    max_ast_nodes: int = 100_000
    max_nesting_depth: int = 100
    max_symbols_per_file: int = 5_000
    max_symbols_per_repository: int = 50_000
    max_expression_nodes: int = 2_000
    max_normalized_expression_length: int = 2_000

    def __post_init__(self) -> None:
        if not isinstance(self.supported_extensions, frozenset):
            raise TypeError("supported_extensions must be a frozenset")
        if not self.supported_extensions:
            raise ValueError("supported_extensions must not be empty")
        for extension in self.supported_extensions:
            if not isinstance(extension, str) or not extension.startswith("."):
                raise ValueError("supported extensions must start with '.'")
        if not isinstance(self.supported_language, str) or not self.supported_language:
            raise ValueError("supported_language must be a non-empty string")
        for name in (
            "max_source_chars",
            "max_source_lines",
            "max_ast_nodes",
            "max_nesting_depth",
            "max_symbols_per_file",
            "max_symbols_per_repository",
            "max_expression_nodes",
            "max_normalized_expression_length",
        ):
            value = getattr(self, name)
            if not isinstance(value, int) or isinstance(value, bool) or value <= 0:
                raise ValueError(f"{name} must be a positive integer")
        if self.max_normalized_expression_length > MAX_EXPRESSION_LENGTH:
            raise ValueError(
                "max_normalized_expression_length cannot exceed the schema output limit"
            )

    def to_parser_config(self) -> PythonParserConfig:
        return PythonParserConfig(
            max_source_chars=self.max_source_chars,
            max_source_lines=self.max_source_lines,
            max_ast_nodes=self.max_ast_nodes,
            max_nesting_depth=self.max_nesting_depth,
            max_symbols_per_file=self.max_symbols_per_file,
            max_expression_nodes=self.max_expression_nodes,
            max_normalized_expression_length=self.max_normalized_expression_length,
        )


class CodeUnderstandingService:
    """Deterministic, read-only Python structural understanding service."""

    def __init__(
        self,
        config: CodeUnderstandingConfig | None = None,
        parser: PythonSourceParser | None = None,
    ) -> None:
        self.config = config or CodeUnderstandingConfig()
        self.parser = parser or PythonSourceParser(self.config.to_parser_config())

    def understand_repository_code(
        self,
        snapshot: RepositoryCodeSnapshot,
    ) -> RepositoryCodeUnderstanding:
        if not isinstance(snapshot, RepositoryCodeSnapshot):
            raise TypeError("snapshot must be a RepositoryCodeSnapshot")
        self._validate_snapshot(snapshot)

        files = sorted(snapshot.files, key=lambda item: item.file_path)
        day5_skips = sorted(snapshot.skipped_files, key=lambda item: item.file_path)
        file_results: list[RepositorySourceUnderstanding] = []
        skipped_files: list[SkippedUnderstandingFile] = []
        all_symbols: list[SymbolReference] = []

        for skipped in day5_skips:
            issue = ParseIssue(
                code="day5_retrieval_skipped",
                message="The file was skipped during Day 5 retrieval.",
            )
            skipped_files.append(
                SkippedUnderstandingFile(
                    file_path=skipped.file_path,
                    source="day5_retrieval",
                    reason=skipped.reason,
                    issue=issue,
                )
            )

        for source_file in files:
            result = self._understand_file(source_file)
            if result.module is not None:
                symbols = self._symbols_for(source_file, result.module)
                if (
                    len(all_symbols) + len(symbols)
                    > self.config.max_symbols_per_repository
                ):
                    issue = ParseIssue(
                        code="symbol_limit_exceeded",
                        message="The repository exceeds the configured symbol limit.",
                    )
                    result = self._empty_result(
                        source_file,
                        "skipped",
                        issue,
                        line_count=result.line_count,
                    )
                    symbols = []
                else:
                    all_symbols.extend(symbols)

            file_results.append(result)
            if result.parse_status == "skipped" and result.issue is not None:
                skipped_files.append(
                    SkippedUnderstandingFile(
                        file_path=source_file.file_path,
                        source="day6_understanding",
                        reason=result.issue.message,
                        issue=result.issue,
                    )
                )

        skipped_files.sort(key=lambda item: item.file_path)

        parsed_file_count = sum(
            1 for result in file_results if result.parse_status == "parsed"
        )
        skipped_in_files = sum(
            1 for result in file_results if result.parse_status == "skipped"
        )
        error_file_count = sum(
            1 for result in file_results if result.parse_status == "error"
        )
        total_input_files = len(files) + len(day5_skips)
        skipped_file_count = skipped_in_files + len(day5_skips)

        if (
            parsed_file_count + skipped_file_count + error_file_count
            != total_input_files
        ):
            raise RuntimeError("understanding counts failed to reconcile")

        all_symbols.sort(
            key=lambda symbol: (
                symbol.file_path,
                symbol.line,
                symbol.qualified_name,
                symbol.kind,
            )
        )

        return RepositoryCodeUnderstanding(
            repository_id=snapshot.repository_id,
            github_repo_id=snapshot.github_repo_id,
            repository_name=snapshot.repository_name,
            repository_full_name=snapshot.repository_full_name,
            commit_sha=snapshot.commit_sha,
            files=file_results,
            skipped_files=skipped_files,
            symbols=all_symbols,
            total_input_files=total_input_files,
            parsed_file_count=parsed_file_count,
            skipped_file_count=skipped_file_count,
            error_file_count=error_file_count,
            total_function_count=sum(item.function_count for item in file_results),
            total_class_count=sum(item.class_count for item in file_results),
            total_import_count=sum(item.import_count for item in file_results),
        )

    def _validate_snapshot(self, snapshot: RepositoryCodeSnapshot) -> None:
        repository_id = validate_repository_id(snapshot.repository_id)
        commit_sha = validate_commit_sha(snapshot.commit_sha)

        if snapshot.retrieved_file_count != len(snapshot.files):
            raise ValueError("retrieved_file_count does not match snapshot.files")
        expected_selected = len(snapshot.files) + len(snapshot.skipped_files)
        if snapshot.selected_file_count != expected_selected:
            raise ValueError("selected_file_count does not match accounted files")
        if snapshot.total_tree_entries < snapshot.selected_file_count:
            raise ValueError("total_tree_entries is less than selected_file_count")

        seen_paths: set[str] = set()
        for source_file in snapshot.files:
            if source_file.file_path in seen_paths:
                raise ValueError("duplicate file_path in snapshot files")
            seen_paths.add(source_file.file_path)
            if source_file.repository_id != repository_id:
                raise ValueError("source file repository_id does not match snapshot")
            if source_file.commit_sha != commit_sha:
                raise ValueError("source file commit_sha does not match snapshot")
            if source_file.github_repo_id != snapshot.github_repo_id:
                raise ValueError("source file github_repo_id does not match snapshot")
            if source_file.repository_name != snapshot.repository_name:
                raise ValueError("source file repository_name does not match snapshot")

        for skipped in snapshot.skipped_files:
            if skipped.file_path in seen_paths:
                raise ValueError("a file cannot be both retrieved and skipped")
            seen_paths.add(skipped.file_path)

    def _understand_file(
        self, source_file: RepositorySourceFile
    ) -> RepositorySourceUnderstanding:
        line_count = self._line_count(source_file.source_content)
        extension = source_file.file_extension.lower()

        if source_file.detected_language != self.config.supported_language:
            return self._empty_result(
                source_file,
                "skipped",
                ParseIssue(
                    code="unsupported_language",
                    message="The file is not Python source.",
                ),
                line_count=line_count,
            )
        if extension not in self.config.supported_extensions:
            return self._empty_result(
                source_file,
                "skipped",
                ParseIssue(
                    code="unsupported_file_extension",
                    message="The file extension is not supported.",
                ),
                line_count=line_count,
            )

        try:
            module = self.parser.parse(
                source=source_file.source_content,
                file_path=source_file.file_path,
            )
        except PythonSourceParseError as exc:
            status = "error" if exc.code in ERROR_ISSUE_CODES else "skipped"
            return self._empty_result(
                source_file,
                status,
                ParseIssue(
                    code=exc.code,
                    message=exc.message,
                    line=exc.line,
                    offset=exc.offset,
                ),
                line_count=line_count,
            )

        return RepositorySourceUnderstanding(
            repository_id=source_file.repository_id,
            github_repo_id=source_file.github_repo_id,
            repository_name=source_file.repository_name,
            commit_sha=source_file.commit_sha,
            file_path=source_file.file_path,
            file_name=source_file.file_name,
            file_extension=source_file.file_extension,
            detected_language=source_file.detected_language,
            directory_hierarchy=list(source_file.directory_hierarchy),
            line_count=line_count,
            parse_status="parsed",
            issue=None,
            module=module,
            function_count=len(module.functions),
            class_count=len(module.classes),
            import_count=len(module.imports),
        )

    def _empty_result(
        self,
        source_file: RepositorySourceFile,
        status: str,
        issue: ParseIssue,
        *,
        line_count: int,
    ) -> RepositorySourceUnderstanding:
        if status not in ("skipped", "error"):
            raise ValueError("empty results must be skipped or error")
        return RepositorySourceUnderstanding(
            repository_id=source_file.repository_id,
            github_repo_id=source_file.github_repo_id,
            repository_name=source_file.repository_name,
            commit_sha=source_file.commit_sha,
            file_path=source_file.file_path,
            file_name=source_file.file_name,
            file_extension=source_file.file_extension,
            detected_language=source_file.detected_language,
            directory_hierarchy=list(source_file.directory_hierarchy),
            line_count=line_count,
            parse_status=status,
            issue=issue,
            module=None,
            function_count=0,
            class_count=0,
            import_count=0,
        )

    @staticmethod
    def _line_count(source: str) -> int:
        return count_source_lines(source)

    @staticmethod
    def _symbols_for(
        source_file: RepositorySourceFile,
        module: ParsedPythonModule,
    ) -> list[SymbolReference]:
        symbols: list[SymbolReference] = []
        for function in module.functions:
            symbols.append(
                SymbolReference(
                    qualified_name=function.qualified_name,
                    kind="method" if function.is_method else "function",
                    file_path=source_file.file_path,
                    line=function.line,
                )
            )
        for class_item in module.classes:
            symbols.append(
                SymbolReference(
                    qualified_name=class_item.qualified_name,
                    kind="class",
                    file_path=source_file.file_path,
                    line=class_item.line,
                )
            )
        for definition in module.module_definitions:
            if definition.kind in VARIABLE_DEFINITION_KINDS:
                symbols.append(
                    SymbolReference(
                        qualified_name=definition.qualified_name,
                        kind="variable",
                        file_path=source_file.file_path,
                        line=definition.line,
                    )
                )
        return symbols


__all__ = [
    "CodeUnderstandingConfig",
    "CodeUnderstandingService",
]
