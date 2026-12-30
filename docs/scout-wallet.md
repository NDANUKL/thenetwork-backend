# Ground Scouts Wallet

The Ground Scouts Android and mobile web apps share the Wallet screen and
authenticated wallet service in the DiasporaDesk repository. Frappe owns scout
identity, the ledger, approvals, PIN verification, and the simulated payout
queue. The public diaspora-desk site needs no changes. Follow the existing
[native integration](native-integration.md) and [production ownership](production-script-ownership.md)
procedures for coordinated releases.

## Staging setup

1. Use an isolated, backed-up staging site. Run the existing Task Brief cutover
   inventory and follow its normal migration guard.
2. Set the native site keys dd_scout_wallet_enabled and dd_scout_wallet_mock
   to 1, and dd_scout_wallet_environment to staging (or development on a local
   site). Use a running scheduler and workers. The existing production Frappe
   site is explicitly excluded from simulation; leave the wallet site flags
   off for production rollout until separately approved. Set dd_scout_wallet_activation_at
   to the staging activation timestamp in the site's system timezone to report missing
   credits for approvals since activation.
3. Run normal Frappe migration and Desk asset build. The new standard DocTypes
   are DD Scout Wallet, DD Wallet Transaction, DD Wallet Withdrawal, DD Wallet
   Settings, and DD Wallet Adjustment. Existing active scouts with enabled
   users receive zero-balance wallets. The migration can run again and does
   not issue credits for historical assignments.
4. Check DD Wallet Settings for withdrawal thresholds, the daily limit,
   full/partial withdrawal rules, and notifications. Configure a test-only
   SMTP sink. In site configuration, map each test scout's Frappe user to a
   controlled test email inbox with dd_scout_wallet_test_contact_inboxes.
   To verify new default numbers, map their normalized +254 numbers to
   controlled inboxes with dd_scout_wallet_test_number_inboxes. Use synthetic
   contact information. These maps work only where simulation is explicitly
   enabled. Grant Finance to test
   Finance staff, Field Operations Coordinator to test coordinators, and use
   a distinct active Field Agent account. Existing roles are reused.
5. Build the matching Android and Ground Scouts web clients. Use the existing
   authenticated Ground Scouts web origin with HTTPS and the usual web build
   script. Do not copy generated web assets into a live site.

## Test approval and simulated withdrawal

- Open a newly submitted Task Brief response as its coordinator. Review the
  evidence, enter the agreed final KES amount, and choose Approve & Credit
  Wallet. An accepted KES Scout Offer can prefill its fee and fixed allowance.
  The coordinator confirms the consolidated amount. Rejection and clarification
  do not create credits. Check Wallet Credited and its transaction reference,
  then verify the scout balance. Repeat the same approval to check idempotency.
- Sign in as that scout and use the Wallet tab. Set a four-digit PIN with the
  existing account password and the one-time code sent to its test contact
  inbox. Five failed PIN attempts lock PIN authorization for 30 minutes.
  PIN reset also requires fresh password and test-contact verification.
- For a mock withdrawal, use a Kenyan test mobile number on the scout profile,
  review amount and destination, then confirm with the Wallet PIN. The app
  retains the same request identifier for explicit retries and reloads the
  server's withdrawal status. No request is submitted automatically on reconnect.
  To test an alternative number, enter it and verify the code sent to the
  existing test contact. It applies to that withdrawal only. For a default
  number change, verify both test inboxes and confirm the new number.
- Set dd_scout_wallet_mock_scenario in the development or staging site config
  before creating a withdrawal. Supported values are success, failed, delayed,
  pending, funds, recipient, timeout, duplicate, and reversal. The scenario is
  frozen per request. The five-minute scheduler recovers undispatched work and
  queries delayed or reversed mock outcomes. A timeout keeps funds reserved.
  Use separate fresh withdrawals for each scenario.
- Open Wallet & Disbursements as Finance. Review wallet, ledger, withdrawal
  and reconciliation reports. Suspend and reactivate a wallet with a reason.
  For a correction, request it from the original transaction and have a
  different Finance user review the signed amount and reason before posting.
- In staging, run simultaneous approvals and withdrawals, test transaction
  rollback, check account ownership and Desk export roles, and repeat the
  complete balance sequence on the database. Verify Android and iOS Safari
  keyboard, refresh, connection loss, layout, and accessibility on devices.

## API and provider boundary

Scout endpoints are under fieldpulse.wallet.api. Read methods are get_my_wallet,
get_my_wallet_transactions, and get_withdrawal_status. POST methods are
preview_withdrawal, request_withdrawal, request_wallet_otp, setup_wallet_pin,
change_wallet_pin, reset_wallet_pin, and update_withdrawal_number. Codes are
verified and consumed inside the authorized mutation. Finance POST methods are under fieldpulse.wallet.admin.
Coordinator approval stays in fieldpulse.task_brief_workflow.review_response.
With wallet mode enabled, dispatch retains its customer funding checks and
does not require an offer acceptance through the retired scout Earnings screen.
The existing external scout payout actions are blocked in wallet mode and
reject a wallet-credited assignment even if the site flag is switched off.

The payout worker depends on the normalized transfer result from the provider
factory in fieldpulse.wallet.providers. Live integration requires a separate
provider adapter with authenticated outcome verification, provider IDs and
reconciliation, plus a verified destination and purpose-bound OTP delivery.
The current simulation uses the editable scout profile number only as a test
destination. OTP-based changes and alternative numbers use only explicitly
configured development/staging test inboxes. A live release needs a verified
contact source and production-approved delivery and phone verification.


## Source inventory

- Existing backend entry points changed in fieldpulse/hooks.py,
  fieldpulse/payment_install.py, fieldpulse/task_brief_workflow.py,
  fieldpulse/scout_submissions.py, fieldpulse/finance.py,
  fieldpulse/finance_actions.py, the Field Task controller, and the FP Task
  Response Desk form.
- Wallet code lives in fieldpulse/wallet. Standard wallet DocTypes, Finance
  reports, and the Wallet & Disbursements workspace are under
  fieldpulse/fieldpulse. Wallet accounting and verification tests are in
  tests/test_wallet_accounting.py and tests/test_wallet_verification.py.
- The shared mobile app adds services/wallet.ts, components/WalletScreen.tsx,
  app/(tabs)/wallet.tsx, and app/web-wallet.tsx. Existing changes are limited
  to the native tab layout, the authenticated web layout, and BottomNav.
