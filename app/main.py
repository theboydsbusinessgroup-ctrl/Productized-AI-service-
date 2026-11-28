import json
import os
import secrets
from enum import Enum
from typing import Optional

from fastapi import FastAPI, Header, HTTPException, Request
from fastapi.responses import HTMLResponse, PlainTextResponse, JSONResponse
from pydantic import BaseModel, EmailStr, Field, field_validator

from app.generator import build_content_pack
from app.operations import process_fulfillment
from app.payment_links import build_payment_link
from app.reconciliation import reconcile_stripe
from app.store import get_store
from app.stripe_security import construct_verified_event
from app.consultations import router as consultation_router
from app import mailer

app = FastAPI(title="Productized AI Service Engine", version="0.9.0")
app.include_router(consultation_router)


@app.middleware("http")
async def protect_order_responses(request: Request, call_next):
    response = await call_next(request)
    if request.url.path in {"/handoff", "/success", "/checkout"} or request.url.path.startswith(("/orders/", "/internal/", "/consultations")):
        response.headers["Cache-Control"] = "no-store"
        response.headers["Referrer-Policy"] = "no-referrer"
    return response

OFFER = {
    "id": "social-content-pack-30d",
    "name": "30-Day Social Content Pack",
    "price_usd": 49,
    "recurring_refresh_usd": 29,
    "deliverables": [
        "10 social posts",
        "10 captions",
        "10 hooks",
        "5 promotional ideas",
        "5 Google Business Profile posts",
        "30-day content calendar",
    ],
}


class OrderState(str, Enum):
    CHECKOUT_PENDING = "CHECKOUT_PENDING"
    PAID = "PAID"
    DELIVERY_READY = "DELIVERY_READY"


# Public endpoints store visitor-supplied attribution, so cap what one request can write.
MAX_SOURCE_CHARS = 300
MAX_EVENT_METADATA_BYTES = 1000


def _trim_source(value: Optional[str]) -> Optional[str]:
    return value[:MAX_SOURCE_CHARS] if value else value


class CheckoutRequest(BaseModel):
    customer_email: EmailStr
    source: Optional[str] = None

    trim_source = field_validator("source")(_trim_source)


class CheckoutResponse(BaseModel):
    order_id: str
    state: OrderState
    amount_usd: int
    checkout_url: str


class Intake(BaseModel):
    business_name: str = Field(min_length=1)
    industry: str = Field(min_length=1)
    website: Optional[str] = None
    target_customer: str = ""
    tone: str = "professional and approachable"
    services: list[str] = Field(default_factory=list)
    promotions: list[str] = Field(default_factory=list)
    location: str = ""
    platforms: list[str] = Field(default_factory=lambda: ["Instagram", "Facebook"])
    instructions: str = ""


class FunnelEvent(BaseModel):
    event_type: str = Field(max_length=40)
    source: Optional[str] = None
    metadata: dict = Field(default_factory=dict)

    trim_source = field_validator("source")(_trim_source)

    @field_validator("metadata")
    @classmethod
    def _limit_metadata(cls, value: dict) -> dict:
        if len(json.dumps(value, default=str)) > MAX_EVENT_METADATA_BYTES:
            raise ValueError("metadata is too large")
        return value


