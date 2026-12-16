"""Pydantic shape of the read-only harness catalog payload (GRO-1285).

``micro-eval harness list --format json`` prints exactly this document; the
zod mirror in ``ui/src/lib/harness-schema.ts`` is compared against its JSON
Schema, and the golden fixture ``tests/contract/golden/harness-catalog.json``
keeps both in lock-step. Every model is strict and forbids extra fields, so a
field that could carry a secret, environment value or host path cannot be
added without changing the contract.
"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict

CATALOG_SCHEMA_VERSION = "1.0"


class _Strict(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")


class HarnessParamInfo(_Strict):
    name: str
    type: Literal["integer", "enum", "enum_list"]
    default: int | str | list[str]
    choices: list[str]
    minimum: int | None
    maximum: int | None
    description: str


class HarnessInfo(_Strict):
    id: str
    display_name: str
    params: list[HarnessParamInfo]
    supported_subject_kinds: list[str]
    model_suggestions: list[str]
    accepts_model: bool
    cost_self_report: bool


class HarnessCatalog(_Strict):
    schema_version: Literal["1.0"]
    harnesses: list[HarnessInfo]


def build_catalog() -> HarnessCatalog:
    """The catalog document, validated against its own shape."""
    from micro_eval.harness.catalog import list_harnesses

    return HarnessCatalog.model_validate(
        {"schema_version": CATALOG_SCHEMA_VERSION, "harnesses": list_harnesses()}
    )
