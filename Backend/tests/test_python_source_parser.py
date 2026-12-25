import sys
import textwrap

import pytest
from pydantic import ValidationError

import app.core.python_source_parser as parser_module
from app.core.python_source_parser import (
    PythonParserConfig,
    PythonSourceParseError,
    PythonSourceParser,
)
from app.schemas.code_understanding import (
    MAX_DOCSTRING_LENGTH,
    MAX_EXPRESSION_LENGTH,
    MAX_SIGNATURE_LENGTH,
    ParsedPythonModule,
)


def parse_source(
    source: str,
    config: PythonParserConfig | None = None,
    *,
    file_path: str = "pkg/module.py",
) -> ParsedPythonModule:
    return PythonSourceParser(config).parse(
        source=textwrap.dedent(source),
        file_path=file_path,
    )


def test_empty_and_comment_only_files_parse_to_empty_structure() -> None:
    empty = parse_source("")
    comments = parse_source(
        """
        # only a comment
        # another comment
        """
    )

    assert empty.line_count == 1
    assert empty.imports == []
    assert empty.module_definitions == []
    assert empty.functions == []
    assert empty.classes == []
    assert comments.imports == []
    assert comments.module_definitions == []


def test_module_function_and_class_docstrings_are_captured() -> None:
    module = parse_source(
        '''
        """Module docs."""

        def f():
            """Function docs."""

        class C:
            """Class docs."""
        '''
    )

    assert module.module_docstring == "Module docs."
    assert module.functions[0].docstring == "Function docs."
    assert module.classes[0].docstring == "Class docs."


def test_functions_signatures_parameters_annotations_and_async_are_normalized() -> None:
    module = parse_source(
        """
        def sync(a, /, b: str = "x", *args: int, c: bool = False, **kwargs) -> list[str]:
            pass

        async def coroutine(value: dict[str, int]) -> None:
            pass
        """
    )

    sync = module.functions[0]
    assert sync.is_async is False
    assert [parameter.kind for parameter in sync.parameters] == [
        "positional_only",
        "positional_or_keyword",
        "var_args",
        "keyword_only",
        "var_kwargs",
    ]
    assert sync.parameters[1].annotation == "str"
    assert sync.parameters[1].default == "'<redacted>'"
    assert ", /," in sync.signature
    assert "*args: int" in sync.signature
    assert "**kwargs" in sync.signature
    assert sync.return_annotation == "list[str]"

    coroutine = module.functions[1]
    assert coroutine.is_async is True
    assert coroutine.parameters[0].annotation == "dict[str, int]"
    assert coroutine.return_annotation == "None"


def test_decorators_and_method_kinds_are_extracted() -> None:
    module = parse_source(
        """
        def deco(fn):
            return fn

        @deco(arg=1)
        def decorated():
            pass

        class Service:
            @staticmethod
            def static():
                pass

            @classmethod
            def build(cls):
                pass

            @property
            def value(self):
                pass

            @value.setter
            def value(self, new):
                pass

            @deco
            def normal(self):
                pass
        """
    )

    decorated = next(item for item in module.functions if item.name == "decorated")
    assert decorated.decorators[0].expression == "deco(arg=1)"

    methods = module.classes[0].methods
    assert [method.method_kind for method in methods] == [
        "staticmethod",
        "classmethod",
        "property",
        "property",
        "unknown",
    ]
    assert all(method.is_method for method in methods)
    assert methods[0].owner_qualified_name == "Service"


def test_class_bases_metaclass_and_direct_methods_are_related() -> None:
    module = parse_source(
        """
        class Base:
            pass

        class Child(Base, metaclass=type, other=1):
            def method(self):
                pass
        """
    )

    child = next(item for item in module.classes if item.name == "Child")
    assert child.base_classes == ["Base"]
    assert child.metaclass == "type"
    assert child.qualified_name == "Child"
    assert [method.qualified_name for method in child.methods] == ["Child.method"]


