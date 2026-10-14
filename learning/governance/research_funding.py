"""Pure, versioned funding cashflows for linear USDT perpetual research.

No rates, prices or exposure are looked up here. The caller must supply observed
settlements and fill history. A result is eligible for posting at received_ms,
never retroactively at settlement_ms. This module does not certify provenance,
infer coverage from absent events, or mutate the portfolio ledger.
"""
from __future__ import annotations

from dataclasses import dataclass, fields
from decimal import Context, Decimal, Inexact, InvalidOperation, localcontext
from typing import Any, Iterable, Mapping
try:
    from typing import Self
except ImportError:
    from typing_extensions import Self

VERSION = "research-funding-v1"
LINEAR_USDT = "linear_usdt_perpetual"
# Explicit arithmetic independent of the calling thread's Decimal context.
_CONTEXT = Context(prec=256)
_CONTEXT.traps[Inexact] = True


def _decimal(value: Any, name: str, *, positive: bool = False) -> Decimal:
    if isinstance(value, bool) or not isinstance(value, (Decimal, str, int, float)):
        raise ValueError(f"{name} must be a finite decimal")
    try:
        number = Decimal(str(value))
    except InvalidOperation as exc:
        raise ValueError(f"{name} must be a finite decimal") from exc
    if not number.is_finite():
        raise ValueError(f"{name} must be a finite decimal")
    # Bound input precision and exponent; products of four inputs remain exact.
    if len(number.as_tuple().digits) > 48 or abs(number.as_tuple().exponent) > 48:
        raise ValueError(f"{name} exceeds v1 decimal precision")
    if positive and number <= 0:
        raise ValueError(f"{name} must be positive")
    return number


def _timestamp(value: Any, name: str) -> int:
    if type(value) is not int or not 0 <= value <= 2**63 - 1:
        raise ValueError(f"{name} must be a nonnegative int64 timestamp")
    return value


def _identity(value: Any, name: str) -> None:
    if not isinstance(value, str) or not value or value != value.strip():
        raise ValueError(f"{name} must be a nonempty, unpadded string")


class _Record:
    def to_dict(self) -> dict[str, Any]:
        """Lossless JSON-safe fields; decimals use strings, never binary floats."""
        result = {}
        for field in fields(self):
            value = getattr(self, field.name)
            if isinstance(value, Decimal):
                value = str(value)
            elif isinstance(value, _Record):
                value = value.to_dict()
            elif isinstance(value, tuple):
                value = [item.to_dict() for item in value]
            result[field.name] = value
        return result

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> Self:
        if not isinstance(data, Mapping) or data.get("version") != VERSION:
            raise ValueError("Missing or unsupported funding record version")
        try:
            return cls(**dict(data))
        except TypeError as exc:
            raise ValueError("Invalid funding record fields") from exc


@dataclass(frozen=True)
class FundingSettlement(_Record):
    venue: str
    contract: str
    rate: Decimal
    settlement_mark_usdt: Decimal
    contract_size_base: Decimal
    settlement_ms: int
    received_ms: int
    source: str
    contract_kind: str = LINEAR_USDT
    version: str = VERSION

    def __post_init__(self) -> None:
        for name in ("venue", "contract", "source"):
            _identity(getattr(self, name), name)
        if self.version != VERSION or self.contract_kind != LINEAR_USDT:
            raise ValueError("Only funding v1 linear USDT perpetuals are supported")
        for name in ("rate", "settlement_mark_usdt", "contract_size_base"):
            object.__setattr__(self, name, _decimal(getattr(self, name), name, positive=name != "rate"))
        _timestamp(self.settlement_ms, "settlement_ms")
        _timestamp(self.received_ms, "received_ms")
        if self.received_ms < self.settlement_ms:
            raise ValueError("Funding cannot be received before its settlement")

    @property
    def economic_identity(self) -> tuple[Any, ...]:
        """Receipt/source differences do not change a settlement's economics."""
        return (self.version, self.venue, self.contract, self.contract_kind,
                self.settlement_ms, self.rate, self.settlement_mark_usdt, self.contract_size_base)


@dataclass(frozen=True)
class ExposureReduction(_Record):
    event_ms: int
    contracts: Decimal
    version: str = VERSION

    def __post_init__(self) -> None:
        if self.version != VERSION:
            raise ValueError("Unsupported funding record version")
        _timestamp(self.event_ms, "event_ms")
        object.__setattr__(self, "contracts", _decimal(self.contracts, "contracts", positive=True))


