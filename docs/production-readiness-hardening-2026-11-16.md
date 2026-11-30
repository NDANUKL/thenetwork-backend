# Production readiness hardening — 16 November 2026

Source changes only. No production deployment, live payment, migration or evidence rewrite is claimed. [Production ownership](production-script-ownership.md) remains controlling; keep the existing legacy-allocation cutover guard and disabled recovery scripts intact.

## Payment refresh

The owner-requested simplification supersedes the initially proposed queued refresh. `payments.refresh` checks request/payment ownership, selects the latest relevant attempt in the configured payment environment, and verifies at most one transaction directly. It never creates a checkout or trusts browser-supplied provider IDs, amounts or currencies. An optional payment reference is constrained to the owned request; checkout return can omit it and use the latest attempt. Confirmed terminal attempts require no additional provider call.

Interactive token authentication uses connect/read timeouts of 3/7 seconds; transaction status uses 3/10 seconds. The website bounds its backend call to 30 seconds and its browser request to 45 seconds. Provider failure or verification failure rolls back uncommitted writes and returns pending uncertainty. Creating attempts without a tracking ID remain pending, rather than permitting a second order. Paid still requires the existing reference, amount, currency and confirmation checks.

Pesapal IPN notifications remain the normal confirmation path. The existing five-minute scheduled reconciliation, its site lock and failure backoff remain the fallback. No new payment-refresh job, worker requirement, cache marker or browser billing poller is used. Previously introduced request-scoped reconciliation parameters and refresh_pending metadata are removed; old short-lived cache entries can expire normally.

The portal automatically checks once after checkout return. It shows "Payment confirmation pending. Please don't pay again" and offers "Check again" only for a pending or uncertain payment. An unpaid payment without an outstanding attempt simply offers checkout. `pending_confirmation` comes from native attempt records, excluding already Paid obligations. Checkout remains blocked while confirmation is uncertain, and the backend's existing active-attempt/order checks remain enforced. A manual check reloads billing once and performs no automatic polling.

## Private evidence ZIP streaming

The customer endpoint authenticates the request and resolves the exact approved report before selecting its permitted media. It returns a native Werkzeug streaming Response. All Frappe document access and configuration reads occur before iteration; the iterator uses plain storage metadata and the private R2 client. The ZIP writer keeps only a 256 KiB media chunk and small ZIP metadata rather than buffering the complete archive. Limits remain 100 MB per item and 500 MB selected media per archive, with at most 1,000 entries. Neutral photo/video names remain unchanged.

Each object GET is conditional on its verified ETag. Returned ETag, ContentLength, actual byte count, truncation and extra bytes are checked. A changed/truncated object aborts the stream without emitting a complete ZIP. Storage bodies close on success, failure or client cancellation, and the client pool closes when iteration ends. A failure after response headers cannot become a JSON error: the download fails and the customer must retry or contact support. No partial archive is published to object storage.

The website proxies the stream without buffering, cancels upstream when its request is cancelled, and uses a 280-second transfer budget within a 300-second route. Large downloads still occupy a web worker and are bounded by the deployed Frappe/proxy/Vercel runtime; streaming is not asynchronous archive generation or a claim of unlimited capacity. Private prebuilt object-storage bundles remain a future option if measured concurrency or transfer time requires them.

Implementation compatibility references: [Frappe v15 native Response handling](https://github.com/frappe/frappe/blob/version-15/frappe/handler.py) and [Vercel streaming guidance](https://vercel.com/kb/guide/how-to-bypass-vercel-body-size-limit-serverless-functions). Verify the actual installed versions and hosting behavior on staging.

## New upload reservations

New media is limited to 100,000,000 bytes per file and 1,000,000,000 bytes per task. Size must be a positive integer. The existing task row lock serializes quota calculation and insertion. All stored reservations, including Pending/Uploading/Failed records, count toward the task allowance: changing UUIDs cannot reset it. Reusing the same upload ID does not reserve the bytes again. Unconfirmed retries cannot change original size, MIME type or evidence type. Contact operations when a task exhausts its allowance; do not delete historical evidence to reset quotas.

The presigned PUT binds ContentLength to the reserved size as well as ContentType. The browser/native uploader must send the actual file body of that size; no forbidden browser Content-Length header is added to the returned headers. Confirmation retains its stored size/ETag checks. Already verified records, including historical larger media, remain idempotently acknowledged and are not rewritten. There is no new independent account-wide storage quota or abandoned-object deletion job in this change; task allocation bounds a scout's available reservations. Aggregate account budgets and storage lifecycle rules remain operational follow-up work.

## Deployment acceptance

Deploy compatible website/backend revisions together. Deploy the direct-check backend before or with the simplified website; a legacy queued reply is treated conservatively as pending during rollout. No new DocTypes or migration patches are introduced by this hardening. Other feature migrations still follow their existing policy and read-only cutover inventory requirements.

On backed-up staging:

1. Verify the ordinary five-minute payment scheduler and Pesapal IPN are healthy. Return from checkout: only one relevant transaction may be checked. Check wrong-customer/payment denial, multiple attempts, provider slowness, missing tracking ID and provider failure. Confirm an untouched unpaid payment has no "Check again" button, pending confirmation blocks a new payment, and a manual check does not poll or create an order.
2. Verify Paid still requires exact provider amount/currency/reference/confirmation. Check deposit gating and report-before-balance behavior. No browser return or successful status request may mark money paid.
3. Download realistic multi-video archives through the actual HTTPS Frappe/proxy/Vercel route. Measure first-byte latency, worker RSS, transfer duration, parallel downloads and abort cleanup; verify that the proxy does not buffer the whole body. Confirm a changed ETag/truncated object produces a failed archive. Verify foreign-customer and unpublished-report denial.
4. On a physical phone and web scout client, test signed PUT with automatic Content-Length, the 100 MB boundary, oversized bodies, task quota, duplicate/lost acknowledgements, concurrent reservations and resumed uploads. Verify original gallery/camera provenance and arrival checks remain enforced.
5. Retain monitoring/restore evidence and run the full release acceptance checklist. Local mocked tests and memory measurements do not establish live permissions, provider settlement, R2 behavior or deployed streaming support.