def test_nested_functions_and_classes_have_deterministic_qualified_names() -> None:
    module = parse_source(
        """
        def outer():
            def inner():
                pass

            class Local:
                def local_method(self):
                    pass

        class A:
            class B:
                def deep(self):
                    pass
        """
    )

    function_names = [item.qualified_name for item in module.functions]
    class_names = [item.qualified_name for item in module.classes]

    assert function_names == [
        "outer",
        "outer.<locals>.inner",
        "outer.<locals>.Local.local_method",
        "A.B.deep",
    ]
    assert class_names == ["outer.<locals>.Local", "A", "A.B"]


def test_module_level_assignments_and_annotated_assignments_are_extracted() -> None:
    module = parse_source(
        """
        first = 1
        second, third = (2, 3)
        typed: int = 4
        """
    )

    definitions = [
        (item.name, item.kind, item.qualified_name)
        for item in module.module_definitions
    ]
    assert definitions == [
        ("first", "assignment", "first"),
        ("second", "assignment", "second"),
        ("third", "assignment", "third"),
        ("typed", "annotated_assignment", "typed"),
    ]


@pytest.mark.skipif(sys.version_info < (3, 12), reason="PEP 695 requires Python 3.12+")
def test_python_314_type_aliases_and_type_parameters_are_supported() -> None:
    module = parse_source(
        """
        type Alias = int

        def generic[T](value: T) -> T:
            return value

        class Box[T]:
            pass
        """
    )

    assert any(
        item.kind == "type_alias" and item.name == "Alias"
        for item in module.module_definitions
    )
    generic = next(item for item in module.functions if item.name == "generic")
    assert generic.type_parameters == ["T"]
    assert generic.signature == "generic[T](value: T) -> T"

    box = next(item for item in module.classes if item.name == "Box")
    assert box.type_parameters == ["T"]


def test_imports_aliases_relative_imports_and_wildcards_are_split() -> None:
    module = parse_source(
        """
        import os, json as js
        from collections import abc as ab
        from . import sibling
        from ..pkg import *
        """
    )

    statements = [item.normalized_statement for item in module.imports]
    assert statements == [
        "import os",
        "import json as js",
        "from collections import abc as ab",
        "from . import sibling",
        "from ..pkg import *",
    ]
    assert [item.level for item in module.imports] == [0, 0, 0, 1, 2]
    assert module.imports[4].name == "*"


def test_pyi_stubs_parse_without_execution() -> None:
    module = parse_source(
        """
        def stub(value: int, *, flag: bool = ...) -> str: ...

        class Protocol:
            def method(self) -> None: ...
        """,
        file_path="pkg/types.pyi",
    )

    assert module.module_name == "pkg.types"
    assert module.functions[0].parameters[1].default == "..."
    assert module.classes[0].methods[0].qualified_name == "Protocol.method"


def test_unicode_identifiers_are_preserved() -> None:
    module = parse_source(
        """
        def café(naïve: int) -> int:
            return naïve
        """
    )

    assert module.functions[0].name == "café"
    assert module.functions[0].parameters[0].name == "naïve"


def test_malformed_syntax_returns_generic_safe_issue() -> None:
    with pytest.raises(PythonSourceParseError) as caught:
        parse_source(
            """
            def broken(:
                pass
            """
        )

    assert caught.value.code == "invalid_syntax"
    assert "def broken" not in caught.value.message
    assert caught.value.line is not None
    assert caught.value.offset is not None


def test_unsupported_constructs_and_control_flow_do_not_crash() -> None:
    module = parse_source(
        """
        value = [item for item in range(3) if item]

        if value:
            from os import path

        try:
            with open("x") as handle:
                data = handle.read()
        except Exception:
            data = None
        else:
            data = str(data)
        finally:
            done = True

        def matcher(x):
            match x:
                case {"a": found}:
                    return found
                case _:
                    return None
        """
    )

    assert any(
        item.kind == "import" or item.kind == "import_from" for item in module.imports
    )
    assert "data" in [item.name for item in module.module_definitions]
    assert "done" in [item.name for item in module.module_definitions]
    assert any(item.name == "matcher" for item in module.functions)


