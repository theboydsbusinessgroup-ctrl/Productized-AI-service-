"""Buyer emails for the 30-Day Social Content Pack.

Sending is best effort: a mail failure never blocks payment handling or
delivery, because the success page still shows the download. Mail is sent
only when SMTP settings are present (for example a Gmail app password).
"""
import os
import smtplib
import html
import ssl
from email.message import EmailMessage
from email.utils import formataddr, make_msgid

DEFAULT_BASE_URL = "https://productized-ai-service.vercel.app"
SETTING_NAMES = ("SMTP_HOST", "SMTP_USERNAME", "SMTP_PASSWORD")


def configured() -> bool:
    return all(os.getenv(name) for name in SETTING_NAMES)


def base_url() -> str:
    return (os.getenv("PUBLIC_BASE_URL") or DEFAULT_BASE_URL).rstrip("/")


def _send(to_email: str, subject: str, text: str) -> bool:
    return _deliver(to_email, subject, text) is None


def _deliver(to_email: str, subject: str, text: str) -> str | None:
    """Send one message; return None on success or a short failure reason."""
    if not configured():
        return "not_configured"
    if not to_email:
        return "no_recipient"
    sender = os.getenv("MAIL_FROM") or os.getenv("SMTP_USERNAME")
    message = EmailMessage()
    message["From"] = formataddr((os.getenv("MAIL_FROM_NAME", "30-Day Social Content Pack"), sender))
    message["To"] = to_email
    message["Subject"] = subject
    message["Message-ID"] = make_msgid(domain=sender.split("@")[-1])
    message["Reply-To"] = os.getenv("MAIL_REPLY_TO") or sender
    message.set_content(text)
    message.add_alternative(_as_html(text), subtype="html")

    host = os.environ["SMTP_HOST"]
    port = int(os.getenv("SMTP_PORT", "587"))
    context = ssl.create_default_context()
    try:
        if port == 465:
            with smtplib.SMTP_SSL(host, port, timeout=10, context=context) as smtp:
                smtp.login(os.environ["SMTP_USERNAME"], os.environ["SMTP_PASSWORD"])
                smtp.send_message(message)
        else:
            with smtplib.SMTP(host, port, timeout=10) as smtp:
                smtp.starttls(context=context)
                smtp.login(os.environ["SMTP_USERNAME"], os.environ["SMTP_PASSWORD"])
                smtp.send_message(message)
    except smtplib.SMTPAuthenticationError:
        return "smtp_auth_failed"
    except (OSError, smtplib.SMTPException) as exc:
        return "smtp_error:" + type(exc).__name__
    return None


def _as_html(text: str) -> str:
    parts = []
    for block in text.strip().split("\n\n"):
        line = html.escape(block.strip()).replace("\n", "<br>")
        if line.startswith("http"):
            line = f'<a href="{line}">{line}</a>'
        parts.append(f"<p>{line}</p>")
    return ('<div style="font-family:Arial,sans-serif;font-size:15px;line-height:1.5;color:#15223a">'
            + "".join(parts) + "</div>")


def send_payment_confirmed(to_email: str, session_id: str) -> bool:
    link = f"{base_url()}/success?session_id={session_id}"
    return _send(
        to_email,
        "Payment confirmed: finish your 30-Day Social Content Pack",
        "Thanks for your order. Your $49 payment is confirmed.\n\n"
        "Your pack is written from a short form about your business. If you have not filled it in yet, "
        f"open this link to finish (it also brings you back to your download later):\n\n{link}\n\n"
        "Keep this email. The link is private to your order.\n\n"
        "Questions? Just reply to this email.\n",
    )


def send_delivery_ready(to_email: str, order_id: str, token: str) -> bool:
    link = f"{base_url()}/orders/{order_id}/deliverable?token={token}"
    return _send(
        to_email,
        "Your 30-Day Social Content Pack is ready",
        "Your content pack is ready to download:\n\n"
        f"{link}\n\n"
        "It is a text file you can open in any notes app, Word or Google Docs. "
        "Review each post for current prices, offers and local rules before you publish.\n\n"
        "Keep this email. The link is private to your order and works any time.\n\n"
        "Questions? Just reply to this email.\n",
    )


def send_test(to_email: str) -> str | None:
    return _deliver(
        to_email,
        "Test: 30-Day Social Content Pack email",
        "This is a test of the buyer emails for the 30-Day Social Content Pack.\n\n"
        f"Links in real emails point to {base_url()}.\n",
    )
