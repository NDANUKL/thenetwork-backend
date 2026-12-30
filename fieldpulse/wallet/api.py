"""Read and authorise wallet operations for the authenticated scout."""

from datetime import date, timedelta
from hashlib import sha256
import hmac
import re
from uuid import UUID

import frappe
from frappe.utils.password import check_password, get_decrypted_password, get_encryption_key, set_encrypted_password
from passlib.hash import pbkdf2_sha256

from fieldpulse.scout_self_service import _own_profile
from fieldpulse.wallet.accounting import money
from fieldpulse.wallet.ledger import TRANSACTION, WALLET, lock_wallet
from fieldpulse.wallet.policy import enabled, settings, simulation_enabled
from fieldpulse.wallet.withdrawals import WITHDRAWAL, preview, reserve
from fieldpulse.wallet import verification


def _profile():
    profile = _own_profile()
    if profile.access_status != "Active":
        frappe.throw("Sign in as an active scout.", frappe.PermissionError)
    return profile


def _wallet():
    if not enabled():
        frappe.throw("Wallet is unavailable on this site.")
    profile = _profile()
    wallet = lock_wallet(profile.name)
    if frappe.db.get_value("Scout Profile", profile.name, "access_status", for_update=True) != "Active":
        frappe.throw("Sign in as an active scout.", frappe.PermissionError)
    return wallet


def _scrub_credentials():
    if frappe.form_dict:
        for field in ("pin", "current_pin", "password", "code", "current_code", "new_code"):
            frappe.form_dict.pop(field, None)


def _pin(pin):
    if not isinstance(pin, str) or not re.fullmatch(r"[0-9]{4}", pin):
        frappe.throw("Enter a four-digit Wallet PIN.")


@frappe.whitelist(methods=["POST"])
def setup_wallet_pin(pin, code):
    _scrub_credentials()
    wallet = _wallet()
    if wallet.pin_configured:
        frappe.throw("This wallet already has a PIN.")
    _new_pin(pin)
    error = verification.verify(wallet, "pin_setup", wallet.name, code)
    if error:
        return {"error": error}
    _save_pin(wallet, pin, "created")
    return {"configured": True}


def _new_pin(pin):
    _pin(pin)
    if len(set(pin)) == 1 or pin in {"1234", "4321", "1212", "1122", "1004", "2000", "2580", "0852"}:
        frappe.throw("Choose a Wallet PIN that is harder to guess.")


def _save_pin(wallet, pin, action):
    set_encrypted_password(WALLET, wallet.name, pbkdf2_sha256.hash(pin), "wallet_pin_hash")
    frappe.db.set_value(WALLET, wallet.name, dict(pin_configured=1, pin_failures=0, pin_locked_until=None))
    if settings().notifications_enabled:
        frappe.enqueue("fieldpulse.wallet.api.notify_pin", scout=wallet.name, action=action, enqueue_after_commit=True)


def _verify_pin(wallet, pin):
    _pin(pin)
    now = frappe.utils.now_datetime()
    rules = settings()
    locked_message = f"Wallet PIN is locked. Try again in {int(rules.lockout_minutes)} minutes."
    if wallet.pin_locked_until and frappe.utils.get_datetime(wallet.pin_locked_until) > now:
        return locked_message
    if not wallet.pin_configured:
        return "Set your Wallet PIN first."
    hashed = get_decrypted_password(WALLET, wallet.name, "wallet_pin_hash")
    if pbkdf2_sha256.verify(pin, hashed):
        frappe.db.set_value(WALLET, wallet.name, dict(pin_failures=0, pin_locked_until=None))
        return None
    attempts = 1 if wallet.pin_locked_until else int(wallet.pin_failures or 0) + 1
    until = now + timedelta(minutes=int(rules.lockout_minutes)) if attempts >= int(rules.max_pin_failures) else None
    frappe.db.set_value(WALLET, wallet.name, dict(pin_failures=attempts, pin_locked_until=until))
    # The caller returns normally, so failed attempts survive request rollback.
    return locked_message if until else "Incorrect Wallet PIN."


