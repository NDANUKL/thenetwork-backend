"""Finance reports with separate snapshot and dated movement filters."""

from datetime import datetime, time, timedelta
from zoneinfo import ZoneInfo

import frappe
from frappe.utils import get_system_timezone, getdate

from fieldpulse.finance_documents import require_finance
from fieldpulse.wallet.ledger import TRANSACTION, WALLET
from fieldpulse.wallet.withdrawals import WITHDRAWAL


def _columns(fields):
    return [
        dict(fieldname=key, label=label, fieldtype=kind, width=160,
             **({"options": options[0]} if options else {}))
        for key, label, kind, *options in fields
    ]


def nairobi_boundary(day):
    local_midnight = datetime.combine(day, time.min, tzinfo=ZoneInfo("Africa/Nairobi"))
    return local_midnight.astimezone(ZoneInfo(get_system_timezone())).replace(tzinfo=None)


def _filters(filters, date_field=None, scout_field="wallet"):
    values = filters or {}
    conditions = []
    if values.get("scout"):
        conditions.append([scout_field, "=", values["scout"]])
    if date_field and values.get("from_date"):
        conditions.append([date_field, ">=", nairobi_boundary(getdate(values["from_date"]))])
    if date_field and values.get("to_date"):
        conditions.append([date_field, "<", nairobi_boundary(getdate(values["to_date"]) + timedelta(days=1))])
    return conditions


def wallet_report(filters=None):
    require_finance()
    columns = _columns([
        ("scout", "Scout ID", "Link", "Scout Profile"), ("scout_name", "Scout", "Data"),
        ("available", "Available (KES)", "Currency"), ("reserved", "Reserved (KES)", "Currency"),
        ("credited", "Credited (KES)", "Currency"), ("withdrawn", "Withdrawn (KES)", "Currency"),
        ("status", "Status", "Data"), ("last_transaction_at", "Last Activity", "Datetime"),
    ])
    rows = frappe.get_all(WALLET, fields=[column["fieldname"] for column in columns if column["fieldname"] != "scout_name"],
                          filters=_filters(filters, scout_field="scout"), order_by="last_transaction_at desc")
    if rows:
        names = frappe.get_all("Scout Profile", filters={"name": ["in", [row.scout for row in rows]]}, fields=["name", "scout_name"])
        lookup = {row.name: row.scout_name for row in names}
        for row in rows:
            row.scout_name = lookup.get(row.scout)
    return columns, rows


def transaction_report(filters=None):
    require_finance()
    columns = _columns([
        ("name", "Transaction ID", "Link", TRANSACTION), ("wallet", "Scout Wallet", "Link", WALLET),
        ("reference_name", "Reference", "Dynamic Link", "reference_type"), ("reference_type", "Reference Type", "Link", "DocType"),
        ("kind", "Type", "Data"), ("amount", "Amount (KES)", "Currency"),
        ("available_before", "Available Before (KES)", "Currency"), ("available_after", "Available After (KES)", "Currency"),
        ("posted_at", "Posted At", "Datetime"), ("initiated_by", "Initiated By", "Link", "User"),
    ])
    return columns, frappe.get_all(
        TRANSACTION, fields=[column["fieldname"] for column in columns],
        filters=_filters(filters, "posted_at"), order_by="posted_at desc",
    )


def withdrawal_report(filters=None):
    require_finance()
    columns = _columns([
        ("name", "Withdrawal ID", "Link", WITHDRAWAL), ("wallet", "Scout Wallet", "Link", WALLET),
        ("last_four", "Recipient Ending", "Data"), ("amount", "Amount (KES)", "Currency"),
        ("status", "Status", "Data"), ("provider_reference", "Provider Reference", "Data"),
        ("requested_at", "Requested At", "Datetime"), ("completed_at", "Completed At", "Datetime"),
        ("failure_reason", "Failure Reason", "Data"), ("is_test_transaction", "Simulation", "Check"),
    ])
    return columns, frappe.get_all(
        WITHDRAWAL, fields=[column["fieldname"] for column in columns],
        filters=_filters(filters, "requested_at"), order_by="requested_at desc",
    )