def test_source_is_never_executed() -> None:
    module = parse_source(
        """
        raise RuntimeError("must not execute")
        divided = 1 / 0
        __import__("os")
        """
    )

    assert [item.name for item in module.module_definitions] == ["divided"]


def test_raw_source_markers_do_not_leak_into_output() -> None:
    marker = "ZUNIQUE_RAW_SOURCE_MARKER_9182"
    module = parse_source(
        f"""
        # {marker}
        x = "{marker}"
        """
    )

    assert marker not in str(module.model_dump())


def test_source_size_limit_is_enforced_before_parsing() -> None:
    config = PythonParserConfig(max_source_chars=8)
    with pytest.raises(PythonSourceParseError) as caught:
        parse_source("x = 123456789", config)

    assert caught.value.code == "source_too_large"


def test_source_line_limit_is_enforced_before_parsing() -> None:
    config = PythonParserConfig(max_source_lines=2)
    with pytest.raises(PythonSourceParseError) as caught:
        parse_source("x = 1\ny = 2\nz = 3\n", config)

    assert caught.value.code == "source_line_limit_exceeded"


def test_ast_node_limit_is_enforced_after_iterative_walk() -> None:
    config = PythonParserConfig(max_ast_nodes=3)
    with pytest.raises(PythonSourceParseError) as caught:
        parse_source("x = 1 + 2 + 3", config)

    assert caught.value.code == "ast_node_limit_exceeded"


def test_lexical_nesting_limit_is_enforced_before_parsing() -> None:
    config = PythonParserConfig(max_nesting_depth=2)
    with pytest.raises(PythonSourceParseError) as caught:
        parse_source("x = ((((1))))", config)

    assert caught.value.code == "nesting_limit_exceeded"


def test_symbol_limit_is_enforced_without_partial_output() -> None:
    config = PythonParserConfig(max_symbols_per_file=1)
    with pytest.raises(PythonSourceParseError) as caught:
        parse_source("a = 1\nb = 2", config)

    assert caught.value.code == "symbol_limit_exceeded"
    assert caught.value.line == 2


def test_expression_length_limit_never_truncates() -> None:
    config = PythonParserConfig(max_normalized_expression_length=10)
    with pytest.raises(PythonSourceParseError) as caught:
        parse_source("def f(value: ExtremelyLongAnnotationName): pass", config)

    assert caught.value.code == "expression_too_long"


