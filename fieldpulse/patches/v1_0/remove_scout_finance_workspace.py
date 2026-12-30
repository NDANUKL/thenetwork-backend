"""Remove the retired Scout Finance Desk workspace."""

import frappe


def execute():
    if frappe.db.exists(
        "Workspace", {"name": "Scout Finance", "module": "FieldPulse", "public": 1}
    ):
        frappe.delete_doc("Workspace", "Scout Finance", ignore_permissions=True)
