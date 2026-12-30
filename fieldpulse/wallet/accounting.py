"""Fixed-precision balance transitions shared by the wallet ledger and reconciliation."""

from dataclasses import dataclass
from decimal import Decimal, InvalidOperation

CENT = Decimal("0.01")
ZERO = Decimal("0.00")
MAX_AMOUNT = Decimal("999999999999.99")


def money(value):
    try:
        result = Decimal(str(value))
        if not result.is_finite() or abs(result) > MAX_AMOUNT or result != result.quantize(CENT):
            raise ValueError("Enter a valid KES amount with up to two decimal places.")
        return result.quantize(CENT)
    except (InvalidOperation, ValueError):
        raise ValueError("Enter a valid KES amount with up to two decimal places.") from None


@dataclass(frozen=True)
class Balance:
    available: Decimal = ZERO
    reserved: Decimal = ZERO
    credited: Decimal = ZERO
    withdrawn: Decimal = ZERO

    def post(self, operation, amount):
        amount = money(amount)
        if not amount or (amount < ZERO and operation != "Adjustment"):
            raise ValueError("Enter a nonzero correction or a positive transaction amount.")
        changes = {
            "Adjustment": (amount, ZERO, ZERO, ZERO),
            "Task Payment": (amount, ZERO, amount, ZERO),
            "Withdrawal Reservation": (-amount, amount, ZERO, ZERO),
            "Withdrawal": (ZERO, -amount, ZERO, amount),
            "Reservation Release": (amount, -amount, ZERO, ZERO),
            "Reversal": (amount, ZERO, ZERO, -amount),
        }
        available, reserved, credited, withdrawn = changes[operation]
        updated = Balance(
            money(self.available + available),
            money(self.reserved + reserved),
            money(self.credited + credited),
            money(self.withdrawn + withdrawn),
        )
        if min(updated.available, updated.reserved, updated.credited, updated.withdrawn) < ZERO:
            raise ValueError("The wallet has insufficient funds for this movement.")
        return updated


def withdrawal_movement(status, outcome):
    """Return the only allowed financial movement for a provider outcome."""
    if status == "Successful" and outcome == "Reversed":
        return "Reversal"
    if status == "Requested" and outcome == "Failed":
        return "Reservation Release"
    if status in ("Processing", "Pending Confirmation"):
        return {"Successful": "Withdrawal", "Failed": "Reservation Release"}.get(outcome)
    return None
