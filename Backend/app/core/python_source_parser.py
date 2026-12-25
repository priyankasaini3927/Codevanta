"""Resource-bounded structural parsing of Python source with ``ast``.

The repository source string is treated as untrusted data. It is parsed into an
AST but never executed, imported, compiled by this module, evaluated, or used
to resolve module paths. Structural values are normalized with bounded
``ast.unparse`` calls and converted into strict Day 6 schemas.

A lexical preflight rejects obvious size, indentation, delimiter, lambda,
f-string, unary, binary, comparison, boolean, and conditional-expression
excesses before ``ast.parse`` is called. It is a heuristic, not a guarantee:
CPython's parser can still consume resources or hit parser-stack limits while
building an AST for an accepted file. The bounded post-parse traversal remains
a required second line of defense, and parser failures are converted to
generic structured issues.

Docstring sanitization is likewise best-effort structural redaction, not
semantic secret detection: it preserves useful documentation while removing
common secret shapes, PEM blocks, and long base64-like tokens, including
uppercase-only tokens.
"""

from __future__ import annotations

import ast
import re
from copy import deepcopy
from dataclasses import dataclass
from pathlib import PurePosixPath
from typing import Literal, NoReturn

from app.schemas.code_understanding import (
    MAX_DECORATOR_EXPRESSION_LENGTH,
    MAX_DOCSTRING_LENGTH,
    MAX_EXPRESSION_LENGTH,
    MAX_IDENTIFIER_LENGTH,
    MAX_IMPORT_COMPONENT_LENGTH,
    MAX_MODULE_NAME_LENGTH,
    MAX_NORMALIZED_STATEMENT_LENGTH,
    MAX_QUALIFIED_NAME_LENGTH,
    MAX_SIGNATURE_LENGTH,
    ParsedPythonModule,
    ParseIssueCode,
    PythonClass,
    PythonDecorator,
    PythonFunction,
    PythonImport,
    PythonModuleDefinition,
    PythonParameter,
)

_DEFAULT_MAX_SOURCE_CHARS = 1_000_000
_DEFAULT_MAX_SOURCE_LINES = 50_000
_DEFAULT_MAX_AST_NODES = 100_000
_DEFAULT_MAX_NESTING_DEPTH = 100
_DEFAULT_MAX_SYMBOLS_PER_FILE = 5_000
_DEFAULT_MAX_EXPRESSION_NODES = 2_000
_DEFAULT_MAX_NORMALIZED_EXPRESSION_LENGTH = 2_000

_REDACTED_STRING = "<redacted>"
_REDACTED_BYTES = b"<redacted>"
_DOCSTRING_TRUNCATION_MARKER = "\n[truncated]"

_SECRET_DOCSTRING_PATTERNS = (
    re.compile(r"\b(?:gh[pousr]_[A-Za-z0-9]{16,}|github_pat_[A-Za-z0-9_]{20,})\b"),
    re.compile(r"\bxox[baprs]-[A-Za-z0-9-]{10,}\b"),
    re.compile(r"\b(?:AKIA|ASIA)[A-Z0-9]{16}\b"),
    re.compile(r"\bsk-[A-Za-z0-9_-]{16,}\b"),
    re.compile(r"\beyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\b"),
)
_SECRET_ASSIGNMENT_PATTERN = re.compile(
    r"(?i)\b(api[_-]?key|token|secret|password|passwd|authorization)"
    r"\s*[:=]\s*['\"]?[^\s'\"]{4,}"
)
_BEARER_PATTERN = re.compile(r"(?i)\bBearer\s+[A-Za-z0-9._-]{8,}")
_PEM_BLOCK_PATTERN = re.compile(
    r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----.*?-----END [A-Z0-9 ]*PRIVATE KEY-----",
    re.DOTALL,
)
_BASE64_LIKE_TOKEN_PATTERN = re.compile(
    r"(?<![A-Za-z0-9+/])[A-Za-z0-9+/]{32,}={0,2}(?![A-Za-z0-9+/])"
)

_STRING_PREFIX_CHARS = frozenset("rRbBuUfF")
_COMPOUND_KEYWORDS = frozenset(
    {
        "async",
        "case",
        "class",
        "def",
        "elif",
        "else",
        "except",
        "finally",
        "for",
        "if",
        "match",
        "try",
        "while",
        "with",
    }
)
_EXPRESSION_DEPTH_KEYWORDS = frozenset(
    {"not", "if", "else", "await", "yield", "and", "or", "is", "in"}
)
_TWO_CHAR_OPERATORS = frozenset({"**", "//", "<<", ">>", "<=", ">=", "==", "!=", ":="})
_ONE_CHAR_OPERATORS = frozenset("+-~*/@|&^%<>")
_METHOD_DECORATOR_NAMES = {
    "staticmethod": "staticmethod",
    "classmethod": "classmethod",
    "property": "property",
}
_FUNCTOOLS_DECORATOR_NAMES = {"cached_property": "property"}
_PROPERTY_ATTRIBUTE_NAMES = frozenset({"setter", "deleter", "getter"})
_TYPE_ALIAS_CLASSES = tuple(
    candidate
    for candidate in (getattr(ast, "TypeAlias", None),)
    if candidate is not None
)


