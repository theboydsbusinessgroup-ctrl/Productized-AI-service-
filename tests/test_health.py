from fastapi.testclient import TestClient

from app.main import app
from app.store import set_store_for_tests

client=TestClient(app)

class HealthStore:
    def __init__(self,reachable=True): self.reachable=reachable
    def healthcheck(self): return self.reachable

def setup_function(): set_store_for_tests(HealthStore())


def configure_payment(monkeypatch):
    monkeypatch.setenv('DATABASE_URL','postgresql://configured')
    monkeypatch.setenv('STRIPE_PAYMENT_LINK_URL','https://buy.stripe.com/test')
    monkeypatch.setenv('STRIPE_PAYMENT_LINK_ID','plink_test_123')
    monkeypatch.setenv('STRIPE_WEBHOOK_SECRET','whsec_test_secret')


def test_health_reports_ready_only_when_payment_is_configured(monkeypatch):
    configure_payment(monkeypatch)
    data=client.get('/health').json()
    assert data['status']=='ok'
    assert data['persistent_store'] is True
    assert data['instant_fulfillment'] is True
    assert data['version']=='0.9.0'
    assert data['buyer_email_configured'] is False
    assert data['payment_gate'] is True
    assert data['database_reachable'] is True
    assert all(data['payment_configuration'].values())


def test_health_fails_payment_gate_when_database_is_unreachable(monkeypatch):
    configure_payment(monkeypatch)
    set_store_for_tests(HealthStore(reachable=False))
    data=client.get('/health').json()
    assert data['status']=='ok'
    assert data['payment_gate'] is False
    assert data['database_reachable'] is False
    assert all(data['payment_configuration'].values())


def test_health_fails_payment_gate_when_webhook_secret_is_missing(monkeypatch):
    configure_payment(monkeypatch)
    monkeypatch.delenv('STRIPE_WEBHOOK_SECRET')
    data=client.get('/health').json()
    assert data['status']=='ok'
    assert data['payment_gate'] is False
    assert data['payment_configuration']['STRIPE_WEBHOOK_SECRET'] is False


def test_offer():
    assert client.get('/offer').json()['price_usd']==49