@frappe.whitelist(methods=["POST"])
def change_wallet_pin(current_pin, pin):
    _scrub_credentials()
    wallet = _wallet()
    _new_pin(pin)
    error = _verify_pin(wallet, current_pin)
    if error:
        return {"error": error}
    _save_pin(wallet, pin, "changed")
    return {"configured": True}


def _normalise_phone(raw):
    if not isinstance(raw, str) or len(raw) > 40:
        return None
    value = re.sub(r"[ ()-]", "", raw)
    if re.fullmatch(r"0[17][0-9]{8}", value):
        value = "+254" + value[1:]
    elif re.fullmatch(r"254[17][0-9]{8}", value):
        value = "+" + value
    return value if re.fullmatch(r"\+254[17][0-9]{8}", value) else None


def _phone(profile, locked=False):
    saved = verification.default_number(profile.name)
    if saved:
        return saved
    raw = frappe.db.get_value("Scout Profile", profile.name, "phone_number", for_update=True) if locked else profile.phone_number
    return _normalise_phone(raw)


def _activity(wallet, start=0, limit=20, kind=None, status=None, from_date=None, to_date=None):
    try:
        start = int(start)
        if not 0 <= start <= 10000:
            raise ValueError
    except (TypeError, ValueError):
        frappe.throw("Invalid history page.")
    credit_types = ["Task Payment"] if kind == "credit" else ["Task Payment", "Adjustment"]
    results = {"successful": ["Successful"], "processing": ["Requested", "Processing", "Pending Confirmation"], "failed": ["Failed"]}
    if status and status not in results:
        frappe.throw("Choose a valid withdrawal status.")
    try:
        first = date.fromisoformat(from_date) if from_date else None
        last = date.fromisoformat(to_date) + timedelta(days=1) if to_date else None
        if first and last and first >= last:
            raise ValueError
    except (ValueError, OverflowError, TypeError):
        frappe.throw("Choose a valid transaction date range.")
    if first or last:
        from fieldpulse.wallet.reports import nairobi_boundary
        first = nairobi_boundary(first) if first else None
        last = nairobi_boundary(last) if last else None
    credit_filters = [["wallet", "=", wallet], ["kind", "in", credit_types]]
    withdrawal_filters = [["wallet", "=", wallet]]
    if first:
        credit_filters.append(["posted_at", ">=", first])
        withdrawal_filters.append(["requested_at", ">=", first])
    if last:
        credit_filters.append(["posted_at", "<", last])
        withdrawal_filters.append(["requested_at", "<", last])
    if status:
        withdrawal_filters.append(["status", "in", results[status]])
    credits = [] if kind == "withdrawal" or status in ("processing", "failed") else frappe.get_all(
        TRANSACTION, filters=credit_filters,
        fields=["name", "kind", "reference_name", "amount", "posted_at", "available_after"], order_by="posted_at desc, name desc",
        limit=start + limit + 1,
    )
    withdrawals = [] if kind == "credit" else frappe.get_all(
        WITHDRAWAL, filters=withdrawal_filters,
        fields=["name", "amount", "requested_at", "status", "last_four", "failure_reason", "is_test_transaction", "provider_reference"],
        order_by="requested_at desc, name desc", limit=start + limit + 1,
    )
    items = [
        dict(id=row.name, kind="adjustment" if row.kind == "Adjustment" else "credit",
             reference=row.reference_name, amount=str(money(row.amount)), date=str(row.posted_at),
             balance_after=str(money(row.available_after)),
             status="Corrected" if row.kind == "Adjustment" else "Credited")
        for row in credits
    ] + [
        dict(id=row.name, kind="withdrawal", amount=str(money(row.amount)),
             date=str(row.requested_at), status=row.status, recipient_ending=row.last_four,
             failure_reason=row.failure_reason, simulation=bool(row.is_test_transaction),
             provider_reference=row.provider_reference)
        for row in withdrawals
    ]
    items.sort(key=lambda item: (item["date"], item["id"]), reverse=True)
    page = items[start:start + limit]
    return {"items": page, "next_start": start + limit if len(items) > start + limit else None}


