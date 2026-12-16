"""Evaluation result models."""

from __future__ import annotations

import re
from typing import Any, Literal

from pydantic import BaseModel, Field, field_validator, model_serializer, model_validator

SCHEMA_VERSION = "1.0"

# evaluator_meta values are scalars or one-level-nested scalar dicts (R1).
MetaScalar = str | int | float | bool | None
MetaValue = MetaScalar | dict[str, MetaScalar]


# Failure tags (I9.2 item 6, architecture spec Part I section 5.7): short
# identifiers a human reviewer attaches to a cell.
FAILURE_TAG_PATTERN = r"^[a-z0-9][a-z0-9_-]{0,39}$"
FAILURE_TAG_RE = re.compile(FAILURE_TAG_PATTERN)
MAX_FAILURE_TAGS = 10


def normalize_failure_tags(tags: Any) -> list[str]:
    """Validate and de-duplicate failure tags, keeping input order.

    Error messages carry only the position of the offending tag, never its
    text: tags come from untrusted input and may be arbitrarily long.
    """
    if tags is None:
        return []
    if not isinstance(tags, (list, tuple)):
        raise ValueError("failure_tags must be a list of strings")
    result: list[str] = []
    for index, tag in enumerate(tags):
        if not isinstance(tag, str) or FAILURE_TAG_RE.fullmatch(tag) is None:
            raise ValueError(
                f"failure tag #{index + 1} is invalid: use 1-40 characters of "
                "lowercase letters, digits, '_' or '-', starting with a letter or digit"
            )
        if tag not in result:
            result.append(tag)
    if len(result) > MAX_FAILURE_TAGS:
        raise ValueError(f"at most {MAX_FAILURE_TAGS} distinct failure tags are allowed")
    return result


class EvaluationResult(BaseModel):
    """Validator or human evaluation for one cell."""

    schema_version: str = SCHEMA_VERSION
    evaluation_id: str
    cell_id: str
    evaluator_type: str = "validator"
    evaluator: str = "micro-eval"
    pass_fail: str | None = None
    score: float | None = None
    scores: dict[str, float] = Field(default_factory=dict)
    evaluator_meta: dict[str, MetaValue] | None = None
    rubric_hash: str | None = None
    comment: str = ""
    evidence_refs: list[str] = Field(default_factory=list)
    # Only human review results may carry tags; omitted from serialized output
    # when empty so older run.json files and golden fixtures stay unchanged.
    failure_tags: list[str] = Field(default_factory=list)
    created_at: str = ""

    @model_serializer(mode="wrap")
    def _omit_empty_failure_tags(self, handler: Any) -> dict[str, Any]:
        data = handler(self)
        if not data.get("failure_tags"):
            data.pop("failure_tags", None)
        return data

    @field_validator("failure_tags", mode="before")
    @classmethod
    def failure_tags_valid(cls, value: Any) -> list[str]:
        return normalize_failure_tags(value)

    @model_validator(mode="after")
    def failure_tags_human_only(self) -> "EvaluationResult":
        if self.failure_tags and self.evaluator_type != "human":
            raise ValueError("failure_tags are only allowed on human evaluations")
        return self

    @field_validator("evaluator_meta")
    @classmethod
    def meta_is_one_level_nested(cls, value: dict[str, MetaValue] | None) -> dict[str, MetaValue] | None:
        # R1: values may be scalars or dicts of scalars, never deeper nesting.
        if value is None:
            return None
        for item in value.values():
            if isinstance(item, dict):
                for inner in item.values():
                    if isinstance(inner, (dict, list)):
                        raise ValueError("evaluator_meta allows at most one level of nesting")
        return value

    @field_validator("pass_fail")
    @classmethod
    def pass_fail_known(cls, value: str | None) -> str | None:
        if value is not None and value not in {"pass", "fail"}:
            raise ValueError("pass_fail must be pass, fail, or null")
        return value

    @model_validator(mode="after")
    def pass_fail_requires_evidence(self) -> "EvaluationResult":
        if self.pass_fail is not None and not self.evidence_refs:
            raise ValueError("pass_fail evaluation requires evidence_refs")
        return self


class PairwiseVoteMeta(BaseModel):
    """Metadata attached to the two human evaluations produced by one vote.

    Construction helper only: it is dumped into
    ``EvaluationResult.evaluator_meta["pairwise_vote"]`` (R27 field list).
    """

    schema_version: str = SCHEMA_VERSION
    pair_id: str
    winner_configuration_id: str | None = None
    same: bool = False
    left_configuration_id: str
    right_configuration_id: str
    winner_slot: Literal["left", "right", "same"]
    slot: Literal["left", "right"]
