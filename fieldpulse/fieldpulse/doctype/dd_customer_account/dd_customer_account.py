import frappe
from frappe.model.document import Document

class DDCustomerAccount(Document):
    def before_insert(self):
        if not self.get("beta_access"):
            from fieldpulse.beta_access import registration_access
            self.beta_access = "Pending" if registration_access() == "Invite only" else "Approved"

    def after_insert(self):
        if self.get("beta_access") == "Pending":
            from fieldpulse.coordinator_notifications import client_application_received
            client_application_received(self)

    def validate(self):
        from fieldpulse.customer_access import validate_account
        validate_account(self)
        if self.get("beta_access") not in (None, "", "Pending", "Approved", "Rejected"):
            frappe.throw("Choose a valid customer access status")
        if not self.is_new() and self.has_value_changed("beta_access"):
            if frappe.session.user != "Administrator" and not set(frappe.get_roles()).intersection({"System Manager", "Field Operations Coordinator"}):
                frappe.throw("Only System Managers and Field Operations Coordinators can change customer access", frappe.PermissionError)
            if self.beta_access == "Approved":
                self.approval_email_id = frappe.generate_hash(length=32)
                self.approval_email_sent_at = None
            else:
                self.approval_email_id = None
                self.approval_email_sent_at = None

    def on_update(self):
        if (self.get("account_access") != "Deactivated"
                and self.get("approval_email_id") and not self.get("approval_email_sent_at")):
            frappe.enqueue("fieldpulse.access_notifications.send_approval", account_name=self.name,
                           enqueue_after_commit=True)
