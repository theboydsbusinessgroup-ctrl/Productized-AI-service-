"""Owner alerts for sales and for paid checkouts the app cannot deliver, plus /events limits."""
import json
import time

import pytest
import stripe
from fastapi.testclient import TestClient

from app import mailer
from app.main import MAX_SOURCE_CHARS, app
from app.store import set_store_for_tests

client = TestClient(app)
SECRET = "whsec_test_secret"
LINK = "plink_test_123"


class FakeStore:
    def __init__(self):
        self.orders = {}
        self.events = []

    def create_order(self, order_id, customer_email, amount_usd, state):
        row = {"order_id": order_id, "customer_email": customer_email, "amount_usd": amount_usd, "state": state,
               "intake_token": None, "stripe_session_id": None, "intake": None, "deliverable_text": None}
        self.orders[order_id] = row
        return row

    def get_order(self, order_id):
        return self.orders.get(order_id)

    def mark_paid(self, order_id, stripe_session_id, intake_token, event=None):
        row = self.orders.get(order_id)
        if not row or row["state"] != "CHECKOUT_PENDING":
            return None
        row.update(state="PAID", stripe_session_id=stripe_session_id, intake_token=intake_token)
        return row

    def log_event(self, event_type, order_id=None, source=None, metadata=None):
        self.events.append({"event_type": event_type, "order_id": order_id, "source": source, "metadata": metadata or {}})


@pytest.fixture
def store(monkeypatch):
    fake = FakeStore()
    set_store_for_tests(fake)
    monkeypatch.setenv("DATABASE_URL", "postgresql://configured")
    monkeypatch.setenv("STRIPE_PAYMENT_LINK_URL", "https://buy.stripe.com/test")
    monkeypatch.setenv("STRIPE_PAYMENT_LINK_ID", LINK)
    monkeypatch.setenv("STRIPE_WEBHOOK_SECRET", SECRET)
    return fake


@pytest.fixture
def alerts(monkeypatch):
    sent = {"sale": [], "unmatched": []}
    monkeypatch.setattr(mailer, "send_owner_sale", lambda *args: sent["sale"].append(args) or True)
    monkeypatch.setattr(mailer, "send_owner_unmatched_payment", lambda *args: sent["unmatched"].append(args) or True)
    monkeypatch.setattr(mailer, "send_payment_confirmed", lambda *args: True)
    return sent


def post_event(session):
    event = {"id": "evt_test_1", "livemode": False, "type": "checkout.session.completed", "data": {"object": session}}
    body = json.dumps(event, separators=(",", ":"))
    timestamp = int(time.time())
    signature = stripe.WebhookSignature._compute_signature(f"{timestamp}.{body}", SECRET)
    headers = {"stripe-signature": f"t={timestamp},v1={signature}", "content-type": "application/json"}
    return client.post("/webhooks/stripe", content=body, headers=headers)


def session(order_id, **overrides):
    row = {"id": "cs_test_1", "client_reference_id": order_id, "payment_status": "paid", "mode": "payment",
           "amount_total": 4900, "currency": "usd", "payment_link": LINK, "payment_intent": "pi_test_1",
           "livemode": True, "customer_details": {"email": "buyer@example.com"}}
    row.update(overrides)
    return row


def new_order():
    return client.post("/checkout", json={"customer_email": "buyer@example.com"}).json()["order_id"]


def test_paid_order_sends_owner_sale_alert(store, alerts):
    order_id = new_order()
    response = post_event(session(order_id))
    assert response.json()["state"] == "PAID"
    assert alerts["sale"] == [(order_id, "buyer@example.com", 4900, True)]
    assert alerts["unmatched"] == []


def test_payment_through_bare_link_alerts_owner(store, alerts):
    response = post_event(session(None))
    assert response.status_code == 200
    assert response.json() == {"received": True, "ignored": True, "reason": "missing_client_reference_id", "owner_alerted": True}
    details, buyer = alerts["unmatched"][0]
    assert details["reason"] == "missing_client_reference_id"
    assert details["payment_intent"] == "pi_test_1"
    assert buyer == "buyer@example.com"
    assert store.events[0]["event_type"] == "payment_unmatched"
    assert store.events[0]["order_id"] is None


def test_unknown_order_alerts_without_referencing_missing_order(store, alerts):
    response = post_event(session("ord_missing"))
    assert response.json()["reason"] == "unknown_order"
    assert alerts["unmatched"][0][0]["client_reference_id"] == "ord_missing"
    assert store.events[0]["order_id"] is None


