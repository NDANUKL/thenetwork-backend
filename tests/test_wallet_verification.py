"""Test wallet OTP scope, expiry, one-time use and the staging delivery boundary."""

from datetime import datetime, timedelta
import importlib.util
from pathlib import Path
import sys
from types import SimpleNamespace
import unittest

from fieldpulse.wallet.policy import simulation_enabled
from unittest.mock import Mock, patch


class WalletVerificationTest(unittest.TestCase):
    def setUp(self):
        self.now = datetime(2026, 12, 30, 12)
        self.storage = {}
        self.allowed = True
        self.mail = Mock()
        self.session = SimpleNamespace(user="scout@example.test", sid="staging-session")
        frappe = SimpleNamespace(
            session=self.session, sendmail=self.mail, throw=self.throw,
            conf={"dd_scout_wallet_test_contact_inboxes": {"scout@example.test": "inbox@example.test"}},
            utils=SimpleNamespace(now_datetime=lambda: self.now, get_datetime=datetime.fromisoformat,
                                  validate_email_address=lambda value: "@" in value),
        )
        password = SimpleNamespace(
            get_encryption_key=lambda: "configured-test-secret",
            get_decrypted_password=lambda doctype, name, field, **kwargs: self.storage.get((name, field)),
            set_encrypted_password=lambda doctype, name, value, field: self.storage.update({(name, field): value}),
        )
        modules = {
            "frappe": frappe, "frappe.utils.password": password,
            "fieldpulse.wallet.ledger": SimpleNamespace(WALLET="DD Scout Wallet"),
            "fieldpulse.wallet.policy": SimpleNamespace(simulation_enabled=lambda: self.allowed),
        }
        path = Path(__file__).parents[1] / "fieldpulse" / "wallet" / "verification.py"
        spec = importlib.util.spec_from_file_location("wallet_verification_test_target", path)
        self.verifier = importlib.util.module_from_spec(spec)
        with patch.dict(sys.modules, modules):
            spec.loader.exec_module(self.verifier)
        self.wallet = SimpleNamespace(name="scout")

    @staticmethod
    def throw(message):
        raise ValueError(message)

    def issue(self, purpose="alternative", binding="amount-and-number"):
        with patch.object(self.verifier.secrets, "randbelow", return_value=735216):
            self.verifier.issue(self.wallet, purpose, binding)

    def test_scope_session_and_single_use(self):
        self.issue()
        self.assertEqual(self.mail.call_args.kwargs["recipients"], ["inbox@example.test"])
        self.assertFalse("735216" in next(iter(self.storage.values())))
        verify = self.verifier.verify
        self.assertTrue(verify(self.wallet, "alternative", "changed-amount", "735216"))
        self.assertTrue(verify(self.wallet, "pin_setup", "amount-and-number", "735216"))
        self.session.sid = "another-session"
        self.assertTrue(verify(self.wallet, "alternative", "amount-and-number", "735216"))
        self.session.sid = "staging-session"
        self.assertIsNone(verify(self.wallet, "alternative", "amount-and-number", "735216"))
        self.assertTrue(verify(self.wallet, "alternative", "amount-and-number", "735216"))

    def test_rate_limit_and_expiry(self):
        self.issue()
        with self.assertRaisesRegex(ValueError, "Wait one minute"):
            self.issue()
        self.now += timedelta(minutes=5)
        self.assertIn("expired", self.verifier.verify(self.wallet, "alternative", "amount-and-number", "735216"))
        self.issue()
        for _ in range(5):
            self.assertTrue(self.verifier.verify(self.wallet, "alternative", "amount-and-number", "317916"))
        self.assertTrue(self.verifier.verify(self.wallet, "alternative", "amount-and-number", "735216"))

    def test_no_mock_outside_simulation(self):
        self.allowed = False
        with self.assertRaisesRegex(ValueError, "unavailable"):
            self.issue()
        self.mail.assert_not_called()


class WalletSimulationGuardTest(unittest.TestCase):
    def test_production_and_unlabelled_sites_reject_mock_processing(self):
        flags = {"dd_scout_wallet_enabled": 1, "dd_scout_wallet_mock": 1}
        site = SimpleNamespace(local=SimpleNamespace(site="thenetwork.frappe.cloud"), conf={
            **flags, "dd_scout_wallet_environment": "staging",
        })
        with patch.dict(sys.modules, {"frappe": site}):
            self.assertFalse(simulation_enabled())
            site.local.site = "wallet-preview.test"
            site.conf = flags
            self.assertFalse(simulation_enabled())
            site.conf = {**flags, "dd_scout_wallet_environment": "production"}
            self.assertFalse(simulation_enabled())
            site.conf = {**flags, "dd_scout_wallet_environment": "staging"}
            self.assertTrue(simulation_enabled())