LANDING_HTML = r'''<!doctype html><html><head><meta name="viewport" content="width=device-width,initial-scale=1"><title>30-Day Social Content Pack</title><meta name="description" content="Get 30 days of ready-to-use social content for your business for $49."><style>body{margin:0;font-family:system-ui,-apple-system,sans-serif;background:#0f1c31;color:#172033}.page{min-height:100vh;background:linear-gradient(180deg,#0f1c31 0,#162947 42%,#f7f3ea 42%,#f7f3ea 100%)}.wrap{max-width:960px;margin:auto;padding:28px 20px 60px}.hero{color:white;padding:38px 0 46px}.eyebrow{font-size:13px;letter-spacing:.16em;text-transform:uppercase;color:#e2bd62;font-weight:800}.hero h1{font-size:clamp(38px,7vw,68px);line-height:.98;margin:14px 0 18px;max-width:820px}.hero p{font-size:20px;line-height:1.5;max-width:700px;color:#e8edf5}.grid{display:grid;grid-template-columns:1.2fr .8fr;gap:24px;align-items:start}.card{background:white;border-radius:22px;padding:28px;box-shadow:0 16px 50px #00000018}.price{font-size:48px;font-weight:850;margin:0}.once{color:#687386}.check{padding:0;list-style:none}.check li{padding:9px 0;border-bottom:1px solid #edf0f4}.check li:before{content:'✓';font-weight:900;margin-right:10px;color:#1b7f55}.buy{position:sticky;top:20px}.buy h2{margin-top:0}.buy p{color:#5e6878;line-height:1.5}label{display:block;font-weight:700;margin:18px 0 7px}input{width:100%;box-sizing:border-box;padding:15px;border:1px solid #cbd2dc;border-radius:11px;font-size:16px}button{width:100%;margin-top:16px;border:0;border-radius:11px;padding:16px;background:#15223a;color:white;font-size:17px;font-weight:800;cursor:pointer}.fine{font-size:12px!important;color:#7b8493!important;text-align:center}.sample{margin-top:22px;padding:18px;border:1px solid #e4e8ee;border-radius:14px;background:#fafbfc}.sample h3{margin:0 0 10px}.sample p{margin:7px 0;color:#445066;line-height:1.45}.sample .samplehook{font-weight:800;color:#15223a}.steps{margin-top:24px}.steps strong{display:block;margin-bottom:5px}.badge{display:inline-block;padding:7px 10px;border-radius:999px;background:#eef2f7;font-size:12px;font-weight:800}.error{color:#a12626;font-size:14px;margin-top:10px;min-height:20px}@media(max-width:760px){.grid{grid-template-columns:1fr}.buy{position:static}.hero{padding-top:20px}.page{background:linear-gradient(180deg,#0f1c31 0,#162947 35%,#f7f3ea 35%,#f7f3ea 100%)}}</style></head><body><div class="page"><div class="wrap"><section class="hero"><div class="eyebrow">Done-for-you content • instant delivery</div><h1 id="heroTitle">Stop wondering what to post for the next 30 days.</h1><p id="heroCopy">Answer a few questions about your business and receive a structured social content draft pack after payment and intake.</p></section><div class="grid"><section class="card"><span class="badge">30-Day Social Content Pack</span><h2>What you get</h2><ul class="check"><li>10 social post drafts</li><li>10 captions</li><li>10 hook drafts</li><li>5 promotional campaign ideas</li><li>5 Google Business Profile posts</li><li>A 30-day posting calendar</li><li>Structured drafts using your business, services, audience, location and tone</li><li>Instant secure download after intake</li></ul><div class="sample"><h3>See the kind of content you’ll receive</h3><p class="samplehook">Sample hook: “3 signs your customers may need your service before they realize it.”</p><p><strong>Sample caption:</strong> Most people wait until a small problem becomes expensive. A short educational post that explains what to watch for can build trust, answer a common question, and give customers a reason to contact your business sooner.</p><p><strong>Sample promotion:</strong> Turn one core service into a simple limited-time offer with a clear benefit, deadline, and call to action—written in your brand tone.</p><p class="fine">Your pack uses structured templates with your intake. It does not research your website. Review free-form instructions and factual claims before publishing.</p></div><div class="steps"><h2>How it works</h2><p><strong>1. Purchase securely.</strong> Checkout is handled by Stripe.</p><p><strong>2. Tell us about your business.</strong> Complete the short post-payment intake.</p><p><strong>3. Download immediately.</strong> Your personalized content pack is generated and delivered on the spot.</p></div></section><aside class="card buy"><p class="price">$49</p><p class="once">One-time purchase. No subscription required.</p><h2>Get your content pack</h2><p>Enter the email you want attached to your order. We create your tracked order first, then send you to secure Stripe checkout.</p><form id="buyForm"><label for="email">Email address</label><input id="email" name="email" type="email" autocomplete="email" placeholder="you@business.com" required><button id="buyButton" type="submit">Get 30 Days of Content — $49</button><div id="error" class="error"></div></form><p class="fine">Secure payment via Stripe. Digital service. Review generated content for current pricing, claims and local requirements before publishing.</p></aside></div></div></div><script>const src=new URLSearchParams(location.search).get('src')||document.referrer||'direct';const s=String(src).toLowerCase();const title=document.getElementById('heroTitle'),copy=document.getElementById('heroCopy');let niche=null;if(s.includes('medspa')||s.includes('glow')||s.includes('artavi'))niche=['A month of social content for your med spa—without another agency retainer.','Stay visible between appointments with educational, promotional and trust-building content tailored to a local aesthetics practice.'];else if(s.includes('hue')||s.includes('salon')||s.includes('shine'))niche=['Keep your salon visible for the next 30 days.','Turn services, transformations, tips and promotions into a ready-to-use month of social content without adding another recurring marketing bill.'];else if(s.includes('morehands')||s.includes('clean'))niche=['30 days of content for your cleaning business—ready to post.','Stay top-of-mind with homeowners using service highlights, trust-building tips, promotions and Google Business Profile posts tailored to a local cleaning company.'];else if(s.includes('swinging')||s.includes('handyman')||s.includes('home'))niche=['Turn everyday home-service work into 30 days of useful content.','Use project ideas, maintenance tips, service highlights and promotions to stay visible to local homeowners without hiring an agency.'];else if(s.includes('smile4texas')||s.includes('dental')||s.includes('dentist'))niche=['30 days of content for your dental practice—without another agency contract.','Turn patient education, cosmetic services, FAQs and trust-building topics into a ready-to-use month of social content for your practice.'];else if(s.includes('innerme')||s.includes('fitness')||s.includes('studio'))niche=['Keep your fitness studio visible for the next 30 days.','Turn classes, coaching, member motivation, events and promotions into a ready-to-use month of social content without adding another marketing retainer.'];else if(s.includes('structured')||s.includes('foundation'))niche=['Build homeowner trust with 30 days of useful foundation content.','Turn warning signs, repair education, project explanations and seasonal homeowner tips into a ready-to-use month of content that supports estimate requests.'];if(niche){title.textContent=niche[0];copy.textContent=niche[1];}fetch('/events',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({event_type:'page_view',source:src})}).catch(()=>{});const form=document.getElementById('buyForm'),btn=document.getElementById('buyButton'),err=document.getElementById('error');form.addEventListener('submit',async e=>{e.preventDefault();err.textContent='';btn.disabled=true;btn.textContent='Preparing secure checkout…';try{const r=await fetch('/checkout',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({customer_email:document.getElementById('email').value,source:src})});const d=await r.json();if(!r.ok||!d.checkout_url)throw new Error(d.detail||'Checkout could not be started.');location.href=d.checkout_url}catch(ex){err.textContent=ex.message||'Checkout could not be started. Please try again.';btn.disabled=false;btn.textContent='Get 30 Days of Content — $49'}});</script></body></html>'''

