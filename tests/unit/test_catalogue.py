"""Unit tests for frozen catalogue loader."""

from __future__ import annotations

from dataclasses import FrozenInstanceError
from pathlib import Path

import pytest
import yaml

from vaudit.catalogue import load_catalogue
from vaudit.contracts import PolicyStatus


def test_load_catalogue_success() -> None:
    cat = load_catalogue("config/catalogue.yaml")
    assert cat.version == "2026.12.0"
    assert len(cat.sha256) == 64
    assert len(cat.policies) == 39

    a1 = cat.by_id("A1")
    assert a1.status == PolicyStatus.IMPLEMENTED
    assert a1.params["window_start"] == "08:00"

    a4 = cat.by_id("A4")
    assert a4.status == PolicyStatus.PLANNED


def test_catalogue_is_frozen() -> None:
    cat = load_catalogue("config/catalogue.yaml")
    with pytest.raises(FrozenInstanceError):
        cat.version = "9999.0.0"  # type: ignore[misc]
    with pytest.raises(TypeError):
        cat._index["A1"] = cat.by_id("A3")  # type: ignore[index]


def test_catalogue_missing_required_field_fails_clearly(tmp_path: Path) -> None:
    bad_cat = {
        "catalogue_version": "2026.12.0",
        "policies": [
            {
                "id": "A1",
                "name": "Missing fields test",
                "category": "A",
                "type": "H",
                # severity, status, params, applies_to, source missing
            }
        ],
    }
    bad_file = tmp_path / "bad_catalogue.yaml"
    bad_file.write_text(yaml.safe_dump(bad_cat), encoding="utf-8")

    with pytest.raises(ValueError, match="missing required field"):
        load_catalogue(bad_file)