@dataclass(frozen=True)
class FundingExposure(_Record):
    account_id: str
    position_id: str
    venue: str
    contract: str
    side: str
    entry_ms: int
    contracts: Decimal
    reductions: tuple[ExposureReduction, ...] = ()
    exit_ms: int | None = None
    contract_kind: str = LINEAR_USDT
    version: str = VERSION

    def __post_init__(self) -> None:
        for name in ("account_id", "position_id", "venue", "contract"):
            _identity(getattr(self, name), name)
        if self.version != VERSION or self.contract_kind != LINEAR_USDT:
            raise ValueError("Only funding v1 linear USDT perpetuals are supported")
        if self.side not in ("LONG", "SHORT"):
            raise ValueError("side must be LONG or SHORT")
        _timestamp(self.entry_ms, "entry_ms")
        if self.exit_ms is not None:
            _timestamp(self.exit_ms, "exit_ms")
            if self.exit_ms < self.entry_ms:
                raise ValueError("Exit precedes entry")
        object.__setattr__(self, "contracts", _decimal(self.contracts, "contracts", positive=True))
        if not isinstance(self.reductions, (tuple, list)):
            raise ValueError("reductions must be an ordered sequence")
        reductions = tuple(ExposureReduction.from_dict(item) if isinstance(item, Mapping) else item
                           for item in self.reductions)
        object.__setattr__(self, "reductions", reductions)
        previous = self.entry_ms
        with localcontext(_CONTEXT):
            remaining = self.contracts
            for item in reductions:
                if not isinstance(item, ExposureReduction):
                    raise ValueError("Invalid exposure reduction")
                if item.event_ms < previous or (self.exit_ms is not None and item.event_ms > self.exit_ms):
                    raise ValueError("Reduction history is out of order or outside exposure")
                previous = item.event_ms
                remaining -= item.contracts
                if remaining < 0:
                    raise ValueError("Reductions exceed initial contracts")

    def remaining_at(self, settlement_ms: int) -> Decimal:
        """Entry is exclusive, exit inclusive, reductions are strictly earlier."""
        _timestamp(settlement_ms, "settlement_ms")
        if settlement_ms <= self.entry_ms or (self.exit_ms is not None and settlement_ms > self.exit_ms):
            return Decimal(0)
        with localcontext(_CONTEXT):
            return self.contracts - sum((item.contracts for item in self.reductions
                                        if item.event_ms < settlement_ms), Decimal(0))


@dataclass(frozen=True)
class FundingCashflow(_Record):
    account_id: str
    position_id: str
    side: str
    remaining_contracts: Decimal
    settlement: FundingSettlement
    cash_delta_usdt: Decimal
    version: str = VERSION

    def __post_init__(self) -> None:
        for name in ("account_id", "position_id"):
            _identity(getattr(self, name), name)
        if self.version != VERSION or self.side not in ("LONG", "SHORT"):
            raise ValueError("Invalid cashflow version or side")
        if isinstance(self.settlement, Mapping):
            object.__setattr__(self, "settlement", FundingSettlement.from_dict(self.settlement))
        if not isinstance(self.settlement, FundingSettlement):
            raise ValueError("Invalid cashflow settlement")
        quantity = _decimal(self.remaining_contracts, "remaining_contracts", positive=True)
        object.__setattr__(self, "remaining_contracts", quantity)
        # The output can have more digits than an individual bounded input.
        if isinstance(self.cash_delta_usdt, bool) or not isinstance(self.cash_delta_usdt, (Decimal, str, int, float)):
            raise ValueError("Invalid cash_delta_usdt")
        try:
            delta = Decimal(str(self.cash_delta_usdt))
        except InvalidOperation as exc:
            raise ValueError("Invalid cash_delta_usdt") from exc
        if not delta.is_finite() or delta != _cash_delta(self.side, quantity, self.settlement):
            raise ValueError("Cashflow does not match settlement economics")
        object.__setattr__(self, "cash_delta_usdt", delta)

    @property
    def idempotency_key(self) -> tuple[str, str, str, str, int]:
        return (self.account_id, self.position_id, self.settlement.venue,
                self.settlement.contract, self.settlement.settlement_ms)

    @property
    def posting_ms(self) -> int:
        """Earliest legal posting time, not a claim that a ledger was updated."""
        return self.settlement.received_ms


def _cash_delta(side: str, quantity: Decimal, settlement: FundingSettlement) -> Decimal:
    with localcontext(_CONTEXT):
        sign = Decimal(-1 if side == "LONG" else 1)
        return sign * quantity * settlement.contract_size_base * settlement.settlement_mark_usdt * settlement.rate


def calculate_cashflow(exposure: FundingExposure, settlement: FundingSettlement) -> FundingCashflow | None:
    """Calculate one observed event; None means no exposure, not known-zero rate."""
    if not isinstance(exposure, FundingExposure) or not isinstance(settlement, FundingSettlement):
        raise ValueError("Expected validated funding exposure and settlement")
    if (exposure.venue, exposure.contract, exposure.contract_kind) != (
            settlement.venue, settlement.contract, settlement.contract_kind):
        raise ValueError("Settlement and exposure contract identities differ")
    quantity = exposure.remaining_at(settlement.settlement_ms)
    if not quantity:
        return None
    return FundingCashflow(exposure.account_id, exposure.position_id, exposure.side, quantity,
                           settlement, _cash_delta(exposure.side, quantity, settlement))


def calculate_cashflows(exposure: FundingExposure, settlements: Iterable[FundingSettlement]) -> tuple[FundingCashflow, ...]:
    """Consume arrival order without sorting; keep first receipt of duplicates.

    This is batch idempotency only. The persistent ledger must enforce the same
    key and compare economics in its transaction, including across restarts.
    Conflicts are rejected even for settlements outside this position's life.
    """
    seen: dict[tuple[str, str, int], FundingSettlement] = {}
    result = []
    previous_received = -1
    for settlement in settlements:
        if not isinstance(settlement, FundingSettlement):
            raise ValueError("Expected validated funding settlement")
        if settlement.received_ms < previous_received:
            raise ValueError("Settlement arrivals are out of order")
        previous_received = settlement.received_ms
        key = (settlement.venue, settlement.contract, settlement.settlement_ms)
        previous = seen.get(key)
        if previous is not None:
            if previous.economic_identity != settlement.economic_identity:
                raise ValueError("Conflicting funding settlement")
            continue
        cashflow = calculate_cashflow(exposure, settlement)
        seen[key] = settlement
        if cashflow is not None:
            result.append(cashflow)
    return tuple(result)
