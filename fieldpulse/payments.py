"""Native quotations, verified payments and dispatch authority; production behavior is authoritative."""
import json
import hashlib
import secrets
from urllib.parse import urlencode, quote as urlquote
import frappe
import requests
from frappe.utils import getdate, now_datetime
from fieldpulse.payment_rules import money, instalments, checkout_url, verified_status, quotation_totals, PAYMENT_TERMS, checkout_billing_address, full_kes_settlement
from fieldpulse.quotation_pricing import USD_PRICING, item_price, project_services


class ProviderRejection(ValueError):
    """Only fixed categories and bounded status codes escape provider responses."""
    def __init__(self, payload, http_status):
        self.http_status = http_status if type(http_status) is int and 100 <= http_status <= 599 else None
        self.diagnostic = _provider_rejection_diagnostic(payload, http_status)
        # Only an explicit notification validation rejection without an order
        # permits retry. HTTP/server errors and partial orders remain uncertain.
        self.order_rejected = (http_status == 200 and isinstance(payload, dict)
            and str(payload.get('status')) in ('400', '500')
            and isinstance(payload.get('error'), dict)
            and not payload.get('order_tracking_id') and not payload.get('redirect_url')
            and self.diagnostic.endswith('Reason category: NOTIFICATION'))
        super().__init__('Pesapal could not complete this action')


def _provider_rejection_diagnostic(payload, http_status):
    def status(value):
        return str(value) if str(value) in {str(n) for n in range(100, 600)} else 'unknown'

    payload = payload if isinstance(payload, dict) else {}
    error = payload.get('error')
    error = error if isinstance(error, dict) else {}
    # Inspect in memory only. Never retain provider messages, bodies, URLs or codes
    # of unknown format: they may contain customer data or credentials.
    text = ' '.join(value[:2000].lower() for value in
        (error.get('error_type'), error.get('message'), payload.get('message'))
        if isinstance(value, str))
    reason = 'UNCLASSIFIED'
    for category, terms in (
        ('NOTIFICATION', ('notification', 'ipn')),
        ('DUPLICATE', ('duplicate', 'already exists')),
        ('AUTHENTICATION', ('unauthorized', 'unauthorised', 'authentication', 'token', 'credentials')),
        ('TRACKING_ID', ('tracking', 'order not found', 'transaction not found', 'invalid order', 'invalid transaction')),
        ('PROVIDER_ERROR', ('internal server', 'internal error', 'service unavailable', 'system error')),
        ('CURRENCY', ('currency',)),
        ('AMOUNT', ('amount',)),
        ('BILLING_ADDRESS', ('email', 'phone', 'billing address', 'first name', 'first_name',
                             'firstname', 'middle name', 'middle_name', 'middlename',
                             'last name', 'last_name', 'lastname', 'address line',
                             'line 1 address', 'line 2 address', 'postal code', 'zip code')),
        ('CALLBACK', ('callback', 'callback_url')),
    ):
        if any(term in text for term in terms):
            reason = category
            break
    return f'HTTP: {status(http_status)}\nProvider status: {status(payload.get("status"))}\nReason category: {reason}'


def roles(user=None):
    return frappe.get_roles(user or frappe.session.user)

def _provider(path, body=None, params=None, interactive=False):
    environment, _, key, secret, _, base = _config()
    cache_key = f'dd:pesapal:token:{environment}'
    token = frappe.cache.get_value(cache_key)
    if not token:
        response = requests.post(base + '/Auth/RequestToken', json={'consumer_key': key, 'consumer_secret': secret}, timeout=(3, 7) if interactive else 20)
        response.raise_for_status()
        data = response.json()
        if str(data.get('status')) != '200' or not data.get('token'):
            frappe.throw('Pesapal authentication failed')
        token = data['token']
        from datetime import datetime, timezone
        expires = datetime.fromisoformat(data['expiryDate'].replace('Z', '+00:00'))
        ttl = max(1, min(240, int((expires - datetime.now(timezone.utc)).total_seconds()) - 30))
        frappe.cache.set_value(cache_key, token, expires_in_sec=ttl)
    response = requests.request('POST' if body is not None else 'GET', base + path, json=body, params=params, headers={'Authorization': f'Bearer {token}', 'Accept': 'application/json'}, timeout=(3, 10) if interactive else 25)
    if response.status_code == 401:
        frappe.cache.delete_value(cache_key)
    # Parse rejected JSON before raise_for_status discards its diagnostic context.
    try:
        data = response.json()
    except ValueError:
        response.raise_for_status()
        raise ProviderRejection(None, response.status_code) from None
    if not isinstance(data, dict) or str(data.get('status')) != '200':
        raise ProviderRejection(data, response.status_code)
    response.raise_for_status()
    return data

def _config():
    settings = frappe.get_doc('DD Payment Settings')
    if not settings.enabled:
        frappe.throw('Payment checkout is not enabled yet')
    environment = settings.environment
    if environment not in ['sandbox', 'live']:
        frappe.throw('Select sandbox or live')
    origin = (settings.customer_origin or '').rstrip('/')
    local_return = environment == 'sandbox' and settings.allow_local_return and (origin in ['http://localhost:3000', 'http://127.0.0.1:3000'])
    if not local_return and (not origin.startswith('https://') or '/' in origin[8:] or '@' in origin or ('?' in origin) or ('#' in origin)):
        frappe.throw('Configure the HTTPS website origin in DD Payment Settings')
    key = settings.get_password(environment + '_consumer_key', raise_exception=False)
    secret = settings.get_password(environment + '_consumer_secret', raise_exception=False)
    if not key or not secret:
        frappe.throw('Configure Pesapal credentials in DD Payment Settings')
    notification = settings.get(environment + '_ipn_id')
    base = 'https://cybqa.pesapal.com/pesapalv3/api' if environment == 'sandbox' else 'https://pay.pesapal.com/v3/api'
    return (environment, origin, key, secret, notification, base)

