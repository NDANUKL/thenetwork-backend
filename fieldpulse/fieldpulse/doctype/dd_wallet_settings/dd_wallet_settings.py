import frappe
from frappe.model.document import Document

from fieldpulse.wallet.accounting import MAX_AMOUNT, money


class DDWalletSettings(Document):
    def validate(self):
        try:
            minimum = money(self.minimum)
            maximum = money(self.maximum or MAX_AMOUNT)
        except ValueError as error:
            frappe.throw(str(error))
        if not 0 < minimum <= maximum:
            frappe.throw("Set a positive minimum and a maximum at least as large.")
        if not 1 <= int(self.daily_limit or 0) <= 100:
            frappe.throw("Set a daily withdrawal limit between 1 and 100.")
        if not 1 <= int(self.max_pin_failures or 0) <= 5:
            frappe.throw("Configure between 1 and 5 failed Wallet PIN attempts.")
        if not 5 <= int(self.lockout_minutes or 0) <= 1440:
            frappe.throw("Configure a PIN lockout between 5 minutes and 24 hours.")
