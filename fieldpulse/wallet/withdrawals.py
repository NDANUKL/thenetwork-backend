"""Reserve once, dispatch once, and apply definitive provider outcomes under lock."""

from datetime import timedelta
from zoneinfo import ZoneInfo

import frappe

from fieldpulse.wallet.accounting import MAX_AMOUNT, money, withdrawal_movement
from fieldpulse.wallet.ledger import _insert, lock_wallet, post_locked
from fieldpulse.wallet.policy import settings, simulation_enabled
from fieldpulse.wallet.providers import TransferResult, provider

WITHDRAWAL = "DD Wallet Withdrawal"
OPEN = ("Requested", "Processing", "Pending Confirmation")
SCENARIOS = ("success", "failed", "delayed", "pending", "funds", "recipient", "timeout", "duplicate", "reversal")


def preview(wallet, amount, phone, alternative=False):
    if not simulation_enabled() or not settings().withdrawals_enabled:
        frappe.throw("Withdrawals are currently unavailable.")
    if wallet.status != "Active":
        frappe.throw("Withdrawals are suspended for this wallet.")
    if not phone or not provider().validate_recipient(phone):
        frappe.throw("Add a valid Kenyan mobile number to your scout profile.")
    rules = settings()
    if alternative and not rules.allow_alternative:
        frappe.throw("Alternative withdrawal numbers are currently disabled.")
    try:
        amount = money(amount)
        minimum = money(rules.minimum)
        maximum = money(rules.maximum or MAX_AMOUNT)
    except ValueError as error:
        frappe.throw(str(error))
    available = money(wallet.available or 0)
    if amount <= 0 or amount > available or amount > maximum:
        frappe.throw("Enter a positive amount within your available balance and withdrawal limit.")
    if not rules.allow_partial and amount != available:
        frappe.throw("Only full balance withdrawals are currently available.")
    if amount < minimum and not (rules.allow_full_below_minimum and amount == available):
        frappe.throw(f"The minimum withdrawal is KES {minimum:,.2f}, unless you withdraw your full balance.")
    from frappe.utils import get_system_timezone
    system_zone = ZoneInfo(get_system_timezone())
    kenya = ZoneInfo("Africa/Nairobi")
    now = frappe.utils.now_datetime().replace(tzinfo=system_zone).astimezone(kenya)
    midnight = now.replace(hour=0, minute=0, second=0, microsecond=0)
    start = midnight.astimezone(system_zone).replace(tzinfo=None)
    end = (midnight + timedelta(days=1)).astimezone(system_zone).replace(tzinfo=None)
    count = frappe.db.sql(
        "SELECT name FROM `tabDD Wallet Withdrawal` WHERE wallet=%s AND requested_at >= %s "
        "AND requested_at < %s AND status IN ('Requested','Processing','Pending Confirmation','Successful') FOR UPDATE",
        (wallet.name, start, end),
    )
    if len(count) >= int(rules.daily_limit):
        frappe.throw("You have reached today's withdrawal limit.")
    return dict(amount=str(amount), fee="0.00", net_amount=str(amount),
                remaining=str(available - amount), recipient_ending=phone[-4:], simulation=True)


def reserve(wallet, amount, phone, key, recipient_token, alternative):
    scenario = frappe.conf.get("dd_scout_wallet_mock_scenario", "success")
    if scenario not in SCENARIOS:
        frappe.throw("The simulation provider configuration is invalid.")
    _insert(WITHDRAWAL, request_key=key, wallet=wallet.name, amount=amount, last_four=phone[-4:], recipient_type="Alternative Number" if alternative else "Saved Number",
            status="Requested", provider_reference="MOCK-" + key, scenario=scenario, recipient_token=recipient_token,
            requested_at=frappe.utils.now_datetime(), is_test_transaction=1)
    from frappe.utils.password import set_encrypted_password
    set_encrypted_password(WITHDRAWAL, key, phone, "wallet_recipient")
    post_locked(wallet, "Withdrawal Reservation", amount, WITHDRAWAL, key, f"reserve:{key}")
    frappe.enqueue("fieldpulse.wallet.withdrawals.process", key=key, enqueue_after_commit=True)
    return {"id": key, "status": "Requested"}


