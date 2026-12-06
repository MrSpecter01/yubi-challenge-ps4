"""P7: Catalogue version and sha256 pinning invariant across mid-run file changes."""

from __future__ import annotations

import shutil
from pathlib import Path

import pytest

from tests.invariants.conftest import ensure_all_checks_registered, write_call_subset
from vaudit.catalogue.loader import load_catalogue
from vaudit.pipeline import runner
from vaudit.pipeline.runner import run_pipeline_sync


@pytest.mark.invariants
def test_p7_catalogue_version_pinned_per_run(
    inv_dataset_dir: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ensure_all_checks_registered()
    cfg_dir = tmp_path / "config"
    shutil.copytree("config", cfg_dir)
    cat_path = cfg_dir / "catalogue.yaml"

    expected_cat = load_catalogue(cat_path)
    in_dir = tmp_path / "in_p7"
    write_call_subset(inv_dataset_dir / "stream", in_dir, limit=20)

    mutated = False
    orig_normalise = runner.normalise_call

    def _mutating_normalise(call):  # type: ignore[no-untyped-def]
        nonlocal mutated
        if not mutated:
            text = cat_path.read_text(encoding="utf-8")
            cat_path.write_text(
                text.replace(
                    f'catalogue_version: "{expected_cat.version}"',
                    'catalogue_version: "2099.99.0"',
                    1,
                ),
                encoding="utf-8",
            )
            mutated = True
        return orig_normalise(call)

    monkeypatch.setattr(runner, "normalise_call", _mutating_normalise)

    manifest, reports = run_pipeline_sync(
        input_path=in_dir,
        out_dir=tmp_path / "out_p7",
        catalogue_path=cat_path,
        sources_path=inv_dataset_dir / "sources.db",
        workers=4,
        markdown_mode="none",
    )

    assert mutated is True
    assert len(reports) == 20
    assert manifest.catalogue_version == expected_cat.version
    assert {r.catalogue_version for r in reports} == {expected_cat.version}
    assert {r.catalogue_sha256 for r in reports} == {expected_cat.sha256}
