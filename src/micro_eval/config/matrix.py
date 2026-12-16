"""Expansion of the eval.yaml ``matrix:`` section into configuration entries.

Spec: architecture.md Part II section 3.1 "笛卡尔积展开" (GRO-1286). The
expansion is pure data work: it turns the matrix mapping into the plain
dictionaries a hand-written ``configurations:`` entry would hold, so the
loader parses them with the same code path and the result (digests, plan,
manifest) is identical to the hand-written form.

Error messages never echo user text that could be a pasted secret (unknown
keys, params names); they name the matrix key and the position of the value.
"""

from __future__ import annotations

import itertools
import re
from dataclasses import dataclass
from typing import Any

from pydantic import ValidationError

from micro_eval.harness.catalog import CUSTOM_HARNESS, HarnessError, get_harness
from micro_eval.models.configuration import MAX_REPETITIONS, SAFE_ID_RE, SubjectSpec

MATRIX_KEYS = ("harnesses", "models", "subjects", "params", "environments", "repetitions")
# Keys that are value lists; ``repetitions`` is a plain integer, not a dimension.
_DIMENSIONS = ("harnesses", "models", "subjects", "params", "environments")
# Dimension order inside a generated column id.
_ID_ORDER = ("harnesses", "models", "subjects", "params", "environments")
MAX_MATRIX_COLUMNS = 100
_SINGULAR_HINTS = {
    "harness": "harnesses", "model": "models", "subject": "subjects", "param": "params",
    "environment": "environments", "repetition": "repetitions",
}
_UNSAFE_ID_CHARS_RE = re.compile(r"[^A-Za-z0-9_.:-]+")


class MatrixError(ValueError):
    """An invalid ``matrix:`` section. ``field`` is the matrix path, e.g. ``matrix.models[1]``."""

    def __init__(self, message: str, *, field: str = "matrix") -> None:
        self.field = field
        super().__init__(message)


@dataclass(frozen=True)
class MatrixColumn:
    """One expanded column: the configuration entry plus where each value came from."""

    item: dict[str, Any]
    # Dimension key -> index of the value inside that matrix list.
    origin: dict[str, int]


def _safe_id(value: str) -> bool:
    return bool(SAFE_ID_RE.fullmatch(value)) and set(value) != {"."}


def _slug(text: str) -> str:
    return _UNSAFE_ID_CHARS_RE.sub("-", text).strip("-")


def _usable_slug(text: str) -> str | None:
    slug = _slug(text)
    return slug if slug and set(slug) != {"."} else None


def _value_list(matrix: dict[str, Any], key: str) -> list[Any] | None:
    if key not in matrix:
        return None
    values = matrix[key]
    if not isinstance(values, list):
        raise MatrixError(f"matrix.{key} must be a list", field=f"matrix.{key}")
    if not values:
        raise MatrixError(f"matrix.{key} must not be empty; omit it to use the default", field=f"matrix.{key}")
    return values


def _split_id(key: str, index: int, value: Any) -> tuple[str | None, Any]:
    """Pop an explicit ``id`` from a mapping value; return ``(id, rest)``."""
    if not isinstance(value, dict) or "id" not in value:
        return None, value
    explicit = value["id"]
    field = f"matrix.{key}[{index}]"
    if not isinstance(explicit, str) or not _safe_id(explicit):
        raise MatrixError(f"{field}.id must be path-safe: A-Z a-z 0-9 _ . : - only", field=f"{field}.id")
    return explicit, {k: v for k, v in value.items() if k != "id"}