def csrf():
    staff = 'System Manager' in roles() or 'Field Operations Coordinator' in roles()
    account = frappe.session.user if staff else _customer()
    doctype = 'User' if staff else 'DD Customer Account'
    token = secrets.token_hex(24)
    frappe.db.set_value(doctype, account, {'portal_csrf_hash': hashlib.sha256(token.encode()).hexdigest(), 'portal_csrf_expires': frappe.utils.add_to_date(now_datetime(), minutes=10)})
    frappe.db.commit()
    return {'csrf_token': frappe.sessions.get_csrf_token(), 'mutation_token': token}

def mutation_proof():
    staff = 'System Manager' in roles() or 'Field Operations Coordinator' in roles()
    account = frappe.get_doc('User', frappe.session.user) if staff else frappe.get_doc('DD Customer Account', _customer())
    token = frappe.form_dict.get('portal_csrf_token')
    if not isinstance(token, str) or len(token) != 48 or hashlib.sha256(token.encode()).hexdigest() != account.portal_csrf_hash or (not account.portal_csrf_expires) or (frappe.utils.get_datetime(account.portal_csrf_expires) < now_datetime()):
        frappe.throw('Refresh your account session before making changes', frappe.PermissionError)

def register_ipn():
    if 'System Manager' not in frappe.get_roles():
        frappe.throw('Not permitted', frappe.PermissionError)
    url = 'https://thenetwork.frappe.cloud/api/method/dd_payment_ipn'
    result = _provider('/URLSetup/RegisterIPN', {'url': url, 'ipn_notification_type': 'GET'})
    if not result.get('ipn_id'):
        frappe.throw('Pesapal did not return a notification ID')
    environment = _config()[0]
    frappe.db.set_value('DD Payment Settings', 'DD Payment Settings', environment + '_ipn_id', result['ipn_id'])
    return {'success': True, 'ipn_id': result['ipn_id'], 'url': url}

def _lock(doctype, name):
    frappe.db.sql(f'SELECT name FROM `tab{doctype}` WHERE name=%s FOR UPDATE', (name,))

def _customer():
    user = frappe.session.user
    if user == 'Guest' or not frappe.db.get_value('User', user, 'enabled'):
        frappe.throw('Please sign in', frappe.PermissionError)
    account = frappe.db.get_value('DD Customer Account', {'user': user, 'email_verified': 1}, 'name')
    if not account or 'DD Customer' not in frappe.get_roles(user):
        frappe.throw('Verified customer account required', frappe.PermissionError)
    from fieldpulse.beta_access import require_access
    require_access(account)
    return account

def _owned(reference):
    account = _customer()
    if not frappe.db.exists('Diaspora Request', {'name': reference, 'dd_customer_account': account}):
        frappe.throw('Request not found', frappe.PermissionError)
    return frappe.get_doc('Diaspora Request', reference)

@frappe.whitelist()
def quotation_services(project):
    frappe.has_permission('DD Quotation', ptype='create', throw=True)
    field = frappe.get_doc("Field Request", project)
    field.check_permission("read")
    request = frappe.get_doc("Diaspora Request", field.diaspora_request)
    request.check_permission("read")
    return project_services(field, request)


def validate_quote(doc, method=None):
    previous = doc.get_doc_before_save()
    if previous and previous.status != 'Draft':
        frappe.throw('Issued quotations are locked; prepare a new quotation for changed scope')
    if doc.status not in ('Draft', 'Issued'):
        frappe.throw('Quotation status is managed by the payment service')
    if doc.get('accepted_by') or doc.get('accepted_at'):
        frappe.throw('Acceptance is recorded only through customer approval')
    request = frappe.get_doc('Diaspora Request', doc.request)
    request.check_permission('read')
    _lock('Diaspora Request', request.name)
    if request.get('assessment_status') == 'out_of_scope' or request.get('category') == 'out_of_scope':
        frappe.throw('Cannot create or issue a quotation for an out-of-scope request')
    sequence_value_1 = (request.full_name, request.email)
    doc.customer_name = sequence_value_1[0]
    doc.customer_email = sequence_value_1[1]
    pricing_mode = doc.get('pricing_mode')
    if doc.currency not in (None, '', 'USD') and pricing_mode != USD_PRICING:
        frappe.throw('Select current USD pricing explicitly before repricing this draft')
    if pricing_mode not in (None, '', 'Live - USD 100 per project', USD_PRICING):
        frappe.throw('Select current USD pricing before saving or issuing this quotation')
    doc.pricing_mode = USD_PRICING
    doc.currency, inclusive = 'USD', 0
    if not doc.items or getdate(doc.valid_until) < getdate() or getdate(doc.valid_until) < getdate(doc.quotation_date):
        frappe.throw('Add projects and set Valid until to today or later, on or after the quotation date')
    sequence_value_2 = (set(), money(0))
    seen = sequence_value_2[0]
    total = sequence_value_2[1]
    deadlines = []
    for item in doc.items:
        field = frappe.get_doc('Field Request', item.field_request)
        if field.diaspora_request != doc.request or field.name in seen:
            frappe.throw('Include each quoted project once, from this request')
        item.agreed_work_deadline = field.get("deadline")
        if item.agreed_work_deadline:
            deadlines.append(getdate(item.agreed_work_deadline))
        seen.add(field.name)
        count = item.get('planned_scouts')
        if isinstance(count, bool) or not count or float(count) != int(count) or (not 1 <= int(count) <= 20):
            frappe.throw('Enter a planned scout count from 1 to 20 for every project')
        item.quantity = 1
        try:
            item.service_description, rate = item_price(item, field, request)
        except ValueError as exc:
            frappe.throw(f'{field.name}: {exc}')
        item.rate = float(rate)
        item.project_title = field.project_title or field.request_type
        item.description = (field.field_brief or "").strip()
        if not item.description:
            frappe.throw('Confirm the linked project brief before creating its quotation')
        item.amount = float(money(money(item.rate) * money(item.quantity)))
        total += money(item.amount)
    _check_project_quotation_conflicts(doc.request, seen, doc.name)
    doc.agreed_completion_date = max(deadlines) if deadlines and len(deadlines) == len(doc.items) else None
    doc.tax_inclusive = inclusive
    doc.terms = PAYMENT_TERMS
    try:
        # Canonicalize old percentage drafts without changing their discount.
        discount_type = doc.get('discount_type') or 'Fixed amount'
        value = money(doc.get('discount_value') or 0)
        if discount_type == 'Percentage':
            if value > 100:
                raise ValueError('Percentages must be between 0 and 100')
            value = money(total * value / 100)
        elif discount_type == 'None' and value:
            raise ValueError('Select a discount type before entering a discount')
        elif discount_type not in ('None', 'Fixed amount'):
            raise ValueError('Choose a valid discount type')
        student_discount = money(doc.get('student_discount') or 0)
        if student_discount and not doc.get('is_student'):
            frappe.throw('Select Is a student? before entering a student discount')
        totals = quotation_totals(total, 'Fixed amount', value + student_discount,
            doc.get('vat_rate'), bool(inclusive))
        doc.discount_type = 'Fixed amount'
        doc.discount_value = float(value)
        doc.discount_percentage = float(money((value + student_discount) * 100 / total)) if total else 0
    except ValueError as exc:
        frappe.throw(str(exc))
    for key, value in totals.items():
        setattr(doc, key, float(value))
    total = totals['total']
    sequence_value_3 = instalments(total)
    deposit = sequence_value_3[0]
    balance = sequence_value_3[1]
    sequence_value_4 = (float(total), float(deposit), float(balance))
    doc.total = sequence_value_4[0]
    doc.deposit_amount = sequence_value_4[1]
    doc.balance_amount = sequence_value_4[2]
    doc.deposit_percent = 50
    doc.version = 1

