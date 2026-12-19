"""Traceback parser tests for serena_agent.operators (moved from the retired
claudecode cc_trace_hook test module)."""

import pytest


@pytest.mark.parametrize(
    "language, body, expected_file, expected_line",
    [
        (
            "python",
            "Traceback (most recent call last):\n"
            "  File \"pkg/mod.py\", line 10, in func\n"
            "ValueError: bad\n",
            "pkg/mod.py",
            10,
        ),
        (
            "java",
            "Exception in thread \"main\" java.util.EmptyStackException\n"
            "\tat java.base/java.util.Stack.peek(Stack.java:103)\n"
            "\tat com.github.javaparser.ast.Node$PostOrderIterator.next(Node.java:1157)\n",
            "Node.java",
            1157,
        ),
        (
            "go",
            "panic: bad\n\n"
            "github.com/acme/project/pkg.Run(...)\n"
            "\t/work/pkg/foo.go:42 +0x20\n",
            "/work/pkg/foo.go",
            42,
        ),
        (
            "rust",
            "thread 'word::tests::regression_word_regexp_iteration' panicked at crates/regex/src/word.rs:361:9:\n"
            "   0: my_crate::run\n"
            "      at /work/src/lib.rs:42:9\n",
            "crates/regex/src/word.rs",
            361,
        ),
        (
            "ruby",
            "/work/lib/foo.rb:42:in `run'\n"
            "bad (RuntimeError)\n",
            "/work/lib/foo.rb",
            42,
        ),
        (
            "js",
            "TypeError: bad\n"
            "    at run (/work/src/foo.js:42:17)\n",
            "/work/src/foo.js",
            42,
        ),
        (
            "ts",
            "Error: bad\n"
            "    at run (/work/src/foo.ts:42:17)\n",
            "/work/src/foo.ts",
            42,
        ),
        (
            "c",
            "#0 0x00000001 in run src/foo.c:42\n"
            "Segmentation fault (core dumped)\n",
            "src/foo.c",
            42,
        ),
        (
            "cpp_linker",
            "/usr/bin/ld: /tmp/ccuFmP4Z.o: in function `fmt::v10::detail::check_char_specs(fmt::v10::format_specs const&)':\n"
            "test_char_range.cpp:(.text._ZN3fmt3v106detail16check_char_specsERKNS0_12format_specsE]+0x44): "
            "undefined reference to `fmt::v10::report_error(char const*)'\n",
            "test_char_range.cpp",
            1,
        ),
        (
            "cpp",
            "src/foo.cpp:42: Failure\n"
            "Expected equality of these values\n",
            "src/foo.cpp",
            42,
        ),
        (
            "php",
            "PHP Fatal error: Uncaught RuntimeException: bad in /work/src/Foo.php:42\n"
            "#0 /work/src/Foo.php(42): Foo->run()\n",
            "/work/src/Foo.php",
            42,
        ),
    ],
)
def test_trace_analysis_parser_recognizes_multilang_frames(
    language, body, expected_file, expected_line
):
    from serena_agent import operators as ops

    frames, _exception = ops._parse_traceback(body)
    assert any(
        frame["file"] == expected_file and frame["line"] == expected_line
        for frame in frames
    ), (language, frames)


def test_trace_analysis_path_line_scanner_covers_benchmark_extensions(tmp_path):
    from serena_agent import operators as ops

    for rel in [
        "src/foo.py",
        "src/foo.java",
        "src/foo.go",
        "src/foo.rs",
        "src/foo.rb",
        "src/foo.js",
        "src/foo.ts",
        "src/foo.c",
        "src/foo.cpp",
        "src/Foo.php",
    ]:
        path = tmp_path / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("raise_or_throw_here()\n")

    body = "\n".join([
        f"{rel}:1: Error: bad"
        for rel in [
            "src/foo.py",
            "src/foo.java",
            "src/foo.go",
            "src/foo.rs",
            "src/foo.rb",
            "src/foo.js",
            "src/foo.ts",
            "src/foo.c",
            "src/foo.cpp",
            "src/Foo.php",
        ]
    ])

    pairs = ops._extract_in_package_path_line_pairs(body, tmp_path)
    assert pairs == [
        ("src/foo.py", 1),
        ("src/foo.java", 1),
        ("src/foo.go", 1),
        ("src/foo.rs", 1),
        ("src/foo.rb", 1),
        ("src/foo.js", 1),
        ("src/foo.ts", 1),
        ("src/foo.c", 1),
        ("src/foo.cpp", 1),
        ("src/Foo.php", 1),
    ]


def test_trace_analysis_path_line_scanner_covers_real_compiler_diagnostics(tmp_path):
    from serena_agent import operators as ops

    for rel in [
        "promql/engine_test.go",
        "tokio/src/runtime/tests/queue.rs",
        "extmod/moducryptolib.c",
    ]:
        path = tmp_path / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("fail_here()\n")

    body = (
        "promql/engine_test.go:54:18: undefined: NewActiveQueryTracker\n"
        "   --> tokio/src/runtime/tests/queue.rs:199:17\n"
        "../../extmod/moducryptolib.c:64:10: fatal error: mbedtls/aes.h: No such file or directory\n"
    )

    pairs = ops._extract_in_package_path_line_pairs(body, tmp_path)
    assert pairs == [
        ("promql/engine_test.go", 54),
        ("tokio/src/runtime/tests/queue.rs", 199),
        ("extmod/moducryptolib.c", 64),
    ]
