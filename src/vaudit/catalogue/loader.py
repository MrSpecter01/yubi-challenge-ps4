"""Frozen policy catalogue loader."""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from pathlib import Path
from types import MappingProxyType
from typing import Any

import yaml
from pydantic import ValidationError

from vaudit.contracts.models import Policy

_REF_PARAM_KEYS: tuple[str, ...] = (
    "lexicon",
    "safe_script_lexicon",
    "whitelist_file",
    "authority_file",
    "prefilter_terms_file",
)


@dataclass(frozen=True, slots=True)
class Catalogue:
    """Immutable snapshot of the policy catalogue loaded for an audit run."""

    version: str
    sha256: str
    policies: tuple[Policy, ...]
    _index: MappingProxyType[str, Policy]

    def by_id(self, policy_id: str) -> Policy:
        """Return a policy by ID, or raise KeyError with a clear message."""
        try:
            return self._index[policy_id]
        except KeyError as exc:
            raise KeyError(f"Unknown policy ID {policy_id!r} in catalogue v{self.version}") from exc

    def applicable(self, category: str) -> tuple[Policy, ...]:
        """Return policies that apply to the given call category."""
        return tuple(p for p in self.policies if category in p.applies_to)


def _resolve_ref_path(base_dir: Path, raw_ref: str) -> Path | None:
    candidate = base_dir / raw_ref
    if candidate.is_file():
        return candidate
    fallback = Path(raw_ref)
    if fallback.is_file():
        return fallback
    if not fallback.is_absolute():
        repo_fallback = Path(__file__).resolve().parents[3] / fallback
        if repo_fallback.is_file():
            return repo_fallback
    return None


def _compute_catalogue_sha256(
    catalogue_path: Path, raw_bytes: bytes, policies: list[Policy]
) -> str:
    hasher = hashlib.sha256()
    hasher.update(raw_bytes)

    base_dir = catalogue_path.parent
    referenced: dict[str, Path] = {}
    for policy in policies:
        for key in _REF_PARAM_KEYS:
            val = policy.params.get(key)
            if isinstance(val, str) and val:
                resolved = _resolve_ref_path(base_dir, val)
                if resolved is not None:
                    referenced[val] = resolved

    for ref_key in sorted(referenced):
        hasher.update(ref_key.encode("utf-8"))
        hasher.update(b"\x00")
        hasher.update(referenced[ref_key].read_bytes())
        hasher.update(b"\x00")

    return hasher.hexdigest()


def load_catalogue(path: Path | str = "config/catalogue.yaml") -> Catalogue:
    """Load, validate, and freeze a policy catalogue YAML file."""
    cat_path = Path(path)
    if not cat_path.is_file() and not cat_path.is_absolute():
        repo_fallback = Path(__file__).resolve().parents[3] / cat_path
        if repo_fallback.is_file():
            cat_path = repo_fallback
    if not cat_path.is_file():
        raise FileNotFoundError(f"Catalogue file not found: {cat_path}")

    raw_bytes = cat_path.read_bytes()
    data: Any = yaml.safe_load(raw_bytes)
    if not isinstance(data, dict):
        raise ValueError(f"Catalogue {cat_path} must be a YAML mapping")

    version = data.get("catalogue_version")
    if not isinstance(version, str) or not version.strip():
        raise ValueError(f"Catalogue {cat_path} is missing required 'catalogue_version' string")

    raw_policies = data.get("policies")
    if not isinstance(raw_policies, list) or not raw_policies:
        raise ValueError(f"Catalogue {cat_path} must contain a non-empty 'policies' list")

    required_fields = (
        "id",
        "name",
        "category",
        "type",
        "severity",
        "status",
        "params",
        "applies_to",
        "source",
    )

    policies: list[Policy] = []
    seen_ids: set[str] = set()
    for idx, entry in enumerate(raw_policies):
        if not isinstance(entry, dict):
            raise ValueError(f"Policy entry at index {idx} in {cat_path} must be a mapping")
        missing = [field for field in required_fields if field not in entry]
        if missing:
            entry_id = entry.get("id", f"index={idx}")
            raise ValueError(
                f"Policy {entry_id!r} in {cat_path} is missing required field(s): "
                f"{', '.join(missing)}"
            )
        try:
            policy = Policy.model_validate(entry)
        except ValidationError as exc:
            entry_id = entry.get("id", f"index={idx}")
            raise ValueError(f"Invalid policy {entry_id!r} in {cat_path}: {exc}") from exc

        if policy.id in seen_ids:
            raise ValueError(f"Duplicate policy id {policy.id!r} in {cat_path}")
        seen_ids.add(policy.id)
        policies.append(policy)

    sha256 = _compute_catalogue_sha256(cat_path, raw_bytes, policies)
    index = MappingProxyType({p.id: p for p in policies})
    return Catalogue(
        version=version,
        sha256=sha256,
        policies=tuple(policies),
        _index=index,
    )
