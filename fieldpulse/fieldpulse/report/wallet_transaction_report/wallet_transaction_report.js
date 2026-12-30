frappe.query_reports["Wallet Transaction Report"] = {filters: [
  {
    "fieldname": "scout",
    "label": "Ground Scout",
    "fieldtype": "Link",
    "options": "Scout Profile"
  },
  {
    "fieldname": "from_date",
    "label": "From",
    "fieldtype": "Date"
  },
  {
    "fieldname": "to_date",
    "label": "To",
    "fieldtype": "Date"
  }
]};