def _check_project_quotation_conflicts(reference, projects, excluding=None):
    # Call under the request lock so concurrent issues cannot reserve the same project.
    quotes = frappe.get_all('DD Quotation', filters={'request': reference,
        'status': ['in', ['Issued', 'Accepted']], 'name': ['!=', excluding or '']}, pluck='name')
    if not quotes:
        return
    conflicts = frappe.get_all('DD Quotation Item', filters={'parent': ['in', quotes],
        'parenttype': 'DD Quotation', 'parentfield': 'items',
        'field_request': ['in', sorted(projects)]}, fields=['parent', 'field_request'])
    if conflicts:
        conflict = conflicts[0]
        frappe.throw(f'Project {conflict.field_request} already has an issued or accepted quotation ({conflict.parent}). '
            'Withdraw its unaccepted quotation before replacing it; accepted or paid projects cannot be quoted again.')


def _quote(reference, quotation=None, project=None):
    filters = {'request': reference, 'status': ['in', ['Issued', 'Accepted']]}
    if quotation:
        filters['name'] = quotation
    if project:
        parents = frappe.get_all('DD Quotation Item', filters={'field_request': project,
            'parenttype': 'DD Quotation', 'parentfield': 'items'}, pluck='parent')
        if not parents:
            return None
        filters['name'] = ['in', parents]
    name = frappe.db.get_value('DD Quotation', filters, 'name', order_by='creation desc')
    return frappe.get_doc('DD Quotation', name) if name else None

def _obligations(quote):
    return frappe.get_all('DD Payment', filters={'quotation': quote.name}, fields=['name', 'request', 'quotation', 'kind', 'amount', 'currency', 'status', 'paid_attempt', 'paid_at'], order_by='creation asc')


def _full_kes_checkout(payment, quote, payments):
    if (payment.currency != 'KES' or payment.kind != 'deposit'
            or payment.status not in ('Unpaid', 'Reversed') or quote.status != 'Accepted' or len(payments) != 2):
        return None
    balances = [p for p in payments if p.kind == 'balance' and p.status in ('Unpaid', 'Reversed')
                and p.currency == 'KES' and p.request == payment.request
                and p.quotation == payment.quotation]
    if len(balances) == 1 and any(p.name == payment.name and p.kind == 'deposit' for p in payments) and full_kes_settlement(payment.amount, balances[0].amount, quote.total, quote.total):
        return money(quote.total)
    return None


