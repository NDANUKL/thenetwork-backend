frappe.ui.form.on("DD Scout Wallet", {
  refresh(frm) {
    if (!["Finance", "System Manager"].some(role => frappe.user.has_role(role)) || frm.doc.status === "Closed") return;
    const suspended = frm.doc.status !== "Suspended";
    const label = suspended ? __("Suspend withdrawals") : __("Reactivate withdrawals");
    frm.add_custom_button(label, () => frappe.prompt(
      [{fieldname: "reason", label: __("Reason"), fieldtype: "Small Text", reqd: 1}],
      async values => {
        await frappe.call({method: "fieldpulse.wallet.admin.set_withdrawal_suspension",
          args: {wallet: frm.doc.name, suspended, reason: values.reason}, freeze: true});
        await frm.reload_doc();
      },
      label,
      label
    ));
  }
});