def expand_matrix(matrix: Any) -> list[MatrixColumn]:
    """Expand a ``matrix:`` mapping into columns; the first one is the baseline."""
    if not isinstance(matrix, dict):
        raise MatrixError("matrix must be a mapping")
    for position, key in enumerate(matrix, start=1):
        if key not in MATRIX_KEYS:
            hint = _SINGULAR_HINTS.get(key) if isinstance(key, str) else None
            suffix = f"; did you mean '{hint}'?" if hint else ""
            raise MatrixError(
                f"matrix key entry {position} is not a matrix key (allowed: {', '.join(MATRIX_KEYS)}){suffix}"
            )

    environments = matrix.get("environments")
    if environments:
        raise MatrixError(
            "matrix.environments is not supported yet; declare environment on each column instead",
            field="matrix.environments",
        )
    if "environments" in matrix and not isinstance(environments, list):
        raise MatrixError("matrix.environments must be a list", field="matrix.environments")

    repetitions = matrix.get("repetitions", 1)
    if isinstance(repetitions, bool) or not isinstance(repetitions, int) or repetitions < 1:
        raise MatrixError("matrix.repetitions must be an integer >= 1", field="matrix.repetitions")
    if repetitions > MAX_REPETITIONS:
        raise MatrixError(
            f"matrix.repetitions must be at most {MAX_REPETITIONS} per column",
            field="matrix.repetitions",
        )

    if "harnesses" not in matrix:
        raise MatrixError("matrix.harnesses is required", field="matrix.harnesses")
    harnesses = _value_list(matrix, "harnesses") or []
    models = _value_list(matrix, "models")
    subjects = _value_list(matrix, "subjects")
    params = _value_list(matrix, "params")

    # Per-dimension values: (value id candidate or None, payload, id fallback).
    harness_vals = [_harness_value(index, value) for index, value in enumerate(harnesses)]
    model_vals = [_model_value(index, value) for index, value in enumerate(models or [None])]
    subject_vals = [_subject_value(index, value) for index, value in enumerate(subjects or [None])]
    param_vals = [_params_value(index, value) for index, value in enumerate(params or [{}])]

    dims: dict[str, list[tuple[str | None, Any]]] = {
        "harnesses": harness_vals,
        "models": model_vals,
        "subjects": subject_vals,
        "params": param_vals,
        "environments": [(None, None)],
    }
    provided = {key for key in _DIMENSIONS if key in matrix}

    total = 1
    for values in dims.values():
        total *= len(values)
    if total > MAX_MATRIX_COLUMNS:
        raise MatrixError(f"matrix expands to {total} columns; the limit is {MAX_MATRIX_COLUMNS}")

    # Value ids matter only for dimensions with more than one value.
    for key in _ID_ORDER:
        values = dims[key]
        if len(values) < 2:
            continue
        seen: dict[str, int] = {}
        for index, (value_id, _) in enumerate(values):
            if value_id is None and key == "models":
                raise MatrixError(
                    f"matrix.models[{index}] has no characters usable in a column id; "
                    "declare these columns under configurations",
                    field=f"matrix.models[{index}]",
                )
            if value_id is None:
                raise MatrixError(
                    f"matrix.{key}[{index}] needs an explicit id: {key} with more than one value "
                    "must each carry an id",
                    field=f"matrix.{key}[{index}]",
                )
            if value_id in seen:
                raise MatrixError(
                    f"matrix.{key}[{index}] has the same id as matrix.{key}[{seen[value_id]}]; "
                    "give each value its own id",
                    field=f"matrix.{key}[{index}]",
                )
            seen[value_id] = index

    columns: list[MatrixColumn] = []
    owners: dict[str, dict[str, int]] = {}
    indexed = {key: list(enumerate(values)) for key, values in dims.items()}
    for combo in itertools.product(*(indexed[key] for key in _ID_ORDER)):
        origin = {key: pair[0] for key, pair in zip(_ID_ORDER, combo)}
        parts = [
            str(pair[1][0]) for key, pair in zip(_ID_ORDER, combo) if len(dims[key]) > 1
        ]
        column_id = "-".join(parts) if parts else str(combo[0][1][0])
        shown = {key: index for key, index in origin.items() if key in provided}
        if not _safe_id(column_id):
            raise MatrixError(
                f"generated column id for {_describe(shown)} is not path-safe; give the values explicit ids"
            )
        if column_id in owners:
            raise MatrixError(
                f"matrix generates the same column id '{column_id}' for {_describe(owners[column_id])} "
                f"and {_describe(shown)}; give the values explicit ids"
            )
        owners[column_id] = shown
        item: dict[str, Any] = {
            "id": column_id,
            "harness": combo[0][1][1],
            "role": "baseline" if not columns else "candidate",
            "repetitions": repetitions,
        }
        model = combo[1][1][1]
        if model is not None:
            item["model"] = model
        subject = combo[2][1][1]
        if subject is not None:
            item["subject"] = dict(subject)
        if combo[3][1][1]:
            item["params"] = dict(combo[3][1][1])
        columns.append(MatrixColumn(item=item, origin={k: i for k, i in origin.items() if k in provided}))
    return columns


def _describe(origin: dict[str, int]) -> str:
    if not origin:
        return "the matrix"
    return ", ".join(f"{key}[{index}]" for key, index in origin.items())


def _harness_value(index: int, value: Any) -> tuple[str | None, Any]:
    field = f"matrix.harnesses[{index}]"
    if not isinstance(value, str):
        raise MatrixError(f"{field} must be a harness id string", field=field)
    if value == CUSTOM_HARNESS:
        raise MatrixError(
            f"{field}: harness: custom is not allowed in matrix; declare custom columns under configurations",
            field=field,
        )
    try:
        get_harness(value)
    except HarnessError as exc:
        raise MatrixError(f"{field}: {exc}", field=field) from None
    return value, value


def _model_value(index: int, value: Any) -> tuple[str | None, Any]:
    field = f"matrix.models[{index}]"
    if value is None:
        return "default", None
    if not isinstance(value, str) or not value.strip():
        raise MatrixError(f"{field} must be a non-empty string or null", field=field)
    # No usable slug is only a problem when models enter the column id.
    return _usable_slug(value), value


def _subject_value(index: int, value: Any) -> tuple[str | None, Any]:
    field = f"matrix.subjects[{index}]"
    if value is None:
        return "none", None
    if not isinstance(value, dict):
        raise MatrixError(f"{field} must be a mapping or null", field=field)
    explicit, rest = _split_id("subjects", index, value)
    try:
        spec = SubjectSpec.model_validate(rest)
    except ValidationError as exc:
        detail = "; ".join(
            f"{'.'.join(str(p) for p in err['loc'])}: {err['msg']}"
            for err in exc.errors(include_input=False, include_url=False, include_context=False)
        )
        raise MatrixError(f"{field}: {detail}", field=field) from None
    if explicit is not None:
        return explicit, rest
    return _usable_slug(spec.path.rsplit("/", 1)[-1]), rest


def _params_value(index: int, value: Any) -> tuple[str | None, Any]:
    field = f"matrix.params[{index}]"
    if not isinstance(value, dict):
        raise MatrixError(f"{field} must be a mapping", field=field)
    explicit, rest = _split_id("params", index, value)
    return explicit, rest


def column_error_field(field: str | None, origin: dict[str, int]) -> str:
    """Matrix path for an error raised while parsing one expanded column."""
    top = (field or "").split(".", 1)[0]
    key = {"model": "models", "params": "params", "subject": "subjects", "harness": "harnesses"}.get(top)
    if key is not None and key in origin:
        return f"matrix.{key}[{origin[key]}]"
    return "matrix"