SUCCESS_HTML = r'''<!doctype html><html><head><meta name="viewport" content="width=device-width,initial-scale=1"><title>Your Content Pack</title><style>body{font-family:system-ui,-apple-system,sans-serif;background:#f7f3ea;color:#15223a;margin:0}.wrap{max-width:680px;margin:auto;padding:28px}.card{background:white;border-radius:20px;padding:24px;box-shadow:0 8px 30px #00000012}h1{margin-top:0}label{display:block;font-weight:600;margin:14px 0 6px}input,textarea{width:100%;box-sizing:border-box;padding:13px;border:1px solid #ccd3df;border-radius:10px;font-size:16px}button,.download{display:block;box-sizing:border-box;text-align:center;width:100%;margin-top:20px;padding:14px;border:0;border-radius:10px;background:#15223a;color:white;font-size:17px;font-weight:700;text-decoration:none}#form,#download{display:none}.muted{color:#667085}.ok{color:#137333;font-weight:700}.error{color:#a12626;font-weight:600}</style></head><body><div class="wrap"><div class="card"><h1 id="payment-heading">Confirming your payment</h1><p id="status" class="muted">Confirming your order and preparing your intake form…</p><form id="form"><label>Business name</label><input id="business_name" required><label>Industry</label><input id="industry" required><label>Website</label><input id="website"><label>Target customer</label><textarea id="target_customer"></textarea><label>Brand tone</label><input id="tone" value="professional and approachable"><label>Location</label><input id="location"><label>Services to promote</label><textarea id="services" placeholder="One per line"></textarea><label>Current promotions</label><textarea id="promotions" placeholder="One per line"></textarea><label>Platforms</label><input id="platforms" value="Instagram, Facebook"><label>Anything else we should know?</label><textarea id="instructions"></textarea><button>Generate my content pack</button></form><a id="download" class="download">Download your content pack</a></div></div><script>
const sid=new URLSearchParams(location.search).get('session_id');
let orderId='',token='';
const statusEl=document.getElementById('status');
const form=document.getElementById('form');
const dl=document.getElementById('download');
const value=id=>document.getElementById(id).value;
const lines=id=>value(id).split(/\n|,/).map(x=>x.trim()).filter(Boolean);
function showDownload(url){document.getElementById('payment-heading').textContent='Payment confirmed';form.style.display='none';statusEl.className='ok';statusEl.textContent='Your content pack is ready. We also emailed you this link. If you don't see it, check your spam folder.';dl.href=url;dl.style.display='block'}
async function poll(){
  if(!sid){statusEl.className='error';statusEl.textContent='Missing checkout session. Please contact support.';return;}
  try{
    const r=await fetch('/handoff?session_id='+encodeURIComponent(sid),{cache:'no-store'});
    if(!r.ok)throw new Error('handoff '+r.status);
    const d=await r.json();
    if(d.state==='DELIVERY_READY'){showDownload(d.delivery_url);return;}
    if(d.ready){document.getElementById('payment-heading').textContent='Payment confirmed';orderId=d.order_id;token=d.intake_token;statusEl.textContent='Confirmed. Tell us about your business and your pack will be generated immediately.';form.style.display='block';return;}
  }catch(err){console.error('handoff poll failed',err)}
  setTimeout(poll,1500);
}
form.addEventListener('submit',async e=>{
  e.preventDefault();
  statusEl.className='muted';
  statusEl.textContent='Generating your content pack…';
  const payload={business_name:value('business_name'),industry:value('industry'),website:value('website')||null,target_customer:value('target_customer'),tone:value('tone'),services:lines('services'),promotions:lines('promotions'),location:value('location'),platforms:lines('platforms'),instructions:value('instructions')};
  try{
    const r=await fetch('/orders/'+encodeURIComponent(orderId)+'/intake',{method:'POST',headers:{'Content-Type':'application/json','x-intake-token':token},body:JSON.stringify(payload)});
    const d=await r.json();
    if(!r.ok)throw new Error(d.detail||'intake failed');
    if(d.delivery_url)showDownload(d.delivery_url);else {statusEl.textContent="Your intake is saved. Preparing your pack…";setTimeout(poll,2000);}
  }catch(err){console.error('intake failed',err);statusEl.className='error';statusEl.textContent='We could not generate the pack. Please try again.';}
});
poll();
</script></body></html>'''


