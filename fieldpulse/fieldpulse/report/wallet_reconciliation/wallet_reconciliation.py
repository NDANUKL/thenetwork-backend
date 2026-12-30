import frappe

from fieldpulse.finance_documents import require_finance
from fieldpulse.wallet.accounting import Balance, ZERO, money
from fieldpulse.wallet.ledger import TRANSACTION, WALLET
from fieldpulse.wallet.policy import simulation_enabled
from fieldpulse.wallet.withdrawals import OPEN, WITHDRAWAL


def execute(filters=None):
    require_finance()
    columns = [
        dict(fieldname="wallet", label="Scout Wallet", fieldtype="Link", options=WALLET, width=175),
        dict(fieldname="reference", label="Reference", fieldtype="Data", width=215),
        dict(fieldname="exception", label="Exception", fieldtype="Data", width=350),
    ]
    rows = []
    totals = dict(available=ZERO, reserved=ZERO, credited=ZERO, withdrawn=ZERO)
    wallets = frappe.get_all(WALLET, fields=["name", "available", "reserved", "credited", "withdrawn", "status"])
    by_wallet = {wallet.name: Balance() for wallet in wallets}
    by_reference = {}
    for entry in frappe.get_all(TRANSACTION, fields=[
        "name", "wallet", "kind", "amount", "available_before", "available_after", "reserved_before", "reserved_after",
        "reference_type", "reference_name",
    ], order_by="creation asc, name asc"):
        by_reference.setdefault((entry.reference_type, entry.reference_name), []).append(entry)
        try:
            before = by_wallet[entry.wallet]
            if (before.available, before.reserved) != (money(entry.available_before), money(entry.reserved_before)):
                rows.append(dict(wallet=entry.wallet, reference=entry.name, exception="Ledger opening balances are inconsistent"))
            end = before.post(entry.kind, entry.amount)
            by_wallet[entry.wallet] = end
            if (end.available, end.reserved) != (money(entry.available_after), money(entry.reserved_after)):
                rows.append(dict(wallet=entry.wallet, reference=entry.name, exception="Ledger movement does not reconcile"))
        except (KeyError, ValueError):
            rows.append(dict(wallet=entry.wallet, reference=entry.name, exception="Invalid ledger movement"))
    for wallet in wallets:
        amounts = {key: money(wallet.get(key) or 0) for key in totals}
        for key, value in amounts.items():
            totals[key] += value
        if by_wallet[wallet.name] != Balance(**amounts):
            rows.append(dict(wallet=wallet.name, reference=wallet.name, exception="Stored wallet balance differs from ledger"))
    totals_by_status = {}
    expected = {
        "Requested": ["Withdrawal Reservation"],
        "Processing": ["Withdrawal Reservation"],
        "Pending Confirmation": ["Withdrawal Reservation"],
        "Successful": ["Withdrawal Reservation", "Withdrawal"],
        "Failed": ["Withdrawal Reservation", "Reservation Release"],
        "Reversed": ["Withdrawal Reservation", "Withdrawal", "Reversal"],
    }
    for withdrawal in frappe.get_all(WITHDRAWAL, fields=["name", "wallet", "status", "amount"]):
        count, total = totals_by_status.get(withdrawal.status, (0, ZERO))
        totals_by_status[withdrawal.status] = count + 1, total + money(withdrawal.amount)
        postings = by_reference.get((WITHDRAWAL, withdrawal.name), [])
        if sorted(entry.kind for entry in postings) != sorted(expected.get(withdrawal.status, [])) or any(
            entry.wallet != withdrawal.wallet or money(entry.amount) != money(withdrawal.amount) for entry in postings
        ):
            rows.append(dict(wallet=withdrawal.wallet, reference=withdrawal.name, exception="Withdrawal postings are inconsistent"))
        if withdrawal.status in OPEN:
            rows.append(dict(wallet=withdrawal.wallet, reference=withdrawal.name, exception=withdrawal.status))
    for (type_, reference), entries in by_reference.items():
        if type_ == "Field Task" and sum(entry.kind == "Task Payment" for entry in entries) != 1:
            rows.append(dict(wallet=entries[0].wallet, reference=reference, exception="Duplicate assignment credit"))
    active_since = frappe.conf.get("dd_scout_wallet_activation_at")
    if active_since:
        reviewed = frappe.db.sql(
            "SELECT DISTINCT task.name, task.scout_profile FROM `tabField Task` task "
            "JOIN `tabFP Task Response` response ON response.task=task.name "
            "WHERE task.status='Approved' AND response.qa_status='Passed' AND response.reviewed_at >= %s",
            (active_since,), as_dict=True,
        )
        for task in reviewed:
            if ("Field Task", task.name) not in by_reference:
                rows.append(dict(wallet=task.scout_profile, reference=task.name, exception="Approved assignment has no wallet credit"))
    summary = [
        dict(label=label, value=value, datatype="Currency", currency="KES")
        for label, value in (
            ("Available", totals["available"]), ("Reserved", totals["reserved"]),
            ("Outstanding obligations", totals["available"] + totals["reserved"]),
            ("Task payments credited", totals["credited"]), ("Successful withdrawals", totals["withdrawn"]),
        )
    ]
    for state in ("Requested", "Processing", "Pending Confirmation", "Failed"):
        count, value = totals_by_status.get(state, (0, ZERO))
        summary.extend([
            dict(label=state + " withdrawals", value=count, datatype="Int"),
            dict(label=state + " value", value=value, datatype="Currency", currency="KES"),
        ])
    for status in ("Active", "Suspended"):
        summary.append(dict(label=status + " wallets", value=sum(w.status == status for w in wallets), datatype="Int"))
    message = "Simulation provider" if simulation_enabled() else "Payment provider not connected"
    return columns, rows, message, None, summary