def _locked(key):
    name = frappe.db.get_value(WITHDRAWAL, key, "wallet")
    if not name:
        frappe.throw("Withdrawal not found.")
    wallet = lock_wallet(name)
    return wallet, frappe.get_doc(WITHDRAWAL, key, for_update=True)


def _transition(doc, status, **values):
    frappe.db.set_value(WITHDRAWAL, doc.name, dict(status=status, **values))
    doc.add_comment("Info", text=f"Wallet status changed to {status}.")


def process(key):
    if not simulation_enabled():
        return
    wallet, doc = _locked(key)
    if doc.status != "Requested":
        return
    if wallet.status != "Active":
        _finish(wallet, doc, TransferResult("Failed", "Withdrawals are suspended for this wallet."))
        return
    _transition(doc, "Processing", processed_at=frappe.utils.now_datetime())
    # A crash after this commit leaves a durable processing claim. Recovery only queries.
    frappe.db.commit()
    try:
        result = provider().initiate_transfer(doc)
    except TimeoutError:
        result = TransferResult("Pending Confirmation")
    apply_result(key, result)
    if doc.scenario == "duplicate":
        apply_result(key, result)


def apply_result(key, result):
    if not simulation_enabled():
        return
    wallet, doc = _locked(key)
    _finish(wallet, doc, result)


def _finish(wallet, doc, result):
    if result.status == "Pending Confirmation":
        if doc.status == "Processing":
            _transition(doc, result.status)
            if settings().notifications_enabled:
                frappe.enqueue("fieldpulse.wallet.withdrawals.notify_outcome", key=doc.name,
                               status=result.status, enqueue_after_commit=True)
        elif doc.status == "Pending Confirmation":
            frappe.db.set_value(WITHDRAWAL, doc.name, "modified", frappe.utils.now_datetime())
        return
    movement = withdrawal_movement(doc.status, result.status)
    if not movement:
        return
    post_locked(wallet, movement, doc.amount, WITHDRAWAL, doc.name, f"{movement}:{doc.name}")
    _transition(doc, result.status, completed_at=frappe.utils.now_datetime(), failure_reason=result.reason)
    if settings().notifications_enabled:
        frappe.enqueue("fieldpulse.wallet.withdrawals.notify_outcome", key=doc.name, status=result.status, enqueue_after_commit=True)


def recover():
    if not simulation_enabled():
        return
    cutoff = frappe.utils.now_datetime() - timedelta(minutes=2)
    for key in frappe.get_all(WITHDRAWAL, filters={"status": "Requested"}, pluck="name", limit=100):
        frappe.enqueue("fieldpulse.wallet.withdrawals.process", key=key)
    filters = [
        {"status": ["in", ["Processing", "Pending Confirmation"]], "processed_at": ["<", cutoff]},
        {"status": "Successful", "scenario": "reversal", "processed_at": ["<", cutoff]},
    ]
    for criteria in filters:
        for key in frappe.get_all(WITHDRAWAL, filters=criteria, pluck="name", limit=100, order_by="modified asc"):
            frappe.enqueue("fieldpulse.wallet.withdrawals.check_outcome", key=key)


def check_outcome(key):
    if simulation_enabled():
        doc = frappe.get_doc(WITHDRAWAL, key)
        apply_result(key, provider().get_transfer_status(doc))


def notify_outcome(key, status):
    from fieldpulse.finance_documents import notify

    doc = frappe.get_doc(WITHDRAWAL, key)
    notify(doc.wallet, "Simulated withdrawal " + status.lower(),
           f"Test withdrawal of KES {money(doc.amount):,.2f} to the number ending in {doc.last_four}: {status}. No real funds were sent.",
           doc)