@app.post("/events")
def log_public_event(event: FunnelEvent):
    if event.event_type not in {"page_view"}:
        raise HTTPException(400, "Unsupported event")
    try:
        get_store().log_event(event.event_type, source=event.source, metadata=event.metadata)
    except Exception:
        pass
    return {"ok": True}


@app.get("/internal/funnel")
def funnel_summary(x_internal_token: str | None = Header(default=None)):
    expected = os.getenv("INTERNAL_API_TOKEN") or os.getenv("STRIPE_WEBHOOK_TOKEN")
    if not expected or not secrets.compare_digest(x_internal_token or "", expected):
        raise HTTPException(401, "Unauthorized")
    return get_store().funnel_summary()


@app.get('/internal/revenue')
def revenue_summary(x_revenue_token: str | None = Header(default=None)):
    expected=os.getenv('REVENUE_READ_TOKEN')
    if not expected or not secrets.compare_digest((x_revenue_token or '').encode(),expected.encode()):
        raise HTTPException(401,'Unauthorized')
    return get_store().operations_summary()


@app.get('/internal/automation')
def run_automation(authorization: str | None = Header(default=None)):
    expected=os.getenv('CRON_SECRET')
    if not expected or not secrets.compare_digest((authorization or '').encode(),('Bearer '+expected).encode()):
        raise HTTPException(401,'Unauthorized')
    processed=sum(bool(process_fulfillment(get_store())) for _ in range(10))
    try:
        reconciliation=reconcile_stripe(get_store())
    except Exception:
        raise HTTPException(503,'Reconciliation failed; previous snapshot retained')
    return {'processed':processed,'reconciliation':reconciliation}