@frappe.whitelist(methods=["GET"])
def get_my_wallet():
    if not enabled():
        return {"enabled": False}
    profile = _profile()
    wallet = frappe.db.get_value(WALLET, profile.name, ["available", "withdrawn", "status", "pin_configured"], as_dict=True)
    phone = _phone(profile)
    rules = settings()
    simulation = simulation_enabled()
    return {
        "enabled": True, "available": str(money(wallet.available or 0)) if wallet else "0.00",
        "withdrawn": str(money(wallet.withdrawn or 0)) if wallet else "0.00",
        "status": wallet.status if wallet else "Active",
        "simulation": simulation,
        "withdrawals_enabled": simulation and bool(rules.withdrawals_enabled),
        "pin_configured": bool(wallet and wallet.pin_configured),
        "recipient_ending": phone[-4:] if phone else None,
        "minimum": str(money(rules.minimum)),
        "maximum": str(money(rules.maximum)) if rules.maximum else None,
        "allow_full_below_minimum": bool(rules.allow_full_below_minimum),
        "allow_partial": bool(rules.allow_partial),
        "allow_alternative": bool(rules.allow_alternative),
        **_activity(profile.name, limit=5),
    }


@frappe.whitelist(methods=["GET"])
def get_my_wallet_transactions(start=0, kind=None, status=None, from_date=None, to_date=None):
    if not enabled():
        frappe.throw("Wallet is unavailable on this site.")
    if kind not in (None, "credit", "withdrawal"):
        frappe.throw("Choose a valid transaction type.")
    return _activity(_profile().name, start=start, kind=kind, status=status, from_date=from_date, to_date=to_date)


@frappe.whitelist(methods=["POST"])
def preview_withdrawal(amount, alternative=None):
    wallet = _wallet()
    phone = _normalise_phone(alternative) if alternative is not None else _phone(_profile(), locked=True)
    details = preview(wallet, amount, phone, alternative=alternative is not None)
    details["recipient_token"] = _recipient_token(wallet, details["amount"], phone, alternative is not None)
    details["recipient_number"] = phone
    return details


def _recipient_token(wallet, amount, phone, alternative=False):
    value = f"{wallet.name}:{money(amount)}:{phone}:{alternative}".encode()
    return hmac.new(get_encryption_key().encode(), value, sha256).hexdigest()


@frappe.whitelist(methods=["POST"])
def request_withdrawal(amount, request_id, pin, recipient_token, alternative=None, code=None):
    _scrub_credentials()
    wallet = _wallet()
    try:
        identifier = UUID(str(request_id))
        amount = money(amount)
    except ValueError:
        frappe.throw("Invalid withdrawal reference or amount.")
    key = sha256(f"{wallet.name}:{identifier}".encode()).hexdigest()
    existing = frappe.db.get_value(WITHDRAWAL, key, ["status", "amount", "recipient_token"], as_dict=True, for_update=True)
    if existing:
        if money(existing.amount) != amount or existing.recipient_token != recipient_token:
            frappe.throw("This withdrawal reference is already in use.")
        return {"id": key, "status": existing.status}
    phone = _normalise_phone(alternative) if alternative is not None else _phone(_profile(), locked=True)
    details = preview(wallet, amount, phone, alternative=alternative is not None)
    if not isinstance(recipient_token, str) or not hmac.compare_digest(
        _recipient_token(wallet, amount, phone, alternative is not None), recipient_token
    ):
        frappe.throw("The recipient changed. Review your withdrawal again.")
    error = _verify_pin(wallet, pin)
    if error:
        return {"error": error}
    if alternative is not None:
        error = verification.verify(wallet, "alternative", recipient_token, code)
        if error:
            return {"error": error}
    return reserve(wallet, amount, phone, key, recipient_token, alternative is not None)