def _billing(request, quotation=None):
    quote = _quote(request.name, quotation=quotation)
    if not quote:
        return {'quote': None, 'payments': [], 'documents': []}
    projects = []
    for item in quote.items:
        scouts = frappe.get_all('Field Task', filters={'field_request': item.field_request, 'status': ['not in', ['Cancelled', 'Rejected']]}, pluck='scout_profile')
        projects.append({'project': item.field_request, 'title': item.project_title, 'scope': item.description, 'planned_scouts': item.get('planned_scouts'), 'assigned_scouts': len(set(scouts)), 'amount': float(item.amount)})
    payments = _obligations(quote)
    deposit_paid = any((p.kind == 'deposit' and p.status == 'Paid' for p in payments))
    for payment in payments:
        full_amount = _full_kes_checkout(payment, quote, payments)
        if full_amount is not None:
            payment.checkout_amount = float(full_amount)
            payment.checkout_covers_balance = True
        payment.amount = float(payment.amount)
        payment.pending_confirmation = payment.status != 'Paid' and bool(frappe.db.exists('DD Payment Attempt', {'payment': payment.name, 'status': ['in', ['Creating', 'Pending', 'Review']]}))
        payment.can_pay = not payment.pending_confirmation and quote.status == 'Accepted' and payment.status != 'Paid' and (payment.kind == 'deposit' or (deposit_paid and request.status == 'Completed' and bool(frappe.db.exists('DD Service Report', {'request': request.name, 'status': 'Approved'}))))
    from fieldpulse.payment_receipts import receipt_document
    documents = [document for payment in payments if (document := receipt_document(payment, request.name))]
    return {'quote': {'name': quote.name, 'version': quote.get('version') or 1, 'status': quote.status, 'currency': quote.currency, 'total': float(quote.total), 'subtotal': quote.get('subtotal'), 'discount_amount': quote.get('discount_amount'), 'discount_type': quote.get('discount_type'), 'discount_value': quote.get('discount_value'), 'vat_rate': quote.get('vat_rate'), 'vat_amount': quote.get('vat_amount'), 'taxable_amount': quote.get('taxable_amount'), 'tax_inclusive': quote.get('tax_inclusive'), 'download_url': '/api/customer/requests/' + urlquote(request.name, safe='') + '/quote?quote=' + urlquote(quote.name, safe=''), 'deposit_amount': quote.get('deposit_amount'), 'balance_amount': quote.get('balance_amount'), 'valid_until': quote.valid_until, 'terms': PAYMENT_TERMS, 'scope': '\n'.join((item.description for item in quote.items)), 'projects': projects, 'can_accept': quote.status == 'Issued' and bool(quote.get('deposit_amount')) and (getdate(quote.valid_until) >= getdate())}, 'payments': payments, 'documents': documents}

def _request_billing(request):
    names = frappe.get_all('DD Quotation', filters={'request': request.name,
        'status': ['in', ['Issued', 'Accepted']]}, pluck='name', order_by='creation desc')
    quotations = [_billing(request, quotation=name) for name in names]
    # A coordinator may withdraw an unaccepted quote while billing is being read.
    quotations = [entry for entry in quotations if entry['quote']]
    # Preserve the singular response for existing website clients during rollout.
    result = dict(quotations[0]) if quotations else {'quote': None, 'payments': [], 'documents': []}
    result['quotations'] = quotations
    return result


def billing(reference=None):
    if reference:
        return {'billing': _request_billing(_owned(reference))}
    account = _customer()
    requests_ = frappe.get_all('Diaspora Request', filters={'dd_customer_account': account}, fields=['name', 'summary'], limit_page_length=200)
    return {'requests': [{'name': row.name, 'title': row.summary, 'billing': _request_billing(frappe.get_doc('Diaspora Request', row.name))} for row in requests_]}

def accept_quote(reference, quote, version, submission_id):
    request = _owned(reference)
    _lock('Diaspora Request', request.name)
    current = _quote(reference, quotation=quote)
    if not current or current.name != quote or str(current.get('version') or 1) != str(version):
        frappe.throw('This quotation has changed')
    if current.status == 'Accepted':
        return {'success': True}
    if getdate(current.valid_until) < getdate() or not current.get('deposit_amount'):
        frappe.throw('This quotation needs to be reissued before acceptance')
    if not isinstance(submission_id, str) or not 1 <= len(submission_id) <= 100:
        frappe.throw('Invalid acceptance reference')
    frappe.db.set_value('DD Quotation', current.name, {'status': 'Accepted', 'accepted_by': frappe.session.user, 'accepted_at': now_datetime(), 'acceptance_reference': submission_id})
    for sequence_item_1 in zip(('deposit', 'balance'), instalments(current.total)):
        kind = sequence_item_1[0]
        amount = sequence_item_1[1]
        frappe.get_doc({'doctype': 'DD Payment', 'request': reference, 'quotation': current.name, 'kind': kind, 'amount': float(amount), 'currency': current.currency, 'status': 'Unpaid'}).insert(ignore_permissions=True)
    return {'success': True}

