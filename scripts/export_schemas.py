"""Export JSON Schemas for all top-level VAudit contract models into schemas/."""

from __future__ import annotations

import json
from pathlib import Path

from pydantic import BaseModel

from vaudit.contracts.models import (
    Alert,
    CallHistoryEntry,
    CallRecord,
    Campaign,
    CaseRecord,
    CheckResult,
    CustomerProfile,
    DLQEntry,
    EnrichmentSnapshot,
    InteractionRecord,
    Policy,
    Report,
    ReviewItem,
    RunManifest,
)

EXPORT_MODELS: tuple[type[BaseModel], ...] = (
    CallRecord,
    CustomerProfile,
    CaseRecord,
    CallHistoryEntry,
    Campaign,
    EnrichmentSnapshot,
    InteractionRecord,
    Policy,
    CheckResult,
    Report,
    Alert,
    ReviewItem,
    DLQEntry,
    RunManifest,
)


def export_schemas(out_dir: Path | str = "schemas") -> list[Path]:
    """Write JSON Schema files for all contract models and return written paths."""
    target_dir = Path(out_dir)
    target_dir.mkdir(parents=True, exist_ok=True)
    written: list[Path] = []
    for model in EXPORT_MODELS:
        schema = model.model_json_schema()
        out_path = target_dir / f"{model.__name__}.json"
        out_path.write_text(json.dumps(schema, indent=2, sort_keys=True) + "\n", encoding="utf-8")
        written.append(out_path)
    return written


def main() -> None:
    paths = export_schemas()
    print(f"Exported {len(paths)} schemas to schemas/")


if __name__ == "__main__":
    main()
