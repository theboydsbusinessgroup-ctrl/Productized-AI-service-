from app.store import set_store_for_tests
from tests.test_payment_flow import FakeStore, client, configure_payment, signed_webhook


class RefundStore(FakeStore):
    def __init__(self):
        super().__init__(); self.known = {'pi_known'}; self.refunds = []
    def log_event(self, *a, **k): pass
    def is_known_payment_intent(self, pi): return pi in self.known
    def record_refund(self, pi, charge, cents, event_id):
        if any(r[3] == event_id for r in self.refunds): return False
        self.refunds.append((pi, charge, cents, event_id)); return True


def refund_event(pi, eid='evt_r1'):
    return {'id': eid, 'type': 'charge.refunded', 'data': {'object': {'id': 'ch_1', 'payment_intent': pi, 'amount_refunded': 4900}}}


def test_refund_for_this_product_is_recorded_once(monkeypatch):
    store = RefundStore(); set_store_for_tests(store); configure_payment(monkeypatch)
    body, headers = signed_webhook(refund_event('pi_known'), 'whsec_test_secret')
    assert client.post('/webhooks/stripe', content=body, headers=headers).json()['refund_recorded'] is True
    client.post('/webhooks/stripe', content=body, headers=headers)
    assert store.refunds == [('pi_known', 'ch_1', 4900, 'evt_r1')]


def test_refund_for_other_products_is_ignored(monkeypatch):
    store = RefundStore(); set_store_for_tests(store); configure_payment(monkeypatch)
    body, headers = signed_webhook(refund_event('pi_other'), 'whsec_test_secret')
    assert client.post('/webhooks/stripe', content=body, headers=headers).json()['reason'] == 'not_this_product'
    assert store.refunds == []


def test_refund_backfill_requires_token(monkeypatch):
    store = RefundStore(); set_store_for_tests(store); monkeypatch.setenv('TEST_EMAIL_TOKEN', 'tok')
    payload = {'payment_intent': 'pi_known', 'charge': 'ch_test1', 'amount_refunded_cents': 4900, 'refund_id': 're_test1'}
    assert client.post('/internal/refund-record', json=payload).status_code == 401
    assert client.post('/internal/refund-record', json=payload, headers={'x-test-token': 'tok'}).json() == {'recorded': True}
    assert store.refunds[0][3] == 'backfill:re_test1'
