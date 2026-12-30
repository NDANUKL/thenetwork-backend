"""Wallet activation and assignment approval policy."""

from fieldpulse.wallet.accounting import money

TRANSACTION = "DD Wallet Transaction"


def enabled(config=None):
    if config is None:
        import frappe
        config = getattr(frappe, "conf", {})
    return config.get("dd_scout_wallet_enabled") in (True, 1, "1")


def settings():
    import frappe

    return frappe.get_single("DD Wallet Settings")


def simulation_enabled():
    import frappe

    return (
        enabled()
        and frappe.local.site != "thenetwork.frappe.cloud"
        and frappe.conf.get("dd_scout_wallet_environment") in ("development", "staging")
        and frappe.conf.get("dd_scout_wallet_mock") in (True, 1, "1")
    )


def credit_assignment(task, response, final_payment):
    import frappe
    from fieldpulse.wallet.ledger import lock_wallet, post_locked

    if response.agent != task.scout_profile:
        frappe.throw("The submission does not belong to the assigned scout.")
    try:
        amount = money(final_payment)
    except ValueError:
        frappe.throw("Confirm the final agreed KES payment before approving.")
    if amount <= 0:
        frappe.throw("The final agreed payment must be greater than zero.")
    wallet = lock_wallet(task.scout_profile)
    if wallet.status == "Closed":
        frappe.throw("This scout's wallet is closed.")
    reference = post_locked(wallet, "Task Payment", amount, "Field Task", task.name,
                            f"assignment:{task.name}")
    if settings().notifications_enabled:
        frappe.enqueue(
            "fieldpulse.wallet.policy.notify_credit", enqueue_after_commit=True,
            scout=wallet.scout, reference=reference,
        )
    return reference


def notify_credit(scout, reference):
    import frappe

    from fieldpulse.finance_documents import notify

    entry = frappe.get_doc(TRANSACTION, reference)
    notify(scout, "Wallet credited",
           f"KES {money(entry.amount):,.2f} was added to your wallet for assignment {entry.reference_name}.",
           entry)


def assignment_credit(task):
    import frappe

    if not frappe.db.table_exists(TRANSACTION):
        return None
    return frappe.db.get_value(
        TRANSACTION, dict(reference_type="Field Task",
                          reference_name=task.name, kind="Task Payment"),
        ["name", "amount", "posted_at"], as_dict=True, for_update=True,
    )


def review_details(task):
    import frappe

    credit = assignment_credit(task)
    offer = frappe.db.get_value(
        "DD Scout Offer", dict(task=task.name, scout=task.scout_profile, status="Accepted", currency="KES"),
        ["fee", "travel_basis", "travel_amount"], as_dict=True,
    )
    agreed = None
    if offer:
        agreed = str(money(offer.fee) + (money(offer.travel_amount or 0) if offer.travel_basis == "Fixed allowance" else 0))
    return dict(enabled=True, assignment=task.task_number or task.name,
                scout=frappe.db.get_value("Scout Profile", task.scout_profile, "scout_name"),
                agreed_amount=agreed,
                credit=dict(reference=credit.name, amount=str(money(credit.amount)), date=str(credit.posted_at)) if credit else None)


def provision_wallet(profile, method=None):
    import frappe
    from fieldpulse.wallet.ledger import lock_wallet

    if enabled() and profile.user and profile.access_status == "Active" and frappe.db.table_exists("DD Scout Wallet"):
        lock_wallet(profile.name)


def provision_existing_wallets():
    import frappe

    if not enabled():
        return
    for profile in frappe.get_all("Scout Profile", filters={"access_status": "Active"}, fields=["name", "user", "access_status"]):
        if profile.user and frappe.db.get_value("User", profile.user, "enabled"):
            provision_wallet(profile)


def prohibit_manual_settlement(frappe, task, scout):
    if task and frappe.db.exists('DocType', TRANSACTION) and frappe.db.get_value(
        TRANSACTION, dict(wallet=scout, reference_type="Field Task", reference_name=task, kind="Task Payment"),
        "name", for_update=True,
    ):
        frappe.throw("This assignment was credited to a wallet and cannot be paid through another workflow.")
