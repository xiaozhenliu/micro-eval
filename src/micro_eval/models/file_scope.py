"""Glob compilation and matching for file-scope expectations.

Pure standard-library code with no filesystem access. Patterns are only ever
matched against relative path strings produced by the engine; they are never
handed to the filesystem for expansion, so a pattern cannot reach outside the
workspace (spec: task-file-scope.md section 1.3 / 4.1).

Matching is implemented without ``re`` so a hostile pattern cannot cause
catastrophic backtracking; cost is bounded by pattern length x path length.

Syntax (POSIX separators, case sensitive):

* ``*``   any run of characters inside one path segment (dotfiles included)
* ``?``   exactly one character inside one segment
* ``[abc]`` / ``[!abc]`` / ``[a-z]``  character sets (never match ``/``)
* ``**``  zero or more directory segments; only as a whole segment
* trailing ``/``  ``dir/`` is ``dir/**``; a trailing ``**`` needs at least one
  more segment, so ``dir/**`` matches ``dir/a`` but not ``dir`` itself
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Iterable, Sequence

MAX_PATTERN_LENGTH = 1024
MAX_PATTERN_SEGMENTS = 64
MAX_PATTERNS = 256

_DRIVE_RE = re.compile(r"^[A-Za-z]:")
_ANY_DEPTH = "**"


class InvalidGlobError(ValueError):
    """A glob pattern violates the file-scope pattern rules."""


class InvalidPathError(ValueError):
    """A path cannot be treated as a workspace-relative path."""


def normalize_rel_path(path: str) -> str:
    """Normalize an engine-produced relative path for matching.

    Drops leading ``./``, ``.`` segments and repeated ``/``. Raises
    ``InvalidPathError`` for absolute paths, ``..`` segments, NUL bytes and
    paths that normalize to nothing, so a caller can never silently match an
    unsafe path. Backslashes are legal POSIX filename characters and are kept.
    """
    if not isinstance(path, str):
        raise InvalidPathError("path must be a string")
    if "\x00" in path:
        raise InvalidPathError("path must not contain NUL")
    if path.startswith("/"):
        raise InvalidPathError("path must be relative to the workspace root")
    parts = [part for part in path.split("/") if part not in ("", ".")]
    if any(part == ".." for part in parts):
        raise InvalidPathError("path must not contain '..' segments")
    if not parts:
        raise InvalidPathError("path must not be empty")
    return "/".join(parts)


@dataclass(frozen=True)
class _Set:
    negated: bool
    chars: frozenset[str]
    ranges: tuple[tuple[str, str], ...]

    def contains(self, ch: str) -> bool:
        hit = ch in self.chars or any(lo <= ch <= hi for lo, hi in self.ranges)
        return hit != self.negated


# A segment token is a literal char, "*" (STAR), "?" (ANY) or a _Set.
_STAR = "*"
_ANY = "?"


def _parse_segment(segment: str) -> tuple:
    tokens: list = []
    i = 0
    n = len(segment)
    while i < n:
        ch = segment[i]
        if ch == "*":
            if not tokens or tokens[-1] is not _STAR:
                tokens.append(_STAR)
            i += 1
        elif ch == "?":
            tokens.append(_ANY)
            i += 1
        elif ch == "[":
            i += 1
            negated = False
            if i < n and segment[i] == "!":
                negated = True
                i += 1
            chars: set[str] = set()
            ranges: list[tuple[str, str]] = []
            first = True
            closed = False
            while i < n:
                c = segment[i]
                if c == "]" and not first:
                    closed = True
                    i += 1
                    break
                first = False
                if c == "[":
                    raise InvalidGlobError("nested '[' in character set is not supported")
                if i + 2 < n and segment[i + 1] == "-" and segment[i + 2] != "]":
                    hi = segment[i + 2]
                    if hi == "[":
                        raise InvalidGlobError("nested '[' in character set is not supported")
                    if hi < c:
                        raise InvalidGlobError("character range is reversed")
                    ranges.append((c, hi))
                    i += 3
                else:
                    chars.add(c)
                    i += 1
            if not closed:
                raise InvalidGlobError("unterminated character set")
            tokens.append(_Set(negated, frozenset(chars), tuple(ranges)))
        elif ch == "]":
            tokens.append(ch)
            i += 1
        else:
            tokens.append(ch)
            i += 1
    return tuple(tokens)


def _token_matches(token, ch: str) -> bool:
    if token is _ANY:
        return True
    if isinstance(token, _Set):
        return token.contains(ch)
    return token == ch


def _segment_matches(tokens: tuple, text: str) -> bool:
    """Iterative wildcard match for one segment (no regex, O(n*m))."""
    n = len(tokens)
    i = j = 0
    star = -1
    mark = 0
    while j < len(text):
        if i < n and tokens[i] is _STAR:
            star = i
            mark = j
            i += 1
        elif i < n and _token_matches(tokens[i], text[j]):
            i += 1
            j += 1
        elif star != -1:
            i = star + 1
            mark += 1
            j = mark
        else:
            return False
    while i < n and tokens[i] is _STAR:
        i += 1
    return i == n


@dataclass(frozen=True)
class CompiledGlob:
    """A validated glob; ``segments`` holds tokens or the ``**`` sentinel."""

    pattern: str
    segments: tuple

    def matches(self, path: str) -> bool:
        """Return True if the normalized relative ``path`` matches."""
        parts = normalize_rel_path(path).split("/")
        pat = self.segments
        # table[pi][si]: pattern[pi:] matches parts[si:]
        rows = len(pat) + 1
        cols = len(parts) + 1
        table = [[False] * cols for _ in range(rows)]
        table[rows - 1][cols - 1] = True
        for pi in range(rows - 2, -1, -1):
            seg = pat[pi]
            for si in range(cols - 1, -1, -1):
                if seg is _ANY_DEPTH:
                    table[pi][si] = table[pi + 1][si] or (si < cols - 1 and table[pi][si + 1])
                elif si < cols - 1:
                    table[pi][si] = _segment_matches(seg, parts[si]) and table[pi + 1][si + 1]
        return table[0][0]


def compile_glob(pattern: str) -> CompiledGlob:
    """Validate and compile one pattern; raises ``InvalidGlobError``."""
    if not isinstance(pattern, str):
        raise InvalidGlobError("glob must be a string")
    if not pattern.strip():
        raise InvalidGlobError("glob must not be empty")
    if len(pattern) > MAX_PATTERN_LENGTH:
        raise InvalidGlobError(f"glob is longer than {MAX_PATTERN_LENGTH} characters")
    if "\x00" in pattern:
        raise InvalidGlobError("glob must not contain NUL")
    if "\\" in pattern:
        raise InvalidGlobError("glob must use '/' separators (no backslash)")
    if pattern.startswith("/"):
        raise InvalidGlobError("glob must be relative to the workspace root (no leading '/')")
    if _DRIVE_RE.match(pattern):
        raise InvalidGlobError("glob must not start with a drive prefix")

    trailing_slash = pattern.endswith("/")
    raw_segments = [part for part in pattern.split("/") if part not in ("", ".")]
    if not raw_segments:
        raise InvalidGlobError("glob must name at least one path segment")
    if any(part == ".." for part in raw_segments):
        raise InvalidGlobError("glob must not contain '..' segments")
    # Re-check after dropping "./" and repeated "/" so "./C:/x" cannot slip by.
    if _DRIVE_RE.match(raw_segments[0]):
        raise InvalidGlobError("glob must not start with a drive prefix")
    for part in raw_segments:
        if "**" in part and part != _ANY_DEPTH:
            raise InvalidGlobError("'**' must be a whole path segment")
    if trailing_slash and raw_segments[-1] != _ANY_DEPTH:
        raw_segments.append(_ANY_DEPTH)
    if len(raw_segments) > MAX_PATTERN_SEGMENTS:
        raise InvalidGlobError(f"glob has more than {MAX_PATTERN_SEGMENTS} segments")

    segments: list = []
    for part in raw_segments:
        if part == _ANY_DEPTH:
            if segments and segments[-1] is _ANY_DEPTH:
                continue
            segments.append(_ANY_DEPTH)
        else:
            segments.append(_parse_segment(part))
    if segments[-1] is _ANY_DEPTH:
        # A trailing "**" must consume at least one segment.
        segments.append((_STAR,))
    return CompiledGlob(pattern=pattern, segments=tuple(segments))


def compile_globs(patterns: Iterable[str]) -> tuple[CompiledGlob, ...]:
    """Compile a pattern list; raises ``InvalidGlobError`` naming the index."""
    items = list(patterns)
    if len(items) > MAX_PATTERNS:
        raise InvalidGlobError(f"more than {MAX_PATTERNS} glob patterns")
    compiled: list[CompiledGlob] = []
    for index, item in enumerate(items):
        try:
            compiled.append(compile_glob(item))
        except InvalidGlobError as exc:
            raise InvalidGlobError(f"entry {index}: {exc}") from None
    return tuple(compiled)


def matches_any(globs: Sequence[CompiledGlob], path: str) -> bool:
    """True if any compiled glob matches the relative ``path``."""
    return any(glob.matches(path) for glob in globs)