def test_expression_normalization_failure_is_safe(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def fail(_node: object) -> str:
        raise RuntimeError("normalizer failed")

    monkeypatch.setattr(parser_module.ast, "unparse", fail)
    with pytest.raises(PythonSourceParseError) as caught:
        parse_source("def f(value: int): pass")

    assert caught.value.code == "expression_normalization_failed"
    assert "normalizer failed" not in caught.value.message


def test_parser_config_rejects_invalid_limits() -> None:
    with pytest.raises(ValidationError):
        ParsedPythonModule(
            module_name="x",
            line_count=-1,
            ast_node_count=0,
            module_docstring=None,
            imports=[],
            module_definitions=[],
            functions=[],
            classes=[],
        )
    with pytest.raises(ValueError):
        PythonParserConfig(max_ast_nodes=0)


def test_repeated_parsing_is_deterministic() -> None:
    source = """
    import os
    from typing import Any

    def f(x: Any) -> Any:
        return x

    class C:
        def m(self):
            pass
    """
    first = parse_source(source)
    second = parse_source(source)

    assert first.model_dump() == second.model_dump()


def test_module_name_uses_package_init_convention() -> None:
    module = parse_source("x = 1", file_path="pkg/__init__.py")
    assert module.module_name == "pkg"


def test_unexpected_extractor_failure_becomes_generic_parse_failed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def explode(self: object, tree: object) -> ParsedPythonModule:
        raise RuntimeError("secret-bearing failure")

    monkeypatch.setattr(parser_module._Extractor, "extract", explode)
    with pytest.raises(PythonSourceParseError) as caught:
        parse_source("x = 1")

    assert caught.value.code == "parse_failed"
    assert "secret-bearing" not in caught.value.message


def test_parser_error_accepts_safe_locations() -> None:
    error = PythonSourceParseError("invalid_syntax", "generic", line=7, offset=3)
    assert error.code == "invalid_syntax"
    assert error.line == 7
    assert error.offset == 3
    assert str(error) == "generic"


def test_chained_lambda_nesting_is_rejected_before_parsing() -> None:
    source = "f = " + ("lambda x: " * 200) + "x"
    config = PythonParserConfig(max_nesting_depth=5)

    with pytest.raises(PythonSourceParseError) as caught:
        PythonSourceParser(config).parse(source=source, file_path="pkg/lambda.py")

    assert caught.value.code == "nesting_limit_exceeded"


def test_nested_fstring_nesting_is_rejected_before_parsing() -> None:
    inner = "x"
    for _ in range(20):
        inner = f'f"{{{inner}}}"'
    source = f"value = {inner}"
    config = PythonParserConfig(max_nesting_depth=5)

    with pytest.raises(PythonSourceParseError) as caught:
        PythonSourceParser(config).parse(source=source, file_path="pkg/fstring.py")

    assert caught.value.code == "nesting_limit_exceeded"


def test_unusual_compound_indentation_is_rejected_before_parsing() -> None:
    lines = ["if flag:"]
    for depth in range(1, 201):
        lines.append(f"{' ' * depth}if flag:")
    lines.append(f"{' ' * 201}x = 1")
    source = "\n".join(lines) + "\n"
    config = PythonParserConfig(max_nesting_depth=100)

    with pytest.raises(PythonSourceParseError) as caught:
        PythonSourceParser(config).parse(source=source, file_path="pkg/indent.py")

    assert caught.value.code == "nesting_limit_exceeded"


@pytest.mark.parametrize("error_type", [MemoryError, RecursionError, RuntimeError])
def test_parser_failures_are_generic(
    monkeypatch: pytest.MonkeyPatch, error_type: type[Exception]
) -> None:
    def explode(*_args: object, **_kwargs: object) -> None:
        raise error_type("ghp_SECRET_CAUSE_1234567890")

    monkeypatch.setattr(parser_module.ast, "parse", explode)

    with pytest.raises(PythonSourceParseError) as caught:
        parse_source("x = 1")

    assert caught.value.code == "parse_failed"
    assert "SECRET_CAUSE" not in caught.value.message


def test_post_parse_nesting_walk_is_still_enforced(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(parser_module, "_scan_source_limits", lambda source, config: 1)
    source = "x = " + ("not " * 20) + "True"
    config = PythonParserConfig(max_nesting_depth=5)

    with pytest.raises(PythonSourceParseError) as caught:
        PythonSourceParser(config).parse(source=source, file_path="pkg/post.py")

    assert caught.value.code == "nesting_limit_exceeded"


def test_try_handlers_are_extracted_in_source_order() -> None:
    module = parse_source(
        """
        try:
            a = 1
        except ValueError:
            from os import path
            b = 2
        else:
            c = 3
        finally:
            d = 4
        """
    )

    assert [item.name for item in module.module_definitions] == ["a", "b", "c", "d"]
    assert [(item.module, item.name) for item in module.imports] == [("os", "path")]


def test_if_for_while_and_match_blocks_keep_source_order() -> None:
    module = parse_source(
        """
        if flag:
            a = 1
        else:
            b = 2

        for item in items:
            c = 3
        else:
            d = 4

        while flag:
            e = 5
        else:
            f = 6

        match value:
            case 1:
                g = 7
            case _:
                h = 8
        """
    )

    assert [item.name for item in module.module_definitions] == [
        "a",
        "b",
        "c",
        "d",
        "e",
        "f",
        "g",
        "h",
    ]


def test_nested_classes_and_async_methods_are_related_to_owners() -> None:
    module = parse_source(
        """
        class Outer:
            async def am(self):
                pass

            class Inner:
                def deep(self):
                    pass
        """
    )

    assert [item.qualified_name for item in module.classes] == ["Outer", "Outer.Inner"]
    assert [item.qualified_name for item in module.functions] == [
        "Outer.am",
        "Outer.Inner.deep",
    ]
    assert [item.name for item in module.classes[0].class_definitions] == [
        "am",
        "Inner",
    ]


def test_long_identifier_is_rejected_without_partial_output() -> None:
    with pytest.raises(PythonSourceParseError) as caught:
        parse_source(f"{'z' * 500} = 1")

    assert caught.value.code == "source_too_large"


def test_long_qualified_name_is_rejected_without_partial_output() -> None:
    name = "n" + ("q" * 60)
    lines = [f"{'    ' * depth}def {name}():" for depth in range(40)]
    lines.append(f"{'    ' * 40}pass")

    with pytest.raises(PythonSourceParseError) as caught:
        parse_source("\n".join(lines))

    assert caught.value.code == "source_too_large"


def test_long_signature_is_rejected_without_partial_output() -> None:
    parameters = ", ".join(f"p{index:03d}{'x' * 45}" for index in range(100))
    source = f"def f({parameters}): pass"
    assert len(source) > MAX_SIGNATURE_LENGTH

    with pytest.raises(PythonSourceParseError) as caught:
        parse_source(source)

    assert caught.value.code == "source_too_large"


def test_long_docstring_is_bounded_and_truncated() -> None:
    module = parse_source('"""' + ("d" * 5000) + '"""\nx = 1')

    assert module.module_docstring is not None
    assert len(module.module_docstring) == MAX_DOCSTRING_LENGTH
    assert module.module_docstring.endswith("\n[truncated]")


def test_class_base_expressions_respect_normalization_limit() -> None:
    config = PythonParserConfig(max_normalized_expression_length=10)

    with pytest.raises(PythonSourceParseError) as caught:
        parse_source("class C(ExtremelyLongBaseName): pass", config)

    assert caught.value.code == "expression_too_long"


def test_string_bytes_and_annotations_are_redacted_in_normalized_output() -> None:
    decorator_secret = "ghp_DEC_1234567890123456"
    annotation_secret = "ghp_ANN_1234567890123456"
    default_secret = "ghp_DEF_1234567890123456"
    bytes_secret = "ghp_BYT_1234567890123456"
    module = parse_source(
        f'''
        @deco("{decorator_secret}")
        def f(
            token: "{annotation_secret}" = "{default_secret}",
            data: bytes = b"{bytes_secret}",
        ) -> str:
            return "safe"
        '''
    )

    function = module.functions[0]
    assert function.decorators[0].expression == "deco('<redacted>')"
    assert function.parameters[0].annotation == "'<redacted>'"
    assert function.parameters[0].default == "'<redacted>'"
    assert function.parameters[1].default == "b'<redacted>'"
    assert "'<redacted>'" in function.signature
    assert "b'<redacted>'" in function.signature

    dumped = str(module.model_dump())
    for secret in (
        decorator_secret,
        annotation_secret,
        default_secret,
        bytes_secret,
    ):
        assert secret not in dumped


def test_secret_like_docstring_text_is_sanitized() -> None:
    github_secret = "ghp_" + ("A" * 32)
    api_secret = "sk-" + ("B" * 32)
    module = parse_source(
        f'"""API_KEY = "{github_secret}"\nAuthorization: Bearer {api_secret}"""\nx = 1'
    )

    assert module.module_docstring is not None
    assert github_secret not in module.module_docstring
    assert api_secret not in module.module_docstring
    assert "<redacted>" in module.module_docstring


def test_aliased_decorators_are_classified_conservatively() -> None:
    module = parse_source(
        """
        from builtins import staticmethod as sm
        from builtins import classmethod as cm
        from functools import cached_property as cp
        import builtins as builtins_alias

        class C:
            @sm
            def a(self):
                pass

            @cm
            def b(cls):
                pass

            @cp
            def c(self):
                pass

            @builtins_alias.property
            def d(self):
                pass

            @mystery
            def e(self):
                pass
        """
    )

    assert [item.method_kind for item in module.classes[0].methods] == [
        "staticmethod",
        "classmethod",
        "property",
        "property",
        "unknown",
    ]


def test_crlf_and_mixed_newlines_are_counted_consistently() -> None:
    source = "x = 1\r\ny = 2\rz = 3\n"
    module = PythonSourceParser().parse(source=source, file_path="pkg/newlines.py")

    assert module.line_count == 4
    assert [item.name for item in module.module_definitions] == ["x", "y", "z"]

    with pytest.raises(PythonSourceParseError) as caught:
        PythonSourceParser(PythonParserConfig(max_source_lines=3)).parse(
            source=source,
            file_path="pkg/newlines.py",
        )

    assert caught.value.code == "source_line_limit_exceeded"


def test_normalization_limit_cannot_exceed_schema_output_cap() -> None:
    with pytest.raises(ValueError, match="normalized_expression_length"):
        PythonParserConfig(max_normalized_expression_length=MAX_EXPRESSION_LENGTH + 1)


def _guard_ast_parse(monkeypatch: pytest.MonkeyPatch) -> list[bool]:
    calls: list[bool] = []

    def explode(*_args: object, **_kwargs: object) -> None:
        calls.append(True)
        raise AssertionError("ast.parse must not be called for preflight rejects")

    monkeypatch.setattr(parser_module.ast, "parse", explode)
    return calls


def test_repeated_not_expression_is_rejected_before_ast_parse(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    source = "x = " + ("not " * 20_000) + "True"
    assert len(source) == 80_008
    calls = _guard_ast_parse(monkeypatch)

    with pytest.raises(PythonSourceParseError) as caught:
        PythonSourceParser().parse(source=source, file_path="pkg/not_chain.py")

    assert caught.value.code == "nesting_limit_exceeded"
    assert calls == []


def test_nested_conditional_expression_is_rejected_before_ast_parse(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    source = "x = " + ("a if c else " * 20_000) + "b"
    assert len(source) == 240_005
    calls = _guard_ast_parse(monkeypatch)

    with pytest.raises(PythonSourceParseError) as caught:
        PythonSourceParser().parse(source=source, file_path="pkg/ternary_chain.py")

    assert caught.value.code == "nesting_limit_exceeded"
    assert calls == []


def test_reassigned_alias_is_not_classified_as_a_method_decorator() -> None:
    module = parse_source(
        """
        from builtins import staticmethod as sm
        sm = unrelated

        class C:
            @sm
            def f(self):
                pass
        """
    )

    assert [item.method_kind for item in module.classes[0].methods] == ["unknown"]


def test_class_shadowed_alias_is_not_classified_as_a_method_decorator() -> None:
    module = parse_source(
        """
        from builtins import staticmethod as sm

        class C:
            sm = unrelated

            @sm
            def f(self):
                pass
        """
    )

    assert [item.method_kind for item in module.classes[0].methods] == ["unknown"]


def test_property_accessors_require_an_established_property_base() -> None:
    unknown_base = parse_source(
        """
        class C:
            @unknown.setter
            def f(self, value):
                pass
        """
    )
    established = parse_source(
        """
        class C:
            @property
            def value(self):
                return 1

            @value.setter
            def value(self, value):
                pass
        """
    )

    assert [item.method_kind for item in unknown_base.classes[0].methods] == ["unknown"]
    assert [item.method_kind for item in established.classes[0].methods] == [
        "property",
        "property",
    ]


def test_structural_docstring_secret_is_redacted_without_discarding_prose() -> None:
    secret = "MIIEvQIBADANBgkqhkiG9w0BAQEFAAOCAQ8A"
    module = parse_source(
        f'"""Private key material: {secret}\nKeep this documentation."""\nx = 1'
    )

    assert module.module_docstring is not None
    assert secret not in module.module_docstring
    assert "<redacted>" in module.module_docstring
    assert "Keep this documentation." in module.module_docstring


@pytest.mark.parametrize(
    ("name", "source"),
    [
        ("multiply", "x = " + "a*" * 80_000 + "b"),
        ("matmul", "x = " + "a@" * 80_000 + "b"),
        ("bitor", "x = " + "a|" * 80_000 + "b"),
        ("bitand", "x = " + "a&" * 80_000 + "b"),
        ("bitxor", "x = " + "a^" * 80_000 + "b"),
        ("lshift", "x = " + "a<<" * 53_000 + "b"),
        ("rshift", "x = " + "a>>" * 53_000 + "b"),
        ("modulo", "x = " + "a%" * 80_000 + "b"),
        ("floor_div", "x = " + "a//" * 53_000 + "b"),
        ("comparison_lt", "x = " + "a < " * 40_000 + "b"),
        ("comparison_eq", "x = " + "a == " * 32_000 + "b"),
        ("boolean_and", "x = " + "a and " * 32_000 + "b"),
        ("boolean_or", "x = " + "a or " * 40_000 + "b"),
    ],
)
def test_operator_chains_are_rejected_before_ast_parse(
    monkeypatch: pytest.MonkeyPatch, name: str, source: str
) -> None:
    calls = _guard_ast_parse(monkeypatch)

    with pytest.raises(PythonSourceParseError) as caught:
        PythonSourceParser().parse(source=source, file_path=f"pkg/{name}.py")

    assert caught.value.code == "nesting_limit_exceeded"
    assert calls == []


def test_nested_parentheses_and_mixed_operators_rejected_before_ast_parse(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    mixed = "a * b @ c | d & e ^ f << g >> h % i // j < k == l and m or n or "
    source = "x = " + "(" * 60 + mixed * 2_000 + ")" * 60
    calls = _guard_ast_parse(monkeypatch)

    with pytest.raises(PythonSourceParseError) as caught:
        PythonSourceParser().parse(source=source, file_path="pkg/mixed.py")

    assert caught.value.code == "nesting_limit_exceeded"
    assert calls == []


def test_ordinary_mixed_operator_expression_is_accepted() -> None:
    source = (
        "result = (a + b) * c - d / e % f @ g | h & i ^ j << k >> l "
        "== m != n < p >= q and r or not s if t else u"
    )

    module = PythonSourceParser().parse(source=source, file_path="pkg/ordinary.py")

    assert [item.name for item in module.module_definitions] == ["result"]


def test_deleted_alias_is_not_classified_as_a_method_decorator() -> None:
    module = parse_source(
        """
        from builtins import staticmethod as sm
        del sm

        class C:
            @sm
            def f(self):
                pass
        """
    )

    assert [item.method_kind for item in module.classes[0].methods] == ["unknown"]


@pytest.mark.skipif(sys.version_info < (3, 11), reason="except* requires Python 3.11+")
def test_trystar_handlers_are_extracted_in_source_order() -> None:
    module = parse_source(
        """
        try:
            a = 1
        except* ValueError:
            b = 2
        except* TypeError as exc:
            c = 3
        else:
            d = 4
        finally:
            e = 5
        """
    )

    assert [item.name for item in module.module_definitions] == [
        "a",
        "b",
        "c",
        "d",
        "e",
    ]


@pytest.mark.parametrize(
    "secret",
    [
        "MIIEvQIBADANBgkqhkiG9w0BAQEFAAOCAQ8A",
        "ABCDEFGHIJKLMNOPQRSTUVWXYZABCDEFGHIJKLMNOPQRSTUVWXYZ",
        (
            "-----BEGIN PRIVATE KEY-----\n"
            "MIIEvQIBADANBgkqhkiG9w0BAQEFAAOCAQ8A\n"
            "-----END PRIVATE KEY-----"
        ),
    ],
)
def test_docstring_redaction_policy_keeps_prose(secret: str) -> None:
    module = parse_source(
        f'"""Private key: {secret}\nKeep this documentation."""\nx = 1'
    )

    assert module.module_docstring is not None
    assert secret not in module.module_docstring
    assert "<redacted>" in module.module_docstring
    assert "Keep this documentation." in module.module_docstring


def test_ordinary_docstring_prose_is_preserved() -> None:
    module = parse_source(
        '"""This is ordinary documentation with useful prose."""\nx=1'
    )

    assert (
        module.module_docstring == "This is ordinary documentation with useful prose."
    )