class PythonSourceParseError(Exception):
    """A file-local parse failure with a safe, structured issue code."""

    def __init__(
        self,
        code: ParseIssueCode,
        message: str,
        *,
        line: int | None = None,
        offset: int | None = None,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.line = line
        self.offset = offset


@dataclass(frozen=True)
class PythonParserConfig:
    """Hard limits applied before, during, and after AST construction."""

    max_source_chars: int = _DEFAULT_MAX_SOURCE_CHARS
    max_source_lines: int = _DEFAULT_MAX_SOURCE_LINES
    max_ast_nodes: int = _DEFAULT_MAX_AST_NODES
    max_nesting_depth: int = _DEFAULT_MAX_NESTING_DEPTH
    max_symbols_per_file: int = _DEFAULT_MAX_SYMBOLS_PER_FILE
    max_expression_nodes: int = _DEFAULT_MAX_EXPRESSION_NODES
    max_normalized_expression_length: int = _DEFAULT_MAX_NORMALIZED_EXPRESSION_LENGTH

    def __post_init__(self) -> None:
        for name in (
            "max_source_chars",
            "max_source_lines",
            "max_ast_nodes",
            "max_nesting_depth",
            "max_symbols_per_file",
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


@dataclass(frozen=True)
class _Context:
    kind: Literal["module", "class", "function"]
    qualified_name: str | None
    class_node_id: int | None = None


@dataclass
class _StringState:
    quote: str
    triple: bool
    fstring: bool
    escaped: bool = False
    brace_depth: int = 0


class _LiteralRedactor(ast.NodeTransformer):
    """Replace string/bytes literal values while preserving expression shape."""

    def visit_Constant(self, node: ast.Constant) -> ast.AST:
        if isinstance(node.value, str):
            return ast.copy_location(ast.Constant(value=_REDACTED_STRING), node)
        if isinstance(node.value, bytes):
            return ast.copy_location(ast.Constant(value=_REDACTED_BYTES), node)
        return node


def _bounded_text(
    value: str,
    limit: int,
    *,
    line: int | None = None,
) -> str:
    if len(value) > limit:
        raise PythonSourceParseError(
            "source_too_large",
            "A source-derived value exceeds the configured output limit.",
            line=line,
        )
    return value


def _redact_structural_docstring_token(match: re.Match[str]) -> str:
    """Redact long base64-like tokens while preserving ordinary prose.

    The policy is intentionally narrow: mixed-case tokens containing digits or
    base64 padding, and uppercase-only tokens, are treated as secret material.
    Lowercase words and mixed-case prose without digits are preserved.
    """
    token = match.group(0)
    has_lower = any(character.islower() for character in token)
    has_upper = any(character.isupper() for character in token)
    has_digit_or_padding = any(
        character.isdigit() or character in "+/=" for character in token
    )
    if has_lower and has_upper and has_digit_or_padding:
        return _REDACTED_STRING
    if not has_lower and has_upper:
        return _REDACTED_STRING
    return token


def _sanitize_docstring(value: str | None) -> str | None:
    """Bound docstrings and redact common or high-entropy secret shapes."""
    if value is None:
        return None
    text = value.replace("\r\n", "\n").replace("\r", "\n")
    text = "".join(
        character for character in text if character in "\n\t" or ord(character) >= 32
    )
    text = _PEM_BLOCK_PATTERN.sub(_REDACTED_STRING, text)
    for pattern in _SECRET_DOCSTRING_PATTERNS:
        text = pattern.sub(_REDACTED_STRING, text)
    text = _SECRET_ASSIGNMENT_PATTERN.sub(
        lambda match: f"{match.group(1)}={_REDACTED_STRING}", text
    )
    text = _BEARER_PATTERN.sub(f"Bearer {_REDACTED_STRING}", text)
    text = _BASE64_LIKE_TOKEN_PATTERN.sub(_redact_structural_docstring_token, text)
    if len(text) > MAX_DOCSTRING_LENGTH:
        keep = MAX_DOCSTRING_LENGTH - len(_DOCSTRING_TRUNCATION_MARKER)
        text = text[:keep].rstrip() + _DOCSTRING_TRUNCATION_MARKER
    return text


def _module_name_for_path(file_path: str) -> str:
    """Derive a stable Python module name from a Day 5 repository path."""
    path = PurePosixPath(file_path)
    parts = [part for part in path.parts if part not in ("", ".", "/")]
    if not parts:
        return "module"
    final = parts[-1]
    if final.endswith(".pyi"):
        final = final[:-4]
    elif final.endswith(".py"):
        final = final[:-3]
    parts[-1] = final
    if final == "__init__":
        parts = parts[:-1]
    if not parts:
        return "module"
    return ".".join(parts)


def _is_fstring_prefix_before(source: str, quote_index: int) -> bool:
    start = quote_index
    while start > 0 and source[start - 1] in _STRING_PREFIX_CHARS:
        start -= 1
    return "f" in source[start:quote_index].lower()


def _attribute_path(node: ast.AST) -> tuple[str, ...]:
    parts: list[str] = []
    current = node
    while isinstance(current, ast.Attribute):
        parts.append(current.attr)
        current = current.value
    if not isinstance(current, ast.Name):
        return ()
    parts.append(current.id)
    return tuple(reversed(parts))


def _decorator_parts(node: ast.expr) -> tuple[str, ...]:
    target = node.func if isinstance(node, ast.Call) else node
    return _attribute_path(target)


def count_source_lines(source: str) -> int:
    """Return the canonical physical line count for Python source.

    Only ``LF``, ``CRLF``, and ``CR`` terminate physical source lines. Unicode
    line-separator characters and form feeds are ordinary characters in Python
    source, so ``str.splitlines`` cannot be used. The count is the number of
    terminators plus one, matching the parser scan and AST line numbering.
    """
    return source.count("\n") + source.count("\r") - source.count("\r\n") + 1


def _scan_source_limits(source: str, config: PythonParserConfig) -> int:
    """Bound physical lines and estimate lexical nesting before AST creation.

    The estimate combines block indentation changes, delimiters, lambda
    chains, f-string replacement braces, unary/binary/comparison/boolean
    operators, and conditional-expression keywords. It deliberately avoids
    source execution and is intentionally conservative; it cannot prove that
    CPython will not exhaust resources while parsing a pathological but
    accepted file.
    """
    if len(source) > config.max_source_chars:
        raise PythonSourceParseError(
            "source_too_large",
            "The source file exceeds the configured size limit.",
        )

    line_count = 1
    index = 0
    length = len(source)
    delimiter_depth = 0
    lambda_depth = 0
    expression_depth = 0
    strings: list[_StringState] = []
    block_indents: list[int] = []
    pending_block_indent: int | None = None
    in_comment = False
    at_line_start = True
    statement_start = False
    continued = False
    line_compound = False
    line_indent = 0
    last_significant: str | None = None

    def check_depth(depth: int) -> None:
        if depth > config.max_nesting_depth:
            raise PythonSourceParseError(
                "nesting_limit_exceeded",
                "The source file exceeds the configured nesting limit.",
                line=line_count,
            )

    def estimated_depth() -> int:
        fstring_depth = 0
        for state in strings:
            if state.fstring:
                fstring_depth += 1 + state.brace_depth
        return (
            delimiter_depth
            + len(block_indents)
            + lambda_depth
            + expression_depth
            + fstring_depth
        )

    def note_expression_depth() -> None:
        nonlocal expression_depth
        expression_depth += 1
        check_depth(estimated_depth())

    def note_expression_keyword(token: str) -> None:
        if token in _EXPRESSION_DEPTH_KEYWORDS:
            note_expression_depth()

    def consume_operator(character: str, position: int, statement_start: bool) -> int:
        """Count one operator token and return the number of characters used."""
        if character == "@" and statement_start:
            return 0  # Decorator marker, not matrix multiplication.

        pair = source[position : position + 2]
        if pair == "->":
            return 2
        if pair in _TWO_CHAR_OPERATORS:
            note_expression_depth()
            return 2
        if (
            character in "+-"
            and position > 0
            and position + 1 < length
            and source[position - 1] in "eE"
            and source[position + 1].isdigit()
        ):
            return 1

        if character == ".":
            if source.startswith("...", position):
                return 3
            if (
                position > 0
                and position + 1 < length
                and source[position - 1].isdigit()
                and source[position + 1].isdigit()
            ):
                return 1  # Decimal point.
            note_expression_depth()
            return 1

        if character in _ONE_CHAR_OPERATORS:
            note_expression_depth()
            return 1
        return 0

    def reset_expression_nesting() -> None:
        nonlocal lambda_depth, expression_depth
        lambda_depth = 0
        expression_depth = 0

    while index < length:
        character = source[index]

        if character in "\r\n":
            if character == "\r" and index + 1 < length and source[index + 1] == "\n":
                index += 2
            else:
                index += 1
            line_count += 1
            if line_count > config.max_source_lines:
                raise PythonSourceParseError(
                    "source_line_limit_exceeded",
                    "The source file exceeds the configured line limit.",
                )
            if (
                line_compound
                and last_significant == ":"
                and delimiter_depth == 0
                and not strings
            ):
                pending_block_indent = line_indent
            continued = last_significant == "\\"
            in_comment = False
            at_line_start = True
            statement_start = False
            line_compound = False
            line_indent = 0
            last_significant = None
            for state in strings:
                state.escaped = False
            if (
                delimiter_depth == 0
                and not any(
                    state.fstring and state.brace_depth > 0 for state in strings
                )
                and not continued
            ):
                reset_expression_nesting()
            continue

        if in_comment:
            index += 1
            continue

        if at_line_start:
            if character in (" ", "\t"):
                line_indent += 1
                index += 1
                continue
            if character == "#":
                in_comment = True
                at_line_start = False
                index += 1
                continue
            statement_start = True
            at_line_start = False
            while block_indents and line_indent <= block_indents[-1]:
                block_indents.pop()
            if pending_block_indent is not None:
                if line_indent > pending_block_indent:
                    block_indents.append(line_indent)
                    check_depth(estimated_depth())
                pending_block_indent = None
        is_statement_start = statement_start
        statement_start = False

        if strings:
            state = strings[-1]
            if state.escaped:
                state.escaped = False
                index += 1
                continue
            if character == "\\":
                state.escaped = True
                index += 1
                continue

            closed = False
            if state.triple and source.startswith(state.quote * 3, index):
                if state.fstring and state.brace_depth > 0:
                    strings.append(
                        _StringState(
                            state.quote,
                            True,
                            _is_fstring_prefix_before(source, index),
                        )
                    )
                    check_depth(estimated_depth())
                else:
                    strings.pop()
                index += 3
                closed = True
            elif not state.triple and character == state.quote:
                if state.fstring and state.brace_depth > 0:
                    strings.append(
                        _StringState(
                            character,
                            False,
                            _is_fstring_prefix_before(source, index),
                        )
                    )
                    check_depth(estimated_depth())
                else:
                    strings.pop()
                index += 1
                closed = True
            if closed:
                continue

            if state.fstring:
                if character == "{":
                    if (
                        state.brace_depth == 0
                        and index + 1 < length
                        and source[index + 1] == "{"
                    ):
                        index += 2
                        continue
                    state.brace_depth += 1
                    check_depth(estimated_depth())
                elif character == "}":
                    if (
                        state.brace_depth == 0
                        and index + 1 < length
                        and source[index + 1] == "}"
                    ):
                        index += 2
                        continue
                    if state.brace_depth > 0:
                        state.brace_depth -= 1
                elif state.brace_depth > 0:
                    if character in "([":
                        delimiter_depth += 1
                        check_depth(estimated_depth())
                    elif character in ")]":
                        delimiter_depth = max(0, delimiter_depth - 1)
                    elif character.isidentifier() or character == "_":
                        start = index
                        while index < length and (
                            source[index].isalnum() or source[index] == "_"
                        ):
                            index += 1
                        token = source[start:index]
                        if token == "lambda":
                            lambda_depth += 1
                            check_depth(estimated_depth())
                        else:
                            note_expression_keyword(token)
                        last_significant = "a"
                        continue
                    elif consumed := consume_operator(character, index, False):
                        last_significant = character
                        index += consumed
                        continue
            index += 1
            continue

        if character == "#":
            in_comment = True
            index += 1
            continue

        if character in ("'", '"'):
            strings.append(
                _StringState(
                    character,
                    source.startswith(character * 3, index),
                    _is_fstring_prefix_before(source, index),
                )
            )
            check_depth(estimated_depth())
            index += 3 if strings[-1].triple else 1
            continue

        if character in "([{":
            delimiter_depth += 1
            check_depth(estimated_depth())
            index += 1
            continue
        if character in ")]}":
            delimiter_depth = max(0, delimiter_depth - 1)
            index += 1
            continue

        if character == ";":
            if delimiter_depth == 0 and not any(
                state.fstring and state.brace_depth > 0 for state in strings
            ):
                reset_expression_nesting()
            last_significant = character
            index += 1
            continue

        if character.isidentifier() or character == "_":
            start = index
            while index < length and (source[index].isalnum() or source[index] == "_"):
                index += 1
            token = source[start:index]
            if is_statement_start and token in _COMPOUND_KEYWORDS:
                line_compound = True
            if token == "lambda":
                lambda_depth += 1
                check_depth(estimated_depth())
            elif not is_statement_start or token not in _COMPOUND_KEYWORDS:
                note_expression_keyword(token)
            last_significant = token[-1]
            continue

        if consumed := consume_operator(
            character,
            index,
            is_statement_start and delimiter_depth == 0 and not continued,
        ):
            last_significant = character
            index += consumed
            continue

        last_significant = character
        index += 1

    return count_source_lines(source)


def _raise_expression_issue(
    code: Literal["expression_too_long", "expression_normalization_failed"],
    line: int | None,
) -> NoReturn:
    if code == "expression_too_long":
        message = "A source expression exceeds the configured normalization limit."
    else:
        message = "A source expression could not be normalized safely."
    raise PythonSourceParseError(code, message, line=line) from None


class _Extractor:
    """Iterative AST extractor that emits strict Pydantic structural models."""

    def __init__(
        self,
        *,
        config: PythonParserConfig,
        source: str,
        module_name: str,
        line_count: int,
        ast_node_count: int,
    ) -> None:
        self.config = config
        self.source = source
        self.module_name = module_name
        self.line_count = line_count
        self.ast_node_count = ast_node_count
        self._line_lengths = source.splitlines(keepends=True)
        self._decorator_aliases: dict[str, str] = {}

        self._imports: list[PythonImport] = []
        self._module_definitions: list[PythonModuleDefinition] = []
        self._functions: list[PythonFunction] = []
        self._classes: list[PythonClass] = []
        self._classes_by_id: dict[int, PythonClass] = {}
        self._class_nodes_by_id: dict[int, ast.ClassDef] = {}
        self._symbol_count = 0

    def extract(self, tree: ast.Module) -> ParsedPythonModule:
        self._decorator_aliases = self._collect_decorator_aliases(tree)
        context = _Context(kind="module", qualified_name=None)
        work: list[tuple[ast.stmt, _Context]] = [
            (statement, context) for statement in reversed(tree.body)
        ]

        while work:
            statement, current_context = work.pop()
            self._process_statement(statement, current_context, work)

        module_name = _bounded_text(
            self.module_name,
            MAX_MODULE_NAME_LENGTH,
        )
        return ParsedPythonModule(
            module_name=module_name,
            line_count=self.line_count,
            ast_node_count=self.ast_node_count,
            module_docstring=_sanitize_docstring(ast.get_docstring(tree, clean=False)),
            imports=self._imports,
            module_definitions=self._module_definitions,
            functions=self._functions,
            classes=self._classes,
        )

    @classmethod
    def _bound_names(cls, node: ast.AST) -> set[str]:
        """Collect names bound in the current scope, ignoring nested bodies."""
        if isinstance(node, ast.Name) and isinstance(node.ctx, (ast.Store, ast.Del)):
            return {node.id}
        if isinstance(node, ast.alias):
            return {node.asname or node.name.split(".")[0]}
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            return {node.name}
        if isinstance(node, ast.ExceptHandler) and node.name:
            return {node.name}
        names: set[str] = set()
        for _, value in ast.iter_fields(node):
            if isinstance(value, ast.AST):
                names.update(cls._bound_names(value))
            elif isinstance(value, list):
                for item in value:
                    if isinstance(item, ast.AST):
                        names.update(cls._bound_names(item))
        return names

    @classmethod
    def _collect_decorator_aliases(cls, tree: ast.Module) -> dict[str, str]:
        """Collect simple module-level aliases, dropping ambiguous rebindings."""
        aliases: dict[str, str] = {}
        for statement in tree.body:
            if isinstance(statement, ast.ImportFrom):
                if any(alias.name == "*" for alias in statement.names):
                    aliases.clear()
                    continue
                module = statement.module or ""
                for alias in statement.names:
                    bound = alias.asname or alias.name
                    canonical = cls._canonical_from_import(module, alias.name)
                    if canonical is None:
                        aliases.pop(bound, None)
                    else:
                        aliases[bound] = canonical
            elif isinstance(statement, ast.Import):
                for alias in statement.names:
                    bound = alias.asname or alias.name.split(".")[0]
                    canonical = (
                        alias.name if alias.name in ("builtins", "functools") else None
                    )
                    if canonical is None:
                        aliases.pop(bound, None)
                    else:
                        aliases[bound] = canonical
            elif (
                isinstance(statement, ast.Assign)
                and len(statement.targets) == 1
                and isinstance(statement.targets[0], ast.Name)
            ):
                target = statement.targets[0].id
                canonical = cls._canonical_from_expression(statement.value, aliases)
                if canonical is None:
                    aliases.pop(target, None)
                else:
                    aliases[target] = canonical
            elif isinstance(statement, ast.AnnAssign) and isinstance(
                statement.target, ast.Name
            ):
                target = statement.target.id
                canonical = (
                    cls._canonical_from_expression(statement.value, aliases)
                    if statement.value is not None
                    else None
                )
                if canonical is None:
                    aliases.pop(target, None)
                else:
                    aliases[target] = canonical
            elif isinstance(
                statement, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)
            ):
                aliases.pop(statement.name, None)
            else:
                for name in cls._bound_names(statement):
                    aliases.pop(name, None)
        return aliases

    @classmethod
    def _class_shadowed_names(cls, node: ast.ClassDef) -> set[str]:
        """Return names bound in a class body that can shadow module aliases."""
        names: set[str] = set()
        for statement in node.body:
            names.update(cls._bound_names(statement))
        return names

    @classmethod
    def _decorator_establishes_property(
        cls,
        node: ast.expr,
        aliases: dict[str, str],
        property_names: set[str],
    ) -> bool:
        """Return True only when an accessor base is reliably a property."""
        parts = _decorator_parts(node)
        if not parts:
            return False
        base = parts[0]
        base_canonical = _METHOD_DECORATOR_NAMES.get(base) or aliases.get(base)
        if len(parts) == 1:
            return base_canonical == "property"
        if parts[-1] not in _PROPERTY_ATTRIBUTE_NAMES:
            return False
        if base in property_names or base_canonical == "property":
            return True
        canonical = aliases.get(base)
        return canonical == "builtins" and len(parts) == 3 and parts[1] == "property"

    def _class_property_names(
        self, node: ast.ClassDef, aliases: dict[str, str]
    ) -> set[str]:
        """Track names proven to be properties earlier in a class body."""
        names: set[str] = set()
        for statement in node.body:
            if isinstance(statement, (ast.FunctionDef, ast.AsyncFunctionDef)) and any(
                self._decorator_establishes_property(decorator, aliases, names)
                for decorator in statement.decorator_list
            ):
                names.add(statement.name)
            else:
                for bound in self._bound_names(statement):
                    names.discard(bound)
        return names

    @staticmethod
    def _canonical_from_import(module: str, name: str) -> str | None:
        if module == "builtins":
            return _METHOD_DECORATOR_NAMES.get(name)
        if module == "functools":
            return _FUNCTOOLS_DECORATOR_NAMES.get(name)
        return None

    @classmethod
    def _canonical_from_expression(
        cls, node: ast.AST, aliases: dict[str, str]
    ) -> str | None:
        if isinstance(node, ast.Name):
            return _METHOD_DECORATOR_NAMES.get(node.id, aliases.get(node.id))
        parts = _attribute_path(node)
        if not parts:
            return None
        module = aliases.get(parts[0])
        if module == "builtins" and len(parts) == 2:
            return _METHOD_DECORATOR_NAMES.get(parts[1])
        if module == "functools" and len(parts) == 2:
            return _FUNCTOOLS_DECORATOR_NAMES.get(parts[1])
        if len(parts) == 1:
            return aliases.get(parts[0])
        return None

    def _reserve_symbol(self, line: int) -> None:
        self._symbol_count += 1
        if self._symbol_count > self.config.max_symbols_per_file:
            raise PythonSourceParseError(
                "symbol_limit_exceeded",
                "The source file exceeds the configured symbol limit.",
                line=line,
            )

    def _process_statement(
        self,
        statement: ast.stmt,
        context: _Context,
        work: list[tuple[ast.stmt, _Context]],
    ) -> None:
        if isinstance(statement, ast.Import):
            self._add_import(statement, 0)
            return
        if isinstance(statement, ast.ImportFrom):
            self._add_import(statement, getattr(statement, "level", 0) or 0)
            return
        if isinstance(statement, (ast.FunctionDef, ast.AsyncFunctionDef)):
            self._add_function(statement, context, work)
            return
        if isinstance(statement, ast.ClassDef):
            self._add_class(statement, context, work)
            return
        if isinstance(statement, ast.Assign):
            self._add_assignments(statement, context)
        elif isinstance(statement, ast.AnnAssign):
            self._add_annotated_assignment(statement, context)
        elif _TYPE_ALIAS_CLASSES and isinstance(statement, _TYPE_ALIAS_CLASSES):
            self._add_type_alias(statement, context)
        self._push_nested_statements(statement, context, work)

    @staticmethod
    def _nested_statements(node: ast.AST) -> list[ast.stmt]:
        """Return nested statements in AST field/source order."""
        result: list[ast.stmt] = []
        for field in getattr(node, "_fields", ()):
            value = getattr(node, field, None)
            if not isinstance(value, list):
                continue
            for item in value:
                if isinstance(item, ast.stmt):
                    result.append(item)
                elif isinstance(item, ast.AST):
                    result.extend(_Extractor._nested_statements(item))
        return result

    def _push_nested_statements(
        self,
        node: ast.AST,
        context: _Context,
        work: list[tuple[ast.stmt, _Context]],
    ) -> None:
        for child in reversed(self._nested_statements(node)):
            work.append((child, context))

    def _qualified_name(
        self,
        context: _Context,
        name: str,
        *,
        line: int | None = None,
    ) -> str:
        name = _bounded_text(name, MAX_IDENTIFIER_LENGTH, line=line)
        if context.qualified_name is None:
            return _bounded_text(name, MAX_QUALIFIED_NAME_LENGTH, line=line)
        if context.kind == "function":
            qualified = f"{context.qualified_name}.<locals>.{name}"
        else:
            qualified = f"{context.qualified_name}.{name}"
        return _bounded_text(qualified, MAX_QUALIFIED_NAME_LENGTH, line=line)

    def _add_import(self, node: ast.stmt, level: int) -> None:
        line = getattr(node, "lineno", 1)
        for alias in getattr(node, "names", ()):
            alias_line = getattr(alias, "lineno", None) or line
            self._reserve_symbol(alias_line)
            if isinstance(node, ast.Import):
                module = _bounded_text(
                    alias.name,
                    MAX_IMPORT_COMPONENT_LENGTH,
                    line=alias_line,
                )

                statement = f"import {module}"
                if alias.asname:
                    alias_name = _bounded_text(
                        alias.asname,
                        MAX_IDENTIFIER_LENGTH,
                        line=alias_line,
                    )
                    statement += f" as {alias_name}"
                else:
                    alias_name = None
                self._imports.append(
                    PythonImport(
                        kind="import",
                        module=module,
                        name=None,
                        alias=alias_name,
                        level=0,
                        line=alias_line,
                        normalized_statement=_bounded_text(
                            statement,
                            MAX_NORMALIZED_STATEMENT_LENGTH,
                            line=alias_line,
                        ),
                    )
                )
                continue

            prefix = "." * level
            module_name = getattr(node, "module", None) or ""
            module = (
                _bounded_text(
                    f"{prefix}{module_name}" or "",
                    MAX_IMPORT_COMPONENT_LENGTH,
                    line=alias_line,
                )
                or None
            )
            imported_name = _bounded_text(
                "*" if alias.name == "*" else alias.name,
                MAX_IMPORT_COMPONENT_LENGTH,
                line=alias_line,
            )
            statement = f"from {module or ''} import {imported_name}"
            alias_name = None
            if alias.asname:
                alias_name = _bounded_text(
                    alias.asname,
                    MAX_IDENTIFIER_LENGTH,
                    line=alias_line,
                )
                statement += f" as {alias_name}"
            self._imports.append(
                PythonImport(
                    kind="import_from",
                    module=module,
                    name=imported_name,
                    alias=alias_name,
                    level=level,
                    line=alias_line,
                    normalized_statement=_bounded_text(
                        statement,
                        MAX_NORMALIZED_STATEMENT_LENGTH,
                        line=alias_line,
                    ),
                )
            )

    def _add_assignments(self, statement: ast.Assign, context: _Context) -> None:
        for target in statement.targets:
            names = self._target_names(target)
            for name, line in names:
                self._record_definition(
                    name=name,
                    kind="assignment",
                    qualified_name=self._qualified_name(context, name, line=line),
                    line=line,
                    context=context,
                    reserve=True,
                )

    def _add_annotated_assignment(
        self, statement: ast.AnnAssign, context: _Context
    ) -> None:
        for name, line in self._target_names(statement.target):
            self._record_definition(
                name=name,
                kind="annotated_assignment",
                qualified_name=self._qualified_name(context, name, line=line),
                line=line,
                context=context,
                reserve=True,
            )

    def _add_type_alias(self, statement: ast.AST, context: _Context) -> None:
        name_node = getattr(statement, "name", None)
        name = getattr(name_node, "id", None)
        if not isinstance(name, str) or not name:
            return
        line = getattr(statement, "lineno", 1)
        self._record_definition(
            name=name,
            kind="type_alias",
            qualified_name=self._qualified_name(context, name, line=line),
            line=line,
            context=context,
            reserve=True,
        )

    def _target_names(self, target: ast.AST) -> list[tuple[str, int]]:
        stack: list[ast.AST] = [target]
        names: list[tuple[str, int]] = []
        while stack:
            node = stack.pop()
            if isinstance(node, ast.Name) and isinstance(node.id, str):
                names.append((node.id, getattr(node, "lineno", 1)))
            elif isinstance(node, (ast.Tuple, ast.List)):
                stack.extend(reversed(list(node.elts)))
        names.sort(key=lambda item: (item[1], item[0]))
        return names

    def _record_definition(
        self,
        *,
        name: str,
        kind: Literal[
            "function",
            "async_function",
            "class",
            "assignment",
            "annotated_assignment",
            "type_alias",
        ],
        qualified_name: str,
        line: int,
        context: _Context,
        reserve: bool,
    ) -> None:
        if reserve:
            self._reserve_symbol(line)
        definition = PythonModuleDefinition(
            name=_bounded_text(name, MAX_IDENTIFIER_LENGTH, line=line),
            kind=kind,
            qualified_name=_bounded_text(
                qualified_name, MAX_QUALIFIED_NAME_LENGTH, line=line
            ),
            line=line,
        )
        if context.kind == "module":
            self._module_definitions.append(definition)
        elif context.kind == "class" and context.class_node_id is not None:
            class_item = self._classes_by_id.get(context.class_node_id)
            if class_item is not None:
                class_item.class_definitions.append(definition)

    def _add_function(
        self,
        node: ast.FunctionDef | ast.AsyncFunctionDef,
        context: _Context,
        work: list[tuple[ast.stmt, _Context]],
    ) -> None:
        line = getattr(node, "lineno", 1)
        self._reserve_symbol(line)
        name = _bounded_text(node.name, MAX_IDENTIFIER_LENGTH, line=line)
        qualified_name = self._qualified_name(context, name, line=line)
        owner_qualified_name = (
            _bounded_text(
                context.qualified_name,
                MAX_QUALIFIED_NAME_LENGTH,
                line=line,
            )
            if context.qualified_name is not None
            else None
        )
        is_method = context.kind == "class"
        class_node = (
            self._class_nodes_by_id.get(context.class_node_id)
            if is_method and context.class_node_id is not None
            else None
        )
        decorators = self._decorators(node.decorator_list)
        type_parameters = self._type_parameters(node)
        parameters, signature = self._signature(node, name, type_parameters)

        function = PythonFunction(
            name=name,
            qualified_name=qualified_name,
            owner_qualified_name=owner_qualified_name,
            is_async=isinstance(node, ast.AsyncFunctionDef),
            is_method=is_method,
            method_kind=self._method_kind(node, class_node) if is_method else None,
            decorators=decorators,
            parameters=parameters,
            type_parameters=type_parameters,
            return_annotation=self._normalize(node.returns) if node.returns else None,
            signature=_bounded_text(signature, MAX_SIGNATURE_LENGTH, line=line),
            docstring=_sanitize_docstring(ast.get_docstring(node, clean=False)),
            line=line,
            end_line=getattr(node, "end_lineno", None),
        )
        self._functions.append(function)
        if is_method and context.class_node_id is not None:
            class_item = self._classes_by_id.get(context.class_node_id)
            if class_item is not None:
                class_item.methods.append(function)

        self._record_definition(
            name=name,
            kind="async_function" if function.is_async else "function",
            qualified_name=qualified_name,
            line=line,
            context=context,
            reserve=False,
        )

        function_context = _Context(
            kind="function",
            qualified_name=qualified_name,
            class_node_id=None,
        )
        for child in reversed(node.body):
            work.append((child, function_context))

    def _add_class(
        self,
        node: ast.ClassDef,
        context: _Context,
        work: list[tuple[ast.stmt, _Context]],
    ) -> None:
        line = getattr(node, "lineno", 1)
        self._reserve_symbol(line)
        name = _bounded_text(node.name, MAX_IDENTIFIER_LENGTH, line=line)
        qualified_name = self._qualified_name(context, name, line=line)
        owner_qualified_name = (
            _bounded_text(
                context.qualified_name,
                MAX_QUALIFIED_NAME_LENGTH,
                line=line,
            )
            if context.qualified_name is not None
            else None
        )
        metaclass: str | None = None
        for keyword in node.keywords:
            if keyword.arg == "metaclass":
                metaclass = self._normalize(keyword.value)
                break

        class_item = PythonClass(
            name=name,
            qualified_name=qualified_name,
            owner_qualified_name=owner_qualified_name,
            decorators=self._decorators(node.decorator_list),
            base_classes=[self._normalize(base) for base in node.bases],
            metaclass=metaclass,
            type_parameters=self._type_parameters(node),
            docstring=_sanitize_docstring(ast.get_docstring(node, clean=False)),
            methods=[],
            class_definitions=[],
            line=line,
            end_line=getattr(node, "end_lineno", None),
        )
        self._classes.append(class_item)
        self._classes_by_id[id(node)] = class_item
        self._class_nodes_by_id[id(node)] = node
        self._record_definition(
            name=name,
            kind="class",
            qualified_name=qualified_name,
            line=line,
            context=context,
            reserve=False,
        )

        class_context = _Context(
            kind="class",
            qualified_name=qualified_name,
            class_node_id=id(node),
        )
        for child in reversed(node.body):
            work.append((child, class_context))

    def _method_kind(
        self,
        node: ast.FunctionDef | ast.AsyncFunctionDef,
        class_node: ast.ClassDef | None,
    ) -> Literal["instance", "staticmethod", "classmethod", "property", "unknown"]:
        if not node.decorator_list:
            return "instance"

        aliases = dict(self._decorator_aliases)
        property_names: set[str] = set()
        if class_node is not None:
            for name in self._class_shadowed_names(class_node):
                aliases.pop(name, None)
            property_names = self._class_property_names(class_node, aliases)

        kinds: set[str] = set()
        for decorator in node.decorator_list:
            parts = _decorator_parts(decorator)
            if not parts:
                kinds.add("unknown")
                continue
            canonical = aliases.get(parts[0])
            if len(parts) == 1:
                explicit = _METHOD_DECORATOR_NAMES.get(parts[0])
                kinds.add(explicit or canonical or "unknown")
                continue
            tail = parts[1:]
            if canonical == "builtins" and len(tail) == 1:
                explicit = _METHOD_DECORATOR_NAMES.get(tail[0])
                kinds.add(explicit or "unknown")
            elif canonical == "functools" and len(tail) == 1:
                kinds.add(_FUNCTOOLS_DECORATOR_NAMES.get(tail[0], "unknown"))
            elif tail[-1] in _PROPERTY_ATTRIBUTE_NAMES:
                if self._decorator_establishes_property(
                    decorator, aliases, property_names
                ):
                    kinds.add("property")
                else:
                    kinds.add("unknown")
            else:
                kinds.add("unknown")

        for kind in ("staticmethod", "classmethod", "property"):
            if kind in kinds:
                return kind  # type: ignore[return-value]
        return "unknown"

    def _decorators(self, decorators: list[ast.expr]) -> list[PythonDecorator]:
        result: list[PythonDecorator] = []
        for decorator in decorators:
            normalized = self._normalize(decorator)
            if normalized is None:
                continue
            result.append(
                PythonDecorator(
                    expression=_bounded_text(
                        normalized,
                        MAX_DECORATOR_EXPRESSION_LENGTH,
                        line=getattr(decorator, "lineno", 1),
                    ),
                    line=getattr(decorator, "lineno", 1),
                )
            )
        return result

    def _type_parameters(self, node: ast.AST) -> list[str]:
        type_params = getattr(node, "type_params", None)
        if not isinstance(type_params, (list, tuple)):
            return []
        return [
            value
            for item in type_params
            if (value := self._normalize(item)) is not None
        ]

    def _signature(
        self,
        node: ast.FunctionDef | ast.AsyncFunctionDef,
        name: str,
        type_parameters: list[str],
    ) -> tuple[list[PythonParameter], str]:
        arguments = node.args
        positional = list(arguments.posonlyargs) + list(arguments.args)
        defaults: list[ast.expr | None] = [None] * (
            len(positional) - len(arguments.defaults)
        )
        defaults.extend(arguments.defaults)

        parameters: list[PythonParameter] = []
        parts: list[str] = []

        for argument, default in zip(arguments.posonlyargs, defaults):
            parameters.append(self._parameter(argument, "positional_only", default))
            parts.append(self._format_parameter(parameters[-1]))
        if arguments.posonlyargs and (
            arguments.args
            or arguments.vararg
            or arguments.kwonlyargs
            or arguments.kwarg
        ):
            parts.append("/")

        offset = len(arguments.posonlyargs)
        for index, argument in enumerate(arguments.args):
            parameters.append(
                self._parameter(
                    argument, "positional_or_keyword", defaults[offset + index]
                )
            )
            parts.append(self._format_parameter(parameters[-1]))

        if arguments.vararg is not None:
            parameter = self._parameter(arguments.vararg, "var_args", None)
            parameters.append(parameter)
            parts.append(f"*{self._format_parameter(parameter)}")
        elif arguments.kwonlyargs:
            parts.append("*")

        for argument, default in zip(arguments.kwonlyargs, arguments.kw_defaults):
            parameters.append(self._parameter(argument, "keyword_only", default))
            parts.append(self._format_parameter(parameters[-1]))

        if arguments.kwarg is not None:
            parameter = self._parameter(arguments.kwarg, "var_kwargs", None)
            parameters.append(parameter)
            parts.append(f"**{self._format_parameter(parameter)}")

        return_annotation = self._normalize(node.returns) if node.returns else None
        type_suffix = f"[{', '.join(type_parameters)}]" if type_parameters else ""
        suffix = f" -> {return_annotation}" if return_annotation is not None else ""
        signature = f"{name}{type_suffix}({', '.join(parts)}){suffix}"
        return parameters, signature

    def _parameter(
        self,
        argument: ast.arg,
        kind: Literal[
            "positional_only",
            "positional_or_keyword",
            "var_args",
            "keyword_only",
            "var_kwargs",
        ],
        default: ast.expr | None,
    ) -> PythonParameter:
        line = getattr(argument, "lineno", None)
        return PythonParameter(
            name=_bounded_text(argument.arg, MAX_IDENTIFIER_LENGTH, line=line),
            kind=kind,
            annotation=self._normalize(argument.annotation)
            if argument.annotation is not None
            else None,
            default=self._normalize(default) if default is not None else None,
        )

    @staticmethod
    def _format_parameter(parameter: PythonParameter) -> str:
        text = parameter.name
        if parameter.annotation is not None:
            text += f": {parameter.annotation}"
        if parameter.default is not None:
            text += f" = {parameter.default}"
        return text

    def _normalize(self, node: ast.AST | None) -> str | None:
        if node is None:
            return None
        line = getattr(node, "lineno", None)
        estimated_length = self._estimated_source_length(node)
        if estimated_length > self.config.max_normalized_expression_length:
            _raise_expression_issue("expression_too_long", line)
        if self._count_subtree_nodes(node) > self.config.max_expression_nodes:
            _raise_expression_issue("expression_too_long", line)
        try:
            redacted = _LiteralRedactor().visit(deepcopy(node))
            normalized = ast.unparse(redacted)
        except (RecursionError, MemoryError):
            _raise_expression_issue("expression_normalization_failed", line)
        except Exception:  # noqa: BLE001
            # Keep unexpected AST normalization failures inside the safe parser boundary.
            _raise_expression_issue("expression_normalization_failed", line)
        if len(normalized) > self.config.max_normalized_expression_length:
            _raise_expression_issue("expression_too_long", line)
        return _bounded_text(normalized, MAX_EXPRESSION_LENGTH, line=line)

    def _estimated_source_length(self, node: ast.AST) -> int:
        start_line = getattr(node, "lineno", None)
        end_line = getattr(node, "end_lineno", None)
        start_column = getattr(node, "col_offset", None)
        end_column = getattr(node, "end_col_offset", None)
        if None in (start_line, end_line, start_column, end_column):
            return self.config.max_normalized_expression_length + 1
        if start_line == end_line:
            return max(0, int(end_column) - int(start_column))
        total = 0
        for index in range(
            int(start_line) - 1, min(int(end_line), len(self._line_lengths))
        ):
            total += len(self._line_lengths[index])
        return total

    def _count_subtree_nodes(self, root: ast.AST) -> int:
        stack: list[ast.AST] = [root]
        count = 0
        while stack:
            node = stack.pop()
            count += 1
            if count > self.config.max_expression_nodes:
                return count
            stack.extend(ast.iter_child_nodes(node))
        return count


class PythonSourceParser:
    """Parse untrusted Python source into bounded structural metadata.

    The lexical preflight now models unary, binary, comparison, boolean, and
    conditional expressions in addition to size, delimiter, indentation,
    lambda, and f-string nesting. It is still best-effort and cannot rule out
    every CPython parser resource pathology or parser-stack limit;
    ``_walk_bounded`` deterministically enforces AST node and depth limits
    after parsing as well.
    """

    def __init__(self, config: PythonParserConfig | None = None) -> None:
        self.config = config or PythonParserConfig()

    def parse(
        self,
        *,
        source: str,
        file_path: str,
        module_name: str | None = None,
    ) -> ParsedPythonModule:
        if not isinstance(source, str):
            raise TypeError("source must be a string")
        if not isinstance(file_path, str) or not file_path:
            raise ValueError("file_path must be a non-empty string")

        line_count = _scan_source_limits(source, self.config)
        resolved_module_name = module_name or _module_name_for_path(file_path)

        try:
            tree = ast.parse(source, filename="<untrusted-source>", mode="exec")
        except SyntaxError as exc:
            raise PythonSourceParseError(
                "invalid_syntax",
                "The source file contains invalid Python syntax.",
                line=exc.lineno,
                offset=exc.offset,
            ) from None
        except (ValueError, RecursionError, MemoryError):
            raise PythonSourceParseError(
                "parse_failed",
                "The source file could not be parsed safely.",
            ) from None
        except Exception:  # noqa: BLE001
            # Do not expose unexpected parser internals for untrusted source.
            raise PythonSourceParseError(
                "parse_failed",
                "The source file could not be parsed safely.",
            ) from None

        node_count = self._walk_bounded(tree)

        try:
            return _Extractor(
                config=self.config,
                source=source,
                module_name=resolved_module_name,
                line_count=line_count,
                ast_node_count=node_count,
            ).extract(tree)
        except PythonSourceParseError:
            raise
        except (RecursionError, MemoryError):
            raise PythonSourceParseError(
                "parse_failed",
                "The source file could not be extracted safely.",
            ) from None
        except Exception:  # noqa: BLE001
            # Keep unexpected extraction failures inside the safe parser boundary.
            raise PythonSourceParseError(
                "parse_failed",
                "The source file could not be extracted safely.",
            ) from None

    def _walk_bounded(self, tree: ast.Module) -> int:
        stack: list[tuple[ast.AST, int]] = [(tree, 1)]
        count = 0
        while stack:
            node, depth = stack.pop()
            count += 1
            if count > self.config.max_ast_nodes:
                raise PythonSourceParseError(
                    "ast_node_limit_exceeded",
                    "The source file exceeds the configured AST node limit.",
                    line=getattr(node, "lineno", None),
                )
            if depth > self.config.max_nesting_depth:
                raise PythonSourceParseError(
                    "nesting_limit_exceeded",
                    "The source file exceeds the configured nesting limit.",
                    line=getattr(node, "lineno", None),
                )
            for child in ast.iter_child_nodes(node):
                stack.append((child, depth + 1))
        return count


__all__ = [
    "PythonParserConfig",
    "PythonSourceParseError",
    "PythonSourceParser",
    "count_source_lines",
]