def checkout(reference, payment, submission_id, return_origin=None):
    if getattr(frappe,'conf',{}).get('dd_finance_enabled') in (True,1,'1'):
        from fieldpulse.finance import assert_customer_open
        assert_customer_open(reference)
    request = _owned(reference)
    _lock('Diaspora Request', request.name)
    obligation = frappe.get_doc('DD Payment', payment)
    quote = _quote(reference, quotation=obligation.quotation)
    if not quote or quote.status != 'Accepted' or obligation.request != reference or (obligation.quotation != quote.name):
        frappe.throw('Payment does not belong to the accepted quotation', frappe.PermissionError)
    if obligation.status == 'Paid':
        frappe.throw('This payment is already complete')
    if obligation.kind == 'balance' and (request.status != 'Completed' or not frappe.db.exists('DD Service Report', {'request': request.name, 'status': 'Approved'}) or not frappe.db.exists('DD Payment', {'quotation': quote.name, 'kind': 'deposit', 'status': 'Paid'})):
        frappe.throw('The balance is payable after completion, approved report publication and verified deposit')
    sequence_value_1 = _config()
    environment = sequence_value_1[0]
    origin = sequence_value_1[1]
    dd = sequence_value_1[2]
    dd = sequence_value_1[3]
    notification = sequence_value_1[4]
    dd = sequence_value_1[5]
    if return_origin and return_origin != origin:
        if environment != 'sandbox' or return_origin not in ('http://localhost:3000', 'http://127.0.0.1:3000') or (not frappe.db.get_single_value('DD Payment Settings', 'allow_local_return')):
            frappe.throw('Checkout return origin is not authorised')
        origin = return_origin
    if obligation.currency not in ([value.strip() for value in (frappe.db.get_single_value('DD Payment Settings', 'enabled_currencies') or 'KES').split(',')] or ['KES']):
        frappe.throw('This currency has not been enabled for checkout')
    if not notification:
        frappe.throw('Register the Pesapal notification endpoint first')
    if not isinstance(submission_id, str) or not 1 <= len(submission_id) <= 100:
        frappe.throw('Invalid checkout reference')
    active = frappe.db.get_value('DD Payment Attempt', {'payment': payment, 'status': ['in', ['Creating', 'Pending', 'Review']]}, 'name')
    if active:
        attempt = frappe.get_doc('DD Payment Attempt', active)
        if attempt.environment != environment or not attempt.checkout_url:
            frappe.throw('An earlier checkout is being reconciled. Please contact support before retrying')
        return {'checkout_url': checkout_url(attempt.checkout_url, environment)}
    full_amount = _full_kes_checkout(obligation, quote, _obligations(quote)) if obligation.currency == 'KES' and money(obligation.amount) % 1 else None
    checkout_amount = full_amount if full_amount is not None else money(obligation.amount)
    merchant_reference = 'DD-' + secrets.token_hex(16)
    attempt = frappe.get_doc({'doctype': 'DD Payment Attempt', 'payment': payment, 'merchant_reference': merchant_reference, 'environment': environment, 'amount': float(checkout_amount), 'currency': obligation.currency, 'status': 'Creating', 'submission_id': submission_id}).insert(ignore_permissions=True)
    frappe.db.commit()
    stage = 'provider_order'
    try:
        result = _provider('/Transactions/SubmitOrderRequest', {'id': merchant_reference, 'currency': obligation.currency, 'amount': float(checkout_amount), 'description': f'Diaspora Desk {"deposit and balance" if full_amount is not None else obligation.kind}', 'notification_id': notification, 'callback_url': origin + '/dashboard/billing?' + urlencode({'payment_return': '1', 'request': reference}), 'billing_address': checkout_billing_address(frappe.session.user, environment)})
        stage = 'provider_response'
        if result.get('merchant_reference') != merchant_reference or not result.get('order_tracking_id'):
            raise ValueError('Unexpected provider order')
        url = checkout_url(result.get('redirect_url'), environment)
        stage = 'save_attempt'
        _lock('DD Payment Attempt', attempt.name)
        attempt.reload()
        if attempt.tracking_id and attempt.tracking_id != result['order_tracking_id']:
            raise ValueError('Provider tracking conflict')
        frappe.db.set_value('DD Payment Attempt', attempt.name, {'tracking_id': result['order_tracking_id'], 'checkout_url': url, 'status': attempt.status if attempt.status in ('Paid', 'Reversed', 'Failed') else 'Pending'})
        return {'checkout_url': url}
    except Exception as error:
        # Discard partial response writes; retain the committed attempt for review.
        frappe.db.rollback()
        code = _reconciliation_failure_code(error)
        if code == 'VERIFICATION_FAILED':
            code = 'CHECKOUT_FAILED'
        _lock('DD Payment Attempt', attempt.name)
        attempt.reload()
        rejected = (stage == 'provider_order' and isinstance(error, ProviderRejection)
                    and error.order_rejected and not attempt.tracking_id
                    and not attempt.checkout_url)
        if rejected:
            code = 'CHECKOUT_NOTIFICATION_REJECTED'
        if attempt.status not in ('Paid', 'Reversed'):
            frappe.db.set_value('DD Payment Attempt', attempt.name, {
                'status': 'Failed' if rejected else 'Review', 'reconcile_error_code': code,
                'reconcile_failed_at': now_datetime(),
            })
        # Persist before raising: the HTTP request will roll back on frappe.throw.
        # Never log exception text, provider payloads, checkout URLs or credentials.
        frappe.log_error(title='Pesapal checkout failed',
            message=f'Payment attempt: {attempt.name}\nStage: {stage}\nCode: {code}' + (f'\n{error.diagnostic}' if isinstance(error, ProviderRejection) else ''),
            reference_doctype='DD Payment Attempt', reference_name=attempt.name)
        frappe.db.commit()
        if rejected:
            frappe.throw('Payment checkout is temporarily unavailable. Please try again later')
        frappe.throw('Checkout needs reconciliation. Please contact support before retrying')



