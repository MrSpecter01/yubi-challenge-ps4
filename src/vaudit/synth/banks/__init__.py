"""Phrase banks A (dev/stream) and B (held-out paraphrases)."""

from __future__ import annotations

from typing import Literal

from vaudit.synth.banks.bank_a import BANK_A
from vaudit.synth.banks.bank_b import BANK_B

BankName = Literal["bank_A", "bank_B"]


def get_bank(bank: BankName) -> dict[str, dict[str, list[str]]]:
    """Return the requested phrase bank dictionary."""
    if bank == "bank_A":
        return BANK_A
    if bank == "bank_B":
        return BANK_B
    raise ValueError(f"Unknown phrase bank: {bank!r}")
