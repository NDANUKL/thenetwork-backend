"""Server-owned wallet balance and ledger persistence."""

from hashlib import sha256

import frappe
from frappe.model.document import Document

from fieldpulse.wallet.accounting import Balance, money

WALLET = "DD Scout Wallet"
TRANSACTION = "DD Wallet Transaction"


class ProtectedRecord(Document):
    def validate(self):
        if not self.is_new() or not self.flags.wallet_insert:
            frappe.throw("Wallet records are maintained by the wallet service.", frappe.PermissionError)

    def on_trash(self):
        frappe.throw("Wallet records cannot be deleted.", frappe.PermissionError)


def _insert(doctype, **fields):
    document = frappe.get_doc(dict(doctype=doctype, **fields))
    document.flags.wallet_insert = True
    return document.insert(ignore_permissions=True)


def lock_wallet(scout):
    profile = frappe.db.get_value("Scout Profile", scout, "name", for_update=True)
    if not profile:
        frappe.throw("Ground Scout profile not found.")
    if not frappe.db.get_value(WALLET, scout, "name", for_update=True):
        _insert(WALLET, scout=scout, status="Active")
    return frappe.get_doc(WALLET, scout, for_update=True)


def post_locked(wallet, kind, amount, reference_type, reference_name, key):
    """Call after lock_wallet in the surrounding business transaction."""
    key = sha256(key.encode()).hexdigest()
    amount = money(amount)
    existing = frappe.db.get_value(
        TRANSACTION, key, ["wallet", "kind", "amount", "reference_type", "reference_name"],
        as_dict=True, for_update=True,
    )
    if existing:
        if (existing.wallet, existing.kind, money(existing.amount), existing.reference_type, existing.reference_name) != (
            wallet.name, kind, amount, reference_type, reference_name
        ):
            frappe.throw("This wallet operation reference is already in use.")
        return key

    before = Balance(*(money(wallet.get(field) or 0) for field in ("available", "reserved", "credited", "withdrawn")))
    after = before.post(kind, amount)
    now = frappe.utils.now_datetime()
    entry = _insert(
        TRANSACTION, operation_key=key, wallet=wallet.name, kind=kind,
        reference_type=reference_type, reference_name=reference_name, amount=amount,
        available_before=before.available, available_after=after.available,
        reserved_before=before.reserved, reserved_after=after.reserved,
        posted_at=now, initiated_by=frappe.session.user,
    )
    values = dict(available=after.available, reserved=after.reserved, credited=after.credited,
                  withdrawn=after.withdrawn, last_transaction_at=now)
    frappe.db.set_value(WALLET, wallet.name, values)
    wallet.update(values)
    return entry.name