def _verify_full_kes_payment(attempt, data, tracking_id):
    """Allocate one verified receipt atomically under the request/payment locks."""
    payment = frappe.get_doc('DD Payment', attempt.payment)
    _lock('Diaspora Request', payment.request)
    # Checkout and all callbacks take this same request lock before payment locks.
    _lock('DD Payment', payment.name)
    _lock('DD Payment Attempt', attempt.name)
    payment.reload()
    attempt.reload()
    quote = frappe.get_doc('DD Quotation', payment.quotation)
    rows = _obligations(quote)
    balances = [p for p in rows if p.kind == 'balance' and p.name != payment.name]
    if len(rows) != 2 or len(balances) != 1 or not any(p.name == payment.name and p.kind == 'deposit' for p in rows):
        raise ValueError('Payment amount or currency mismatch')
    balance = frappe.get_doc('DD Payment', balances[0].name)
    _lock('DD Payment', balance.name)
    balance.reload()
    received = money(data.get('amount'))
    if (payment.kind != 'deposit' or payment.currency != 'KES' or balance.currency != 'KES'
            or attempt.currency != 'KES' or quote.currency != 'KES' or quote.status != 'Accepted'
            or quote.request != payment.request or balance.request != payment.request
            or balance.quotation != payment.quotation
            or not full_kes_settlement(payment.amount, balance.amount, quote.total, received)
            or money(attempt.amount) not in (money(payment.amount), received)):
        raise ValueError('Payment amount or currency mismatch')
    # Legacy orders requested 0.50 but M-Pesa collected 1.00. Only that
    # identified method may differ from the amount submitted to the provider.
    # Pesapal live identifies Kenyan M-Pesa receipts as MpesaKE. Keep an
    # explicit allowlist: arbitrary method names must not permit rounding.
    method = str(data.get('payment_method') or '').lower().replace('-', '').replace(' ', '')
    if money(attempt.amount) != received and method not in ('mpesa', 'mpesake'):
        raise ValueError('Payment amount or currency mismatch')
    state = verified_status(data, attempt.merchant_reference, received, 'KES')
    if attempt.tracking_id and attempt.tracking_id != tracking_id:
        raise ValueError('Payment reference mismatch')
    if attempt.get('balance_payment') and (attempt.balance_payment != balance.name
            or money(attempt.balance_allocated) != money(balance.amount)
            or money(attempt.received_amount) != received):
        raise ValueError('Payment amount or currency mismatch')
    if attempt.status == 'Reversed' and state != 'Reversed':
        return 'Reversed'
    if attempt.status in ('Paid', 'Reversed') and state in ('Pending', 'Failed'):
        return attempt.status
    if state in ('Pending', 'Failed'):
        # Status checks for a full-amount checkout must still release failed
        # card attempts. An incomplete payment never establishes an allocation.
        frappe.db.set_value('DD Payment Attempt', attempt.name, {
            'tracking_id': tracking_id, 'status': state, 'verified_at': now_datetime(),
            'reconcile_failures': 0, 'next_reconcile_at': None,
            'reconcile_error_code': None, 'reconcile_failed_at': None})
        return state
    for target in (payment, balance):
        if target.get('paid_attempt') and target.paid_attempt != attempt.name:
            # A confirmed reversal releases the obligation for a fresh payment.
            # Retain the previous attempt as immutable transaction history.
            if (target.status != 'Reversed' or frappe.db.get_value(
                    'DD Payment Attempt', target.paid_attempt, 'status') != 'Reversed'):
                raise ValueError('Payment already allocated to another attempt')
        if target.status == 'Paid' and target.get('paid_attempt') != attempt.name:
            raise ValueError('Payment already allocated to another attempt')
    if frappe.db.exists('DD Payment Attempt', {'payment': balance.name,
            'name': ['!=', attempt.name], 'status': ['in', ['Creating', 'Pending', 'Review', 'Paid']]}):
        raise ValueError('Payment already allocated to another attempt')
    if state == 'Reversed' and not attempt.get('balance_payment'):
        raise ValueError('Provider verification failed')
    now = now_datetime()
    frappe.db.set_value('DD Payment Attempt', attempt.name, {
        'tracking_id': tracking_id, 'status': state, 'confirmation_code': data.get('confirmation_code'),
        'verified_at': now, 'received_amount': float(received),
        'balance_payment': balance.name, 'balance_allocated': float(money(balance.amount)),
        'reconcile_failures': 0, 'next_reconcile_at': None,
        'reconcile_error_code': None, 'reconcile_failed_at': None})
    from fieldpulse.customer_notifications import queue_event
    notifications = []
    for target in (payment, balance):
        if state == 'Paid':
            if target.status == 'Paid' and target.get('paid_attempt') == attempt.name:
                continue
            values = {'status': 'Paid', 'paid_attempt': attempt.name, 'paid_at': now}
            frappe.db.set_value('DD Payment', target.name, values)
            target.update(values)
            notifications.append(target)
        elif target.get('paid_attempt') == attempt.name:
            frappe.db.set_value('DD Payment', target.name, 'status', 'Reversed')
    # Receipt validation requires both allocations to exist before either
    # notification is captured. Keep the writes and events in one transaction.
    for target in notifications:
        queue_event('payment', target)
    return state


def _verify(attempt_name, tracking_id=None, interactive=False):
    attempt = frappe.get_doc('DD Payment Attempt', attempt_name)
    tracking_id = tracking_id or attempt.tracking_id
    if not tracking_id:
        return
    if attempt.environment != _config()[0]:
        frappe.throw('Configure the original payment environment to reconcile this attempt')
    args = {'params': {'orderTrackingId': tracking_id}}
    if interactive:
        args['interactive'] = True
    data = _provider('/Transactions/GetTransactionStatus', **args)
    if attempt.get('balance_payment') or (attempt.currency == 'KES'
            and data.get('currency') == 'KES' and money(data.get('amount')) > money(attempt.amount)):
        return _verify_full_kes_payment(attempt, data, tracking_id)
    state = verified_status(data, attempt.merchant_reference, attempt.amount, attempt.currency)
    payment = frappe.get_doc('DD Payment', attempt.payment)
    _lock('Diaspora Request', payment.request)
    _lock('DD Payment', payment.name)
    attempt.reload()
    payment.reload()
    # A concurrent callback may have allocated a legacy half-shilling order
    # while this provider query was in flight. Recheck the locked record so
    # stale responses cannot bypass validation of both linked instalments.
    if attempt.get('balance_payment') or (payment.get('amount') is not None
            and money(attempt.amount) > money(payment.amount)):
        return _verify_full_kes_payment(attempt, data, tracking_id)
    if attempt.status == 'Paid' and state in ('Pending', 'Failed'):
        return 'Paid'
    frappe.db.set_value('DD Payment Attempt', attempt.name, {'tracking_id': tracking_id, 'status': state, 'confirmation_code': data.get('confirmation_code'), 'verified_at': now_datetime()})
    if state == 'Paid':
        if payment.status == 'Paid' and payment.get('paid_attempt') != attempt.name:
            frappe.db.set_value('DD Payment Attempt', attempt.name, 'status', 'Review')
            return 'Review'
        paid_values = {'status': 'Paid', 'paid_attempt': attempt.name, 'paid_at': now_datetime()}
        frappe.db.set_value('DD Payment', payment.name, paid_values)
        payment.update(paid_values)
        from fieldpulse.customer_notifications import queue_event
        queue_event('payment', payment)
    elif state == 'Reversed' and payment.get('paid_attempt') == attempt.name:
        frappe.db.set_value('DD Payment', payment.name, 'status', 'Reversed')
    return state

