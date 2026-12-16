"""Acceptance tests for file-scope glob matching and expectation validation."""

import pytest

from micro_eval.config.loader import ConfigError, load_task
from micro_eval.models.file_scope import (
    InvalidGlobError,
    InvalidPathError,
    compile_glob,
    compile_globs,
    matches_any,
    normalize_rel_path,
)
from micro_eval.models.task import ExpectationSpec


@pytest.mark.parametrize(
    ("pattern", "path", "expected"),
    [
        ("*.py", "a.py", True),
        ("*.py", "src/a.py", False),  # '*' does not cross '/'
        ("src/*.py", "src/a.py", True),
        ("src/*.py", "src/sub/a.py", False),
        ("src/**/a.py", "src/a.py", True),  # zero segments
        ("src/**/a.py", "src/x/y/a.py", True),
        ("**/a.py", "a.py", True),
        ("**/a.py", "x/y/a.py", True),
        ("**/a.py", "x/b.py", False),
        ("tests/**", "tests/a.py", True),
        ("tests/**", "tests/x/y.py", True),
        ("tests/**", "tests", False),  # trailing '**' needs a segment
        ("tests/", "tests/x/y.py", True),  # dir/ == dir/**
        ("tests/", "tests", False),
        ("tests/", "other/tests/a.py", False),
        ("**", "a", True),
        ("**", "a/b/c", True),
        ("a?c", "abc", True),
        ("a?c", "ac", False),
        ("a?c", "a/c", False),
        ("[abc].py", "b.py", True),
        ("[abc].py", "d.py", False),
        ("[!abc].py", "d.py", True),
        ("[!abc].py", "a.py", False),
        ("[!a].py", "/.py".lstrip("/"), False),
        ("f[0-9].txt", "f7.txt", True),
        ("f[0-9].txt", "fx.txt", False),
        ("[]]x", "]x", True),
        ("README.md", "readme.md", False),  # case sensitive
        ("*.md", "README.MD", False),
        ("*", ".hidden", True),
        ("a*b*c", "aXXbYYc", True),
        ("a*b*c", "aXXbYY", False),
        ("page-bounds/tests/**", "page-bounds/tests/test_x.py", True),
        ("page-bounds/tests/**", "page-bounds/mod.py", False),
        ("a/**/**/b", "a/b", True),
    ],
)
def test_glob_matrix(pattern, path, expected):
    assert compile_glob(pattern).matches(path) is expected


def test_pattern_and_path_normalization():
    assert compile_glob("./src//a.py").matches("src/a.py")
    assert compile_glob("src/a.py").matches("./src//a.py")
    assert normalize_rel_path("./a//b/./c") == "a/b/c"


@pytest.mark.parametrize(
    "pattern",
    ["", "   ", "/abs", "//abs", "../x", "a/../b", "a\x00b", "a\\b", "C:/x", "c:x", "./C:/x", ".//c:x", "./c:", "a**b", "**a/b",
     "a/**b", "[abc", "[]", "[z-a]", "[[]", ".", "./", "a" * 2000, "/".join(["a"] * 100)],
)
def test_invalid_patterns_rejected(pattern):
    with pytest.raises(InvalidGlobError):
        compile_glob(pattern)


@pytest.mark.parametrize("path", ["", ".", "/abs", "../x", "a/../b", "a\x00b"])
def test_unsafe_paths_never_match(path):
    with pytest.raises(InvalidPathError):
        normalize_rel_path(path)
    with pytest.raises(InvalidPathError):
        compile_glob("**").matches(path)


def test_backslash_in_path_is_literal():
    assert compile_glob("a*").matches("a\\b")


def test_matches_any_and_compile_globs_index():
    globs = compile_globs(["a/*.py", "b/**"])
    assert matches_any(globs, "b/c/d")
    assert not matches_any(globs, "c")
    with pytest.raises(InvalidGlobError, match="entry 1"):
        compile_globs(["ok", "../bad"])


def test_pathological_pattern_is_fast():
    glob = compile_glob("*a" * 30 + "b")
    assert glob.matches("a" * 500) is False


@pytest.mark.parametrize(
    "payload",
    [
        {"type": "file_scope", "allowed_files": ["src/**"]},
        {"type": "file_scope", "readonly_files": ["tests/"]},
        {"type": "file_scope", "allowed_files": [], "readonly_files": ["t/**"]},
        {"type": "file_changed", "path": "src/*.py"},
        {"type": "file_changed", "value": "src/*.py", "change": "added"},
        {"type": "change_limit", "max_files": 0},
        {"type": "change_limit", "max_files": 5},
    ],
)
def test_valid_expectations(payload):
    ExpectationSpec(**payload)


@pytest.mark.parametrize(
    "payload",
    [
        {"type": "file_scope"},
        {"type": "file_scope", "allowed_files": [], "readonly_files": []},
        {"type": "file_scope", "allowed_files": "src/**"},
        {"type": "file_scope", "allowed_files": None, "readonly_files": ["tests/**"]},
        {"type": "file_scope", "allowed_files": ["a"], "readonly_files": None},
        {"type": "file_scope", "allowed_files": [1]},
        {"type": "file_scope", "readonly_files": ["../x"]},
        {"type": "file_scope", "allowed_files": ["a**b"]},
        {"type": "file_scope", "allowed_files": ["/etc/**"]},
        {"type": "file_changed"},
        {"type": "file_changed", "path": "../x"},
        {"type": "file_changed", "path": "x", "change": "renamed"},
        {"type": "file_changed", "path": "x", "change": 3},
        {"type": "change_limit"},
        {"type": "change_limit", "max_files": -1},
        {"type": "change_limit", "max_files": "3"},
        {"type": "change_limit", "max_files": True},
        {"type": "change_limit", "max_files": 1.5},
    ],
)
def test_invalid_expectations(payload):
    with pytest.raises(ValueError):
        ExpectationSpec(**payload)


def test_unknown_types_and_existing_types_unaffected():
    spec = ExpectationSpec(type="regex_future", pattern="x", max_files=-1)
    assert spec.model_extra["pattern"] == "x"
    ExpectationSpec(type="contains", value="x")


def test_load_task_reports_config_error(tmp_path):
    task = tmp_path / "t.yaml"
    task.write_text(
        "id: t1\nname: t\nprompt: p\nexpectations:\n"
        "  - type: file_scope\n    allowed_files: ['../x']\n"
    )
    with pytest.raises(ConfigError, match="file_scope allowed_files"):
        load_task(task)


def test_load_task_accepts_valid_file_scope(tmp_path):
    task = tmp_path / "t.yaml"
    task.write_text(
        "id: t1\nname: t\nprompt: p\nexpectations:\n"
        "  - type: file_scope\n    readonly_files: ['tests/**']\n"
        "  - type: file_changed\n    path: 'src/*.py'\n    change: modified\n"
        "  - type: change_limit\n    max_files: 3\n"
    )
    loaded = load_task(task)
    assert loaded.expectations[0].model_extra["readonly_files"] == ["tests/**"]