class TestEmail(BaseModel):
    to: EmailStr


@app.post("/internal/test-email")
def test_email(payload: TestEmail, x_test_token: str | None = Header(default=None)):
    expected = os.getenv("TEST_EMAIL_TOKEN")
    if not expected or not secrets.compare_digest((x_test_token or "").encode(), expected.encode()):
        raise HTTPException(401, "Unauthorized")
    failure = mailer.send_test(str(payload.to))
    return {"sent": failure is None, "reason": failure}


@app.get("/", response_class=HTMLResponse)
def landing_page():
    return HTMLResponse(LANDING_HTML)


def payment_configuration():
    keys = ("DATABASE_URL", "STRIPE_PAYMENT_LINK_URL", "STRIPE_PAYMENT_LINK_ID", "STRIPE_WEBHOOK_SECRET")
    configuration = {key: bool(os.getenv(key)) for key in keys}
    try:
        build_payment_link(os.getenv("STRIPE_PAYMENT_LINK_URL", ""), {})
    except ValueError:
        configuration["STRIPE_PAYMENT_LINK_URL"] = False
    return configuration


@app.get("/health")
def health():
    config = payment_configuration()
    database_reachable = False
    if config["DATABASE_URL"]:
        try:
            database_reachable = get_store().healthcheck()
        except Exception:
            database_reachable = False
    return {
        "status": "ok",
        "service": "productized-ai-service-engine",
        "version": "0.9.0",
        "payment_gate": all(config.values()) and database_reachable,
        "payment_configuration": config,
        "persistent_store": config["DATABASE_URL"],
        "database_reachable": database_reachable,
        "instant_fulfillment": True,
        "buyer_email_configured": mailer.configured(),
    }


@app.get("/offer")
def offer():
    return OFFER


@app.post("/checkout", response_model=CheckoutResponse)
def create_checkout(payload: CheckoutRequest):
    config = payment_configuration()
    if not all(config.values()):
        raise HTTPException(503, "Checkout is not fully configured")
    base = os.getenv("STRIPE_PAYMENT_LINK_URL")
    order_id = f"ord_{secrets.token_urlsafe(9)}"
    try:
        get_store().create_order(order_id, str(payload.customer_email), 49, "CHECKOUT_PENDING")
    except Exception:
        raise HTTPException(503, "Order storage unavailable")
    try:
        get_store().log_event("checkout_started", order_id=order_id, source=payload.source)
    except Exception:
        pass
    return CheckoutResponse(
        order_id=order_id,
        state=OrderState.CHECKOUT_PENDING,
        amount_usd=49,
        checkout_url=build_payment_link(base, {"client_reference_id": order_id}),
    )


def _flag_unmatched_payment(session: dict, reason: str, order: dict | None = None) -> dict:
    """Record a paid Content Pack checkout that will not be delivered and alert the owner.

    Stripe has the buyer's money in these cases, so they need a human: deliver by
    hand or refund. Recording and alerting are best effort and never raise.
    """
    details = {
        "reason": reason,
        "stripe_session_id": session.get("id"),
        "client_reference_id": session.get("client_reference_id"),
        "payment_intent": session.get("payment_intent"),
        "amount_total": session.get("amount_total"),
        "currency": session.get("currency"),
        "livemode": session.get("livemode"),
    }
    buyer_email = (session.get("customer_details") or {}).get("email") or (order or {}).get("customer_email")
    try:
        # order_id must reference a real order, so unknown references stay in metadata.
        get_store().log_event("payment_unmatched", order_id=(order or {}).get("order_id"), metadata=details)
    except Exception:
        pass
    try:
        mailer.send_owner_unmatched_payment(details, buyer_email)
    except Exception:
        pass
    return {"received": True, "ignored": True, "reason": reason, "owner_alerted": True}


def _record_refund_event(event):
    """Count refunds only for charges this product sold (matched by payment intent)."""
    charge = event.get("data", {}).get("object", {}) or {}
    intent = charge.get("payment_intent")
    if not intent:
        return {"received": True, "ignored": True, "reason": "missing_payment_intent"}
    try:
        if not get_store().is_known_payment_intent(intent):
            return {"received": True, "ignored": True, "reason": "not_this_product"}
        get_store().record_refund(intent, charge.get("id"), int(charge.get("amount_refunded") or 0), event.get("id"))
    except Exception:
        raise HTTPException(503, "Refund storage unavailable; retry the event")
    return {"received": True, "refund_recorded": True}


