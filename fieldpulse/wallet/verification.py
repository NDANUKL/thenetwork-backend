"""Purpose-bound wallet verification through explicitly provisioned test inboxes."""

import hmac
import json
import secrets
from hashlib import sha256

import frappe
from frappe.utils.password import get_decrypted_password, get_encryption_key, set_encrypted_password

from fieldpulse.wallet.ledger import WALLET
from fieldpulse.wallet.policy import simulation_enabled

PURPOSES = ("pin_setup", "pin_reset", "alternative", "change_current", "change_new")


def _digest(value):
    return hmac.new(get_encryption_key().encode(), value.encode(), sha256).hexdigest()


def _field(purpose):
    return "wallet_otp_" + purpose


def _state(wallet, purpose):
    raw = get_decrypted_password(WALLET, wallet.name, _field(purpose), raise_exception=False)
    return json.loads(raw) if raw else {}


def _save(wallet, purpose, state):
    set_encrypted_password(WALLET, wallet.name, json.dumps(state), _field(purpose))


def _contact(purpose, phone):
    if not simulation_enabled():
        frappe.throw("Wallet verification is currently unavailable.")
    if purpose == "change_new":
        contacts = frappe.conf.get("dd_scout_wallet_test_number_inboxes") or {}
        email = contacts.get(phone)
    else:
        contacts = frappe.conf.get("dd_scout_wallet_test_contact_inboxes") or {}
        email = contacts.get(frappe.session.user)
    if not isinstance(email, str) or not frappe.utils.validate_email_address(email):
        frappe.throw("No test verification inbox is configured for this contact.")
    return email


def issue(wallet, purpose, binding, phone=None):
    if purpose not in PURPOSES:
        frappe.throw("Invalid wallet verification purpose.")
    email = _contact(purpose, phone)
    now = frappe.utils.now_datetime()
    previous = _state(wallet, purpose)
    if previous and (now - frappe.utils.get_datetime(previous["issued"])).total_seconds() < 60:
        frappe.throw("Wait one minute before requesting another verification code.")
    code = f"{secrets.randbelow(1_000_000):06d}"
    nonce = secrets.token_hex(16)
    _save(wallet, purpose, dict(issued=str(now), nonce=nonce, code=_digest(nonce + code),
        bound=_digest(binding), session=_digest(frappe.session.sid), attempts=0, used=False))
    frappe.sendmail(
        recipients=[email], subject="Ground Scouts simulation verification",
        message=f"Your Ground Scouts test code is {code}. It expires in five minutes.",
        delayed=True, now=False,
    )


def verify(wallet, purpose, binding, code, *, consume=True):
    if not simulation_enabled() or purpose not in PURPOSES:
        return "Wallet verification is unavailable."
    state = _state(wallet, purpose)
    if not state or state["used"] or state["attempts"] >= 5:
        return "Request a new verification code."
    age = (frappe.utils.now_datetime() - frappe.utils.get_datetime(state["issued"])).total_seconds()
    if not 0 <= age < 300:
        return "This verification code has expired."
    if not hmac.compare_digest(state["session"], _digest(frappe.session.sid)) or not hmac.compare_digest(state["bound"], _digest(binding)):
        return "The verification details changed. Request a new code."
    if not isinstance(code, str) or len(code) != 6 or not hmac.compare_digest(state["code"], _digest(state["nonce"] + code)):
        state["attempts"] += 1
        _save(wallet, purpose, state)
        return "Incorrect verification code."
    if consume:
        _consume(wallet, purpose, state)
    return None


def _consume(wallet, purpose, state):
    state["used"] = True
    _save(wallet, purpose, state)


def consume_number_change(wallet):
    # The wallet row remains locked since verification of both codes.
    for purpose in ("change_current", "change_new"):
        _consume(wallet, purpose, _state(wallet, purpose))


def default_number(wallet):
    return get_decrypted_password(WALLET, wallet, "wallet_default_number", raise_exception=False)


def save_number(wallet, phone):
    set_encrypted_password(WALLET, wallet.name, phone, "wallet_default_number")
