"""Simulated payment provider for the academic MVP (SRS 3.2, 4.6).

No real money moves. The client picks the outcome, like a sandbox test card, so the demo can
show both a successful and a declined payment. Swapping in a provider sandbox means replacing
these two functions; the rest of the code only stores what they return."""

import secrets
from dataclasses import dataclass
from enum import StrEnum

PROVIDER = "biletflow_simulation"


class SimulatedOutcome(StrEnum):
    APPROVE = "approve"
    DECLINE = "decline"


@dataclass(frozen=True)
class ChargeResult:
    succeeded: bool
    reference: str
    failure_reason: str | None = None


def _reference(prefix: str) -> str:
    return f"{prefix}-{secrets.token_hex(6).upper()}"


def charge(amount: int, outcome: SimulatedOutcome) -> ChargeResult:
    """Charge `amount` tenge. Declines when asked to, otherwise succeeds."""
    if amount <= 0:
        raise ValueError("Only positive amounts can be charged")
    if outcome == SimulatedOutcome.DECLINE:
        return ChargeResult(False, _reference("SIM"), "Card declined (simulated)")
    return ChargeResult(True, _reference("SIM"))


def refund(amount: int) -> str:
    """Return `amount` tenge to the payer and give the refund reference."""
    if amount <= 0:
        raise ValueError("Only positive amounts can be refunded")
    return _reference("SIM-R")
