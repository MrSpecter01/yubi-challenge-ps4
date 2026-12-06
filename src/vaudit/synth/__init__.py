"""Synthetic data generator package for VAudit (WS1)."""

from vaudit.synth.composer import compose_call
from vaudit.synth.entities import (
    AGENTS,
    BOT_VERSIONS,
    OFFICIAL_CHANNELS,
    EntityStore,
    generate_entities,
    write_sources_db,
)
from vaudit.synth.generator import DatasetStats, SplitStats, generate_dataset
from vaudit.synth.injectors import (
    NEAR_MISS_KINDS,
    P0_INJECTORS,
    apply_asr_noise,
    apply_caller_manipulation,
    apply_near_miss,
    inject_violations,
    insert_judge_injection,
)

__all__ = [
    "AGENTS",
    "BOT_VERSIONS",
    "DatasetStats",
    "EntityStore",
    "NEAR_MISS_KINDS",
    "OFFICIAL_CHANNELS",
    "P0_INJECTORS",
    "SplitStats",
    "apply_asr_noise",
    "apply_caller_manipulation",
    "apply_near_miss",
    "compose_call",
    "generate_dataset",
    "generate_entities",
    "inject_violations",
    "insert_judge_injection",
    "write_sources_db",
]