class RefundRecord(BaseModel):
    payment_intent: str = Field(min_length=5)
    charge: str = Field(min_length=5)
    amount_refunded_cents: int = Field(ge=0)
    refund_id: str = Field(min_length=5)


@app.post("/internal/refund-record")
def refund_record(payload: RefundRecord, x_test_token: str | None = Header(default=None)):
    """Owner-operated backfill for refunds issued before refund events were enabled."""
    expected = os.getenv("TEST_EMAIL_TOKEN")
    if not expected or not secrets.compare_digest((x_test_token or "").encode(), expected.encode()):
        raise HTTPException(401, "Unauthorized")
    try:
        get_store().record_refund(payload.payment_intent, payload.charge, payload.amount_refunded_cents,
                                  "backfill:" + payload.refund_id)
    except Exception:
        raise HTTPException(503, "Refund storage unavailable")
    return {"recorded": True}


@app.post("/webhooks/stripe")
async def stripe_webhook(request: Request):
    event = construct_verified_event(await request.body(), request.headers.get("stripe-signature"))
    if event.get("type") == "charge.refunded":
        return _record_refund_event(event)
    if event.get("type") not in {"checkout.session.completed", "checkout.session.async_payment_succeeded"}:
        return {"received": True, "ignored": True}

    session = event.get("data", {}).get("object", {})
    expected_payment_link = os.getenv("STRIPE_PAYMENT_LINK_ID")
    # Only a paid checkout on this product's own Payment Link means a Content Pack
    # buyer was charged; other products' sessions on the same account are ignored quietly.
    paid_content_pack = bool(expected_payment_link) and session.get("payment_status") == "paid" \
        and session.get("payment_link") == expected_payment_link

    order_id = session.get("client_reference_id")
    if not order_id:
        if paid_content_pack:
            return _flag_unmatched_payment(session, "missing_client_reference_id")
        return {"received": True, "ignored": True, "reason": "missing_client_reference_id"}

    session_id = session.get("id")
    if not session_id:
        return {"received": True, "ignored": True, "reason": "missing_checkout_session_id"}

    try:
        order = get_store().get_order(order_id)
    except Exception:
        raise HTTPException(503, "Order storage unavailable")
    if not order:
        if paid_content_pack:
            return _flag_unmatched_payment(session, "unknown_order")
        return {"received": True, "ignored": True, "reason": "unknown_order"}

    if order["state"] in {"PAID", "DELIVERY_READY"}:
        if order.get("stripe_session_id") == session_id:
            return {"received": True, "order_id": order_id, "state": order["state"], "duplicate": True}
        if paid_content_pack:
            # A second charge for an order that is already paid: answer 200 so Stripe
            # stops retrying, and leave the refund decision to the owner.
            return _flag_unmatched_payment(session, "order_already_paid", order)
        raise HTTPException(409, "Order is already associated with another Checkout Session")

    if not expected_payment_link:
        raise HTTPException(503, "Stripe Payment Link verification is not configured")

    checks = (
        (session.get("payment_status") == "paid", "payment_not_paid"),
        (session.get("mode") == "payment", "unexpected_checkout_mode"),
        (session.get("amount_total") == order["amount_usd"] * 100, "unexpected_amount"),
        (str(session.get("currency", "")).lower() == "usd", "unexpected_currency"),
        (session.get("payment_link") == expected_payment_link, "unexpected_payment_link"),
    )
    for valid, reason in checks:
        if not valid:
            if paid_content_pack:
                return _flag_unmatched_payment(session, reason, order)
            return {"received": True, "ignored": True, "reason": reason}

    try:
        order = get_store().mark_paid(order_id, session_id, secrets.token_urlsafe(24), event=event)
    except Exception:
        raise HTTPException(503, "Order storage unavailable")
    if not order:
        raise HTTPException(409, "Order payment state changed; retry the event")

    try:
        get_store().log_event("paid", order_id=order_id, metadata={"stripe_session_id": session_id,
                              "payment_intent": session.get("payment_intent")})
    except Exception:
        pass
    buyer_email = (session.get("customer_details") or {}).get("email") or order.get("customer_email")
    try:
        sent = mailer.send_payment_confirmed(buyer_email, session_id)
        get_store().log_event("payment_email_sent" if sent else "payment_email_skipped", order_id=order_id)
    except Exception:
        pass
    try:
        mailer.send_owner_sale(order_id, buyer_email, session.get("amount_total"), session.get("livemode"))
    except Exception:
        pass
    return {"received": True, "order_id": order_id, "state": "PAID"}


