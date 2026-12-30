"""Finance controls for the scout wallet."""

import frappe

from fieldpulse.finance_documents import audit, require_finance
from fieldpulse.wallet.ledger import WALLET, lock_wallet


@frappe.whitelist(methods=["POST"])
def set_withdrawal_suspension(wallet, suspended, reason):
    require_finance()
    if not isinstance(suspended, bool) or not isinstance(reason, str) or not 3 <= len(reason.strip()) <= 500:
        frappe.throw("Select a wallet action and record a reason of 3 to 500 characters.")
    document = lock_wallet(wallet)
    if document.status == "Closed":
        frappe.throw("This wallet is closed.")
    status = "Suspended" if suspended else "Active"
    if document.status != status:
        frappe.db.set_value(WALLET, document.name, "status", status)
        action = "suspended" if suspended else "reactivated"
        audit(document, "Wallet " + action, {"reason": reason.strip()})
        from fieldpulse.wallet.policy import settings
        if settings().notifications_enabled:
            frappe.enqueue("fieldpulse.wallet.admin.notify_suspension", wallet=wallet,
                           action=action, enqueue_after_commit=True)
    return {"status": status}


ADJUSTMENT = "DD Wallet Adjustment"


@frappe.whitelist(methods=["POST"])
def request_adjustment(transaction, amount, reason):
    from fieldpulse.wallet.accounting import money
    from fieldpulse.wallet.ledger import TRANSACTION, _insert

    require_finance()
    row = frappe.get_doc(TRANSACTION, transaction)
    wallet = lock_wallet(row.wallet)
    try:
        amount = money(amount)
    except ValueError as error:
        frappe.throw(str(error))
    if not amount or not isinstance(reason, str) or not 5 <= len(reason.strip()) <= 500:
        frappe.throw("Enter a nonzero correction amount and a reason of 5 to 500 characters.")
    if wallet.status == "Closed" or (amount < 0 and -amount > money(wallet.available or 0)):
        frappe.throw("This correction cannot be applied to the current available balance.")
    if frappe.db.get_value(ADJUSTMENT, dict(transaction=transaction, status="Pending"), "name", for_update=True):
        frappe.throw("A correction for this transaction is already awaiting approval.")
    doc = _insert(ADJUSTMENT, wallet=wallet.name, transaction=transaction, amount=amount,
                  reason=reason.strip(), status="Pending")
    return {"adjustment": doc.name}


@frappe.whitelist(methods=["POST"])
def review_adjustment(adjustment, decision, reason):
    from fieldpulse.wallet.ledger import post_locked

    require_finance()
    if decision not in ("Approved", "Rejected") or not isinstance(reason, str) or not 5 <= len(reason.strip()) <= 500:
        frappe.throw("Choose a decision and enter a reason of 5 to 500 characters.")
    wallet = lock_wallet(frappe.db.get_value(ADJUSTMENT, adjustment, "wallet"))
    doc = frappe.get_doc(ADJUSTMENT, adjustment, for_update=True)
    if doc.owner == frappe.session.user:
        frappe.throw("A different Finance user must review this correction.", frappe.PermissionError)
    if doc.status != "Pending":
        frappe.throw("This correction has already been reviewed.")
    if decision == "Approved":
        if wallet.status == "Closed":
            frappe.throw("This wallet is closed.")
        try:
            post_locked(wallet, "Adjustment", doc.amount, ADJUSTMENT, doc.name, f"adjustment:{doc.name}")
        except ValueError as error:
            frappe.throw(str(error))
    frappe.db.set_value(ADJUSTMENT, doc.name, dict(status=decision, reviewed_by=frappe.session.user,
        reviewed_at=frappe.utils.now_datetime(), review_reason=reason.strip()))
    audit(doc, "Wallet adjustment " + decision.lower(), {"reason": reason.strip()})
    return {"status": decision}


def notify_suspension(wallet, action):
    from fieldpulse.finance_documents import notify

    document = frappe.get_doc(WALLET, wallet)
    notify(wallet, "Wallet withdrawals " + action, "Wallet withdrawals were " + action + ".", document)
