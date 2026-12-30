"""Mock provider adapter. A future provider supplies these normalised results."""

from dataclasses import dataclass
from decimal import Decimal
from typing import Protocol
import re


@dataclass(frozen=True)
class TransferResult:
    status: str
    reason: str = ""


class PaymentProvider(Protocol):
    def initiate_transfer(self, withdrawal) -> TransferResult: ...
    def get_transfer_status(self, withdrawal) -> TransferResult: ...
    def validate_recipient(self, phone: str) -> bool: ...
    def get_available_balance(self) -> Decimal | None: ...
    def verify_callback(self, request) -> bool: ...


class MockProvider:
    def validate_recipient(self, phone):
        return bool(re.fullmatch(r"\+254[17][0-9]{8}", phone))

    def get_available_balance(self):
        return None

    def verify_callback(self, request):
        return False

    def initiate_transfer(self, withdrawal):
        scenario = withdrawal.scenario
        if scenario in ("timeout", "delayed"):
            raise TimeoutError
        if scenario == "pending":
            return TransferResult("Pending Confirmation")
        reasons = {
            "failed": "The simulated transfer was declined.",
            "funds": "The simulation provider has insufficient funds.",
            "recipient": "The simulation provider rejected the recipient.",
        }
        if scenario in reasons:
            return TransferResult("Failed", reasons[scenario])
        return TransferResult("Successful")

    def get_transfer_status(self, withdrawal):
        if withdrawal.scenario == "delayed":
            return TransferResult("Successful")
        if withdrawal.scenario == "reversal" and withdrawal.status == "Successful":
            return TransferResult("Reversed")
        return TransferResult("Pending Confirmation")


def provider() -> PaymentProvider:
    from fieldpulse.wallet.policy import simulation_enabled

    if not simulation_enabled():
        raise RuntimeError("No withdrawal provider is enabled.")
    return MockProvider()
