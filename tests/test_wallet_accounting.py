from types import SimpleNamespace
import unittest

from fieldpulse.wallet.accounting import Balance, money, withdrawal_movement
from fieldpulse.wallet.providers import MockProvider


class WalletAccountingTest(unittest.TestCase):
    def test_specification_balance_sequence(self):
        wallet = Balance()
        sequence = [
            ("Task Payment", "3000", ("3000", "0", "0")),
            ("Task Payment", "2500", ("5500", "0", "0")),
            ("Withdrawal Reservation", "2000", ("3500", "2000", "0")),
            ("Withdrawal", "2000", ("3500", "0", "2000")),
            ("Withdrawal Reservation", "1500", ("2000", "1500", "2000")),
            ("Reservation Release", "1500", ("3500", "0", "2000")),
            ("Withdrawal Reservation", "3500", ("0", "3500", "2000")),
            ("Withdrawal", "3500", ("0", "0", "5500")),
            ("Reversal", "3500", ("3500", "0", "2000")),
        ]
        for kind, amount, expected in sequence:
            with self.subTest(kind=kind, amount=amount):
                wallet = wallet.post(kind, amount)
                self.assertEqual((wallet.available, wallet.reserved, wallet.withdrawn), tuple(map(money, expected)))
                self.assertEqual(wallet.available + wallet.reserved + wallet.withdrawn, wallet.credited)

    def test_invalid_and_unreserved_movements(self):
        for value in ("NaN", "Infinity", "0.001", "1000000000000", None):
            with self.subTest(value=value), self.assertRaises(ValueError):
                money(value)
        for operation in ("Withdrawal Reservation", "Reservation Release", "Withdrawal", "Reversal"):
            with self.subTest(operation=operation), self.assertRaises(ValueError):
                Balance().post(operation, "0.01")
        with self.assertRaises(ValueError):
            Balance().post("Task Payment", "0")

    def test_duplicate_and_out_of_order_outcomes(self):
        for current, outcome in (
            ("Requested", "Successful"), ("Processing", "Reversed"), ("Processing", "Pending Confirmation"),
            ("Failed", "Failed"), ("Failed", "Successful"), ("Successful", "Successful"), ("Successful", "Failed"),
            ("Reversed", "Reversed"), ("Reversed", "Successful"),
        ):
            with self.subTest(current=current, outcome=outcome):
                self.assertIsNone(withdrawal_movement(current, outcome))
        self.assertEqual(withdrawal_movement("Processing", "Failed"), "Reservation Release")
        self.assertEqual(withdrawal_movement("Pending Confirmation", "Successful"), "Withdrawal")
        self.assertEqual(withdrawal_movement("Successful", "Reversed"), "Reversal")

    def test_correction_preserves_cumulative_totals_and_cannot_overdraw(self):
        balance = Balance().post("Task Payment", "100.00")
        corrected = balance.post("Adjustment", "-5.00").post("Adjustment", "1.01")
        self.assertEqual(corrected.available, money("96.01"))
        self.assertEqual(corrected.credited, money("100.00"))
        with self.assertRaises(ValueError):
            corrected.post("Adjustment", "-96.02")

    def test_mock_results(self):
        adapter = MockProvider()
        for scenario in ("failed", "funds", "recipient"):
            self.assertEqual(adapter.initiate_transfer(SimpleNamespace(scenario=scenario)).status, "Failed")
        with self.assertRaises(TimeoutError):
            adapter.initiate_transfer(SimpleNamespace(scenario="timeout"))
        delayed = SimpleNamespace(scenario="delayed", status="Pending Confirmation")
        with self.assertRaises(TimeoutError):
            adapter.initiate_transfer(delayed)
        self.assertEqual(adapter.get_transfer_status(delayed).status, "Successful")
        reversal = SimpleNamespace(scenario="reversal", status="Successful")
        self.assertEqual(adapter.initiate_transfer(reversal).status, "Successful")
        self.assertEqual(adapter.get_transfer_status(reversal).status, "Reversed")


if __name__ == "__main__":
    unittest.main()
