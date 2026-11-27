from app import mailer
from app.operations import process_fulfillment
from app.store import set_store_for_tests
from tests.test_payment_flow import FakeStore, client, configure_payment, paid_session, signed_webhook


def test_mailer_skips_without_smtp_settings(monkeypatch):
    for name in mailer.SETTING_NAMES:
        monkeypatch.delenv(name, raising=False)
    assert mailer.configured() is False
    assert mailer.send_delivery_ready('buyer@example.com', 'ord_1', 'tok') is False


def test_paid_webhook_emails_the_stripe_checkout_email(monkeypatch):
    store = FakeStore(); store.log_event = lambda *a, **k: None; set_store_for_tests(store)
    configure_payment(monkeypatch)
    sent = []
    monkeypatch.setattr(mailer, 'send_payment_confirmed', lambda to, sid: sent.append((to, sid)) or True)
    store.create_order('ord_mail', 'form@example.com', 49, 'CHECKOUT_PENDING')
    event = paid_session('ord_mail', customer_details={'email': 'stripe@example.com'})
    body, headers = signed_webhook(event, 'whsec_test_secret')
    assert client.post('/webhooks/stripe', content=body, headers=headers).status_code == 200
    assert sent == [('stripe@example.com', 'cs_test_123')]
    # A retried webhook does not send a second email.
    assert client.post('/webhooks/stripe', content=body, headers=headers).status_code == 200
    assert len(sent) == 1


def test_fulfillment_emails_the_download_link_once(monkeypatch):
    store = FakeStore(); store.log_event = lambda *a, **k: None; set_store_for_tests(store)
    sent = []
    monkeypatch.setattr(mailer, 'send_delivery_ready', lambda to, oid, tok: sent.append((to, oid, tok)) or True)
    store.create_order('ord_dl', 'buyer@example.com', 49, 'CHECKOUT_PENDING')
    store.mark_paid('ord_dl', 'cs_test_dl', 'tok_dl')
    store.enqueue_fulfillment('ord_dl', {'business_name': 'Acme', 'industry': 'plumbing'})
    assert process_fulfillment(store) is True
    assert sent == [('buyer@example.com', 'ord_dl', 'tok_dl')]
    assert process_fulfillment(store) is False
    assert len(sent) == 1


def test_mail_failure_never_blocks_delivery(monkeypatch):
    store = FakeStore(); store.log_event = lambda *a, **k: None; set_store_for_tests(store)
    def boom(*a): raise RuntimeError('smtp down')
    monkeypatch.setattr(mailer, 'send_delivery_ready', boom)
    store.create_order('ord_x', 'buyer@example.com', 49, 'CHECKOUT_PENDING')
    store.mark_paid('ord_x', 'cs_test_x', 'tok_x')
    store.enqueue_fulfillment('ord_x', {'business_name': 'Acme', 'industry': 'plumbing'})
    assert process_fulfillment(store) is True
    assert store.get_order('ord_x')['state'] == 'DELIVERY_READY'


def test_test_email_endpoint_requires_token(monkeypatch):
    monkeypatch.setenv('TEST_EMAIL_TOKEN', 'tok')
    assert client.post('/internal/test-email', json={'to': 'a@example.com'}).status_code == 401
    monkeypatch.setattr(mailer, 'send_test', lambda to: None)
    r = client.post('/internal/test-email', json={'to': 'a@example.com'}, headers={'x-test-token': 'tok'})
    assert r.json() == {'sent': True, 'reason': None}


def test_html_part_links_urls():
    out = mailer._as_html("Hello there.\n\nhttps://example.com/x?a=1&b=2\n\nBye")
    assert '<a href="https://example.com/x?a=1&amp;b=2">' in out and out.count('<p>') == 3
