import psycopg
from app.generator import build_content_pack
from app import mailer


def process_fulfillment(store, order_id=None):
    job=store.claim_fulfillment(order_id)
    if not job:return False
    try:
        text=build_content_pack(job['intake'],job['order_id'])
        if not text or 'Day 30:' not in text:raise ValueError('incomplete_content')
        completed=store.complete_fulfillment(job,text)
    except Exception as exc:
        store.fail_fulfillment(job,isinstance(exc,psycopg.OperationalError))
        return False
    if completed:
        _email_delivery(store,job['order_id'])
    return completed


def _email_delivery(store,order_id):
    try:
        order=store.get_order(order_id)
        if order and order.get('state')=='DELIVERY_READY' and order.get('intake_token'):
            sent=mailer.send_delivery_ready(order.get('customer_email'),order_id,order['intake_token'])
            store.log_event('delivery_email_sent' if sent else 'delivery_email_skipped',order_id=order_id)
    except Exception:
        pass
