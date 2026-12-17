import frappe
from frappe.model.document import Document


class DDBetaFeedback(Document):
    def validate(self):
        frappe.throw("Archived feedback responses are read-only", frappe.PermissionError)

    def on_trash(self):
        frappe.throw("Archived feedback responses must be retained", frappe.PermissionError)