def test_second_charge_for_paid_order_alerts_and_stops_retries(store, alerts):
    order_id = new_order()
    post_event(session(order_id))
    second = post_event(session(order_id, id="cs_test_2", payment_intent="pi_test_2"))
    assert second.status_code == 200
    assert second.json()["reason"] == "order_already_paid"
    assert alerts["unmatched"][0][0]["stripe_session_id"] == "cs_test_2"
    assert store.orders[order_id]["stripe_session_id"] == "cs_test_1"


def test_amount_mismatch_alerts_and_leaves_order_unpaid(store, alerts):
    order_id = new_order()
    response = post_event(session(order_id, amount_total=3900))
    assert response.json()["reason"] == "unexpected_amount"
    assert alerts["unmatched"][0][0]["reason"] == "unexpected_amount"
    assert store.orders[order_id]["state"] == "CHECKOUT_PENDING"
    assert alerts["sale"] == []


@pytest.mark.parametrize("overrides", [
    {"payment_link": "plink_other_product"},
    {"payment_status": "unpaid"},
])
def test_other_products_and_unpaid_sessions_do_not_alert(store, alerts, overrides):
    assert post_event(session(None, **overrides)).json()["reason"] == "missing_client_reference_id"
    assert post_event(session("ord_missing", **overrides)).json()["reason"] == "unknown_order"
    assert alerts["unmatched"] == []
    assert store.events == []


def test_alert_failure_never_breaks_the_webhook(store, monkeypatch):
    def boom(*args):
        raise RuntimeError("smtp down")
    monkeypatch.setattr(mailer, "send_owner_unmatched_payment", boom)
    monkeypatch.setattr(mailer, "send_owner_sale", boom)
    monkeypatch.setattr(mailer, "send_payment_confirmed", lambda *args: True)
    assert post_event(session(None)).status_code == 200
    assert post_event(session(new_order())).json()["state"] == "PAID"


def test_unmatched_alert_email_explains_what_to_do(monkeypatch):
    captured = []
    monkeypatch.setenv("OWNER_ALERT_EMAIL", "owner@example.com")
    monkeypatch.setattr(mailer, "_send", lambda *args: captured.append(args) or True)
    mailer.send_owner_unmatched_payment(
        {"reason": "missing_client_reference_id", "amount_total": 4900, "currency": "usd",
         "payment_intent": "pi_123", "livemode": True, "stripe_session_id": "cs_live_1"},
        "buyer@example.com",
    )
    to, subject, text = captured[0]
    assert to == "owner@example.com"
    assert subject == "Action needed: $49.00 payment was not delivered"
    assert "paid through the Stripe link directly" in text
    assert "buyer@example.com" in text
    assert "https://dashboard.stripe.com/payments/pi_123" in text


def test_owner_alerts_default_to_sending_mailbox(monkeypatch):
    monkeypatch.delenv("OWNER_ALERT_EMAIL", raising=False)
    monkeypatch.setenv("SMTP_USERNAME", "sender@example.com")
    assert mailer.owner_email() == "sender@example.com"


def test_test_mode_sale_is_labelled(monkeypatch):
    captured = []
    monkeypatch.setattr(mailer, "_send", lambda *args: captured.append(args) or True)
    mailer.send_owner_sale("ord_1", "buyer@example.com", 4900, False)
    assert captured[0][1] == "Test sale: $49.00 30-Day Social Content Pack"


def test_events_trim_long_source(store):
    response = client.post("/events", json={"event_type": "page_view", "source": "x" * 5000})
    assert response.status_code == 200
    assert len(store.events[0]["source"]) == MAX_SOURCE_CHARS


def test_events_reject_oversized_metadata(store):
    response = client.post("/events", json={"event_type": "page_view", "metadata": {"junk": "x" * 5000}})
    assert response.status_code == 422
    assert store.events == []


def test_landing_page_view_still_records(store):
    response = client.post("/events", json={"event_type": "page_view", "source": "salon"})
    assert response.json() == {"ok": True}
    assert store.events[0]["source"] == "salon"


def test_checkout_source_is_trimmed(store):
    client.post("/checkout", json={"customer_email": "buyer@example.com", "source": "y" * 5000})
    started = [e for e in store.events if e["event_type"] == "checkout_started"]
    assert len(started[0]["source"]) == MAX_SOURCE_CHARS