@frappe.whitelist(methods=["GET"])
def get_withdrawal_status(withdrawal=None, request_id=None):
    if not enabled():
        frappe.throw("Wallet is unavailable on this site.")
    scout = _profile().name
    if request_id:
        try:
            withdrawal = sha256(f"{scout}:{UUID(str(request_id))}".encode()).hexdigest()
        except ValueError:
            frappe.throw("Invalid withdrawal request reference.")
    row = frappe.db.get_value(
        WITHDRAWAL, {"name": withdrawal, "wallet": scout},
        ["name", "status", "amount", "last_four", "requested_at", "failure_reason", "is_test_transaction"], as_dict=True,
    )
    if not row:
        if request_id:
            return {"recorded": False}
        frappe.throw("Withdrawal not found.", frappe.DoesNotExistError)
    return dict(recorded=True, id=row.name, status=row.status, amount=str(money(row.amount)), recipient_ending=row.last_four,
                date=str(row.requested_at), failure_reason=row.failure_reason, simulation=bool(row.is_test_transaction))


@frappe.whitelist(methods=["POST"])
def reset_wallet_pin(pin, code):
    _scrub_credentials()
    wallet = _wallet()
    _new_pin(pin)
    if not wallet.pin_configured:
        frappe.throw("Set your initial Wallet PIN first.")
    error = verification.verify(wallet, "pin_reset", wallet.name, code)
    if error:
        return {"error": error}
    _save_pin(wallet, pin, "reset")
    return {"configured": True}


def notify_pin(scout, action):
    from fieldpulse.finance_documents import notify

    wallet = frappe.get_doc(WALLET, scout)
    notify(scout, "Wallet PIN " + action, "Your Wallet PIN was " + action + ".", wallet)


@frappe.whitelist(methods=["GET"])
def get_wallet_access():
    if not enabled():
        return {"enabled": False}
    _profile()
    return {"enabled": True}


@frappe.whitelist(methods=["POST"])
def request_wallet_otp(purpose, password=None, amount=None, alternative=None, number=None, current_code=None):
    _scrub_credentials()
    wallet = _wallet()
    if purpose in ("change_current", "pin_setup", "pin_reset"):
        if not isinstance(password, str) or not password:
            frappe.throw("Re-enter your account password to request a verification code.")
        check_password(frappe.session.user, password)
    if (purpose == "pin_setup" and not wallet.pin_configured) or (purpose == "pin_reset" and wallet.pin_configured):
        verification.issue(wallet, purpose, wallet.name)
    elif purpose == "alternative":
        phone = _normalise_phone(alternative)
        details = preview(wallet, amount, phone, alternative=True)
        verification.issue(wallet, purpose, _recipient_token(wallet, details["amount"], phone, True))
    elif purpose in ("change_current", "change_new"):
        phone = _normalise_phone(number)
        if not phone:
            frappe.throw("Enter a valid Kenyan mobile number.")
        if purpose == "change_new":
            error = verification.verify(wallet, "change_current", phone, current_code, consume=False)
            if error:
                return {"error": error}
        verification.issue(wallet, purpose, phone, phone=phone)
    else:
        frappe.throw("This verification action is not available.")
    return {"sent": True}


@frappe.whitelist(methods=["POST"])
def update_withdrawal_number(number, current_code, new_code):
    _scrub_credentials()
    wallet = _wallet()
    phone = _normalise_phone(number)
    if not phone:
        frappe.throw("Enter a valid Kenyan mobile number.")
    for purpose, code in (("change_current", current_code), ("change_new", new_code)):
        error = verification.verify(wallet, purpose, phone, code, consume=False)
        if error:
            return {"error": error}
    verification.consume_number_change(wallet)
    verification.save_number(wallet.name, phone)
    if settings().notifications_enabled:
        frappe.enqueue("fieldpulse.wallet.api.notify_number", scout=wallet.name, enqueue_after_commit=True)
    return {"recipient_ending": phone[-4:]}


def notify_number(scout):
    from fieldpulse.finance_documents import notify

    wallet = frappe.get_doc(WALLET, scout)
    notify(scout, "Wallet destination updated", "Your default M-Pesa number was updated.", wallet)
