# Quotation pricing

Open **Prepare quotation** on the request in Desk. Add the projects to quote, expand each row, and select **Choose price**. The dropdown shows the code, price in USD before VAT, and scope of each published check for that project’s category. For a tailored scope, select **Custom price** and enter a positive amount in USD. Confirm the brief on each linked project before saving.

Repeat prices are offered on requests generated from a recurring plan occurrence. Older drafts require a price selection for every project. To reprice a non-USD draft, select **Live - USD project pricing** explicitly. This clears both discounts in Desk so the coordinator can re-enter them in USD.

Select **Is a student?** to record the coordinator’s eligibility decision and enter a fixed USD student discount. The student discount is additional to the existing quotation discount. The server applies both before VAT and rejects discounts that would leave too little to split into two positive instalments. The customer sees the combined discount and the agreed scope and price of each project. The student flag is for Desk use.

The server checks the selected service against the linked project and derives the advertised rate. Keep the native service catalog in `fieldpulse/quotation_pricing.py` aligned with the website pricing table when changing published prices. An issued quotation retains the saved rates, discount and payment amounts. To change an unaccepted issued quotation, withdraw it and issue a replacement. Existing historical currencies and obligations continue through their original payment flow.

Run ordinary Frappe schema migration and rebuild Desk assets on staging. Verify category isolation in a mixed-project request, a recurring occurrence, manual pricing, the two discounts and VAT, PDF and portal totals, acceptance and both instalments, and a historical KES payment. Use the existing project-overlap and dispatch tests to verify that a deposit still unlocks only the quoted projects.