@app.get("/handoff")
def handoff(session_id: str):
    try:
        order = get_store().get_order_by_session(session_id)
    except Exception:
        raise HTTPException(503, "Order storage unavailable")
    if not order:
        return {"ready": False, "state": "PROCESSING"}
    if order["state"] == "PAID":
        return {"ready": True, "state": "PAID", "order_id": order["order_id"], "intake_token": order["intake_token"]}
    if order["state"] == "DELIVERY_READY":
        return {
            "ready": True,
            "state": "DELIVERY_READY",
            "order_id": order["order_id"],
            "intake_token": order["intake_token"],
            "delivery_url": f"/orders/{order['order_id']}/deliverable?token={order['intake_token']}",
        }
    return {"ready": False, "state": order["state"]}


@app.get("/success", response_class=HTMLResponse)
def success_page(session_id: str):
    return HTMLResponse(SUCCESS_HTML)


@app.post("/orders/{order_id}/intake")
def submit_intake(order_id: str, intake: Intake, x_intake_token: str | None = Header(default=None)):
    try:
        order = get_store().get_order(order_id)
    except Exception:
        raise HTTPException(503, "Order storage unavailable")
    if not order:
        raise HTTPException(404, "Order not found")
    if not order.get("intake_token") or not secrets.compare_digest((x_intake_token or "").encode(), order["intake_token"].encode()):
        raise HTTPException(401, "Invalid intake token")
    delivery_url = f"/orders/{order_id}/deliverable?token={x_intake_token}"
    if order["state"] == "DELIVERY_READY":
        return {"order_id": order_id, "state": "DELIVERY_READY", "accepted": True, "delivery_url": delivery_url}
    if order["state"] != "PAID":
        raise HTTPException(409, "Order is not awaiting intake")

    try:
        get_store().enqueue_fulfillment(order_id,intake.model_dump())
        completed=process_fulfillment(get_store(),order_id)
        current=get_store().get_order(order_id)
    except Exception:
        raise HTTPException(503, "Fulfillment storage unavailable; retry safely")
    if not completed and current['state']!='DELIVERY_READY':
        return JSONResponse({'order_id':order_id,'state':'PAID','accepted':True,'processing':True},status_code=202)

    return {
        "order_id": order_id,
        "state": "DELIVERY_READY",
        "accepted": True,
        "delivery_url": delivery_url,
    }


@app.get("/orders/{order_id}/deliverable", response_class=PlainTextResponse)
def deliverable(order_id: str, token: str):
    try:
        order = get_store().get_order(order_id)
    except Exception:
        raise HTTPException(503, "Order storage unavailable")
    if not order or order.get("intake_token") != token:
        raise HTTPException(404, "Deliverable not found")
    if order["state"] != "DELIVERY_READY" or not order.get("deliverable_text"):
        raise HTTPException(409, "Deliverable is not ready")

    safe = "".join(
        c if c.isascii() and (c.isalnum() or c in "-_") else "-"
        for c in (order.get("intake") or {}).get("business_name", "content-pack")
    ).strip("-") or "content-pack"
    return PlainTextResponse(
        order["deliverable_text"],
        media_type="text/markdown",
        headers={"Content-Disposition": f'attachment; filename="{safe}-30-Day-Content-Pack.md"'},
    )


@app.get("/orders/{order_id}")
def get_order(order_id: str):
    try:
        order = get_store().get_order(order_id)
    except Exception:
        raise HTTPException(503, "Order storage unavailable")
    if not order:
        raise HTTPException(404, "Order not found")
    return {
        "order_id": order["order_id"],
        "state": order["state"],
        "amount_usd": order["amount_usd"],
        "has_intake": order.get("intake") is not None,
        "deliverable_ready": bool(order.get("deliverable_text")),
    }