def ipn(OrderTrackingId=None, OrderMerchantReference=None, OrderNotificationType=None):
    if not isinstance(OrderTrackingId, str) or len(OrderTrackingId) > 100 or (not isinstance(OrderMerchantReference, str)) or (len(OrderMerchantReference) > 50):
        frappe.throw('Invalid notification')
    name = frappe.db.get_value('DD Payment Attempt', {'merchant_reference': OrderMerchantReference}, 'name')
    if not name:
        frappe.throw('Unknown payment')
    attempt = frappe.get_doc('DD Payment Attempt', name)
    if attempt.tracking_id and attempt.tracking_id != OrderTrackingId:
        frappe.throw('Payment reference mismatch')
    try:
        _verify(name, OrderTrackingId)
        frappe.db.commit()
    except Exception:
        frappe.db.rollback()
        frappe.response.update({'orderNotificationType': 'IPNCHANGE', 'orderTrackingId': OrderTrackingId, 'orderMerchantReference': OrderMerchantReference, 'status': 500})
        return
    frappe.response.update({'orderNotificationType': 'IPNCHANGE', 'orderTrackingId': OrderTrackingId, 'orderMerchantReference': OrderMerchantReference, 'status': 200})


def _recover_notification_rejection(attempt_name):
    """Recover legacy validation rejections using the bounded diagnostic audit.

    Missing tracking alone is never evidence of failure. Keep unknown outcomes
    blocked; only the exact old notification rejection can become retryable.
    """
    _lock('DD Payment Attempt', attempt_name)
    attempt = frappe.get_doc('DD Payment Attempt', attempt_name)
    if (attempt.status != 'Review' or attempt.tracking_id or attempt.checkout_url
            or attempt.reconcile_error_code != 'PROVIDER_REJECTED'):
        return False
    logs = frappe.get_all('Error Log', filters={
        'reference_doctype': 'DD Payment Attempt', 'reference_name': attempt_name,
        'method': 'Pesapal checkout failed'}, fields=['error'],
        order_by='creation desc', limit_page_length=1)
    if not logs:
        return False
    lines = (logs[0].get('error') or '').strip().splitlines()
    expected = [f'Payment attempt: {attempt_name}', 'Stage: provider_order',
                'Code: PROVIDER_REJECTED', 'HTTP: 200', 'Provider status: 500',
                'Reason category: NOTIFICATION']
    if lines != expected:
        return False
    frappe.db.set_value('DD Payment Attempt', attempt_name, {
        'status': 'Failed', 'reconcile_error_code': 'CHECKOUT_NOTIFICATION_REJECTED'})
    return True


def refresh(reference, payment=None):
    _owned(reference)
    if payment and (not isinstance(payment, str) or not frappe.db.exists('DD Payment', {'name': payment, 'request': reference})):
        frappe.throw('Payment does not belong to this request', frappe.PermissionError)
    environment = _config()[0]
    # One relevant attempt only. Never trust provider IDs, amount or currency
    # supplied by the browser. The scheduled reconciler handles all other work.
    payment_filter = ' AND p.name=%s' if payment else ''
    attempts = frappe.db.sql("""SELECT a.name, a.status, a.tracking_id
        FROM `tabDD Payment Attempt` a INNER JOIN `tabDD Payment` p ON a.payment=p.name
        WHERE p.request=%s AND a.environment=%s""" + payment_filter + " ORDER BY a.creation DESC, a.name DESC LIMIT 1",
        [reference, environment] + ([payment] if payment else []), as_dict=True)
    if not attempts:
        return {'success': True, 'pending': False}
    attempt = attempts[0]
    if attempt.status in ('Paid', 'Failed', 'Reversed'):
        return {'success': True, 'pending': False, 'status': attempt.status}
    if not attempt.tracking_id:
        if attempt.status == 'Review' and _recover_notification_rejection(attempt.name):
            return {'success': True, 'pending': False, 'status': 'Failed'}
        return {'success': True, 'pending': True}
    try:
        state = _verify(attempt.name, interactive=True)
    except Exception:
        # An unavailable provider or failed verification is uncertainty, never
        # permission to charge again. Do not overwrite financial evidence.
        frappe.db.rollback()
        return {'success': True, 'pending': True}
    return {'success': True, 'pending': state not in ('Paid', 'Failed', 'Reversed'), 'status': state}


def _reconciliation_failure_code(error):
    """Fixed operational codes only; never provider bodies, URLs or credentials."""
    if isinstance(error, ProviderRejection):
        return f'PROVIDER_HTTP_{error.http_status}' if error.http_status and error.http_status >= 400 else 'PROVIDER_REJECTED'
    if isinstance(error, requests.exceptions.Timeout):
        return 'PROVIDER_TIMEOUT'
    if isinstance(error, requests.exceptions.ConnectionError):
        return 'PROVIDER_CONNECTION'
    if isinstance(error, requests.exceptions.HTTPError):
        status = getattr(getattr(error, 'response', None), 'status_code', None)
        return f'PROVIDER_HTTP_{status}' if isinstance(status, int) and 400 <= status <= 599 else 'PROVIDER_HTTP_ERROR'
    return {
        'Configure Pesapal credentials in DD Payment Settings': 'CREDENTIALS_MISSING',
        'Pesapal authentication failed': 'PROVIDER_AUTHENTICATION',
        'Configure the HTTPS website origin in DD Payment Settings': 'RETURN_ORIGIN_INVALID',
        'Pesapal could not complete this action': 'PROVIDER_REJECTED',
        'Payment reference mismatch': 'REFERENCE_MISMATCH',
        'Payment amount or currency mismatch': 'AMOUNT_CURRENCY_MISMATCH',
        'Provider verification failed': 'PROVIDER_REJECTED',
        'Unknown provider payment state': 'UNVERIFIED_STATUS',
        'Missing payment confirmation': 'CONFIRMATION_MISSING',
        'Invalid amount': 'INVALID_PROVIDER_AMOUNT',
    }.get(str(error), 'VERIFICATION_FAILED')


def reconcile():
    # The scheduler may overlap across workers. Keep one bounded batch per site.
    lock = frappe.cache.lock(frappe.cache.make_key('dd:pesapal:reconcile'), timeout=7200)
    if not lock.acquire(blocking=False):
        return
    try:
        _reconcile_due()
    finally:
        lock.release()


def _reconcile_due():
    from datetime import timedelta
    settings = frappe.get_doc('DD Payment Settings')
    if not settings.enabled or settings.environment not in ('sandbox', 'live'):
        return
    now = now_datetime()
    # Filter before LIMIT, so waiting/old-environment attempts cannot starve due work.
    attempts = frappe.get_all('DD Payment Attempt',
        filters={'status': ['in', ['Pending', 'Review']], 'tracking_id': ['is', 'set'],
                 'environment': settings.environment},
        or_filters=[['next_reconcile_at', 'is', 'not set'], ['next_reconcile_at', '<=', now]],
        fields=['name', 'reconcile_failures', 'reconcile_error_code'],
        limit_page_length=100, order_by='modified asc')
    for row in attempts:
        try:
            _verify(row.name)
            frappe.db.set_value('DD Payment Attempt', row.name, {
                'reconcile_failures': 0, 'next_reconcile_at': None,
                'reconcile_error_code': None, 'reconcile_failed_at': None,
            })
            frappe.db.commit()
        except Exception as error:
            frappe.db.rollback()
            failures = min(int(row.reconcile_failures or 0) + 1, 1000000)
            delay_minutes = min(15 * (2 ** min(failures - 1, 7)), 1440)
            code = _reconciliation_failure_code(error)
            failed_at = now_datetime()
            # Only retry metadata changes here. Never mark a payment Paid/Failed,
            # discard tracking IDs, or commit partial verification after failure.
            frappe.db.set_value('DD Payment Attempt', row.name, {
                'reconcile_failures': failures,
                'next_reconcile_at': failed_at + timedelta(minutes=delay_minutes),
                'reconcile_error_code': code, 'reconcile_failed_at': failed_at,
            })
            frappe.db.commit()
            # Rejections retain bounded diagnostics on each scheduled retry, so
            # existing generic failures also acquire evidence after deployment.
            if failures == 1 or row.reconcile_error_code != code or isinstance(error, ProviderRejection):
                frappe.log_error(title='Pesapal reconciliation failed',
                    message=(f'Payment attempt: {row.name}\nStage: provider_status\nCode: {code}'
                        + (f'\n{error.diagnostic}' if isinstance(error, ProviderRejection) else '')
                        + f'\nAutomatic status-check retry in {delay_minutes} minutes. This does not charge the customer again. See retry details on DD Payment Attempt.'),
                    reference_doctype='DD Payment Attempt', reference_name=row.name,
                    defer_insert=True)


def require_deposit(doc, method=None):
    if not doc.field_request:
        return
    previous = doc.get_doc_before_save()
    entering = doc.is_new() or (previous and (previous.scout_profile != doc.scout_profile or previous.field_request != doc.field_request or (previous.status in ('Cancelled', 'Rejected') and doc.status not in ('Cancelled', 'Rejected'))))
    if not entering or doc.status in ('Cancelled', 'Rejected'):
        return
    reference = frappe.db.get_value('Field Request', doc.field_request, 'diaspora_request')
    if not reference:
        return
    _lock('Diaspora Request', reference)
    quote = _quote(reference, project=doc.field_request)
    if not quote or quote.status != 'Accepted' or (not frappe.db.exists('DD Payment', {'quotation': quote.name, 'kind': 'deposit', 'status': 'Paid'})):
        frappe.throw('Accept the quotation and verify the 50% deposit before assigning scouts')
    paid_attempt = frappe.db.get_value('DD Payment', {'quotation': quote.name, 'kind': 'deposit', 'status': 'Paid'}, 'paid_attempt')
    environment = frappe.db.get_value('DD Payment Attempt', paid_attempt, 'environment') if paid_attempt else None
    configured_environment = frappe.db.get_single_value('DD Payment Settings', 'environment')
    if configured_environment not in ('sandbox', 'live') or environment != configured_environment:
        frappe.throw('A verified deposit matching the current payment environment is required for dispatch')
    line = None
    for row in quote.items:
        if row.field_request == doc.field_request:
            line = row
            break
    if not line:
        frappe.throw('This project is not included in the paid quotation')
    # Owner temporarily disabled the quotation staffing cap; retain payment and scope checks.

def withdraw_quote(quote):
    document = frappe.get_doc('DD Quotation', quote)
    document.check_permission('write')
    _lock('Diaspora Request', document.request)
    document.reload()
    if document.status != 'Issued' or frappe.db.exists('DD Payment', {'quotation': document.name}):
        frappe.throw('Only an unaccepted quotation can be withdrawn; accepted work needs a reviewed amendment')
    frappe.db.set_value('DD Quotation', document.name, 'status', 'Withdrawn')
    return {'success': True}


@frappe.whitelist()
def download_quote(reference, quote=None):
    request = _owned(reference)
    quote = _quote(request.name, quotation=quote)
    if not quote:
        frappe.throw('Quotation is not available', frappe.DoesNotExistError)
    # Ownership is established above; customers need no general Desk print permission.
    template = frappe.get_doc('Print Format', 'Diaspora Desk Quotation')
    from fieldpulse.quotation_pdf import quotation_assets, render_quotation_pdf
    html = frappe.render_template(template.html, {'doc': quote, 'quotation_assets': quotation_assets()})
    content = render_quotation_pdf('<html><head><meta charset="utf-8"></head><body><div class="print-format">'
        + html + '</div></body></html>')
    frappe.response['type'] = 'download'
    frappe.response['filename'] = quote.name + '.pdf'
    frappe.response['filecontent'] = content
    frappe.response['display_content_as'] = 'attachment'
